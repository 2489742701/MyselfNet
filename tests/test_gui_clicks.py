# -*- coding: utf-8 -*-
"""前端点击切换测试 (离屏 Qt + FakeCore): 直接点真实按钮, 走真实 run_test。

覆盖用户报障的每一条:
  * 第一次点「⚡ 测速选最优」→ 真测速 → 挂到最优
  * 第二次再点 → 重新测速 → 真的切到新最优 (不卡在上一个节点)
  * 测速中再点同一按钮 = 取消 (不叠第二轮, 按钮状态必须复位)
  * 测速异常不能把按钮/状态机锁死
  * 「⟳ 重新测速」必须真的重测并强制用最新结果顶替 (手动选过的线路也会被顶替)
  * 「刷新状态」只刷新显示, 不会偷偷重测; Google 可达标签跟着真实出网走
  * 测速选了"API 通但真实出网不通"的节点 → 点「启动代理」自动切到能出网的候选
  * 点 Edge: 核心已经在线 (哪怕界面缓存是旧的) 就能拉起; 连点只拉起一次
"""
from __future__ import annotations

import json
import threading
import time

import pytest

import proxy_common as pc
import proxy_test as pt
import smart_tools
pytest.importorskip("PySide6")   # 没有 Qt 的环境 (如 CI) 自动跳过 GUI 用例
import windoworld_gui as gui
from conftest import pump_until, wait_until


# ---------------------------------------------------------------- 夹具 / 工具
@pytest.fixture()
def net(iso, fake_proxies, core):
    pc.write_config(pc.load_proxies(), "节点0")
    core.boot()
    return core


@pytest.fixture()
def calls(monkeypatch):
    """包住真实的 pt.run_test, 记录每次调用 (仍然执行真代码)。"""
    rec = []
    orig = pt.run_test

    def spy(*a, **k):
        rec.append(k)
        return orig(*a, **k)

    monkeypatch.setattr(pt, "run_test", spy)
    return rec


def click_and_wait(app, qapp, btn=None, timeout=15.0):
    """点一下按钮, 等测速线程跑完 (含跨线程信号回到界面线程)。

    测速的延迟阶段跑完后下载测速是**后台异步**的 (不阻塞 UI) —— 这里顺带等它
    收尾, 让后面断言结果文件/界面的用例稳定 (异步本身另有专门用例测)。
    """
    (btn or app.btn_test).click()
    ok = pump_until(qapp, lambda: not app._test_running and app._ops == 0, timeout=timeout)
    try:
        pt.wait_speed(timeout=10.0)
    except Exception:
        pass
    for _ in range(5):
        qapp.processEvents()
        time.sleep(0.01)
    return ok


def logs(app) -> str:
    return app.txt_log.toPlainText()


def find_button(app, text_part: str):
    from PySide6.QtWidgets import QPushButton
    for b in app.findChildren(QPushButton):
        if text_part in b.text():
            return b
    raise AssertionError(f"找不到按钮: {text_part}")


def standard_network(net):
    """3 节点: 节点1 延迟最低且双站 → 默认「延迟最低」模式下首轮最优。

    (注意: 节点1 同时下载最快, 但新策略默认不按速度选 —— 这也能盯住“不按速度选”。)
    """
    net.set_delays({"节点0": (900, None), "节点1": (300, 400), "节点2": (500, 600)})
    net.set_speed({"节点0": 1, "节点1": 4, "节点2": 2})


def flipped_network(net):
    """第二轮: 节点2 延迟最低 (200ms) → 成为新的最优; 节点1 的延迟变高。"""
    net.set_delays({"节点0": (900, None), "节点1": (600, None), "节点2": (450, 500)})
    net.set_speed({"节点0": 1, "节点1": 4, "节点2": 2})


# ---------------------------------------------------------------- 首次 / 二次点击
def test_first_click_runs_real_speedtest_and_mounts(app, qapp, net, calls):
    standard_network(net)

    assert click_and_wait(app, qapp) is True

    assert len(calls) == 1 and calls[0].get("mount") is True
    assert net.current_node() == "节点1"
    st = pc.load_state()
    assert st["best"] == "节点1" and st["route"] == "节点1"
    assert app._ops == 0 and app._test_running is False
    assert app.btn_test.isEnabled() and app.btn_test.text() == "⚡ 测速选最优"
    text = logs(app)
    assert "测速完成" in text and "当前线路已自动切到最优" in text


def test_second_click_switches_to_new_node(app, qapp, net, calls):
    """回归『第二次点同一个栏目, 不切换节点, 卡在上一个节点』。"""
    standard_network(net)
    assert click_and_wait(app, qapp) is True
    assert net.current_node() == "节点1"

    flipped_network(net)
    assert click_and_wait(app, qapp) is True

    assert len(calls) == 2, "第二次点击必须真的发起第二轮测速"
    assert net.current_node() == "节点2", "第二轮必须切到本轮最优, 不能停在节点1"
    st = pc.load_state()
    assert st["best"] == "节点2" and st["route"] == "节点2"
    assert "当前线路已自动切到最优" in logs(app)
    assert app._ops == 0 and app.btn_test.isEnabled()


def test_repeated_clicks_are_serialized_not_stacked(app, qapp, net, calls):
    """连续快速点两下: 第一下开始测速, 第二下只会取消它 —— 绝不叠加第二轮。"""
    started = threading.Event()
    orig = pt.run_test

    def slow(*a, **k):
        calls.append(k)
        started.set()
        cancel = k.get("cancel")
        if cancel is not None and cancel.wait(5):
            return {"ok": False, "summary": {}, "error": "已取消", "cancelled": True}
        return orig(*a, **k)

    pt.run_test = slow
    try:
        app.btn_test.click()
        assert pump_until(qapp, started.is_set, timeout=5)
        assert app.btn_test.text() == "✕ 取消测速"
        app.btn_test.click()                  # 第二下 → 取消
        assert pump_until(qapp, lambda: not app._test_running and app._ops == 0, timeout=5)
        assert len(calls) == 1, "测速进行中再点不得再起一轮"
        assert calls[0]["cancel"].is_set() is True
        assert app.btn_test.isEnabled() and app.btn_test.text() == "⚡ 测速选最优"
    finally:
        pt.run_test = orig

    # 取消后状态没被写脏: 没有新结果/线路未动
    assert net.current_node() == "节点0"

    # 随后再点一次, 必须能正常发起新一轮并完成 (状态机没有卡死)
    standard_network(net)
    assert click_and_wait(app, qapp) is True
    assert net.current_node() == "节点1"
    assert app._ops == 0


def test_exception_in_speedtest_does_not_lock_ui(app, qapp, net, monkeypatch):
    """测速线程抛异常 → 状态机复位、按钮可用, 之后还能正常测。"""
    boom = {"n": 0}
    orig = pt.run_test

    def sometimes_boom(*a, **k):
        boom["n"] += 1
        if boom["n"] == 1:
            raise RuntimeError("测速炸了")
        return orig(*a, **k)

    monkeypatch.setattr(pt, "run_test", sometimes_boom)

    assert click_and_wait(app, qapp) is True
    assert app._test_running is False and app._ops == 0
    assert app.btn_test.isEnabled() and app.btn_test.text() == "⚡ 测速选最优"
    assert "测速异常" in logs(app)

    standard_network(net)
    assert click_and_wait(app, qapp) is True
    assert boom["n"] == 2
    assert net.current_node() == "节点1", "异常之后仍能正常测速并切换"


# ---------------------------------------------------------------- 重新测速 / 刷新
def test_retest_button_runs_new_round_and_force_remounts(app, qapp, net, calls):
    """「⟳ 重新测速」= 真的重测 + 用最新一轮结果顶替 (哪怕用户手动选过别的线路)。"""
    standard_network(net)
    pc.set_route_state("节点0", manual=True)
    net.set_route("节点0")

    btn = find_button(app, "重新测速")
    assert click_and_wait(app, qapp, btn) is True

    assert len(calls) == 1 and calls[0].get("mount") is True
    assert net.current_node() == "节点1", "重新测速后必须切到本轮最优"
    st = pc.load_state()
    assert st["route"] == "节点1" and st["manual"] is False and st["best"] == "节点1"
    assert "当前线路已自动切到最优" in logs(app)


def test_retest_while_running_cancels_instead_of_stacking(app, qapp, net, calls):
    """测速进行中点「重新测速」→ 取消当前测速 (不叠一轮)。"""
    started = threading.Event()
    orig = pt.run_test

    def slow(*a, **k):
        calls.append(k)
        started.set()
        cancel = k.get("cancel")
        if cancel is not None and cancel.wait(5):
            return {"ok": False, "summary": {}, "error": "已取消", "cancelled": True}
        return orig(*a, **k)

    pt.run_test = slow
    try:
        app.btn_test.click()
        assert pump_until(qapp, started.is_set, timeout=5)
        find_button(app, "重新测速").click()
        assert pump_until(qapp, lambda: not app._test_running and app._ops == 0, timeout=5)
        assert len(calls) == 1 and calls[0]["cancel"].is_set() is True
    finally:
        pt.run_test = orig


def test_refresh_status_does_not_rerun_speedtest(app, qapp, net, calls):
    """刷新/自动刷新只更新显示, 不会假装重测; Google 标签按真实出网更新。"""
    standard_network(net)
    pc.write_config(pc.load_proxies(), "节点1")
    net.boot()
    net.set_route("节点1")
    app._core_running = True
    net.set_exit({"节点1": False})

    app.refresh_status()
    assert pump_until(qapp, lambda: "✗ Google 不可达" in app.lbl_google.text(), timeout=5)
    assert len(calls) == 0, "刷新状态不得触发测速"
    app._auto_refresh()
    assert len(calls) == 0, "定时自动刷新不得触发测速"

    net.set_exit({"节点1": True})
    app.refresh_status()
    assert pump_until(qapp, lambda: "✓ Google 可达" in app.lbl_google.text(), timeout=5)
    assert len(calls) == 0


# ---------------------------------------------------------------- Google 不可达
def test_test_auto_failover_when_best_cannot_exit(app, qapp, net, calls):
    """测速选出"延迟通但真实出网不通"的节点 → 测速后真实出网复核自动换到能出网的候选。"""
    # 节点1 最快 (会被测速选中), 但真实出网被挡; 节点2 双站可用且真实可出网
    standard_network(net)
    net.set_exit({"节点1": False, "节点2": True})

    assert click_and_wait(app, qapp) is True

    assert net.current_node() == "节点2", "测速后复核发现最优不可达, 必须自动换线"
    st = pc.load_state()
    assert st["best"] == "节点1", "best 仍是测速口径的最优"
    assert st["route"] == "节点2", "实际生效线路 = 可出网的候选"
    text = logs(app)
    assert "真实出网复核" in text and "已自动换到" in text
    # 真实出网确实通了 → 顶部标签显示可达
    app._core_running = True
    app._live_route = "节点2"
    app.refresh_status()
    assert pump_until(qapp, lambda: "✓ Google 可达" in app.lbl_google.text(), timeout=5)


def test_all_exit_dead_reports_unreachable(app, qapp, net, calls):
    """所有候选真实出网都不通 → 保持测速最优线路, 日志/标签如实报不可达。"""
    standard_network(net)
    net.set_exit({"节点0": False, "节点1": False, "节点2": False})

    assert click_and_wait(app, qapp) is True
    assert net.current_node() == "节点1"
    assert "真实出网不通" in logs(app)
    app._core_running = True
    app._live_route = "节点1"
    app.refresh_status()
    assert pump_until(qapp, lambda: "✗ Google 不可达" in app.lbl_google.text(), timeout=5)


def test_start_proxy_uses_shared_failover(app, qapp, net, monkeypatch):
    """「启动代理」遇到当前线路不通 → 走共用的 failover 在候选里换到能出网的线路。"""
    pt._atomic_write_json(pt.RESULT_FILE, {
        "updated_at": "2026-12-27 12:00:00", "result_id": "rid-start-1",
        "total": 3, "google_ok": 3, "github_ok": 2, "both_ok": 2,
        "best": {"name": "节点1", "tags": ["G", "H"], "delay_G": 300, "delay_H": 400, "mbps": 4},
        "results": [
            {"name": "节点1", "id": "id-节点1", "ok": True, "tags": ["G", "H"],
             "delay_G": 300, "delay_H": 400, "mbps": 4},
            {"name": "节点2", "id": "id-节点2", "ok": True, "tags": ["G", "H"],
             "delay_G": 500, "delay_H": 600, "mbps": 1},
            {"name": "节点0", "id": "id-节点0", "ok": True, "tags": ["G"],
             "delay_G": 150, "delay_H": None, "mbps": 0},
        ],
    })
    pc.write_config(pc.load_proxies(), "节点1")
    net.boot()
    net.set_route("节点1")
    pc.set_route_state("节点1", manual=True)
    # 默认「延迟最低」模式: 候选顺序 = 节点0(150, 单站) → 节点1(300) → 节点2(500)
    # 节点0/节点1 确定不通, 节点2 可出网 → 换到节点2
    net.set_exit({"节点0": False, "节点1": False, "节点2": True})

    app.btn_start.click()
    assert pump_until(qapp, lambda: app._ops == 0 and net.current_node() == "节点2", timeout=20)

    assert pc.load_state()["route"] == "节点2"
    text = logs(app)
    assert "自动换线" in text and "已自动切换到可出网的线路" in text


def test_auto_test_click_queues_retest_instead_of_cancelling(app, qapp, net, calls, monkeypatch):
    """启动 600ms 自动测速进行中用户点「测速选最优」: 不取消自动测速, 排队重测一轮。

    (旧行为: 再点同一按钮 = 取消 → 自动测速被取消, 线路不动 → "第二次点击不切换节点"。)
    """
    standard_network(net)
    started = threading.Event()
    release = threading.Event()
    state = {"n": 0}
    orig = pt.run_test

    def first_slow(*a, **k):
        state["n"] += 1
        calls.append(k)
        if state["n"] == 1:
            started.set()
            release.wait(5)
            return {"ok": True, "summary": {
                "best": "节点1", "total": 3, "google_ok": 3, "github_ok": 2, "both_ok": 2,
                "mounted": True, "route": "节点1", "exit_ok": True}, "error": None}
        return orig(*a, **k)

    monkeypatch.setattr(pt, "run_test", first_slow)

    app.sig.start_test.emit(True, True)       # 等价于 _startup_auto 的 600ms 自动测速
    assert pump_until(qapp, started.is_set, timeout=5)
    assert app._test_auto is True
    assert app.btn_test.text() == "⏳ 自动测速中…"

    app.btn_test.click()                      # 用户此时点测速
    assert app._test_pending_args is not None, "自动测速期间点击必须排队重测"
    assert calls and calls[0].get("cancel") is not None
    assert calls[0]["cancel"].is_set() is False, "不得取消自动测速"

    release.set()
    assert pump_until(qapp, lambda: len(calls) >= 2 and not app._test_running and app._ops == 0,
                      timeout=20)
    assert calls[0]["cancel"].is_set() is False
    assert calls[1].get("mount") is True and calls[1].get("verify_exit") is True
    assert net.current_node() == "节点1"
    assert app._test_pending_args is None
    assert "自动测速进行中" in logs(app)


def test_refresh_status_never_overwrites_state(app, qapp, net, calls):
    """刷新/自动刷新只读状态刷新显示: 不得改 state、不得切组、不得触发测速。"""
    standard_network(net)
    assert click_and_wait(app, qapp) is True
    st_before = json.loads(json.dumps(pc.load_state(), ensure_ascii=False))
    sets_before = sum(1 for k, _ in net.log if k == "set_group")
    n_calls = len(calls)

    app._core_running = True
    app._live_route = "节点1"
    for _ in range(3):
        app.refresh_status()
        app._auto_refresh()
    for _ in range(20):
        qapp.processEvents()
        time.sleep(0.01)

    assert pc.load_state() == st_before, "刷新状态不得改写 state (best/route/mounted 都不动)"
    assert sum(1 for k, _ in net.log if k == "set_group") == sets_before
    assert len(calls) == n_calls


# ---------------------------------------------------------------- 节点列表状态
def test_node_list_marks_live_route_after_switch(app, qapp, net):
    """切完线路后刷新列表: ★ 必须标在核心实际生效的节点上。"""
    standard_network(net)
    assert click_and_wait(app, qapp) is True
    app._live_route = "节点1"
    app._fill_nodes()

    from PySide6.QtWidgets import QTreeWidgetItem
    stars = []
    for i in range(app.tree.topLevelItemCount()):
        it: QTreeWidgetItem = app.tree.topLevelItem(i)
        if it.text(3).startswith("★"):
            stars.append(it.text(3))
    assert stars == ["★ 节点1"], f"★ 应只标在当前线路, 实际: {stars}"

    # 第二轮切到 节点2 后再刷新列表
    flipped_network(net)
    assert click_and_wait(app, qapp) is True
    app._live_route = "节点2"
    app._fill_nodes()
    stars = [app.tree.topLevelItem(i).text(3) for i in range(app.tree.topLevelItemCount())
             if app.tree.topLevelItem(i).text(3).startswith("★")]
    assert stars == ["★ 节点2"]


# ---------------------------------------------------------------- Edge 启动 / 点击
def _edge_app(tmp_path):
    exe = tmp_path / "msedge.exe"
    exe.write_bytes(b"MZ")                     # 只为通过 Path(exe).exists()
    return {"name": "Edge", "exe": str(exe), "args": [], "browser": True,
            "isolated": False, "home": "https://www.google.com"}


def test_launch_edge_allowed_when_core_is_really_running_even_if_cache_stale(app, qapp, net, monkeypatch, tmp_path):
    """桌面版 vs CLI 差异: 界面缓存 _core_running=False 但核心实际在线 → 必须能拉起 Edge。

    (CLI 的 app launch 会 core_running() 现查; 桌面版旧实现只看 3 秒轮询的缓存,
    刚点完启动代理/自动启动后的几秒内点 Edge 会被拒绝 "请先点启动代理"。)
    """
    launched = []
    monkeypatch.setattr(smart_tools, "load_apps", lambda: [])
    monkeypatch.setattr(smart_tools, "launch_app",
                        lambda a, port, url: launched.append(a["name"]))
    app._core_running = False                  # 缓存过期
    assert net.down is False                   # 核心其实在线

    app.on_launch_app(_edge_app(tmp_path))

    assert pump_until(qapp, lambda: bool(launched), timeout=5), "核心在线时点 Edge 必须能拉起"
    assert launched == ["Edge"]


def test_launch_edge_blocked_when_core_really_down(app, qapp, net, monkeypatch, no_modal, tmp_path):
    launched = []
    monkeypatch.setattr(smart_tools, "load_apps", lambda: [])
    monkeypatch.setattr(smart_tools, "launch_app", lambda *a, **k: launched.append(1))
    net.down = True
    app._core_running = False
    app.on_launch_app(_edge_app(tmp_path))
    wait_until(lambda: bool(no_modal), timeout=3)
    for _ in range(10):
        qapp.processEvents()
    assert launched == [], "核心没跑时不应无提示地拉起应用"
    assert any("启动代理" in str(m) for _, m in no_modal), "必须提示用户先启动代理"


def test_double_click_edge_launches_only_once(app, qapp, net, monkeypatch, tmp_path):
    """连点两下 Edge 卡片: 同一时刻只允许一路启动 (否则 close/launch 互相打断 → 重复拉起)。"""
    gate = threading.Event()
    launched = []
    monkeypatch.setattr(smart_tools, "load_apps", lambda: [])
    monkeypatch.setattr(smart_tools, "launch_app",
                        lambda a, port, url: (launched.append(a["name"]), gate.wait(3)))
    app._core_running = True

    edge = _edge_app(tmp_path)
    app.on_launch_app(edge)
    app.on_launch_app(edge)                    # 第二下 (启动还没结束)
    gate.set()
    assert pump_until(qapp, lambda: app._ops == 0, timeout=5)
    for _ in range(20):
        qapp.processEvents()
        time.sleep(0.02)
    assert launched == ["Edge"], f"连点只能拉起一次, 实际 {launched}"