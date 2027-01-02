# -*- coding: utf-8 -*-
"""无头后端 (headless backend) —— 「前端 ↔ 后端契约」的代码实现。

设计目标 (与文档 docs/frontend_contract.md 一一对应):

* **前端只做 点击 / 信号转发 / 状态显示**: 前端不 import 业务实现, 只通过
  `Backend.snapshot()` 读状态、`Backend.cmd_*()` 发命令、`Backend.on(事件, 回调)` 收事件。
* **后端无 UI**: 本模块不 import 任何 PySide6 控件, 事件用纯 Python 回调 —— CLI、
  桌面咖啡豆前端、将来的 HTML/WebView 前端都可以用同一个 Backend。
* **业务仍走真后端**: 一切真正干活的函数都在 proxy_common / proxy_test /
  smart_tools / app_launcher / auto_tasks 里 (与命令行的 windoworld_cli 完全同一套),
  这里只做: 状态机 (忙碌计数 / 测速取消与排队 / Google 三态探测 / 选线模式 / 手动选线 /
  异步下载测速) 的编排与对外契约的组装。

线程模型: 所有耗时操作都丢到 daemon 线程里跑; 结果通过 `_emit(事件, ...)` 回调给前端
(回调可能发生在后台线程 —— Qt 前端用 QueuedConnection 的信号中转即可)。
"""
from __future__ import annotations

import json
import os
import threading
import time
from pathlib import Path

import app_launcher
import proxy_common as pc
import proxy_test as pt
import smart_tools
# 只取函数 / 常量 (不要 from-import Path 常量 —— 测试会把 pc.* 的路径改到临时目录,
# 用 pc.RESULT_FILE 这类动态属性访问才能被一起重定向)
from proxy_common import (
    CORE_LOCK, MIXED_PORT, PROBE_FAIL, PROBE_OK, PROBE_TIMEOUT,
    apply_config, core_running, current_route, ensure_mounted_full,
    get_system_proxy, load_proxies,
    load_state, mark_mounted, mount_best, probe_google_via_proxy, save_state,
    set_group, set_route_state, set_system_proxy, stop_core, traffic_snapshot,
    write_config,
)
import gui_presenter

# ---------------------------------------------------------------- 契约: 枚举与文案
EVENTS = ("log", "status", "testprog", "speed_done", "msg", "nodes")

#: Google 可达性三态 (前端显示文案)。None = 未检测 (核心没跑 / 还没探过)。
# 单一 dict-of-dict: 四个字段 (完整文案/短文案/提示/颜色等级) 必须同步维护,
# 合成一份后漏字段在定义处就能看出来, 不会显示错位。
GOOGLE_VERDICTS = {
    "ok":      {"text": "✓ Google 可达", "short": "✓ Google 可达",
                "hint": "经代理访问 Google 正常 (HTTP 204)", "level": "ok"},
    "fail":    {"text": "✗ Google 不可达", "short": "✗ Google 不可达",
                "hint": "经代理访问 Google 明确失败 (连接被重置 / HTTP 状态异常)",
                "level": "fail"},
    "timeout": {"text": "… Google 探测超时（未确定）", "short": "… Google 未确定",
                "hint": "探测超时, 结果未确定 —— 这不代表不可达, 稍后会自动重试",
                "level": "warn"},
    None:      {"text": "", "short": "",
                "hint": "未检测 (核心未运行, 或还没探测过)", "level": "muted"},
}
# 兼容旧引用 (快照生成处仍按四个 key 取)
GOOGLE_TEXT = {k: v["text"] for k, v in GOOGLE_VERDICTS.items()}
GOOGLE_SHORT = {k: v["short"] for k, v in GOOGLE_VERDICTS.items()}
GOOGLE_HINT = {k: v["hint"] for k, v in GOOGLE_VERDICTS.items()}
GOOGLE_LEVEL = {k: v["level"] for k, v in GOOGLE_VERDICTS.items()}

#: 选线模式 (值域来自 proxy_test.SELECT_MODES; 默认 latency)
MODE_OPTIONS = [{"id": m, "label": pt.MODE_LABELS[m]} for m in pt.SELECT_MODES]
DEFAULT_MODE = pt.DEFAULT_SELECT_MODE

# v2: snapshot 新增 "traffic" (实时网速采样) 与 "speed.progress" (下载测速实时进度)
CONTRACT_VERSION = 3   # v3: 新增顶层 jobs (后台任务注册表/顶栏指示)
FETCH_MAX_SEC = 480        # 抓取看门狗: 连续「抓取」文案超过此时长即接管复位 (正常实测 ~3 分钟)


def _ctl_touch(backend) -> None:
    """控制面心跳: 刷新 runtime/gui_ctl.json (CLI 据此判断桌面版是否在跑)。

    原子写 (临时文件+replace): 读方不会撞上"截断后未写完"的空窗。
    """
    try:
        pc._write_json(pc.RUNTIME / "gui_ctl.json",
                       {"enabled": True, "pid": os.getpid(), "heartbeat": time.time()})
    except Exception:
        pass

#: 启动软件/浏览器的看门狗时长。正常最坏 (关浏览器 ≤9s + 拉起) 远小于它;
#: 一旦 launch_app 卡死, 用它复位 launching/busy, 避免界面永久停在「正在打开…」。
_LAUNCH_WATCHDOG = 90.0

#: 按文件名猜是不是浏览器 (决定软件盒子里给它挂 --proxy-server 还是环境变量)
_BROWSER_EXES = {"msedge.exe", "chrome.exe", "firefox.exe", "brave.exe", "opera.exe",
                 "vivaldi.exe", "360se.exe", "360chrome.exe", "qqbrowser.exe", "sogouexplorer.exe"}


def _looks_like_browser(exe: str) -> bool:
    """按文件名匹配 _BROWSER_EXES (决定浏览器走 --proxy-server 还是环境变量)。"""
    return Path(exe).name.lower() in _BROWSER_EXES


class Backend:
    """无头后端 (一个实例 = 一份控制状态机)。"""

    def __init__(self, auto_startup: bool = False):
        """建一个无头后端。

        auto_startup=True 时立刻跑启动自动化 (抓取 → 测速 → 启动核心 → 定时任务)；
        GUI 一般用 False, 等窗口显示后再单独调 startup() (避免界面还没出来就卡在自动任务上)。
        构造时会起一个 daemon 轮询线程 (每 3 秒查一次核心是否在线 / 实际线路)。
        """
        # ---- 事件订阅表
        self._subs: dict[str, list] = {e: [] for e in EVENTS}
        self._sub_lock = threading.Lock()
        # ---- 运行态 (前端通过 snapshot() 读, 不要直接依赖这些属性)
        self.core_running = False          # 核心是否在线 (轮询缓存)
        self.live_route = ""               # 核心实际生效的线路
        self.busy_ops = 0                  # 忙碌计数 (并发安全: 用 +1/-1)
        # ---- 后台任务注册表 (顶栏指示 + 「后台任务」面板共用) ----
        self.jobs = []                     # [{'id','name','desc','state','progress','text','kind'}]
        self._job_seq = 0
        self._job_lock = threading.Lock()
        self.busy_label = ""               # 当前在忙什么 (前端显示用, 如 "启动中…")
        self.test_running = False
        self.test_auto = False             # 启动自动测速 (按钮点它 = 排队, 不取消)
        self.test_pending_args = None      # 自动测速期间用户点了 → 结束后接力
        self._launched: dict = {}          # 软件盒: exe -> 由本程序经代理启动的 pid (会话内)
        self.test_cancel = None            # threading.Event
        self.test_progress = (0.0, "")     # (百分比, 文案)
        self.fetch_running = False
        self._launching = False            # 启动浏览器防连点
        # 运行态布尔量的锁: busy_ops/fetch_running/_launching 的 check-then-act
        # (先查再置) 分散在多个线程上, 不加锁最坏会双跑一次 —— 检查+赋值进同一把锁。
        self._state_lock = threading.Lock()
        self.speed_last = None             # 最近一次后台下载测速 summary
        self.speed_progress = {}           # 后台测速实时进度 {"bytes","max","name","idx","total"}
        self.traffic_last = None           # 最近一次网速采样 {"up","down"} bytes/s
        # ---- Google 探测 (三态 + 序号: 过期/跨线路的结果丢弃)
        self._probe_seq = 0
        self._probe_inflight = None
        self._probe_verdict = None
        self._probe_route = None
        self._probe_lock = threading.Lock()   # 探测序号/在途标记跨线程 (轮询 vs 界面)
        self._power_inflight = False          # 电源按钮防重入 (决策放在异步线程)
        self._last_auto_switch = 0.0          # 运行中"Google 不可达→自动换线"的冷却锚点
        self._auto_switching = False          # 自动换线防重入
        self._nodes_cache = None              # (查询,模式,结果指纹) → 线路行缓存 (见 nodes())
        self._fetch_gen = 0                   # 抓取代次: 超时接管后让旧线程收尾失效 (防重复接力)
        self._grab_since = 0.0                # 连续处于「抓取」文案的起点 (看门狗计时锚点)
        self._ctl_thread = None               # CLI 控制面轮询线程 (start_control 起, daemon)
        self._ctl_enabled = False             # 控制面开关 (False 时循环退出并写 enabled=false)
        self._result_key = None               # 上次见到的结果文件指纹 (外部改动→清节点缓存)
        self._ban_key = None                  # 封禁表指纹 (删了/恢复了节点→清节点缓存)
        # ---- 轮询线程
        self._poll_tick = threading.Event()
        self._closing = threading.Event()
        threading.Thread(target=self._poll_core, daemon=True, name="backend-poll").start()
        # 后台下载测速完成 → proxy_test 的 speed-phase 线程回调这里 (全局单例回调;
        # 多个 Backend 实例时后建的生效 —— 桌面上只会有一个后端实例)
        try:
            pt.set_speed_sink(self._speed_phase_done)
        except Exception:
            pass

    # ------------------------------------------------------------ 事件
    def on(self, event: str, cb) -> None:
        """订阅事件: log(str) / status() / testprog(float,str) / speed_done(str,dict) /
        msg(str) / nodes()。cb 可能被后台线程调用。"""
        if event not in self._subs:
            raise KeyError(f"未知事件: {event} (可用: {EVENTS})")
        with self._sub_lock:
            self._subs[event].append(cb)

    def off(self, event: str, cb) -> None:
        """取消订阅 (重复取消 / 未订阅过都静默忽略, 不抛异常)。"""
        with self._sub_lock:
            try:
                self._subs[event].remove(cb)
            except (KeyError, ValueError):
                pass

    def _emit(self, event: str, *args) -> None:
        """发事件给所有订阅者。

        注意: 在**调用方线程**里同步执行回调 (常常是后台 worker 线程) —— 所以回调里
        碰 Qt 控件是不安全的, 前端用 Signal 中转 (Qt 自动排队到界面线程)。
        单个回调抛异常被吞掉: 一个显示层出错不能拖垮整个后端线程。
        """
        with self._sub_lock:
            cbs = list(self._subs.get(event, ()))
        for cb in cbs:
            try:
                cb(*args)
            except Exception:
                pass

    def _log(self, msg: str) -> None:
        """发一条运行日志 (就是界面「运行日志」里的一行)。"""
        self._emit("log", str(msg))

    # ------------------------------------------------------------ 忙碌计数
    def _busy(self, delta: int, label: str = "") -> None:
        """忙碌计数 (+1 开始 / -1 结束)。

        为什么用计数而不是一个 bool: 测速线程与其它操作可能同时在跑, 后结束的那个若把
        bool 置 False, 界面就"以为空闲"了。label 只在开始 (+1) 时设置, 计数归零自动清空
        (界面显示「启动中…/测速中…」等文案用它)。
        """
        with self._state_lock:
            self.busy_ops = max(0, self.busy_ops + delta)
            if delta > 0 and label:
                self.busy_label = label
            if self.busy_ops == 0:
                self.busy_label = ""
        self._emit("status")

    def _set_busy_label(self, label: str) -> None:
        """只刷新"正在忙什么"的文案 (计数不变) —— 长流程分阶段汇报用。

        启动自动化可能连续几分钟 (抓节点/测速/起核心), 只显示一句"启动中…"
        用户会以为卡死; 分阶段写清在做什么, 配合日志才看得出它在推进。
        """
        with self._state_lock:
            if self.busy_ops <= 0:
                return
            self.busy_label = label
        self._emit("status")

    def _on_fetch_progress(self, m: str) -> None:
        """抓取逐源进度 (启动自动抓取链路): 让胶囊从固定一句话变成看得见的推进。"""
        if isinstance(m, str) and m.startswith("抓取: "):
            tail = m[len("抓取: "):]
            self._set_busy_label("抓取节点: " + tail[:12])

    def _watch_fetch_timeout(self) -> None:
        """抓取看门狗: 连续处于「抓取」文案超过 FETCH_MAX_SEC 秒就接管复位。

        免费源偶发挂死时 (某请求迟迟不返回), 界面会永远停在"处理中/抓取节点中…"
        (用户报障)。接管 = 代次 +1 作废旧线程收尾 + busy 归零 + 用现有节点接力测速。
        线程本身杀不动 (requests), daemon 线程留待自然消亡/随进程退出。
        """
        now = time.time()
        lbl = self.busy_label or ""
        if "抓取" in lbl:
            if not self._grab_since:
                self._grab_since = now
            elif now - self._grab_since > FETCH_MAX_SEC:
                self._log(f"!! 抓取超过 {FETCH_MAX_SEC // 60} 分钟未完成, 放弃等待并继续测速 "
                          f"(界面已恢复; 正常网络下已抓到的源仍然有效)")
                self._grab_since = 0.0
                self._fetch_gen += 1            # 旧 work/done 全部作废
                self.fetch_running = False
                with self._state_lock:
                    # 直接归零 (不能调 _busy: 它自己也拿同一把锁, 嵌套会自锁)
                    self.busy_ops = 0
                    self.busy_label = ""
                self._emit("status")
                self.cmd_test(remount=True, force=True)
        else:
            self._grab_since = 0.0

    # ------------------------------------------------------------ 后台任务注册表
    def job_start(self, name: str, desc: str = "", kind: str = "generic") -> int:
        """登记一个后台任务 (顶栏/面板可见), 返回 job id。"""
        with self._job_lock:
            self._job_seq += 1
            jid = self._job_seq
            self.jobs.append({"id": jid, "name": name, "desc": desc or "",
                              "state": "running", "progress": 0,
                              "text": "", "kind": kind})
            # 只留最近 30 条, 免得长跑越堆越长
            if len(self.jobs) > 30:
                self.jobs = self.jobs[-30:]
        self._emit("status")
        return jid

    def job_progress(self, jid: int, progress: float = None, text: str = None) -> None:
        with self._job_lock:
            for j in self.jobs:
                if j["id"] == jid:
                    if progress is not None:
                        j["progress"] = int(max(0.0, min(100.0, float(progress))))
                    if text is not None:
                        j["text"] = str(text)
                    break
        self._emit("status")

    def job_finish(self, jid: int, ok: bool = True, note: str = "") -> None:
        with self._job_lock:
            for j in self.jobs:
                if j["id"] == jid:
                    j["state"] = "done" if ok else "error"
                    if note:
                        j["text"] = note
                    break
        self._emit("status")

    def job_stop(self, jid: int) -> None:
        """停止任务: 测速类走 test_cancel 真停; 其它类标记 stopping (协作式, 当前步骤结束后收尾)。"""
        with self._job_lock:
            target = next((j for j in self.jobs if j["id"] == jid), None)
        if not target or target["state"] != "running":
            return
        if target["kind"] == "test" and self.test_cancel is not None:
            self.test_cancel.set()
            self._log(f"正在停止后台任务「{target['name']}」…")
        else:
            target["state"] = "stopping"
            self._log(f"「{target['name']}」将在当前步骤结束后停止")
        self._emit("status")

    def jobs_snapshot(self) -> list:
        with self._job_lock:
            return [dict(j) for j in self.jobs]

    # ------------------------------------------------------------ 后台任务封装
    def _run_async(self, label: str, fn, name: str,
                   done=None, on_error: str = "!! {what}", register_job: bool = True) -> None:
        """把 fn 丢到 daemon 线程跑, 统一处理忙碌计数 / 异常日志 / 收尾回调。

        label    忙碌计数 +1 时前端显示的文案 ("启动中…"); 传 "" 则不加计数。
                 计数由本方法**独占**管理 (线程开跑 +1, 收尾 -1): 调用方不要再
                 自己 _busy(+1), 否则会多计一次、界面永远显示"忙碌"。
        fn       实际干活的可调用 (无参数)。异常统一记成错误日志, 不再裸 except。
        done     fn 之后的收尾回调 (无论成败): 里面通常做 kick_poll()/refresh 等。
        on_error 异常日志模板, {what} 会被替换成 "类型: 消息"。
        """
        def work():
            jid = None
            if register_job and label:
                jid = self.job_start(label, name)   # 进「后台任务」面板 (顶栏同步显示)
            if label:
                self._busy(+1, label)
            ok = True
            try:
                fn()
            except Exception as e:
                ok = False
                self._log(on_error.format(what=f"{type(e).__name__}: {e}"))
            finally:
                if label:
                    self._busy(-1)
                if jid is not None:
                    self.job_finish(jid, ok=ok)
                if done is not None:
                    try:
                        done()
                    except Exception as e:
                        self._log(f"!! 收尾失败: {type(e).__name__}: {e}")
        threading.Thread(target=work, daemon=True, name=name).start()

    # ------------------------------------------------------------ 状态读取 / 契约快照
    @staticmethod
    def _load_results() -> list[dict]:
        """读 latest 测速结果 (带 mtime 缓存, 上万条 JSON 不会每次都解析)。"""
        try:
            st = pc.RESULT_FILE.stat()
            key = (str(pc.RESULT_FILE), st.st_mtime_ns, st.st_size)
        except Exception:
            return []
        cache = getattr(Backend, "_results_cache", None)
        if cache and cache[0] == key:
            return cache[1]
        try:
            data = json.loads(pc.RESULT_FILE.read_text(encoding="utf-8"))
            rows = data.get("results", []) if isinstance(data, dict) else []
        except Exception:
            rows = []
        Backend._results_cache = (key, rows)
        return rows

    def _route_metrics(self, st: dict, route: str) -> tuple[int | None, float | None, list]:
        """当前线路的 (延迟ms, 速度mbps, 标签): state 的 route_*/best_* 优先, 再用结果文件兜底。"""
        best = str(st.get("best") or "")
        if route and route != best:
            dg, dh = st.get("route_delay_G"), st.get("route_delay_H")
            mbps = st.get("route_mbps")
            tags = st.get("route_tags") or []
        else:
            dg, dh = st.get("best_delay_G"), st.get("best_delay_H")
            mbps = st.get("best_mbps")
            tags = st.get("best_tags") or []
        ds = [pc.as_delay(x) for x in (dg, dh)]
        ds = [x for x in ds if x is not None]
        delay = min(ds) if ds else None
        if delay is None and route:
            for r in self._load_results():
                if str(r.get("name") or "") == route:
                    ss = [pc.as_delay(r.get("delay_G")), pc.as_delay(r.get("delay_H"))]
                    ss = [x for x in ss if x is not None]
                    delay = min(ss) if ss else None
                    if not tags:
                        tags = list(r.get("tags") or [])
                    if not mbps:
                        mbps = r.get("mbps") or None
                    break
        return delay, (float(mbps) if mbps else None), list(tags)

    def snapshot(self) -> dict:
        """契约 §3 的「状态快照」—— 前端 `_render()` 只读这一份 dict。"""
        st = load_state()
        mode = pt.get_select_mode()
        route = self.live_route or str(st.get("route") or "") or str(st.get("best") or "")
        delay, mbps, tags = self._route_metrics(st, route)
        # 快照兜底: 核心不在跑时, 即使 refresh_google 还没被调用, 也不返回旧结论
        # (否则用户看到的是上一轮"可达/不可达"对应一条已经死掉的线路)
        verdict = self._probe_verdict if self.core_running else None
        # 系统代理只读一次 (原来 is_global_on() + 取 server 各读一遍注册表)
        sp = get_system_proxy() or {}
        server = str(sp.get("server") or "")
        sp_on = bool(sp.get("enabled") and server.startswith("127.0.0.1"))
        return {
            "version": CONTRACT_VERSION,
            "core": {
                "running": bool(self.core_running),
                "route": route,
                "best": str(st.get("best") or ""),
                "tags": tags,
                "delay_ms": delay,
                "speed_mbps": mbps,
                "route_text": _route_text(st, route),
                "stats_text": _stats_text(st, route),
            },
            "google": {
                "verdict": verdict,
                "text": GOOGLE_TEXT.get(verdict, ""),
                "short": GOOGLE_SHORT.get(verdict, ""),
                "hint": GOOGLE_HINT.get(verdict, ""),
                "level": GOOGLE_LEVEL.get(verdict, "muted"),
            },
            "system_proxy": {"on": sp_on, "server": server},
            "autostart": _autostart_on(),
            "animation": _animation_on(),
            "mode": {"id": mode, "label": pt.MODE_LABELS.get(mode, mode),
                     "options": MODE_OPTIONS},
            "test": {
                "running": bool(self.test_running),
                "auto": bool(self.test_auto),
                "cancellable": bool(self.test_running),
                "queued": self.test_pending_args is not None,
                "progress": float(self.test_progress[0] or 0.0),
                "text": str(self.test_progress[1] or ""),
            },
            "speed": {
                "pending": pt.speed_running(),
                "fastest": str((self.speed_last or {}).get("fastest") or ""),
                "fastest_mbps": float((self.speed_last or {}).get("fastest_mbps") or 0.0),
                # 后台下载测速的实时进度: (-1,total,name)=第 i 个测完; (bytes,max,name)=单节点字节进度
                "progress": dict(self.speed_progress),
            },
            # 实时网速采样 (bytes/s): 轮询线程每 2s 采一次, 这里只回最近一次
            "traffic": dict(self.traffic_last or {"up": 0, "down": 0}),
            "fetch": {"running": bool(self.fetch_running)},
            "busy": {"count": int(self.busy_ops), "active": self.busy_ops > 0,
                     "label": self.busy_label},
            "launching": bool(self._launching),
            # 后台任务列表 (顶栏指示 + 「后台任务」面板)
            "jobs": self.jobs_snapshot(),
            # 可用节点数: 只数 ok 行。不能调 pick_speed_candidates(10**6) —— 那会对
            # 全部结果按延迟排序 (可达数千节点), 每 3s 轮询一次就把界面拖卡了。
            "node_count": sum(1 for r in self._load_results() if r.get("ok")),
        }

    def nodes(self, query: str = "", limit: int = 200) -> list[dict]:
        """契约 §3 的「线路列表」: [{'name','delay_ms','site','speed','current'}]。

        query: 子串过滤 (忽略大小写); limit: 最多返回多少行 (按当前选线模式排序后的前 N 条)。
        结果按 (查询, 选线模式, 测速结果文件指纹) 缓存: 切回原排序/重复打开弹窗直接命中,
        只有真的重新测速 (结果文件变) 才重算 —— "默认先缓存起来"。
        """
        q = (query or "").strip().lower()
        try:
            fst = pc.RESULT_FILE.stat()
            rkey = (fst.st_mtime_ns, fst.st_size)
        except Exception:
            rkey = None
        key = (q, pt.get_select_mode(), rkey)
        cache = self._nodes_cache
        if cache and cache[0] == key:
            rows = cache[1]
            return rows[:limit] if limit else rows
        try:
            local = load_proxies()
        except Exception:
            local = []
        stt = load_state()
        cur = self.live_route or str(stt.get("route") or "") or str(stt.get("best") or "")
        rows = gui_presenter.route_rows(self._load_results(), local, cur,
                                        q, pt.get_select_mode())
        self._nodes_cache = (key, rows)
        return rows[:limit] if limit else rows

    # ------------------------------------------------------------ 轮询: 核心存活 / 实际线路
    def _poll_core(self):
        """后台轮询: 每 3 秒查一次核心是否在线 + 实际生效线路 (界面线程不做 HTTP)。

        `_poll_tick.wait(3)` 可被 kick_poll() 提前唤醒 —— 刚启动/停止/换线后不必干等 3 秒;
        退出条件用 `_closing.is_set()` (threading.Event 对象本身恒为真, 不能直接 if)。
        """
        while not self._closing.is_set():
            try:
                running = core_running()
            except Exception:
                running = False
            live = ""
            if running:
                try:
                    live = current_route()
                except Exception:
                    live = ""
            changed = running != self.core_running or live != self.live_route
            self.core_running = running
            self.live_route = live
            # 网速采样: 核心在线时每轮 (3s) 取一次瞬时 up/down (bytes/s)。
            # 只在采样成功或核心刚下线时才发 status —— 平时 3 秒一发会把 UI
            # 刷成秒表, 也没必要 (速度数字在 poll 间隙本来就冻结)。
            traffic = {"up": 0, "down": 0}
            if running:
                t = traffic_snapshot()
                if t is not None:
                    traffic = t
            elif self.traffic_last and (self.traffic_last.get("up") or self.traffic_last.get("down")):
                pass  # 核心下线: 保留 0 值下发一次 (下方 changed 逻辑覆盖)
            t_changed = traffic != (self.traffic_last or {})
            self.traffic_last = traffic
            if changed:
                # 运行态/实际线路变了 → 立刻作废并重探 Google (不等 8s 定时);
                # 只发 status 会让顶部继续挂着上一轮的"可达/不可达"。
                self.refresh_google()
            elif t_changed:
                self._emit("status")
            # 抓取看门狗: 免费源挂死时不能让界面永远"处理中" (每 3s 轮询顺带检查)
            try:
                self._watch_fetch_timeout()
            except Exception:
                pass
            # 结果文件被外部改动 (如命令行 windoworld-cli test) → 缓存作废并刷新
            try:
                self._check_result_changed()
            except Exception:
                pass
            # 封禁表变化 (测速汇总删节点 / 人工恢复) → 同样作废旧缓存并刷新
            try:
                bst = pc.BAN_FILE.stat()
                bk = (bst.st_mtime_ns, bst.st_size)
            except Exception:
                bk = None
            if bk != self._ban_key:
                self._ban_key = bk
                self._nodes_cache = None
                self._emit("status")
            self._poll_tick.wait(3)
            self._poll_tick.clear()

    def _check_result_changed(self) -> bool:
        """测速结果文件变了 (本进程测速或外部命令行测速都会写它) → 节点缓存作废。

        前后端共用同一份 RESULT_FILE: 命令行测完速, 界面列表要立刻能反映,
        而不是继续吃自己缓存里的旧排序。
        """
        try:
            fst = pc.RESULT_FILE.stat()
            rk = (fst.st_mtime_ns, fst.st_size)
        except Exception:
            rk = None
        if rk == self._result_key:
            return False
        self._result_key = rk
        self._nodes_cache = None
        self._emit("status")
        return True

    def kick_poll(self) -> None:
        """让轮询线程立刻再查一次 (刚启动/停止/切线路后来一发)。"""
        self._poll_tick.set()

    def close(self) -> None:
        """关窗前叫停后台 (取消测速/后台下载测速, 轮询线程退出, 关闭 CLI 控制面)。"""
        self._closing.set()
        self._poll_tick.set()
        self.stop_control()

    # ------------------------------------------------------------ CLI 控制面 (本机信箱)
    def start_control(self) -> None:
        """开启命令行→界面的本机控制通道 (runtime/ctl/inbox ↔ runtime/ctl/done)。

        有头模式运行时, `windoworld-cli --gui ...` 把命令投进 inbox, 由这里的
        轮询线程分派到既有的 cmd_* —— 前后端操作同一套后端状态机 (用户要求
        "同时接受前端和后端的控制"), 不再两边各写各的盘、各起各的核心。
        """
        self._ctl_enabled = True
        try:
            ctl_dir = pc.RUNTIME / "ctl"
            (ctl_dir / "inbox").mkdir(parents=True, exist_ok=True)
            (ctl_dir / "done").mkdir(parents=True, exist_ok=True)
            _ctl_touch(self)
        except Exception as e:
            log(f"控制面初始化失败: {e}")
            return
        if getattr(self, "_ctl_thread", None) is not None:
            return
        t = threading.Thread(target=self._ctl_loop, name="backend-ctl", daemon=True)
        self._ctl_thread = t
        t.start()
        log("✓ 命令行控制面已开启 (windoworld-cli --gui 可指挥本界面)")

    def stop_control(self) -> None:
        """关闭控制面: 标记 enabled=false, 轮询线程下一轮自行退出。"""
        if not self._ctl_enabled and getattr(self, "_ctl_thread", None) is None:
            return
        self._ctl_enabled = False
        try:
            pc._write_json(pc.RUNTIME / "gui_ctl.json",
                           {"enabled": False, "pid": os.getpid()})
        except Exception:
            pass

    def _ctl_dispatch(self, req: dict) -> dict:
        """执行一条控制请求; 全部走既有 cmd_* (与界面按钮同一入口)。"""
        cmd = str(req.get("cmd") or "")
        a = dict(req.get("args") or {})
        try:
            if cmd == "test":
                self.cmd_test(remount=True, force=True)
            elif cmd == "fetch":
                self.cmd_fetch_and_test()
            elif cmd == "start":
                if not core_running():
                    self.cmd_toggle_power()
            elif cmd == "stop":
                if core_running():
                    self.cmd_toggle_power()
            elif cmd == "route_use":
                self.cmd_select_node(str(a.get("name") or ""))
            elif cmd == "launch_app":
                self.cmd_launch_app(str(a.get("exe") or ""))
            elif cmd == "close_app":
                self.cmd_close_app(str(a.get("exe") or ""))
            elif cmd == "global":
                self.cmd_global(bool(a.get("on")))
            else:
                return {"ok": False, "msg": f"未知命令: {cmd}"}
            return {"ok": True, "msg": f"已在界面侧受理: {cmd}"}
        except Exception as e:
            return {"ok": False, "msg": f"{type(e).__name__}: {e}"}

    def _ctl_loop(self) -> None:
        """每 1s 扫 inbox: 未回执的请求执行并写 done/<同名>。顺带给心跳换 mtime。"""
        inbox = pc.RUNTIME / "ctl" / "inbox"
        done_dir = pc.RUNTIME / "ctl" / "done"
        while self._ctl_enabled:
            try:
                for f in sorted(inbox.glob("*.json")):
                    if (done_dir / f.name).exists():
                        continue
                    try:
                        req = json.loads(f.read_text(encoding="utf-8"))
                    except Exception:
                        req = {}
                    res = self._ctl_dispatch(req)
                    res["at"] = time.strftime("%Y-%m-%d %H:%M:%S")
                    try:
                        pc._write_json(done_dir / f.name, res)   # 原子写: 避免半截回执被读
                    except Exception:
                        pass
                _ctl_touch(self)
            except Exception:
                pass
            time.sleep(1.0)
        if self.test_cancel is not None:
            self.test_cancel.set()
        try:
            pt.cancel_speed(wait=False)
        except Exception:
            pass

    # ------------------------------------------------------------ Google 三态探测
    def refresh_google(self) -> None:
        """让后端按需发起一次 Google 可达探测 (三态 + 序号: 过期结果丢弃)。

        * ok / fail / timeout 三态, timeout 是"未确定" → 前端不得显示"不可达"
        * 测速进行中不探测 (核心在重载配置/满载, 容易超时误判)
        * 线路变了 (换线/切模式/核心重启) → 旧结论作废, 立刻重探
        * 核心没在跑 → 结论清空 (未检测)

        全程持 _probe_lock: 轮询线程 (发现停机/换线) 与界面定时可能同时进来,
        序号/在途标记必须原子, 否则会出现"旧探测把新结论盖掉"的竞争。
        """
        with self._probe_lock:
            self._refresh_google_locked()

    def _refresh_google_locked(self) -> None:
        """refresh_google 的实现 (调用方需持有 _probe_lock)。"""
        if not self.core_running:
            changed = (self._probe_verdict is not None or self._probe_route is not None
                       or self._probe_inflight is not None)
            self._probe_seq += 1
            self._probe_inflight = None
            self._probe_verdict = None
            self._probe_route = None
            if changed:
                self._emit("status")
            return
        if self.test_running:
            return
        if self._probe_route != self.live_route:
            self._probe_route = self.live_route
            self._probe_verdict = None
            self._probe_seq += 1
            self._probe_inflight = None
            self._emit("status")
        if self._probe_inflight is not None:
            return
        self._probe_seq += 1
        token = self._probe_seq
        self._probe_inflight = token

        def ping():
            # 后台真探测 Google (三态): 过期结果 (token != _probe_seq, 期间切过线)
            # 直接丢弃, 只有最新一次探测的结论才落 _probe_verdict。
            try:
                verdict = probe_google_via_proxy(MIXED_PORT, attempts=2, timeout=6.0)
            except Exception:
                verdict = PROBE_TIMEOUT
            with self._probe_lock:
                if token != self._probe_seq:
                    return                  # 过期 (线路已切换/已重置) → 丢弃
                self._probe_inflight = None
                self._probe_verdict = str(verdict)
            self._emit("status")
            # 运行中发现 Google 明确不可达 → 自动换一条能出网的线 (仅非手动选线)
            if verdict == PROBE_FAIL:
                self._maybe_auto_switch_on_bad_exit()

        threading.Thread(target=ping, daemon=True, name="google-probe").start()

    def _maybe_auto_switch_on_bad_exit(self):
        """运行中探测到 Google 明确不可达 → 后台自动换线。

        只在**非用户手动选线**时动作 (手动选的那条不该被夺权); 60 秒冷却防抖,
        避免线路抖动时在线路间来回切。复用 proxy_test 的出网复核与换线逻辑。
        """
        now = time.time()
        if self.test_running or self._auto_switching:
            return
        if now - self._last_auto_switch < 60.0:
            return
        try:
            if load_state().get("manual"):
                return
        except Exception:
            pass
        self._auto_switching = True
        self._last_auto_switch = now
        self._log("!! Google 明确不可达 —— 尝试自动换到能出网的线路…")

        def work():
            try:
                names = [p["name"] for p in load_proxies()]
                ok, route = pt.failover_unreachable(names=names, log_fn=self._log)
                if ok and route:
                    self.live_route = str(route)
                    self._log(f"✓ 已自动换到可出网线路: {str(route)[:44]}")
                else:
                    self._log("!! 没有确认可出网的候选线路, 保持现状")
            except Exception as e:
                self._log(f"!! 自动换线失败: {type(e).__name__}: {e}")
            finally:
                self._auto_switching = False
                self.refresh_google()

        threading.Thread(target=work, daemon=True,
                         name="backend-exit-failover").start()

    # ------------------------------------------------------------ 自动回归
    #: 回归报告落盘位置 (动态引用 pc.RUNTIME, 测试重定向后跟着走)
    REGRESSION_FILE = "regression_report.json"

    def _regression_path(self) -> Path:
        return Path(pc.RUNTIME) / self.REGRESSION_FILE

    def run_regression(self, auto: bool = False) -> dict:
        """完整回归: 每轮测速完成后自动跑, 检查"列表能不能刷出来/连接能不能连/展示是否正常"。

        检查项 (全部只读, 不改变任何状态):
        1. nodes_list   节点列表非空且能正常生成行 (前端列表数据源)
        2. snapshot     契约快照字段完整 (前端展示数据源, 缺字段=展示会崩)
        3. core         核心进程在跑
        4. route        当前线路有值且在节点表里
        5. proxy        经代理出网探测 (Google 三态, 复用 probe_google_via_proxy)
        6. system_proxy 系统代理开启 (提示级, 不算失败)

        结果写 runtime/regression_report.json, 逐项写日志; 全绿打 ✓ 汇总行,
        有红打 !! 汇总行。auto=True 时静默跑 (只在有问题时多说话)。
        """
        checks: list[dict] = []

        def add(name: str, ok: bool, detail: str, warn: bool = False) -> None:
            checks.append({"name": name, "ok": bool(ok) and not warn,
                           "warn": warn, "detail": detail})

        # 1. 节点列表
        try:
            rows = self.nodes(limit=0)
            total = sum(1 for r in self._load_results() if r.get("ok"))
            if rows and total:
                add("nodes_list", True, f"{total} 个可用节点, 列表可生成 ({len(rows)} 行)")
            elif total:
                add("nodes_list", True, f"{total} 个可用节点 (列表行按排序生成)")
            else:
                add("nodes_list", False, "没有可用节点 —— 列表会是空的")
        except Exception as e:
            add("nodes_list", False, f"列表生成异常: {type(e).__name__}: {e}")

        # 2. 契约快照 (前端展示数据源)
        try:
            snap = self.snapshot()
            missing = [k for k in ("core", "google", "system_proxy", "autostart",
                                   "mode", "test", "speed", "traffic", "node_count")
                       if k not in snap]
            if missing:
                add("snapshot", False, f"快照缺字段: {', '.join(missing)}")
            else:
                add("snapshot", True, "快照字段完整 (前端展示数据源正常)")
        except Exception as e:
            add("snapshot", False, f"快照生成异常: {type(e).__name__}: {e}")

        # 3. 核心
        try:
            running = core_running()
        except Exception:
            running = False
        add("core", running, "核心进程在跑" if running else "核心未运行 (代理连接会失败)")

        # 4. 当前线路
        st = load_state()
        route = self.live_route or str(st.get("route") or "") or str(st.get("best") or "")
        ok_names = {r.get("name") for r in self._load_results() if r.get("ok")}
        if route:
            in_list = route in ok_names
            add("route", in_list,
                f"当前线路: {route[:44]}" + ("" if in_list else "  (不在可用节点表里, 建议重新测速)"),
                warn=not in_list)
        else:
            add("route", False, "没有当前线路 (未选线)")

        # 5. 经代理出网 (只在核心在跑时探; 复用 Google 探测, 2 次×6s)
        if running:
            try:
                verdict = probe_google_via_proxy(MIXED_PORT, attempts=2, timeout=6.0)
            except Exception as e:
                verdict = PROBE_TIMEOUT
                add("proxy", False, f"出网探测异常: {type(e).__name__}: {e}")
            if verdict == PROBE_OK:
                add("proxy", True, "经代理出网正常 (Google HTTP 204)")
            elif verdict == PROBE_FAIL:
                add("proxy", False, "经代理出网明确失败 (连接被重置/HTTP 异常)")
            else:
                add("proxy", False, "出网探测超时 (未确定; 线路可能慢, 不一定是断)")

        # 6. 系统代理 (提示级)
        try:
            sp = get_system_proxy() or {}
            on = bool(sp.get("enabled") and str(sp.get("server") or "").startswith("127.0.0.1"))
        except Exception:
            on = False
        add("system_proxy", True,
            "系统代理已挂到本机端口" if on else "系统代理未开启 (全局模式用户自行开关)",
            warn=not on)

        passed = sum(1 for c in checks if c["ok"])
        warned = sum(1 for c in checks if c.get("warn"))
        failed = [c for c in checks if not c["ok"]]
        report = {
            "at": time.strftime("%Y-%m-%d %H:%M:%S"),
            "trigger": "auto" if auto else "manual",
            "passed": passed, "warned": warned, "failed": len(failed),
            "checks": checks,
        }
        try:
            self._regression_path().write_text(
                json.dumps(report, ensure_ascii=False, indent=1), encoding="utf-8")
        except Exception:
            pass
        # 日志叙事: auto 时全绿只报一行; 有红逐条说
        if failed:
            self._log(f"!! 自动回归: {passed} 项通过, {len(failed)} 项异常:")
            for c in failed:
                self._log(f"   ✗ {c['name']}: {c['detail']}")
        else:
            tail = f", {warned} 项提示" if warned else ""
            self._log(f"✓ 自动回归通过: {passed} 项检查全部正常{tail}")
            if not auto:
                for c in checks:
                    self._log(f"   ✓ {c['name']}: {c['detail']}")
        self._emit("status")
        return report

    def tick(self) -> None:
        """前端定时 (几秒一次) 调: 需要时发起一次 Google 探测 (探测有 inflight 去重)。"""
        self.refresh_google()

    # ------------------------------------------------------------ 命令: 启动 / 停止 / 全局代理
    def cmd_start(self) -> None:
        """启动代理 (或重载核心): 用 resolve_start_route 选线 → 挂载 → 三态出网复核。"""
        with self._state_lock:
            busy = self.busy_ops > 0
        if busy:
            self._log("正在处理上一个操作, 请稍候…")
            return
        self._run_async("启动中…", self._do_start, "backend-start",
                        done=self.kick_poll, on_error="!! 启动失败: {what}")

    def _do_start(self) -> None:
        """启动/重载核心并按「启动选线规则」挂好线路 (cmd_start 与 cmd_global 的开场共用)。

        顺序: resolve_start_route 选线 → 写配置并 apply_config (重载) → 切 BEST/PROXY 组 →
        标记本轮已挂载 → 三态出网复核 (ok/fail/timeout: 只有 fail 才换线, timeout 不换)。
        """
        proxies = load_proxies()
        if not proxies:
            self._emit("msg", "没有可用节点，先运行 python fetch_nodes.py 抓取节点")
            return
        names = [p["name"] for p in proxies]
        best, pend_id = pt.resolve_start_route(names)
        if not best:
            best = names[0]
        with CORE_LOCK:
            ok_mnt = ensure_mounted_full(proxies, best, pend_id=pend_id,
                                         log_fn=self._log)
            if not ok_mnt:
                self._log("!! 核心启动失败")
                return
        # 启动后的出网复核 (三态): ok 正常 / timeout 未确定(不换线) / fail 才换线
        verdict = None
        try:
            r_exit = pt.verify_exit_failover(log_fn=self._log, names=names)
            verdict = r_exit.get("verdict")
            if verdict == PROBE_OK and r_exit.get("switched"):
                best = r_exit.get("route") or best
        except Exception as e:
            self._log(f"!! 出网复核失败: {type(e).__name__}: {e}")
        if verdict == PROBE_OK:
            self._log(f"✓ 代理已启动 127.0.0.1:{MIXED_PORT} (系统代理未改动)")
            self._log(f"  线路: {best}  Google 可达")
        elif verdict == PROBE_TIMEOUT:
            self._log(f"⚠ 代理已启动 127.0.0.1:{MIXED_PORT}, 但 Google 出网探测超时 (未确定)")
            self._log(f"  线路: {best} —— 这不代表不可达, 稍后会自动重新探测; 也可点「拉取测速」")
        elif verdict == PROBE_FAIL:
            self._log(f"⚠ 代理已启动但当前线路确定不通 127.0.0.1:{MIXED_PORT}  线路: {best}")
            self._log("  建议点「拉取测速」重新选一条")
        else:
            self._log(f"✓ 代理已启动 127.0.0.1:{MIXED_PORT} (系统代理未改动)  线路: {best}")
        if ok_mnt:
            # 挂载成功即视为在跑: 启动后立即探测时端口可能还没监听,
            # 那次假阴性会把界面打成"未加速"(用户于是再点一次启动 → 状态乱跳)
            self.core_running = True
        else:
            self.core_running = bool(core_running())
        self.live_route = best      # best 已包含出网复核自动换线后的结果
        self.refresh_google()

    def cmd_stop(self) -> None:
        """关闭代理: 关系统代理 + 停核心。"""
        with self._state_lock:
            busy = self.busy_ops > 0
        if busy:
            self._log("正在处理上一个操作, 请稍候…")
            return

        result = {"stopped": False}

        def work():
            try:
                set_system_proxy(False)
            except Exception as e:
                self._log(f"!! 恢复系统代理失败: {type(e).__name__}: {e}")
            try:
                result["stopped"] = bool(stop_core())
            except Exception as e:
                self._log(f"!! 停止核心失败: {type(e).__name__}: {e}")
            if result["stopped"]:
                self._log("✓ 已关闭代理 (系统代理已恢复)")
            else:
                self._log("!! 系统代理已恢复, 但核心进程未能结束 (可能缺少权限), "
                          "可在任务管理器里手动结束 mihomo.exe")

        def done():
            # 以"再查一次真实状态"为准: 单次 stop_core 的返回值分不清
            # "没停成"和"本来就没在跑" —— 界面不能因此报错状态
            try:
                self.core_running = bool(core_running())
            except Exception:
                self.core_running = bool(result["stopped"])
            if result["stopped"]:
                self.live_route = ""
            self.refresh_google()
            self.kick_poll()

        self._run_async("停止中…", work, "backend-stop", done=done,
                        on_error="!! 关闭代理失败: {what}")

    def cmd_toggle_power(self) -> None:
        """主电源按钮: 按**当前真实状态**决定开还是关 (缓存可能滞后几秒)。

        判断放后台线程: core_running() 是 HTTP 往返, 在界面线程做会卡住窗口;
        判断完再调 cmd_start/cmd_stop (此时 busy=0, 不会被"上一个操作"挡掉);
        _power_inflight 防连点。
        """
        with self._state_lock:
            if self._power_inflight:
                return
            self._power_inflight = True

        def decide():
            try:
                running = bool(core_running())
            except Exception:
                running = self.core_running
            with self._state_lock:
                self._power_inflight = False
            if running:
                self.cmd_stop()
            else:
                self.cmd_start()

        threading.Thread(target=decide, daemon=True,
                         name="backend-power-decide").start()

    def cmd_global(self, on: bool) -> None:
        """开/关 Windows 系统(全局)代理。开启前若核心没在跑, 先按启动流程把核心拉起来。

        (是否要弹确认框是**前端**的事 —— 前端确认后再调本命令。)
        """
        if self.busy_ops:
            self._log("正在处理上一个操作, 请稍候…")
            return

        def work():
            if on and not core_running():
                self._do_start()
                if not core_running():
                    self._log("!! 核心启动失败, 未开启全局代理")
                    return
            set_system_proxy(bool(on))
            self._log("✓ 全局代理已开启 (原设置已备份)" if on
                      else "✓ 全局代理已关闭 (原设置已恢复)")

        self._run_async("设置全局代理…", work, "backend-global",
                        done=self.kick_poll, on_error="!! 切换全局代理失败: {what}")

    # ------------------------------------------------------------ 命令: 抓取 / 测速 / 取消 / 排队
    def _preflight_old_nodes(self) -> None:
        """拉新节点【之前】先拿现有可用节点做一次轻量存活扫描 (84 节点×2 站 ≈ 秒级)。

        目的 (用户拍板的顺序): 先确认旧节点哪些还活着, 把连不上的按 record_results
        规则累计失败 (连续 2 次进失效表并 ban), 再让 load_proxies(include_dead=False)
        把它们挡在候选之外 —— 然后才去抓新节点补充, 避免新旧混在一起盲测 15 分钟。
        """
        try:
            import proxy_common as pc
            import proxy_test as pt
            proxies = pc.load_proxies(include_dead=False)      # 已判死的直接不再浪费探测
            if not proxies:
                return
            names = [p["name"] for p in proxies]
            idents = {p["name"]: pc.proxy_identity(p) for p in proxies}
            self._set_busy_label("检查现有节点…")
            res = pt.test_delay_batch(names, workers=pt.FAST_WORKERS, timeout_ms=5000,
                                      progress=None, cancel=None, identities=idents)
            st = pc.record_results(res)
            alive = sum(1 for r in res if r.get("ok"))
            self._log(f"旧节点预检: {alive}/{len(res)} 可用;"
                      f" 新拉黑 {st.get('newly_banned', 0)} 个, 恢复 {st.get('recovered', 0)} 个")
        except Exception as e:
            # 预检失败不能拖垮主流程: 留痕后继续原有抓取+测速
            self._log(f"(旧节点预检跳过: {type(e).__name__}: {e})")

    def cmd_fetch_and_test(self) -> None:
        """「拉取测速」按钮: 抓最新节点 → 测速选优并挂载。

        测速进行中再点 → 与顶部测速同一语义 (自动测速→排队重测; 用户测速→取消)。
        正在抓取时重复点 → 忽略 (不叠第二个抓取)。
        """
        if self.test_running:
            self.cmd_test_click()
            return
        with self._state_lock:
            if self.fetch_running or (self.busy_ops and not self.test_running):
                # 别的操作在忙 (抓取中 / 启动 / 停止) → 不叠加
                self._log("正在拉取节点…" if self.fetch_running
                          else "正在处理上一个操作, 请稍候…")
                return
            self.fetch_running = True
            self._fetch_gen += 1            # 新一轮抓取代次: 旧线程的收尾随之失效

        def work():
            # ① 先验旧: 现有节点哪些还能用先摸清, 连不上的按规则累计/拉黑 (见 _preflight_old_nodes)
            self._preflight_old_nodes()
            # ② 再抓新节点补充
            self._log("开始抓取节点…")
            from fetch_nodes import run_fetch
            from auto_tasks import mark_fetched_today
            def prog(m):
                self._log(m)
                # 逐源进度上屏: 胶囊从固定一句话变成「抓取节点: freeclashnode…」,
                # 慢而长的抓取看得出在推进 (用户报障"卡死在处理中")
                if isinstance(m, str) and m.startswith("抓取: "):
                    tail = m[len("抓取: "):]
                    self._set_busy_label("抓取节点: " + tail[:12])
            stats = run_fetch(days=5, max_articles=2, outdir=str(pc.ROOT / "output"),
                              log_fn=prog)
            n = stats.get("_total_uris", 0)
            if n:
                mark_fetched_today()
            self._log(f"抓取完成: {n} 个 URI / {stats.get('_clash_nodes', 0)} 个 Clash 节点")

        gen = self._fetch_gen
        def done():
            if gen != self._fetch_gen:
                self._log("(抓取已被超时接管, 跳过收尾, 避免重复接力)")
                return
            self.fetch_running = False
            self._emit("nodes")
            # 抓完接着测速 (抓取失败也测一次: 可能本地已有节点)
            self.cmd_test(remount=True, force=True)

        self._run_async("拉取节点中…", work, "backend-fetch", done=done,
                        on_error="!! 抓取异常: {what}")

    def _cancel_or_queue(self) -> None:
        """测速进行中用户又点测速按钮: 启动自动测速 → 排队重测 (不取消, 保护自动测速);
        用户自己发起的测速 → 取消。两个测速按钮共用这一条规则。"""
        if self.test_auto:
            self._queue_retest()
        else:
            self.cmd_cancel_test()

    def cmd_test_click(self) -> None:
        """测速按钮的「切换」语义: 没在测 → 测速; 在测 → 排队(自动)/取消(用户)。"""
        if self.test_running:
            self._cancel_or_queue()
        else:
            self.cmd_test(remount=True)

    def cmd_retest_click(self) -> None:
        """「⟳ 重新测速」: 重新测速并用最新结果强制顶替当前线路 (force)。"""
        if self.test_running:
            self._cancel_or_queue()
            return
        self.cmd_test(remount=True, force=True)

    def cmd_cancel_test(self) -> None:
        """取消当前测速 (取消后线路与测速结果保持原样)。"""
        if self.test_cancel is not None:
            self.test_cancel.set()
            self._log("正在取消测速…")
            self._emit("status")

    def _queue_retest(self) -> None:
        """自动测速进行中用户又点了测速: **不取消**自动测速, 记下"结束后立刻再测一轮"。

        记在 test_pending_args, 本轮 finally 里看它 → 立刻接力发起新一轮 (force+remount)。
        """
        self.test_pending_args = {"remount": True, "force": True}
        self._log("自动测速进行中 —— 不取消它; 本轮结束后会立即重新测速并切到最新最优…")
        self._emit("status")

    def _log_test_success(self, s: dict, remount: bool, force: bool) -> str:
        """测速成功的日志叙事 (从 cmd_test.work 抽出, 只读 summary + 写 live_route)。

        返回本轮完成文案 (给 finally 的进度条用): 默认 "测速完成",
        后台下载测速还在跑时是 "测速完成 (线路已生效) · 后台下载测速中…"。
        """
        mlabel = pt.MODE_LABELS.get(s.get("select_mode") or pt.get_select_mode(), "")
        self._log(f"✓ 测速完成: 最优 {s.get('best', '')[:44]}  "
                  f"(选线模式: {mlabel})  谷歌通 {s.get('google_ok', 0)}  "
                  f"GitHub通 {s.get('github_ok', 0)}  双通 {s.get('both_ok', 0)}")
        new_route = str(s.get("route") or s.get("best") or "")
        if new_route:
            self.live_route = new_route
        fin_text = "测速完成"
        if s.get("speed_pending"):
            fin_text = "测速完成 (线路已生效) · 后台下载测速中…"
        if remount:
            verdict = s.get("exit_verdict")
            if s.get("mounted"):
                self._log(f"✓ 当前线路已自动切到最优: {s.get('best', '')[:44]}")
                if verdict == PROBE_TIMEOUT:
                    self._log("… 出网探测超时 (未确定): 这不代表 Google 不可达, "
                              "线路保持不动, 稍后会自动重新探测")
                elif (verdict == PROBE_OK and s.get("route")
                      and s.get("route") != s.get("best")):
                    self._log("✓ 真实出网复核: 测速最优实际出网不通, 已自动换到 "
                              f"{str(s.get('route'))[:44]}")
                elif verdict == PROBE_FAIL:
                    self._log("!! 测速选出的最优线路真实出网不通 (Google/GitHub 明确失败), "
                              "候选线路也没能出网; 可再点「重新测速」")
            else:
                self._log("!! 最优线路未能挂载 (核心未运行或 API 拒绝), 请手动重试")
        if force and remount:
            self._remount_latest()
        return fin_text

    def _log_test_failure(self, res: dict) -> None:
        """测速失败/取消/异常收尾的日志叙事 (从 cmd_test.work 抽出)。"""
        self._log(f"测速结束: {res.get('error') or '完成'}")
        if res.get("error") == "所有节点均不可用":
            st = load_state()
            if st.get("best"):
                self._log(f"(保留上次选中的线路: {str(st['best'])[:44]})")
        elif res.get("cancelled"):
            self._log("(已取消, 线路与测速结果保持原样)")

    def cmd_test(self, remount: bool = True, force: bool = False, auto: bool = False,
                 wait_done: threading.Event | None = None) -> None:
        """后台测速: 延迟 → 按选线模式选最优并挂载 → 三态出网复核 → 后台测下载速度。

        remount=True  测完把本轮最优挂到 BEST/PROXY
        force=True    测完再按最新结果强制重挂 (「重新测速」语义)
        auto=True     启动自动测速: 用户再点测速按钮 = 排队重测, 不会把它取消
        wait_done     完成通知 Event (显式传入): 测速结束/被拒绝时 set()。
                      启动流程用它等待首轮测速; 不传则不影响任何等待方。
        """
        if self.test_running:
            if not auto and self.test_pending_args is None:
                self.test_pending_args = {"remount": remount, "force": force}
                self._log("测速已在进行中 —— 本轮结束后会立即再测一轮")
            if wait_done is not None:
                wait_done.set()
            return
        self.test_running = True
        self.test_auto = bool(auto)
        self.test_cancel = threading.Event()
        self.test_progress = (0.0, "测速准备中…")
        self._busy(+1, "自动测速中…" if auto else "测速中…")
        test_jid = self.job_start("自动测速" if auto else "测速", kind="test")

        def prog(done, total, alive):
            pct = done / max(total, 1) * 100
            self.test_progress = (pct, f"测速中 {done}/{total} 任务  已存活 {alive} 个节点")
            self.job_progress(test_jid, pct, self.test_progress[1])
            self._emit("testprog", pct, self.test_progress[1])

        def speed_prog(bytes_done, max_bytes, name):
            # 后台下载测速进度: bytes_done<0 → 单节点测完 (idx 推进); 否则是字节进度
            sp = self.speed_progress
            if bytes_done < 0:
                sp["idx"] = int(sp.get("idx") or 0) + 1
                sp["name"] = name
                sp["bytes"] = 0
                sp["max"] = 0
            else:
                sp["bytes"] = int(bytes_done)
                sp["max"] = int(max_bytes)
                sp["name"] = name
            sp.setdefault("idx", 0)
            sp["total"] = max(sp.get("total") or 0, int(sp.get("idx") or 0))
            self._emit("status")

        log_fn = lambda m: self._emit("log", m)
        cancel = self.test_cancel

        def work():
            fin_text = "测速完成"
            try:
                res = pt.run_test(limit=0, workers=pt.FAST_WORKERS, timeout_ms=5000, top=10,
                                  do_speed=True, alive_only=False, progress=prog,
                                  cancel=cancel, log_fn=log_fn, mount=remount,
                                  verify_exit=bool(remount), speed_progress=speed_prog)
                if res.get("ok"):
                    fin_text = self._log_test_success(res.get("summary", {}), remount, force)
                else:
                    self._log_test_failure(res)
            except Exception as e:
                self._log(f"!! 测速异常: {type(e).__name__}: {e}")
            finally:
                self.test_running = False
                self.test_auto = False
                if wait_done is not None:
                    wait_done.set()
                self.test_progress = (0.0 if cancel.is_set() else 100.0,
                                      fin_text if not cancel.is_set() else "已取消")
                self._emit("testprog", self.test_progress[0], self.test_progress[1])
                self.job_finish(test_jid, ok=not cancel.is_set(),
                                note=self.test_progress[1])
                self._busy(-1)
                self.refresh_google()
                self._emit("status")
                self._emit("nodes")
                self.kick_poll()
                # 自动回归: 每轮测速/抓取完成后跑一遍完整回归 (列表/连接/前端展示)
                if not cancel.is_set():
                    self.run_regression(auto=True)
                pending = self.test_pending_args
                self.test_pending_args = None
                if pending:
                    self.cmd_test(remount=bool(pending.get("remount", True)),
                                  force=bool(pending.get("force", True)))

        threading.Thread(target=work, daemon=True, name="backend-test").start()

    def _remount_latest(self) -> None:
        """用最新一轮测速结果重挂最优线路 (「重新测速」的 force 语义)。"""
        try:
            ok, name = pt.remount_latest_best(log_fn=self._log)
        except Exception as e:
            self._log(f"!! 重挂最新最优失败: {type(e).__name__}: {e}")
            return
        if ok:
            save_state({"route": name, "manual": False,
                        "route_at": time.strftime("%Y-%m-%d %H:%M:%S")})
            self.live_route = name
            self._emit("status")
            self._emit("nodes")

    # ------------------------------------------------------------ 命令: 选线模式 / 手动选线路
    def cmd_set_mode(self, mode: str) -> None:
        """切换选线模式 (延迟最低 / 访问最快 / 下载最快): 存 state + 按最新结果重选并挂载。"""
        mode = str(mode or "").strip().lower()
        if mode not in pt.SELECT_MODES:
            self._emit("msg", f"未知的选线模式: {mode or '(空)'}")
            return
        try:
            pt.set_select_mode(mode)          # 同步落盘: 前端立刻能读到新状态
        except Exception:
            pass
        self._emit("status")

        def work():
            info = pt.apply_select_mode(mode, log_fn=self._log)
            if info.get("error"):
                self._emit("msg", str(info["error"]))
                return
            if info.get("best"):
                self.live_route = info.get("route") or info.get("best") or self.live_route
            # 「下载最快」需要速度数据: 还没有就后台补测 (不阻塞, 不影响当前线路)
            if mode == "download" and info.get("best") and not pt.speed_running():
                rows = self._load_results()
                if rows and not any(r.get("mbps") for r in rows):
                    try:
                        data = json.loads(pc.RESULT_FILE.read_text(encoding="utf-8"))
                        rid = str(data.get("result_id") or data.get("updated_at") or "")
                        if pt.spawn_speed_phase(rid, top=10, log_fn=self._log):
                            self._log("尚无下载速度数据 → 已在后台补测 (不影响当前线路)")
                    except Exception:
                        pass

        def done():
            self.refresh_google()
            self._emit("status")
            self._emit("nodes")

        self._run_async("", work, "backend-mode", done=done,
                        on_error="!! 切换选线模式失败: {what}")

    def cmd_select_node(self, name: str) -> None:
        """手动选线路: 切 BEST/PROXY → state.route(manual) + 该线路的 route_* 实测字段。"""
        name = str(name or "")
        if not name:
            return

        def work():
            ok = set_group("BEST", name)
            if ok:
                ok = set_group("PROXY", "BEST")
            if ok:
                # 一次 save_state 写全: route + manual + 该线路的 route_* 实测字段
                # (分两次写会出现"route 已改、route_* 还是旧的"的中间态, 界面的
                #  统计/延迟会闪一下别的线路的数字)
                patch = {"route": name, "manual": True,
                         "route_at": time.strftime("%Y-%m-%d %H:%M:%S")}
                raw = next((x for x in self._load_results() if x.get("name") == name), None)
                if raw:
                    ds = [x for x in (raw.get("delay_G"), raw.get("delay_H"))
                          if isinstance(x, int) and not isinstance(x, bool)]
                    patch.update({"route_tags": raw.get("tags") or [],
                                  "route_delay": min(ds) if ds else None,
                                  "route_delay_G": raw.get("delay_G"),
                                  "route_delay_H": raw.get("delay_H"),
                                  "route_mbps": raw.get("mbps") or 0})
                save_state(patch)
                self.live_route = name
                self._log(f"✓ 切换线路: {name}")
            else:
                self._log(f"✗ 切换线路失败: {name} (核心未运行或 API 拒绝)")
                # 失败也要让用户看见: 走现成的 "msg" 事件 → 前端 toast,
                # 不新增事件类型 (选线点击"没反应"比失败提示更迷惑)
                self._emit("msg", "切换线路失败，请确认代理核心已启动后重试")

        def done():
            self.refresh_google()
            self._emit("status")
            self._emit("nodes")

        self._run_async("", work, "backend-use-node", done=done,
                        on_error="!! 切换线路失败: {what}")

    # ------------------------------------------------------------ 命令: 浏览器 / 设置 / 自定义线路
    def cmd_launch_browser(self, url: str | None = None) -> None:
        """拉起系统默认检测到的浏览器 (走 _guarded_launch 防连点骨架)。"""
        apps = smart_tools.load_apps()
        app = next((a for a in apps if a.get("browser")), None)
        if not app:
            self._emit("msg", "未找到 Edge/Chrome")
            return
        target = (url or app.get("home") or "https://www.google.com").strip()
        self._guarded_launch(app, target, "backend-launch-browser", "浏览器")

    def _guarded_launch(self, app: dict, target: str | None, tag: str, kind: str) -> None:
        """启动浏览器/软件盒程序的共用骨架 (原 cmd_launch_browser / cmd_launch_app 合并)。

        防连点: 同一时刻只允许一路启动 (_launching), 否则关闭+重开的互相打断会
        重复拉起 / 反复弹 CMD。启动期置忙碌计数, 状态胶囊显示「正在打开 XX…」;
        失败弹 toast (msg 事件) 而不是只进日志。
        """
        with self._state_lock:
            if self._launching:
                self._log(f"{kind}正在启动中, 请稍候…")
                return
            self._launching = True
        self._busy(+1, f"正在打开 {app.get('name') or kind}…")
        self._emit("status")

        # 看门狗: launch_app 卡死 (例如 tasklist/taskkill 挂起) 时复位界面状态,
        # 否则界面永远停在「正在打开…」, busy 不归零 → 所有按钮锁死。
        wd = {"timer": None}

        def watchdog():
            if not self._launching:
                return
            with self._state_lock:
                self._launching = False
            self._busy(-1)
            self._log(f"!! 启动{kind}超时 (>{_LAUNCH_WATCHDOG:.0f}s), 已复位界面状态, 请重试")
            self._emit("msg", f"启动{kind}超时, 已恢复界面, 请重试")
            self._emit("status")

        wd["timer"] = threading.Timer(_LAUNCH_WATCHDOG, watchdog)
        wd["timer"].daemon = True
        wd["timer"].start()

        def work():
            # 不能用轮询缓存判断核心状态 (刚启动后的几秒内缓存还是 False)
            if not (self.core_running or core_running()):
                self._emit("msg", f"请先点「开始加速」，再启动{kind}")
                return
            proc = smart_tools.launch_app(app, MIXED_PORT, target)
            try:
                self._launched[str(app.get("exe") or "").lower()] = int(getattr(proc, "pid") or 0)
            except Exception:
                pass
            argv = [str(a) for a in (getattr(proc, "args", None) or [])]
            fallback = any("--user-data-dir=" in a for a in argv)
            if not app.get("browser"):
                mode = "代理环境变量"
            elif fallback:
                mode = "独立配置 (原配置被占用, 自动降级)"
            elif app.get("isolated"):
                mode = "独立配置"
            else:
                mode = "系统原配置"
            self._log(f"✓ 启动 {app['name']} ({mode}, 走代理)")
            if fallback:
                self._log(f"⚠ {app['name']} 原先开着的窗口关不干净, 这次用独立配置打开 "
                          f"(不影响你原来的窗口)")

        def done():
            t = wd["timer"]
            if t is not None:
                t.cancel()
            with self._state_lock:
                self._launching = False
            self._busy(-1)
            self._emit("status")

        def work_guarded():
            # work() 里的异常 (核心没跑/启动失败) 转成 toast 弹给用户, 不进裸日志。
            try:
                work()
            except Exception as e:
                self._emit("msg", str(e))

        self._run_async("", work_guarded, tag, done=done)

    def cmd_autostart(self, on: bool) -> None:
        """开/关开机自启 (app_launcher.apply_actions(autostart=...))。"""

        def work():
            info = app_launcher.apply_actions(autostart=bool(on))
            if info.get("installed"):
                self._log(f"✓ 已安装到: {info['installed']}")
            cmd = app_launcher.autostart_command()
            self._log(f"✓ 开机自启已{'开启' if on else '关闭'}: {cmd}")

        self._run_async("", work, "backend-autostart", done=lambda: self._emit("status"),
                        on_error="!! 设置开机自启失败: {what}")

    def cmd_set_animation(self, on: bool) -> None:
        """开/关二级菜单的居中缩放动效 (持久化到 state.json, 下次打开生效)。"""
        save_state({"animation": bool(on)})
        self._log(f"✓ 界面动效已{'开启' if on else '关闭'}")
        self._emit("status")

    def cmd_make_shortcut(self) -> None:
        """创建桌面 + 开始菜单快捷方式。"""

        def work():
            info = app_launcher.apply_actions(shortcut=True, start_menu=True)
            if info.get("installed"):
                self._log(f"✓ 已安装到: {info['installed']}")
            self._log(f"✓ 桌面快捷方式已创建: {info.get('desktop', '')}")
            self._emit("msg", f"快捷方式已创建：\n{info.get('desktop', '')}")

        self._run_async("", work, "backend-shortcut", done=lambda: self._emit("status"),
                        on_error="!! 创建快捷方式失败: {what}")

    def cmd_add_custom_routes(self, text: str) -> tuple[int, int]:
        """粘贴自建线路 URI / 订阅链接 → 加入自定义线路。返回 (新增数, 失败行数)。"""
        try:
            added, failed = pc.add_custom_routes(text)
            self._log(f"自定义线路: 新增 {added} 个, 失败 {failed} 行")
            self._emit("nodes")
            return added, failed
        except Exception as e:
            self._log(f"!! 添加自定义线路失败: {type(e).__name__}: {e}")
            return 0, 0

    # ------------------------------------------------------------ 命令: 版本 / 软件内更新 (覆盖安装)
    def cmd_update_status(self) -> dict:
        """版本信息 (settings 弹窗显示): 运行版本 / 安装目录版本 / 是否需要安装或更新。"""
        try:
            iv = app_launcher.installed_version()
            rv = app_launcher.running_version()
            return {
                "running": rv,
                "installed": iv,
                "install_dir": str(app_launcher.install_dir()),
                "needs_install": bool(app_launcher.needs_install()),
                "update_available": bool(app_launcher.update_available()),
            }
        except Exception as e:
            self._log(f"!! 读取版本信息失败: {type(e).__name__}: {e}")
            return {"running": "", "installed": "", "install_dir": "",
                    "needs_install": False, "update_available": False}

    def cmd_install_update(self) -> None:
        """软件内更新: 把当前运行版本的完整文件覆盖安装到 %LOCALAPPDATA%。

        frozen 版: 直接跑 (复制退路见 app_launcher._copy_file/_copy_tree);
        源码版: 没什么可装的, 只提示 (防止测试/开发时误把源码目录当构建目录)。
        安装完成后安装版已更新, 下次从安装目录/快捷方式启动就是新版本。
        """
        if not app_launcher.is_frozen():
            self._emit("msg", "开发模式无需安装 (源码直接运行)")
            return

        def work():
            exe = app_launcher.install()
            self._log(f"✓ 已覆盖安装/更新到: {exe}")
            self._log("正在运行的还是旧副本; 从桌面/开始菜单快捷方式重新打开即为新版本")
            self._emit("msg", "安装完成 ✓\n请从桌面快捷方式重新打开程序")
            self._emit("status")

        self._run_async("安装更新中…", work, "backend-install-update",
                        on_error="!! 安装/更新失败: {what}")

    # ------------------------------------------------------------ 命令: 软件盒子 (apps.json 管理 + 走代理启动)
    def cmd_apps(self) -> list[dict]:
        """软件盒子列表 (默认 Edge/Chrome + 用户自己加的), 带真实图标 (icon_b64)。"""
        try:
            apps = smart_tools.load_apps()
        except Exception as e:
            self._log(f"!! 读取软件列表失败: {type(e).__name__}: {e}")
            return []
        out = []
        for a in apps:
            a = dict(a)
            try:
                a["icon_b64"] = smart_tools.exe_icon_b64(a.get("exe", ""))
            except Exception:
                a["icon_b64"] = None
            out.append(a)
        return out

    def cmd_add_app(self, name: str, exe: str) -> bool:
        """往软件盒子添加一个程序 (浏览器给 browser=True, 走代理启动)。"""
        exe = str(exe or "").strip().strip('"')
        name = str(name or "").strip()
        if not exe or not Path(exe).exists():
            self._emit("msg", f"找不到程序: {exe or '(空路径)'}")
            return False
        browser = _looks_like_browser(exe)

        def work():
            app = smart_tools.add_app(name, exe, browser=browser)
            self._log(f"✓ 已添加到软件盒子: {app['name']}"
                      + (" (浏览器, 走代理)" if browser else " (走代理环境变量)"))

        self._run_async("", work, "backend-add-app",
                        done=lambda: self._emit("status"),
                        on_error="!! 添加软件失败: {what}")
        return True

    def cmd_remove_app(self, exe: str) -> None:
        """从软件盒子移除一个程序 (默认浏览器下次 load_apps 会自动回来, 允许移除)。"""

        def work():
            smart_tools.remove_app(str(exe))
            self._log("✓ 已从软件盒子移除")

        self._run_async("", work, "backend-remove-app",
                        done=lambda: self._emit("status"),
                        on_error="!! 移除软件失败: {what}")

    def cmd_launch_app(self, exe: str) -> None:
        """从软件盒子启动指定程序 (走代理; 与 cmd_launch_browser 同一套防连点)。"""
        app = next((a for a in self.cmd_apps() if a.get("exe", "").lower() == str(exe).lower()),
                   None)
        if not app:
            self._emit("msg", "软件不存在, 请刷新软件盒子")
            return
        self._guarded_launch(app, app.get("home") or None, "backend-launch-app", "软件")

    def cmd_app_running(self, exe: str) -> bool:
        """该软件现在是否在运行 (按映像名探测; 供软件盒显示「退出」入口)。"""
        try:
            from smart_tools import _proc_running
            return bool(_proc_running(str(exe)))
        except Exception:
            return False

    def cmd_app_proxied(self, exe: str) -> bool:
        """该软件是否**经本程序(走代理)启动且仍在跑** —— 与 cmd_app_running 区分开。

        报障: Edge 被用户自己在别处打开时, 盒子不该把它当"已代理"。判据 =
        本会话内经软件盒/浏览器入口启动过该 exe (记了 pid), 且该程序当前仍在运行;
        两者缺一都算「未代理」(保守方向: 不确定就不谎报已代理)。
        """
        key = str(exe or "").lower()
        if key not in self._launched:
            return False
        return self.cmd_app_running(exe)

    def cmd_close_app(self, exe: str) -> None:
        """结束该软件的全部进程 (软件盒的「退出」= 关掉用户刚启动的程序)。"""
        name = Path(str(exe)).name
        try:
            from smart_tools import close_running_app
            ok = close_running_app(str(exe))
        except Exception as e:
            self._log(f"!! 退出 {name} 失败: {type(e).__name__}: {e}")
            return
        self._log(f"{'✓ 已退出' if ok else '!! 退出未成功'} {name}")
        self._emit("status")
        # 让界面上的「退出」按钮尽快消失 (行状态轮询也会兜底)
        try:
            self._nodes_cache = None
        except Exception:
            pass

    # ------------------------------------------------------------ 启动自动化 (数据过期自动抓+测速+启动核心)
    def startup(self) -> None:
        """启动时全自动: 数据过期就抓 → 没有/过期测速结果就自动测速 → 核心没跑就按最优线路启动。

        前端在窗口显示后调用一次 (后台线程执行, 不阻塞 UI)。
        首次使用 (没有任何测速结果) 时提示会写明「首次初始化」, 全量测速最长可达 15 分钟,
        避免用户以为程序卡死。
        """
        try:
            cold = not any(r.get("ok") for r in self._load_results())
        except Exception:
            cold = False
        self._run_async("首次初始化中… (抓取节点+全量测速, 最长约15分钟)" if cold
                        else "启动中…", self._do_startup, "backend-startup",
                        done=self.kick_poll, on_error="自动任务启动失败: {what}")

    def _do_startup(self) -> None:
        """startup() 的实际内容 (已在后台线程里): 抓取 → 自动测速 → 启动核心 → 定时任务。"""
        from auto_tasks import AutoScheduler, ensure_fresh, set_log_sink
        # 自动任务的日志要进界面「运行日志」, 否则抓取在干什么用户看不到
        try:
            set_log_sink(lambda m: self._log(m))
        except Exception:
            pass
        self._set_busy_label("抓取节点中…")
        # 启动自动抓取也逐源上报: 胶囊显示「抓取节点: freeclashnode…」等, 看得出在推进
        try:
            import auto_tasks as _at
            _at.fetch_progress_hook = self._on_fetch_progress
        except Exception:
            pass
        try:
            from proxy_common import detect_foreign_core
            if detect_foreign_core():
                self._log("⚠ 检测到另一个 windoworld 副本 (CLI/其它安装目录) 的核心占着 "
                          "9090 端口: 两个版本共用 7890/9090, 同时使用会互抢线路; "
                          "建议只保留一个在运行")
        except Exception as e:
            # 检测失败不是致命问题, 但要留痕: 状态悄悄不一致时至少有日志可查
            self._log(f"(外部核心检测失败, 跳过: {type(e).__name__}: {e})")
        # 用户口径 (性能): 「能用的先挂着, 前台立刻可上网; 抓取/测速都在其后」。
        # 所以挂载要排在最前 (连预检都在其后): 开软件几秒内就应有网, 而不是等
        # 预检/抓取跑完 (那要几十秒到几分钟)。挂载选路基于已有测速结果/上次线路,
        # 若选中节点其实已死, 后续「对齐更优线路」和自动测速会把它换掉。
        try:
            import proxy_test as _pt
            if not core_running():
                _live = [r for r in self._load_results() if r.get("ok")]
                _proxies = load_proxies()
                if _proxies:
                    _names = [p["name"] for p in _proxies]
                    if _live:
                        _best, _pid = _pt.resolve_start_route(_names)
                        _why = "旧节点中已有可用线路"
                    else:
                        _st = load_state()
                        _prev = str(_st.get("route") or "")
                        _best = _prev if _prev in _names else _names[0]
                        _pid = None
                        _why = "冷启动: 先挂可用节点保证前台可上网"
                    _best = _best or _names[0]
                    with CORE_LOCK:
                        _okm = ensure_mounted_full(_proxies, _best, pend_id=_pid,
                                                   log_fn=self._log)
                    if _okm:
                        self.live_route = _best
                        self._log(f"✓ {_why}: {_best[:44]}")
        except Exception as e:
            self._log(f"(先行挂载跳过: {type(e).__name__}: {e})")
        # 先验旧: 现有节点做一次轻量存活扫描并按规则剔除连不上的 (用户拍板顺序:
        # 旧的先测干净, 再让抓取补充新节点), 详见 _preflight_old_nodes。
        # 排在挂载之后: 它的产物只影响后续选路/抓新, 不该拖慢「先有网」。
        self._preflight_old_nodes()
        fetched = ensure_fresh()
        if fetched:
            self._log("✓ 启动时已自动抓取最新节点")
            self._emit("nodes")
        # 抓新完成后, 若已挂载但用的是「将就」的线路, 有新可用结果时再对齐一次(后台, 不阻塞)
        try:
            import proxy_test as _pt2
            _live2 = [r for r in self._load_results() if r.get("ok")]
            _proxies2 = load_proxies()
            if _live2 and _proxies2 and core_running():
                _names2 = [p["name"] for p in _proxies2]
                _best2, _pid2 = _pt2.resolve_start_route(_names2)
                if _best2 and _best2 != self.live_route:
                    with CORE_LOCK:
                        _ok2 = ensure_mounted_full(_proxies2, _best2, pend_id=_pid2,
                                                    log_fn=self._log)
                    if _ok2:
                        self.live_route = _best2
                        self._log(f"✓ 抓到新节点后对齐到更优线路: {_best2[:44]}")
        except Exception:
            pass
        has_nodes = any(r.get("ok") for r in self._load_results())
        if not has_nodes or self._results_stale():
            self._set_busy_label("自动测速中… (节点多时最长约15分钟)")
            if not has_nodes:
                self._log("首次初始化: 没有测速结果, 开始全量测速 (节点多时最长约15分钟, "
                          "请耐心等待, 进度条会实时更新)…")
            else:
                self._log("测速结果已过期, 开始自动测速…")
            # 显式 event 传参, 不靠实例属性隐式传递: 旧写法先设 self.test_wait_done
            # 再调 cmd_test, 若用户此刻手动点了测速, cmd_test 捕获的是新 Event,
            # 启动流程的 ev.wait(900) 就白等 15 分钟 (cmd_test 内部 set 的是别人的)。
            ev = threading.Event()
            self.cmd_test(remount=True, auto=True, wait_done=ev)
            if ev.wait(timeout=900):
                self._log("启动测速完成")
            else:
                self._log("!! 测速超时, 按当前线路继续")
        if not core_running():
            self._set_busy_label("启动代理核心中…")
            proxies = load_proxies()
            if proxies:
                names = [p["name"] for p in proxies]
                best, pend_id = pt.resolve_start_route(names)
                if not best:
                    best = names[0]
                with CORE_LOCK:
                    ok_mnt = ensure_mounted_full(proxies, best, pend_id=pend_id,
                                                 log_fn=self._log)
                    if ok_mnt:
                        self.live_route = best
                    else:
                        self._log("!! 自动启动核心失败")
        else:
            self._set_busy_label("对齐当前线路中…")
            try:
                ok_mnt, mnt_name = pt.ensure_latest_mounted(log_fn=self._log)
                if ok_mnt and mnt_name:
                    self.live_route = mnt_name
                    self._log(f"✓ 当前线路已对齐最新最优: {mnt_name[:44]}")
            except Exception as e:
                self._log(f"!! 对齐最新最优线路失败: {type(e).__name__}: {e}")
        self.scheduler = AutoScheduler(log_fn=self._log)
        self.scheduler.start()
        self._log("自动任务已启动: 每天 08:00 抓取, 每 6 小时测速")
        try:
            import auto_tasks as _at
            _at.fetch_progress_hook = None       # 进度钩子随启动流程结束摘除
        except Exception:
            pass

    # ------------------------------------------------------------ 后台下载测速完成 (proxy_test 回调)
    def _speed_phase_done(self, rid: str, summary: dict) -> None:
        """proxy_test 的后台下载测速线程结束时回调 (在后台线程里, 别在这里碰 Qt)。

        * 只做展示/日志: 写 speed_last, 发 speed_done 事件 + status;
        * 用户选的就是「下载最快」模式时, 速度数据到手后按新模式**重选并挂载**;
          其它模式(延迟最低/访问最快)下, 后台测速**绝不改线路**。
        """
        self.speed_last = dict(summary or {})
        self.speed_progress = {}   # 清实时进度: 测完了, UI 回到空闲状态
        self._emit("status")
        if summary.get("ok"):
            self._log(f"✓ 后台下载测速完成: 测了 {summary.get('measured', 0)} 个节点, 最快 "
                      f"{str(summary.get('fastest', ''))[:36]} {summary.get('fastest_mbps', 0)} Mbps")
        elif summary.get("error"):
            self._log(f"后台下载测速: {summary.get('error')}")
        try:
            if pt.get_select_mode() == "download" and rid:
                latest = str(load_state().get("result_id") or "")
                if rid == latest:
                    info = pt.apply_select_mode("download", log_fn=self._log)
                    if info.get("best"):
                        self.live_route = (info.get("route") or info.get("best")
                                           or self.live_route)
                        self._emit("nodes")
        except Exception as e:
            # "下载最快"模式的重选挂载失败要留痕 —— 否则用户看到测速完成,
            # 线路却没切过去, 不知道为什么。
            self._log(f"!! 按下载速度重选线路失败: {type(e).__name__}: {e}")
        self._emit("speed_done", rid, summary)

    def _results_stale(self) -> bool:
        """测速结果是否太旧 (超过自动任务配置的测速间隔 → 需要重新测速选最优)。"""
        try:
            ts = json.loads(pc.RESULT_FILE.read_text(encoding="utf-8")).get("updated_at")
        except Exception:
            return True
        if not ts:
            return True
        try:
            import datetime as _dt
            age_h = (_dt.datetime.now() - _dt.datetime.fromisoformat(ts)).total_seconds() / 3600
        except Exception:
            return True
        try:
            from auto_tasks import load_tasks_config
            limit_h = float(load_tasks_config().get("test_interval_hours") or 6)
        except Exception:
            limit_h = 6.0
        return age_h > limit_h


# ---------------------------------------------------------------- 小工具 (只读)
def _route_text(st: dict, route: str) -> str:
    """顶部「当前线路」文案: 交给 gui_presenter (与旧界面同一口径); 出错时给个兜底。"""
    try:
        return gui_presenter.route_text(st, route)
    except Exception:
        return f"当前线路: {route or '—'}"


def _stats_text(st: dict, route: str) -> str:
    """「延迟/速度/测速时间」摘要文本 (gui_presenter.stats_text 的口径, 出错返回空串)。"""
    try:
        return gui_presenter.stats_text(st, route)
    except Exception:
        return ""


def _autostart_on() -> bool:
    """开机自启开关的真实状态 (读 app_launcher.status(); 读不到当作关)。"""
    try:
        return bool(app_launcher.status().get("autostart"))
    except Exception:
        return False


def _animation_on() -> bool:
    """界面动效开关: 默认开 (老 state.json 没这个字段时按开处理)。"""
    try:
        return bool(load_state().get("animation", True))
    except Exception:
        return True
