#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
全自动任务: 定时抓取节点 + 自动测速选优
========================================
- 启动时检查数据新鲜度: 超过 stale_hours (默认 12 小时) 就自动抓一次
- 每日定时抓取: 默认每天 08:00 (可配) 自动跑一次, 抓完自动测速
- 定时测速: 默认每 6 小时一次 (可配), 保持最优线路有效
- 全部在后台线程运行, 不阻塞界面

用法 (独立运行, 由 GUI 或计划任务调用):
  python auto_tasks.py --once-fetch      # 立即抓一次
  python auto_tasks.py --once-test       # 立即测速一次
  python auto_tasks.py --daemon          # 常驻定时任务
  python auto_tasks.py --install-task    # 注册 Windows 计划任务 (每天 08:00)
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import sys
import threading
import time
from pathlib import Path

try:
    sys.stdout.reconfigure(encoding="utf-8")
except Exception:
    pass

from proxy_common import (
    RUNTIME, data_age_hours, load_state, log, run_fetch, save_state,
)

TASK_FILE = RUNTIME / "auto_tasks.json"


def load_tasks_config() -> dict:
    """自动任务配置 (可在 runtime/auto_tasks.json 里改)。"""
    default = {
        "fetch_enabled": True,
        "fetch_hour": 8,            # 每天几点抓取 (0-23)
        "fetch_minute": 0,
        "test_enabled": True,
        "test_interval_hours": 6,   # 每几小时自动测速一次
        "stale_hours": 12,          # 数据超过多少小时视为过期, 启动时自动抓
    }
    if TASK_FILE.exists():
        try:
            d = json.loads(TASK_FILE.read_text(encoding="utf-8"))
            if isinstance(d, dict):
                default.update({k: v for k, v in d.items() if k in default})
        except Exception:
            pass
    return default


def do_fetch() -> bool:
    """抓取最新节点 (进程内直接调用 fetch_nodes, 打包后也能用)。"""
    try:
        from fetch_nodes import run_fetch as _fetch
        stats = _fetch(days=5, max_articles=2, outdir="output")
        n = stats.get("_total_uris", 0)
        log(f"自动抓取完成: {n} 个 URI")
        return n > 0
    except Exception as e:
        log(f"自动抓取失败: {type(e).__name__}: {e}")
        return False


def do_test(workers: int = 64) -> bool:
    """后台测速选最优。"""
    try:
        from proxy_test import run_test
        res = run_test(limit=0, workers=workers, timeout_ms=5000, top=10, do_speed=True)
        if res.get("ok"):
            s = res.get("summary", {})
            log(f"自动测速完成: 最优 {s.get('best', '')[:44]}  "
                f"谷歌通 {s.get('google_ok')}  GitHub通 {s.get('github_ok')}")
            return True
        log(f"自动测速未成功: {res.get('error')}")
        return False
    except Exception as e:
        log(f"自动测速失败: {type(e).__name__}: {e}")
        return False


def ensure_fresh(force: bool = False) -> bool:
    """启动时调用: 数据过期就抓一次。返回是否抓取过。"""
    cfg = load_tasks_config()
    if not cfg["fetch_enabled"]:
        return False
    age = data_age_hours()
    if not force and age is not None and age < cfg["stale_hours"]:
        log(f"节点数据 {age:.1f} 小时前更新, 无需抓取")
        return False
    if age is None:
        log("没有节点数据, 开始自动抓取…")
    else:
        log(f"节点数据已过期 ({age:.1f}h), 开始自动抓取…")
    return do_fetch()


class AutoScheduler:
    """后台定时器: 每天固定时间抓取 + 固定间隔测速。"""

    def __init__(self, log_fn=None):
        self.cfg = load_tasks_config()
        self.log_fn = log_fn or log
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._last_fetch_day: str = ""
        self._last_test: float = 0.0
        st = load_state()
        self._last_test = st.get("auto_last_test", 0.0)

    def start(self):
        if self._thread and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._loop, daemon=True, name="auto-tasks")
        self._thread.start()

    def stop(self):
        self._stop.set()

    def _loop(self):
        while not self._stop.is_set():
            try:
                self._tick()
            except Exception as e:
                self.log_fn(f"自动任务异常: {type(e).__name__}: {e}")
            self._stop.wait(30)

    def _tick(self):
        now = dt.datetime.now()
        today = now.strftime("%Y-%m-%d")
        # 每日抓取
        if (self.cfg["fetch_enabled"] and now.hour == self.cfg["fetch_hour"]
                and now.minute >= self.cfg["fetch_minute"]
                and self._last_fetch_day != today):
            self._last_fetch_day = today
            self.log_fn("定时任务: 开始每日抓取…")
            if do_fetch():
                self.log_fn("定时任务: 抓取完成, 开始测速…")
                if do_test():
                    self._last_test = time.time()
                    st = load_state()
                    st["auto_last_test"] = self._last_test
                    save_state(st)
        # 定时测速
        if self.cfg["test_enabled"]:
            interval = self.cfg["test_interval_hours"] * 3600
            if time.time() - self._last_test >= interval:
                self.log_fn("定时任务: 开始自动测速…")
                if do_test():
                    self._last_test = time.time()
                    st = load_state()
                    st["auto_last_test"] = self._last_test
                    save_state(st)


def install_windows_task(hour: int = 8, minute: int = 0) -> bool:
    """注册 Windows 计划任务 (每天固定时间运行抓取)。"""
    import subprocess
    script = Path(__file__).resolve()
    python = sys.executable
    cmd = f'"{python}" "{script}" --once-fetch'
    name = "windoworld_daily_fetch"
    try:
        r = subprocess.run([
            "schtasks", "/Create", "/F", "/SC", "DAILY",
            "/TN", name, "/TR", cmd,
            "/ST", f"{hour:02d}:{minute:02d}",
        ], capture_output=True, text=True, encoding="utf-8", errors="replace")
        if r.returncode == 0:
            log(f"已注册 Windows 计划任务: {name} (每天 {hour:02d}:{minute:02d})")
            return True
        log(f"注册计划任务失败: {(r.stderr or r.stdout).strip()[:200]}")
        return False
    except Exception as e:
        log(f"注册计划任务异常: {e}")
        return False


def main() -> int:
    ap = argparse.ArgumentParser(description="全自动任务")
    ap.add_argument("--once-fetch", action="store_true", help="立即抓取一次")
    ap.add_argument("--once-test", action="store_true", help="立即测速一次")
    ap.add_argument("--daemon", action="store_true", help="常驻定时任务")
    ap.add_argument("--install-task", action="store_true", help="注册 Windows 计划任务")
    ap.add_argument("--hour", type=int, default=8, help="每日抓取时间 (小时)")
    ap.add_argument("--minute", type=int, default=0)
    args = ap.parse_args()

    if args.once_fetch:
        return 0 if do_fetch() else 1
    if args.once_test:
        return 0 if do_test() else 1
    if args.install_task:
        return 0 if install_windows_task(args.hour, args.minute) else 1
    if args.daemon:
        s = AutoScheduler()
        s.start()
        log("自动任务已启动 (Ctrl+C 退出)")
        try:
            while True:
                time.sleep(60)
        except KeyboardInterrupt:
            s.stop()
        return 0
    ap.print_help()
    return 0


if __name__ == "__main__":
    sys.exit(main())
