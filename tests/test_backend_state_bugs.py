# -*- coding: utf-8 -*-
"""无头后端 (gui_backend) 状态机回归 —— 对应用户报障:

  * 「已经停止加速了, 界面却提示加速中」 → 运行态必须以真实查询为准, 不用单次返回值/缓存
  * 「测速完提示不对 / 谷歌不可达」     → Google 结论随核心停机即刻作废, 过期探测不得覆盖
  * 「卡在正在打开 Edge」               → launch 卡死要能复位界面; 浏览器关不掉要降级而非报错
全部用 FakeCore + monkeypatch 精确构造, 不依赖网络与时序。
"""
from __future__ import annotations

import threading
import time

import pytest

import proxy_common as pc
import proxy_test as pt
import smart_tools

import gui_backend


def _wait(cond, timeout: float = 8.0) -> bool:
    t0 = time.time()
    while time.time() - t0 < timeout:
        if cond():
            return True
        time.sleep(0.02)
    return bool(cond())


def _stop_poll(b) -> None:
    """让轮询线程停下, 否则它每 3s 把状态改回去, 断言会抖动。"""
    b._closing.set()
    b._poll_tick.set()
    for t in list(threading.enumerate()):
        if t is not threading.current_thread() and t.name == "backend-poll":
            t.join(2.0)


@pytest.fixture()
def b(iso, fake_proxies, core, qapp):
    pc.write_config(pc.load_proxies(), "节点0")
    core.boot()
    old = getattr(pt, "_speed_sink", None)
    be = gui_backend.Backend(auto_startup=False)
    _stop_poll(be)
    yield be
    be.close()
    try:
        pt.set_speed_sink(old)
    except Exception:
        pass


# ---------------------------------------------------------------- 运行态
def test_stop_failure_keeps_core_running(b, monkeypatch):
    """stop_core 没成功 → 快照不能报「未加速」。"""
    b.core_running = True
    monkeypatch.setattr(gui_backend, "stop_core", lambda: False)
    monkeypatch.setattr(gui_backend, "set_system_proxy", lambda *a, **k: True)
    monkeypatch.setattr(b, "refresh_google", lambda: None)
    monkeypatch.setattr(b, "kick_poll", lambda: None)

    b.cmd_stop()
    assert _wait(lambda: b.busy_ops == 0), "停止流程应收尾"
    assert b.snapshot()["core"]["running"] is True, "核心没停成, 快照却报未加速"


def test_start_success_not_erased_by_slow_probe(b, monkeypatch):
    """挂载成功 = 核心在跑; 启动后那次即时探测的假阴性不能把界面打成「未加速」。"""
    b.core_running = False
    monkeypatch.setattr(gui_backend, "ensure_mounted_full", lambda *a, **k: True)
    monkeypatch.setattr(gui_backend.pt, "resolve_start_route",
                        lambda names: ("节点1", "rid"))
    monkeypatch.setattr(gui_backend.pt, "verify_exit_failover",
                        lambda **k: {"verdict": "timeout"})
    monkeypatch.setattr(gui_backend, "core_running", lambda: False)   # 探测慢
    monkeypatch.setattr(b, "refresh_google", lambda: None)
    monkeypatch.setattr(b, "kick_poll", lambda: None)

    b.cmd_start()
    assert _wait(lambda: b.busy_ops == 0)
    assert b.snapshot()["core"]["running"] is True


def test_start_after_failover_updates_live_route(b, monkeypatch):
    """点开始加速: 选线 X → 复核发现 X 不通自动换 Y → 界面『当前线路』必须是 Y。"""
    b.core_running = False
    monkeypatch.setattr(gui_backend, "ensure_mounted_full", lambda *a, **k: True)
    monkeypatch.setattr(gui_backend.pt, "resolve_start_route",
                        lambda names: ("节点X", "rid-1"))
    monkeypatch.setattr(gui_backend.pt, "verify_exit_failover",
                        lambda **k: {"verdict": "ok", "switched": True,
                                    "route": "节点Y"})
    monkeypatch.setattr(b, "refresh_google", lambda: None)
    monkeypatch.setattr(b, "kick_poll", lambda: None)

    b.cmd_start()
    assert _wait(lambda: b.busy_ops == 0)
    assert b.live_route == "节点Y" and b.snapshot()["core"]["route"] == "节点Y"


def test_toggle_power_decides_by_live_state_not_cache(b, monkeypatch):
    """缓存说在跑、实际已停 → 点按钮应启动, 而不是再发一次「停止」。"""
    b.core_running = True
    calls = []
    monkeypatch.setattr(gui_backend, "core_running", lambda: False)
    monkeypatch.setattr(b, "cmd_stop", lambda: calls.append("stop"))
    monkeypatch.setattr(b, "cmd_start", lambda: calls.append("start"))

    b.cmd_toggle_power()
    assert _wait(lambda: calls == ["start"]), f"按缓存决策会误停, 实际 {calls}"


# ---------------------------------------------------------------- Google 三态
def test_google_verdict_dropped_when_poll_sees_core_down(b, monkeypatch):
    """轮询发现核心停了 → 旧结论立刻作废, 不能等下一次定时探测。"""
    b.core_running = True
    b.live_route = "节点0"
    monkeypatch.setattr(gui_backend, "probe_google_via_proxy",
                        lambda *a, **k: "ok")
    b.refresh_google()
    assert _wait(lambda: b._probe_verdict == "ok")

    b.core_running = False
    b.live_route = ""
    b._emit("status")                 # 模拟轮询线程发现停机后的那次通知

    assert b.snapshot()["google"]["verdict"] is None, \
        "核心已停, 顶部还挂着上一轮的 Google 结论"


def test_stale_probe_result_discarded_after_route_change(b, monkeypatch):
    """换线路前发起的旧探测 (慢) 迟到返回 → 不得覆盖新线路的结论。"""
    calls = []
    gate = threading.Event()

    def slow_probe(*a, **k):
        calls.append(1)
        if len(calls) == 1:
            gate.wait(3.0)
            return "fail"
        return "ok"

    monkeypatch.setattr(gui_backend, "probe_google_via_proxy", slow_probe)
    b.core_running = True
    b.live_route = "节点A"
    b.refresh_google()
    assert _wait(lambda: len(calls) == 1)

    b.live_route = "节点B"
    b.refresh_google()
    assert _wait(lambda: len(calls) == 2)
    assert _wait(lambda: b._probe_verdict == "ok")
    gate.set()
    time.sleep(0.4)
    assert b._probe_verdict == "ok", "旧线路迟到的 fail 覆盖了本轮结论"


# ---------------------------------------------------------------- 启动链路
def test_launch_watchdog_resets_stuck_state(b, monkeypatch, tmp_path):
    """launch_app 卡死时 launching/busy 必须被复位, 界面不会永久「正在打开…」。"""
    exe = tmp_path / "tool.exe"
    exe.write_bytes(b"MZ")
    app = {"name": "工具", "exe": str(exe), "args": [], "browser": False,
           "isolated": True, "home": ""}
    monkeypatch.setattr(smart_tools, "load_apps", lambda: [app])

    def stuck(*a, **k):
        time.sleep(30)

    monkeypatch.setattr(smart_tools, "launch_app", stuck)
    monkeypatch.setattr(gui_backend, "_LAUNCH_WATCHDOG", 0.4, raising=False)

    b.core_running = True
    b.cmd_launch_app(str(exe))
    assert _wait(lambda: (not b._launching) and b.busy_ops == 0, timeout=6), \
        "启动卡死后状态未复位"


def test_browser_launch_survives_unclosable_instance(monkeypatch, tmp_path):
    """浏览器常驻关不干净时降级独立配置打开 (保证打得开且走代理), 不抛错。"""
    exe = tmp_path / "msedge.exe"
    exe.write_bytes(b"MZ")
    launched = {}

    def fake_popen(args, **kw):
        launched["args"] = list(args)

        class P:
            pid = 1234
        return P()

    monkeypatch.setattr(smart_tools, "close_running_browser", lambda *a, **k: False)
    monkeypatch.setattr(smart_tools.subprocess, "Popen", fake_popen)

    app = {"name": "Edge", "exe": str(exe), "args": [], "browser": True,
           "isolated": False, "home": "https://www.google.com"}
    p = smart_tools.launch_app(app, 7890)
    assert p.pid == 1234
    assert any("--user-data-dir=" in a for a in launched["args"])
