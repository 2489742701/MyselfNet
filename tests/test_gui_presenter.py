# -*- coding: utf-8 -*-
"""gui_presenter (无 Qt 显示计算层) 的口径单测。

这里锁的是最容易写歪、又直接影响用户观感的三件事:
  * 「当前线路」跟随实际生效线路, 与最新最优不一致时明确提示
  * 统计延迟取**本条线路**的字段, 不是最优那条的
  * 列表行的过滤 / 去重 / 排序 / ★ 判定
"""
from __future__ import annotations

import proxy_common as pc
import proxy_test as pt
import gui_presenter as gp


def test_current_route_priority():
    assert gp.current_route_of({"route": "A", "best": "B"}, "C") == "C"
    assert gp.current_route_of({"route": "A", "best": "B"}, "") == "A"
    assert gp.current_route_of({"best": "B"}, "") == "B"
    assert gp.current_route_of({}, "") == "—"


def test_route_text_same_as_best_has_no_pending_hint(monkeypatch):
    # 即便结果文件里有"未挂载的最优", 当前线路==最优时也不该出现提示
    monkeypatch.setattr(pt, "pending_best", lambda: ("节点9", "rid"))
    st = {"route": "节点1", "best": "节点1", "best_tags": ["G", "H"]}
    assert gp.route_text(st, "节点1") == "当前线路: 节点1 [G/H]"


def test_route_text_manual_route_shows_pending_hint(monkeypatch):
    monkeypatch.setattr(pt, "pending_best", lambda: ("节点9", "rid"))
    st = {"route": "节点1", "best": "节点9", "route_tags": ["G"],
          "best_tags": ["G", "H"], "route_delay_G": 120}
    t = gp.route_text(st, "节点1")
    assert "当前线路: 节点1 [G]" in t, t
    assert "最新最优: 节点9" in t and "尚未挂载" in t, t


def test_route_text_live_route_overrides_state(monkeypatch):
    monkeypatch.setattr(pt, "pending_best", lambda: ("", ""))
    st = {"route": "旧线路", "best": "新最优", "route_tags": ["H"], "best_tags": ["G"]}
    t = gp.route_text(st, "核心实际线路")
    assert "核心实际线路" in t and "[H]" in t, t


def test_stats_text_sanitizes_dirty_list_delay():
    st = {"best": "节点1", "best_delay_G": ["节点1", "G", None],   # 历史脏数据 (三元组)
          "best_delay_H": 400, "ok_g": 3, "ok_h": 2, "ok_both": 2, "total": 3,
          "tested_at": "2026-12-27 10:00:00"}
    t = gp.stats_text(st, "")
    assert "[" not in t, f"脏 list 字段不能被拼进界面: {t}"
    assert "GitHub 400ms" in t and "双通 2/3" in t and "测于" in t


def test_stats_text_uses_route_fields_when_manual():
    st = {"route": "手动线路", "best": "最优线路",
          "route_delay_G": 111, "route_delay_H": None, "route_mbps": 7.5,
          "best_delay_G": 9, "best_delay_H": 9, "best_mbps": 999}
    t = gp.stats_text(st, "手动线路")
    assert "谷歌 111ms" in t and "7.5 Mbps" in t, t
    assert "9ms" not in t and "999" not in t, "手动线路不该贴最优那条的数字"


def test_route_rows_sort_dedup_filter_and_star():
    proxies = [{"name": "节点0", "type": "socks5", "server": "1.1.1.1", "port": 1},
               {"name": "节点1", "type": "socks5", "server": "1.1.1.1", "port": 2}]
    ident0, ident1 = pc.proxy_identity(proxies[0]), pc.proxy_identity(proxies[1])
    results = [
        {"name": "节点0", "id": ident0, "ok": True, "tags": ["G"],
         "delay_G": 150, "delay_H": None, "mbps": 0},
        {"name": "节点0重名", "id": ident0, "ok": True, "tags": ["G"],   # 同身份 → 去重
         "delay_G": 999, "delay_H": None, "mbps": 0},
        {"name": "节点1", "id": ident1, "ok": True, "tags": ["G", "H"],
         "delay_G": 300, "delay_H": 400, "mbps": 4},
        {"name": "坏节点", "id": "x", "ok": False, "tags": [],
         "delay_G": None, "delay_H": None},
        {"name": "连不上", "id": "y", "ok": True, "tags": [],
         "delay_G": None, "delay_H": None},        # ok 但没有任何延迟 → 不显示
    ]
    rows = gp.route_rows(results, proxies, current_name="节点1")
    # 默认「延迟最低」: 150ms 的节点0排前面, 不是有速度的节点1
    assert [r["name"] for r in rows] == ["节点0", "节点1"], rows
    assert rows[0]["current"] is False and rows[1]["current"] is True
    assert rows[1]["site"] == "谷歌+GitHub" and rows[1]["speed"].endswith("Mbps")

    only0 = gp.route_rows(results, proxies, "", "节点0")
    assert [r["name"] for r in only0] == ["节点0"], only0

    # 排序跟着选线模式走: 访问最快(双站优先) / 下载最快(有速度优先) 都把节点1排前
    assert [r["name"] for r in gp.route_rows(results, proxies, "", "", "access")] == ["节点1", "节点0"]
    assert [r["name"] for r in gp.route_rows(results, proxies, "", "", "download")] == ["节点1", "节点0"]


def test_route_rows_empty_inputs():
    assert gp.route_rows([], [], "") == []
    assert gp.route_rows(None, None, "", "") == []
