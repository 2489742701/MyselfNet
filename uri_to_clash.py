#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
URI → Clash(mihomo) 节点转换器
=============================
把 nodes.txt 里的 vmess/vless/trojan/ss/ssr/hysteria/hysteria2/tuic/wireguard/anytls/socks URI
转成 mihomo 可用的 proxy dict, 用于把 clash.yaml 中缺失的节点补齐 (hysteria2、reality、xhttp、
wireguard、ss-2022 等)。

用法:
    python uri_to_clash.py --in output/nodes.txt --out runtime/uri_proxies.yaml
"""

import argparse
import base64
import json
import re
import sys
import urllib.parse as up
from pathlib import Path

try:
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8")
except Exception:
    pass

# 常见 UA 指纹
FP_MAP = {
    "chrome": "chrome", "firefox": "firefox", "safari": "safari",
    "ios": "ios", "android": "android", "edge": "edge",
    "360": "360", "qq": "qq", "random": "random", "randomized": "random",
}
# Clash 没有的传输层 (跳过)
UNSUPPORTED_NET = {"kcp", "quic"}


def b64d(s: str) -> str:
    s = s.strip().replace("-", "+").replace("_", "/")
    pad = "=" * (-len(s) % 4)
    try:
        return base64.b64decode(s + pad, validate=True).decode("utf-8", "replace")
    except Exception:
        return ""


def b64e(s: str) -> str:
    return base64.urlsafe_b64encode(s.encode()).decode().rstrip("=")


def _truthy(v) -> bool:
    return str(v).lower() in ("1", "true", "yes", "on")


def _port(s, default=443) -> int:
    try:
        return int(str(s).strip())
    except Exception:
        return default


def _split_hostport(hostport: str) -> tuple[str, int]:
    """解析 host:port / [v6]:port。"""
    hostport = hostport.strip()
    if hostport.startswith("["):
        m = re.match(r"\[([^\]]+)\]:(\d+)", hostport)
        if m:
            return m.group(1), int(m.group(2))
    if hostport.count(":") == 1:
        h, p = hostport.rsplit(":", 1)
        return h, _port(p)
    return hostport, 443


def _apply_fp(p: dict, q: dict) -> None:
    fp = FP_MAP.get(str(q.get("fp", "")).lower())
    if fp:
        p["client-fingerprint"] = fp


def _common_tls(p: dict, q: dict, sni_key: str = "sni") -> None:
    sni = q.get(sni_key) or q.get("peer") or q.get("servername") or q.get("host")
    if sni:
        p["sni"] = sni if isinstance(sni, str) else sni[0]
    if _truthy(q.get("insecure")) or _truthy(q.get("allowInsecure")):
        p["skip-cert-verify"] = True
    alpn = q.get("alpn")
    if alpn:
        p["alpn"] = alpn.split(",") if isinstance(alpn, str) else alpn


def _ws_opts(p: dict, q: dict) -> None:
    opts: dict = {}
    path = q.get("path") or "/"
    opts["path"] = path if isinstance(path, str) else path[0]
    host = q.get("host")
    if host:
        opts["headers"] = {"Host": host if isinstance(host, str) else host[0]}
    p["ws-opts"] = opts
    p["network"] = "ws"


def _grpc_opts(p: dict, q: dict) -> None:
    sn = q.get("serviceName") or q.get("service_name") or q.get("path") or ""
    if isinstance(sn, list):
        sn = sn[0]
    p["grpc-opts"] = {"grpc-service-name": str(sn).lstrip("/")}
    p["network"] = "grpc"


def _xhttp_opts(p: dict, q: dict) -> None:
    opts: dict = {}
    path = q.get("path") or "/"
    if isinstance(path, list):
        path = path[0]
    opts["path"] = path
    host = q.get("host")
    if host:
        opts["headers"] = {"Host": host if isinstance(host, str) else host[0]}
    mode = q.get("mode")
    if mode:
        opts["mode"] = mode if isinstance(mode, str) else mode[0]
    p["xhttp-opts"] = opts
    p["network"] = "xhttp"


def _transport(p: dict, q: dict) -> bool:
    """按 type= 设置传输层; 返回 False 表示不支持。"""
    net = str(q.get("type") or q.get("net") or "tcp").lower()
    if net in ("tcp", "raw", ""):
        if _truthy(q.get("headerType") == "http"):
            p["network"] = "http"
        return True
    if net == "ws":
        _ws_opts(p, q)
    elif net == "grpc":
        _grpc_opts(p, q)
    elif net == "xhttp":
        _xhttp_opts(p, q)
    elif net in ("http", "h2"):
        p["network"] = "h2"
    elif net == "httpupgrade":
        # mihomo 的 http-opts.path 要求是列表 (字符串会被拒绝)
        p["network"] = "httpupgrade"
        path = q.get("path") or "/"
        p["http-opts"] = {"path": path if isinstance(path, list) else [path]}
    elif net in UNSUPPORTED_NET:
        return False
    else:
        return False
    return True


def _reality(p: dict, q: dict) -> None:
    if str(q.get("security", "")).lower() == "reality" or q.get("pbk"):
        p["reality-opts"] = {"public-key": q.get("pbk", ""), "short-id": q.get("sid", "")}
        p["tls"] = True


def _vless(p: dict, name: str, body: str) -> bool:
    if "@" not in body:
        return False
    userinfo, rest = body.split("@", 1)
    p["uuid"] = up.unquote(userinfo)
    # rest: host:port?query#frag
    rest = rest.split("#", 1)[0]
    hostport, _, query = rest.partition("?")
    host, port = _split_hostport(hostport)
    p.update({"server": host, "port": port})
    q = {k: v[0] for k, v in up.parse_qs(query).items()}
    enc = str(q.get("encryption", "none"))
    if enc and enc != "none":
        p["encryption"] = enc
    flow = q.get("flow")
    if flow:
        p["flow"] = flow
    if not _transport(p, q):
        return False
    security = str(q.get("security", "none")).lower()
    if security in ("tls", "reality"):
        p["tls"] = True
        _common_tls(p, q)
        _apply_fp(p, q)
        _reality(p, q)
    if _truthy(q.get("allowInsecure")):
        p["skip-cert-verify"] = True
    # packetEncoding
    if q.get("packetEncoding"):
        p["packet-encoding"] = q["packetEncoding"]
    p["udp"] = True
    return True


def _vmess(p: dict, name: str, body: str) -> bool:
    dec = b64d(body)
    try:
        j = json.loads(dec)
    except Exception:
        return False
    p["uuid"] = str(j.get("id", ""))
    p["alterId"] = int(j.get("aid") or 0)
    p["cipher"] = j.get("scy") or "auto"
    host, port = _split_hostport(str(j.get("add", "")) + ":" + str(j.get("port", 443)))
    p.update({"server": host, "port": port})
    net = str(j.get("net") or "tcp").lower()
    tls = str(j.get("tls") or "").lower() in ("tls", "reality", "true", "1")
    q = {
        "type": net, "security": "tls" if tls else "none",
        "sni": j.get("sni") or j.get("host") or "",
        "host": j.get("host") or "", "path": j.get("path") or "/",
        "serviceName": j.get("path") or "", "headerType": j.get("type") or "",
        "alpn": j.get("alpn") or "",
        "fp": j.get("fp") or "",
    }
    if _truthy(j.get("allowInsecure")):
        q["insecure"] = "1"
    if not _transport(p, q):
        return False
    if tls:
        p["tls"] = True
        _common_tls(p, q)
        _apply_fp(p, q)
    p["udp"] = True
    return True


def _trojan(p: dict, name: str, body: str) -> bool:
    body = body.split("#", 1)[0]
    userinfo, _, rest = body.partition("@")
    p["password"] = up.unquote(userinfo)
    hostport, _, query = rest.partition("?")
    host, port = _split_hostport(hostport)
    p.update({"server": host, "port": port})
    q = {k: v[0] for k, v in up.parse_qs(query).items()}
    p["tls"] = True
    if not _transport(p, q):
        return False
    _common_tls(p, q)
    _apply_fp(p, q)
    p["udp"] = True
    return True


def _ss(p: dict, name: str, body: str) -> bool:
    body = body.split("#", 1)[0]
    # 2022-blake3-*:password@host:port  (插件参数在 ?)
    query = ""
    if "?" in body:
        body, query = body.split("?", 1)
    userinfo, _, rest = body.partition("@")
    if rest:
        dec = up.unquote(userinfo)
        if ":" not in dec:
            d = b64d(dec)
            dec = d or dec
        cipher, _, password = dec.partition(":")
        if ":" not in dec:  # 旧格式: 整段 base64 里是 method:pass
            d = b64d(up.unquote(userinfo))
            cipher, _, password = d.partition(":")
        hostport = rest
    else:
        d = b64d(body)
        if "@" not in d:
            return False
        userinfo, hostport = d.split("@", 1)
        cipher, _, password = userinfo.partition(":")
    host, port = _split_hostport(hostport)
    p.update({"server": host, "port": port, "cipher": cipher, "password": password})
    q = {k: v[0] for k, v in up.parse_qs(query).items()}
    plugin = q.get("plugin", "")
    if plugin:
        parts = plugin.split(";")
        pname = parts[0]
        opts = dict(x.split("=", 1) for x in parts[1:] if "=" in x)
        if pname == "obfs-local":
            p["plugin"] = "obfs"
            p["plugin-opts"] = {"mode": opts.get("obfs", "http"), "host": opts.get("obfs-host", "")}
        elif pname in ("v2ray-plugin", "xray-plugin"):
            p["plugin"] = pname
            p["plugin-opts"] = {"mode": opts.get("mode", "websocket"), "host": opts.get("host", ""),
                                "path": opts.get("path", "/"), "tls": _truthy(opts.get("tls", ""))}
    if _truthy(q.get("udp")):
        p["udp"] = True
    p["udp"] = True
    return True


def _ssr(p: dict, name: str, body: str) -> bool:
    d = b64d(body.split("#", 1)[0])
    if not d:
        return False
    main, _, qs = d.partition("/?")
    parts = main.split(":")
    if len(parts) < 6:
        return False
    host, port, proto, method, obfs, pass_b64 = parts[:6]
    password = b64d(pass_b64) or pass_b64
    q = {k: v[0] for k, v in up.parse_qs(qs).items()}
    p.update({
        "server": host, "port": _port(port), "cipher": method,
        "password": password, "protocol": proto, "obfs": obfs,
    })
    if q.get("obfsparam"):
        p["obfs-param"] = q["obfsparam"]
    if q.get("protoparam"):
        p["protocol-param"] = q["protoparam"]
    if q.get("sni"):
        p["sni"] = q["sni"]
    if _truthy(q.get("allowInsecure")):
        p["skip-cert-verify"] = True
    p["udp"] = True
    return True


def _hysteria(p: dict, name: str, body: str) -> bool:
    body = body.split("#", 1)[0]
    userinfo, _, rest = body.partition("@")
    p["auth-str"] = up.unquote(userinfo)
    hostport, _, query = rest.partition("?")
    host, port = _split_hostport(hostport)
    p.update({"server": host, "port": port})
    q = {k: v[0] for k, v in up.parse_qs(query).items()}
    p["up"] = q.get("upmbps", "10")
    p["down"] = q.get("downmbps", "50")
    p["protocol"] = q.get("protocol", "udp")
    sni = q.get("sni") or q.get("peer") or q.get("servername")
    if sni:
        p["sni"] = sni
    if q.get("alpn"):
        p["alpn"] = q["alpn"].split(",")
    if _truthy(q.get("insecure")):
        p["skip-cert-verify"] = True
    p["udp"] = True
    return True


def _hysteria2(p: dict, name: str, body: str) -> bool:
    body = body.split("#", 1)[0]
    userinfo, _, rest = body.partition("@")
    p["password"] = up.unquote(userinfo)
    hostport, _, query = rest.partition("?")
    host, port = _split_hostport(hostport)
    p.update({"server": host, "port": port})
    q = {k: v[0] for k, v in up.parse_qs(query).items()}
    sni = q.get("sni") or q.get("peer")
    if sni:
        p["sni"] = sni
    if q.get("obfs"):
        p["obfs"] = q["obfs"]
        if q.get("obfs-password"):
            p["obfs-password"] = q["obfs-password"]
    if q.get("alpn"):
        p["alpn"] = q["alpn"].split(",")
    if _truthy(q.get("insecure")):
        p["skip-cert-verify"] = True
    p["up"] = q.get("upmbps") or q.get("up") or "20"
    p["down"] = q.get("downmbps") or q.get("down") or "100"
    if q.get("ports"):
        p["ports"] = q["ports"]
    p["udp"] = True
    return True


def _tuic(p: dict, name: str, body: str) -> bool:
    body = body.split("#", 1)[0]
    userinfo, _, rest = body.partition("@")
    userinfo = up.unquote(userinfo)
    if ":" in userinfo:
        uuid, _, password = userinfo.partition(":")
    else:
        uuid, password = userinfo, ""
    hostport, _, query = rest.partition("?")
    host, port = _split_hostport(hostport)
    p.update({"server": host, "port": port, "uuid": uuid})
    if password:
        p["password"] = password
    q = {k: v[0] for k, v in up.parse_qs(query).items()}
    if q.get("sni"):
        p["sni"] = q["sni"]
    if q.get("alpn"):
        p["alpn"] = q["alpn"].split(",")
    if q.get("congestion_control"):
        p["congestion-controller"] = q["congestion_control"]
    if q.get("udp_relay_mode"):
        p["udp-relay-mode"] = q["udp_relay_mode"]
    if _truthy(q.get("allow_insecure")) or _truthy(q.get("insecure")):
        p["skip-cert-verify"] = True
    p["udp"] = True
    return True


def _wireguard(p: dict, name: str, body: str) -> bool:
    body = body.split("#", 1)[0]
    userinfo, _, rest = body.partition("@")
    hostport, _, query = rest.partition("?")
    host, port = _split_hostport(hostport)
    q = {k: v[0] for k, v in up.parse_qs(query).items()}
    p.update({
        "server": host, "port": port,
        "private-key": up.unquote(userinfo),
        "public-key": q.get("publickey") or q.get("public-key", ""),
    })
    addr = q.get("address") or q.get("ip")
    if addr:
        p["ip"] = addr.split(",")[0].split("/")[0]
    if q.get("mtu"):
        p["mtu"] = _port(q["mtu"], 1420)
    if q.get("reserved"):
        # 形如 "[149,115,173]" 或 "149,115,173" → list[int] (mihomo 需要数字数组)
        nums = re.findall(r"\d+", q["reserved"])
        if len(nums) == 3:
            p["reserved"] = [int(n) for n in nums]
    if q.get("presharedkey") or q.get("pre-shared-key"):
        p["pre-shared-key"] = q.get("presharedkey") or q.get("pre-shared-key")
    p["udp"] = True
    return True


def _anytls(p: dict, name: str, body: str) -> bool:
    body = body.split("#", 1)[0]
    userinfo, _, rest = body.partition("@")
    p["password"] = up.unquote(userinfo)
    hostport, _, query = rest.partition("?")
    host, port = _split_hostport(hostport)
    p.update({"server": host, "port": port})
    q = {k: v[0] for k, v in up.parse_qs(query).items()}
    p["tls"] = True
    _common_tls(p, q)
    _apply_fp(p, q)
    p["udp"] = True
    return True


def _socks(p: dict, name: str, body: str) -> bool:
    body = body.split("#", 1)[0]
    if "@" in body:
        userinfo, _, rest = body.partition("@")
        userinfo = up.unquote(userinfo)
        if ":" in userinfo:
            username, _, password = userinfo.partition(":")
            p["username"] = username
            p["password"] = password
        elif userinfo:
            p["username"] = userinfo
        hostport = rest.split("?", 1)[0]
    else:
        hostport = body.split("?", 1)[0]
    host, port = _split_hostport(hostport)
    p.update({"server": host, "port": port})
    p["udp"] = True
    return True


CONVERTERS = {
    "vless": _vless, "vmess": _vmess, "trojan": _trojan, "ss": _ss, "ssr": _ssr,
    "hysteria": _hysteria, "hysteria2": _hysteria2, "hy2": _hysteria2,
    "tuic": _tuic, "wireguard": _wireguard, "anytls": _anytls,
    "socks": _socks, "socks5": _socks,
}


def uri_to_proxy(uri: str, name: str | None = None) -> dict | None:
    """单条 URI → Clash proxy dict; 不支持的返回 None。"""
    uri = uri.strip()
    if "://" not in uri:
        return None
    scheme, body = uri.split("://", 1)
    scheme = scheme.lower()
    fn = CONVERTERS.get(scheme)
    if not fn:
        return None
    if "#" in body:
        frag = body.split("#", 1)[1]
        if name is None:
            name = up.unquote(frag)
    if not name:
        name = f"{scheme}-{abs(hash(uri)) % 100000}"
    # Clash 类型名与 URI 协议名不完全一致: hy2→hysteria2, socks→socks5
    clash_type = {"hy2": "hysteria2", "socks": "socks5"}.get(scheme, scheme)
    p: dict = {"name": name, "type": clash_type}
    try:
        ok = fn(p, name, body)
    except Exception:
        return None
    if not ok or not p.get("server"):
        return None
    p.setdefault("udp", True)
    return p


def convert_all(uris: list[str], existing: set[tuple] | None = None) -> list[dict]:
    """转换全部 URI, 可传入已存在的 (type,server,port,cred) 集合做去重。"""
    existing = existing or set()
    seen = set(existing)
    out: list[dict] = []
    for i, u in enumerate(uris):
        p = uri_to_proxy(u)
        if not p:
            continue
        cred = p.get("uuid") or p.get("password") or p.get("private-key") or p.get("auth-str") or ""
        key = (p["type"], str(p["server"]).lower(), int(p["port"]), str(cred))
        if key in seen:
            continue
        seen.add(key)
        p["name"] = f"{p['name']} [uri{i}]"
        out.append(p)
    return out


def main() -> int:
    ap = argparse.ArgumentParser(description="URI → Clash 节点转换")
    ap.add_argument("--in", dest="inp", default="output/nodes.txt")
    ap.add_argument("--out", dest="out", default="runtime/uri_proxies.json")
    args = ap.parse_args()
    uris = [l.strip() for l in Path(args.inp).read_text(encoding="utf-8").splitlines() if l.strip()]
    proxies = convert_all(uris)
    Path(args.out).parent.mkdir(parents=True, exist_ok=True)
    Path(args.out).write_text(json.dumps(proxies, ensure_ascii=False, indent=1), encoding="utf-8")
    from collections import Counter
    print(f"共 {len(uris)} 条 URI → 转换成功 {len(proxies)} 个节点")
    print(Counter(p["type"] for p in proxies))
    return 0


if __name__ == "__main__":
    sys.exit(main())
