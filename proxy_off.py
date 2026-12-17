#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
关闭代理
========
- 关闭 Windows 系统代理
- 停止 mihomo 核心

用法: python proxy_off.py [--keep-core]
"""

from __future__ import annotations

import argparse
import sys

from proxy_common import log, set_system_proxy, stop_core

try:
    sys.stdout.reconfigure(encoding="utf-8")
except Exception:
    pass


def main() -> int:
    ap = argparse.ArgumentParser(description="关闭代理")
    ap.add_argument("--keep-core", action="store_true", help="只关系统代理, 保留核心运行")
    args = ap.parse_args()
    set_system_proxy(False)
    if not args.keep_core:
        stop_core()
    return 0


if __name__ == "__main__":
    sys.exit(main())
