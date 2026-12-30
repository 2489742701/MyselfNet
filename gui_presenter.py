# -*- coding: utf-8 -*-
"""界面显示计算层 (无 Qt / 无 IO)。

把「状态快照 → 界面上看到什么」的全部口径集中在这里:
  * 顶部「当前线路」: 跟随核心实际生效线路, 与最新最优不一致时要看得出来
  * 顶部「统计」: 延迟/速度跟着**当前线路**走, 不用最优的标签张冠李戴
  * 「手动选线路」的行: 过滤 / 去重 / 排序 / ★ 判定

App 只负责渲染。CLI 的状态展示以后要复用同一份口径时, 直接调本模块即可,
不会再出现"同一个语义两边各拼一遍字符串、其中一边写错"的耦合事故。
"""
from __future__ import annotations

from proxy_common import as_delay, is_flapping, proxy_identity
from proxy_test import min_delay, result_rank_key

FAST_MS = 1000
OK_MS = 2500


def current_route_of(state: dict, live_route: str = "") -> str:
    """当前线路 = 核心实际生效 > state.route > state.best。"""
    return live_route or state.get("route") or state.get("best") or "—"


def _tags_for(state: dict, route: str, best: str) -> list:
    """当前线路的站点标签: 手动换过线路 (route != best) 时用 route_tags, 否则用 best_tags。

    不能一律用 best_tags —— 那会把最优那条线路的 [G/H] 贴到另一条线路上 (张冠李戴)。
    """
    # 手动选过线路时, route != best: 标签要用**本条线路**的, 不能用最优那条的。
    if route and route != best:
        return state.get("route_tags") or []
    return state.get("best_tags") or []


def route_text(state: dict, live_route: str = "") -> str:
    """顶部「当前线路: XXX [标签]  (最新最优: …)」文本。"""
    route = current_route_of(state, live_route)
    best = state.get("best") or ""
    tags = _tags_for(state, route, best)
    tag_txt = f" [{'/'.join(tags)}]" if tags else ""
    if best and route and route != best:
        pending = ""
        try:
            from proxy_test import pending_best
            pend_name, _rid = pending_best()
            pending = pend_name
        except Exception:
            pending = ""
        hint = "  ⚠ 最新最优尚未挂载" if pending else ""
        return f"当前线路: {route}{tag_txt}  (最新最优: {str(best)[:44]}){hint}"
    return f"当前线路: {route}{tag_txt}"


def stats_text(state: dict, live_route: str = "") -> str:
    """顶部统计文本 (延迟/速度/时间/可用计数)。"""
    route = current_route_of(state, live_route)
    best = state.get("best") or ""
    if route and route != best:
        dg = as_delay(state.get("route_delay_G"))
        dh = as_delay(state.get("route_delay_H"))
        mbps = state.get("route_mbps")
    else:
        dg = as_delay(state.get("best_delay_G"))
        dh = as_delay(state.get("best_delay_H"))
        mbps = state.get("best_mbps")
    parts = []
    if dg:
        parts.append(f"谷歌 {dg}ms")
    if dh:
        parts.append(f"GitHub {dh}ms")
    if mbps:
        parts.append(f"{mbps} Mbps")
    if state.get("tested_at"):
        parts.append(f"测于 {state['tested_at']}")
    if state.get("ok_g") is not None:
        parts.append(f"谷歌通 {state.get('ok_g', 0)}  GitHub通 {state.get('ok_h', 0)}  "
                     f"双通 {state.get('ok_both', 0)}/{state.get('total', '?')}")
    return "  ·  ".join(parts) or "尚未测速"


def _best_delay(r: dict) -> int:
    """一行测速结果里能用的最小延迟 (ms); 两个站点都没测出来 → 10**9 (排最后)。

    委托给 proxy_test.min_delay —— 取最优延迟只有这一份实现 (GUI/CLI/排序共用)。
    """
    return min_delay(r)


def route_rows(results: list[dict], proxies: list[dict],
               current_name: str = "", query: str = "",
               mode: str = "latency") -> list[dict]:
    """测速结果 → 列表行 (只含 ok 的节点, 按身份去重, 排序跟着选线模式走)。

    mode: latency(默认) 延迟最低 / access 访问最快 / download 下载最快
    (排序口径与 pick_best 共用 proxy_test.result_rank_key, 不再各写一份)。
    每行: {"name", "delay_ms", "site", "speed", "current"}。
    current=True 表示该行是当前实际生效线路 (界面标 ★)。
    """
    local = proxies or []
    idents = {proxy_identity(p): p for p in local}
    by_name = {p["name"]: p for p in local}

    rows = [r for r in (results or []) if r.get("ok")]
    rows.sort(key=lambda r: result_rank_key(r, mode))

    out: list[dict] = []
    seen: set[str] = set()
    for r in rows:
        p = idents.get(r.get("id") or "")
        if p is None:
            p = by_name.get(r.get("name", ""))
        if p is None:
            continue
        name = p["name"]
        ident = proxy_identity(p)
        if ident in seen:
            continue
        seen.add(ident)
        if query and query not in name.lower():
            continue
        d = _best_delay(r)
        if d >= 10 ** 9:
            continue
        tags = r.get("tags") or []
        site = "谷歌+GitHub" if len(tags) == 2 else ("谷歌" if "G" in tags else "GitHub")
        mbps = r.get("mbps") or 0
        out.append({
            "name": name,
            "delay_ms": d,
            "site": site,
            "speed": f"{mbps:.2f} Mbps" if mbps else "—",
            "current": bool(current_name and name == current_name),
            # Google 可达性 (API 口径: 本轮测到了 Google 延迟) —— 列表逐行标出
            "g_ok": "G" in tags,
            # 失效表节点 (连续失败达阈值): 排在候选末尾, 列表里也如实标注「停」
            "dead": bool(p.get("_dead")),
            # 抖动 (近 5 轮绿红翻转≥3 次): 选线已降权, 列表标注「抖」
            "flap": is_flapping(proxy_identity(p)),
        })
    return out
