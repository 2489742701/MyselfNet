# -*- coding: utf-8 -*-
"""硬封禁 (ban_nodes.json): 「给两次机会, 再不行就删掉」的落点。

与失效表 (dead_nodes.json, 排末尾/可复活) 分层:
  停用 = 暂时不用 (自动恢复); 封禁 = 从节点池物理删除 (仅人工 undo 恢复)。
"""
import time


def _row(name="坏节点", ident=None, ok=False):
    return {"name": name, "id": ident or f"vless|{name}.com|443|uuid",
            "ok": ok, "tags": [] if not ok else ["G"], "tested": True}


def test_load_proxies_filters_banned(iso):
    """封禁节点从节点池消失 (clash.yaml 来源), 未封禁的保留。"""
    import proxy_common as pc
    import yaml
    clash = pc.CLASH_FILE
    clash.parent.mkdir(parents=True, exist_ok=True)
    clash.write_text(yaml.safe_dump({"proxies": [
        {"name": "好节点", "type": "vless", "server": "good.com", "port": 443},
        {"name": "坏节点", "type": "vless", "server": "bad.com", "port": 443},
    ]}, allow_unicode=True), encoding="utf-8")
    bad = pc.proxy_identity({"type": "vless", "server": "bad.com", "port": 443})
    assert pc.ban_node(bad, reason="反复连不上") is True

    names = [p.get("name") for p in pc.load_proxies(use_cache=False)]
    assert "好节点" in names and "坏节点" not in names, f"封禁未生效: {names}"
    assert pc.is_banned(bad)


def test_ban_roundtrip_idempotent(iso):
    import proxy_common as pc
    ident = "vless|x.com|443|abc"
    assert pc.ban_node(ident, reason="测试") is True
    assert pc.is_banned(ident)
    info = pc.load_bans()[ident]
    assert info["reason"] == "测试" and info["banned_at"]
    assert pc.ban_node(ident) is False, "重复封禁应幂等"
    assert pc.unban_node(ident) is True and not pc.is_banned(ident)
    assert pc.unban_node(ident) is False, "重复恢复应幂等"


def test_two_failures_then_ban(iso):
    """给两次机会: 第一次只记录, 第二次直接删除 (需带一个测通行, 否则判本机断网跳过)。"""
    import proxy_common as pc
    ident = "vless|bad.com|443|u1"
    row = _row(name="坏节点", ident=ident)
    good = _row(name="正常", ident="vless|good.com|443|u0", ok=True)
    st1 = pc.record_results([row, good])
    assert st1["newly_dead"] == 0 and st1["newly_banned"] == 0
    assert not pc.is_banned(ident), "第一次失败不该删除"
    st2 = pc.record_results([dict(row), dict(good)])
    assert st2["newly_dead"] == 1 and st2["newly_banned"] == 1
    assert pc.is_banned(ident), "第二次失败必须移出节点池"


def test_all_failed_skips_ban(iso):
    """整轮全灭判为本机网络问题: 不动失效表也不删节点 (防抖动误杀)。"""
    import proxy_common as pc
    rows = [_row(name=f"N{i}", ident=f"vless|n{i}.com|443|u") for i in range(3)]
    st = pc.record_results(rows)
    assert st.get("skipped") and st.get("newly_banned") == 0
    assert not any(pc.is_banned(r["id"]) for r in rows)


def test_recovered_from_dead_still_needs_undo(iso):
    """删除是永久决定: 之后即使测通也不自动回池, 要人工 undo。"""
    import proxy_common as pc
    ident = "vless|flicker.com|443|u9"
    good = _row(name="正常", ident="vless|good.com|443|u0", ok=True)
    pc.record_results([_row(name="闪断", ident=ident), good])
    pc.record_results([_row(name="闪断", ident=ident), good])
    assert pc.is_banned(ident)
    pc.record_results([_row(name="闪断", ident=ident, ok=True), dict(good)])
    assert ident not in pc.load_dead(), "测通只解除「停用」"
    assert pc.is_banned(ident), "但封禁不随测通自动撤销, 需人工 node undo"
