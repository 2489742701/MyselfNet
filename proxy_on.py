#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
启动代理 (默认只开本机代理端口, 不改系统代理)
============================================
- 启动 mihomo 核心, 监听 127.0.0.1:7890 (HTTP/SOCKS5)
- PROXY 组切到 BEST 组 (测速选出的最优线路)
- 验证 Google 连通性
- 只有显式加 --system 才会开启全局系统代理 (会先备份原设置, 用 --off 可恢复)

用法:
  python proxy_on.py            # 只开本机代理端口 (推荐, 不影响系统网络)
  python proxy_on.py --system   # 同时开启全局系统代理
  python proxy_on.py --off      # 关闭系统代理 (保留核心)
"""

from __future__ import annotations

import argparse
import sys
import time

from proxy_common import (
    MIXED_PORT, check_google_via_proxy, load_proxies, load_state, log,
    set_group, set_system_proxy, start_core, write_config,
)

try:
    sys.stdout.reconfigure(encoding="utf-8")
except Exception:
    pass


def main() -> int:
    ap = argparse.ArgumentParser(description="启动代理 (默认只开本机端口)")
    ap.add_argument("--system", action="store_true", help="开启全局系统代理")
    ap.add_argument("--off", action="store_true", help="关闭系统代理 (保留核心)")
    args = ap.parse_args()

    if args.off:
        set_system_proxy(False)
        return 0

    proxies = load_proxies()
    if not proxies:
        log("!! 没有可用节点, 先运行 python fetch_nodes.py 再 python proxy_test.py")
        return 1
    state = load_state()
    names = [p["name"] for p in proxies]
    best = state.get("best") if state.get("best") in names else names[0]
    if state.get("best") not in names:
        log("!! 尚未测速 (或最优节点已失效), 先运行 python proxy_test.py; 暂用第一个节点")
    write_config(proxies, best)
    if not start_core():
        return 1
    set_group("BEST", best)
    set_group("PROXY", "BEST")
    log(f"当前线路: {best} (延迟 {state.get('best_delay', '?')}ms)")
    log(f"本机代理端口: 127.0.0.1:{MIXED_PORT} (HTTP/SOCKS5)")

    if args.system:
        set_system_proxy(True)
    ok = False
    for _ in range(3):
        if check_google_via_proxy(MIXED_PORT):
            ok = True
            break
        time.sleep(1)
    if ok:
        log("✓ Google 连通正常")
        return 0
    log("✗ Google 连通失败 — 该线路可能已失效, 建议重新运行 python proxy_test.py")
    return 2


if __name__ == "__main__":
    sys.exit(main())
