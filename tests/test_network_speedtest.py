# -*- coding: utf-8 -*-
"""网络层: 选线模式 / 延迟优先选线 / 异步下载测速 / 出网复核三态 / 挂载 / 切换。

本轮新增的重点 (对应「Google 明明可达却显示不可达」与新选线策略):
  * 选线默认「延迟最低」, 下载速度不参与选线 (只记录速度)
  * 延迟测速 → 挂载 → 连接可用; 下载速度在挂载之后**异步**测, 不阻塞/不改线路
  * 下载最快 / 访问最快 两种模式可切换 (apply_select_mode), 只有用户主动切换才换线路
  * 出网复核三态: ok / fail(确定不通 → 换线) / timeout(未确定 → 不换线, 不报不可达)
  * 新旧轮次隔离: 旧一轮的后台测速不能覆盖新一轮结果
"""
from __future__ import annotations

import json
import threading
import time

import pytest

import proxy_common as pc
import proxy_test as pt


# ---------------------------------------------------------------- 工具
def _result_file() -> dict:
    return json.loads(pt.RESULT_FILE.read_text(encoding="utf-8"))


def _write_result(best_name: str, rid: str, names=("节点0", "节点1", "节点2")):
    """直接写一份合法的 speedtest_results.json (模拟上一轮测速产物)。"""
    rows = [{"name": n, "id": f"id-{n}", "ok": n == best_name, "tags": ["G", "H"] if n == best_name else [],
             "delay_G": 100 if n == best_name else None, "delay_H": 120 if n == best_name else None,
             "tested": True} for n in names]
    pt._atomic_write_json(pt.RESULT_FILE, {
        "updated_at": time.strftime("%Y-%m-%d %H:%M:%S"), "result_id": rid,
        "total": len(names), "google_ok": 1, "github_ok": 1, "both_ok": 1,
        "best": {"name": best_name, "tags": ["G", "H"], "delay_G": 100, "delay_H": 120},
        "results": rows,
    })


@pytest.fixture()
def net(iso, fake_proxies, core):
    """默认网络: 核心在线且已载入配置 (3 个节点)。"""
    pc.write_config(pc.load_proxies(), "节点0")
    core.boot()
    return core


@pytest.fixture()
def ensure_no_speed_task(iso):
    """每个用例结束后确保没有遗留的后台下载测速线程。"""
    yield
    pt.cancel_speed(wait=True, timeout=5.0)


# ---------------------------------------------------------------- 选线模式 / 首轮
def test_first_round_picks_lowest_latency_and_mounts(net, ensure_no_speed_task):
    """默认「延迟最低」: 选延迟最小的节点并挂载; 下载速度不参与选线。"""
    net.set_delays({"节点0": (150, None), "节点1": (300, 400), "节点2": (500, 600)})
    net.set_speed({"节点0": 1, "节点1": 8, "节点2": 2})     # 节点1 下载最快, 但延迟不是最低

    res = pt.run_test(do_speed=False)

    assert res["ok"] is True
    s = res["summary"]
    assert s["best"] == "节点0", "默认按延迟最低选: 150ms 的节点0, 不是速度最快的节点1"
    assert s["select_mode"] == "latency"
    assert s["mounted"] is True
    assert s["google_ok"] == 3 and s["github_ok"] == 2 and s["both_ok"] == 2
    assert net.current_node() == "节点0", "核心实际出网线路必须切到本轮最优"
    st = pc.load_state()
    assert st["best"] == "节点0" and st["route"] == "节点0" and st["manual"] is False
    assert st["select_mode"] == "latency"
    assert st.get("mounted_result_id") == _result_file()["result_id"]
    # mount_route 语义: 核心已在线路上时不再重复下发切组 (不打断已有连接),
    # 只补 mark_mounted —— 这里启动时 BEST 已指向 节点0, 所以不应有 set_group。
    assert ("set_group", ("BEST", "节点0")) not in net.log
    assert st["route"] == net.current_node() == "节点0"


def test_default_selection_records_speed_but_does_not_use_it(net, ensure_no_speed_task):
    """下载速度照样测/记录 (供展示与「下载最快」模式), 但默认选线不用它。"""
    net.set_delays({"节点0": (150, None), "节点1": (300, 400), "节点2": (500, 600)})
    net.set_speed({"节点0": 1, "节点1": 8, "节点2": 2})

    res = pt.run_test(do_speed=True, async_speed=False)      # 同步做完下载测速
    assert res["ok"] and res["summary"]["best"] == "节点0"
    assert res["summary"]["speed_pending"] is False

    rows = {r["name"]: r for r in _result_file()["results"]}
    assert rows["节点1"]["mbps"] > rows["节点0"]["mbps"] > 0, "速度必须被记录"
    assert net.current_node() == "节点0", "速度最快的是节点1, 但线路仍是延迟最低的节点0"
    assert pc.load_state()["best_mbps"] == rows["节点0"]["mbps"]


def test_pick_best_modes():
    """三种选线模式的口径: 延迟最低 / 访问最快(双站优先) / 下载最快。"""
    rows = [
        {"name": "单站快", "ok": True, "tags": ["G"], "delay_G": 100, "delay_H": None, "mbps": 0},
        {"name": "双站中", "ok": True, "tags": ["G", "H"], "delay_G": 300, "delay_H": 400, "mbps": 2},
        {"name": "双站慢但高速", "ok": True, "tags": ["G", "H"], "delay_G": 500, "delay_H": 600, "mbps": 9},
        {"name": "挂了", "ok": False, "tags": [], "delay_G": 50, "delay_H": 60},
    ]
    assert pt.pick_best(rows, "latency")["name"] == "单站快"
    assert pt.pick_best(rows, "access")["name"] == "双站中"        # 双站优先, 再比延迟
    assert pt.pick_best(rows, "download")["name"] == "双站慢但高速"   # 速度最高

    # 「下载最快」但这一轮还没有任何速度数据 → 退回按延迟选 (不能选错/崩)
    no_speed = [dict(r, mbps=0) for r in rows]
    assert pt.pick_best(no_speed, "download")["name"] == "单站快"


def test_select_mode_state_roundtrip_and_validation(iso):
    assert pt.get_select_mode() == "latency"       # 默认
    assert pt.set_select_mode("access") == "access"
    assert pt.get_select_mode() == "access"
    assert pc.load_state()["select_mode"] == "access"
    with pytest.raises(ValueError):
        pt.set_select_mode("fastest-ever")
    assert pt.get_select_mode() == "access", "非法模式不能把已存的值弄坏"
    assert pt.normalize_select_mode("下载最快") == "latency"   # 未知值一律回落默认
    assert pt.mode_label("download") == "下载最快"


def test_rank_candidates_and_candidates_follow_mode(net):
    rows = [
        {"name": "A", "ok": True, "tags": ["G"], "delay_G": 100, "delay_H": None, "mbps": 0},
        {"name": "B", "ok": True, "tags": ["G", "H"], "delay_G": 300, "delay_H": 400, "mbps": 2},
        {"name": "C", "ok": True, "tags": ["G", "H"], "delay_G": 500, "delay_H": 600, "mbps": 9},
    ]
    assert pt.rank_candidates(rows, mode="latency") == ["A", "B", "C"]
    assert pt.rank_candidates(rows, mode="access") == ["B", "C", "A"]
    assert pt.rank_candidates(rows, mode="download") == ["C", "B", "A"]


def test_apply_select_mode_switches_route_and_state(net, ensure_no_speed_task):
    """切换选线模式 (用户主动动作) → 按最新结果重新选优并挂载。"""
    net.set_delays({"节点0": (150, None), "节点1": (300, 400), "节点2": (500, 600)})
    net.set_speed({"节点0": 1, "节点1": 2, "节点2": 8})
    pt.run_test(do_speed=True, async_speed=False)
    assert net.current_node() == "节点0" and pc.load_state()["best"] == "节点0"

    # → 访问最快: 双站可用的节点里延迟最低的是节点1
    info = pt.apply_select_mode("access", log_fn=lambda m: None)
    assert info["mode"] == "access" and info["best"] == "节点1" and info["switched"] is True
    assert net.current_node() == "节点1"
    st = pc.load_state()
    assert st["select_mode"] == "access" and st["best"] == "节点1" and st["route"] == "节点1"
    assert st["manual"] is False

    # → 下载最快: mbps 最高的节点2
    info = pt.apply_select_mode("download", log_fn=lambda m: None)
    assert info["mode"] == "download" and info["best"] == "节点2" and info["switched"] is True
    assert net.current_node() == "节点2"
    assert pc.load_state()["best"] == "节点2"

    # 非法模式: 只报错, 不改 state / 线路
    info = pt.apply_select_mode("nope", log_fn=lambda m: None)
    assert info["error"] and info["switched"] is False
    assert pc.load_state()["select_mode"] == "download" and net.current_node() == "节点2"


def test_apply_select_mode_without_results_is_harmless(iso, net):
    info = pt.apply_select_mode("download", log_fn=lambda m: None)
    assert info["error"] is None and info["best"] == "" and info["switched"] is False
    assert pt.get_select_mode() == "download", "模式本身要保存住, 下次测速就按它选"
    assert net.current_node() == "节点0", "没有结果时不能乱切线路"


# ---------------------------------------------------------------- 二次切换 / 重挂
def test_second_round_switches_to_new_best(net, ensure_no_speed_task):
    """回归『第二次点击不切换节点, 卡在上一个节点』。"""
    net.set_delays({"节点0": (600, None), "节点1": (300, 400), "节点2": (500, 600)})
    r1 = pt.run_test(do_speed=False)
    assert r1["summary"]["best"] == "节点1"
    rid1 = _result_file()["result_id"]

    net.set_delays({"节点0": (600, None), "节点1": (350, None), "节点2": (200, 250)})
    r2 = pt.run_test(do_speed=False)

    assert r2["ok"] is True
    assert r2["summary"]["best"] == "节点2", "第二轮必须重新选优, 不能沿用上一轮"
    assert r2["summary"]["mounted"] is True
    assert net.current_node() == "节点2", "核心实际线路必须切换"
    st = pc.load_state()
    assert st["route"] == "节点2" and st["best"] == "节点2"
    assert _result_file()["result_id"] != rid1
    assert st["mounted_result_id"] == _result_file()["result_id"]


def test_second_round_same_best_still_remounts(net, ensure_no_speed_task):
    """两轮最优同名时也要照常挂载并刷新 mounted_result_id (不能因"挂过"跳过)。"""
    net.set_delays({"节点0": (600, None), "节点1": (300, 400), "节点2": (500, 600)})
    pt.run_test(do_speed=False)
    assert net.current_node() == "节点1"
    rid1 = pc.load_state()["mounted_result_id"]
    n_set = sum(1 for k, _ in net.log if k == "set_group")

    r2 = pt.run_test(do_speed=False)

    assert r2["ok"] and r2["summary"]["best"] == "节点1" and r2["summary"]["mounted"] is True
    # 第二轮最优与当前线路同名: mount_route 不重复下发切组 (不打断连接),
    # 但必须照常刷新挂载标记 —— 断言落在 mounted_result_id 上 (下面)。
    rid2 = pc.load_state()["mounted_result_id"]
    assert rid2 == _result_file()["result_id"] and rid2 != rid1, "每轮结果标识必须不同"


def test_mount_false_does_not_mark_result(net):
    """核心没在跑时只测不挂 (定时任务语义): 不能写 mounted 标记, 下次启动才会用新结果。"""
    net.set_delays({"节点0": (600, None), "节点1": (150, 400), "节点2": (400, 500)})
    res = pt.run_test(do_speed=False, mount=False)

    assert res["ok"] and res["summary"]["mounted"] is False
    st = pc.load_state()
    assert not st.get("mounted_result_id") and not st.get("mounted_best_at")
    assert st["best"] == "节点1"
    assert net.current_node() == "节点0", "mount=False 不允许切线路"
    assert pt.pending_best()[0] == "节点1"


def test_mount_rejected_reports_failure_and_stays_retryable(net):
    """核心拒绝切组 → 如实返回 mounted=False、不写 mounted 标记, 重试还能挂上。"""
    net.set_delays({"节点0": (600, None), "节点1": (150, 400), "节点2": (400, 500)})
    net.deny_group_set.add("BEST")

    res = pt.run_test(do_speed=False, top=8)

    assert res["ok"] is True and res["summary"]["mounted"] is False
    st = pc.load_state()
    assert not st.get("mounted_result_id")
    assert net.current_node() == "节点0"
    assert pt.pending_best()[0] == "节点1", "未挂载的最新最优必须可被启动/重试流程取用"

    net.deny_group_set.clear()
    ok, name = pt.remount_latest_best()
    assert ok and name == "节点1"
    assert net.current_node() == "节点1"
    assert pc.load_state()["mounted_result_id"] == _result_file()["result_id"]


def test_all_nodes_unavailable_keeps_previous_results(net):
    """全部节点不可达 (本机断网/Google 被墙) → 不覆盖上一次好结果, 线路保持原样。"""
    net.set_delays({"节点0": (150, None), "节点1": (300, 400), "节点2": (500, 600)})
    pt.run_test(do_speed=False)
    before = _result_file()
    route_before = pc.load_state()["route"]

    net.set_delays({"节点0": (None, None), "节点1": (None, None), "节点2": (None, None)})
    res = pt.run_test(do_speed=False, top=8)

    assert res["ok"] is False and res["error"] == "所有节点均不可用"
    after = _result_file()
    assert after["updated_at"] == before["updated_at"], "一次全灭不能把历史结果清空"
    assert after["result_id"] == before["result_id"]
    assert pc.load_state()["route"] == route_before
    assert net.current_node() == route_before


# ---------------------------------------------------------------- 异步下载测速
def _gated_measure(monkeypatch, started: threading.Event, gate: threading.Event,
                   result=None):
    """把 measure_download 换成"卡在 gate 上"的版本: 用来证明 run_test 不被下载测速阻塞。"""
    import proxy_test as _pt

    def fake(name, *a, **k):
        started.set()
        gate.wait(5.0)
        return result or {"speed_ok": True, "mbps": 1.5, "bytes": 100000, "seconds": 1.0}

    monkeypatch.setattr(_pt, "measure_download", fake)


def test_latency_phase_returns_and_mounts_before_download_speed(net, monkeypatch,
                                                               ensure_no_speed_task):
    """延迟测完 → 立刻挂载 (线路可用) → 返回; 下载测速在后台异步做, 不阻塞调用方。"""
    net.set_delays({"节点0": (150, None), "节点1": (300, 400), "节点2": (500, 600)})
    started, gate = threading.Event(), threading.Event()
    _gated_measure(monkeypatch, started, gate,
                   {"speed_ok": True, "mbps": 3.25, "bytes": 200000, "seconds": 2.0})

    res = pt.run_test(do_speed=True)          # async_speed 默认 True

    # run_test 已经返回: 线路挂好了, 但下载测速还卡在 gate 上 → 说明没被它阻塞
    assert res["ok"] and res["summary"]["mounted"] is True
    assert res["summary"]["best"] == "节点0" and net.current_node() == "节点0"
    assert res["summary"]["speed_pending"] is True
    assert gate.is_set() is False, "run_test 返回时下载测速还没跑完 (异步)"
    assert started.wait(3), "后台测速应该已经启动"
    assert pt.speed_running() is True

    gate.set()
    assert pt.wait_speed(timeout=5) is True
    assert pt.speed_running() is False

    rows = {r["name"]: r for r in _result_file()["results"]}
    assert rows["节点0"]["mbps"] == 3.25, "后台测速完成后速度写回本轮结果"
    assert net.current_node() == "节点0", "后台下载测速不得改线路"
    assert pc.load_state()["best"] == "节点0"


def test_async_speed_does_not_change_route_even_if_speed_winner_differs(net,
                                                                       ensure_no_speed_task):
    """后台下载测速只记速度; 速度更快的是别的节点也不能自动换线 (除非用户选「下载最快」)。"""
    net.set_delays({"节点0": (150, None), "节点1": (300, 400), "节点2": (500, 600)})
    net.set_speed({"节点0": 1, "节点1": 8, "节点2": 2})

    res = pt.run_test(do_speed=True)
    assert res["ok"] and res["summary"]["speed_pending"] is True
    assert pt.wait_speed(5) is True

    rows = {r["name"]: r for r in _result_file()["results"]}
    assert rows["节点1"]["mbps"] > rows["节点0"]["mbps"], "节点1 速度确实更快"
    assert net.current_node() == "节点0", "默认模式下后台测速不得改线路"
    assert pc.load_state()["best"] == "节点0"
    assert ("set_group", ("BEST", "节点1")) not in net.log

    # 用户主动切到「下载最快」→ 这才切到最快的节点1
    info = pt.apply_select_mode("download", log_fn=lambda m: None)
    assert info["switched"] is True and info["best"] == "节点1"
    assert net.current_node() == "节点1"


def test_stale_speed_phase_does_not_overwrite_new_round(net):
    """上一轮的后台测速结果不能覆盖新一轮的结果 (rid 不匹配即丢弃)。"""
    net.set_delays({"节点0": (150, None), "节点1": (300, 400), "节点2": (500, 600)})
    net.set_speed({"节点1": 4, "节点0": 1})
    r1 = pt.run_test(do_speed=False)
    rid1 = r1["summary"]["result_id"]

    net.set_delays({"节点0": (600, None), "节点1": (300, 400), "节点2": (500, 600)})
    r2 = pt.run_test(do_speed=False)
    rid2 = r2["summary"]["result_id"]
    assert rid2 != rid1

    stale = pt.run_speed_phase(rid1)          # 假装旧轮次的后台任务此刻才跑
    assert stale["ok"] is False and stale.get("stale") is True
    data = _result_file()
    assert data["result_id"] == rid2
    assert not any(r.get("mbps") for r in data["results"]), "旧轮次不能把速度写进新结果"

    # 同一轮 (rid 对得上) 才允许写回
    ok = pt.run_speed_phase(rid2)
    assert ok["ok"] is True and ok["measured"] >= 1
    assert any(r.get("mbps") for r in _result_file()["results"])


def test_cancel_speed_stops_background_task(net, monkeypatch, ensure_no_speed_task):
    """取消/关闭窗口: 后台下载测速必须能被叫停, 不留悬挂线程, 线路不被改。"""
    net.set_delays({"节点0": (150, None), "节点1": (300, 400), "节点2": (500, 600)})
    started, gate = threading.Event(), threading.Event()
    _gated_measure(monkeypatch, started, gate)

    pt.run_test(do_speed=True)
    assert started.wait(3), "后台测速应该已经开始"
    assert pt.speed_running() is True

    pt.cancel_speed(wait=False)        # 先设取消标志
    gate.set()                         # 放行当前这次下载
    assert pt.wait_speed(5) is True
    assert pt.speed_running() is False
    assert net.current_node() == "节点0"
    assert pt.measure_download is not None


def test_spawn_speed_phase_is_single_flight(net, ensure_no_speed_task):
    """同一轮只允许一个后台测速线程; wait_speed 之后可以再起下一轮。"""
    net.set_delays({"节点0": (150, None), "节点1": (300, 400), "节点2": (500, 600)})
    net.set_speed({"节点1": 3, "节点0": 1})
    res = pt.run_test(do_speed=True)
    rid = res["summary"]["result_id"]
    assert pt.spawn_speed_phase(rid) is False, "同一轮已在测 → 不重复起线程"
    assert pt.wait_speed(5) is True
    assert pt.spawn_speed_phase(rid) is True, "上一轮测完了 → 允许再测"
    assert pt.wait_speed(5) is True


# ---------------------------------------------------------------- 真实出网复核 (三态)
def test_verify_exit_failover_after_speedtest(net, ensure_no_speed_task):
    """测速最优 (节点0) 的 7890 真实出网**确定不通** → 自动换到能出网的候选 (节点1)。"""
    net.set_delays({"节点0": (150, None), "节点1": (300, 400), "节点2": (500, 600)})
    net.set_exit({"节点0": False, "节点1": True})

    res = pt.run_test(do_speed=False, verify_exit=True)

    assert res["ok"] is True
    s = res["summary"]
    assert s["best"] == "节点0", "测速口径的最优仍然是节点0 (best 不被污染)"
    assert s["exit_verdict"] == "ok" and s["exit_ok"] is True
    assert s["route"] == "节点1", "真实出网复核后实际线路换到可出网的候选"
    assert net.current_node() == "节点1"
    st = pc.load_state()
    assert st["best"] == "节点0" and st["route"] == "节点1" and st["manual"] is False


def test_verify_exit_all_candidates_dead_reports_false(net, ensure_no_speed_task):
    """所有候选真实出网都**确定**不通 → 如实报告 fail, BEST 复原到测速最优。"""
    net.set_delays({"节点0": (150, None), "节点1": (300, 400), "节点2": (500, 600)})
    net.set_exit({"节点0": False, "节点1": False, "节点2": False})

    res = pt.run_test(do_speed=False, verify_exit=True)

    assert res["ok"] and res["summary"]["mounted"] is True
    assert res["summary"]["exit_verdict"] == "fail"
    assert res["summary"]["exit_ok"] is False
    assert res["summary"]["route"] == "节点0"
    assert net.current_node() == "节点0", "没有可用候选时保持测速最优线路"
    assert pc.check_google_via_proxy() is False


def test_verify_exit_timeout_is_inconclusive_and_keeps_route(net, ensure_no_speed_task):
    """出网探测超时 → 未确定: 不换线、不宣称不可达 (不能拿用户的线路去赌)。"""
    net.set_delays({"节点0": (150, None), "节点1": (300, 400), "节点2": (500, 600)})
    net.set_exit({"节点0": "timeout"})            # 探测超时, 不是确定不通

    res = pt.run_test(do_speed=False, verify_exit=True)

    assert res["ok"] is True
    s = res["summary"]
    assert s["best"] == "节点0" and s["route"] == "节点0"
    assert s["exit_verdict"] == "timeout"
    assert s["exit_ok"] is False, "未确定 ≠ 可达, 但不能当不可达显示"
    assert net.current_node() == "节点0", "探测超时不换线"
    assert ("set_group", ("BEST", "节点1")) not in net.log, "超时不得尝试切候选"
    assert pc.probe_google_via_proxy() == "timeout"


def test_failover_unreachable_switches_and_marks_route(net):
    """failover_unreachable 本身: 当前线路确定不通 → 按候选顺序换线并写 route。"""
    rows = [
        {"name": "节点1", "id": "id-节点1", "ok": True, "tags": ["G", "H"],
         "delay_G": 300, "delay_H": 400, "mbps": 4},
        {"name": "节点2", "id": "id-节点2", "ok": True, "tags": ["G", "H"],
         "delay_G": 500, "delay_H": 600, "mbps": 1},
    ]
    pt._atomic_write_json(pt.RESULT_FILE, {
        "updated_at": time.strftime("%Y-%m-%d %H:%M:%S"), "result_id": "rid-failover-1",
        "total": 2, "google_ok": 2, "github_ok": 2, "both_ok": 2,
        "best": {"name": "节点1", "tags": ["G", "H"], "delay_G": 300, "delay_H": 400},
        "results": rows,
    })
    pc.set_route_state("节点1", manual=True)
    net.set_route("节点1")
    net.set_exit({"节点1": False, "节点2": True})

    ok, name = pt.failover_unreachable(delay=0.0)

    assert ok and name == "节点2"
    assert net.current_node() == "节点2"
    st = pc.load_state()
    assert st["route"] == "节点2" and st["manual"] is False
    assert pt.rank_candidates(rows) == ["节点1", "节点2"]


def test_verify_exit_failover_timeout_verdict_is_noop(net):
    """verify_exit_failover 收到 timeout → 原样保持, 不算换线成功。"""
    pc.set_route_state("节点1", manual=True)
    net.set_route("节点1")
    r = pt.verify_exit_failover(probe=lambda: "timeout", delay=0.0)
    assert r["verdict"] == "timeout" and r["switched"] is False
    assert r["route"] == "节点1"
    assert net.current_node() == "节点1"


def test_detect_foreign_core(net):
    """另一个副本的核心占着 9090 且 secret 不同 → detect_foreign_core() 为 True (只提示不杀)。"""
    pc.get_secret()
    net.require_secret = "other-copy-secret"
    assert pc.detect_foreign_core() is True

    net.require_secret = None                 # 接受任意非空 Bearer → 是本副本可用的核心
    assert pc.detect_foreign_core() is False

    net.down = True                           # 核心没跑 → 不是"别的副本"
    assert pc.detect_foreign_core() is False


# ---------------------------------------------------------------- 脏数据 / 数据契约
def test_dirty_legacy_delay_values_are_sanitized(net, ensure_no_speed_task):
    """实测故障数据: 老版本把 (name, tag, delay) 三元组塞进 delay_G/delay_H。

    后果: ok_g/ok_h 把 3375 个节点全算成"通", 选出伪最优。当前实现必须:
      * test_delay_batch 收到三元组时只取延迟值 (int / None)
      * 结果文件里的 delay 字段一律 int|None (GUI 按两个变量解包不能炸)
    """
    assert pc.as_delay(["x", "G", None]) is None
    assert pc.as_delay(["x", "G", 120]) == 120
    assert pc.as_delay("250") == 250 and pc.as_delay(True) is None and pc.as_delay(-5) is None

    # 模拟老版本 delay_test 返回三元组 (name, tag, ms) —— 现在必须被拆开
    def legacy_delay(name, url=pc.GOOGLE_TEST_URL, timeout=5000):
        return (name, "G" if "google" in url else "H", 180)

    import proxy_common
    orig = proxy_common.delay_test
    try:
        pt.delay_test = legacy_delay
        rows = pt.test_delay_batch(["节点0", "节点1"], workers=2, timeout_ms=1000)
    finally:
        pt.delay_test = orig
    assert all(isinstance(r["delay_G"], int) and isinstance(r["delay_H"], int) for r in rows)
    assert all(r["ok"] for r in rows)

    # 整轮跑完后写出的结果/状态同样是 int|None, 不会再出现 list
    net.set_delays({"节点0": (900, None), "节点1": (300, 400), "节点2": (500, 600)})
    pt.run_test(do_speed=False)
    data = _result_file()
    for r in data["results"]:
        assert r["delay_G"] is None or isinstance(r["delay_G"], int)
        assert r["delay_H"] is None or isinstance(r["delay_H"], int)
    st = pc.load_state()
    assert isinstance(st["best_delay_G"], int) and isinstance(st["best_delay_H"], int)


def test_ok_counts_reflect_real_reachability(net, ensure_no_speed_task):
    """ok_g / ok_h / ok_both 必须反映真实可达性, 不能全等于 total。"""
    net.set_delays({"节点0": (100, None), "节点1": (None, 200), "节点2": (None, None)})
    res = pt.run_test(do_speed=False, top=8)

    assert res["ok"] is True
    s = res["summary"]
    assert (s["google_ok"], s["github_ok"], s["both_ok"], s["total"]) == (1, 1, 0, 3)
    assert _result_file()["google_ok"] == 1 and _result_file()["both_ok"] == 0


# ---------------------------------------------------------------- Google 可达性 (三态)
def test_probe_tristate_ok_fail_timeout(net):
    """探测三态: 可达 / 确定不通 / 超时(未确定) —— 三者不能混成"不可达"。"""
    net.set_exit({"节点0": True})
    assert pc.probe_google_via_proxy() == "ok"
    assert pc.probe_exit() == "ok"

    net.set_exit({"节点0": False})             # 连接被重置: 每次都是明确失败 (重试1次)
    n0 = sum(1 for k, d in net.log if k == "exit_fail")
    assert pc.probe_google_via_proxy(attempts=2) == "fail"
    assert sum(1 for k, d in net.log if k == "exit_fail") - n0 == 2, "失败要先重试一次再下结论"
    assert pc.check_google_via_proxy() is False        # 布尔兼容接口: 非 ok 一律 False
    assert pc.probe_github_via_proxy() == "fail"
    assert pc.probe_exit() == "fail"

    net.set_exit({"节点0": "timeout"})         # 超时: 未确定, 不能当 fail
    assert pc.probe_google_via_proxy() == "timeout"
    assert pc.probe_exit() == "timeout"
    assert pc.check_google_via_proxy() is False        # 兼容布尔接口: 只有 ok 才是 True


def test_probe_google_ok_even_if_github_rate_limited(net):
    """Google 通、GitHub 被限流 (403) → 出网结论仍是 ok (不能被 GitHub 误判成不可达)。"""
    net.set_exit({"节点0": True})
    net.set_github_limited("节点0")
    assert pc.probe_google_via_proxy() == "ok"
    assert pc.check_github_via_proxy() is False
    assert pc.probe_exit() == "ok"


def test_google_via_proxy_reflects_selected_node(net, ensure_no_speed_task):
    """'Google 不可达' 的真正口径: 经 7890 走 PROXY→BEST 的当前节点能否出网。"""
    net.set_delays({"节点0": (150, None), "节点1": (300, 400), "节点2": (500, 600)})
    pt.run_test(do_speed=False)                 # 挂到 节点0
    assert net.current_node() == "节点0"

    net.set_exit({"节点0": False})
    assert pc.check_google_via_proxy() is False, "节点0 真实出网失败 → 必须报不可达"
    assert pc.check_github_via_proxy() is False

    net.set_exit({"节点0": True})
    assert pc.check_google_via_proxy() is True and pc.check_github_via_proxy() is True

    net.down = True                             # 核心根本没跑 → 不可达, 且不抛异常
    assert pc.check_google_via_proxy() is False
    assert pc.probe_google_via_proxy() == "fail"


def test_delay_ok_but_exit_dead_is_detectable(net, ensure_no_speed_task):
    """测速只看 mihomo API 延迟; API 通但真实出网不通时, 必须能被独立检查发现。"""
    net.set_delays({"节点0": (150, None), "节点1": (300, 400), "节点2": (500, 600)})
    net.set_exit({"节点0": False})
    res = pt.run_test(do_speed=False)
    assert res["ok"] and res["summary"]["best"] == "节点0"    # API 延迟口径认为它最优
    assert pc.check_google_via_proxy() is False               # 但真实出网检查能发现
    pc.mount_best("节点2")
    assert pc.check_google_via_proxy() is True


# ---------------------------------------------------------------- 手动选线 / 重挂
def test_remount_latest_best_switches_from_manual_route(net):
    """"⟳ 重新测速" 的 force 语义: 不管当前是不是手动选的, 一律以最新结果顶替。"""
    pc.set_route_state("节点0", manual=True)
    net.set_route("节点0")
    _write_result("节点2", "rid-force-1")

    ok, name = pt.remount_latest_best()

    assert ok and name == "节点2"
    assert net.current_node() == "节点2"
    st = pc.load_state()
    assert st["route"] == "节点2" and st["manual"] is False
    assert st["mounted_result_id"] == "rid-force-1"


def test_remount_latest_best_noop_when_already_live(net):
    """核心当前线路已是最新最优 → 不再多余切组, 但要补挂载标记。"""
    net.set_route("节点1")
    _write_result("节点1", "rid-live-1")
    before = sum(1 for k, _ in net.log if k == "set_group")

    ok, name = pt.remount_latest_best()

    assert ok and name == "节点1"
    assert sum(1 for k, _ in net.log if k == "set_group") == before, "已生效的线路不应重复切组"
    assert pc.load_state()["mounted_result_id"] == "rid-live-1"


def test_resolve_start_route_priority(net):
    """启动选线: 未挂载的新一轮最优 > 用户当前 route > best > 第一个节点。"""
    names = [p["name"] for p in pc.load_proxies()]
    assert pt.resolve_start_route(names) == (names[0], "")

    pc.set_route_state(names[1], manual=True)
    assert pt.resolve_start_route(names) == (names[1], "")

    _write_result(names[2], "rid-start-1")
    assert pt.resolve_start_route(names) == (names[2], "rid-start-1")

    pc.mark_mounted(_result_file()["updated_at"], names[2], "rid-start-1")
    assert pt.resolve_start_route(names) == (names[2], "")


# ---------------------------------------------------------------- 核心 API 鉴权
def test_api_get_retries_with_state_secret_on_401(net, monkeypatch):
    """核心 401 → 用 state.json 里的 secret 重试一次 (不能直接失败/假成功)。"""
    pc.save_state({"secret": "state-secret"})
    pc.SECRET_FILE.write_text("stale-sidecar", encoding="utf-8")
    monkeypatch.setattr(pc, "_secret_cache", "stale-sidecar")
    net.require_secret = "state-secret"

    r = pc.api_get("/version")

    assert r.status_code == 200
    assert ("401", "/version") in net.log, "第一次必须真的 401 过一次 (验证重试路径)"


def test_start_core_reuses_core_with_matching_secret(net, monkeypatch):
    """9090 上的核心 secret 对得上 → 直接复用, 不再 Popen 新核心。"""
    secret = pc.get_secret()
    net.require_secret = secret
    monkeypatch.setattr(pc, "ensure_core", lambda: True)
    monkeypatch.setattr(pc.subprocess, "Popen",
                        lambda *a, **k: (_ for _ in ()).throw(AssertionError("不应重启核心")))

    assert pc.start_core() is True


def test_start_core_replaces_foreign_core_with_wrong_secret(net, monkeypatch):
    """其它副本的核心占着 9090 但 secret 不同 → 清理后重启, 不能假装成功。"""
    pc.get_secret()
    net.require_secret = "another-copy-secret"
    killed, spawned = [], []

    def fake_popen(cmd, *a, **k):
        spawned.append(cmd)
        net.require_secret = None        # 新核心用的是我们的 secret

        class P:
            pid = 4321
            returncode = None

            def poll(self):
                return None
        return P()

    monkeypatch.setattr(pc, "ensure_core", lambda: True)
    monkeypatch.setattr(pc, "_kill_stale_core", lambda: killed.append(1) or 1)
    monkeypatch.setattr(pc.subprocess, "Popen", fake_popen)

    assert pc.start_core() is True
    assert killed == [1], "secret 不匹配的他人核心必须先清理"
    assert len(spawned) == 1


# ---------------------------------------------------------------- 抗抖动补测
def test_boundary_node_is_retested_once_for_jitter(net, monkeypatch):
    """免费节点池单次探测会把抖动的边界节点误判成不可达: 恰好一站通、另一站
    没通的节点补测失败那一站**一次** (只影响这类少数节点); 双通/双败都不补测。"""
    calls = []
    table = {
        ("节点0", "G"): [None, 220],      # G 首次失败, H 成功 → 补测 G 救回
        ("节点0", "H"): [180],
        ("节点1", "G"): [190],            # G 成功, H 两次都失败 → 补测后仍如实 None
        ("节点1", "H"): [None, None],
        ("节点2", "G"): [150], ("节点2", "H"): [170],   # 双通 → 不补测
        ("节点3", "G"): [None], ("节点3", "H"): [None],  # 双败 → 不补测
    }

    def flaky(name, url, timeout=5000):
        tag = "G" if "google" in str(url) else "H"
        calls.append((name, tag))
        seq = table[(name, tag)]
        return seq.pop(0) if len(seq) > 1 else seq[0]

    monkeypatch.setattr(pt, "delay_test", flaky)
    rows = pt.test_delay_batch(["节点0", "节点1", "节点2", "节点3"],
                               workers=4, timeout_ms=1000)
    by = {r["name"]: r for r in rows}

    assert by["节点0"]["delay_G"] == 220 and "G" in by["节点0"]["tags"], \
        "补测必须救回抖动的边界节点"
    assert by["节点1"]["delay_H"] is None and "H" not in by["节点1"]["tags"], \
        "补测仍失败就如实保留 None, 不假装可达"
    assert sum(1 for n, t in calls if n == "节点0" and t == "G") == 2, "边界节点只补测一次"
    assert sum(1 for n, t in calls if n == "节点1" and t == "H") == 2
    assert sum(1 for n, _ in calls if n == "节点2") == 2, "双通节点不得多余补测"
    assert sum(1 for n, _ in calls if n == "节点3") == 2, "双败节点不得补测 (零额外请求)"


# ---------------------------------------------------------------- 失效表节点透出
def test_route_rows_marks_dead_nodes():
    """失效表节点 (连续失败达阈值) 在列表行里带 dead=True, 供前端标注「停」。"""
    import gui_presenter as gp
    proxies = [
        {"name": "正常", "type": "vless", "server": "a.com", "port": 443},
        {"name": "停用", "type": "vless", "server": "b.com", "port": 443, "_dead": True},
    ]
    results = [
        {"name": "正常", "id": "id-a", "ok": True, "tags": ["G"], "delay_G": 100, "mbps": 0},
        {"name": "停用", "id": "id-b", "ok": True, "tags": ["G"], "delay_G": 120, "mbps": 0},
    ]
    rows = gp.route_rows(results, proxies, "", "", "latency")
    by = {r["name"]: r for r in rows}
    assert by["正常"]["dead"] is False
    assert by["停用"]["dead"] is True, "失效标记必须透到列表行"


# ---------------------------------------------------------------- 抖动判定与降权
def test_flapping_detection_and_recovery(iso):
    """抖动: 近 5 轮绿红横跳判抖; 稳定/全败/轮数不够都不算; 转稳后自动解除。"""
    import proxy_common as pc

    ident = "vless|x.com|443|uuid"

    def seed(seq):
        pc.save_g_history({ident: {"recent": list(seq)}})
        return pc.is_flapping(ident)

    assert seed([True, False, True, False, True]) is True      # 4 次翻转 → 抖
    assert seed([True, True, True, True, True]) is False        # 稳定绿
    assert seed([False, False, False, False, False]) is False   # 连续全败归失效表管
    assert seed([True, False, True]) is False                   # 轮数不够, 不误伤
    assert seed([True, False, True, True, True]) is False       # 转稳 → 自愈


def test_flapping_nodes_rank_last(iso):
    """选优排序: 抖动节点一律排到候选末尾 (延迟再低也不主动选它)。"""
    import proxy_common as pc

    pc.save_g_history({
        "id-good": {"recent": [True] * 5},
        "id-flap": {"recent": [True, False, True, False, True]},
    })
    rows = [
        {"name": "稳定", "id": "id-good", "ok": True, "tags": ["G"], "delay_G": 500},
        {"name": "抖动", "id": "id-flap", "ok": True, "tags": ["G"], "delay_G": 90},
    ]
    assert pt.rank_candidates(rows) == ["稳定", "抖动"], "抖动节点必须排到最后"
    assert pt.pick_best(rows)["name"] == "稳定"


def test_run_test_records_g_history(net, ensure_no_speed_task):
    """每轮测速后按身份记录 Google 可达性 (供跨轮抖动判定)。"""
    import proxy_common as pc

    pc.G_HISTORY_FILE.unlink(missing_ok=True)
    net.set_delays({"节点0": (150, None), "节点1": (300, 400), "节点2": (500, 600)})
    res = pt.run_test(do_speed=False)
    assert res["ok"]
    hist = pc.load_g_history()
    assert hist, "测速后必须写下抖动历史"
    e = next(iter(hist.values()))
    assert isinstance(e.get("recent"), list) and len(e["recent"]) == 1


def test_do_fetch_reports_progress_hook(iso, monkeypatch):
    """启动自动抓取 (auto_tasks.do_fetch) 逐源上报进度给界面钩子。"""
    import auto_tasks as at
    seen = []
    at.fetch_progress_hook = lambda m: seen.append(m)

    def fake_fetch(**k):
        k["log_fn"]("抓取: demo…")
        return {"_total_uris": 1, "_clash_nodes": 0, "_sb_outbounds": 0}

    monkeypatch.setattr("fetch_nodes.run_fetch", fake_fetch)
    try:
        assert at.do_fetch() is True
    finally:
        at.fetch_progress_hook = None
    assert any("demo" in m for m in seen), "界面钩子必须收到逐源进度"