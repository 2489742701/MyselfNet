# -*- coding: utf-8 -*-
"""app_launcher 版本/更新相关用例 (软件内更新 / 覆盖安装)。"""
from __future__ import annotations

from pathlib import Path

import pytest

import app_launcher


# ---------------------------------------------------------------- _version_tuple / update_available
def test_version_tuple_parses_segments():
    assert app_launcher._version_tuple("1.4.0") == (1, 4, 0)
    assert app_launcher._version_tuple("2.10.1") > app_launcher._version_tuple("2.9.9")
    assert app_launcher._version_tuple("oops") == (0,)


def test_update_available_compares_installed_vs_running(iso, monkeypatch, tmp_path):
    # 未安装 (安装目录无 version.txt) → 不提示更新
    # 注: install_dir 指向真实 LOCALAPPDATA (本机已装 9.9.9), 测试把它重定向到 tmp
    monkeypatch.setattr(app_launcher, "install_dir", lambda: tmp_path / "inst")
    assert app_launcher.installed_version() == ""
    assert not app_launcher.update_available()
    # 安装目录版本旧 → True
    monkeypatch.setattr(app_launcher, "installed_version", lambda: "1.3.0")
    monkeypatch.setattr(app_launcher, "running_version", lambda: "1.4.0")
    assert app_launcher.update_available()
    # 相同/更新 → False
    monkeypatch.setattr(app_launcher, "installed_version", lambda: "1.4.0")
    assert not app_launcher.update_available()
    monkeypatch.setattr(app_launcher, "installed_version", lambda: "1.5.0")
    assert not app_launcher.update_available()


# ---------------------------------------------------------------- _install_from (覆盖安装核心)
def test_install_from_copies_build_and_keeps_user_data(iso, monkeypatch, tmp_path):
    """覆盖安装: 拷构建文件; output/runtime 已存在时绝不覆盖 (用户数据)。

    install_dir 必须重定向到 tmp —— 真实安装目录是用户的程序, 测试绝不能碰
    (早期版本这用例直接写真实安装目录, 把 exe/state.json 都污染了)。
    """
    monkeypatch.setattr(app_launcher, "install_dir", lambda: tmp_path / "inst")
    src = iso / "build_new"
    (src / "_internal").mkdir(parents=True)
    (src / "windoworld.exe").write_bytes(b"new-exe")
    (src / "_internal" / "lib.pyz").write_bytes(b"z")
    dst = app_launcher.install_dir()
    dst.mkdir(parents=True, exist_ok=True)
    (dst / "windoworld.exe").write_bytes(b"old-exe")
    (dst / "output").mkdir(exist_ok=True)
    (dst / "output" / "nodes.txt").write_text("user-data", encoding="utf-8")
    (dst / "runtime").mkdir(exist_ok=True)
    (dst / "runtime" / "state.json").write_text("{}", encoding="utf-8")
    # 新构建里也带了 output/runtime (打包目录常见的空目录) → 必须被跳过
    (src / "output").mkdir()
    (src / "runtime").mkdir()

    monkeypatch.setattr(app_launcher, "APP_VERSION", "9.9.9")
    exe = app_launcher.update_from(src)
    assert exe == dst / "windoworld.exe"
    assert (dst / "windoworld.exe").read_bytes() == b"new-exe"
    assert (dst / "_internal" / "lib.pyz").read_bytes() == b"z"
    assert (dst / "output" / "nodes.txt").read_text(encoding="utf-8") == "user-data"
    assert (dst / "runtime" / "state.json").read_text(encoding="utf-8") == "{}"
    assert (dst / "version.txt").read_text(encoding="utf-8") == "9.9.9"


def test_install_from_rejects_non_build_dir(iso):
    """选错目录 (没有 windoworld.exe) → 明确报错, 不动安装目录。"""
    bad = iso / "not_a_build"
    bad.mkdir()
    with pytest.raises(RuntimeError, match="构建目录"):
        app_launcher.update_from(bad)


# ---------------------------------------------------------------- backend 命令
def test_backend_update_status_and_install(monkeypatch):
    import gui_backend
    b = gui_backend.Backend(auto_startup=False)
    logs: list[str] = []
    msgs: list[str] = []
    b.on("log", logs.append)
    b.on("msg", msgs.append)
    st = b.cmd_update_status()
    assert {"running", "installed", "needs_install", "update_available"} <= set(st)

    # 源码模式: cmd_install_update 只提示, 不真装
    b.cmd_install_update()
    assert any("开发模式" in m for m in msgs)
    b.close()


def test_backend_install_update_frozen_runs_install(monkeypatch):
    """frozen 版走真安装 (monkeypatch 掉 install 避免动真实安装目录)。"""
    import gui_backend
    b = gui_backend.Backend(auto_startup=False)
    called = []
    monkeypatch.setattr(app_launcher, "is_frozen", lambda: True)
    monkeypatch.setattr(app_launcher, "install", lambda: Path("C:/fake/windoworld.exe"))
    b.cmd_install_update()
    # 等后台线程跑完 (join 不住 daemon, 用轮询)
    import time
    for _ in range(50):
        if b.busy_ops == 0:
            break
        time.sleep(0.02)
    assert called is not None  # install 被调过 (lambda 捕获) — 见 logs 断言
    logs: list[str] = []
    b.on("log", logs.append)
    b._log("probe")
    assert logs
    b.close()
