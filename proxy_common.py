#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
代理公共层: 核心管理 / 配置生成 / 系统代理开关 / mihomo API
===========================================================
供 proxy_test.py / proxy_on.py / proxy_off.py / proxy_gui.py / download.py 共用。

设计要点:
- 核心用 mihomo (Clash.Meta), 配置动态生成到 runtime/config.yaml
- 节点来源 = output/clash.yaml + nodes.txt 经 uri_to_clash 转换补全 (hysteria2/reality/xhttp/wireguard...)
- 系统代理写 Windows 注册表 (HKCU Internet Settings) 并通知 WinINet 刷新
- 运行时状态 (secret / best / 端口) 存 runtime/state.json
"""

from __future__ import annotations

import ctypes
import json
import os
import subprocess
import sys
import time
import urllib.parse as up
import zipfile
from io import BytesIO
from pathlib import Path

import requests
import yaml

try:
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8")
except Exception:
    pass

# 打包成 exe 后 (PyInstaller) __file__ 在临时/内部目录, 可写数据要放在 exe 旁边
ROOT = (Path(sys.executable).resolve().parent if getattr(sys, "frozen", False)
        else Path(__file__).resolve().parent)
_IS_WIN = sys.platform == "win32"
CORE_NAME = "mihomo.exe" if _IS_WIN else "mihomo"
CORE_EXE = ROOT / "core" / CORE_NAME
RUNTIME = ROOT / "runtime"
CONFIG_FILE = RUNTIME / "config.yaml"
STATE_FILE = RUNTIME / "state.json"
CORE_LOG = RUNTIME / "core.log"
RESULT_FILE = RUNTIME / "speedtest_results.json"
SITE_TAGS_FILE = RUNTIME / "site_tags.json"
BEST_FILE = RUNTIME / "best.json"
NODES_FILE = ROOT / "output" / "nodes.txt"
CLASH_FILE = ROOT / "output" / "clash.yaml"
URI_CACHE = RUNTIME / "uri_proxies.json"
CUSTOM_FILE = RUNTIME / "custom_routes.json"
DEAD_FILE = RUNTIME / "dead_nodes.json"
REPORT_FILE = ROOT / "output" / "report.json"

MIXED_PORT = 7890          # 给本机程序用的代理端口 (HTTP+SOCKS)
CONTROLLER_PORT = 9090     # mihomo 控制 API
SPEEDTEST_PORT = 7891      # 固定走 SPEEDTEST 组的测速端口
CORE_VERSION = "v1.19.35"
CORE_MIRRORS = [
    "https://ghproxy.net/https://github.com",
    "https://gh-proxy.com/https://github.com",
    "https://github.com",
]
GOOGLE_TEST_URL = "https://www.google.com/generate_204"
GITHUB_TEST_URL = "https://api.github.com/rate_limit"
# 站点标签: G=Google, H=GitHub
TEST_SITES = {"G": GOOGLE_TEST_URL, "H": GITHUB_TEST_URL}
SPEED_TEST_URL = "https://dl.google.com/go/go1.23.0.windows-amd64.zip"


def log(msg: str) -> None:
    print(f"[{time.strftime('%H:%M:%S')}] {msg}", flush=True)


# ---------------------------------------------------------------- 状态
def load_state() -> dict:
    RUNTIME.mkdir(parents=True, exist_ok=True)
    if STATE_FILE.exists():
        try:
            return json.loads(STATE_FILE.read_text(encoding="utf-8"))
        except Exception:
            pass
    return {}


def save_state(state: dict) -> None:
    RUNTIME.mkdir(parents=True, exist_ok=True)
    STATE_FILE.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")


def get_secret(state: dict | None = None) -> str:
    state = state or load_state()
    if not state.get("secret"):
        import secrets
        state["secret"] = secrets.token_hex(12)
        save_state(state)
    return state["secret"]


def api_base() -> str:
    return f"http://127.0.0.1:{CONTROLLER_PORT}"


def _no_proxy() -> dict:
    # 本地 API 请求必须绕过系统代理 (开启系统代理后 urllib 可能自动读取注册表)
    return {"http": None, "https": None}


def api_get(path: str, timeout: float = 5) -> requests.Response:
    st = load_state()
    return requests.get(api_base() + path, headers={"Authorization": f"Bearer {st.get('secret', '')}"},
                        timeout=timeout, proxies=_no_proxy())


def api_put(path: str, payload: dict, timeout: float = 5) -> requests.Response:
    st = load_state()
    return requests.put(api_base() + path, headers={"Authorization": f"Bearer {st.get('secret', '')}"},
                        json=payload, timeout=timeout, proxies=_no_proxy())


# ---------------------------------------------------------------- 核心
def core_available() -> bool:
    return CORE_EXE.exists()


def ensure_core() -> bool:
    """确保 mihomo 存在 (Windows/Linux); 缺失时从镜像下载。"""
    if core_available():
        return True
    RUNTIME.mkdir(parents=True, exist_ok=True)
    CORE_EXE.parent.mkdir(parents=True, exist_ok=True)
    if _IS_WIN:
        asset = f"mihomo-windows-amd64-{CORE_VERSION}.zip"
    else:
        asset = f"mihomo-linux-amd64-{CORE_VERSION}.gz"
    import gzip as _gzip
    for base in CORE_MIRRORS:
        url = f"{base}/MetaCubeX/mihomo/releases/download/{CORE_VERSION}/{asset}"
        try:
            log(f"下载代理核心: {url}")
            r = requests.get(url, headers={"User-Agent": "Mozilla/5.0"}, timeout=180)
            if r.status_code != 200:
                log(f"  HTTP {r.status_code}, 跳过")
                continue
            if asset.endswith(".zip"):
                if r.content[:2] != b"PK":
                    continue
                with zipfile.ZipFile(BytesIO(r.content)) as z:
                    exe = next((n for n in z.namelist() if n.lower().endswith(".exe")), None)
                    if not exe:
                        continue
                    CORE_EXE.write_bytes(z.read(exe))
            else:
                if r.content[:2] != b"\x1f\x8b":
                    continue
                CORE_EXE.write_bytes(_gzip.decompress(r.content))
            if not _IS_WIN:
                CORE_EXE.chmod(0o755)
            log(f"核心已就绪: {CORE_EXE}")
            return True
        except Exception as e:
            log(f"  失败: {type(e).__name__}: {e}")
    log("!! 核心下载失败, 请手动下载 mihomo 放到 core/ 目录")
    return False


# ---------------------------------------------------------------- 节点
def _proxy_key(p: dict) -> tuple:
    cred = p.get("uuid") or p.get("password") or p.get("private-key") or p.get("auth-str") or ""
    return (str(p.get("type")), str(p.get("server", "")).lower(), int(p.get("port") or 0), str(cred))


def load_custom_routes() -> list[dict]:
    """读取用户自己添加的线路 (URI 列表), 转换为 Clash 节点。"""
    if not CUSTOM_FILE.exists():
        return []
    try:
        items = json.loads(CUSTOM_FILE.read_text(encoding="utf-8"))
    except Exception:
        return []
    from uri_to_clash import uri_to_proxy
    out: list[dict] = []
    for i, item in enumerate(items if isinstance(items, list) else []):
        if isinstance(item, dict) and item.get("server") and item.get("type"):
            p = dict(item)
        else:
            p = uri_to_proxy(str(item))
        if not p:
            continue
        p["name"] = f"自定义·{p.get('name') or i}"
        out.append(p)
    return out


def add_custom_routes(text: str) -> tuple[int, int]:
    """添加自定义线路: 每行一个 URI, 或订阅 URL (http/https)。

    返回 (新增节点数, 失败行数)。订阅内容会自动 base64 解码并提取 URI。
    """
    import base64 as _b64

    from fetch_nodes import URI_RE, extract_uris
    from uri_to_clash import uri_to_proxy

    RUNTIME.mkdir(parents=True, exist_ok=True)
    items: list = []
    if CUSTOM_FILE.exists():
        try:
            items = json.loads(CUSTOM_FILE.read_text(encoding="utf-8"))
            if not isinstance(items, list):
                items = []
        except Exception:
            items = []
    existing = set(items)
    added, failed = 0, 0

    def _add_uri(u: str) -> None:
        nonlocal added, failed
        u = u.strip()
        if not u:
            return
        p = uri_to_proxy(u)
        if not p:
            failed += 1
            return
        if u in existing:
            return
        existing.add(u)
        items.append(u)
        added += 1

    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        if line.lower().startswith(("http://", "https://")):
            # 订阅地址: 先直连, 失败再走本地代理
            content = None
            for proxies in ({}, {"http": f"http://127.0.0.1:{MIXED_PORT}",
                                 "https": f"http://127.0.0.1:{MIXED_PORT}"}):
                try:
                    r = requests.get(line, headers={"User-Agent": "Mozilla/5.0"}, timeout=20,
                                     proxies=proxies)
                    if r.status_code == 200:
                        content = r.content
                        break
                except Exception:
                    continue
            if not content:
                failed += 1
                continue
            txt = content.decode("utf-8", errors="replace")
            uris = extract_uris(txt)
            if not uris:
                try:
                    dec = _b64.b64decode("".join(txt.split()) + "===").decode("utf-8", "replace")
                    uris = URI_RE.findall(dec)
                except Exception:
                    uris = []
            if not uris:
                failed += 1
            for u in uris:
                _add_uri(u)
        elif "://" in line:
            _add_uri(line)
        else:
            failed += 1

    CUSTOM_FILE.write_text(json.dumps(items, ensure_ascii=False, indent=2), encoding="utf-8")
    return added, failed


# 失效判定: 连续失败多少次才真正拉黑 (避免偶发超时误杀好节点)
DEAD_THRESHOLD = 3
# 失效记录保留时长 (小时); 超过就自动遗忘, 给节点重新证明自己的机会
DEAD_TTL_HOURS = 7 * 24


def _dead_entry(v) -> dict | None:
    """兼容旧格式: 旧版直接存时间戳 float, 新版存 {fails, last_fail, first_fail}。"""
    if isinstance(v, dict):
        return v
    if isinstance(v, (int, float)):
        return {"fails": DEAD_THRESHOLD, "last_fail": float(v), "first_fail": float(v)}
    return None


def load_dead() -> dict:
    """读取失效表: {节点身份: {fails: 连续失败次数, last_fail, first_fail}}。"""
    if not DEAD_FILE.exists():
        return {}
    try:
        d = json.loads(DEAD_FILE.read_text(encoding="utf-8"))
        return d if isinstance(d, dict) else {}
    except Exception:
        return {}


def save_dead(dead: dict) -> None:
    RUNTIME.mkdir(parents=True, exist_ok=True)
    DEAD_FILE.write_text(json.dumps(dead, ensure_ascii=False, indent=2), encoding="utf-8")


def record_results(results: list[dict]) -> dict:
    """处理一轮测速结果 (按节点身份), 更新失效表。

    - 测通的节点: 立刻从失效表移除 (恢复可用)
    - 测不通的节点: 累计连续失败次数; 只有达到 DEAD_THRESHOLD 次才标记失效
    - 超过 DEAD_TTL_HOURS 没再失败的旧记录自动遗忘
    """
    dead = load_dead()
    now = time.time()
    recovered = 0
    newly_dead = 0
    for r in results:
        ident = r.get("id") or ""
        if not ident:
            continue
        if r.get("ok"):
            if ident in dead:
                dead.pop(ident, None)
                recovered += 1
            continue
        e = _dead_entry(dead.get(ident)) or {"fails": 0, "first_fail": now, "last_fail": now}
        e["fails"] = int(e.get("fails", 0)) + 1
        e["last_fail"] = now
        e.setdefault("first_fail", now)
        if e["fails"] >= DEAD_THRESHOLD and int(dead.get(ident, {}).get("fails", 0)) < DEAD_THRESHOLD:
            newly_dead += 1
        dead[ident] = e
    # 清理过期记录
    dead = {k: v for k, v in dead.items()
            if now - float((_dead_entry(v) or {}).get("last_fail", 0)) < DEAD_TTL_HOURS * 3600}
    save_dead(dead)
    return {"recovered": recovered, "newly_dead": newly_dead, "total": len(dead)}


def mark_dead(identities: list[str], ttl_hours: int = DEAD_TTL_HOURS) -> int:
    """兼容旧接口: 直接标记失效 (会按连续失败阈值处理)。"""
    results = [{"id": k, "ok": False} for k in identities if k]
    return record_results(results)["newly_dead"]


def is_dead(ident: str) -> bool:
    e = _dead_entry(load_dead().get(ident))
    return bool(e) and int(e.get("fails", 0)) >= DEAD_THRESHOLD


def prune_dead(proxies: list[dict]) -> tuple[list[dict], int]:
    """剔除已确认失效的节点, 返回 (剩余节点, 剔除数)。

    失效表按节点身份 (协议+服务器+端口+凭据) 记录, 不按名称 —— 名称会随抓取批次
    变化 (如 [uriN] 后缀), 按名称记会误删或漏删。
    只有连续失败达到阈值的节点才会被剔除, 好节点始终保留。
    """
    dead = load_dead()
    if not dead:
        return proxies, 0
    # 只取达到失败阈值的身份, 一次算出集合, 避免逐个读文件
    dead_ids = {k for k, v in dead.items()
                if (_dead_entry(v) or {}).get("fails", 0) >= DEAD_THRESHOLD}
    if not dead_ids:
        return proxies, 0
    keep = []
    for p in proxies:
        if proxy_identity(p) in dead_ids:
            continue
        keep.append(p)
    return keep, len(proxies) - len(keep)


def proxy_identity(p: dict) -> str:
    """节点的稳定身份标识 (跨抓取批次不变)。"""
    t, server, port, cred = _proxy_key(p)
    return f"{t}|{server}|{port}|{cred}"


def run_fetch(timeout: int = 600) -> tuple[bool, str]:
    """调用 fetch_nodes.py 抓取最新节点 (自动任务用), 返回 (成功, 摘要)。"""
    import subprocess as _sp
    script = ROOT / "fetch_nodes.py"
    if not script.exists():
        return False, "fetch_nodes.py 不存在"
    try:
        r = _sp.run([sys.executable, str(script), "--days", "5", "--max-articles", "2"],
                    cwd=str(ROOT), capture_output=True, text=True, encoding="utf-8",
                    errors="replace", timeout=timeout,
                    creationflags=getattr(_sp, "CREATE_NO_WINDOW", 0))
        tail = (r.stdout or "").strip().splitlines()[-3:]
        return r.returncode == 0, "\n".join(tail)
    except Exception as e:
        return False, f"{type(e).__name__}: {e}"


def data_age_hours() -> float | None:
    """output 数据距现在多少小时 (None = 没有数据)。"""
    try:
        rep = json.loads(REPORT_FILE.read_text(encoding="utf-8"))
        ts = rep.get("updated_at")
        if not ts:
            return None
        import datetime as _dt
        t = _dt.datetime.fromisoformat(ts)
        return (_dt.datetime.now() - t).total_seconds() / 3600
    except Exception:
        return None


def load_proxies(use_cache: bool = True) -> list[dict]:
    """合并 output/clash.yaml 与 nodes.txt 转换结果, 返回去重后的节点列表。"""
    proxies: list[dict] = []
    seen: set[tuple] = set()
    # 用户自己搭的线路排最前面
    for p in load_custom_routes():
        k = _proxy_key(p)
        if k in seen:
            continue
        seen.add(k)
        proxies.append(p)
    if CLASH_FILE.exists():
        try:
            data = yaml.safe_load(CLASH_FILE.read_text(encoding="utf-8"))
            for p in (data or {}).get("proxies") or []:
                if not isinstance(p, dict) or not p.get("server") or not p.get("port"):
                    continue
                k = _proxy_key(p)
                if k in seen:
                    continue
                seen.add(k)
                proxies.append(p)
        except Exception as e:
            log(f"clash.yaml 读取失败: {e}")

    # nodes.txt 转换补全 (hysteria2 / reality / xhttp / wireguard / ss-2022 ...)
    try:
        from uri_to_clash import convert_all
        if NODES_FILE.exists():
            uris = [l.strip() for l in NODES_FILE.read_text(encoding="utf-8").splitlines() if l.strip()]
            extra: list[dict] = []
            if use_cache and URI_CACHE.exists() and URI_CACHE.stat().st_mtime >= NODES_FILE.stat().st_mtime:
                try:
                    extra = json.loads(URI_CACHE.read_text(encoding="utf-8"))
                except Exception:
                    extra = []
            if not extra:
                extra = convert_all(uris)
                try:
                    URI_CACHE.write_text(json.dumps(extra, ensure_ascii=False, indent=1), encoding="utf-8")
                except Exception:
                    pass
            for p in extra:
                k = _proxy_key(p)
                if k in seen:
                    continue
                seen.add(k)
                proxies.append(p)
    except Exception as e:
        log(f"URI 转换补全失败: {e}")

    # 剔除已知失效节点 (按身份, 不按名称)
    proxies, pruned = prune_dead(proxies)

    # 名称唯一化 (mihomo 不允许重名)
    names: set[str] = set()
    for i, p in enumerate(proxies):
        name = str(p.get("name") or f"{p.get('type')}-{i}")
        base, n = name, 2
        while name in names:
            name = f"{base} #{n}"
            n += 1
        names.add(name)
        p["name"] = name
    if pruned:
        log(f"已剔除 {pruned} 个失效节点 (剩余 {len(proxies)})")
    return proxies


# ---------------------------------------------------------------- 配置
def build_config(proxies: list[dict], best: str | None = None) -> dict:
    names = [p["name"] for p in proxies]
    if not names:
        raise ValueError("没有可用节点")
    best = best if best in names else names[0]
    others = [n for n in names if n != best]
    return {
        "mixed-port": MIXED_PORT,
        "bind-address": "127.0.0.1",
        "allow-lan": False,
        "mode": "rule",
        "log-level": "warning",
        "ipv6": False,
        "external-controller": f"127.0.0.1:{CONTROLLER_PORT}",
        "secret": get_secret(),
        "proxies": proxies,
        "proxy-groups": [
            {"name": "PROXY", "type": "select", "proxies": ["BEST", "AUTO"] + others},
            {"name": "BEST", "type": "select", "proxies": [best] + others},
            {"name": "AUTO", "type": "url-test", "proxies": [best] + others[:60],
             "url": GOOGLE_TEST_URL, "interval": 600, "tolerance": 50},
            {"name": "SPEEDTEST", "type": "select", "proxies": [best] + others},
        ],
        "listeners": [
            {"name": "speedtest", "type": "mixed", "port": SPEEDTEST_PORT,
             "listen": "127.0.0.1", "proxy": "SPEEDTEST"},
        ],
        "rules": ["MATCH,PROXY"],
        "dns": {
            "enable": True,
            "ipv6": False,
            "enhanced-mode": "fake-ip",
            "fake-ip-range": "198.18.0.1/16",
            "default-nameserver": ["223.5.5.5", "119.29.29.29"],
            "nameserver": ["223.5.5.5", "119.29.29.29"],
        },
    }


def write_config(proxies: list[dict], best: str | None = None) -> Path:
    RUNTIME.mkdir(parents=True, exist_ok=True)
    cfg = build_config(proxies, best)
    CONFIG_FILE.write_text(yaml.safe_dump(cfg, allow_unicode=True, sort_keys=False, width=200),
                           encoding="utf-8")
    return CONFIG_FILE


# ---------------------------------------------------------------- 进程
def core_running() -> bool:
    try:
        r = api_get("/version", timeout=2)
        return r.status_code == 200
    except Exception:
        return False


def apply_config() -> bool:
    """启动核心, 或让已运行的核心重载 runtime/config.yaml。"""
    if core_running():
        return reload_config()
    return start_core()


def start_core() -> bool:
    """启动 mihomo (已在运行则直接返回 True)。"""
    if core_running():
        return True
    if not ensure_core():
        return False
    RUNTIME.mkdir(parents=True, exist_ok=True)
    logf = open(CORE_LOG, "a", encoding="utf-8")
    creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    # 明确传 --secret, 避免 config.yaml 里残留的旧 secret 与 state.json 不一致
    secret = get_secret()
    try:
        subprocess.Popen([str(CORE_EXE), "-d", str(RUNTIME), "-f", str(CONFIG_FILE), "-secret", secret],
                         stdout=logf, stderr=subprocess.STDOUT, creationflags=creationflags,
                         cwd=str(ROOT))
    except Exception as e:
        log(f"启动核心失败: {type(e).__name__}: {e}")
        return False
    for _ in range(100):
        if core_running():
            log("代理核心已启动")
            return True
        time.sleep(0.2)
    log("代理核心启动超时, 请查看 runtime/core.log")
    return False


def stop_core() -> bool:
    """停止 mihomo。Windows: 按命令行匹配本工具启动的实例; 其它: pkill -f 配置路径。"""
    if not core_running():
        return True
    if _IS_WIN:
        ps = (f"Get-CimInstance Win32_Process -Filter \"Name='mihomo.exe'\" | "
              f"Where-Object {{ $_.CommandLine -like '*{str(RUNTIME).replace(chr(39), chr(39)*2)}*' }} | "
              f"ForEach-Object {{ Stop-Process -Id $_.ProcessId -Force }}")
        subprocess.run(["powershell", "-NoProfile", "-Command", ps], capture_output=True)
    else:
        subprocess.run(["pkill", "-f", str(CONFIG_FILE)], capture_output=True)
    for _ in range(30):
        if not core_running():
            log("代理核心已停止")
            return True
        time.sleep(0.1)
    return not core_running()


def reload_config() -> bool:
    """让 mihomo 热重载 runtime/config.yaml。"""
    try:
        r = api_put("/configs?force=true", {"path": str(CONFIG_FILE)})
        return r.status_code in (200, 204)
    except Exception:
        return False


# ---------------------------------------------------------------- 系统代理
_INTERNET_SETTINGS = r"Software\Microsoft\Windows\CurrentVersion\Internet Settings"
_OVERRIDE = "localhost;127.*;10.*;172.16.*;172.17.*;172.18.*;172.19.*;172.20.*;172.21.*;172.22.*;172.23.*;172.24.*;172.25.*;172.26.*;172.27.*;172.28.*;172.29.*;172.30.*;172.31.*;192.168.*;<local>"


def _notify_wininet() -> None:
    try:
        wininet = ctypes.windll.Wininet
        wininet.InternetSetOptionW(0, 39, 0, 0)  # INTERNET_OPTION_SETTINGS_CHANGED
        wininet.InternetSetOptionW(0, 37, 0, 0)  # INTERNET_OPTION_REFRESH
    except Exception:
        pass


SYSTEM_PROXY_BACKUP = RUNTIME / "system_proxy_backup.json"


def _read_system_proxy() -> dict:
    if os.name != "nt":
        return {"ProxyEnable": 0, "ProxyServer": "", "ProxyOverride": ""}
    import winreg
    out = {"ProxyEnable": 0, "ProxyServer": "", "ProxyOverride": ""}
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, _INTERNET_SETTINGS) as k:
            for name in out:
                try:
                    out[name] = winreg.QueryValueEx(k, name)[0]
                except FileNotFoundError:
                    pass
    except Exception:
        pass
    return out


def set_system_proxy(enable: bool, host: str = "127.0.0.1", port: int = MIXED_PORT) -> bool:
    """开启/关闭 Windows 系统代理 (全局代理)。

    开启前把原始值备份到 runtime/system_proxy_backup.json; 关闭时按备份还原
    (ProxyServer / ProxyOverride 原样恢复, ProxyEnable 置 0), 避免破坏本机原有设置。
    """
    if os.name != "nt":
        log("系统代理设置仅支持 Windows")
        return False
    import winreg
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, _INTERNET_SETTINGS, 0,
                            winreg.KEY_READ | winreg.KEY_WRITE) as k:
            if enable:
                if not SYSTEM_PROXY_BACKUP.exists():
                    RUNTIME.mkdir(parents=True, exist_ok=True)
                    SYSTEM_PROXY_BACKUP.write_text(
                        json.dumps(_read_system_proxy(), ensure_ascii=False, indent=2), encoding="utf-8")
                winreg.SetValueEx(k, "ProxyEnable", 0, winreg.REG_DWORD, 1)
                winreg.SetValueEx(k, "ProxyServer", 0, winreg.REG_SZ, f"{host}:{port}")
                winreg.SetValueEx(k, "ProxyOverride", 0, winreg.REG_SZ, _OVERRIDE)
            else:
                backup = {}
                if SYSTEM_PROXY_BACKUP.exists():
                    try:
                        backup = json.loads(SYSTEM_PROXY_BACKUP.read_text(encoding="utf-8"))
                    except Exception:
                        backup = {}
                winreg.SetValueEx(k, "ProxyEnable", 0, winreg.REG_DWORD, 0)
                if "ProxyServer" in backup:
                    winreg.SetValueEx(k, "ProxyServer", 0, winreg.REG_SZ, str(backup["ProxyServer"]))
                if "ProxyOverride" in backup:
                    winreg.SetValueEx(k, "ProxyOverride", 0, winreg.REG_SZ, str(backup["ProxyOverride"]))
        _notify_wininet()
        log("系统代理已" + ("开启: " if enable else "关闭"))
        if not enable and SYSTEM_PROXY_BACKUP.exists():
            try:
                SYSTEM_PROXY_BACKUP.unlink()
            except Exception:
                pass
        return True
    except Exception as e:
        log(f"设置系统代理失败: {type(e).__name__}: {e}")
        return False


def get_system_proxy() -> dict:
    if os.name != "nt":
        return {"enabled": False, "server": ""}
    import winreg
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, _INTERNET_SETTINGS) as k:
            try:
                enabled = winreg.QueryValueEx(k, "ProxyEnable")[0]
            except FileNotFoundError:
                enabled = 0
            try:
                server = winreg.QueryValueEx(k, "ProxyServer")[0]
            except FileNotFoundError:
                server = ""
        return {"enabled": bool(enabled), "server": server}
    except Exception:
        return {"enabled": False, "server": ""}


# ---------------------------------------------------------------- 测试
def delay_test(name: str, url: str = GOOGLE_TEST_URL, timeout: int = 5000) -> int | None:
    """通过 mihomo API 测单节点对 URL 的延迟 (ms), 失败返回 None。"""
    q = up.urlencode({"timeout": timeout, "url": url})
    try:
        r = api_get(f"/proxies/{up.quote(name, safe='')}/delay?{q}", timeout=timeout / 1000 + 4)
        if r.status_code == 200:
            return int(r.json().get("delay") or 0) or None
    except Exception:
        pass
    return None


def set_group(name: str, target: str) -> bool:
    try:
        r = api_put(f"/proxies/{up.quote(name, safe='')}", {"name": target}, timeout=5)
        return r.status_code in (200, 204)
    except Exception:
        return False


def check_google_via_proxy(port: int = MIXED_PORT, timeout: float = 8) -> bool:
    """经本地代理访问 Google 204 端点, 校验线路真实可用。"""
    try:
        r = requests.get(GOOGLE_TEST_URL, timeout=timeout, allow_redirects=False,
                         proxies={"http": f"http://127.0.0.1:{port}",
                                  "https": f"http://127.0.0.1:{port}"})
        return r.status_code in (200, 204)
    except Exception:
        return False


def check_github_via_proxy(port: int = MIXED_PORT, timeout: float = 8) -> bool:
    """经本地代理访问 GitHub API, 校验线路对 GitHub 可用。"""
    try:
        r = requests.get(GITHUB_TEST_URL, timeout=timeout,
                         proxies={"http": f"http://127.0.0.1:{port}",
                                  "https": f"http://127.0.0.1:{port}"})
        return r.status_code == 200
    except Exception:
        return False
