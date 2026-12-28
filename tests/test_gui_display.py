# -*- coding: utf-8 -*-
"""界面显示同步测试: 测速 / 切换结束后, 控件必须**立刻**反映本轮结果。

用户报障: 「明明重新测速完成了, 显示的却还是旧的」。

界面当前的事实源不止一个:
  * 顶部「当前线路」: `_live_route` (后台 3 秒轮询缓存) → `state.route` → `state.best`
  * 手动选线路列表 ★:  同一个 `_live_route` 缓存
  * 顶部统计:          `state.json` 的 ok_g / ok_h / best_delay …

测速刚结束时 `_live_route` 还是上一轮的值 —— 于是顶部「当前线路」和列表 ★
会继续显示旧线路, 直到下一次轮询才纠正。本文件把「零延迟反映本轮结果」
固化成红线, 不许靠"再等三秒"糊过去。
"""
from __future__ import annotations

import re

import pytest

import proxy_common as pc

pytest.importorskip("PySide6")   # 没有 Qt 的环境自动跳过
import windoworld_gui as gui    # noqa: F401
from conftest import pump_until, wait_until
from test_gui_clicks import click_and_wait, flipped_network, standard_network


@pytest.fixture()
def net(iso, fake_proxies, core):
    pc.write_config(pc.load_proxies(), "节点0")
    core.boot()
    return core


# ---------------------------------------------------------------- 读取控件
def _pump(qapp, n: int = 12) -> None:
    """跨线程信号回到界面线程需要事件循环; 读控件前先泵一泵。"""
    for _ in range(n):
        qapp.processEvents()


def _shown_route(app) -> str:
    """从「当前线路: XXX [标签]  (最新最优: …)」里取出真正显示的当前线路名。"""
    t = app.lbl_route.text()
    m = re.match(r"当前线路:\s*(.+?)(?:\s*\[|\s{2,}\(|$)", t)
    return m.group(1).strip() if m else ""


def _starred(app) -> list[str]:
    out = []
    for i in range(app.tree.topLevelItemCount()):
        txt = app.tree.topLevelItem(i).text(3)
        if txt.startswith("★"):
            out.append(txt)
    return out


def _row_delay(app, node_name: str) -> str:
    for i in range(app.tree.topLevelItemCount()):
        it = app.tree.topLevelItem(i)
        if it.text(3).lstrip("★ ").strip() == node_name:
            return it.text(0)
    return ""


def _wait_shown(app, qapp, name: str, timeout: float = 8.0) -> bool:
    return wait_until(lambda: (_pump(qapp, 1), _shown_route(app) == name)[1],
                      timeout=timeout)


# ---------------------------------------------------------------- 核心断言
def test_route_label_shows_new_round_immediately(app, qapp, net):
    """第二轮测速刚结束, 顶部「当前线路」就必须是新一轮的最优。"""
    standard_network(net)
    assert click_and_wait(app, qapp) is True
    assert _wait_shown(app, qapp, "节点1"), f"前置失败: {app.lbl_route.text()!r}"

    flipped_network(net)
    assert click_and_wait(app, qapp) is True
    _pump(qapp)

    shown = _shown_route(app)
    assert shown == "节点2", (
        f"第二轮测速刚完成, 顶部『当前线路』仍显示 {shown!r}; "
        f"应立刻是 节点2, 而不是等轮询"
    )


def test_star_marks_new_route_immediately(app, qapp, net):
    """列表 ★ 必须标在本轮实际生效的节点上, 而不是上一轮那条。"""
    standard_network(net)
    assert click_and_wait(app, qapp) is True
    assert _wait_shown(app, qapp, "节点1"), "前置失败"

    flipped_network(net)
    assert click_and_wait(app, qapp) is True
    _pump(qapp, 20)

    stars = _starred(app)
    assert stars == ["★ 节点2"], f"列表 ★ 未跟着本轮线路走, 实际 {stars}"


def test_row_delays_are_from_latest_round(app, qapp, net):
    """列表里的延迟数字也必须来自本轮结果 (旧数字会误导用户)。"""
    standard_network(net)
    assert click_and_wait(app, qapp) is True
    assert wait_until(lambda: _pump(qapp, 1) or _row_delay(app, "节点2") == "500 ms",
                      timeout=8), "前置失败"

    flipped_network(net)
    assert click_and_wait(app, qapp) is True
    _pump(qapp, 20)

    d2 = _row_delay(app, "节点2")
    assert d2 == "450 ms", f"节点2 的延迟仍是上一轮的 {d2!r}, 应为本轮 450 ms"


def test_stats_counts_follow_latest_round(app, qapp, net):
    """顶部统计 (ok_g/ok_h/双通) 必须与本轮一致。"""
    standard_network(net)
    assert click_and_wait(app, qapp) is True
    assert wait_until(lambda: "双通 2/3" in app.lbl_stats.text(), timeout=8), "前置失败"

    flipped_network(net)
    assert click_and_wait(app, qapp) is True
    _pump(qapp, 10)

    stats = app.lbl_stats.text()
    assert "谷歌通 3" in stats and "GitHub通 1" in stats and "双通 1/3" in stats, (
        f"顶部统计仍是上一轮: {stats!r}"
    )


def test_retest_also_updates_display_immediately(app, qapp, net):
    """「⟳ 重新测速」完成后, 顶部与列表同样要立刻是新的一轮。"""
    from PySide6.QtWidgets import QPushButton
    standard_network(net)
    assert click_and_wait(app, qapp) is True
    assert _wait_shown(app, qapp, "节点1"), "前置失败"

    btn = next((b for b in app.findChildren(QPushButton) if "重新测速" in b.text()), None)
    assert btn is not None

    flipped_network(net)
    assert click_and_wait(app, qapp, btn) is True
    _pump(qapp, 20)

    assert _shown_route(app) == "节点2", f"重新测速后顶部仍为 {_shown_route(app)!r}"
    assert _starred(app) == ["★ 节点2"], f"重新测速后 ★ 仍为 {_starred(app)}"


def test_stale_poll_cache_does_not_override_fresh_result(app, qapp, net):
    """忠实复现真实环境: 轮询线程滞后, `_live_route` 还是上一轮的线路。

    真实 App 里 `_live_route` 每 3 秒才更新一次。测速完成瞬间它还停在旧线路,
    顶部若直接采用这个缓存, 就会出现"测完了但界面还是旧的"。
    """
    standard_network(net)
    assert click_and_wait(app, qapp) is True
    assert _wait_shown(app, qapp, "节点1"), "前置失败"

    # 模拟"轮询还没来得及刷新": 缓存停留在上一轮的线路
    app._core_running = True
    app._live_route = "节点1"

    flipped_network(net)
    assert click_and_wait(app, qapp) is True
    _pump(qapp, 20)

    shown = _shown_route(app)
    assert shown == "节点2", (
        f"轮询缓存滞后时, 顶部『当前线路』被旧缓存压在 {shown!r}, "
        f"没有反映刚完成的本轮结果"
    )
    assert _starred(app) == ["★ 节点2"], f"列表 ★ 被旧缓存带偏: {_starred(app)}"


def test_display_eventually_self_heals(app, qapp, net):
    """诚实边界: 记录『最终会自愈』需要多久 —— 用来说明这是延迟, 不是永久旧值。"""
    standard_network(net)
    assert click_and_wait(app, qapp) is True
    assert _wait_shown(app, qapp, "节点1"), "前置失败"

    flipped_network(net)
    assert click_and_wait(app, qapp) is True

    healed = _wait_shown(app, qapp, "节点2", timeout=10)
    assert healed, "轮询最终应把顶部线路同步为本轮最优"
