# -*- coding: utf-8 -*-
"""真实网络探测 (默认跳过, 手动运行: `pytest -m live tests/test_live_network.py`)。

只做只读探测: 不启动/停止核心、不改系统代理、不修改任何设置。
本机 7890 没有代理在监听时直接 skip。
"""
from __future__ import annotations

import socket

import pytest

pytestmark = pytest.mark.live

GOOGLE_204 = "https://www.google.com/generate_204"
LOOPBACK = ("127.0.0.1", 7890)


def _port_open(host: str, port: int) -> bool:
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    s.settimeout(0.5)
    try:
        return s.connect_ex((host, port)) == 0
    finally:
        s.close()


def test_live_google_via_local_mixed_port():
    if not _port_open(*LOOPBACK):
        pytest.skip("本机 127.0.0.1:7890 没有代理在监听 (核心未运行), 跳过真实网络探测")
    import requests
    proxy = "http://127.0.0.1:7890"
    try:
        r = requests.get(GOOGLE_204, timeout=10, allow_redirects=False,
                         proxies={"http": proxy, "https": proxy})
    except Exception as e:                        # noqa: BLE001
        pytest.fail(f"经本机代理访问 Google 失败: {type(e).__name__}: {e}")
    assert r.status_code in (200, 204), f"Google 返回 {r.status_code}"