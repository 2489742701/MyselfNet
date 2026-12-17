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


def load_alive_names() -> list[str] | None:
    """读取 GitHub 端存活表, 返回存活的节点名列表; 没有则 None。"""
    if not ALIVE_FILE.exists():
        return None
    try:
        d = json.loads(ALIVE_FILE.read_text(encoding="utf-8"))
        return [a["name"] for a in d.get("alive", [])]
    except Exception:
        return None


def build_sfa_config(proxies: list[dict]) -> dict:
    """从 proxies 生成 SFA 可导入的 sing-box 配置 (selector + urltest)。"""
    tags: list[str] = []
    seen: set[str] = set()
    outbounds: list[dict] = []
    for p in proxies:
        tag = str(p.get("name") or f"{p.get('type')}-{len(tags)}")
        base, i = tag, 2
        while tag in seen:
            tag = f"{base} #{i}"
            i += 1
        seen.add(tag)
        p = dict(p)
        p["tag"] = tag
        p.pop("name", None)
        outbounds.append(p)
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
             "interval": "10m", "tolerance": 50, "idle-timeout": "30m"},
        ] + outbounds,
        "route": {
            "rules": [
                {"action": "sniff"},
                {"protocol": "dns", "action": "hijack"},
                {"ip_is_private": True, "outbound": "direct"},
            ],
            "final": "PROXY",
            "auto_detect_interface": True,
        },
        "experimental": {
            "cache_file": {"enabled": True, "store_fakeurl": True},
            "clash_api": {"external_controller": "127.0.0.1:9090", "default_mode": "rule"},
        },
    }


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
