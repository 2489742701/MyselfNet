#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
全自动任务: 定时抓取节点 + 自动测速选优
========================================
- 启动时检查数据新鲜度: 超过 stale_hours (默认 12 小时) 就自动抓一次
- 定时抓取: 距上次抓取超过 stale_hours 就抓一次 (每天最多一次)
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
    ROOT, RUNTIME, core_running, data_age_hours, load_state, log, run_fetch, save_state,
)

TASK_FILE = RUNTIME / "auto_tasks.json"

# GUI 模式下由界面注入日志回调 (None = 打印到控制台)
_log_sink = None
# 线路变更回调: (线路名) -> None。定时测速换线后通知 GUI 刷新界面,
# 否则界面还停在旧线路上, 用户以为"自动测速没生效"。
_route_sink = None


def set_log_sink(fn) -> None:
    """把自动任务的日志转给 GUI (GUI 启动时调用)。"""
    global _log_sink
    _log_sink = fn


def set_route_sink(fn) -> None:
    """注册"线路变了"的回调 (GUI 注入)。传 None 取消。"""
    global _route_sink
    _route_sink = fn


def notify_route_changed(name: str) -> None:
    """通知界面: 当前线路已变成 name。"""
    if _route_sink is None:
        return
    try:
        _route_sink(name)
    except Exception as e:
        log(f"线路变更通知失败: {type(e).__name__}: {e}")


def alog(msg: str) -> None:
    """自动任务统一日志出口: 有 GUI 回调就交给 GUI, 否则打印。"""
    if _log_sink is not None:
        try:
            _log_sink(msg)
            return
        except Exception:
            pass
    log(msg)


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


def fetched_today() -> bool:
    """今天是否已经成功抓取过 (记录在 runtime/state.json, 重启也不会忘)。"""
    return str(load_state().get("auto_last_fetch_day", "") or "") == dt.date.today().isoformat()


def mark_fetched_today() -> None:
    """记录"今天已抓取", 保证每天最多自动抓一次。"""
    # 只写自己关心的字段: save_state 是合并语义, 传整份快照会把读到的
    # 旧值一起写回, 覆盖掉别的线程刚写的字段 (比如 best/route)。
    save_state({"auto_last_fetch_day": dt.date.today().isoformat(),
                "auto_last_fetch_at": time.time()})


#: 界面可挂上来的逐源抓取进度钩子 (gui_backend.startup 设置/摘除); None = 不报
fetch_progress_hook = None


def do_fetch() -> bool:
    """抓取最新节点 (进程内直接调用 fetch_nodes, 打包后也能用)。"""
    try:
        from fetch_nodes import run_fetch as _fetch

        def _p(m):
            alog(m)
            hook = fetch_progress_hook      # 界面挂上来时逐源上报, 让胶囊看得出推进
            if hook is not None:
                try:
                    hook(m)
                except Exception:
                    pass

        stats = _fetch(days=5, max_articles=2, outdir=str(ROOT / "output"),
                       log_fn=_p)   # 逐源进度进日志 (界面「运行日志」可见)
        n = stats.get("_total_uris", 0)
        # 成功判定要看**所有**来源: 不只是 URI, 还有直接抓到的 clash 节点
        # 和 singbox outbound。只看 URI 的话, 某天机场全改发 clash 订阅
        # (URI=0, clash>0) 会被判成"抓取失败" → 每天重复抓 + 界面显示失败。
        c = stats.get("_clash_nodes", 0)
        s = stats.get("_sb_outbounds", 0)
        alog(f"自动抓取完成: URI {n} 个, Clash 节点 {c} 个, SingBox outbound {s} 个")
        if (n or c or s) > 0:
            mark_fetched_today()
            return True
        alog("自动抓取未取到任何节点")
        return False
    except Exception as e:
        alog(f"自动抓取失败: {type(e).__name__}: {e}")
        return False


def do_test(workers: int = 64) -> bool:
    """后台测速选最优。

    **核心没在跑的时候只测不挂载** —— 否则定时测速会在用户刚点完「关闭代理」
    之后, 又把核心悄悄拉起来并改掉线路, 界面上却毫无提示。
    """
    try:
        from proxy_test import run_test
        was_running = core_running()
        if not was_running:
            alog("定时任务: 核心未运行, 本轮只测速不切换线路")
        res = run_test(limit=0, workers=workers, timeout_ms=5000, top=10, do_speed=True,
                       mount=was_running)
        if res.get("ok"):
            s = res.get("summary", {})
            alog(f"自动测速完成: 最优 {s.get('best', '')[:44]}  "
                 f"谷歌通 {s.get('google_ok')}  GitHub通 {s.get('github_ok')}")
            # 如实反映到底切没切 —— 旧代码无论成败都打"✓ 已自动切到最优线路"
            if s.get("mounted"):
                alog(f"✓ 已自动切到最优线路: {s.get('best', '')[:44]}")
                notify_route_changed(s.get("best", ""))
            else:
                alog(f"!! 自动测速完成, 但未切换线路 (核心未运行或 API 拒绝): "
                     f"{s.get('best', '')[:44]}")
            return True
        alog(f"自动测速未成功: {res.get('error')}")
        return False
    except Exception as e:
        alog(f"自动测速失败: {type(e).__name__}: {e}")
        return False


def ensure_fresh(force: bool = False) -> bool:
    """启动时调用: 今天还没抓过且数据过期才抓一次 (每天最多自动抓一次)。返回是否抓取过。"""
    cfg = load_tasks_config()
    if not cfg["fetch_enabled"]:
        return False
    if not force and fetched_today():
        alog("今天已抓取过节点 (每天只抓一次), 跳过")
        return False
    age = data_age_hours()
    if not force and age is not None and age < cfg["stale_hours"]:
        alog(f"节点数据 {age:.1f} 小时前更新, 无需抓取")
        return False
    if age is None:
        alog("没有节点数据, 开始自动抓取…")
    else:
        alog(f"节点数据已过期 ({age:.1f}h), 开始自动抓取…")
    return do_fetch()


class AutoScheduler:
    """后台定时器: 按间隔抓取 + 按间隔测速。"""

    def __init__(self, log_fn=None):
        self.cfg = load_tasks_config()
        self.log_fn = log_fn or log
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._last_fetch_day: str = ""
        self._last_test: float = 0.0
        self._fail_count = 0
        st = load_state()
        self._last_test = float(st.get("auto_last_test", 0.0) or 0.0)
        # 连续失败时进入冷却, 避免网络不通时疯狂重测
        self._fail_until: float = 0.0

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

    def _mark_tested(self, ok: bool) -> None:
        """记录本轮测速时间与失败次数。

        **失败也必须推进时间戳** —— 旧代码只在成功时更新, 失败时条件恒为真,
        调度器每 30 秒就会再跑一次全量测速, 永远停不下来。
        """
        self._last_test = time.time()
        # 只写具体字段: 传整份快照会把读到的旧值一起写回去 (丢失并发写入的字段)
        save_state({"auto_last_test": self._last_test})
        if ok:
            self._fail_count = 0
            self._fail_until = 0.0
        else:
            self._fail_count += 1
            if self._fail_count >= 3:
                # 连续失败 3 次 → 冷却 1 小时, 别再刷屏
                self._fail_until = time.time() + 3600
                self.log_fn(f"自动测速连续失败 {self._fail_count} 次, 暂停自动测速 1 小时")

    def _tick(self):
        # 每次 tick 重新读配置 —— 用户改了 runtime/auto_tasks.json 不用重启就能生效
        self.cfg = load_tasks_config()
        now = dt.datetime.now()
        today = now.strftime("%Y-%m-%d")
        # 每日抓取: 不再卡死在一个小时窗口里 (机器那会儿关机/睡眠就整天不抓),
        # 改成"距上次抓取超过 stale_hours 就抓", 每天最多一次。
        if self.cfg["fetch_enabled"] and not fetched_today():
            age = data_age_hours()
            stale_h = float(self.cfg.get("stale_hours") or 12)
            if age is None or age >= stale_h:
                self._last_fetch_day = today
                self.log_fn("定时任务: 开始每日抓取…")
                if do_fetch():
                    self.log_fn("定时任务: 抓取完成, 开始测速…")
                    self._mark_tested(do_test())
        # 定时测速
        if self.cfg["test_enabled"] and time.time() >= self._fail_until:
            interval = self.cfg["test_interval_hours"] * 3600
            if time.time() - self._last_test >= interval:
                self.log_fn("定时任务: 开始自动测速…")
                self._mark_tested(do_test())


def install_windows_task(hour: int = 8, minute: int = 0) -> bool:
    """注册 Windows 计划任务 (每天固定时间运行抓取)。"""
    import subprocess
    name = "windoworld_daily_fetch"
    # 打包后 sys.executable 就是本程序本身, 不能拼 __file__ (指向临时 _MEI 目录, 退出即失效)
    if getattr(sys, "frozen", False):
        cmd = f'"{sys.executable}" --once-fetch'
    else:
        cmd = f'"{sys.executable}" "{Path(__file__).resolve()}" --once-fetch'
    try:
        r = subprocess.run([
            "schtasks", "/Create", "/F", "/SC", "DAILY",
            "/TN", name, "/TR", cmd,
            "/ST", f"{hour:02d}:{minute:02d}",
        ], capture_output=True, text=True, encoding="utf-8", errors="replace",
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        if r.returncode == 0:
            log(f"已注册 Windows 计划任务: {name} (每天 {hour:02d}:{minute:02d})")
            return True
        log(f"注册计划任务失败: {(r.stderr or r.stdout).strip()[:200]}")
        return False
    except Exception as e:
        log(f"注册计划任务异常: {e}")
        return False


def main(argv: list[str] | None = None) -> int:
    """自动任务命令行入口 (打包版没有 python 解释器, exe --once-fetch 调这里)。

    之前签名是 main() 且内部用 parse_args() —— app_launcher 传 argv 进来时直接
    TypeError (frozen 里只写进 app_error.log, 用户只看到"抓取没反应")。
    """
    ap = argparse.ArgumentParser(description="全自动任务")
    ap.add_argument("--once-fetch", action="store_true", help="立即抓取一次")
    ap.add_argument("--once-test", action="store_true", help="立即测速一次")
    ap.add_argument("--daemon", action="store_true", help="常驻定时任务")
    ap.add_argument("--install-task", action="store_true", help="注册 Windows 计划任务")
    ap.add_argument("--hour", type=int, default=8, help="每日抓取时间 (小时)")
    ap.add_argument("--minute", type=int, default=0)
    args = ap.parse_args(argv)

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
