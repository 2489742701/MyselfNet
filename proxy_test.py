#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
代理线路自动测速 + 保留最优线路
================================
流程:
  1. 生成配置并启动 mihomo (含全部节点, 补齐 hysteria2/reality/xhttp 等)
  2. 并发对所有节点做 Google 204 延迟测试 (真实走代理)
  3. 延迟达标的前 N 个节点做下载速度实测 (1MB / 8 秒上限)
  4. 按"速度优先, 延迟次之"打分, 选出最优线路写入 runtime/best.json
  5. 把 mihomo 的 BEST / PROXY 组切到最优线路, 并保存状态

用法:
  python proxy_test.py                 # 全量测试 (约 1~2 分钟)
  python proxy_test.py --limit 300     # 只测前 300 个
  python proxy_test.py --no-speed      # 只测延迟, 不做下载测速 (更快)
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
    BEST_FILE, GOOGLE_TEST_URL, MIXED_PORT, RESULT_FILE, SPEEDTEST_PORT, SPEED_TEST_URL,
    delay_test, load_proxies, load_state, log, save_state, set_group, start_core,
    write_config,
)

try:
    sys.stdout.reconfigure(encoding="utf-8")
except Exception:
    pass


def test_delay_batch(names: list[str], workers: int, timeout_ms: int) -> list[dict]:
    """并发测延迟, 返回 [{name, delay, ok}]。"""
    results: list[dict] = []
    t0 = time.time()
    done = 0
    with cf.ThreadPoolExecutor(max_workers=workers) as ex:
        futs = {ex.submit(delay_test, n, GOOGLE_TEST_URL, timeout_ms): n for n in names}
        for fut in cf.as_completed(futs):
            name = futs[fut]
            try:
                d = fut.result()
            except Exception:
                d = None
            results.append({"name": name, "delay": d, "ok": d is not None})
            done += 1
            if done % 100 == 0 or done == len(names):
                ok = sum(1 for r in results if r["ok"])
                log(f"  延迟测试 {done}/{len(names)}  可用 {ok}  用时 {time.time() - t0:.0f}s")
    results.sort(key=lambda r: (not r["ok"], r["delay"] or 10**9))
    return results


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
    """速度优先, 延迟次之; 没有速度数据时按延迟。"""
    ok = [r for r in results if r["ok"]]
    if not ok:
        return None
    if any(r.get("mbps") for r in ok):
        ok.sort(key=lambda r: (-(r.get("mbps") or 0), r.get("delay") or 10**9))
    else:
        ok.sort(key=lambda r: r.get("delay") or 10**9)
    return ok[0]


def main() -> int:
    ap = argparse.ArgumentParser(description="代理线路自动测速并保留最优线路")
    ap.add_argument("--limit", type=int, default=0, help="只测前 N 个节点 (默认全部)")
    ap.add_argument("--workers", type=int, default=16, help="并发数 (默认16)")
    ap.add_argument("--timeout", type=int, default=5000, help="单节点延迟超时 ms (默认5000)")
    ap.add_argument("--top", type=int, default=8, help="下载测速的候选数 (默认8)")
    ap.add_argument("--no-speed", action="store_true", help="只测延迟, 不做下载测速")
    args = ap.parse_args()

    proxies = load_proxies()
    if not proxies:
        log("!! 没有可用节点, 先运行 python fetch_nodes.py")
        return 1
    names = [p["name"] for p in proxies]
    if args.limit > 0:
        names = names[:args.limit]
    log(f"节点总数 {len(proxies)}, 本次测试 {len(names)}")

    state = load_state()
    write_config(proxies, state.get("best") if state.get("best") in [p["name"] for p in proxies] else None)
    if not start_core():
        return 1

    t0 = time.time()
    log("== 阶段1: Google 204 延迟测试 ==")
    results = test_delay_batch(names, args.workers, args.timeout)
    ok_count = sum(1 for r in results if r["ok"])
    log(f"延迟测试完成: {ok_count}/{len(names)} 可用, 用时 {time.time() - t0:.0f}s")
    if not ok_count:
        log("!! 所有节点均不可用 (可能本机网络受限或节点已失效)")
        RESULT_FILE.write_text(json.dumps({"updated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
                                           "total": len(names), "ok": 0, "results": results},
                                          ensure_ascii=False, indent=2), encoding="utf-8")
        return 1

    top = [r for r in results if r["ok"]][: args.top]
    if not args.no_speed:
        log(f"== 阶段2: 下载速度实测 (前 {len(top)} 个) ==")
        for r in top:
            sp = measure_download(r["name"])
            r.update(sp)
            log(f"  {'✓' if sp['ok'] else '✗'} {r['name'][:38]:<40} 延迟 {r['delay']}ms  "
                f"速度 {sp.get('mbps', 0)} Mbps" + (f"  ({sp.get('error')})" if sp.get("error") else ""))

    best = pick_best(results)
    if not best:
        log("!! 未选出可用线路")
        return 1
    log(f"== 最优线路: {best['name']}  延迟 {best['delay']}ms  速度 {best.get('mbps', 0)} Mbps ==")

    # 切换组到最优线路
    set_group("BEST", best["name"])
    set_group("PROXY", "BEST")
    state["best"] = best["name"]
    state["best_delay"] = best["delay"]
    state["best_mbps"] = best.get("mbps", 0)
    state["tested_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
    state["ok_count"] = ok_count
    state["total"] = len(names)
    save_state(state)

    now = time.strftime("%Y-%m-%d %H:%M:%S")
    RESULT_FILE.write_text(json.dumps({
        "updated_at": now, "total": len(names), "ok": ok_count, "best": best,
        "results": results,
    }, ensure_ascii=False, indent=2), encoding="utf-8")
    BEST_FILE.write_text(json.dumps({
        "name": best["name"], "delay_ms": best["delay"], "mbps": best.get("mbps", 0),
        "updated_at": now,
    }, ensure_ascii=False, indent=2), encoding="utf-8")
    log(f"已保存: {BEST_FILE} / {RESULT_FILE}")
    log(f"系统代理端口: 127.0.0.1:{MIXED_PORT}  (开启: python proxy_on.py)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
