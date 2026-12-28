# -*- coding: utf-8 -*-
"""桌面版 vs CLI 版: 关键路径必须一致 (同一个后端 / 同一条选线规则 / 同一套挂载语义)。

两边的差异只应在"外壳": CLI 是 console=True 的控制台程序, 桌面版是 console=False
的窗口程序。凡是选线路 / 测速 / 挂载 / 启动核心的逻辑, 两边必须选出同一条线路。
"""
from __future__ import annotations

import os

import pytest

import proxy_common as pc
import proxy_test as pt
import smart_tools
import windoworld_cli as cli
pytest.importorskip("PySide6")   # 没有 Qt 的环境 (如 CI) 自动跳过 GUI 用例
import windoworld_gui as gui
from conftest import pump_until


@pytest.fixture()
def net(iso, fake_proxies, core):
    pc.write_config(pc.load_proxies(), "节点0")
    core.boot()
    return core


def _run_cli(argv, capsys):
    """调 CLI 的真入口; CLI 内部会 os.chdir(ROOT), 测完必须切回来。"""
    cwd = os.getcwd()
    try:
        rc = cli.main(argv)
    finally:
        os.chdir(cwd)
    out = capsys.readouterr().out
    return rc, out


def test_cli_test_and_gui_test_pick_the_same_best(net, qapp, no_modal, capsys, iso, monkeypatch):
    """同一份网络状态: CLI `test` 与桌面版点「测速选最优」选出同一条最优线路。"""
    net.set_delays({"节点0": (900, None), "节点1": (300, 400), "节点2": (500, 600)})
    net.set_speed({"节点1": 4, "节点2": 1})

    rc, out = _run_cli(["test"], capsys)
    assert rc == 0, out
    best_cli = pc.load_state()["best"]
    assert best_cli == "节点1" and net.current_node() == "节点1", "默认按延迟最低选 → 节点1(300ms)" 

    # 把状态重置成"还没测过", 换桌面版用同样的网络再选一次
    pc.update_state(best="", route="", mounted_result_id="", mounted_best_at="")
    net.set_route("节点0")
    calls = []
    monkeypatch.setattr(pt, "run_test", (lambda orig: (lambda *a, **k: (calls.append(k), orig(*a, **k))[1]))(pt.run_test))

    from PySide6.QtWidgets import QPushButton
    from PySide6.QtWidgets import QApplication
    app = gui.App(auto=False)
    try:
        app.btn_test.click()
        assert pump_until(qapp, lambda: not app._test_running and app._ops == 0, timeout=15)
        best_gui = pc.load_state()["best"]
        assert calls and calls[0].get("mount") is True, "桌面版测速也必须带挂载"
    finally:
        app._closing.set()
        app.deleteLater()
        for _ in range(5):
            qapp.processEvents()

    assert best_gui == best_cli == "节点1"
    assert net.current_node() == "节点1"


def test_cli_start_and_gui_start_share_resolve_start_route(net, qapp, no_modal, monkeypatch, capsys):
    """启动选线: CLI `start` 与桌面版「启动代理」都必须走 resolve_start_route, 选出同一条。"""
    seen = []
    orig = pt.resolve_start_route

    def spy(names):
        res = orig(names)
        seen.append(res[0])
        return res

    monkeypatch.setattr(pt, "resolve_start_route", spy)

    # 准备: 最新一轮结果的最优是 节点2, 但还没挂载 (pending)
    pt._atomic_write_json(pt.RESULT_FILE, {
        "updated_at": "2026-12-27 12:00:00", "result_id": "rid-parity-1",
        "total": 3, "google_ok": 3, "github_ok": 2, "both_ok": 2,
        "best": {"name": "节点2", "tags": ["G", "H"], "delay_G": 450, "delay_H": 500},
        "results": [{"name": n, "id": f"id-{n}", "ok": n == "节点2",
                     "tags": ["G", "H"] if n == "节点2" else [],
                     "delay_G": 450 if n == "节点2" else None,
                     "delay_H": 500 if n == "节点2" else None, "tested": True}
                    for n in ("节点0", "节点1", "节点2")],
    })
    pc.set_route_state("节点0", manual=True)
    net.set_route("节点0")

    rc, out = _run_cli(["start"], capsys)
    assert rc == 0, out
    assert seen and seen[-1] == "节点2", "CLI 启动必须用未挂载的最新最优顶替旧线路"
    assert net.current_node() == "节点2"
    st = pc.load_state()
    assert st["route"] == "节点2" and st["mounted_result_id"] == "rid-parity-1"

    # 同样的 pending 场景再来一次, 这次走桌面版「启动代理」
    pc.update_state(mounted_result_id="", mounted_best_at="")
    pc.save_state({"route": "节点0", "manual": True})
    net.set_route("节点0")
    seen.clear()

    app = gui.App(auto=False)
    try:
        app.btn_start.click()
        assert pump_until(qapp, lambda: app._ops == 0 and net.current_node() == "节点2", timeout=15)
        assert seen and seen[-1] == "节点2", "桌面版启动必须走同一个 resolve_start_route"
        assert pc.load_state()["mounted_result_id"] == "rid-parity-1"
    finally:
        app._closing.set()
        app.deleteLater()
        for _ in range(5):
            qapp.processEvents()


def test_cli_start_warns_when_foreign_core_detected(net, capsys, monkeypatch):
    """另一个副本的核心占着 9090 (secret 不同) → CLI start 必须提示, 而不是静默互抢。"""
    monkeypatch.setattr(pc, "detect_foreign_core", lambda: True)
    rc, out = _run_cli(["start"], capsys)
    assert rc == 0, out
    assert "另一个 windoworld 副本" in out and "同时使用会互抢线路" in out


def test_cli_test_reports_exit_failover(net, capsys):
    """CLI test 也做真实出网复核: 测速最优不可达时自动换线并在输出里说明。"""
    net.set_delays({"节点0": (900, None), "节点1": (300, 400), "节点2": (500, 600)})
    net.set_speed({"节点1": 4, "节点2": 1})
    net.set_exit({"节点1": False, "节点2": True})
    rc, out = _run_cli(["test"], capsys)
    assert rc == 0, out
    assert net.current_node() == "节点2"
    assert "已自动换到" in out
    st = pc.load_state()
    assert st["best"] == "节点1" and st["route"] == "节点2"


def test_cli_app_launch_auto_starts_core_while_gui_checks_real_state(net, qapp, no_modal, monkeypatch, tmp_path):
    """启动应用的"核心就绪判断": CLI 会现查并自动拉起核心, 桌面版也必须现查真实状态。

    (旧桌面版只看 3 秒轮询缓存 `_core_running`: 刚启动代理/自动启动后的几秒内
     点 Edge 会被拒绝。两边行为不一致 → 用户说"CLI 正常, 桌面版有问题"。)
    """
    # CLI: core_running() 为 False → _ensure_core 自动调 _start_proxy 拉起核心
    started = []
    monkeypatch.setattr(cli, "core_running", lambda: False)
    monkeypatch.setattr(cli, "_start_proxy", lambda verify=True, system=False: (started.append(verify), (True, True))[1])
    assert cli._ensure_core() is True
    assert started == [False], "CLI app launch 会在核心没跑时自动启动核心"

    # 桌面版: 核心实际在线 (FakeCore 200) 但缓存是 False → 也必须能拉起应用
    exe = tmp_path / "msedge.exe"
    exe.write_bytes(b"MZ")
    edge = {"name": "Edge", "exe": str(exe), "args": [], "browser": True,
            "isolated": False, "home": "https://www.google.com"}
    launched = []
    monkeypatch.setattr(smart_tools, "launch_app", lambda a, port, url: launched.append(a["name"]))
    app = gui.App(auto=False)
    try:
        app._core_running = False
        app.on_launch_app(edge)
        assert pump_until(qapp, lambda: launched == ["Edge"], timeout=5)
    finally:
        app._closing.set()
        app.deleteLater()
        for _ in range(5):
            qapp.processEvents()
