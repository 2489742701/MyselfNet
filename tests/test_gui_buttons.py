# -*- coding: utf-8 -*-
"""UI 版按钮行为矩阵: 每一个按钮『点了会发生什么、界面怎么反馈、状态怎么复位』。

已有 test_gui_clicks.py 覆盖测速主流程; 这里补齐其余按钮, 重点盯三类事故:
  * 点下去没反应 / 静默 return (旧 tkinter 版的"取消按钮被禁用、刷新不重测")
  * 点的过程中把别的按钮锁死, 结束后不复位
  * 成功/失败没有如实反馈 (日志、标签、进度条、按钮文案)

所有网络 / 子进程 / 系统集成全部替身, 不碰真实核心、注册表、计划任务和桌面。
"""
from __future__ import annotations

import threading
import time
from pathlib import Path

import pytest

import proxy_common as pc
import proxy_test as pt
import smart_tools

pytest.importorskip("PySide6")
import gui_classic as gui
from PySide6.QtWidgets import QMessageBox, QPushButton
from conftest import pump_until, wait_until
from test_gui_clicks import click_and_wait, flipped_network, logs, standard_network


@pytest.fixture()
def net(iso, fake_proxies, core):
    pc.write_config(pc.load_proxies(), "节点0")
    core.boot()
    return core


def btn(app, text_part: str) -> QPushButton:
    for b in app.findChildren(QPushButton):
        if text_part in b.text():
            return b
    raise AssertionError(f"找不到按钮: {text_part}")


def wait_idle(app, qapp, timeout: float = 10.0) -> bool:
    return pump_until(qapp, lambda: app._ops == 0 and not app._dl_running
                      and not app._fetch_running, timeout=timeout)


# ---------------------------------------------------------------- 测速按钮状态机
def test_speedtest_button_state_matrix(app, qapp, net, monkeypatch):
    """测速中: 只有「取消」「关闭代理」可用; 结束后全套按钮复位、文案还原。"""
    standard_network(net)
    started = threading.Event()
    release = threading.Event()
    orig = pt.run_test

    def slow(*a, **k):
        started.set()
        release.wait(5)
        return orig(*a, **k)

    monkeypatch.setattr(pt, "run_test", slow)
    try:
        app.btn_test.click()
        assert pump_until(qapp, started.is_set, timeout=5)
        assert app.btn_test.text() == "✕ 取消测速"
        assert app.btn_test.isEnabled() and app.btn_off.isEnabled()
        assert not app.btn_start.isEnabled(), "测速中不应允许再点启动代理"
        assert not app.btn_fetch.isEnabled()
        assert not app.btn_global.isEnabled()

        release.set()
        assert pump_until(qapp, lambda: not app._test_running and app._ops == 0, timeout=10)
        for b in (app.btn_start, app.btn_test, app.btn_off, app.btn_fetch, app.btn_global):
            assert b.isEnabled(), f"测速结束后按钮未复位: {b.text()}"
        assert app.btn_test.text() == "⚡ 测速选最优"
        assert app.test_bar.value() == 100
    finally:
        release.set()


# ---------------------------------------------------------------- 关闭代理
def test_off_button_stops_core_and_restores_system_proxy(app, qapp, net, monkeypatch):
    calls = []
    monkeypatch.setattr(gui, "set_system_proxy", lambda *a, **k: calls.append(a) or True)
    monkeypatch.setattr(gui, "stop_core", lambda: True)

    app.btn_off.click()
    assert wait_idle(app, qapp) is True
    assert calls and calls[0][0] is False, "必须先关系统代理再停核心"
    assert "已关闭代理" in logs(app)


# ---------------------------------------------------------------- 抓取节点
def test_fetch_button_success_and_failure(app, qapp, net, monkeypatch):
    import fetch_nodes

    seen = {}

    def fake_fetch(**kw):
        seen.update(kw)
        return {"_total_uris": 7, "_clash_nodes": 4}

    monkeypatch.setattr(fetch_nodes, "run_fetch", fake_fetch)
    app.btn_fetch.click()
    assert wait_idle(app, qapp) is True
    assert "抓取完成: 7 个 URI / 4 个 Clash 节点" in logs(app)
    assert app.btn_fetch.isEnabled()

    def boom(**kw):
        raise RuntimeError("网络断了")

    monkeypatch.setattr(fetch_nodes, "run_fetch", boom)
    app.btn_fetch.click()
    assert wait_idle(app, qapp) is True
    assert "抓取异常" in logs(app)
    assert app.btn_fetch.isEnabled(), "抓取失败后按钮必须可再点"


# ---------------------------------------------------------------- 使用选中节点
def test_use_selected_node_switches_route(app, qapp, net):
    standard_network(net)
    assert click_and_wait(app, qapp) is True
    app._live_route = "节点1"
    app._fill_nodes()
    assert app.tree.topLevelItemCount() >= 3

    from PySide6.QtCore import Qt
    item = app.tree.topLevelItem(1)          # 排第二 = 非当前线路的可用节点
    target = item.data(0, Qt.UserRole) or item.text(3).lstrip("★ ")
    assert target and target != app._live_route, "应选一条与当前线路不同的节点"
    app.tree.setCurrentItem(item)
    app.on_use_node()
    assert wait_until(lambda: net.current_node() == target, timeout=8), \
        f"点『使用选中节点』后应切到 {target}, 实际 {net.current_node()}"
    assert wait_until(lambda: pc.load_state().get("manual") is True, timeout=8), \
        "手动选线必须留下 manual 标记"
    st = pc.load_state()
    assert st["route"] == target and st["manual"] is True
    # 日志走 Qt 信号回界面线程, 必须泵事件循环才看得到
    assert pump_until(qapp, lambda: f"✓ 切换线路: {target}" in logs(app), timeout=8)

    # 未选中任何节点时: 静默不动 (不切组、不写 state)
    net.set_route("节点1")
    app.tree.clearSelection()
    app.tree.setCurrentItem(None)
    before = pc.load_state().get("route")
    sets_before = sum(1 for k, _ in net.log if k == "set_group")
    app.on_use_node()
    for _ in range(10):
        qapp.processEvents()
        time.sleep(0.01)
    assert pc.load_state().get("route") == before
    assert sum(1 for k, _ in net.log if k == "set_group") == sets_before


# ---------------------------------------------------------------- 添加自定义线路对话框
def test_add_route_dialog_opens_without_blocking(app, qapp, monkeypatch):
    opened = []
    monkeypatch.setattr(gui.QDialog, "exec", lambda self, *a, **k: opened.append(1) or 0)
    app.on_add_route()
    for _ in range(10):
        qapp.processEvents()
    assert opened, "点『＋ 添加自定义线路』应打开对话框 (离屏下不能阻塞)"


# ---------------------------------------------------------------- 下载 / 取消下载
def test_download_requires_core_and_reports_progress(app, qapp, net, monkeypatch):
    done = {}
    monkeypatch.setattr(smart_tools, "download_file",
                        lambda url, progress=None, cancel=None, **kw: (
                            done.setdefault("url", url),
                            progress and progress(1, 2, 4096),
                            Path(url).name))

    app._core_running = False
    app.ent_dl.setText("https://example.com/a.zip")
    app.btn_dl.click()
    for _ in range(10):
        qapp.processEvents()
    assert "url" not in done, "核心未运行不应发起下载"

    app._core_running = True
    app.btn_dl.click()
    assert pump_until(qapp, lambda: "✓ 下载完成" in app.lbl_dl.text(), timeout=5)
    assert done["url"] == "https://example.com/a.zip"
    assert app.dl_bar.value() == 100
    assert app.btn_dl_cancel.isHidden(), "下载结束后『取消下载』应收起"


def test_download_double_click_guarded_and_cancellable(app, qapp, net, monkeypatch):
    entered = threading.Event()
    release = threading.Event()

    def slow(url, progress=None, cancel=None, **kw):
        # 真实 download_file 会在阻塞中轮询 cancel; 替身保持同一语义
        entered.set()
        while not release.wait(0.1):
            if cancel is not None and cancel.is_set():
                raise InterruptedError()
        if cancel is not None and cancel.is_set():
            raise InterruptedError()
        return Path(url).name

    monkeypatch.setattr(smart_tools, "download_file", slow)
    app._core_running = True
    app.ent_dl.setText("https://example.com/big.iso")

    app.btn_dl.click()
    assert pump_until(qapp, entered.is_set, timeout=5)
    assert not app.btn_dl_cancel.isHidden(), "下载中必须出现『取消下载』"
    app.btn_dl.click()                       # 第二下: 必须被挡, 不能起两路
    assert pump_until(qapp, lambda: "已有下载在进行中" in logs(app), timeout=3)

    app.btn_dl_cancel.click()
    assert pump_until(qapp, lambda: "已取消" in app.lbl_dl.text(), timeout=5)
    release.set()
    assert wait_idle(app, qapp) is True


# ---------------------------------------------------------------- 全局代理
def test_global_proxy_ask_then_enable(app, qapp, net, monkeypatch):
    calls = []
    monkeypatch.setattr(gui, "get_system_proxy", lambda: {"enabled": False, "server": ""})
    monkeypatch.setattr(gui, "set_system_proxy", lambda *a, **k: calls.append(a) or True)
    monkeypatch.setattr(QMessageBox, "question",
                        staticmethod(lambda *a, **k: QMessageBox.No))

    app.btn_global.click()
    for _ in range(10):
        qapp.processEvents()
    assert calls == [], "用户点『否』不应改系统代理"

    monkeypatch.setattr(QMessageBox, "question",
                        staticmethod(lambda *a, **k: QMessageBox.Yes))
    app._core_running = True               # 核心在跑: 直接开全局, 不重启流程
    app.btn_global.click()
    for _ in range(10):
        qapp.processEvents()
    assert calls and calls[0][0] is True, "用户点『是』应开启系统代理"


# ---------------------------------------------------------------- 开机自启
def test_autostart_toggle_calls_launcher_and_logs(app, qapp, net, monkeypatch, tmp_path):
    import app_launcher
    asked = {}
    monkeypatch.setattr(app_launcher, "status",
                        lambda: {"autostart": False, "mode": "source"})
    monkeypatch.setattr(app_launcher, "desktop_dir", lambda: tmp_path)
    monkeypatch.setattr(app_launcher, "autostart_command", lambda *a, **k: r"C:\x\windoworld.exe --autostart")
    monkeypatch.setattr(app_launcher, "apply_actions",
                        lambda **kw: asked.update(kw) or {"installed": ""})

    # 显式固定初值再触发 —— 不能依赖运行环境上报的状态 (App 构造时读一次真实
    # status(); CI runner 与本地机器的读数可能不同, 会让 setChecked 无变化而不发 toggled)
    app.chk_autostart.blockSignals(True)
    app.chk_autostart.setChecked(False)
    app.chk_autostart.blockSignals(False)
    app.chk_autostart.setChecked(True)          # 明确"开启"
    assert pump_until(qapp, lambda: bool(asked), timeout=8) is True
    assert asked.get("autostart") is True
    assert "开机自启已开启" in logs(app), f"日志未反映开机自启开启: {logs(app)!r}"

    asked.clear()
    app.chk_autostart.setChecked(False)         # 明确"关闭"
    assert pump_until(qapp, lambda: bool(asked), timeout=8) is True
    assert asked.get("autostart") is False
    assert "开机自启已关闭" in logs(app), f"日志未反映开机自启关闭: {logs(app)!r}"


# ---------------------------------------------------------------- 桌面快捷方式
def test_shortcut_button_creates_desktop_and_start_menu(app, qapp, net, monkeypatch, tmp_path):
    import app_launcher
    asked = {}
    monkeypatch.setattr(app_launcher, "apply_actions",
                        lambda **kw: asked.update(kw) or
                        {"installed": "", "desktop": str(tmp_path / "windoworld.lnk")})

    app.on_make_shortcut()
    assert pump_until(qapp, lambda: bool(asked), timeout=8) is True
    assert asked.get("shortcut") is True and asked.get("start_menu") is True
    assert "桌面快捷方式已创建" in logs(app)


# ---------------------------------------------------------------- 浏览器打开
def test_open_url_normalizes_and_launches_via_proxy(app, qapp, net, monkeypatch, tmp_path):
    exe = tmp_path / "msedge.exe"
    exe.write_bytes(b"MZ")
    browser = {"name": "Edge", "exe": str(exe), "args": [], "browser": True,
               "isolated": False, "home": "https://www.google.com"}
    launched = []
    monkeypatch.setattr(smart_tools, "load_apps", lambda: [browser])
    monkeypatch.setattr(smart_tools, "launch_app",
                        lambda a, port, url: launched.append((a["name"], port, url)))
    app._core_running = True

    app.ent_url.setText("example.com/path")
    app.on_open_url()
    assert pump_until(qapp, lambda: bool(launched), timeout=5)
    assert launched[0] == ("Edge", 7890, "https://example.com/path")

    app.ent_url.setText("http://plain.example")
    app.on_open_url()
    assert pump_until(qapp, lambda: len(launched) >= 2, timeout=5)
    assert launched[-1][2] == "http://plain.example", "已有 scheme 的 URL 不该被改写"


# ---------------------------------------------------------------- 应用卡片
def test_app_cards_render_and_click(app, qapp, net, monkeypatch, tmp_path):
    exe = tmp_path / "tool.exe"
    exe.write_bytes(b"MZ")
    apps = [
        {"name": "Edge", "exe": str(tmp_path / "msedge.exe"), "args": [], "browser": True,
         "isolated": False, "home": "https://www.google.com"},
        {"name": "小工具", "exe": str(exe), "args": [], "browser": False,
         "isolated": True, "home": ""},
    ]
    (tmp_path / "msedge.exe").write_bytes(b"MZ")
    launched = []
    monkeypatch.setattr(smart_tools, "load_apps", lambda: apps)
    monkeypatch.setattr(smart_tools, "launch_app",
                        lambda a, port, url: launched.append(a["name"]))
    app._core_running = True

    for _ in range(5):
        qapp.processEvents()          # 让上一轮的 deleteLater 生效
    app._render_apps()
    widgets = [app.app_grid.itemAt(i).widget() for i in range(app.app_grid.count())]
    cards = [w for w in widgets if isinstance(w, QPushButton)
             and w.text().replace("\n", "") in ("🌍Edge", "🧩小工具")]
    assert len(cards) == 2, f"应渲染 2 张应用卡片, 实际 {len(cards)}"

    cards[1].click()                          # 点小工具
    assert pump_until(qapp, lambda: launched == ["小工具"], timeout=5)


# ---------------------------------------------------------------- 搜索防抖
def test_search_is_debounced(app, qapp, net, monkeypatch):
    standard_network(net)
    assert click_and_wait(app, qapp) is True
    app._fill_nodes()

    count = {"n": 0}
    orig = gui.App._fill_nodes

    def counted(self):
        count["n"] += 1
        return orig(self)

    monkeypatch.setattr(gui.App, "_fill_nodes", counted)

    app.ent_search.setText("节")
    for _ in range(10):
        qapp.processEvents()
        time.sleep(0.01)
    assert count["n"] == 0, "输入过程中不应立刻重建列表 (防抖)"

    time.sleep(0.45)
    for _ in range(20):
        qapp.processEvents()
        time.sleep(0.01)
    assert count["n"] >= 1, "停止输入 250ms 后应重建一次列表"
