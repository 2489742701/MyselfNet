#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
代理线路自动测速 + 保留最优线路 (双站点: 谷歌 / GitHub)
======================================================
流程:
  1. 生成配置并启动 mihomo (含全部节点, 补齐 hysteria2/reality/xhttp 等)
  2. 并发对所有节点分别测 Google 204 与 GitHub API 延迟, 结果按站点打标签 (G / H)
  3. 汇总出每个节点的标签: [G] [H] [GH] [无] — 保存到 runtime/site_tags.json
  4. 对双站可用且延迟达标的前 N 个节点做下载速度实测
  5. 选出最优线路写入 runtime/best.json, 并把 mihomo BEST/PROXY 组切过去

结果缓存: runtime/speedtest_results.json (全量明细) + runtime/site_tags.json (标签摘要)

用法:
  python proxy_test.py                 # 全量测试
  python proxy_test.py --limit 300     # 只测前 300 个
  python proxy_test.py --no-speed      # 只测延迟, 不做下载测速
"""

from __future__ import annotations

import argparse
import concurrent.futures as cf
import json
import sys
import time
from pathlib import Path

import requests

from proxy_common import (
    ALIVE_FILE, BEST_FILE, CORE_LOCK, GOOGLE_TEST_URL, GITHUB_TEST_URL, MIXED_PORT,
    RESULT_FILE, SITE_TAGS_FILE, SPEEDTEST_PORT, SPEED_TEST_URL, TEST_SITES,
    apply_config, as_delay, core_running, current_best, current_route, delay_test,
    group_now, load_proxies, load_state, log, mark_mounted, mount_best,
    proxy_identity, record_results, save_state, set_group, set_route_state, write_config,
)
from proxy_common import stop_core

try:
    sys.stdout.reconfigure(encoding="utf-8")
except Exception:
    pass


def _atomic_write_json(path: Path, obj) -> None:
    """原子写 JSON (先写 tmp 再 os.replace)。

    非原子写会留下半截文件 —— 进程被杀 / 断电时, speedtest_results.json 只写了一半,
    下次启动读出来就是坏 JSON, 用户的历史测速结果全丢。
    """
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(path.name + ".tmp")
        tmp.write_text(json.dumps(obj, ensure_ascii=False, indent=2), encoding="utf-8")
        tmp.replace(path)
    except Exception as e:
        log(f"写入 {path.name} 失败: {type(e).__name__}: {e}")


def _as_delay(v) -> int | None:
    """把延迟值归一成 int (ms), 非法值一律 None。

    统一走 proxy_common.as_delay —— GUI / CLI 读延迟时用的是同一个函数,
    避免"写入时清洗了、读取时没清洗"造成的行为不一致。
    """
    return as_delay(v)


def test_delay_batch(names: list[str], workers: int, timeout_ms: int,
                     progress=None, cancel=None,
                     identities: dict[str, str] | None = None) -> list[dict]:
    """并发测双站点延迟, 返回 [{name, id, delay_G, delay_H, ok, tags, tested}]。

    progress(done_jobs, total_jobs, alive) 用于无阻塞 UI 回调; cancel 是 threading.Event。
    identities: 名称 → 节点稳定身份 (跨抓取批次不变), 用于按身份匹配结果。

    **tested**: 该节点是否真的被测过。被取消的节点 tested=False —— 不能算失败,
    否则连续取消两次就能把整个节点池拉黑。
    """
    identities = identities or {}
    results: dict[str, dict] = {n: {"name": n, "id": identities.get(n, ""),
                                    "delay_G": None, "delay_H": None,
                                    "ok": False, "tags": [], "tested": True} for n in names}
    jobs = [(n, tag) for n in names for tag in TEST_SITES]
    total = len(jobs)
    t0 = time.time()
    done = 0
    alive = 0
    cancelled: set[str] = set()
    last_push = 0.0

    def one(job):
        name, tag = job
        if cancel is not None and cancel.is_set():
            cancelled.add(name)
            return name, tag, None
        return name, tag, delay_test(name, TEST_SITES[tag], timeout_ms)

    # as_completed: 按完成顺序产出, 而不是提交顺序 —— 否则第一个慢节点会把
    # 后面所有已完成的结果一起堵住, 进度条看起来像卡死。
    # 旧代码用 ex.map, 它是**按提交顺序**返回的, 注释和实现对不上 ——
    # 一个卡 5 秒的节点会让后面已经测完的结果全部等着, 界面看着像死了。
    with cf.ThreadPoolExecutor(max_workers=workers) as ex:
        futures = {ex.submit(one, job): job for job in jobs}
        for fut in cf.as_completed(futures):
            name, tag = futures[fut]
            try:
                d = fut.result()
            except Exception:
                d = None
            # one() 回的是 (name, tag, delay) 三元组, 这里必须取**第三项**。
            # 旧代码直接把整个三元组塞进 r["delay_G"] → delay_G 变成 list,
            # 于是 ok_g/ok_h 把所有节点都算成"通", min() 拿 list 比较,
            # GUI 读 best_delay_G 时按 2 个变量解包直接崩。
            if isinstance(d, (tuple, list)):
                d = d[2] if len(d) > 2 else None
            # 历史结果文件里可能存了 list/str 形态的延迟, 一律归一成 int。
            d = _as_delay(d)
            r = results[name]
            if tag == "G":
                r["delay_G"] = d
            else:
                r["delay_H"] = d
            if d is not None:
                r["ok"] = True
                alive += 1
                r["tags"].append(tag)
            done += 1
            now = time.time()
            if progress:
                # 节流: 每个 job 都 emit 会让 GUI 收到上千次跨线程信号, 测速期间界面发木
                if done == total or now - last_push >= 0.15:
                    last_push = now
                    progress(done, total, alive)
            elif done % 200 == 0 or done == total:
                log(f"  进度 {done}/{total}  可用 {alive}  用时 {time.time() - t0:.0f}s")
    results_list = list(results.values())
    for r in results_list:
        r["tags"] = sorted(set(r["tags"]), reverse=True)  # G,H → ["G","H"]
        if r["name"] in cancelled:
            r["tested"] = False
    # 排序: 双站可用优先, 再按双站最优延迟
    def key(r):
        dg, dh = _as_delay(r.get("delay_G")), _as_delay(r.get("delay_H"))
        if dg is not None and dh is not None:
            return (0, min(dg, dh))
        if dg is not None:
            return (1, dg)
        if dh is not None:
            return (2, dh)
        return (3, 10**9)
    results_list.sort(key=key)
    return results_list


def measure_download(name: str, timeout: float = 10.0, max_bytes: int = 2 * 1024 * 1024,
                     max_seconds: float = 6.0) -> dict:
    """经 SPEEDTEST 端口对指定节点做下载测速, 返回 {speed_ok, mbps, bytes, seconds}。"""
    if not set_group("SPEEDTEST", name):
        return {"speed_ok": False, "mbps": 0.0, "bytes": 0, "seconds": 0.0, "error": "切换节点失败"}
    proxies = {"http": f"http://127.0.0.1:{SPEEDTEST_PORT}", "https": f"http://127.0.0.1:{SPEEDTEST_PORT}"}
    t0 = time.time()
    total = 0
    try:
        with requests.get(SPEED_TEST_URL, stream=True, timeout=timeout, proxies=proxies) as r:
            if r.status_code != 200:
                return {"speed_ok": False, "mbps": 0.0, "bytes": 0, "seconds": 0.0,
                        "error": f"HTTP {r.status_code}"}
            for chunk in r.iter_content(65536):
                total += len(chunk)
                if total >= max_bytes or time.time() - t0 >= max_seconds:
                    break
    except Exception as e:
        return {"speed_ok": False, "mbps": 0.0, "bytes": total, "seconds": time.time() - t0,
                "error": f"{type(e).__name__}: {str(e)[:60]}"}
    secs = max(time.time() - t0, 0.001)
    if total < 64 * 1024:  # 读到的数据太少, 视为失败
        return {"speed_ok": False, "mbps": 0.0, "bytes": total, "seconds": secs, "error": "数据量不足"}
    return {"speed_ok": True, "mbps": round(total * 8 / secs / 1e6, 3), "bytes": total,
            "seconds": round(secs, 2)}


def _min_delay(r: dict) -> int:
    ds = [_as_delay(r.get("delay_G")), _as_delay(r.get("delay_H"))]
    ds = [x for x in ds if x is not None]
    return min(ds) if ds else 10 ** 9


def _tags_of(r: dict) -> list:
    """取节点标签 (兼容缺字段的历史结果文件)。

    旧代码直接 r["tags"] 下标 —— 结果文件里只要有一条记录缺 tags
    (早期版本写的、或被手工改过), 整个测速流程就在 pick_best 里抛 KeyError,
    用户看到的是"测速崩了"而不是结果。
    """
    t = r.get("tags")
    return list(t) if isinstance(t, (list, tuple)) else []


def pick_best(results: list[dict]) -> dict | None:
    """选出最优线路。

    规则: 双站可用优先; 同一档内 **速度优先** (下载测速的 mbps 越大越好),
    速度相同时再比延迟; 没有速度数据时按延迟。
    注意: 速度优先于延迟, 否则会出现"测出了速度, 却选了延迟最低的慢节点"。
    """
    ok = [r for r in results if r.get("ok")]
    if not ok:
        return None
    if any(r.get("mbps") for r in ok):
        # 排序键: 双站优先 → 速度 → 延迟。
        # 注意**不要**把没有速度数据的节点直接过滤掉: 下载测速只跑前 top 个候选,
        # 剩下的双站节点没有 mbps, 过滤掉会导致"唯一能用的双站节点"被漏选。
        # 没有速度数据时 mbps 记 0, 自然排在有速度的节点后面。
        # 另外双站(tags 多) 必须排在最前, 所以用 -len(tags) 而不是 len(tags);
        # 旧代码用 len(tags) 升序, 会把"只通一个站但速度快"的节点排到"双站都通但慢"前面。
        ok.sort(key=lambda r: (-len(_tags_of(r)), -(r.get("mbps") or 0), _min_delay(r)))
    else:
        ok.sort(key=lambda r: (-len(_tags_of(r)), _min_delay(r)))
    return ok[0]


def pick_speed_candidates(results: list[dict], top: int) -> list[dict]:
    """挑去做下载测速的候选节点。

    关键: 按 **延迟排序后** 取前 N 个, 而不是按原顺序取前 N 个 ——
    原顺序是抓取顺序, 会把快节点漏在候选之外, 导致"明明有更快的节点,
    却没被测速, 更没被选中"。
    """
    ok = [r for r in results if r.get("ok")]
    both = [r for r in ok if len(_tags_of(r)) >= 2]
    single = [r for r in ok if len(_tags_of(r)) < 2]
    both.sort(key=_min_delay)
    single.sort(key=_min_delay)
    # 双站节点优先占候选名额 (它们才是真正能用的线路), 单站节点补位
    return (both + single)[:top]


def result_id(data: dict) -> str:
    """取该轮测速结果的唯一标识。

    优先用文件里的 "result_id" 字段 (写结果时生成的高精度时间戳);
    老结果文件没有这个字段时退回 "updated_at" (秒级字符串) —— 这种情况下
    同一秒跑两轮仍可能撞号, 但总比完全没有标识强。
    """
    rid = str(data.get("result_id") or "").strip()
    if rid:
        return rid
    return str(data.get("updated_at") or "")


def read_latest_result() -> tuple[dict, dict | None, str]:
    """读最新一轮测速结果, 返回 (原始数据, 最优线路, 该轮唯一标识)。"""
    try:
        data = json.loads(RESULT_FILE.read_text(encoding="utf-8"))
    except Exception:
        return {}, None, ""
    if not isinstance(data, dict):
        return {}, None, ""
    results = data.get("results") or []
    if not results:
        return data, None, result_id(data)
    return data, pick_best(results), result_id(data)


def pending_best() -> tuple[str, str]:
    """最新一轮测速结果如果**还没被挂载**, 返回 (最优线路名, 该轮标识)。

    用于"核心没在跑时, 启动该用哪条线路": 直接用最新最优, 而不是等
    核心起来之后再去切一次 (切了会打断用户已经建立的连接)。
    """
    data, best, rid = read_latest_result()
    if best is None:
        return "", ""
    st = load_state()
    if rid and str(st.get("mounted_result_id") or "") == rid:
        return "", rid          # 这一轮已经挂过了
    if rid and str(st.get("mounted_best_at") or "") == str(data.get("updated_at") or ""):
        return "", rid
    return best["name"], rid


def resolve_start_route(names: list[str]) -> tuple[str, str]:
    """决定"核心没在跑时, 用哪条线路启动", 返回 (线路名, 该轮结果标识)。

    选择顺序 (GUI 与 CLI 共用同一套规则, 不能各写一份):
      1) 最新一轮测速结果**还没挂载过** → 用它 ("新的顶替旧的")
      2) 用户当前实际在跑的线路 (route 优先)
      3) 最新测速的最优 (best)
      4) 第一个节点 (兜底)

    走 1) 时会把这一轮标记成"已挂载" —— 否则下次启动又会顶一次,
    用户手动选的线路每次启动都被冲掉。
    """
    st = load_state()
    pend_name, rid = pending_best()
    if pend_name and pend_name in names:
        return pend_name, rid
    route = str(st.get("route") or "")
    if route in names:
        return route, ""
    best = str(st.get("best") or "")
    if best in names:
        return best, ""
    return (names[0] if names else ""), ""


def remount_latest_best(log_fn=None) -> tuple[bool, str]:
    """按**最新一次测速结果**重新挂载最优线路。

    用途: "重新测速"每次跑完都要用新的结果顶替旧的 —— 不管上一轮挂的是哪条,
    一律以最新一轮 speedtest_results.json 里选出的最优线路为准。
    返回 (是否成功, 说明)。
    """
    _log = log_fn or log
    data, best, rid = read_latest_result()
    if best is None:
        return False, "还没有可用的测速结果, 请先测速"
    if not best:
        return False, "测速结果里没有可用线路"
    result_at = str(data.get("updated_at") or "")
    # 核心实际生效的线路已经是这条 → 无需重复切换。
    # 但仍要写 state["route"], 因为 state 可能落后于核心 (比如核心被别人改了)。
    live = current_route()
    if live and live == best["name"]:
        _log(f"✓ 当前线路已是最新最优: {best['name'][:44]}")
        mark_mounted(result_at, best["name"], rid)
        return True, best["name"]
    ok, name = mount_best(best["name"])
    if ok:
        _log(f"✓ 已重新挂载最新最优线路: {name[:44]}")
        mark_mounted(result_at, name, rid)
    else:
        _log(f"!! 重新挂载失败: {name[:44]} (核心未运行或 API 拒绝)")
    return ok, name


def ensure_latest_mounted(log_fn=None, start_if_needed: bool = True) -> tuple[bool, str]:
    """确保核心当前线路 == 最新一轮测速选出的最优线路。

    这是"新的顶替旧的"的**唯一判定点**, 启动流程和「重新测速」都调它:
    - 最新一轮测速结果**已经挂载过** (state["mounted_best_at"] == 结果文件 updated_at)
      → 什么都不做, 保留用户当前线路 (哪怕用户手动换过)
    - 没挂载过 → 用最新最优重新挂载 (新的顶替旧的)

    为什么要记 mounted_best_at: 只比"线路名是否相同"不够 —— 用户手动选过
    一条线路后, 线路名跟最新最优不一样, 每次启动都强行改回去, 用户的手动
    选择就永远存不住。记"这一轮结果挂过了"才能既做到新的顶替旧的,
    又不覆盖用户手动选择。

    返回 (是否已一致/已挂载成功, 线路名)。
    """
    _log = log_fn or log
    data, best, rid = read_latest_result()
    if not best:
        return False, ""
    name = best["name"]
    result_at = str(data.get("updated_at") or "")
    st = load_state()
    live = current_route()
    mounted_id = str(st.get("mounted_result_id") or "")
    mounted_at = str(st.get("mounted_best_at") or "")
    already = bool(rid) and (
        (mounted_id and mounted_id == rid)
        or (not mounted_id and mounted_at and mounted_at == result_at)
    )
    if already:
        # 这一轮结果**已经挂载过** —— 不再动线路。
        # 但核心可能是**后来才起来的** (比如用户中途重启了电脑), 此时
        # 核心里的线路是配置里的默认值, 不是用户上次选的那条 → 需要补挂。
        if live and live != name:
            # 用户手动选过线路 → 恢复用户选的那条 (不是最新最优),
            # 否则用户的手动选择每次重启都被冲掉。
            want = st.get("route") or name
            if want and want != live:
                # manual=True: 恢复的是用户手动选过的线路, 必须保留手动标记,
                # 否则 state["manual"] 被清成 False, 下次启动又会被顶掉。
                ok2, _ = mount_best(want, start_if_needed=False, manual=bool(st.get("manual")))
                if ok2:
                    _log(f"核心当前线路 {live[:24]} 与记录的不一致, 已恢复为 {want[:24]}")
                    return True, want
                # 用户选的那条可能已经不在节点列表里了 (节点每天都在换)
                # → 回落到最新最优, 别让界面停在一条已经失效的线路上。
                _log(f"恢复用户线路失败 ({want[:24]}), 改用最新最优")
                ok3, mnt = mount_best(name, start_if_needed=False)
                if ok3:
                    _log(f"✓ 已挂载最新最优线路: {mnt[:44]}")
                    mark_mounted(result_at, mnt, rid)
                    return True, mnt
        return True, name
    if live == name:
        # 一致: 补写 state, 并标记这一轮已挂载
        mark_mounted(result_at, name, rid)
        return True, name
    _log(f"当前线路与最新最优不一致 ({live[:24] or '无'} → {name[:24]}), 重新挂载最新最优")
    ok, mounted = mount_best(name, start_if_needed=start_if_needed)
    if ok:
        _log(f"✓ 已挂载最新最优线路: {mounted[:44]}")
        # 记下"这一轮结果已挂载" —— 不记的话, 每次启动都会重新顶一次,
        # 界面上的"最新最优未挂载"提示会一直亮着。
        mark_mounted(result_at, mounted, rid)
    else:
        _log(f"!! 挂载最新最优线路失败: {mounted[:44]} (核心未运行或 API 拒绝)")
    return ok, mounted


def run_test(limit: int = 0, workers: int = 16, timeout_ms: int = 5000,
             top: int = 8, do_speed: bool = True, alive_only: bool = False,
             progress=None, cancel=None, log_fn=None, mount: bool = True) -> dict:
    """一次完整的测速流程, 可从 GUI 调 (线程内)。

    progress(done, total, alive) 阶段回调; log_fn(str) 替代内置 log。
    mount=True (默认) 表示测完立刻把**本轮**的最优线路挂载到 BEST/PROXY 组 ——
    新一轮结果永远顶替上一轮, 不用管上一轮挂的是哪条。
    返回 {"ok": bool, "summary": dict, "error": str|None}。

    整个流程持有 CORE_LOCK —— 手动测速和定时测速并发时会互相覆盖
    config.yaml / BEST 组 / SPEEDTEST 组, 测出对方的节点速度。
    """
    _log = log_fn or log

    with CORE_LOCK:
        proxies = load_proxies()
        if not proxies:
            return {"ok": False, "summary": {}, "error": "没有可用节点, 先运行 python fetch_nodes.py"}
        names = [p["name"] for p in proxies]
        if limit > 0:
            names = names[:limit]
        _log(f"节点总数 {len(proxies)}, 本次测试 {len(names)} × 2 站点 (Google / GitHub)")

        # 写配置前先读一次最新 state, 避免用旧快照把 secret 抹掉。
        # BEST 组成员用**实际生效的线路** (route), 不用 state["best"]:
        # 用户手动换过线路时, 用 best 写配置会让核心默认切回 best,
        # 测速过程中用户的线路被静默顶掉。
        state = load_state()
        cur_best = state.get("route") or state.get("best")
        write_config(proxies, cur_best if cur_best in [p["name"] for p in proxies] else None)
        if cancel is not None and cancel.is_set():
            return {"ok": False, "summary": {}, "error": "已取消"}
        # 用 apply_config 而不是 start_core: 核心已在跑时, start_core 直接返回 True
        # 而不重载配置 —— 新节点根本没进核心配置, delay_test 全部 404,
        # 结果就是"所有节点都失效"被误记进失效表。
        core_was_running = core_running()
        if not apply_config():
            return {"ok": False, "summary": {}, "error": "核心启动失败"}

        t0 = time.time()
        _log("== 阶段1: Google / GitHub 双站点延迟测试 ==")
        idents = {p["name"]: proxy_identity(p) for p in proxies}
        results = test_delay_batch(names, workers, timeout_ms, progress=progress, cancel=cancel,
                                   identities=idents)
        ok_g = sum(1 for r in results if _as_delay(r.get("delay_G")) is not None)
        ok_h = sum(1 for r in results if _as_delay(r.get("delay_H")) is not None)
        ok_both = sum(1 for r in results if len(_tags_of(r)) == 2)
        _log(f"延迟测试完成: Google 可用 {ok_g}  GitHub 可用 {ok_h}  双站可用 {ok_both}  "
             f"总计 {len(names)}  用时 {time.time() - t0:.0f}s")

        # 取消: 到此为止就停手 —— 不更新失效表、不覆盖历史结果、不动线路。
        # 否则用户看到"已取消", 实际线路已经被切了、历史结果也毁了。
        if cancel is not None and cancel.is_set():
            _log("!! 已取消: 本轮结果不写入, 保留原有线路与测速结果")
            if not core_was_running:
                # 是我们把核心拉起来的 → 收回去, 别让"已取消"留下一个
                # 明明没在用的代理核心在后台跑着。
                stop_core()
            return {"ok": False, "summary": {}, "error": "已取消", "cancelled": True}

        # 更新失效表: 测通即恢复; 只有连续失败达到阈值才拉黑 (好节点不会被误删)
        try:
            st_dead = record_results(results)
            if st_dead.get("skipped"):
                _log("本轮一个节点都没测通, 判定为本机网络问题, 失效表保持不变")
            elif st_dead["newly_dead"] or st_dead["recovered"]:
                _log(f"失效表更新: 新增拉黑 {st_dead['newly_dead']} 个, 恢复 {st_dead['recovered']} 个, "
                     f"当前拉黑 {st_dead['total']} 个")
        except Exception as e:
            _log(f"更新失效表失败: {e}")

        if not any(r["ok"] for r in results):
            _log("!! 所有节点均不可用 (可能本机网络受限或节点已失效)")
            if alive_only:
                alive = {"updated_at": time.strftime("%Y-%m-%d %H:%M:%S"), "runner": "github-actions",
                         "total": len(names), "google_ok": 0, "github_ok": 0, "both_ok": 0, "alive": []}
                _atomic_write_json(ALIVE_FILE, alive)
                if not core_was_running:
                    stop_core()
                return {"ok": False, "summary": alive, "error": "所有节点均不可用"}
            # 全部不可用时 **不要覆盖** 之前的好结果 (否则一次网络抖动就把历史清空,
            # 界面会变成"暂无可用节点", 也不知道上次选中的哪条线路)
            try:
                old = json.loads(RESULT_FILE.read_text(encoding="utf-8"))
                old_ok = sum(1 for r in old.get("results", []) if r.get("ok"))
            except Exception:
                old_ok = 0
            if old_ok <= 0:
                _atomic_write_json(RESULT_FILE, {"updated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
                                                 "total": len(names), "ok": 0, "results": results})
            else:
                _log(f"(保留上次测速结果: 原有 {old_ok} 个可用节点)")
            if not core_was_running:
                stop_core()
            return {"ok": False, "summary": {"total": len(names)}, "error": "所有节点均不可用"}

        # 站点标签摘要 (保留缓存)
        tags_summary = {
            "updated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
            "total": len(names),
            "google_ok": ok_g,
            "github_ok": ok_h,
            "both_ok": ok_both,
            "nodes": {r["name"]: {"tags": r["tags"], "delay_G": r["delay_G"], "delay_H": r["delay_H"]}
                      for r in results if r["ok"]},
        }
        _atomic_write_json(SITE_TAGS_FILE, tags_summary)
        _log(f"站点标签已保存: {SITE_TAGS_FILE}")

        if alive_only:
            alive = {
                "updated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
                "runner": "github-actions",
                "total": len(names),
                "google_ok": ok_g,
                "github_ok": ok_h,
                "both_ok": ok_both,
                "alive": [{"name": r["name"], "tags": r["tags"],
                           "delay_G": r["delay_G"], "delay_H": r["delay_H"]}
                          for r in results if r["ok"]],
            }
            _atomic_write_json(ALIVE_FILE, alive)
            _log(f"存活节点表已输出: {ALIVE_FILE} ({len(alive['alive'])} 个)")
            if not core_was_running:
                stop_core()
            return {"ok": True, "summary": alive, "error": None}

        top_rows = pick_speed_candidates(results, top)
        if do_speed:
            _log(f"== 阶段2: 下载速度实测 (前 {len(top_rows)} 个) ==")
            try:
                for i, r in enumerate(top_rows):
                    if cancel is not None and cancel.is_set():
                        _log("!! 下载测速阶段已取消, 保留原有线路")
                        return {"ok": False, "summary": {}, "error": "已取消", "cancelled": True}
                    sp = measure_download(r["name"])
                    # 只写速度相关字段, **不要覆盖 ok** —— 延迟测通就是 ok=True,
                    # 下载测速失败不代表这个节点不通。旧代码 r.update(sp) 把 ok 改成
                    # False, 导致"保留上次好结果"的判断被低估。
                    r["mbps"] = sp.get("mbps", 0.0)
                    r["speed_ok"] = bool(sp.get("speed_ok"))
                    r["speed_error"] = sp.get("error")
                    r["speed_bytes"] = sp.get("bytes", 0)
                    tg = "/".join(_tags_of(r))
                    _log(f"  {'✓' if sp.get('speed_ok') else '✗'} [{tg:<4}] {r['name'][:36]:<38} "
                         f"G {r['delay_G'] or '-'}ms  H {r['delay_H'] or '-'}ms  "
                         f"速度 {sp.get('mbps', 0)} Mbps" + (f"  ({sp.get('error')})" if sp.get("error") else ""))
                    if progress:
                        progress(len(names) * 2 + i + 1, len(names) * 2 + len(top_rows), ok_g + ok_h)
            finally:
                # 测速组用完要复原 —— 否则 SPEEDTEST 组会停在最后一个测过的节点上,
                # 任何走 7891 端口的东西都会意外走那条线路。
                # 放在 finally 里: 取消/异常时也要复原, 否则用户取消一次测速,
                # 测速端口就永久留在某个测过的节点上。
                # 复原目标是**实际生效的线路** (state["route"]), 不是 best ——
                # 用户手动换过线路时复原到 best 会把用户线路顶掉。
                valid = {p["name"] for p in proxies}
                restore = (cur_best if cur_best in valid
                           else (top_rows[0]["name"] if top_rows else ""))
                if restore:
                    if not set_group("SPEEDTEST", restore):
                        _log(f"!! 测速组复原失败 (SPEEDTEST → {restore[:36]})")
                    else:
                        _log(f"测速组已复原: SPEEDTEST → {restore[:36]}")

        best = pick_best(results)
        if not best:
            return {"ok": False, "summary": {}, "error": "未选出可用线路"}
        _log(f"== 最优线路: {best['name']}  标签 {'/'.join(_tags_of(best))}  "
             f"G {best['delay_G'] or '-'}ms  H {best['delay_H'] or '-'}ms  速度 {best.get('mbps', 0)} Mbps ==")

        # 切到最优线路: 先保证核心在跑, 再切组; 失败要如实报错, 不能静默吞掉
        mounted = False
        if mount:
            ok_mnt, mnt_name = mount_best(best["name"])
            mounted = ok_mnt
            if ok_mnt:
                _log(f"✓ 已切换到最优线路: {mnt_name[:44]}")
            else:
                _log(f"!! 切换最优线路失败: {mnt_name[:44]} (核心未运行或 API 拒绝)")
        else:
            _log("(本次不切换线路, 只记录结果)")

        # 只写自己关心的字段 (save_state 是合并语义) —— 传整份快照会把
        # 读到那一刻的旧值一起写回, 覆盖掉别的线程刚写的字段 (如 auto_last_fetch_day)。
        now = time.strftime("%Y-%m-%d %H:%M:%S")
        # 本轮结果的唯一标识: 高精度时间戳。同一秒内跑两轮测速时
        # updated_at 字符串相同, 只有它能区分"哪一轮" → 决定要不要重新挂载。
        rid = f"{time.time():.6f}"
        # 延迟一律存成 int —— GUI 读 best_delay_G/best_delay_H 时是按两个
        # 变量解包的, 存 list 会直接 ValueError: too many values to unpack。
        best_dg = _as_delay(best.get("delay_G"))
        best_dh = _as_delay(best.get("delay_H"))
        save_state({
            "best": best["name"],
            "best_tags": _tags_of(best),
            "best_delay": best_dg if best_dg is not None else best_dh,
            "best_delay_G": best_dg,
            "best_delay_H": best_dh,
            "best_mbps": best.get("mbps", 0),
            "tested_at": now,
            "ok_g": ok_g,
            "ok_h": ok_h,
            "ok_both": ok_both,
            "total": len(names),
            # 记下本轮测速时间: 调度器靠它判断"要不要再测", 不记的话启动后 30 秒
            # 就会把刚做过的测速再来一遍。
            "auto_last_test": time.time(),
        })

        _atomic_write_json(RESULT_FILE, {
            "updated_at": now, "result_id": rid, "total": len(names),
            "google_ok": ok_g, "github_ok": ok_h, "both_ok": ok_both, "best": best,
            "results": results,
        })
        _atomic_write_json(BEST_FILE, {
            "name": best["name"], "tags": _tags_of(best),
            "delay_ms_G": best["delay_G"], "delay_ms_H": best["delay_H"],
            "mbps": best.get("mbps", 0), "updated_at": now,
        })
        # 标记"本轮结果已挂载" —— 启动流程靠它判断要不要再挂一次。
        # **只在真的挂上时才标记**: mount=False (定时测速时核心没跑) 不能标记,
        # 否则这一轮结果永远不会再被挂载, 用户启动后拿到的还是旧线路。
        if mounted:
            mark_mounted(now, best["name"], rid)
        elif mount:
            # 挂载失败了: 也不标记, 让启动流程 / 下次「重新测速」再试一次
            save_state({"mounted_best_at": "", "mounted_result_id": ""})
        # mount=False (定时测速, 核心没跑): **不能停核心** —— 用户可能正在用。
        # 但如果核心本来就没在跑, 而我们为了测速把它拉起来了, 就该收回去:
        # 否则"用户关了代理"会被测速流程复活成"代理开着"。
        if not core_was_running and not mounted:
            stop_core()
            _log("核心原本未运行, 测速结束后已关闭")
        _log(f"已保存: {BEST_FILE} / {RESULT_FILE} / {SITE_TAGS_FILE}")
        return {"ok": True, "summary": {"best": best["name"], "total": len(names),
                                        "google_ok": ok_g, "github_ok": ok_h, "both_ok": ok_both,
                                        "mounted": mounted},
                "error": None}


def main() -> int:
    ap = argparse.ArgumentParser(description="代理线路自动测速并保留最优线路")
    ap.add_argument("--limit", type=int, default=0, help="只测前 N 个节点 (默认全部)")
    ap.add_argument("--workers", type=int, default=16, help="并发数 (默认16)")
    ap.add_argument("--timeout", type=int, default=5000, help="单节点延迟超时 ms (默认5000)")
    ap.add_argument("--top", type=int, default=8, help="下载测速的候选数 (默认8)")
    ap.add_argument("--no-speed", action="store_true", help="只测延迟, 不做下载测速")
    ap.add_argument("--alive-only", action="store_true",
                    help="CI 存活检查模式: 只测双站延迟并提交 alive_nodes.json, 不做下载测速/不选线")
    args = ap.parse_args()

    result = run_test(limit=args.limit, workers=args.workers, timeout_ms=args.timeout,
                      top=args.top, do_speed=not args.no_speed, alive_only=args.alive_only)
    if not result["ok"] and not args.alive_only:
        return 1
    if result["ok"]:
        log(f"系统代理端口: 127.0.0.1:{MIXED_PORT}  (开启: python proxy_on.py)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
