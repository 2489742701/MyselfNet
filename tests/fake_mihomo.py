# -*- coding: utf-8 -*-
"""FakeCore —— 在内存里模拟 mihomo 控制 API + 本地代理端口的测试替身。

只替换 **HTTP 传输** (requests.get / requests.put), 业务逻辑全部跑真实代码:
  * proxy_common.api_get / api_put / core_running / delay_test / set_group /
    group_now / current_route / mount_best / check_google_via_proxy
  * proxy_test.run_test / test_delay_batch / pick_best / remount_latest_best ...

模拟的接口 (与真实 mihomo 行为一致):
  GET  /version                          -> 200 (需 Bearer 鉴权, 否则 401)
  GET  /proxies/<name>/delay?timeout&url -> 200 {"delay": ms} / 504 (不通) / 404 (配置里没这个节点)
  GET  /proxies/<group>                  -> 200 {"now": 当前选中}
  PUT  /proxies/<group> {"name": x}      -> 204 (x 必须是该组成员, 否则 400)
  PUT  /configs?force=true {"path": ..}  -> 重新读取配置: 节点列表/组成员/选中项全部重置

真实代理流量 (requests 带 proxies= 指向 7890/7891 的请求):
  * https://www.google.com/generate_204   -> 看当前 PROXY→BEST 实际节点能否出网 (exit_ok)
  * https://api.github.com/rate_limit     -> 同上
  * https://dl.google.com/...             -> 看 SPEEDTEST 组当前节点的下载速度 (speed_chunks)

任何未识别的 URL 直接抛 AssertionError —— 保证测试不会真的访问外网。
"""
from __future__ import annotations

import json
import urllib.parse as up

import requests
import yaml


class FakeResponse:
    def __init__(self, status_code=200, payload=None, content=b""):
        self.status_code = status_code
        self._payload = payload
        self._content = content or b""
        self.headers = {"content-length": str(len(self._content))}

    def json(self):
        if self._payload is None:
            raise ValueError("no json")
        return self._payload

    def iter_content(self, chunk_size=65536):
        for i in range(0, len(self._content), chunk_size):
            yield self._content[i:i + chunk_size]

    def close(self):
        pass

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


class FakeCore:
    """可编程的假核心。测试里改属性即可控制"网络"结果。"""

    def __init__(self):
        self.require_secret: str | None = None   # None = 接受任意非空 Bearer
        self.down = False                         # True = 9090 / 7890 都不可用 (核心未运行)
        self.proxies: dict[str, dict] = {}        # 最近一次 reload 进来的节点
        self.groups: dict[str, dict] = {}         # name -> {"members": [...], "now": str}
        self.delay: dict[str, dict] = {}          # name -> {"G": ms|None, "H": ms|None}
        self.exit_ok: dict[str, object] = {}     # name -> 经 7890 真实出网: True/False/"timeout"/状态码
        self.github_limited: set[str] = set()     # 这些节点访问 GitHub API 回 403 (限流)
        # name -> SPEEDTEST 端口下载量 (单位: 64KB 块数; 0 = 失败)。
        # 用"固定字节数"而不是模拟延时: 传输在 1ms 内完成, measure_download 的
        # secs 被钳到 0.001s, 于是 mbps = bytes*8/0.001/1e6 与块数严格成正比
        # (1 块 ≈ 524 Mbps, 4 块 ≈ 2097 Mbps) —— 排序结果确定, 不靠计时碰运气。
        self.speed_chunks: dict[str, int] = {}
        self.log: list[tuple] = []                # (kind, detail) 调用流水
        self.reloads = 0
        self.deny_group_set: set[str] = set()     # 这些组拒绝一切切换 (模拟 API 拒绝)

    # ------------------------------------------------------------ 测试编程接口
    def set_delays(self, delays: dict[str, tuple[int | None, int | None]]):
        """delays: name -> (google_ms, github_ms); None = 该站点不通。"""
        self.delay = {n: {"G": dg, "H": dh} for n, (dg, dh) in delays.items()}

    def set_exit(self, mapping: dict):
        """name -> True(可出网) / False(确定不通: 连接被重置) / "timeout"(探测超时) / 502(HTTP 状态).

        "timeout" 与 False 是两种完全不同的语义:
          * False → probe_exit 必须给出 "fail" (可以换线)
          * "timeout" → probe_exit 只能给 "timeout" (未确定, 不得换线/不得显示不可达)
        """
        self.exit_ok.update(mapping)

    def set_github_limited(self, *names: str):
        """这些节点对 GitHub API 返回 403 (rate limit) 但 Google 正常。"""
        self.github_limited.update(names)

    def set_speed(self, mapping: dict[str, int]):
        """mapping: name -> 64KB 块数 (越大越快; 0 = 下载测速失败)。"""
        self.speed_chunks.update(mapping)

    def current_node(self) -> str:
        """当前实际出网节点 (PROXY → BEST → 具体节点), 等价 pc.current_route()。"""
        now = self.groups.get("PROXY", {}).get("now", "")
        if now == "BEST":
            now = self.groups.get("BEST", {}).get("now", "")
        return now

    def set_route(self, name: str):
        """测试准备: 直接把核心当前线路设到某节点 (不经过业务代码)。"""
        if name in self.groups.get("BEST", {}).get("members", []):
            self.groups["BEST"]["now"] = name
            self.groups["PROXY"]["now"] = "BEST"

    def boot(self):
        """模拟"核心按 runtime/config.yaml 启动": 载入配置、上线。"""
        import proxy_common as _pc
        self.down = False
        cfg = yaml.safe_load(open(_pc.CONFIG_FILE, encoding="utf-8").read())
        self.proxies = {p["name"]: p for p in cfg.get("proxies") or []}
        self.groups = {}
        for g in cfg.get("proxy-groups") or []:
            members = list(g.get("proxies") or [])
            self.groups[g["name"]] = {"members": members, "now": members[0] if members else ""}

    # ------------------------------------------------------------ HTTP 入口
    def handle_get(self, url, headers=None, **kw):
        return self._handle("GET", url, headers, None, kw)

    def handle_put(self, url, headers=None, json=None, **kw):
        return self._handle("PUT", url, headers, json, kw)

    def _handle(self, method, url, headers, body, kw):
        proxies = kw.get("proxies") or {}
        proxy_addr = str(proxies.get("https") or proxies.get("http") or "")
        if self.down:
            raise requests.exceptions.ConnectionError("fake core is down")
        if proxy_addr:                       # 经本地代理端口的"真实流量"
            return self._proxied(url, proxy_addr)
        if url.startswith("http://127.0.0.1:9090"):
            return self._controller(method, url, headers, body)
        raise AssertionError(f"测试禁止访问真实外网: {method} {url}")

    def _controller(self, method, url, headers, body):
        if self.down:
            raise requests.exceptions.ConnectionError("fake core is down")
        auth = (headers or {}).get("Authorization", "")
        ok_auth = (auth.startswith("Bearer ") and len(auth) > 7 and
                   (self.require_secret is None or auth == f"Bearer {self.require_secret}"))
        if not ok_auth:
            self.log.append(("401", up.urlparse(url).path))
            return FakeResponse(401, {"message": "unauthorized"})

        u = up.urlparse(url)
        path = up.unquote(u.path)
        q = up.parse_qs(u.query)

        if path == "/version":
            self.log.append(("version", ""))
            return FakeResponse(200, {"version": "v1.19.35-fake"})

        if path.startswith("/proxies/"):
            rest = path[len("/proxies/"):]
            if "/" in rest:                  # /proxies/<name>/delay
                name, _, tail = rest.partition("/")
                if tail == "delay":
                    return self._delay(name, (q.get("url") or [""])[0])
                return FakeResponse(404)
            name = rest
            if method == "GET":
                if name in self.groups:
                    g = self.groups[name]
                    return FakeResponse(200, {"now": g["now"], "all": list(g["members"]),
                                               "type": "Selector"})
                if name in self.proxies:
                    return FakeResponse(200, {"name": name, "type": self.proxies[name].get("type")})
                return FakeResponse(404, {"message": "proxy not found"})
            if method == "PUT":
                g = self.groups.get(name)
                target = (body or {}).get("name")
                if g is None:
                    return FakeResponse(404, {"message": "group not found"})
                if name in self.deny_group_set or target not in g["members"]:
                    self.log.append(("set_group_rejected", (name, target)))
                    return FakeResponse(400, {"message": f"invalid target {target}"})
                g["now"] = target
                self.log.append(("set_group", (name, target)))
                return FakeResponse(204)

        if path == "/configs" and method == "PUT":
            conf_path = (body or {}).get("path")
            try:
                cfg = yaml.safe_load(open(conf_path, encoding="utf-8").read())
            except Exception as e:
                return FakeResponse(400, {"message": f"bad config: {e}"})
            self.proxies = {p["name"]: p for p in cfg.get("proxies") or []}
            self.groups = {}
            for g in cfg.get("proxy-groups") or []:
                members = list(g.get("proxies") or [])
                self.groups[g["name"]] = {"members": members, "now": members[0] if members else ""}
            self.reloads += 1
            self.log.append(("reload", conf_path))
            return FakeResponse(204 if "force" in u.query else 200)
        raise AssertionError(f"unexpected controller call: {method} {url}")

    def _delay(self, name, test_url):
        if name not in self.proxies:          # mihomo: 配置里没有的节点 → 404
            self.log.append(("delay_404", name))
            return FakeResponse(404, {"message": "resource not found"})
        site = "G" if "google" in test_url else ("H" if "github" in test_url else "?")
        d = (self.delay.get(name) or {}).get(site)
        self.log.append(("delay", (name, site, d)))
        if d is None:
            return FakeResponse(504, {"message": "timeout"})
        return FakeResponse(200, {"delay": int(d)})

    def _proxied(self, url, proxy_addr):
        if "dl.google.com" in url:            # 下载测速 (7891 → SPEEDTEST 组)
            node = self.groups.get("SPEEDTEST", {}).get("now", "")
            chunks = int(self.speed_chunks.get(node, 0) or 0)
            self.log.append(("speed", (node, chunks)))
            if chunks <= 0:
                return FakeResponse(200, content=b"")      # 数据量不足 → speed_ok False
            size = min(2 * 1024 * 1024, chunks * 64 * 1024)
            return FakeResponse(200, content=b"\0" * size)
        # 真实出网检查 (7890 → PROXY 组当前节点)
        node = self.current_node()
        val = self.exit_ok.get(node, True)
        if val is True:
            if "github" in url and node in self.github_limited:
                self.log.append(("exit_limited", node))
                return FakeResponse(403, {"message": "API rate limit exceeded"})
            self.log.append(("exit_ok", node))
            return FakeResponse(204 if "google" in url else 200, content=b"")
        if val == "timeout":
            self.log.append(("exit_timeout", node))
            raise requests.exceptions.Timeout(f"fake exit timeout via {node}")
        if val is False:          # 明确不通 (bool 必须先于 int 判断: bool 也是 int)
            self.log.append(("exit_fail", node))
            raise requests.exceptions.ProxyError(f"fake exit blocked via {node}")
        if isinstance(val, int):
            self.log.append(("exit_http", (node, val)))
            return FakeResponse(val, content=b"")
        self.log.append(("exit_fail", node))
        raise requests.exceptions.ProxyError(f"fake exit blocked via {node}")

    # ------------------------------------------------------------ 调试
    def dump(self):
        return json.dumps({"groups": self.groups, "reloads": self.reloads},
                          ensure_ascii=False)