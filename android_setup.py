#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
安卓端接入: 订阅交付 + 存活过滤 + 每日自动更新计划
=================================================
安卓端方案 (不自己写 App, 用现成的 SFA = sing-box for Android):
  1. GitHub Actions 每天 08:30 抓节点 → alive-test 出存活表 (已有)
  2. 新增 job: 从存活节点生成 sing-box 订阅配置 android/sfa_subscription.json
     (只含存活的节点 + BEST 自动测速组, SFA 里"从剪贴板/URL 导入"即可用)
  3. 提交到仓库 → 手机 SFA 用 raw URL 订阅, 每天自动更新
  4. SFA 自带核心 (sing-box), 无需额外下载核心

本地工具:
  python android_setup.py --gen      # 本地直接生成订阅 (立即用, 不等 Actions)
  python android_setup.py --guide    # 打印手机端配置步骤
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

from proxy_common import log, load_proxies, load_state

try:
    sys.stdout.reconfigure(encoding="utf-8")
except Exception:
    pass

ROOT = Path(__file__).resolve().parent
OUT = ROOT / "output"
ALIVE_FILE = OUT / "alive_nodes.json"
SFA_FILE = OUT / "sfa_subscription.json"
SFA_URL_TEMPLATE = "https://raw.githubusercontent.com/2489742701/MyselfNet/master/output/sfa_subscription.json"
SFA_APK_URL = "https://github.com/SagerNet/sing-box/releases/download/v1.12.14/SFA-1.12.14-universal.apk"
SFA_APK_MIRROR = "https://ghproxy.net/https://github.com/SagerNet/sing-box/releases/download/v1.12.14/SFA-1.12.14-universal.apk"


def _proxy_key(p: dict) -> tuple:
    cred = p.get("uuid") or p.get("password") or p.get("private-key") or p.get("auth-str") or ""
    return (str(p.get("type")), str(p.get("server", "")).lower(), int(p.get("port") or 0), str(cred))


def _tls(p: dict) -> dict | None:
    """Clash 节点 → sing-box tls 对象; 无 TLS 返回 None。

    hysteria / hysteria2 / trojan / tuic 协议本身强制 TLS (clash 节点里可能没写 tls: true),
    所以这些类型一律补上 tls 对象, 否则 sing-box 校验报 "TLS required"。
    """
    reality = p.get("reality-opts")
    typ = str(p.get("type") or "").lower()
    tls_on = bool(p.get("tls")) or bool(reality) or typ in ("hysteria", "hysteria2", "trojan", "tuic")
    if not tls_on:
        return None
    t: dict = {"enabled": True}
    sni = p.get("sni") or p.get("servername") or p.get("host")
    if sni:
        t["server_name"] = sni
    if p.get("skip-cert-verify"):
        t["insecure"] = True
    alpn = p.get("alpn")
    if alpn:
        t["alpn"] = alpn if isinstance(alpn, list) else [alpn]
    fp = p.get("client-fingerprint")
    if fp:
        # sing-box 的 uTLS 指纹集合有限; 未知/unsafe 之类的值去掉, 避免整个配置校验失败
        if str(fp).lower() in ("chrome", "firefox", "edge", "safari", "360", "qq",
                               "ios", "android", "random", "randomized"):
            t["utls"] = {"enabled": True, "fingerprint": str(fp).lower()}
    if isinstance(reality, dict) and reality.get("public-key"):
        t["reality"] = {"enabled": True, "public_key": reality.get("public-key", ""),
                        "short_id": reality.get("short-id", "")}
    return t


def _transport(p: dict):
    """Clash 节点 → sing-box transport 对象; 无传输层返回 None, 不支持返回 False。"""
    net = str(p.get("network") or "").lower()
    if not net or net in ("tcp", "raw"):
        return None
    if net == "ws":
        o = p.get("ws-opts") or {}
        t: dict = {"type": "ws", "path": o.get("path", "/")}
        headers = o.get("headers")
        if isinstance(headers, dict) and headers:
            t["headers"] = headers
        return t
    if net == "grpc":
        o = p.get("grpc-opts") or {}
        return {"type": "grpc", "service_name": o.get("grpc-service-name", "")}
    if net == "h2":
        o = p.get("h2-opts") or {}
        t = {"type": "http", "path": o.get("path", "/")}
        if o.get("host"):
            t["host"] = o["host"] if isinstance(o["host"], list) else [o["host"]]
        return t
    if net == "httpupgrade":
        o = p.get("http-opts") or {}
        t = {"type": "httpupgrade", "path": o.get("path", "/")}
        if o.get("headers"):
            t["headers"] = o["headers"]
        return t
    if net == "xhttp":
        return False  # sing-box 不支持 xhttp
    return False


def clash_to_singbox(p: dict, tag: str) -> dict | None:
    """把 Clash(mihomo) 节点转换为 sing-box outbound; 不支持返回 None。"""
    typ = str(p.get("type") or "").lower()
    server = p.get("server")
    port = p.get("port")
    if not server or not port:
        return None
    out: dict = {"tag": tag, "server": server, "server_port": int(port)}
    if typ == "ss":
        out.update({"type": "shadowsocks", "method": p.get("cipher"), "password": p.get("password", "")})
        plugin = p.get("plugin")
        if plugin:
            out["plugin"] = plugin
            opts = p.get("plugin-opts") or {}
            if plugin == "obfs":
                out["plugin_opts"] = f"obfs={opts.get('mode', 'http')};obfs-host={opts.get('host', '')}"
            elif plugin in ("v2ray-plugin", "xray-plugin"):
                parts = [f"mode={opts.get('mode', 'websocket')}"]
                if opts.get("tls"):
                    parts.append("tls")
                if opts.get("host"):
                    parts.append(f"host={opts['host']}")
                if opts.get("path"):
                    parts.append(f"path={opts['path']}")
                out["plugin_opts"] = ";".join(parts)
    elif typ == "vmess":
        out.update({"type": "vmess", "uuid": p.get("uuid"), "alter_id": int(p.get("alterId") or 0),
                    "security": p.get("cipher") or "auto"})
    elif typ == "vless":
        out.update({"type": "vless", "uuid": p.get("uuid")})
        if p.get("flow"):
            out["flow"] = p["flow"]
        pe = str(p.get("packet-encoding") or "").lower()
        # sing-box 只认 packetaddr / xudp; "none" 等值会导致校验 panic
        if pe in ("packetaddr", "xudp"):
            out["packet_encoding"] = pe
    elif typ == "trojan":
        out.update({"type": "trojan", "password": p.get("password", "")})
    elif typ == "hysteria2":
        out.update({"type": "hysteria2", "password": p.get("password", "")})
        if p.get("up"):
            out["up_mbps"] = _int(p["up"], 20)
        if p.get("down"):
            out["down_mbps"] = _int(p["down"], 100)
        if p.get("obfs"):
            out["obfs"] = {"type": p["obfs"], "password": p.get("obfs-password", "")}
    elif typ == "hysteria":
        out.update({"type": "hysteria", "auth_str": p.get("auth-str", ""),
                    "up_mbps": _int(p.get("up"), 10), "down_mbps": _int(p.get("down"), 50)})
    elif typ == "tuic":
        out.update({"type": "tuic", "uuid": p.get("uuid"), "password": p.get("password", "")})
        if p.get("congestion-controller"):
            out["congestion_control"] = p["congestion-controller"]
        if p.get("udp-relay-mode"):
            out["udp_relay_mode"] = p["udp-relay-mode"]
    elif typ in ("socks5", "socks"):
        out.update({"type": "socks"})
        if p.get("username"):
            out["username"] = p["username"]
        if p.get("password"):
            out["password"] = p["password"]
    elif typ == "http":
        out.update({"type": "http"})
        if p.get("username"):
            out["username"] = p["username"]
        if p.get("password"):
            out["password"] = p["password"]
    elif typ == "anytls":
        out.update({"type": "anytls", "password": p.get("password", "")})
    elif typ == "wireguard":
        return None  # sing-box 1.11+ 已弃用 legacy wireguard outbound, 直接跳过
    else:
        return None
    tls = _tls(p)
    if tls:
        out["tls"] = tls
    tr = _transport(p)
    if tr is False:
        return None
    if tr:
        out["transport"] = tr
    return out


def _int(v, default: int) -> int:
    try:
        return int(float(v))
    except Exception:
        return default


def build_sfa_config(proxies: list[dict]) -> dict:
    """从 Clash proxies 生成 SFA 可导入的 sing-box 配置 (selector + urltest)。"""
    tags: list[str] = []
    seen: set[str] = set()
    outbounds: list[dict] = []
    for p in proxies:
        tag = str(p.get("name") or f"{p.get('type')}-{len(tags)}")
        base, i = tag, 2
        while tag in seen:
            tag = f"{base} #{i}"
            i += 1
        o = clash_to_singbox(p, tag)
        if not o:
            continue
        seen.add(tag)
        outbounds.append(o)
        tags.append(tag)
    if not tags:
        raise ValueError("没有可写入订阅的节点")
    auto_tags = tags[:120]
    return {
        "log": {"level": "warn", "timestamp": True},
        "outbounds": [
            {"type": "selector", "tag": "PROXY", "outbounds": ["AUTO"] + tags,
             "default": "AUTO", "interrupt_exist_connections": False},
            {"type": "urltest", "tag": "AUTO", "outbounds": auto_tags,
             "url": "https://www.google.com/generate_204",
             "interval": "10m", "tolerance": 50},
        ] + outbounds,
        "route": {
            "rules": [
                {"action": "sniff"},
                {"protocol": "dns", "action": "hijack-dns"},
                {"ip_is_private": True, "outbound": "direct"},
            ],
            "final": "PROXY",
            "auto_detect_interface": True,
        },
        "experimental": {
            "cache_file": {"enabled": True},
            "clash_api": {"external_controller": "127.0.0.1:9090", "default_mode": "rule"},
        },
    }


def load_alive_names() -> list[str] | None:
    """读取 GitHub 端存活表, 返回存活的节点名列表; 没有则 None。"""
    if not ALIVE_FILE.exists():
        return None
    try:
        d = json.loads(ALIVE_FILE.read_text(encoding="utf-8"))
        return [a["name"] for a in d.get("alive", [])]
    except Exception:
        return None


def gen_subscription(use_alive: bool = True) -> dict:
    """生成本地订阅文件; use_alive=True 时只用 GitHub 存活表里的节点。"""
    proxies = load_proxies()
    if not proxies:
        raise ValueError("没有可用节点, 先运行 fetch_nodes.py")
    alive = load_alive_names() if use_alive else None
    used = 0
    if alive:
        alive_set = set(alive)
        filtered = [p for p in proxies if p["name"] in alive_set]
        if filtered:
            proxies = filtered
            used = len(filtered)
            log(f"按 GitHub 存活表过滤: {len(alive_set)} 存活 → 匹配到本地 {used} 个节点")
        else:
            log("存活表与本地节点无交集, 使用全部节点")
    cfg = build_sfa_config(proxies)
    SFA_FILE.write_text(json.dumps(cfg, ensure_ascii=False, indent=1), encoding="utf-8")
    summary = {"updated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
               "nodes": len(proxies), "filtered_by_alive": bool(alive) and used > 0}
    (OUT / "sfa_subscription_meta.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    log(f"安卓订阅已生成: {SFA_FILE}  ({len(proxies)} 个节点)")
    return summary


def download_sfa_apk(dest: Path | None = None) -> Path:
    """下载 SFA-*.apk (安卓端 sing-box 客户端), 先走镜像再直连。"""
    dest = dest or (ROOT / "android" / "SFA-universal.apk")
    dest.parent.mkdir(parents=True, exist_ok=True)
    import requests
    for url in (SFA_APK_MIRROR, SFA_APK_URL):
        try:
            log(f"下载 SFA: {url[:70]}…")
            r = requests.get(url, headers={"User-Agent": "Mozilla/5.0"}, timeout=300)
            if r.status_code == 200 and r.content[:2] == b"PK":
                dest.write_bytes(r.content)
                log(f"SFA 安卓客户端已下载: {dest}  ({len(r.content) / 1048576:.1f} MB)")
                return dest
            log(f"  HTTP {r.status_code}, 跳过")
        except Exception as e:
            log(f"  失败: {type(e).__name__}: {str(e)[:60]}")
    raise RuntimeError("SFA 下载失败 (两个源都不可达)")


def print_guide() -> None:
    print("""
================ 安卓端接入指南 (SFA = sing-box for Android) ================

一、装客户端 (二选一)
  A. 把  android/SFA-universal.apk  传到手机安装 (python android_setup.py --apk 自动下载)
  B. 手机应用商店/ releases 页自行下载 SFA

二、导入订阅 (每天自动更新, 无需手动)
  1. 打开 SFA → 配置(Configuration) → 右上角 + → 类型选 URL
  2. 名称: MyselfNet
     URL : %s
  3. 保存 → 回主界面选中该配置 → 点启动 (▶)

三、使用
  - 默认 PROXY 组 = AUTO (自动选延迟最低的存活节点), SFA 每 10 分钟自动复测
  - 想手动挑: 主界面 → 群组 → PROXY → 点任意节点
  - 每天北京时间 08:30 / 20:30 GitHub Actions 自动抓新节点+测活并更新这个 URL,
    SFA 侧会拉到最新订阅 (或在 SFA 里下拉刷新)

四、每日自动 (手机端)
  - SFA 支持"按需连接/始终开启 VPN"系统设置; 订阅更新在打开 App 时自动拉取
  - 电脑端每天自动更新订阅内容, 手机端只需每天打开一次 SFA (或常驻)
============================================================================
""" % SFA_URL_TEMPLATE)


def main() -> int:
    ap = argparse.ArgumentParser(description="安卓端 (SFA) 接入工具")
    ap.add_argument("--gen", action="store_true", help="生成本地订阅 sfa_subscription.json")
    ap.add_argument("--apk", action="store_true", help="下载 SFA 安卓客户端 APK")
    ap.add_argument("--guide", action="store_true", help="打印手机配置步骤")
    ap.add_argument("--no-alive", action="store_true", help="生成订阅时不按存活表过滤")
    args = ap.parse_args()
    if args.gen:
        gen_subscription(use_alive=not args.no_alive)
        return 0
    if args.apk:
        download_sfa_apk()
        return 0
    if args.guide:
        print_guide()
        return 0
    ap.print_help()
    return 0


if __name__ == "__main__":
    sys.exit(main())
