# -*- coding: utf-8 -*-
"""打包产物自检: HTTPS/SSL 可用 + 打包配置固定使用 Python 自带的 OpenSSL DLL。

根因回归: 构建机 PATH 上 Git for Windows 的 libssl-3-x64.dll 与 Python 3.13 的
_ssl.pyd 要的那份同名不同版 → 打包版 GUI exe 里 `import _ssl` 失败 →
requests 的 HTTPS 全部报 "Can't connect to HTTPS URL because the SSL module is not
available" → 界面永远显示 "✗ Google 不可达"、下载测速全是 0;
而 CLI 版 (没打进 PySide6, 依赖扫描收到的是对的 DLL) 一切正常。
"""
from __future__ import annotations

from pathlib import Path

import app_launcher
import proxy_common as pc
import windoworld_cli as cli

ROOT = Path(__file__).resolve().parent.parent


def test_ssl_available_in_current_env():
    assert pc.ssl_available() is True


def test_app_launcher_selfcheck_reports_https_ok(capsys):
    info = app_launcher.selfcheck()
    assert "frozen" in info and "python" in info and "openssl" in info
    assert str(info.get("https", "")).startswith("ok"), info
    assert str(info.get("ui", "")).startswith("gui_coffee ok"), info   # 新前端 import 正常
    rc = app_launcher.main(["--selfcheck"])
    out = capsys.readouterr().out
    assert rc == 0 and "https" in out and "ok" in out, out


def test_cli_selfcheck_command(capsys):
    assert cli.main(["selfcheck"]) == 0
    out = capsys.readouterr().out
    assert "HTTPS/SSL" in out and "正常" in out, out


def test_specs_pin_own_openssl_dlls():
    """打包配置必须显式带上 Python 自带的 libssl/libcrypto (别被 PATH 上 Git 的 DLL 顶掉)。"""
    for name in ("windoworld_gui.spec", "windoworld_cli.spec"):
        src = (ROOT / name).read_text(encoding="utf-8")
        assert "binaries=_own_openssl_dlls()" in src, name
        assert "libssl-3" in src and "libcrypto-3" in src, name
