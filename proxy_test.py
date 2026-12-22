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
    BEST_FILE, GOOGLE_TEST_URL, GITHUB_TEST_URL, MIXED_PORT, RESULT_FILE,
    SITE_TAGS_FILE, SPEEDTEST_PORT, SPEED_TEST_URL, TEST_SITES,
    delay_test, load_proxies, load_state, log, mark_dead, proxy_identity,
    save_state, set_group, start_core, stop_core, write_config,
)

try:
    sys.stdout.reconfigure(encoding="utf-8")
except Exception:
    pass


def test_delay_batch(names: list[str], workers: int, timeout_ms: int,
                     progress=None, cancel=None,
                     identities: dict[str, str] | None = None) -> list[dict]:
    """并发测双站点延迟, 返回 [{name, id, delay_G, delay_H, ok, tags}]。

    progress(done_jobs, total_jobs, alive) 用于无阻塞 UI 回调; cancel 是 threading.Event。
    identities: 名称 → 节点稳定身份 (跨抓取批次不变), 用于按身份匹配结果。
    """
    identities = identities or {}
    results: dict[str, dict] = {n: {"name": n, "id": identities.get(n, ""),
                                    "delay_G": None, "delay_H": None,
                                    "ok": False, "tags": []} for n in names}
    jobs = [(n, tag) for n in names for tag in TEST_SITES]
    total = len(jobs)
    t0 = time.time()
    done = 0

    def one(job):
        name, tag = job
        if cancel is not None and cancel.is_set():
            return name, tag, None
        return name, tag, delay_test(name, TEST_SITES[tag], timeout_ms)

    with cf.ThreadPoolExecutor(max_workers=workers) as ex:
        for name, tag, d in ex.map(one, jobs):
            r = results[name]
            if tag == "G":
                r["delay_G"] = d
            else:
                r["delay_H"] = d
            if d is not None:
                r["ok"] = True
                r["tags"].append(tag)
            done += 1
            if progress:
                alive = sum(1 for x in results.values() if x["ok"])
                progress(done, total, alive)
            elif done % 200 == 0 or done == total:
                ok = sum(1 for r in results.values() if r["ok"])
                log(f"  进度 {done}/{total}  可用 {ok}  用时 {time.time() - t0:.0f}s")
    results_list = list(results.values())
    for r in results_list:
        r["tags"] = sorted(set(r["tags"]), reverse=True)  # G,H → ["G","H"]
    # 排序: 双站可用优先, 再按双站最优延迟
    def key(r):
        if r["delay_G"] and r["delay_H"]:
            return (0, min(r["delay_G"], r["delay_H"]))
        if r["delay_G"]:
            return (1, r["delay_G"])
        if r["delay_H"]:
            return (2, r["delay_H"])
        return (3, 10**9)
    results_list.sort(key=key)
    return results_list


def measure_download(name: str, timeout: float = 10.0, max_bytes: int = 2 * 1024 * 1024,
                     max_seconds: float = 6.0) -> dict:
    """经 SPEEDTEST 端口对指定节点做下载测速, 返回 {ok, mbps, bytes, seconds}。"""
    if not set_group("SPEEDTEST", name):
        return {"ok": False, "mbps": 0.0, "bytes": 0, "seconds": 0.0, "error": "切换节点失败"}
    proxies = {"http": f"http://127.0.0.1:{SPEEDTEST_PORT}", "https": f"http://127.0.0.1:{SPEEDTEST_PORT}"}
    t0 = time.time()
    total = 0
    try:
        with requests.get(SPEED_TEST_URL, stream=True, timeout=timeout, proxies=proxies) as r:
            if r.status_code != 200:
                return {"ok": False, "mbps": 0.0, "bytes": 0, "seconds": 0.0,
                        "error": f"HTTP {r.status_code}"}
            for chunk in r.iter_content(65536):
                total += len(chunk)
                if total >= max_bytes or time.time() - t0 >= max_seconds:
                    break
    except Exception as e:
        return {"ok": False, "mbps": 0.0, "bytes": total, "seconds": time.time() - t0,
                "error": f"{type(e).__name__}: {str(e)[:60]}"}
    secs = max(time.time() - t0, 0.001)
    if total < 64 * 1024:  # 读到的数据太少, 视为失败
        return {"ok": False, "mbps": 0.0, "bytes": total, "seconds": secs, "error": "数据量不足"}
    return {"ok": True, "mbps": round(total * 8 / secs / 1e6, 3), "bytes": total,
            "seconds": round(secs, 2)}


def pick_best(results: list[dict]) -> dict | None:
    """双站可用 > 单站; 同级内有速度数据时速度优先, 否则按延迟。"""
    ok = [r for r in results if r["ok"]]
    if not ok:
        return None
    has_speed = any(r.get("mbps") for r in ok)
    if has_speed:
        ok = [r for r in ok if r.get("mbps")] or ok
        ok.sort(key=lambda r: (len(r["tags"]), -(r.get("mbps") or 0),
                               min(x for x in (r["delay_G"], r["delay_H"]) if x)))
    else:
        ok.sort(key=lambda r: (len(r["tags"]),
                               min(x for x in (r["delay_G"], r["delay_H"]) if x)))
    return ok[0]


def run_test(limit: int = 0, workers: int = 16, timeout_ms: int = 5000,
             top: int = 8, do_speed: bool = True, alive_only: bool = False,
             progress=None, cancel=None, log_fn=None) -> dict:
    """一次完整的测速流程, 可从 GUI 调 (线程内)。

    progress(done, total, alive) 阶段回调; log_fn(str) 替代内置 log。
    返回 {"ok": bool, "summary": dict, "error": str|None}。
    """
    global log
    if log_fn:
        log = log_fn
    proxies = load_proxies()
    if not proxies:
        return {"ok": False, "summary": {}, "error": "没有可用节点, 先运行 python fetch_nodes.py"}
    names = [p["name"] for p in proxies]
    if limit > 0:
        names = names[:limit]
    log(f"节点总数 {len(proxies)}, 本次测试 {len(names)} × 2 站点 (Google / GitHub)")

    state = load_state()
    write_config(proxies, state.get("best") if state.get("best") in [p["name"] for p in proxies] else None)
    if cancel is not None and cancel.is_set():
        return {"ok": False, "summary": {}, "error": "已取消"}
    if not start_core():
        return {"ok": False, "summary": {}, "error": "核心启动失败"}

    t0 = time.time()
    log("== 阶段1: Google / GitHub 双站点延迟测试 ==")
    idents = {p["name"]: proxy_identity(p) for p in proxies}
    results = test_delay_batch(names, workers, timeout_ms, progress=progress, cancel=cancel,
                               identities=idents)
    ok_g = sum(1 for r in results if r["delay_G"])
    ok_h = sum(1 for r in results if r["delay_H"])
    ok_both = sum(1 for r in results if len(r["tags"]) == 2)
    log(f"延迟测试完成: Google 可用 {ok_g}  GitHub 可用 {ok_h}  双站可用 {ok_both}  "
        f"总计 {len(names)}  用时 {time.time() - t0:.0f}s")
    # 更新失效表: 测通即恢复; 只有连续失败达到阈值才拉黑 (好节点不会被误删)
    try:
        from proxy_common import record_results
        st_dead = record_results(results)
        if st_dead["newly_dead"] or st_dead["recovered"]:
            log(f"失效表更新: 新增拉黑 {st_dead['newly_dead']} 个, 恢复 {st_dead['recovered']} 个, "
                f"当前拉黑 {st_dead['total']} 个")
    except Exception as e:
        log(f"更新失效表失败: {e}")
    if not any(r["ok"] for r in results):
        log("!! 所有节点均不可用 (可能本机网络受限或节点已失效)")
        if alive_only:
            alive = {"updated_at": time.strftime("%Y-%m-%d %H:%M:%S"), "runner": "github-actions",
                     "total": len(names), "google_ok": 0, "github_ok": 0, "both_ok": 0, "alive": []}
            Path("output/alive_nodes.json").write_text(
                json.dumps(alive, ensure_ascii=False, indent=1), encoding="utf-8")
            stop_core()
            return {"ok": False, "summary": alive, "error": "所有节点均不可用"}
        RESULT_FILE.write_text(json.dumps({"updated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
                                           "total": len(names), "ok": 0, "results": results},
                                          ensure_ascii=False, indent=2), encoding="utf-8")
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
    SITE_TAGS_FILE.write_text(json.dumps(tags_summary, ensure_ascii=False, indent=1), encoding="utf-8")
    log(f"站点标签已保存: {SITE_TAGS_FILE}")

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
        Path("output/alive_nodes.json").write_text(
            json.dumps(alive, ensure_ascii=False, indent=1), encoding="utf-8")
        log(f"存活节点表已输出: output/alive_nodes.json ({len(alive['alive'])} 个)")
        stop_core()
        return {"ok": True, "summary": alive, "error": None}

    top_rows = [r for r in results if r["ok"]][:top]
    if do_speed:
        log(f"== 阶段2: 下载速度实测 (前 {len(top_rows)} 个) ==")
        for i, r in enumerate(top_rows):
            if cancel is not None and cancel.is_set():
                break
            sp = measure_download(r["name"])
            r.update(sp)
            tg = "/".join(r["tags"])
            log(f"  {'✓' if sp['ok'] else '✗'} [{tg:<4}] {r['name'][:36]:<38} "
                f"G {r['delay_G'] or '-'}ms  H {r['delay_H'] or '-'}ms  "
                f"速度 {sp.get('mbps', 0)} Mbps" + (f"  ({sp.get('error')})" if sp.get("error") else ""))
            if progress:
                progress(len(names) * 2 + i + 1, len(names) * 2 + len(top_rows), ok_g + ok_h)

    best = pick_best(results)
    if not best:
        stop_core()
        return {"ok": False, "summary": {}, "error": "未选出可用线路"}
    log(f"== 最优线路: {best['name']}  标签 {'/'.join(best['tags'])}  "
        f"G {best['delay_G'] or '-'}ms  H {best['delay_H'] or '-'}ms  速度 {best.get('mbps', 0)} Mbps ==")

    set_group("BEST", best["name"])
    set_group("PROXY", "BEST")
    state["best"] = best["name"]
    state["best_tags"] = best["tags"]
    state["best_delay"] = best["delay_G"] or best["delay_H"]
    state["best_delay_G"] = best["delay_G"]
    state["best_delay_H"] = best["delay_H"]
    state["best_mbps"] = best.get("mbps", 0)
    state["tested_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
    state["ok_g"] = ok_g
    state["ok_h"] = ok_h
    state["ok_both"] = ok_both
    state["total"] = len(names)
    save_state(state)

    now = time.strftime("%Y-%m-%d %H:%M:%S")
    RESULT_FILE.write_text(json.dumps({
        "updated_at": now, "total": len(names),
        "google_ok": ok_g, "github_ok": ok_h, "both_ok": ok_both, "best": best,
        "results": results,
    }, ensure_ascii=False, indent=2), encoding="utf-8")
    BEST_FILE.write_text(json.dumps({
        "name": best["name"], "tags": best["tags"],
        "delay_ms_G": best["delay_G"], "delay_ms_H": best["delay_H"],
        "mbps": best.get("mbps", 0), "updated_at": now,
    }, ensure_ascii=False, indent=2), encoding="utf-8")
    log(f"已保存: {BEST_FILE} / {RESULT_FILE} / {SITE_TAGS_FILE}")
    return {"ok": True, "summary": {"best": best["name"], "total": len(names),
                                    "google_ok": ok_g, "github_ok": ok_h, "both_ok": ok_both},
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
