#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""自测: 挂载语义 / 竞态 / 原子写 的核心逻辑。

不碰真实网络, 全部用临时目录 + 打桩 (monkeypatch) 验证语义。
运行: python selftest_mount.py
"""
from __future__ import annotations

import json
import os
import shutil
import sys
import tempfile
import time
from pathlib import Path

FAIL = []
OK = 0


def check(name: str, cond: bool, detail: str = "") -> None:
    global OK
    if cond:
        OK += 1
        print(f"  ✓ {name}")
    else:
        FAIL.append(f"{name} {detail}")
        print(f"  ✗ {name} {detail}")


def main() -> int:
    tmp = Path(tempfile.mkdtemp(prefix="wotest_"))
    import proxy_common as pc
    import proxy_test as pt

    # 把所有运行时文件指到临时目录
    pc.RUNTIME = tmp / "runtime"
    pc.RUNTIME.mkdir(parents=True, exist_ok=True)
    pc.STATE_FILE = pc.RUNTIME / "state.json"
    pc.RESULT_FILE = pc.RUNTIME / "speedtest_results.json"
    pc.BEST_FILE = pc.RUNTIME / "best.json"
    pc.SITE_TAGS_FILE = pc.RUNTIME / "site_tags.json"
    pc.ALIVE_FILE = pc.RUNTIME / "alive.json"
    pc.DEAD_FILE = pc.RUNTIME / "dead_nodes.json"
    pc.CUSTOM_FILE = pc.RUNTIME / "custom_routes.json"
    pc.SECRET_FILE = pc.RUNTIME / "secret.txt"
    pc.CONFIG_FILE = pc.RUNTIME / "config.yaml"
    pc.CORE_LOG = pc.RUNTIME / "core.log"
    pt.RESULT_FILE = pc.RESULT_FILE
    pt.BEST_FILE = pc.BEST_FILE

    print("== 1. state 合并语义 / 只写具体字段 ==")
    pc.save_state({"best": "A", "secret": "s3cret"})
    pc.save_state({"route": "B"})
    st = pc.load_state()
    check("合并语义保留其它字段", st.get("best") == "A" and st.get("secret") == "s3cret", str(st))
    check("新字段写入成功", st.get("route") == "B")

    print("== 2. secret 旁路文件 ==")
    check("secret 写到旁路文件", pc.SECRET_FILE.exists() and
          pc.SECRET_FILE.read_text(encoding="utf-8").strip() == "s3cret")
    # 模拟 state.json 损坏 → 密钥必须能从旁路恢复
    pc.STATE_FILE.write_text("{broken", encoding="utf-8")
    got = pc.get_secret()
    check("state 损坏后 secret 仍可恢复", got == "s3cret", got)

    print("== 3. mark_mounted / result_id 精确判定 ==")
    pc.STATE_FILE.unlink(missing_ok=True)
    pc.save_state({"best": "A"})
    pc.mark_mounted("2026-12-26 10:00:00", "A", "rid-1")
    st = pc.load_state()
    check("mounted_result_id 落盘", st.get("mounted_result_id") == "rid-1", str(st.get("mounted_result_id")))
    check("mark_mounted 默认清手动标记", st.get("manual") is False, str(st.get("manual")))
    pc.mark_mounted("2026-12-26 11:00:00", "A", "rid-2", manual=True)
    st = pc.load_state()
    check("恢复用户线路时保留 manual", st.get("manual") is True)

    print("== 4. pending_best: 新结果未挂载 → 有 pending ==")
    pc.save_state({"mounted_result_id": "rid-1"})
    pc.RESULT_FILE.write_text(json.dumps({
        "updated_at": "2026-12-26 10:00:00", "result_id": "rid-9",
        "results": [{"name": "NODE-X", "ok": True, "tags": ["G", "H"],
                     "delay_G": 100, "delay_H": 120, "mbps": 5.0}]},
        ensure_ascii=False), encoding="utf-8")
    name, rid = pt.pending_best()
    check("新结果未挂载时返回 pending", name == "NODE-X" and rid == "rid-9", f"{name}/{rid}")
    pc.save_state({"mounted_result_id": "rid-9"})
    name, rid = pt.pending_best()
    check("已挂载后不再返回 pending", name == "", f"{name}")

    print("== 5. pick_best 排序: 双站 > 单站 > 速度 > 延迟 ==")
    rows = [
        {"name": "slow_dual", "ok": True, "tags": ["G", "H"], "delay_G": 900, "delay_H": 900, "mbps": 0},
        {"name": "fast_dual", "ok": True, "tags": ["G", "H"], "delay_G": 100, "delay_H": 120, "mbps": 0},
        {"name": "single_g", "ok": True, "tags": ["G"], "delay_G": 50, "delay_H": None, "mbps": 99},
    ]
    best = pt.pick_best(rows)
    check("双站优先于单站", best["name"] == "fast_dual", best["name"])
    rows2 = [
        {"name": "d1", "ok": True, "tags": ["G", "H"], "delay_G": 200, "delay_H": 200, "mbps": 1.0},
        {"name": "d2", "ok": True, "tags": ["G", "H"], "delay_G": 300, "delay_H": 300, "mbps": 50.0},
    ]
    check("同标签时速度优先", pt.pick_best(rows2)["name"] == "d2", pt.pick_best(rows2)["name"])

    print("== 6. write_config 原子写 + 文件锁 ==")
    proxies = [{"name": "P1", "type": "ss", "server": "1.2.3.4", "port": 443,
                "cipher": "aes-128-gcm", "password": "pw"}]
    pc.write_config(proxies, "P1")
    check("配置文件已生成", pc.CONFIG_FILE.exists())
    text = pc.CONFIG_FILE.read_text(encoding="utf-8")
    check("配置含 BEST 组", "BEST" in text and "SPEEDTEST" in text)
    check("无临时文件残留", not (pc.RUNTIME / "config.yaml.tmp").exists())

    print("== 7. _proxy_key 含 SNI / plugin / 用户名 ==")
    a = {"type": "vless", "server": "s.com", "port": 443, "uuid": "u", "servername": "a.com"}
    b = {"type": "vless", "server": "s.com", "port": 443, "uuid": "u", "servername": "b.com"}
    c = {"type": "vless", "server": "s.com", "port": 443, "uuid": "u", "servername": "a.com",
         "plugin": "obfs"}
    check("SNI 不同 → 不同身份", pc._proxy_key(a) != pc._proxy_key(b))
    check("plugin 不同 → 不同身份", pc._proxy_key(a) != pc._proxy_key(c))

    print("== 8. mount_best(manual=True) 保留手动标记 ==")
    calls = []
    pc.core_running = lambda: True
    pc.set_group = lambda g, t: (calls.append((g, t)) or True)
    pc.save_state({"route": "OLD"})
    ok, nm = pc.mount_best("NEWNODE", manual=True)
    st = pc.load_state()
    check("挂载成功", ok and nm == "NEWNODE")
    check("BEST 组切到目标", ("BEST", "NEWNODE") in calls)
    check("PROXY 组指向 BEST", ("PROXY", "BEST") in calls)
    check("manual 标记保留", st.get("manual") is True, str(st.get("manual")))
    check("route 更新", st.get("route") == "NEWNODE")

    print("== 9. 并发写 state 不丢字段 ==")
    import threading
    pc.STATE_FILE.unlink(missing_ok=True)
    pc.save_state({"secret": "keepme"})

    def worker(i):
        pc.save_state({f"k{i}": i})

    ts = [threading.Thread(target=worker, args=(i,)) for i in range(20)]
    for t in ts:
        t.start()
    for t in ts:
        t.join()
    st = pc.load_state()
    missing = [i for i in range(20) if st.get(f"k{i}") != i]
    check("20 个并发写全部保留", not missing, f"丢: {missing}")
    check("secret 未被覆盖", st.get("secret") == "keepme")

    print("== 10. ensure_latest_mounted: 已挂载则不动用户线路 ==")
    pc.RESULT_FILE.write_text(json.dumps({
        "updated_at": "2026-12-26 12:00:00", "result_id": "rid-A",
        "results": [{"name": "NEWEST", "ok": True, "tags": ["G", "H"],
                     "delay_G": 80, "delay_H": 90, "mbps": 3.0}]},
        ensure_ascii=False), encoding="utf-8")
    pc.save_state({"mounted_result_id": "rid-A", "route": "USERLINE", "manual": True})
    pc.current_route = lambda: "USERLINE"
    ok, nm = pt.ensure_latest_mounted(log_fn=lambda m: None)
    check("已挂载 → 返回最优名且不切换", ok and nm == "NEWEST", f"{ok}/{nm}")

    print("== 11. ensure_latest_mounted: 新结果未挂载 → 顶替 ==")
    pc.save_state({"mounted_result_id": "rid-OLD", "route": "USERLINE", "manual": True})
    pc.current_route = lambda: "USERLINE"
    switched = []
    pc.set_group = lambda g, t: (switched.append((g, t)) or True)
    ok, nm = pt.ensure_latest_mounted(log_fn=lambda m: None)
    check("新结果被挂载", ok and nm == "NEWEST" and ("BEST", "NEWEST") in switched, f"{nm}/{switched}")
    st = pc.load_state()
    check("挂载后 mounted_result_id 更新", st.get("mounted_result_id") == "rid-A", str(st.get("mounted_result_id")))
    check("挂载后清手动标记", st.get("manual") is False)

    print("== 12. remount_latest_best 一律用最新结果 ==")
    pc.current_route = lambda: "SOMETHING"
    ok, nm = pt.remount_latest_best(log_fn=lambda m: None)
    check("重新测速顶替为最新最优", ok and nm == "NEWEST", f"{ok}/{nm}")

    print("== 13. SPEEDTEST 组复原目标 = route 而非 best ==")
    src = (Path(__file__).parent / "proxy_test.py").read_text(encoding="utf-8")
    check("复原用 cur_best(route)", "restore = (cur_best if cur_best in valid" in src, "未找到")

    print("== 14. state 迁移: 清 ok_count / 修 manual ==")
    pc.STATE_FILE.write_text(json.dumps({
        "secret": "keepme", "best": "A", "ok_count": 13,
        "manual": True, "auto_last_fetch_day": "2026-12-26",
    }, ensure_ascii=False), encoding="utf-8")
    st = pc.migrate_state()
    check("ok_count 已移除", "ok_count" not in st, str(st))
    check("无 route 时 manual 清 False", st.get("manual") is False, str(st.get("manual")))
    check("其它字段保留", st.get("best") == "A" and st.get("secret") == "keepme")
    check("迁移已落盘", "ok_count" not in json.loads(pc.STATE_FILE.read_text(encoding="utf-8")))
    # 有 route 时 manual 保留 (用户确实手动选过线路)
    pc.STATE_FILE.write_text(json.dumps({"route": "R", "manual": True}, ensure_ascii=False),
                             encoding="utf-8")
    st = pc.migrate_state()
    check("有 route 时 manual 保留", st.get("manual") is True, str(st.get("manual")))
    # 幂等: 再迁一次内容不变
    before = pc.STATE_FILE.read_text(encoding="utf-8")
    pc.migrate_state()
    check("迁移幂等", pc.STATE_FILE.read_text(encoding="utf-8") == before)

    print("== 15. resolve_start_route: 启动选线规则 ==")
    pc.RESULT_FILE.write_text(json.dumps({
        "updated_at": "2026-12-26 12:00:00", "result_id": "rid-S",
        "results": [{"name": "NEWEST", "ok": True, "tags": ["G", "H"],
                     "delay_G": 80, "delay_H": 90, "mbps": 3.0}]},
        ensure_ascii=False), encoding="utf-8")
    # (a) 新结果未挂载 → 用新结果
    pc.save_state({"mounted_result_id": "rid-OLD", "route": "USERLINE", "manual": True})
    nm, rid = pt.resolve_start_route(["OTHER", "NEWEST", "USERLINE"])
    check("新结果优先", nm == "NEWEST" and rid == "rid-S", f"{nm}/{rid}")
    # (b) 已挂载 → 保留用户线路
    pc.save_state({"mounted_result_id": "rid-S", "route": "USERLINE", "manual": True})
    nm, rid = pt.resolve_start_route(["OTHER", "NEWEST", "USERLINE"])
    check("已挂载 → 用用户线路", nm == "USERLINE" and rid == "", f"{nm}/{rid}")
    # (c) 用户线路已不在节点列表 → 用 best
    pc.save_state({"mounted_result_id": "rid-S", "route": "GONE", "best": "NEWEST"})
    nm, rid = pt.resolve_start_route(["OTHER", "NEWEST"])
    check("失效线路 → 回落 best", nm == "NEWEST", nm)
    # (d) 都没有 → 第一个节点兜底
    pc.save_state({"mounted_result_id": "rid-S", "route": "GONE", "best": "ALSO_GONE"})
    nm, rid = pt.resolve_start_route(["OTHER", "SECOND"])
    check("兜底用第一个节点", nm == "OTHER", nm)

    print("== 16. GUI / CLI 共用同一套启动选线规则 ==")
    gui_src = (Path(__file__).parent / "windoworld_gui.py").read_text(encoding="utf-8")
    cli_src = (Path(__file__).parent / "windoworld_cli.py").read_text(encoding="utf-8")
    check("GUI 用 resolve_start_route", "resolve_start_route(names)" in gui_src)
    check("CLI 用 resolve_start_route", "resolve_start_route(names)" in cli_src)
    check("GUI 不再各自拼装选线顺序", "pend_name if pend_name in names" not in gui_src)
    check("CLI 不再各自拼装选线顺序", "pend_name if pend_name in names" not in cli_src)

    print("== 17. 启动时执行 state 迁移 ==")
    check("GUI 启动调用 migrate_state", "migrate_state()" in gui_src)
    check("CLI 启动调用 migrate_state", "migrate_state()" in cli_src)

    print("== 18. 失效表新旧身份兼容 (改身份键格式不能把坏节点复活) ==")
    p1 = {"type": "vless", "server": "a.com", "port": 443, "uuid": "u1",
          "servername": "s1.com", "plugin": ""}
    p2 = {"type": "vless", "server": "a.com", "port": 443, "uuid": "u1",
          "servername": "s2.com", "plugin": ""}
    new_id = pc.proxy_identity(p1)
    old_id = pc.legacy_identity(p1)
    check("新旧身份不同", new_id != old_id, f"{new_id} / {old_id}")
    check("旧身份是新身份的前 4 段", pc.legacy_from_identity(new_id) == old_id,
          f"{pc.legacy_from_identity(new_id)} != {old_id}")
    check("identity_variants 含两种", pc.identity_variants(p1) == {new_id, old_id})
    # 旧格式失效记录 -> 节点仍应被剔除
    pc.DEAD_FILE.write_text(json.dumps({old_id: {"fails": 2, "first_fail": time.time(),
                                                  "last_fail": time.time()}}),
                            encoding="utf-8")
    kept, pruned = pc.prune_dead([p1, p2])
    check("旧格式失效记录仍能剔除节点", pruned >= 1, f"pruned={pruned}")
    check("is_dead 认旧身份", pc.is_dead(old_id))
    check("is_dead 认新身份", pc.is_dead(new_id))
    # 一对多歧义: 旧键对应两个节点时, 失败的那个保住黑名单, 测通的那个不被牵连
    pc.DEAD_FILE.write_text(json.dumps({old_id: {"fails": 2, "first_fail": time.time(),
                                                  "last_fail": time.time()}}),
                            encoding="utf-8")
    pc.record_results([{"id": pc.proxy_identity(p1), "ok": False, "tested": True},
                        {"id": pc.proxy_identity(p2), "ok": True, "tested": True}])
    d2 = pc.load_dead()
    check("歧义组: 失败节点保住黑名单",
          pc.proxy_identity(p1) in d2 and old_id not in d2,
          f"keys={[k for k in d2 if 'a.com' in k]}")
    check("歧义组: 测通节点未被拉黑", pc.proxy_identity(p2) not in d2)
    # 全组测通 -> 旧记录作废
    pc.DEAD_FILE.write_text(json.dumps({old_id: {"fails": 2, "first_fail": time.time(),
                                                  "last_fail": time.time()}}),
                            encoding="utf-8")
    pc.record_results([{"id": pc.proxy_identity(p1), "ok": True, "tested": True},
                        {"id": pc.proxy_identity(p2), "ok": True, "tested": True}])
    check("全组测通 -> 旧记录作废", not any("a.com" in k for k in pc.load_dead()),
          str(list(pc.load_dead().keys())))
    # 测通即恢复: 新键记录被清掉
    pc.DEAD_FILE.write_text(json.dumps({new_id: {"fails": 2, "first_fail": time.time(),
                                                  "last_fail": time.time()}}),
                            encoding="utf-8")
    pc.record_results([{"id": new_id, "ok": True, "tested": True}])
    check("测通 -> 从失效表移除", new_id not in pc.load_dead())
    # 未测到的节点不算失败
    pc.DEAD_FILE.write_text(json.dumps({}, ensure_ascii=False), encoding="utf-8")
    pc.record_results([{"id": new_id, "ok": False, "tested": False}])
    check("未测到的节点不记失败", new_id not in pc.load_dead())

    print("== 19. 延迟值归一: as_delay ==")
    check("三元组脏数据取最后一项", pc.as_delay(["NODE", "G", 120]) == 120)
    check("三元组末项为 None → None", pc.as_delay(["NODE", "G", None]) is None)
    check("int 正常透传", pc.as_delay(250) == 250)
    check("字符串数字可转", pc.as_delay("310") == 310)
    check("None → None", pc.as_delay(None) is None)
    check("0 → None (未测出)", pc.as_delay(0) is None)
    check("bool 不当数字", pc.as_delay(True) is None)
    check("垃圾字符串 → None", pc.as_delay("abc") is None)
    check("空 list → None", pc.as_delay([]) is None)

    print("== 20. 回归: 测速结果里的 delay 必须是纯 int (不能是三元组) ==")
    # 旧 bug: one() 返回 (name, tag, delay) 三元组, as_completed 里直接
    # `d = fut.result()` 就把整个三元组写进了 r["delay_G"] →
    # 结果文件里 delay_G 变成 list, ok_g 统计全错, GUI 解包直接崩。
    stub = {"NODE-A": 111, "NODE-B": None, "NODE-C": 333}
    pt.delay_test = lambda name, url, timeout=5000: stub.get(name)
    rows = pt.test_delay_batch(["NODE-A", "NODE-B", "NODE-C"], workers=4, timeout_ms=500)
    by_name = {r["name"]: r for r in rows}
    for nm in ("NODE-A", "NODE-B", "NODE-C"):
        for f in ("delay_G", "delay_H"):
            v = by_name[nm][f]
            check(f"{nm}.{f} 是 int 或 None", v is None or isinstance(v, int), repr(v))
    check("NODE-A 测通", by_name["NODE-A"]["ok"] is True)
    check("NODE-B 未测通", by_name["NODE-B"]["ok"] is False)
    ok_g = sum(1 for r in rows if pc.as_delay(r.get("delay_G")) is not None)
    check("ok_g 统计正确 (2 而非 3)", ok_g == 2, f"ok_g={ok_g}")
    check("延迟排序: 快的在前", rows[0]["name"] == "NODE-A", rows[0]["name"])

    print("== 21. 回归: 脏数据喂给 pick_best 也不崩 ==")
    dirty = [
        {"name": "d1", "ok": True, "tags": ["G", "H"],
         "delay_G": ["d1", "G", 200], "delay_H": ["d1", "H", 200], "mbps": 1.0},
        {"name": "d2", "ok": True, "tags": ["G", "H"],
         "delay_G": 500, "delay_H": 500, "mbps": 50.0},
    ]
    best = pt.pick_best(dirty)
    check("脏数据不抛异常", best is not None, "pick_best 崩了")
    check("脏数据下速度优先仍生效", best["name"] == "d2", best["name"])

    print("== 22. 回归: GUI 轮询线程用 .is_set() (Event 对象恒为真) ==")
    gui_src2 = (Path(__file__).parent / "windoworld_gui.py").read_text(encoding="utf-8")
    # 只看真正的代码行 (跳过注释), 否则会被解释性注释自己命中
    code_lines = [ln.strip() for ln in gui_src2.splitlines()
                  if ln.strip() and not ln.strip().startswith("#")]
    check("GUI 不再用 `while not self._closing:`",
          not any("while not self._closing:" in ln for ln in code_lines),
          "Event 对象恒真 → 轮询体一次都不执行")
    check("GUI 用 `while not self._closing.is_set():`",
          any("while not self._closing.is_set():" in ln for ln in code_lines))

    print()
    if FAIL:
        print(f"✗ {len(FAIL)} 项失败:")
        for f in FAIL:
            print("   -", f)
        shutil.rmtree(tmp, ignore_errors=True)
        return 1
    print(f"✓ 全部 {OK} 项通过")
    shutil.rmtree(tmp, ignore_errors=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
