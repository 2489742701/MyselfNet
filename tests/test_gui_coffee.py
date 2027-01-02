# -*- coding: utf-8 -*-
"""咖啡豆新前端 (gui_coffee) + 无头后端 (gui_backend) 的契约/点击链路测试。

覆盖:
  * 契约: snapshot() 字段 / 三种选线模式 / 事件 / 命令 (与 docs/frontend_contract.md 对齐)
  * 点击 → 后端命令 → 状态 → 界面显示 全链路 (拉取测速、取消、排队、选节点、切模式)
  * Google 三态 (可达 / 明确不可达 / 超时未确定 / 未检测)
  * 设置弹窗: 开机自启 / 桌面快捷方式 / 打开 Edge(防连点) / 日志(真实)
  * 没有任何 mock 假数据 (源码扫描 + 参考稿的假节点名不在新前端里)
"""
from __future__ import annotations

import json
import threading
import time
from pathlib import Path

import pytest

import proxy_common as pc
import proxy_test as pt
import smart_tools

pytest.importorskip("PySide6")
from PySide6.QtWidgets import QMessageBox

import gui_backend
import gui_coffee
from conftest import pump_until

ROOT = Path(__file__).resolve().parent.parent

STANDARD_DELAYS = {"节点0": (900, None), "节点1": (300, 400), "节点2": (500, 600)}
STANDARD_SPEED = {"节点0": 1, "节点1": 1, "节点2": 6}     # 下载最快 = 节点2


@pytest.fixture()
def net(iso, fake_proxies, core):
    pc.write_config(pc.load_proxies(), "节点0")
    core.boot()
    return core


@pytest.fixture()
def win(qapp, iso, fake_proxies, core, no_modal):
    """咖啡豆主窗口 (auto=False: 不触发启动自动化/网络抓取)。"""
    pc.write_config(pc.load_proxies(), "节点0")
    core.boot()
    w = gui_coffee.CoffeeWindow(auto=False,
                                backend=gui_backend.Backend(auto_startup=False))
    w.show()
    yield w
    try:
        w.close()
        w.backend.close()
    except Exception:
        pass
    for _ in range(5):
        qapp.processEvents()


def _wait_idle(win, qapp, timeout=15.0) -> bool:
    ok = pump_until(qapp, lambda: (not win.backend.test_running
                                   and win.backend.busy_ops == 0
                                   and not win.backend.fetch_running), timeout=timeout)
    try:
        pt.wait_speed(timeout=10.0)
    except Exception:
        pass
    pump_until(qapp, lambda: True, timeout=0.05)
    return ok


# ---------------------------------------------------------------- 契约
def test_contract_snapshot_shape_and_doc(win):
    snap = win.backend.snapshot()
    assert set(snap) == {"version", "core", "google", "system_proxy", "autostart", "animation",
                         "mode", "test", "speed", "traffic", "fetch", "busy", "launching",
                         "node_count", "jobs"}
    assert snap["version"] == gui_backend.CONTRACT_VERSION
    assert set(snap["core"]) >= {"running", "route", "best", "tags", "delay_ms",
                                 "speed_mbps", "route_text", "stats_text"}
    assert set(snap["google"]) >= {"verdict", "text", "short", "hint", "level"}
    assert [o["id"] for o in snap["mode"]["options"]] == ["latency", "access", "download"]
    assert [o["label"] for o in snap["mode"]["options"]] == ["延迟最低", "访问最快", "下载最快"]
    assert snap["mode"]["id"] == "latency" and snap["mode"]["label"] == "延迟最低"
    assert set(snap["test"]) >= {"running", "auto", "cancellable", "queued", "progress", "text"}
    assert set(snap["speed"]) >= {"pending", "fastest", "fastest_mbps", "progress"}
    assert set(snap["traffic"]) >= {"up", "down"}
    assert set(snap["busy"]) >= {"count", "active", "label"}
    assert {"on", "server"} <= set(snap["system_proxy"])

    # 契约文档存在, 并覆盖每个顶层字段 / 事件 / 命令前缀
    doc = (ROOT / "docs" / "frontend_contract.md").read_text(encoding="utf-8")
    for k in snap:
        assert k in doc, f"契约文档缺少字段 {k}"
    for ev in gui_backend.EVENTS:
        assert ev in doc, f"契约文档缺少事件 {ev}"
    for cmd in ("cmd_start", "cmd_stop", "cmd_toggle_power", "cmd_global", "cmd_fetch_and_test",
                "cmd_test", "cmd_cancel_test", "cmd_retest_click", "cmd_set_mode",
                "cmd_select_node", "cmd_launch_browser", "cmd_autostart", "cmd_set_animation",
                "cmd_make_shortcut", "cmd_add_custom_routes", "cmd_test_click",
                "cmd_app_running", "cmd_close_app"):
        assert cmd in doc and hasattr(win.backend, cmd), f"契约命令 {cmd} 缺失"


def test_contract_has_no_mock_data():
    """参考稿里的 random / 900ms 模拟 / 写死的假节点名, 一个都不能出现在新前端里。"""
    for fname in ("gui_coffee.py", "gui_backend.py"):
        src = (ROOT / fname).read_text(encoding="utf-8")
        assert "import random" not in src and "Math.random" not in src, fname
        for fake in ("HK 香港节点", "JP 日本东京", "US 美国节点", "SG 新加坡",
                     "智能模式 · 自动最优", "random.randint"):
            assert fake not in src, f"{fname} 里还有参考稿的假数据: {fake}"


def test_contract_html_reference_uses_same_contract():
    """HTML 版参考稿已改成对接同一契约 (没有 Math.random / setTimeout 模拟)。"""
    html = (ROOT / "docs" / "frontend-ref" / "coffee_contract.html").read_text(encoding="utf-8")
    assert "Math.random" not in html
    assert "WINDOWORLD_CONTRACT" in html and "snapshot" in html
    for k in ("core", "google", "mode", "test", "speed"):
        assert k in html


# ---------------------------------------------------------------- 实时网速 / 下载测速进度
def test_fmt_speed_human_units():
    """bytes/s → 人话: KB/s 进位到 MB/s (参考稿 fmtSpeed 同口径)。"""
    f = gui_coffee.CoffeeWindow._fmt_speed
    assert f(0) == "0 KB/s" and f(None) == "0 KB/s"
    assert f(10 * 1024) == "10 KB/s"
    assert f(2.5 * 1024 * 1024) == "2.5 MB/s"


def test_traffic_row_only_visible_when_core_running(win, qapp):
    """实时网速: 核心不在线=隐藏; 在线=显示 ↓/↑ 采样值 (来自 snapshot.traffic)。"""
    bc = win.backend
    bc.core_running = False
    win._render()
    assert win.lbl_traffic_down.isHidden() and win.lbl_traffic_up.isHidden()
    bc.core_running = True
    bc.traffic_last = {"up": 20 * 1024, "down": 3.5 * 1024 * 1024}
    win._render()
    assert not win.lbl_traffic_down.isHidden()
    assert win.lbl_traffic_down.text() == "↓ 3.5 MB/s"
    assert win.lbl_traffic_up.text() == "↑ 20 KB/s"


def test_speed_progress_bar_follows_snapshot(win, qapp, monkeypatch):
    """下载测速进度条: 无任务=隐藏; 有字节进度按 bytes/max; 只有个数进度按 idx/total。"""
    bc = win.backend
    bc.core_running = True
    win._render()
    assert win.speed_prog.isHidden()
    monkeypatch.setattr(pt, "speed_running", lambda: True)   # snapshot 的 speed.pending
    win._render()
    assert win.speed_prog.isHidden()                         # 有任务但还没有进度样本
    bc.speed_progress = {"bytes": 512 * 1024, "max": 1024 * 1024, "name": "节点2",
                         "idx": 1, "total": 3}
    win._render()
    assert not win.speed_prog.isHidden() and win.speed_prog.value() == 50
    bc.speed_progress = {"bytes": 0, "max": 0, "name": "节点3", "idx": 2, "total": 3}
    win._render()
    assert win.speed_prog.value() == 66          # 2/3 → 66%
    monkeypatch.setattr(pt, "speed_running", lambda: False)
    win._render()
    assert win.speed_prog.isHidden()


# ---------------------------------------------------------------- 状态 / 文案
def test_status_pill_and_button_states_follow_snapshot(win, qapp):
    bc = win.backend
    # 未加速
    bc.core_running = False
    win._render()
    assert "未加速" in win.lbl_status.text() and win.power_btn.label == "开始加速"
    assert win.btn_refresh.text() == "↻ 拉取测速" and win.btn_refresh.isEnabled()
    # 加速中
    bc.core_running = True
    win._render()
    assert "加速中" in win.lbl_status.text() and win.power_btn.label == "停止加速"
    # 用户测速中 → 按钮变「取消测速」, 进度条可见
    bc.test_running = True
    bc.test_auto = False
    bc.test_progress = (42.0, "测速中 42/100 任务")
    win._render()
    assert "测速中 42%" in win.lbl_status.text()
    assert win.btn_refresh.text() == "✕ 取消测速" and win.btn_refresh.isEnabled()
    assert not win.prog.isHidden() and win.prog.value() == 42
    # 启动自动测速中 → 按钮「⏳ 自动测速中…」(点了是排队重测, 不是取消);
    # 胶囊/主按钮用同一口径「正在获取 x%」, 加载中不显示「停止加速」(此时停了没意义)
    bc.test_auto = True
    win._render()
    assert win.btn_refresh.text() == "⏳ 自动测速中…"
    assert "正在获取" in win.lbl_status.text()
    assert win.power_btn.label.startswith("正在获取")
    assert win.lbl_traffic_down.text().startswith("正在获取") and "%" in win.lbl_traffic_down.text() \
        and win.lbl_traffic_up.text() == ""
    # 忙 (启动/停止) → 按钮禁用 + 文案
    bc.test_running = False
    bc.busy_ops = 1
    bc.busy_label = "启动中…"
    win._render()
    assert win.power_btn.isEnabled() is False and win.power_btn.label == "启动中…"
    assert win.btn_refresh.text() == "⏳ 请稍候" and not win.btn_refresh.isEnabled()
    # 用户口径: 「启动中…」这类长流程忙碌文案不进状态胶囊 (顶栏「⚙ 后台任务」呈现),
    # 胶囊只报稳定结论, 免得一直挂着"启动中"
    assert "启动中" not in win.lbl_status.text()   # 长流程文案不进胶囊 (顶栏⚙呈现)
    # 复位
    bc.busy_ops = 0
    bc.busy_label = ""
    win._render()


def test_mode_row_shows_real_route_and_delay(win, qapp, net):
    net.set_delays(STANDARD_DELAYS)
    win.backend.cmd_test(remount=True)
    assert _wait_idle(win, qapp)
    win._render()
    assert "节点1" in win.lbl_mode_name.text(), win.lbl_mode_name.text()
    assert win.lbl_mode_ping.text().startswith("300ms"), win.lbl_mode_ping.text()


# ---------------------------------------------------------------- Google 三态
def test_google_tristate_labels(win, qapp, net):
    bc = win.backend
    bc.core_running = True
    bc.live_route = "节点0"
    th = win.theme
    net.set_exit({"节点0": "timeout"})
    bc.refresh_google()
    assert pump_until(qapp, lambda: win._snap["google"]["verdict"] == "timeout", timeout=8)
    win._render()
    assert win.lbl_google.text() == "G" and not win.lbl_google.isHidden()
    assert "未确定" in win.lbl_google.toolTip() and th["accent_warn"] in win.lbl_google.styleSheet()

    net.set_exit({"节点0": False})
    bc.refresh_google()
    assert pump_until(qapp, lambda: win._snap["google"]["verdict"] == "fail", timeout=8)
    win._render()
    assert "失败" in win.lbl_google.toolTip() and th["accent_err"] in win.lbl_google.styleSheet()

    net.set_exit({"节点0": True})
    bc.refresh_google()
    assert pump_until(qapp, lambda: win._snap["google"]["verdict"] == "ok", timeout=8)
    win._render()
    assert "正常" in win.lbl_google.toolTip() and th["accent_on"] in win.lbl_google.styleSheet()

    # 核心停了 → 未检测 (徽标整个隐藏, 不留空框/旧结论)
    bc.core_running = False
    bc.refresh_google()
    pump_until(qapp, lambda: win._snap["google"]["verdict"] is None, timeout=3)
    win._render()
    assert win.lbl_google.isHidden()


def test_close_confirmation_only_when_core_running(win, qapp, monkeypatch):
    """点 ✕: 核心在跑 → 走二次确认(可取消); 核心没跑 → 直接关, 不弹框。"""
    closed = []
    monkeypatch.setattr(win, "close", lambda: closed.append(1))

    monkeypatch.setattr(win.backend, "snapshot", lambda: {"core": {"running": False}})
    monkeypatch.setattr(win, "_confirm_close",
                        lambda: (_ for _ in ()).throw(AssertionError("核心没跑不该弹确认")))
    win.btn_close.click()
    assert closed == [1], "核心没跑时应直接关窗"

    monkeypatch.setattr(win.backend, "snapshot", lambda: {"core": {"running": True}})
    closed.clear()
    monkeypatch.setattr(win, "_confirm_close", lambda: False)      # 用户在确认框点"否"
    win.btn_close.click()
    assert closed == [], "确认被拒绝时不应关闭"

    monkeypatch.setattr(win, "_confirm_close", lambda: True)       # 用户点"是"
    win.btn_close.click()
    assert closed == [1]


# ---------------------------------------------------------------- 点击 → 命令 → 后端
def test_power_button_forwards_to_backend(win, qapp, monkeypatch):
    called = []
    monkeypatch.setattr(win.backend, "cmd_toggle_power", lambda: called.append(1))
    win.power_btn.click()
    assert called == [1], "主按钮必须转发到后端 cmd_toggle_power"


def test_global_button_asks_then_forwards(win, qapp, monkeypatch):
    seen = []
    monkeypatch.setattr(win.backend, "cmd_global", lambda on: seen.append(on))
    monkeypatch.setattr(gui_coffee, "QMessageBox", QMessageBox)
    monkeypatch.setattr(QMessageBox, "question",
                        staticmethod(lambda *a, **k: QMessageBox.No))
    win._snap["system_proxy"]["on"] = False
    win._on_global()
    assert seen == [], "用户点『否』不调后端"

    monkeypatch.setattr(QMessageBox, "question",
                        staticmethod(lambda *a, **k: QMessageBox.Yes))
    win._on_global()
    assert seen == [True], "确认后才调 cmd_global(True)"

    monkeypatch.setattr(gui_backend, "get_system_proxy",
                        lambda: {"enabled": True, "server": "127.0.0.1:7890"})
    win._on_global()
    assert seen == [True, False], "已开时再点 = 关闭 (不再弹确认)"


def test_refresh_button_fetches_then_tests(win, qapp, net, monkeypatch):
    """「拉取测速」: 真抓取 → 真测速 → 挂到延迟最低的节点 → 界面跟着变。"""
    calls = {"fetch": 0}
    import fetch_nodes

    def fake_fetch(*a, **k):
        calls["fetch"] += 1
        return {"_total_uris": 3, "_clash_nodes": 3}

    monkeypatch.setattr(fetch_nodes, "run_fetch", fake_fetch)
    net.set_delays(STANDARD_DELAYS)
    net.set_speed(STANDARD_SPEED)

    win.btn_refresh.click()
    assert _wait_idle(win, qapp, timeout=20), "拉取+测速应在超时前结束"

    assert calls["fetch"] == 1, "必须先真实拉取节点再测速"
    st = pc.load_state()
    assert st["best"] == "节点1" and st["route"] == "节点1"   # 延迟最低优先 (不是速度最快的节点2)
    assert net.current_node() == "节点1"
    assert "抓取完成" in "\n".join(win._logs) and "测速完成" in "\n".join(win._logs)
    win._render()
    assert "节点1" in win.lbl_mode_name.text()
    assert win.btn_refresh.text() == "↻ 拉取测速"


def test_refresh_button_second_click_cancels_running_test(win, qapp, net, monkeypatch):
    """测速进行中再点同一按钮 = 取消 (按钮文案/状态跟真实状态). 不叠第二轮。"""
    started = threading.Event()
    release = threading.Event()
    orig = pt.run_test

    def slow(*a, **k):
        started.set()
        release.wait(5)
        if k.get("cancel") is not None and k["cancel"].is_set():
            return {"ok": False, "summary": {}, "error": "已取消", "cancelled": True}
        return orig(*a, **k)

    monkeypatch.setattr(pt, "run_test", slow)
    import fetch_nodes
    monkeypatch.setattr(fetch_nodes, "run_fetch",
                        lambda *a, **k: {"_total_uris": 3, "_clash_nodes": 3})
    net.set_delays(STANDARD_DELAYS)

    win.btn_refresh.click()
    assert pump_until(qapp, started.is_set, timeout=8)
    assert pump_until(qapp, lambda: win.btn_refresh.text() == "✕ 取消测速", timeout=5),         win.btn_refresh.text()
    win.btn_refresh.click()                   # 第二下 → 取消
    release.set()
    assert pump_until(qapp, lambda: not win.backend.test_running
                      and win.backend.busy_ops == 0, timeout=10)
    win._render()
    assert win.btn_refresh.text() == "↻ 拉取测速"
    assert pump_until(qapp, lambda: "已取消" in "\n".join(win._logs), timeout=5), win._logs
    win._render()
    assert "测速中" not in win.lbl_status.text()          # 状态已从"测速中"复位


def test_auto_test_click_queues_instead_of_cancelling(win, qapp):
    """启动自动测速期间点「拉取测速」: 不取消自动测速, 而是排队重测。"""
    bc = win.backend
    bc.test_running = True
    bc.test_auto = True
    bc.test_cancel = threading.Event()
    bc.test_pending_args = None
    win._render()
    assert win.btn_refresh.text() == "⏳ 自动测速中…"

    win.btn_refresh.click()
    assert bc.test_pending_args is not None, "自动测速期间点击必须排队重测"
    assert bc.test_cancel.is_set() is False, "不得取消自动测速"
    assert "自动测速进行中" in "\n".join(win._logs)
    bc.test_running = False
    bc.test_auto = False
    bc.test_pending_args = None


# ---------------------------------------------------------------- 线路弹窗
def test_nodes_dialog_lists_real_backend_rows_and_switches(win, qapp, net):
    net.set_delays(STANDARD_DELAYS)
    net.set_speed(STANDARD_SPEED)
    win.backend.cmd_test(remount=True)
    assert _wait_idle(win, qapp)

    win.open_nodes()
    dlg = win._nodes_dialog
    assert dlg is not None and dlg.isVisible()
    backend_rows = win.backend.nodes(limit=200)
    assert dlg.row_names == [r["name"] for r in backend_rows], "弹窗行必须就是后端真实数据"
    assert "节点1" in dlg.row_buttons and "节点2" in dlg.row_buttons
    # 行内现在还有 Google 可达小标 (G), 名称标签按文本找而不是按下标
    labels_1 = dlg.row_buttons["节点1"].findChildren(gui_coffee.QLabel)
    assert any("★ 节点1" in (x.text() or "") for x in labels_1), \
        [x.text() for x in labels_1]
    # 参考稿里的假节点一个都不在
    for fake in ("HK 香港节点 01", "JP 日本东京", "US 美国节点"):
        assert fake not in dlg.row_buttons

    # 点另一条线路 → 后端真的切 (set_group / state)
    dlg.row_buttons["节点2"].click()
    assert pump_until(qapp, lambda: net.current_node() == "节点2"
                      and pc.load_state().get("route") == "节点2", timeout=8)
    st = pc.load_state()
    assert st["route"] == "节点2" and st["manual"] is True
    assert st["route_delay_G"] == 500 and st["route_delay_H"] == 600
    assert dlg.isVisible() is False, "选完关闭弹窗 (参考稿行为)"


def test_nodes_rows_show_google_reachability(win, qapp, net):
    """每行都带一个「G」可达小标: 本轮可通 Google = 主题绿, 没测到 = 灰底。"""
    net.set_delays(STANDARD_DELAYS)
    net.set_speed(STANDARD_SPEED)
    win.backend.cmd_test(remount=True)
    assert _wait_idle(win, qapp)

    win.open_nodes()
    dlg = win._nodes_dialog
    by_name = {r["name"]: r for r in win.backend.nodes(limit=200)}
    assert dlg.row_buttons, "列表不应为空"
    t = win.theme
    for name, btn in dlg.row_buttons.items():
        marks = [l for l in btn.findChildren(gui_coffee.QLabel) if l.text() == "G"]
        assert len(marks) == 1, f"{name} 行应恰有一个 G 标记"
        expect_green = bool(by_name.get(name, {}).get("g_ok"))
        assert (t["accent_on"] in marks[0].styleSheet()) is expect_green, \
            f"{name} 的 G 标颜色与其可达性不符"


def test_nodes_dialog_opens_centered_on_main_window(win, qapp, net):
    """二级菜单默认居中在主窗口上 (不再固定左上偏移跑到两边去)。"""
    net.set_delays(STANDARD_DELAYS)
    win.backend.cmd_test(remount=True)
    assert _wait_idle(win, qapp)
    win.open_nodes()
    dlg = win._nodes_dialog
    # 打开带缩放动画: 等动画结束 (尺寸回到基准) 再验居中, 否则首帧 0.6× 会偏
    pump_until(qapp, lambda: dlg.size().width() == dlg._base_size[0], timeout=5)
    assert abs((dlg.x() + dlg.width() / 2) - (win.x() + win.width() / 2)) <= 4
    assert abs((dlg.y() + dlg.height() / 2) - (win.y() + win.height() / 2)) <= 4


def test_nodes_dialog_mode_buttons_switch_selection_mode(win, qapp, net):
    net.set_delays(STANDARD_DELAYS)
    net.set_speed(STANDARD_SPEED)
    win.backend.cmd_test(remount=True)
    assert _wait_idle(win, qapp)
    assert net.current_node() == "节点1"          # 延迟最低

    win.open_nodes()
    dlg = win._nodes_dialog
    assert dlg.mode_buttons["latency"].isChecked()

    dlg.mode_buttons["download"].click()          # → 下载最快: 节点2
    assert pump_until(qapp, lambda: net.current_node() == "节点2", timeout=10)
    st = pc.load_state()
    assert st["select_mode"] == "download" and st["best"] == "节点2"
    assert dlg.mode_buttons["download"].isChecked()

    dlg.mode_buttons["access"].click()            # → 访问最快: 双站里延迟最低 = 节点1
    assert pump_until(qapp, lambda: net.current_node() == "节点1", timeout=10)
    assert pc.load_state()["select_mode"] == "access"


def test_search_input_is_debounced(win, qapp, net, monkeypatch):
    """搜索框连续输入只刷最后一次 (防抖): 连敲 5 下不会触发 5 次全量刷新。

    实测背景: 200 行全量刷新 ~30ms, 逐字输入每键都刷会连续卡顿;
    现在停手 120ms 后才刷一次, 且内容没变的行会被差量跳过。
    """
    net.set_delays(STANDARD_DELAYS)
    win.backend.cmd_test(remount=True)
    assert _wait_idle(win, qapp)
    win.open_nodes()
    dlg = win._nodes_dialog
    assert pump_until(qapp, lambda: len(dlg.row_names) >= 3, timeout=6)

    calls = []
    orig = dlg.reload_rows
    def counted():
        calls.append(1)
        return orig()
    monkeypatch.setattr(dlg, "reload_rows", counted)

    for i in range(5):                     # 模拟连击 (间隔远小于 120ms 防抖窗)
        dlg.ent_search.setText(f"节点{i % 3}")
        qapp.processEvents()
    assert len(calls) == 0, "防抖窗口内不应立即全量刷新"
    assert pump_until(qapp, lambda: len(calls) == 1, timeout=6), \
        f"连击应只刷一次: 实际 {len(calls)} 次"


def test_nodes_cache_invalidates_when_results_change(win, qapp, net):
    """线路列表缓存: 同参数二次调用命中; 测速结果文件一变必须失效重算。"""
    net.set_delays(STANDARD_DELAYS)
    win.backend.cmd_test(remount=True)
    assert _wait_idle(win, qapp)
    b = win.backend
    full = b.nodes("", 200)
    assert len(full) >= 3 and b.nodes("", 200) == full, "二次调用应命中缓存 (结果一致)"

    rows = [{"name": "节点0", "id": "id-节点0", "ok": True, "tags": ["G"],
             "delay_G": 100, "delay_H": None, "tested": True}]
    pt._atomic_write_json(pt.RESULT_FILE, {
        "updated_at": time.strftime("%Y-%m-%d %H:%M:%S"), "result_id": "rid-cache-1",
        "total": 1, "google_ok": 1, "github_ok": 0, "both_ok": 0,
        "best": {"name": "节点0", "tags": ["G"], "delay_G": 100, "delay_H": None},
        "results": rows})
    after = [r["name"] for r in b.nodes("", 200)]
    assert after == ["节点0"], f"结果文件更新后缓存未失效: {after}"


def test_row_gmark_red_green_scheme(win, qapp, net):
    """行首 G 标两态配色: 可达=绿 / 本轮未达=红 (用户要求红绿一目了然)。"""
    net.set_delays(STANDARD_DELAYS)
    win.backend.cmd_test(remount=True)
    assert _wait_idle(win, qapp)
    win.open_nodes()
    dlg = win._nodes_dialog
    assert pump_until(qapp, lambda: len(dlg.row_names) >= 3, timeout=6)
    t = win.theme
    assert t["accent_on"] in dlg._gmark_qss_on, "可达应为主题绿"
    assert t["accent_err"] in dlg._gmark_qss_off, "未达应为警示红"


def test_row_marks_flapping_node(win, qapp, monkeypatch):
    """抖动节点在列表中显示「[抖]」并说明降级原因 (绿红横跳的治理可见化)。"""
    rows = [
        {"name": "抖动节点", "delay_ms": 90, "site": "谷歌", "speed": "1 Mbps",
         "current": False, "g_ok": True, "dead": False, "flap": True},
        {"name": "稳定节点", "delay_ms": 100, "site": "谷歌", "speed": "1 Mbps",
         "current": False, "g_ok": True, "dead": False, "flap": False},
    ]
    win.backend.nodes = lambda query="", limit=200: rows
    win.open_nodes()
    dlg = win._nodes_dialog
    nm_flap = dlg.row_labels["抖动节点"][0]
    nm_ok = dlg.row_labels["稳定节点"][0]
    assert "[抖]" in nm_flap.text() and "降级" in nm_flap.toolTip()
    assert "[抖]" not in nm_ok.text(), "稳定节点不应带抖动标注"


def test_delay_level_relative_bands():
    """延迟配色改为相对分档: 以本批最快为基准 (全池偏慢/偏快都按比例走)。"""
    import gui_coffee as gc
    # 全池偏慢 (最快 ~700ms): 只有明显掉队才黄/红
    assert gc._delay_level(700, 700) == "green"
    assert gc._delay_level(860, 700) == "green"      # ≤ 700×1.25 = 875
    assert gc._delay_level(1000, 700) == "yellow"    # ≤ 700×2 = 1400
    assert gc._delay_level(1500, 700) == "red"
    # 全池偏快 (最快 100ms): 比例同样收紧, 不拿绝对线误判
    assert gc._delay_level(120, 100) == "green"
    assert gc._delay_level(180, 100) == "yellow"
    assert gc._delay_level(260, 100) == "red"
    # 无基准: 退回原固定档兜底; 未测出延迟 = muted
    assert gc._delay_level(150, None) == "green"
    assert gc._delay_level(300, None) == "yellow"
    assert gc._delay_level(500, None) == "red"
    assert gc._delay_level(None, 500) == "muted"


def test_row_ping_color_follows_relative_best(win, qapp, monkeypatch):
    """列表行的延迟颜色跟随主窗基准: 全池最快 800ms 时, 950ms 必须显绿。

    (旧固定档 400ms 会把它误判成红 —— 用户明确要的"相对分档"在行渲染真实生效)
    """
    rows = [
        {"name": "慢一点的", "delay_ms": 950, "site": "谷歌", "speed": "1 Mbps",
         "current": False, "g_ok": True, "dead": False, "flap": False},
        {"name": "最快的", "delay_ms": 800, "site": "谷歌", "speed": "1 Mbps",
         "current": False, "g_ok": True, "dead": False, "flap": False},
    ]
    win.backend.nodes = lambda query="", limit=200: rows
    win.open_nodes()
    dlg = win._nodes_dialog
    win._fastest_ms = 800
    dlg.reload_rows()
    pl = dlg.row_labels["慢一点的"][2]
    assert win.theme["accent_on"] in pl.styleSheet(), \
        f"950ms 应以基准 800 判绿, 实际样式: {pl.styleSheet()}"


def test_apps_launch_closes_dialog_and_toasts(win, qapp, monkeypatch):
    """点软件行: 立刻收起二级菜单, 并在主界面提示「正在打开 XX…」。

    启动浏览器可能要先关旧实例 (数秒), 若弹窗不收起、提示被挡着,
    用户会以为「点了完全没反应」(本次报障)。
    """
    import smart_tools
    fake = {"name": "DemoApp", "exe": r"C:\Program Files\Demo\app.exe"}
    monkeypatch.setattr(smart_tools, "load_apps", lambda: [fake])
    launched = {}
    monkeypatch.setattr(win.backend, "cmd_launch_app",
                        lambda exe: launched.setdefault("exe", exe))

    win.open_apps()
    dlg = win._apps_dialog
    assert not dlg.isHidden(), "打开后弹窗应是可见状态"

    dlg._launch(fake["exe"])
    assert launched["exe"] == fake["exe"], "启动命令必须转发给后端"
    assert dlg.isHidden(), "点击后二级菜单必须收起 (回到一级界面)"
    assert "DemoApp" in win.lbl_toast.text() and not win.lbl_toast.isHidden()


def test_apps_row_has_kill_button_when_running(win, qapp, monkeypatch):
    """程序跑起来后, 软件盒行尾出现「✕ 退出」; 点击即让后端结束该程序。"""
    import smart_tools
    fake = {"name": "DemoApp", "exe": r"C:\Program Files\Demo\app.exe"}
    monkeypatch.setattr(smart_tools, "load_apps", lambda: [fake])
    win.open_apps()
    dlg = win._apps_dialog
    exe = fake["exe"]
    kb = dlg._kill_rows[exe]
    assert kb.isHidden(), "未运行时不应出现「退出」"

    monkeypatch.setattr(win.backend, "cmd_app_running", lambda e: True)
    dlg.refresh_running_state()
    assert not kb.isHidden(), "运行中必须出现「退出」入口"
    # 进程在跑但没经盒子代理启动 → 明确写「未代理」, 不再把"运行中"误标成已代理
    assert dlg._state_rows[exe].text() == "○ 运行中 · 未代理"
    monkeypatch.setattr(win.backend, "cmd_app_proxied", lambda e: True)
    dlg.refresh_running_state()
    assert dlg._state_rows[exe].text() == "● 已代理"

    killed = {}
    monkeypatch.setattr(win.backend, "cmd_close_app", lambda e: killed.setdefault("exe", e))
    kb.click()
    assert killed.get("exe") == exe, "点「退出」必须转发给后端结束进程"


def test_popup_has_live_status_area(win, qapp, net):
    """二级菜单头部自带状态区: 胶囊文案与 G 三态都和主窗同步。

    主窗口被二级菜单挡住时, 用户最关心的「现在在做什么」仍然可见 (用户要求)。
    """
    net.set_exit({"节点0": True})
    win.open_nodes()
    dlg = win._nodes_dialog
    # showEvent 已刷一次: 顶部胶囊与主窗同一文案、同一可见性
    assert dlg.lbl_pop_status.text() == win.lbl_status.text()
    assert not dlg.lbl_pop_status.isHidden()
    assert dlg.lbl_g.isHidden() == win.lbl_google.isHidden()

    # 出网复核出结论后, 主窗 G 亮起 → 弹窗的 G 跟着亮 (事件驱动 + 渲染同步)
    win.backend.refresh_google()
    assert pump_until(qapp, lambda: not win.lbl_google.isHidden(), timeout=8)
    win._render()
    assert not dlg.lbl_g.isHidden(), "有结论时弹窗的 G 必须显示"


# ---------------------------------------------------------------- 抓取看门狗 / 进度
def test_fetch_progress_updates_busy_label(win, qapp):
    """逐源进度上屏: 胶囊从固定一句话变为「抓取节点: xxx…」, 看得出在推进。"""
    b = win.backend
    b._busy(+1, "拉取节点中…")
    b._on_fetch_progress("抓取: freeclashnode…")
    assert b.busy_label.startswith("抓取节点:"), f"文案未更新: {b.busy_label!r}"
    b._busy(-1)


def test_fetch_watchdog_recovers_and_relays(win, qapp, monkeypatch):
    """抓取看门狗: 「抓取」文案连续超时 → busy 归零恢复可用 + 用现有节点接力测速。

    免费源偶发挂死时界面会永远"处理中" (用户报障); 接管后必须自动往下走。
    """
    b = win.backend
    monkeypatch.setattr(b, "cmd_test", lambda **k: None)
    b._busy(+1, "拉取节点中…")
    b.busy_label = "抓取节点中…"
    b.fetch_running = True
    b._grab_since = time.time() - gui_backend.FETCH_MAX_SEC - 1
    b._watch_fetch_timeout()
    assert b.busy_ops == 0 and b.fetch_running is False, "超时后必须恢复可用状态"
    assert not b._grab_since, "计时锚点应清零"


def test_fetch_completes_and_relays_to_test(win, qapp, monkeypatch):
    """正常路径: 抓取完成 → fetch_running 复位 → 代次 +1 并接力一轮测速。"""
    b = win.backend
    monkeypatch.setattr("fetch_nodes.run_fetch",
                        lambda **k: {"_total_uris": 3, "_clash_nodes": 1})
    relayed = []
    monkeypatch.setattr(b, "cmd_test", lambda **k: relayed.append(k))
    g0 = b._fetch_gen
    b.cmd_fetch_and_test()
    assert b._fetch_gen == g0 + 1, "每轮抓取代次 +1 (供超时接管作废旧收尾)"
    assert pump_until(qapp, lambda: not b.fetch_running, timeout=6)
    assert relayed and relayed[0].get("force") is True, "抓取完成应接力测速"


# ---------------------------------------------------------------- CLI↔界面 控制面 (--gui)
def test_cli_mailbox_drives_backend(win, qapp, monkeypatch):
    """--gui 控制面: 命令行投递的命令经 ctl/inbox 分派到既有 cmd_* (前后端同一入口)。"""
    import json as _json
    b = win.backend
    called = {}
    monkeypatch.setattr(b, "cmd_select_node", lambda n: called.setdefault("name", n))
    rid = "cli-test-mailbox.json"
    inbox = pc.RUNTIME / "ctl" / "inbox"
    done = pc.RUNTIME / "ctl" / "done" / rid
    (inbox / rid).write_text(
        _json.dumps({"cmd": "route_use", "args": {"name": "节点0"}}), encoding="utf-8")
    assert pump_until(qapp, lambda: done.exists(), timeout=5), "回执未落盘"
    assert called.get("name") == "节点0"
    res = _json.loads(done.read_text(encoding="utf-8"))
    assert res["ok"] and "受理" in res["msg"]


def test_control_heartbeat_and_stop(win, qapp):
    import json as _json
    info = _json.loads((pc.RUNTIME / "gui_ctl.json").read_text(encoding="utf-8"))
    assert info["enabled"] is True, "运行中的桌面版应开启控制面"
    win.backend.stop_control()
    info = _json.loads((pc.RUNTIME / "gui_ctl.json").read_text(encoding="utf-8"))
    assert info["enabled"] is False, "关窗必须关闭控制面 (否则 CLI 对着死界面空等)"


def test_result_file_change_invalidates_nodes_cache(win, qapp, net):
    """外部 (命令行) 改写结果文件后, 界面节点缓存必须立即失效并重算。"""
    b = win.backend
    net.set_delays(STANDARD_DELAYS)
    b.cmd_test(remount=True)
    assert _wait_idle(win, qapp)
    r1 = b.nodes("", 200)
    assert len(r1) >= 3 and b._result_key is not None

    # 模拟命令行测速后重写结果文件 (mtime/内容都变) → 缓存作废
    time.sleep(0.02)
    pt._atomic_write_json(pt.RESULT_FILE, {
        "updated_at": time.strftime("%Y-%m-%d %H:%M:%S"), "result_id": "rid-external-1",
        "total": 1, "google_ok": 1, "github_ok": 0, "both_ok": 0,
        "best": None, "results": [{"name": "节点0", "id": "id-节点0", "ok": True,
                                   "tags": ["G"], "delay_G": 90, "mbps": 0}]})
    assert b._check_result_changed()
    # 缓存已按新文件重算 (期间界面渲染可能已重新填充, 属正常) —— 内容必须只剩新结果
    r2 = b.nodes("", 200)
    assert [x["name"] for x in r2] == ["节点0"]


def test_nodes_dialog_search_retest_and_custom(win, qapp, net, monkeypatch):
    net.set_delays(STANDARD_DELAYS)
    win.backend.cmd_test(remount=True)
    assert _wait_idle(win, qapp)

    win.open_nodes()
    dlg = win._nodes_dialog
    # 等条件而不是固定 20ms (runner 上 IO/事件慢一拍就会读到空列表)
    dlg.ent_search.setText("节点2")
    assert pump_until(qapp, lambda: dlg.row_names == ["节点2"], timeout=6), dlg.row_names
    dlg.ent_search.setText("")
    assert pump_until(qapp, lambda: set(dlg.row_names) >= {"节点0", "节点1", "节点2"},
                      timeout=6), dlg.row_names

    # 弹窗里的「重新测速」: 真的再跑一轮 (延迟翻转 → 选到别的节点)
    net.set_delays({"节点0": (900, None), "节点1": (600, None), "节点2": (200, 250)})
    dlg.btn_retest.click()
    assert _wait_idle(win, qapp, timeout=20)
    assert net.current_node() == "节点2", "重新测速后按最新结果顶替"

    # 自定义线路 → 走 pc.add_custom_routes
    asked = {}
    monkeypatch.setattr(pc, "add_custom_routes",
                        lambda text: (asked.setdefault("text", text), (2, 1))[1])
    added, failed = win.backend.cmd_add_custom_routes("vless://demo")
    assert (added, failed) == (2, 1) and asked["text"] == "vless://demo"


# ---------------------------------------------------------------- 设置弹窗
def test_settings_dialog_real_actions(win, qapp, net, monkeypatch):
    import app_launcher
    asked = {}
    monkeypatch.setattr(app_launcher, "status", lambda: {"autostart": False, "mode": "source"})
    monkeypatch.setattr(app_launcher, "autostart_command", lambda *a, **k: "cmd --autostart")
    monkeypatch.setattr(app_launcher, "apply_actions",
                        lambda **kw: (asked.update(kw), {"installed": "", "desktop": r"C:\x.lnk"})[1])

    win.open_settings()
    dlg = win._settings_dialog
    assert dlg is not None and dlg.isVisible()

    dlg.btn_autostart.click()
    assert pump_until(qapp, lambda: asked.get("autostart") is True, timeout=5)
    assert pump_until(qapp, lambda: "开机自启已开启" in "\n".join(win._logs), timeout=5)

    asked.clear()
    dlg.btn_shortcut.click()
    assert pump_until(qapp, lambda: asked.get("shortcut") is True
                      and asked.get("start_menu") is True, timeout=5)
    assert pump_until(qapp, lambda: "桌面快捷方式已创建" in "\n".join(win._logs), timeout=5)

    # 日志框显示的是**真实**日志 (后端事件流)
    pump_until(qapp, lambda: "桌面快捷方式已创建" in dlg.txt_log.toPlainText(), timeout=5)

    # 打开 Edge: 没有浏览器 → 后端发 msg → 界面 toast (不写死)
    monkeypatch.setattr(smart_tools, "load_apps", lambda: [])
    dlg.btn_edge.click()
    assert pump_until(qapp, lambda: "未找到" in win.lbl_toast.text(), timeout=5)


def test_coffee_launch_browser_guarded_and_single(win, qapp, monkeypatch, tmp_path):
    """「打开 Edge(走代理)」: 真实调 launch_app; 连点只拉起一次; 核心没跑时给提示。"""
    exe = tmp_path / "msedge.exe"
    exe.write_bytes(b"MZ")
    edge = {"name": "Edge", "exe": str(exe), "args": [], "browser": True,
            "isolated": False, "home": "https://www.google.com"}
    launched = []
    gate = threading.Event()
    monkeypatch.setattr(smart_tools, "load_apps", lambda: [edge])
    monkeypatch.setattr(smart_tools, "launch_app",
                        lambda a, port, url: (launched.append((a["name"], url)), gate.wait(3)))

    win.backend.core_running = False
    # 核心没跑 → 提示, 不拉起
    monkeypatch.setattr(gui_backend, "core_running", lambda: False)
    win.backend.cmd_launch_browser()
    assert pump_until(qapp, lambda: "请先点" in win.lbl_toast.text()
                      or "请先" in "\n".join(win._logs), timeout=5)
    assert launched == []

    # 核心在线 → 只拉起一次 (连点两下)
    win.backend.core_running = True
    win.backend.cmd_launch_browser()
    win.backend.cmd_launch_browser()          # 第二下: 正在启动中 → 忽略
    gate.set()
    assert pump_until(qapp, lambda: bool(launched), timeout=5)
    for _ in range(20):
        qapp.processEvents()
        time.sleep(0.02)
    assert len(launched) == 1 and launched[0][0] == "Edge"


def test_titlebar_has_settings_minimize_close(win, qapp):
    """顶栏三键齐全: 设置 / 最小化 / 关闭。最小化按钮曾随一次工作区回退丢失,
    这里锁住它存在并走 showMinimized (用户报障: 云端包里没有最小化按钮)。"""
    assert win.btn_settings is not None and win.btn_close is not None
    assert win.btn_min.text() in ("—", "-"), f"最小化按钮不见了: {win.btn_min.text()!r}"
    assert "任务栏" in win.btn_min.toolTip()
    # 连接在构造时就绑定了 showMinimized, 测试里再 patch 实例属性拦不到已连的槽,
    # 所以这里验证"按钮在、可点、点击不抛异常" (frameless 下由平台完成最小化)
    win.btn_min.click()
    for _ in range(5):
        qapp.processEvents()


# ---------------------------------------------------------------- 弹窗动效 (居中缩放弹出 + 开关)
def test_popup_zoom_animation_actually_scales(win, qapp):
    """打开二级菜单必须真的「从中间放大」: 过程中能采样到小于基准的宽度。

    历史 bug: setFixedSize 把 QPropertyAnimation(b"size") 钉死, 动画形同虚设
    (用户只看到淡入, 没有缩放) —— 这条用例把真实缩放锁住。
    """
    win.open_nodes()
    dlg = win._nodes_dialog
    base = dlg._base_size[0]          # 基准尺寸; 不能取 show 后的瞬时尺寸 (首帧已是 0.6×)
    widths = []
    for _ in range(12):
        qapp.processEvents()
        time.sleep(0.03)
        widths.append(dlg.size().width())
    assert min(widths) < base - 1, f"弹出动画没有缩放 (全程最小 {min(widths)}px, 基准 {base}px)"
    assert dlg.size().width() == base, "动画结束后应复位到基准尺寸"


def test_popup_animation_can_be_disabled(win, qapp):
    """「界面动效」开关关闭: 直出全尺寸、不缩放 (state → 快照 → 注入弹窗)。"""
    pc.save_state({"animation": False})
    win.open_nodes()
    dlg = win._nodes_dialog
    assert dlg.anim_enabled is False
    assert dlg._pop_group is None, "关闭动效不应创建动画组"
    base = dlg.size().width()
    for _ in range(6):
        qapp.processEvents()
        time.sleep(0.05)
    assert dlg.size().width() == base, "关闭动效后窗口应保持基准尺寸, 无缩放过程"


def test_settings_animation_switch_persists(win, qapp):
    """设置里的「界面动效」开关: 点击翻转并持久化到 state.json。"""
    win.open_settings()
    dlg = win._settings_dialog
    assert dlg.btn_animation.text() == "开", "默认应为开"
    dlg.btn_animation.click()
    assert pump_until(qapp, lambda: dlg.btn_animation.text() == "关", timeout=5)
    assert pc.load_state().get("animation") is False, "开关状态必须持久化"
    dlg.btn_animation.click()
    assert pump_until(qapp, lambda: dlg.btn_animation.text() == "开", timeout=5)
    assert pc.load_state().get("animation") is True