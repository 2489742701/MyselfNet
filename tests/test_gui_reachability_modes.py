# -*- coding: utf-8 -*-
"""本轮新增回归 (离屏 Qt + FakeCore):
  * Google 可达性三态显示: 可达 / 明确不可达 / 探测超时(未确定) —— 不再把超时/过期结果显示成"不可达"
  * 过期探测结果 (换线路之前发起的) 不能覆盖新线路的结论
  * 测速进行中不探测; 核心停了清空标签且迟到的结果不能点亮
  * 选线模式下拉框 (延迟最低 / 访问最快 / 下载最快) 切换: 重新选优并挂载
  * 后台下载测速不阻塞 UI: 延迟测完界面立即可用, 速度测完只更新展示, 不改线路
  * 「下载最快」模式下: 后台速度到手后才按速度换线
"""
from __future__ import annotations

import json
import threading
import time

import pytest

import proxy_common as pc
import proxy_test as pt
pytest.importorskip("PySide6")
import gui_classic as gui
from conftest import pump_until
from test_gui_clicks import click_and_wait, logs, standard_network


@pytest.fixture()
def net(iso, fake_proxies, core):
    pc.write_config(pc.load_proxies(), "节点0")
    core.boot()
    return core


@pytest.fixture()
def clean_speed(iso):
    yield
    pt.cancel_speed(wait=True, timeout=5.0)


def _pump(qapp, n: int = 8):
    for _ in range(n):
        qapp.processEvents()
        time.sleep(0.01)


def _starred(app):
    return [app.tree.topLevelItem(i).text(3) for i in range(app.tree.topLevelItemCount())
            if app.tree.topLevelItem(i).text(3).startswith("★")]


# ---------------------------------------------------------------- Google 可达性三态
def test_google_label_timeout_is_undetermined_not_unreachable(app, qapp, net):
    """探测超时 → 显示"未确定", 绝不能显示"✗ Google 不可达"。"""
    app._core_running = True
    net.set_exit({"节点0": "timeout"})
    app.refresh_status()

    assert pump_until(qapp, lambda: "未确定" in app.lbl_google.text(), timeout=8), \
        app.lbl_google.text()
    assert "不可达" not in app.lbl_google.text(), "超时不是不可达"

    # 明确失败 (连接被重置) → 这时候才显示"不可达"
    net.set_exit({"节点0": False})
    app.refresh_status()
    assert pump_until(qapp, lambda: "✗ Google 不可达" in app.lbl_google.text(), timeout=8)

    # 又通了 → 可达
    net.set_exit({"节点0": True})
    app.refresh_status()
    assert pump_until(qapp, lambda: "✓ Google 可达" in app.lbl_google.text(), timeout=8)


def test_google_stale_probe_result_does_not_override_new_route(app, qapp, net, monkeypatch):
    """换线路前发起的旧探测 (慢) 迟到返回 "fail" → 不能覆盖新线路的 "✓ 可达"。"""
    calls = []
    gate = threading.Event()

    def fake_probe(port=pc.MIXED_PORT, attempts=2, timeout=6.0):
        calls.append(1)
        if len(calls) == 1:
            gate.wait(3.0)            # 旧线路的探测卡住 (慢)
            return "fail"
        return "ok"

    monkeypatch.setattr(gui, "probe_google_via_proxy", fake_probe)
    app._core_running = True
    app._live_route = "线路A"
    app.refresh_status()
    assert pump_until(qapp, lambda: len(calls) == 1, timeout=3)
    assert "检测中" in app.lbl_google.text()

    # 线路变了 → 旧结论作废, 立刻重新探测
    app._live_route = "线路B"
    app.refresh_status()
    assert pump_until(qapp, lambda: len(calls) == 2, timeout=3)
    assert pump_until(qapp, lambda: "✓ Google 可达" in app.lbl_google.text(), timeout=3)

    gate.set()                        # 旧探测现在才返回 "fail"
    _pump(qapp, 20)
    assert "✓ Google 可达" in app.lbl_google.text(), "旧线路的探测结果不能覆盖新线路"


def test_google_label_cleared_when_core_down_and_late_result_discarded(app, qapp, net):
    net.set_exit({"节点0": True})
    app._core_running = True
    app.refresh_status()
    assert pump_until(qapp, lambda: "✓ Google 可达" in app.lbl_google.text(), timeout=8)

    app._core_running = False
    app.refresh_status()
    assert app.lbl_google.text() == "", "核心未运行 → 未检测 (不能留着旧结论)"

    app.sig.google.emit(app._probe_seq - 5, "ok")      # 迟到的旧结果 (token 已过期)
    _pump(qapp, 10)
    assert app.lbl_google.text() == "", "核心已停, 迟到结果不能把标签点亮"


def test_no_google_probe_while_speedtest_running(app, qapp, net, monkeypatch):
    """测速进行中 (核心重载配置/满载) 不探测 → 不会被瞬时超时误判为不可达。"""
    calls = []
    monkeypatch.setattr(gui, "probe_google_via_proxy",
                        lambda *a, **k: calls.append(1) or "ok")
    app._core_running = True
    app._test_running = True
    app.refresh_status()
    _pump(qapp, 10)
    assert calls == []
    app._test_running = False
    # 清掉可能在途的旧探测再触发: CI 上若上一轮探测的回调还挂在 inflight,
    # refresh_status 会认为"已有探测在飞"而跳过, 这条断言就变红 (本地复跑也曾抖过)
    app._probe_inflight = None
    app.refresh_status()
    assert pump_until(qapp, lambda: bool(calls), timeout=8)


# ---------------------------------------------------------------- 选线模式 UI
def test_mode_combo_switches_selection_mode_and_route(app, qapp, net, clean_speed):
    """下拉框切「访问最快 / 下载最快」→ 按新模式重新选优并挂载; 列表 ★ 跟着走。"""
    net.set_delays({"节点0": (900, None), "节点1": (300, 400), "节点2": (500, 600)})
    net.set_speed({"节点0": 1, "节点1": 1, "节点2": 6})     # 下载最快 = 节点2 (双站)
    assert click_and_wait(app, qapp) is True

    assert app.cmb_mode.currentData() == "latency", "默认选线模式必须是 延迟最低"
    assert net.current_node() == "节点1", "延迟最低: 节点1 (300ms)"
    app.refresh_status()
    app._fill_nodes()
    assert "延迟最低" in app.lbl_count.text(), app.lbl_count.text()

    # → 下载最快 (节点2 mbps 最高)
    app.cmb_mode.setCurrentIndex(app.cmb_mode.findData("download"))
    assert pump_until(qapp, lambda: net.current_node() == "节点2", timeout=10), \
        f"切到下载最快后应选速度最高的节点2, 实际 {net.current_node()}"
    st = pc.load_state()
    assert st["select_mode"] == "download" and st["best"] == "节点2" and st["route"] == "节点2"
    _pump(qapp, 10)
    assert _starred(app) == ["★ 节点2"], _starred(app)

    # → 访问最快: 双站里延迟最低的是节点1
    app.cmb_mode.setCurrentIndex(app.cmb_mode.findData("access"))
    assert pump_until(qapp, lambda: net.current_node() == "节点1", timeout=10)
    assert pc.load_state()["select_mode"] == "access" and pc.load_state()["best"] == "节点1"

    # → 切回延迟最低
    app.cmb_mode.setCurrentIndex(app.cmb_mode.findData("latency"))
    assert pump_until(qapp, lambda: pc.load_state()["select_mode"] == "latency", timeout=10)


def test_mode_combo_syncs_from_state_and_does_not_trigger_switch(app, qapp, net):
    """state 里的选线模式变了 (比如 CLI 改的) → 刷新时下拉框同步, 但不触发切换线程。"""
    pc.save_state({"select_mode": "access"})
    app.refresh_status()
    assert app.cmb_mode.currentData() == "access"
    _pump(qapp, 10)
    assert net.current_node() == "节点0", "同步下拉框不能顺手切线路"


# ---------------------------------------------------------------- 后台下载测速 (UI)
def test_background_speed_does_not_block_ui_and_updates_later(app, qapp, net, monkeypatch,
                                                               clean_speed):
    """延迟测速完成 → 界面立刻空闲可用; 后台下载测速完成后只更新速度展示, 不改线路。"""
    net.set_delays({"节点0": (900, None), "节点1": (300, 400), "节点2": (500, 600)})
    started, gate = threading.Event(), threading.Event()

    def fake_measure(name, *a, **k):
        started.set()
        gate.wait(5.0)
        return {"speed_ok": True, "mbps": 2.5 if name == "节点2" else 0.5,
                "bytes": 1000, "seconds": 1.0}

    monkeypatch.setattr(pt, "measure_download", fake_measure)

    app.btn_test.click()
    assert pump_until(qapp, lambda: not app._test_running and app._ops == 0, timeout=10), \
        "延迟测速一结束界面就该空闲 (不能被下载测速堵住)"
    assert net.current_node() == "节点1", "延迟最低的线路已经挂好 → 连接可用"
    assert app.btn_test.isEnabled() and app.btn_test.text() == "⚡ 测速选最优"
    assert "后台下载测速中" in app.lbl_test.text(), app.lbl_test.text()

    assert started.wait(3), "后台下载测速应当已经启动"
    assert gate.is_set() is False
    gate.set()
    assert pump_until(qapp, lambda: "后台下载测速完成" in logs(app), timeout=8), logs(app)[-300:]

    rows = {r["name"]: r for r in json.loads(pt.RESULT_FILE.read_text(encoding="utf-8"))["results"]}
    assert rows["节点2"]["mbps"] == 2.5 and rows["节点1"]["mbps"] == 0.5
    assert net.current_node() == "节点1", "后台测速不得改线路 (默认延迟最低)"
    assert pc.load_state()["best"] == "节点1"


def test_download_mode_switches_after_background_speed(app, qapp, net, clean_speed):
    """用户选的是「下载最快」: 延迟测完先按延迟连上, 后台速度到手后自动换到最快那条。"""
    pc.save_state({"select_mode": "download"})
    net.set_delays({"节点0": (900, None), "节点1": (300, 400), "节点2": (500, 600)})
    net.set_speed({"节点0": 1, "节点1": 1, "节点2": 6})
    app.refresh_status()
    assert app.cmb_mode.currentData() == "download"

    assert click_and_wait(app, qapp) is True
    assert pump_until(qapp, lambda: net.current_node() == "节点2", timeout=10), \
        f"「下载最快」模式: 后台速度到手后应切到节点2, 实际 {net.current_node()}"
    st = pc.load_state()
    assert st["select_mode"] == "download" and st["best"] == "节点2" and st["route"] == "节点2"


def test_second_click_during_background_speed_still_picks_new_round(app, qapp, net, monkeypatch,
                                                                 clean_speed):
    """后台测速还没完, 用户又点测速: 新一轮能正常发起并选线, 不被上一轮的后台任务干扰。"""
    net.set_delays({"节点0": (900, None), "节点1": (300, 400), "节点2": (500, 600)})
    started, gate = threading.Event(), threading.Event()

    def fake_measure(name, *a, **k):
        started.set()
        gate.wait(5.0)
        return {"speed_ok": True, "mbps": 9.9, "bytes": 1000, "seconds": 1.0}

    monkeypatch.setattr(pt, "measure_download", fake_measure)

    # 第一轮: 点一下 → 延迟测完 (界面空闲) → 后台下载测速还卡在 gate 上
    app.btn_test.click()
    assert pump_until(qapp, lambda: not app._test_running and app._ops == 0, timeout=10)
    assert started.wait(3)
    rid1 = pc.load_state()["result_id"]

    # 换个网络再点: 新一轮必须正常完成并按新结果选线 (节点2 450ms)
    net.set_delays({"节点0": (900, None), "节点1": (600, None), "节点2": (450, 500)})
    gate.set()                         # 放行上一轮卡住的测量
    app.btn_test.click()
    assert pump_until(qapp, lambda: not app._test_running and app._ops == 0, timeout=20)
    assert pt.wait_speed(timeout=10) is True
    _pump(qapp, 10)

    data = json.loads(pt.RESULT_FILE.read_text(encoding="utf-8"))
    assert data["result_id"] != rid1, "必须真的发起了新一轮"
    assert pc.load_state()["result_id"] == data["result_id"]
    assert net.current_node() == "节点2", "第二轮按新结果 (节点2 450ms) 选线"
    assert pc.load_state()["route"] == "节点2" and pc.load_state()["best"] == "节点2"

# ---------------------------------------------------------------- UI 逐项修复的回归
def test_manual_use_node_writes_route_stats_and_top_stats_follow(app, qapp, net, clean_speed):
    """「使用选中节点」后顶部统计要显示这条线路自己的延迟/速度 (与 CLI route use 同口径)。"""
    standard_network(net)                     # 节点0 900(G) / 节点1 300+400 / 节点2 500+600
    assert click_and_wait(app, qapp) is True
    assert net.current_node() == "节点1"

    from PySide6.QtCore import Qt
    target = None
    for i in range(app.tree.topLevelItemCount()):
        it = app.tree.topLevelItem(i)
        if it.data(0, Qt.UserRole) == "节点2":
            target = it
            break
    assert target is not None
    app.tree.setCurrentItem(target)
    app.on_use_node()
    assert pump_until(qapp, lambda: pc.load_state().get("route") == "节点2", timeout=8)

    st = pc.load_state()
    assert st["manual"] is True and sorted(st["route_tags"]) == ["G", "H"]
    assert st["route_delay"] == 500
    assert st["route_delay_G"] == 500 and st["route_delay_H"] == 600
    assert st["route_mbps"] and st["route_mbps"] > 0
    assert st["best"] == "节点1", "手动选线不能把 best 覆盖掉"

    app.refresh_status()
    _pump(qapp, 5)
    stats = app.lbl_stats.text()
    assert "谷歌 500ms" in stats and "GitHub 600ms" in stats and "Mbps" in stats, stats


def test_mode_combo_disabled_while_busy(app, qapp, net):
    """忙碌(测速进行中)时选线模式下拉框要禁用, 不能一边测一边切模式。"""
    assert app.cmb_mode.isEnabled()
    app._set_busy(True)
    assert not app.cmb_mode.isEnabled()
    app._set_busy(False)
    assert app.cmb_mode.isEnabled()
