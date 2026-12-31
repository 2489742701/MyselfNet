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
import threading
import time
from pathlib import Path

import requests

from proxy_common import (
    ALIVE_FILE, BEST_FILE, CORE_LOCK, GOOGLE_TEST_URL, GITHUB_TEST_URL, MIXED_PORT,
    PARTIAL_FILE, RESULT_FILE, SITE_TAGS_FILE, SPEEDTEST_PORT, SPEED_TEST_URL, TEST_SITES,
    apply_config, as_delay, check_github_via_proxy, check_google_via_proxy, core_running,
    current_best, current_route, delay_test,
    group_now, load_proxies, load_state, log, mark_mounted, mount_best, mount_route,
    PROBE_FAIL, PROBE_OK, PROBE_TIMEOUT, is_flapping, probe_exit,
    proxy_identity, record_g_history, record_results, save_state, set_group, set_route_state, write_config,
)
from proxy_common import stop_core

try:
    sys.stdout.reconfigure(encoding="utf-8")
except Exception:
    pass


def _atomic_write_json(path: Path, obj) -> None:
    """写 JSON 文件 (原子: 先写独有临时文件再 os.replace)。失败只记日志, 不抛。

    真正的实现在 proxy_common._write_json (唯一一份: 独有 tmp 名 + Windows 上
    "文件正被读" 时 os.replace 的短暂重试) —— 这里不再重复一套相似实现。
    本函数不抛异常: 测速结果写盘失败不该把整轮测速打成异常 (调用方还要继续走)。
    """
    try:
        from proxy_common import _write_json
        _write_json(path, obj)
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
    # ---- 抗抖动补测 -------------------------------------------------------
    # 免费节点池的单次探测(5s 超时)会把"这一瞬间抖了一下"的边界节点误判成
    # 不可达。对**恰好一站通、另一站没通**的节点, 补测失败那一站一次;
    # 只影响这类少数节点, 不会给大面积失败的节点增加额外请求。
    for r in results_list:
        if cancel is not None and cancel.is_set():
            break
        g_ok = _as_delay(r.get("delay_G")) is not None
        h_ok = _as_delay(r.get("delay_H")) is not None
        if g_ok == h_ok:                      # 双通或双败都不补测
            continue
        tag = "H" if g_ok else "G"
        d = _as_delay(delay_test(r["name"], TEST_SITES[tag], timeout_ms))
        if d is None:
            continue
        r["delay_" + tag] = d
        r["ok"] = True
        r["tags"].append(tag)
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


FAST_WORKERS = 128     # GUI 并发上限: 现代带宽下 128 并发把全量测速从 ~5 分钟压到 ~1 分钟
                       # (mihomo 每个 API 调用都是本地 HTTP, CPU/端口开销可承受;
                       #  太高反而让 mihomo 自己排队, 超时误判增多 —— 128 是实测甜点)


def measure_download(name: str, timeout: float = 10.0, max_bytes: int = 2 * 1024 * 1024,
                     max_seconds: float = 6.0, progress=None) -> dict:
    """经 SPEEDTEST 端口对指定节点做下载测速, 返回 {speed_ok, mbps, bytes, seconds}。

    progress(bytes_now, max_bytes): 下载过程中的实时进度回调 (供仪表盘动画),
    每 256KB 回调一次 —— 每个 chunk 都发会淹没 UI 线程。
    """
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
                if progress is not None and total % (256 * 1024) < 65536:
                    progress(total, max_bytes)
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


def min_delay(r: dict) -> int:
    """一行测速结果里能用的最小延迟 (ms); 两站都没测出来 → 10**9 (排最后)。

    唯一口径: GUI 列表 / CLI 列表 / pick_best 排序全都走这一个函数,
    将来改排序口径 (比如加权) 只改这里。
    """
    ds = [_as_delay(r.get("delay_G")), _as_delay(r.get("delay_H"))]
    ds = [x for x in ds if x is not None]
    return min(ds) if ds else 10 ** 9


# 旧名保留 (项目内部既有调用点), 语义与 min_delay 完全一致。
_min_delay = min_delay


def _tags_of(r: dict) -> list:
    """取节点标签 (兼容缺字段的历史结果文件)。

    旧代码直接 r["tags"] 下标 —— 结果文件里只要有一条记录缺 tags
    (早期版本写的、或被手工改过), 整个测速流程就在 pick_best 里抛 KeyError,
    用户看到的是"测速崩了"而不是结果。
    """
    t = r.get("tags")
    return list(t) if isinstance(t, (list, tuple)) else []


# ---------------------------------------------------------------- 选线模式
# 默认「延迟最低」: 延迟测速一结束就能选出来、立刻挂载 → 连接可用;
# 下载速度是挂载之后异步补测的, 默认不拿它选线路。
SELECT_MODES = ("latency", "access", "download")
MODE_LABELS = {"latency": "延迟最低", "access": "访问最快", "download": "下载最快"}
DEFAULT_SELECT_MODE = "latency"


def normalize_select_mode(mode) -> str:
    m = str(mode or "").strip().lower()
    return m if m in SELECT_MODES else DEFAULT_SELECT_MODE


def get_select_mode() -> str:
    """当前选线模式 (存 state.json 的 select_mode, 缺省/非法一律延迟最低)。"""
    try:
        m = str(load_state().get("select_mode") or DEFAULT_SELECT_MODE).strip().lower()
    except Exception:
        m = DEFAULT_SELECT_MODE
    return m if m in SELECT_MODES else DEFAULT_SELECT_MODE


def set_select_mode(mode) -> str:
    m = normalize_select_mode(mode)
    if str(mode or "").strip().lower() not in SELECT_MODES:
        raise ValueError(f"未知的选线模式: {mode!r} (可选 {SELECT_MODES})")
    save_state({"select_mode": m})
    return m


def mode_label(mode: str | None = None) -> str:
    m = normalize_select_mode(mode if mode is not None else get_select_mode())
    return MODE_LABELS[m]


def result_rank_key(r: dict, mode: str | None = None):
    """测速结果排序键 —— pick_best / GUI 列表 / CLI 列表 共用同一口径。

      latency   (默认): 延迟最低 → 双站优先 → 有速度优先
      access            : 访问最快 —— 双站都可用的优先 (能访问的站点最多), 再比延迟
      download          : 下载最快 —— 有速度数据的优先, mbps 高者优先, 再比双站/延迟
    """
    m = normalize_select_mode(mode if mode is not None else get_select_mode())
    both = len(_tags_of(r))
    d = _min_delay(r)
    mbps = r.get("mbps") or 0
    # 抖动节点 (Google 可达性时绿时红) 一律降到候选末尾: 延迟再低也不主动选它
    # (时好时坏触发不了连续失败, 失效表管不到, 只能在这里按历史降权)
    flap = 1 if is_flapping(str(r.get("id") or "")) else 0
    if m == "download":
        return (flap, -(1 if mbps else 0), -mbps, -both, d)
    if m == "access":
        return (flap, -both, d, -(mbps or 0))
    return (flap, d, -both, -mbps)


def pick_best(results: list[dict], mode: str | None = None) -> dict | None:
    """按选线模式选本轮最优 (默认 延迟最低 —— 不再按下载速度选)。

    模式:
      * latency (默认) 延迟最低: 只用延迟就能选出来 → 延迟阶段一完就挂载, 连接立即可用;
      * access 访问最快: 双站都通的优先 (能访问的站点最多), 再比延迟;
      * download 下载最快: mbps 高者优先; 本轮还没测出任何速度数据时退回按延迟选。
    """
    ok = [r for r in results if r.get("ok")]
    if not ok:
        return None
    m = normalize_select_mode(mode if mode is not None else get_select_mode())
    if m == "download" and not any(r.get("mbps") for r in ok):
        m = "latency"
    ok.sort(key=lambda r: result_rank_key(r, m))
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
    data = _read_result_file()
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
    ok, name = mount_route(best["name"], result_at=result_at, result_id=rid)
    if ok:
        _log(f"✓ 已重新挂载最新最优线路: {name[:44]}")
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
                ok2, _ = mount_route(want, start_if_needed=False,
                                     manual=bool(st.get("manual")))
                if ok2:
                    _log(f"核心当前线路 {live[:24]} 与记录的不一致, 已恢复为 {want[:24]}")
                    return True, want
                # 用户选的那条可能已经不在节点列表里了 (节点每天都在换)
                # → 回落到最新最优, 别让界面停在一条已经失效的线路上。
                _log(f"恢复用户线路失败 ({want[:24]}), 改用最新最优")
                ok3, mnt = mount_route(name, start_if_needed=False,
                                       result_at=result_at, result_id=rid)
                if ok3:
                    _log(f"✓ 已挂载最新最优线路: {mnt[:44]}")
                    return True, mnt
        return True, name
    if live == name:
        # 一致: 补写 state, 并标记这一轮已挂载
        mark_mounted(result_at, name, rid)
        return True, name
    _log(f"当前线路与最新最优不一致 ({live[:24] or '无'} → {name[:24]}), 重新挂载最新最优")
    ok, mounted = mount_route(name, start_if_needed=start_if_needed,
                              result_at=result_at, result_id=rid)
    if ok:
        _log(f"✓ 已挂载最新最优线路: {mounted[:44]}")
    else:
        _log(f"!! 挂载最新最优线路失败: {mounted[:44]} (核心未运行或 API 拒绝)")
    return ok, mounted



# ---------------------------------------------------------------- 真实出网复核 / 自动换线
def _default_exit_probe() -> str:
    """当前线路 (7890 → PROXY → BEST) 能否真正出网: 三态 ok / fail / timeout。

    Google 优先; Google 没通再看 GitHub。只要出现过超时又没成功 → timeout
    ("未确定"), 调用方不得据此换线或显示"不可达"。
    """
    return probe_exit()


def rank_candidates(results: list[dict], valid_names: list[str] | None = None,
                    max_try: int = 8, mode: str | None = None) -> list[str]:
    """把最新一轮测速结果里可用的候选按**当前选线模式**排好; 去重, 只保留配置里仍存在的节点。"""
    valid = set(valid_names) if valid_names is not None else None
    okrows = [r for r in results if isinstance(r, dict) and r.get("ok") and r.get("name")]
    m = normalize_select_mode(mode if mode is not None else get_select_mode())
    okrows.sort(key=lambda r: (result_rank_key(r, m), str(r.get("name"))))
    out: list[str] = []
    for r in okrows:
        nm = str(r["name"])
        if valid is not None and nm not in valid:
            continue
        if nm in out:
            continue
        out.append(nm)
        if len(out) >= max_try:
            break
    return out


def verify_exit_failover(max_try: int = 8, log_fn=None, delay: float = 0.2,
                         probe=None, names: list[str] | None = None,
                         rows: list[dict] | None = None) -> dict:
    """当前线路真实出网不通时, 在测速候选里自动换到**确认**能出网的线路。

    三态判定 (probe 返回 ok / fail / timeout):
      * ok      → 不用换, 返回
      * timeout → "未确定": 不换线、不当作不可达 (只记日志) —— 瞬时超时不能拿用户的线路去冒险
      * fail    → 确定不通: 按当前选线模式排好的候选依次 set_group("BEST", 候选) 重探;
                  找到能出网的 → 只写 route (best 仍归测速结果管); 全都明确不通 →
                  把 BEST 复原到原线路; 候选里出现超时 → 结论为"未确定"(不宣称不通)。

    返回 {"verdict": "ok"|"fail"|"timeout", "route": 线路名, "switched": bool, "tried": int}
    启动代理 (GUI on_start) 与测速后复核 (run_test verify_exit=True) 共用这一份逻辑。
    """
    _log = log_fn or log
    _probe = probe or _default_exit_probe
    before = current_route() or load_state().get("route") or load_state().get("best") or ""
    verdict = _probe()
    if verdict == PROBE_OK:
        return {"verdict": PROBE_OK, "route": before, "switched": False, "tried": 0}
    if verdict == PROBE_TIMEOUT:
        _log("出网探测超时 (未确定), 不换线路 —— 这不代表 Google 不可达, 稍后会重新探测")
        return {"verdict": PROBE_TIMEOUT, "route": before, "switched": False, "tried": 0}

    if rows is None:
        data, _b, _rid = read_latest_result()
        rows = data.get("results") or []
    if names is None:
        try:
            names = [p["name"] for p in load_proxies()]
        except Exception:
            names = None
    cands = rank_candidates(rows, names, max_try)
    if not cands:
        _log("!! 真实出网不通, 但没有可用于换线的测速候选")
        return {"verdict": PROBE_FAIL, "route": before, "switched": False, "tried": 0}
    _log(f"当前线路真实出网不通, 在测速候选里自动换线 (最多试 {len(cands)} 条)…")
    saw_timeout = False
    tried = 0
    for nm in cands:
        tried += 1
        if not set_group("BEST", nm):
            continue
        set_group("PROXY", "BEST")
        if delay:
            time.sleep(delay)
        v = _probe()
        if v == PROBE_OK:
            save_state({"route": nm, "manual": False,
                        "route_at": time.strftime("%Y-%m-%d %H:%M:%S")})
            _log(f"✓ 已自动切换到可出网的线路: {nm[:44]}")
            return {"verdict": PROBE_OK, "route": nm, "switched": True, "tried": tried}
        if v == PROBE_TIMEOUT:
            saw_timeout = True
    if before:
        set_group("BEST", before)
        set_group("PROXY", "BEST")
    if saw_timeout:
        _log("候选线路探测超时 (未确定), 已保持原线路 —— 不能确定它们不可用")
        return {"verdict": PROBE_TIMEOUT, "route": before, "switched": False, "tried": tried}
    _log("!! 候选线路均未能通过真实出网检查, 已保持原线路")
    return {"verdict": PROBE_FAIL, "route": before, "switched": False, "tried": tried}


def failover_unreachable(max_try: int = 8, log_fn=None, delay: float = 0.2,
                         probe=None, names: list[str] | None = None,
                         rows: list[dict] | None = None) -> tuple[bool, str]:
    """兼容旧签名: (是否已确认能出网, 线路名)。timeout 未确认 → False。"""
    r = verify_exit_failover(max_try=max_try, log_fn=log_fn, delay=delay, probe=probe,
                             names=names, rows=rows)
    return (r["verdict"] == PROBE_OK), r["route"]


def apply_select_mode(mode, log_fn=None, mount: bool = True) -> dict:
    """切换选线模式: 持久化 + 用**最新一轮测速结果**按新模式重新选优并挂载。

    这是"用户主动切换选线模式才会改线路"的入口 —— 后台下载测速自己不会动线路。
    返回 {"mode", "label", "best", "route", "switched", "error"}。
    """
    _log = log_fn or log
    raw = str(mode or "").strip().lower()
    if raw not in SELECT_MODES:
        return {"mode": get_select_mode(), "label": mode_label(), "best": "",
                "route": current_route(), "switched": False,
                "error": f"未知的选线模式: {mode!r} (可选 {SELECT_MODES})"}
    m = set_select_mode(raw)
    label = MODE_LABELS[m]
    data, _b, rid = read_latest_result()
    rows = data.get("results") or []
    best = pick_best(rows, m)
    if not best:
        _log(f"选线模式: 「{label}」(还没有可用测速结果, 等测速后生效)")
        return {"mode": m, "label": label, "best": "", "route": current_route(),
                "switched": False, "error": None}
    name = str(best["name"])
    dg, dh = _as_delay(best.get("delay_G")), _as_delay(best.get("delay_H"))
    save_state({"best": name, "best_tags": _tags_of(best),
                "best_delay": dg if dg is not None else dh,
                "best_delay_G": dg, "best_delay_H": dh,
                "best_mbps": best.get("mbps", 0), "select_mode": m})
    _log(f"选线模式已切换为「{label}」 → 选出的线路: {name[:44]}")
    switched = False
    if mount and core_running():
        result_at = str(data.get("updated_at") or "")
        ok, got = mount_route(name, result_at=result_at, result_id=rid or "",
                              manual=False)
        if ok:
            switched = current_route() == name
            if switched:
                _log(f"✓ 已按「{label}」切换到: {name[:44]}")
        else:
            _log(f"!! 按「{label}」切换线路失败: {got[:44]} (核心未运行或 API 拒绝)")
    return {"mode": m, "label": label, "best": name,
            "route": name if switched or current_route() == name else current_route(),
            "switched": switched, "error": None}


# ---------------------------------------------------------------- 后台下载测速 (异步, 不影响当前线路)
_speed_lock = threading.Lock()
_speed_thread: threading.Thread | None = None
_speed_cancel: threading.Event | None = None
_speed_current: str = ""
_speed_sink = None          # callable(result_id: str, summary: dict)


def set_speed_sink(cb) -> None:
    """GUI 注入回调: 后台下载测速结束/有结果时通知界面 (在后台线程里调用, 由调用方跨线程)。"""
    global _speed_sink
    _speed_sink = cb


def speed_running() -> bool:
    t = _speed_thread
    return bool(t is not None and t.is_alive())


def speed_current_id() -> str:
    return _speed_current if speed_running() else ""


def wait_speed(timeout: float = 20.0) -> bool:
    """等后台下载测速结束 (测试 / 需要同步结果的场合用)。返回是否已结束。"""
    t = _speed_thread
    if t is not None and t.is_alive() and t is not threading.current_thread():
        t.join(timeout)
    return not (t is not None and t.is_alive())


def cancel_speed(wait: bool = True, timeout: float = 5.0) -> None:
    """叫停后台下载测速 (新一轮测速开始 / 关闭窗口 / 取消时用)。"""
    ev = _speed_cancel
    if ev is not None:
        ev.set()
    t = _speed_thread
    if wait and t is not None and t is not threading.current_thread():
        t.join(timeout)


def _current_result_id() -> str:
    data = _read_result_file()
    return str(data.get("result_id") or data.get("updated_at") or "") if data else ""


def _read_result_file() -> dict | None:
    """读最新一轮测速结果; 文件缺失/损坏返回 None (调用方自己决定怎么兜底)。"""
    try:
        return json.loads(RESULT_FILE.read_text(encoding="utf-8"))
    except Exception:
        return None


def run_speed_phase(result_id: str | None = None, top: int = 8, cancel=None,
                    log_fn=None, progress=None) -> dict:
    """对**最新一轮**测速结果做下载速度实测 —— 只写速度字段, 不碰线路/BEST/PROXY。

    * 只在延迟测速 + 挂载都完成之后跑 (run_test 里 spawn 成一个后台线程): 不阻塞连接可用;
    * 每测一个节点前都确认"这一轮结果仍然是最新" —— 新一轮测速已开始就立刻收手,
      绝不让旧任务把新结果/新线路覆盖掉;
    * SPEEDTEST 组用完复原 (finally) —— 不影响 7890 的实际线路 (PROXY → BEST)。
    progress(i, total, name, mbps): 每测完一个节点回调 (i/total + 实时单节点速度,
    measure_download 的字节进度也在其中通过 mbps=负数? 不 —— 单独用 speedprog 事件)。
    返回 {"ok", "measured", "fastest", "fastest_mbps", "stale", "error", "result_id"}
    """
    _log = log_fn or log
    data = _read_result_file()
    if not data:
        return {"ok": False, "measured": 0, "error": "没有测速结果"}
    rid = str(data.get("result_id") or data.get("updated_at") or "")
    if result_id and rid != str(result_id):
        return {"ok": False, "measured": 0, "stale": True,
                "error": "新一轮测速已开始, 放弃本轮下载测速"}
    rows = data.get("results") or []
    cands = pick_speed_candidates(rows, top)
    if not cands:
        return {"ok": False, "measured": 0, "error": "没有可测速的候选节点"}
    st = load_state()
    restore = str(st.get("route") or current_route() or "")
    measured = 0
    stale = False
    try:
        for i, r in enumerate(cands):
            if cancel is not None and cancel.is_set():
                _log("!! 后台下载测速已取消, 已测到的速度保留")
                break
            if _current_result_id() != rid:
                stale = True
                _log("!! 新一轮测速已到, 本轮后台下载测速放弃 (不覆盖新结果)")
                break
            with CORE_LOCK:
                if (cancel is not None and cancel.is_set()) or _current_result_id() != rid:
                    if _current_result_id() != rid:
                        stale = True
                    break
                sp = measure_download(r["name"], progress=lambda b, m, _n=r["name"]:
                                      (progress or (lambda *a: None))(b, m, _n))
            # 只写速度字段, **不要覆盖 ok** (延迟测通就是 ok=True; 下载失败不代表节点不通)
            r["mbps"] = sp.get("mbps", 0.0)
            r["speed_ok"] = bool(sp.get("speed_ok"))
            r["speed_error"] = sp.get("error")
            r["speed_bytes"] = sp.get("bytes", 0)
            measured += 1
            if progress is not None:
                progress(-1, len(cands), r["name"])   # -1 = 该节点测完
            _log(f"  [后台测速] ({measured}/{len(cands)}) "
                 f"{'✓' if sp.get('speed_ok') else '✗'} {r['name'][:36]:<38} "
                 f"速度 {sp.get('mbps', 0)} Mbps"
                 + (f"  ({sp.get('error')})" if sp.get("error") else ""))
    finally:
        # 测速组用完要复原 —— 否则 SPEEDTEST 组会停在最后一个测过的节点上。
        if restore:
            with CORE_LOCK:
                try:
                    if not set_group("SPEEDTEST", restore):
                        _log(f"!! 测速组复原失败 (SPEEDTEST → {restore[:36]})")
                except Exception:
                    pass

    if stale:
        return {"ok": False, "measured": measured, "stale": True,
                "error": "新一轮测速已开始, 本轮下载测速结果未写入"}
    # 写回前再确认一次: 只有结果文件里**仍是这一轮**才合并写回
    fresh = _read_result_file()
    if not fresh or str(fresh.get("result_id") or fresh.get("updated_at") or "") != rid:
        return {"ok": False, "measured": measured, "stale": True,
                "error": "新一轮测速已开始, 本轮下载测速结果未写入"}
    by_key = {(str(r.get("id") or ""), str(r.get("name") or "")): r
              for r in (fresh.get("results") or [])}
    for r in rows:
        tgt = by_key.get((str(r.get("id") or ""), str(r.get("name") or "")))
        if tgt is None:
            continue
        for k in ("mbps", "speed_ok", "speed_error", "speed_bytes"):
            tgt[k] = r.get(k)
    fresh["speed_updated_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
    _atomic_write_json(RESULT_FILE, fresh)
    # state: 只有"本轮仍是最新"才更新 best_mbps; 绝不写 route/best
    try:
        st2 = load_state()
        if str(st2.get("result_id") or "") == rid:
            best_name = str(st2.get("best") or "")
            bm = 0
            for r in fresh.get("results") or []:
                if str(r.get("name") or "") == best_name:
                    bm = r.get("mbps") or 0
                    break
            save_state({"best_mbps": bm, "speed_at": fresh["speed_updated_at"]})
    except Exception:
        pass
    fastest_name, fastest_mbps = "", 0.0
    for r in rows:
        m = r.get("mbps") or 0
        if m > fastest_mbps:
            fastest_name, fastest_mbps = r.get("name", ""), m
    return {"ok": True, "measured": measured, "result_id": rid,
            "fastest": fastest_name, "fastest_mbps": fastest_mbps, "stale": False,
            "error": None}


def spawn_speed_phase(result_id: str | None = None, top: int = 8, log_fn=None,
                      progress=None) -> bool:
    """在后台线程给最新一轮结果测下载速度 (只填速度字段, 不动当前线路)。

    单飞: 同一时间只跑一个后台测速线程; 同一轮已在测 → 返回 False;
    新一轮结果已到 → 先让旧的收尾 (它自己也会因 result_id 不匹配而丢弃结果)。
    progress(bytes, max_bytes, name): 实时进度回调 (在后台线程里被调, 调用方自己跨线程)。
    """
    global _speed_thread, _speed_cancel, _speed_current
    rid = str(result_id or _current_result_id() or "")
    if not rid:
        return False
    with _speed_lock:
        old = _speed_thread
        if old is not None and old.is_alive():
            if _speed_current == rid:
                return False
            if _speed_cancel is not None:
                _speed_cancel.set()
            old.join(3.0)
        ev = threading.Event()
        _speed_cancel = ev
        _speed_current = rid

        def _run():
            global _speed_thread
            summary = {}
            try:
                summary = run_speed_phase(rid, top=top, cancel=ev, log_fn=log_fn,
                                          progress=progress)
            except Exception as e:
                summary = {"ok": False, "error": f"{type(e).__name__}: {e}"}
            finally:
                with _speed_lock:
                    if _speed_thread is threading.current_thread():
                        _speed_thread = None
                cb = _speed_sink
                if cb is not None:
                    try:
                        cb(rid, summary)
                    except Exception:
                        pass

        t = threading.Thread(target=_run, daemon=True, name="speed-phase")
        _speed_thread = t
        t.start()
        return True


def _run_test_all_dead(ctx: dict, results: list[dict]) -> dict:
    """run_test 全部节点不可用路径: 不覆盖历史好结果, 按需归还核心。"""
    _log = ctx["log"]
    names = ctx["names"]
    alive_only = ctx["alive_only"]
    _log("!! 所有节点均不可用 (可能本机网络受限或节点已失效)")
    if alive_only:
        alive = {"updated_at": time.strftime("%Y-%m-%d %H:%M:%S"), "runner": "github-actions",
                 "total": len(names), "google_ok": 0, "github_ok": 0, "both_ok": 0, "alive": []}
        _atomic_write_json(ALIVE_FILE, alive)
        if not ctx["core_was_running"]:
            stop_core()
        return {"ok": False, "summary": alive, "error": "所有节点均不可用"}
    # 全部不可用时 **不要覆盖** 之前的好结果 (否则一次网络抖动就把历史清空,
    # 界面会变成"暂无可用节点", 也不知道上次选中的哪条线路)
    try:
        old = _read_result_file() or {}
        old_ok = sum(1 for r in old.get("results", []) if r.get("ok"))
    except Exception:
        old_ok = 0
    if old_ok <= 0:
        _atomic_write_json(RESULT_FILE, {"updated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
                                         "total": len(names), "ok": 0, "results": results})
    else:
        _log(f"(保留上次测速结果: 原有 {old_ok} 个可用节点)")
    if not ctx["core_was_running"]:
        stop_core()
    return {"ok": False, "summary": {"total": len(names)}, "error": "所有节点均不可用"}


def _run_test_on_cancel(ctx: dict, rid: str, results: list[dict]) -> dict:
    """run_test 取消路径: 存断点缓存 + 归还拉起的核心, 不动线路与历史结果。"""
    _log = ctx["log"]
    _log("!! 已取消: 本轮结果不写入, 保留原有线路与测速结果")
    # 断点缓存: 把已测过的节点结果存下来 (同一个 rid), 下次测速自动续上 ——
    # 用户中途关掉/取消后不用从 0% 重新测。缓存不写失效表/历史结果, 无副作用。
    tested = [r for r in results if r.get("tested")]
    if tested:
        _atomic_write_json(PARTIAL_FILE, {
            "result_id": rid, "updated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
            "total": len(ctx["names"]), "tested": len(tested), "results": tested})
        _log(f"(已缓存 {len(tested)} 个节点的测速进度, 下次测速将从这里继续)")
    if not ctx["core_was_running"]:
        # 是我们把核心拉起来的 → 收回去, 别让"已取消"留下一个
        # 明明没在用的代理核心在后台跑着。
        stop_core()
    return {"ok": False, "summary": {}, "error": "已取消", "cancelled": True}


def _run_test_prepare(ctx: dict) -> dict | None:
    """run_test 阶段0: 加载节点 → 写配置 → 起核心。

    调用方 (run_test) 已持有 CORE_LOCK。返回 None 表示流程应直接结束
    (early 返回值在 ctx["early"]), 否则把 proxies/names/idents/
    core_was_running 塞回 ctx。
    """
    _log = ctx["log"]
    proxies = load_proxies()
    if not proxies:
        ctx["early"] = {"ok": False, "summary": {}, "error": "没有可用节点, 先运行 python fetch_nodes.py"}
        return None
    names = [p["name"] for p in proxies]
    if ctx["limit"] > 0:
        names = names[:ctx["limit"]]
    _log(f"节点总数 {len(proxies)}, 本次测试 {len(names)} × 2 站点 (Google / GitHub)")

    # 写配置前先读一次最新 state, 避免用旧快照把 secret 抹掉。
    # BEST 组成员用**实际生效的线路** (route), 不用 state["best"]:
    # 用户手动换过线路时, 用 best 写配置会让核心默认切回 best,
    # 测速过程中用户的线路被静默顶掉。
    state = load_state()
    cur_best = state.get("route") or state.get("best")
    write_config(proxies, cur_best if cur_best in [p["name"] for p in proxies] else None)
    cancel = ctx["cancel"]
    if cancel is not None and cancel.is_set():
        ctx["early"] = {"ok": False, "summary": {}, "error": "已取消"}
        return None
    # 用 apply_config 而不是 start_core: 核心已在跑时, start_core 直接返回 True
    # 而不重载配置 —— 新节点根本没进核心配置, delay_test 全部 404,
    # 结果就是"所有节点都失效"被误记进失效表。
    core_was_running = core_running()
    if not apply_config():
        ctx["early"] = {"ok": False, "summary": {}, "error": "核心启动失败"}
        return None
    ctx.update(proxies=proxies, names=names, core_was_running=core_was_running,
               idents={p["name"]: proxy_identity(p) for p in proxies})
    return ctx


def run_test(limit: int = 0, workers: int = FAST_WORKERS, timeout_ms: int = 5000,
             top: int = 8, do_speed: bool = True, alive_only: bool = False,
             progress=None, cancel=None, log_fn=None, mount: bool = True,
             verify_exit: bool = False, async_speed: bool = True,
             select_mode: str | None = None, speed_progress=None) -> dict:
    """一次完整的测速流程, 可从 GUI 调 (线程内)。

    顺序 (新策略): 延迟测速 → 按选线模式选最优 (默认「延迟最低」) → 立刻挂载 →
    真实出网复核 (三态) → 下载测速放到**后台线程** (只记录速度, 不阻塞连接/UI,
    也不影响当前线路)。async_speed=False 时在该线程里同步做下载测速 (CLI/测试用)。

    progress(done, total, alive) 阶段回调; log_fn(str) 替代内置 log;
    speed_progress(bytes, max_bytes, name) 下载测速实时进度 (异步模式下传给后台线程)。
    mount=True (默认) 表示测完立刻把**本轮**的最优线路挂载到 BEST/PROXY 组 ——
    新一轮结果永远顶替上一轮, 不用管上一轮挂的是哪条。
    verify_exit=True (手动测速时用): 挂载后复核 7890 真实出网 (三态: ok/fail/timeout);
    只有**确定不通**才在本轮候选里自动换线, 超时视为未确定 (不换线)。
    返回 {"ok": bool, "summary": dict, "error": str|None}。

    整个流程持有 CORE_LOCK —— 手动测速和定时测速并发时会互相覆盖
    config.yaml / BEST 组 / SPEEDTEST 组, 测出对方的节点速度。
    """
    _log = log_fn or log
    # 新一轮开始: 先把上一轮还在后台跑的下载测速叫停 (它自己也会因 result_id
    # 不匹配而丢弃结果 —— 双保险, 不让旧任务盖掉新结果/新线路)。
    cancel_speed(wait=True, timeout=3.0)

    # 本轮标识要**在测速前**生成: 中途取消时按它把已测部分存进 PARTIAL_FILE,
    # 下次用同一个 rid 续测 (测速结束写入正式结果后, PARTIAL_FILE 就删了)。
    rid = f"{time.time():.6f}"

    with CORE_LOCK:
        ctx = {"limit": limit, "cancel": cancel, "log": _log,
               "select_mode": select_mode, "mount": mount, "verify_exit": verify_exit,
               "do_speed": do_speed, "alive_only": alive_only, "top": top,
               "async_speed": async_speed, "speed_progress": speed_progress}
        if _run_test_prepare(ctx) is None:
            return ctx["early"]
        proxies = ctx["proxies"]; names = ctx["names"]
        core_was_running = ctx["core_was_running"]; idents = ctx["idents"]

        t0 = time.time()
        _log("== 阶段1: Google / GitHub 双站点延迟测试 ==")

        # ---- 断点续测: 上一轮被取消时, 已测过的节点结果还在 PARTIAL_FILE 里。
        # 直接把它们的延迟结果带进来, 只测没测过的 —— 用户中途关掉再打开,
        # 不用从 0% 重新开始 (结果文件本身不能当缓存: 只有取消时才写它)。
        cached: dict[str, dict] = {}
        try:
            partial = json.loads(PARTIAL_FILE.read_text(encoding="utf-8"))
            if str(partial.get("result_id") or "") == rid and not cancel.is_set():
                cached = {str(r.get("name") or ""): r
                          for r in (partial.get("results") or []) if r.get("tested")}
                if cached:
                    _log(f"发现上次未完成的测速缓存: {len(cached)} 个节点已测过, 本次跳过它们")
        except Exception:
            cached = {}
        todo = [n for n in names if n not in cached]
        if cancel is not None and cancel.is_set():
            todo = list(names)          # 这次本来就是取消语义, 缓存没意义
            cached = {}
        if cached and not todo:
            _log("全部节点都有缓存, 直接沿用上次结果")
        results = test_delay_batch(todo, workers, timeout_ms, progress=progress, cancel=cancel,
                                   identities=idents)
        # 把缓存结果并进来 (只并没被本轮覆盖的 —— 名字相同的本轮结果优先)
        for n, cr in cached.items():
            if n not in todo and n not in {r["name"] for r in results}:
                cr = dict(cr)
                cr["cached"] = True
                results.append(cr)
        results.sort(key=lambda r: names.index(r["name"]) if r["name"] in names else 10 ** 9)
        ok_g = sum(1 for r in results if _as_delay(r.get("delay_G")) is not None)
        ok_h = sum(1 for r in results if _as_delay(r.get("delay_H")) is not None)
        ok_both = sum(1 for r in results if len(_tags_of(r)) == 2)
        _log(f"延迟测试完成: Google 可用 {ok_g}  GitHub 可用 {ok_h}  双站可用 {ok_both}  "
             f"总计 {len(names)}  用时 {time.time() - t0:.0f}s")

        # 取消: 到此为止就停手 —— 不更新失效表、不覆盖历史结果、不动线路。
        # 否则用户看到"已取消", 实际线路已经被切了、历史结果也毁了。
        if cancel is not None and cancel.is_set():
            return _run_test_on_cancel(ctx, rid, results)

        # 更新失效表: 测通即恢复; 只有连续失败达到阈值才拉黑 (好节点不会被误删)
        try:
            st_dead = record_results(results)
            if st_dead.get("skipped"):
                _log("本轮一个节点都没测通, 判定为本机网络问题, 失效表保持不变")
            elif st_dead["newly_dead"] or st_dead["recovered"] or st_dead.get("newly_banned"):
                _log(f"节点处置: 停用 {st_dead['newly_dead']} 个, 直接删除 "
                     f"{st_dead.get('newly_banned', 0)} 个 (两次机会已给), "
                     f"恢复 {st_dead['recovered']} 个, 当前停用 {st_dead['total']} 个")
        except Exception as e:
            _log(f"更新失效表失败: {e}")

        # 抖动历史: 时绿时红的节点记进 g_history.json, 之后选线排序自动避开
        try:
            n_flap = record_g_history(results)
            if n_flap:
                _log(f"抖动观察: 当前 {n_flap} 个节点 Google 可达性反复横跳, 已降级为不主动选用")
        except Exception as e:
            _log(f"记录抖动历史失败: {e}")

        if not any(r["ok"] for r in results):
            return _run_test_all_dead(ctx, results)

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

        # 选线 + 挂载 + 结果落盘 + 出网复核 + 下载测速 + 归还核心: _run_test_finish
        finish = _run_test_finish(ctx, rid, results, ok_g, ok_h, ok_both)
        if isinstance(finish, dict) and finish.get("early"):
            return finish["early"]
        return finish


def _run_test_pick(ctx: dict, results: list[dict]) -> dict | None:
    """按选线模式选最优; 选不出时把 early 返回值放进 ctx 并返回 None。"""
    _log = ctx["log"]
    mode = normalize_select_mode(ctx["select_mode"] if ctx["select_mode"] is not None
                                 else get_select_mode())
    best = pick_best(results, mode)
    if not best:
        ctx["early"] = {"ok": False, "summary": {}, "error": "未选出可用线路"}
        return None
    _log(f"== 最优线路(按「{MODE_LABELS[mode]}」): {best['name']}  "
         f"标签 {'/'.join(_tags_of(best))}  "
         f"G {best['delay_G'] or '-'}ms  H {best['delay_H'] or '-'}ms ==")
    ctx["mode"] = mode
    return best


def _run_test_mount_best(ctx: dict, best: dict, now: str, rid: str) -> bool:
    """把本轮最优挂载到 BEST/PROXY; 返回是否挂上。

    切到最优线路: mount_route 内部保证核心在跑; 失败要如实报错, 不能静默吞掉。
    mark_mounted 也由 mount_route 完成 —— **只在真的挂上时才标记**:
    mount=False (定时测速时核心没跑) 不能标记, 否则这一轮结果永远
    不会再被挂载, 用户启动后拿到的还是旧线路。
    """
    _log = ctx["log"]
    if not ctx["mount"]:
        _log("(本次不切换线路, 只记录结果)")
        return False
    ok_mnt, mnt_name = mount_route(best["name"], result_at=now, result_id=rid)
    if ok_mnt:
        _log(f"✓ 已切换到最优线路: {mnt_name[:44]}")
    else:
        _log(f"!! 切换最优线路失败: {mnt_name[:44]} (核心未运行或 API 拒绝)")
    return ok_mnt


def _run_test_save_results(ctx: dict, rid: str, results: list[dict], best: dict,
                           ok_g: int, ok_h: int, ok_both: int, mounted: bool) -> None:
    """落盘三件套: state (best_* 字段) / RESULT_FILE / BEST_FILE, 并清断点缓存。"""
    names = ctx["names"]
    now = ctx["now"]
    mode = ctx["mode"]
    # 只写自己关心的字段 (save_state 是合并语义) —— 传整份快照会把
    # 读到那一刻的旧值一起写回, 覆盖掉别的线程刚写的字段 (如 auto_last_fetch_day)。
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
        # 选线模式 + 本轮结果标识 (后台下载测速靠 result_id 判断"本轮还是不是最新")
        "select_mode": mode,
        "result_id": rid,
        # 记下本轮测速时间: 调度器靠它判断"要不要再测", 不记的话启动后 30 秒
        # 就会把刚做过的测速再来一遍。
        "auto_last_test": time.time(),
    })
    _atomic_write_json(RESULT_FILE, {
        "updated_at": now, "result_id": rid, "total": len(names),
        "google_ok": ok_g, "github_ok": ok_h, "both_ok": ok_both, "best": best,
        "select_mode": mode, "results": results,
    })
    # 正式结果落盘 → 断点缓存使命完成, 删掉 (别让过期的缓存误导下一轮)
    try:
        PARTIAL_FILE.unlink(missing_ok=True)
    except Exception:
        pass
    _atomic_write_json(BEST_FILE, {
        "name": best["name"], "tags": _tags_of(best),
        "delay_ms_G": best["delay_G"], "delay_ms_H": best["delay_H"],
        "mbps": best.get("mbps", 0), "updated_at": now,
    })
    # (mark_mounted 已由 mount_route 在挂载时完成; 这里只处理挂载失败的清标记)
    if not mounted and ctx["mount"]:
        # 挂载失败了: 清掉旧标记, 让启动流程 / 下次「重新测速」再试一次
        save_state({"mounted_best_at": "", "mounted_result_id": ""})


def _run_test_verify_exit(ctx: dict, best: dict, now: str, rid: str) -> tuple[str | None, str]:
    """真实出网复核 (三态 ok / fail / timeout); 返回 (verdict, 实际生效线路名)。

    上面测出的"最优"只是 API 延迟口径; 7890 实际出网是否通要单独探。
    **只有确定不通才换线**, 超时视为"未确定"。换线后"这一轮结果已挂载"
    仍成立 (route 已对齐可出网候选); mounted_result_id 保持为 rid。
    """
    _log = ctx["log"]
    route_name = best["name"]
    if not (ctx["mounted"] and ctx["verify_exit"]):
        return None, route_name
    try:
        r_exit = verify_exit_failover(log_fn=_log, delay=0.2, names=None)
        verdict = r_exit["verdict"]
        if verdict == PROBE_TIMEOUT:
            _log("出网探测超时 (未确定): 不能判定为不可达, 保持当前线路")
        elif verdict == PROBE_OK and r_exit.get("switched"):
            route_name = r_exit["route"]
            _log(f"真实出网复核: 测速最优 {best['name'][:32]} 不可达, "
                 f"已换到 {route_name[:32]}")
            mark_mounted(now, route_name, rid, manual=False)
        elif verdict == PROBE_FAIL:
            _log("!! 测速选出的最优线路真实出网不通, 候选线路也没能出网")
        return verdict, route_name
    except Exception as e:
        _log(f"!! 真实出网复核失败: {type(e).__name__}: {e}")
        return None, route_name


def _run_test_speed(ctx: dict, rid: str) -> tuple[bool, dict | None]:
    """阶段3 下载测速; 返回 (speed_pending, speed_info)。

    异步 (默认): 后台线程, 不阻塞返回 / UI / 连接; 只写速度字段, 不影响线路。
    """
    _log = ctx["log"]
    if not (ctx["do_speed"] and not ctx["alive_only"]
            and (ctx["core_was_running"] or ctx["mounted"])):
        return False, None
    if ctx["async_speed"]:
        pending = spawn_speed_phase(rid, top=ctx["top"], log_fn=_log,
                                    progress=ctx["speed_progress"])
        if pending:
            _log("== 阶段3: 下载速度测速已在后台开始 "
                 "(不阻塞连接/界面, 不影响当前线路; 结果只用于展示与「下载最快」模式) ==")
        return pending, None
    _log(f"== 阶段3: 下载速度实测 (前 {ctx['top']} 个候选) ==")
    info = run_speed_phase(rid, top=ctx["top"], cancel=ctx["cancel"], log_fn=_log,
                           progress=ctx["speed_progress"])
    if info.get("ok"):
        _log(f"下载测速完成: 最快 {str(info.get('fastest', ''))[:36]} "
             f"{info.get('fastest_mbps', 0)} Mbps")
    elif info.get("error"):
        _log(f"下载测速: {info.get('error')}")
    return False, info


def _run_test_finish(ctx: dict, rid: str, results: list[dict],
                     ok_g: int, ok_h: int, ok_both: int) -> dict:
    """run_test 后半段: 选线 → 挂载 → 落盘 → 出网复核 → 下载测速 → 收尾。"""
    _log = ctx["log"]
    best = _run_test_pick(ctx, results)
    if best is None:
        return {"early": ctx["early"]}
    now = ctx["now"] = time.strftime("%Y-%m-%d %H:%M:%S")
    # 本轮结果的唯一标识 (rid 由 run_test 在测速前生成后传入): 同一秒内跑两轮
    # 测速时 updated_at 字符串相同, 只有它能区分"哪一轮" → 决定要不要重新挂载。
    ctx["mounted"] = _run_test_mount_best(ctx, best, now, rid)

    _run_test_save_results(ctx, rid, results, best, ok_g, ok_h, ok_both, ctx["mounted"])
    exit_verdict, route_name = _run_test_verify_exit(ctx, best, now, rid)
    exit_ok = None if exit_verdict is None else (exit_verdict == PROBE_OK)
    speed_pending, speed_info = _run_test_speed(ctx, rid)

    # mount=False (定时测速, 核心没跑): **不能停核心** —— 用户可能正在用。
    # 但如果核心本来就没在跑, 而我们为了测速把它拉起来了, 就该收回去:
    # 否则"用户关了代理"会被测速流程复活成"代理开着"。
    if not ctx["core_was_running"] and not ctx["mounted"]:
        stop_core()
        _log("核心原本未运行, 测速结束后已关闭")
    _log(f"已保存: {BEST_FILE} / {RESULT_FILE} / {SITE_TAGS_FILE}")
    names = ctx["names"]
    return {"ok": True, "summary": {"best": best["name"], "total": len(names),
                                    "google_ok": ok_g, "github_ok": ok_h, "both_ok": ok_both,
                                    "mounted": ctx["mounted"], "route": route_name,
                                    "exit_ok": exit_ok, "exit_verdict": exit_verdict,
                                    "select_mode": ctx["mode"], "result_id": rid,
                                    "speed_pending": speed_pending,
                                    "speed": speed_info},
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
