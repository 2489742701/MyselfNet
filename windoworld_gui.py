#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
windoworld 代理管家 (PySide6 桌面版)
====================================
与命令行版共用同一套后端 (proxy_common / proxy_test / smart_tools / auto_tasks),
界面用 Qt 重写, 解决 tkinter 版在部分系统上的显示 / 交互问题:

  顶部: 核心状态 / 当前线路 / 测速统计 / Google 可达性
  按钮: 启动代理 · 全局代理开关 · 测速选最优 (可取消) · 抓取节点 · 关闭代理
  页面: 智能模式 (应用启动器 + 代理下载) / 手动选线路 / 运行日志
  底部: 开机自启勾选 · 桌面快捷方式 · 运行方式

用法: python windoworld_gui.py
"""

from __future__ import annotations

import json
import os
import sys
import threading
import time
from pathlib import Path

from PySide6.QtCore import QObject, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QFont, QIcon
from PySide6.QtWidgets import (
    QApplication, QCheckBox, QComboBox, QDialog, QFileDialog, QFrame, QGridLayout,
    QHBoxLayout, QLabel, QLineEdit, QMainWindow, QMessageBox, QPlainTextEdit,
    QProgressBar, QPushButton, QTabWidget, QTreeWidget, QTreeWidgetItem,
    QVBoxLayout, QWidget,
)

from proxy_common import (
    CORE_LOCK, MIXED_PORT, PROBE_FAIL, PROBE_OK, PROBE_TIMEOUT, RESULT_FILE, ROOT,
    add_custom_routes, apply_config, core_running, current_route, get_system_proxy,
    load_proxies, load_state, mark_mounted, mount_best,
    probe_google_via_proxy, save_state, set_group,
    set_route_state, set_system_proxy, stop_core, write_config,
)
import smart_tools
from gui_presenter import route_rows, route_text, stats_text

try:
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8")
except Exception:
    pass

# ---------------------------------------------------------------- 主题
BG = "#12141a"
PANEL = "#1b1e26"
PANEL2 = "#232733"
FG = "#e8eaf0"
MUTED = "#8b93a7"
ACCENT = "#4f8cff"
GREEN = "#2ecc71"
RED = "#ff5c5c"
ORANGE = "#f5a623"
FAST_MS = 1000
OK_MS = 2500

QSS = f"""
QMainWindow, QWidget#root {{ background-color: {BG}; }}
QLabel {{ color: {FG}; background: transparent; }}
QFrame#card {{ background-color: {PANEL}; border-radius: 6px; }}
QPushButton {{
    background-color: {PANEL2}; color: {FG}; border: none; border-radius: 4px;
    padding: 8px 16px; font-family: "Microsoft YaHei UI"; font-size: 10pt; font-weight: bold;
}}
QPushButton:hover {{ background-color: #2c3140; }}
QPushButton:pressed {{ background-color: #353b4d; }}
QPushButton:disabled {{ color: #5d6474; }}
QPushButton[accent="true"] {{ background-color: {ACCENT}; color: #ffffff; }}
QPushButton[accent="true"]:hover {{ background-color: #6aa0ff; }}
QPushButton[accent="true"]:disabled {{ background-color: #2a3a5c; color: #7d8aa8; }}
QPushButton[card="true"] {{
    background-color: {PANEL2}; color: {FG}; border-radius: 6px; padding: 6px;
    font-family: "Microsoft YaHei UI"; font-size: 9pt; font-weight: normal;
}}
QPushButton[card="true"]:hover {{ background-color: #2c3140; }}
QLineEdit {{
    background-color: {PANEL2}; color: {FG}; border: none; border-radius: 4px;
    padding: 7px 9px; selection-background-color: {ACCENT};
    font-family: "Microsoft YaHei UI"; font-size: 10pt;
}}
QTabWidget::pane {{ background-color: {PANEL}; border: none; border-radius: 6px; top: -1px; }}
QTabBar::tab {{
    background-color: {PANEL}; color: {MUTED}; padding: 9px 22px; border: none;
    font-family: "Microsoft YaHei UI"; font-size: 10pt;
    border-top-left-radius: 6px; border-top-right-radius: 6px;
}}
QTabBar::tab:selected {{ background-color: {PANEL2}; color: {FG}; }}
QTabBar::tab:hover {{ color: {FG}; }}
QTreeWidget {{
    background-color: {PANEL2}; border: none; border-radius: 4px;
    alternate-background-color: {PANEL2}; font-family: "Microsoft YaHei UI"; font-size: 9pt;
    outline: none;
}}
QHeaderView::section {{
    background-color: {PANEL}; color: {MUTED}; border: none; padding: 5px 4px;
    font-family: "Microsoft YaHei UI"; font-size: 9pt;
}}
QTreeWidget::item {{ padding: 4px 2px; }}
QTreeWidget::item:selected {{ background-color: {ACCENT}; color: #ffffff; }}
QPlainTextEdit {{
    background-color: #0d0f14; color: #c8d0e0; border: none; border-radius: 4px;
    font-family: Consolas; font-size: 9pt; selection-background-color: {ACCENT};
}}
QProgressBar {{ background-color: {PANEL2}; border: none; border-radius: 4px; }}
QProgressBar::chunk {{ background-color: {ACCENT}; border-radius: 4px; }}
QCheckBox {{ color: {FG}; font-family: "Microsoft YaHei UI"; font-size: 9pt; }}
QCheckBox::indicator {{ width: 14px; height: 14px; }}
QScrollBar:vertical {{ background: {PANEL}; width: 10px; margin: 0; }}
QScrollBar::handle:vertical {{ background: #3a4152; border-radius: 5px; min-height: 24px; }}
QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {{ height: 0; }}
QMessageBox {{ background-color: {PANEL}; }}
QMessageBox QLabel {{ color: {FG}; }}
"""


class Signals(QObject):
    """后台线程 → 界面线程 的统一信号通道。"""
    log = Signal(str)
    status = Signal()
    apps = Signal()
    nodes = Signal()
    busy = Signal(bool)
    testprog = Signal(float, str)
    dl = Signal(int, int, float)
    dl_done = Signal(str)
    google = Signal(int, str)     # (token, verdict)  verdict: ok / fail / timeout
    msg = Signal(str)
    speed_done = Signal(str, str)  # 后台下载测速完成: (result_id, summary-json)
    appstatus = Signal()
    # 后台线程请求界面线程执行某些动作 (跨线程直接调 QWidget 方法不安全)
    start_test = Signal(bool, bool)   # 参数: (remount, auto)  auto=True 表示启动自动测速
    queued_test = Signal(bool, bool)  # 自动测速结束后接力: (remount, force)
    remount_best = Signal()       # 用最新测速结果顶替当前线路


class App(QMainWindow):
    def __init__(self, auto: bool = True):
        super().__init__()
        self.sig = Signals()
        self._busy = False
        self._ops = 0                 # 并发操作计数 (比单一 bool 更准)
        self._test_running = False
        self._test_auto = False            # 当前这轮是不是启动自动测速 (不可被按钮误点取消)
        self._test_pending_args = None     # 自动测速进行中用户又点了 → 结束后接力重测
        self._test_cancel = None
        self._fetch_running = False
        self._dl_running = False
        self._launching = False      # 应用启动进行中 (连点防重入: 只拉起一次)
        self._poll_tick = threading.Event()   # 轮询唤醒器: 关键操作后立刻校正一次实际线路
        self._dl_cancel = None
        # Google 可达性探测 (三态 ok/fail/timeout, 带序号: 过期/跨线路结果丢弃)
        self._probe_seq = 0
        self._probe_inflight = None      # 在途探测的 token
        self._probe_verdict = None       # 最近一次采纳的结论
        self._probe_route = None         # 该结论对应的线路 (线路变了结论作废)
        self._select_mode = "latency"    # 选线模式: latency(默认) / access / download
        self._scheduler = None
        self._core_running = False
        self._live_route = ""     # 核心实际生效的线路 (后台轮询拿到, 不在界面线程做 HTTP)
        self._closing = threading.Event()
        self._test_wait_done: threading.Event | None = None
        self._rows_cache: list[dict] = []   # 节点列表缓存 (搜索时不再重读 YAML)
        self._search_timer = None
        self.setWindowTitle("windoworld 代理管家")
        self.resize(1000, 720)
        self.setMinimumSize(920, 640)
        self._build()
        self._connect()
        # 后台下载测速完成 → 跨线程通知界面 (proxy_test 的线程只认这个回调)
        try:
            from proxy_test import set_speed_sink
            set_speed_sink(lambda rid, summary: self.sig.speed_done.emit(
                str(rid), json.dumps(summary or {}, ensure_ascii=False)))
        except Exception:
            pass
        # 旧版本遗留的 state.json 字段先迁移一次 (删 ok_count、修正 manual)。
        # 不迁移的话: 界面上的手动标记与旧文件里的残留值矛盾, 启动流程
        # 会把用户手动选的线路当成"没选过"而顶掉。
        try:
            from proxy_common import migrate_state
            migrate_state()
        except Exception:
            pass
        self._timer = QTimer(self)
        self._timer.timeout.connect(self._auto_refresh)
        # 核心存活检查放到后台轮询线程 —— core_running() 是 HTTP 往返,
        # 放界面线程会卡住整个窗口
        threading.Thread(target=self._poll_core, daemon=True, name="core-poll").start()
        if auto:
            QTimer.singleShot(200, self.refresh_status)
            # 启动即初始化"手动选线路"列表 (不等用户点任何按钮)
            QTimer.singleShot(300, self._fill_nodes)
            QTimer.singleShot(600, self._startup_auto)
            self._timer.start(15000)

    # ------------------------------------------------------------ 启动自动化
    def _auto_refresh(self):
        self.refresh_status()

    def _nodes_ready(self) -> bool:
        """是否已有可显示的测速结果 (决定要不要先测速再填表)。"""
        return any(r.get("ok") for r in self._load_results())

    @staticmethod
    def _load_results() -> list[dict]:
        """读测速结果 (带 mtime 缓存, 避免每次都解析一遍上万节点的大 JSON)。"""
        try:
            st = RESULT_FILE.stat()
            key = (str(RESULT_FILE), st.st_mtime_ns, st.st_size)
        except Exception:
            return []
        cache = getattr(App, "_results_cache", None)
        if cache and cache[0] == key:
            return cache[1]
        try:
            data = json.loads(RESULT_FILE.read_text(encoding="utf-8"))
            rows = data.get("results", []) if isinstance(data, dict) else []
        except Exception:
            rows = []
        App._results_cache = (key, rows)
        return rows

    def _results_stale(self) -> bool:
        """测速结果是否太旧 (超过自动任务配置的测速间隔 → 需要重新测速选最优)。"""
        try:
            ts = json.loads(RESULT_FILE.read_text(encoding="utf-8")).get("updated_at")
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

    def _startup_auto(self):
        """启动时全自动: 数据过期就抓取 → 自动启动核心走最优线路 → 定时任务。"""
        def work():
            try:
                from auto_tasks import AutoScheduler, ensure_fresh, set_log_sink
                # 自动任务的日志要进 GUI 日志页, 否则用户在界面上看不到任何提示
                set_log_sink(lambda m: self.sig.log.emit(m))
                # 运行前提示: 桌面版与 CLI 各有独立 runtime/secret 却共用 7890/9090,
                # 另一个副本的核心在跑时先告知用户 (不自动杀、不改配置)
                try:
                    from proxy_common import detect_foreign_core
                    if detect_foreign_core():
                        self.sig.log.emit("⚠ 检测到另一个 windoworld 副本 (CLI/其它安装目录) 的核心占着 "
                                          "9090 端口: 两个版本共用 7890/9090, 同时使用会互抢线路; "
                                          "建议只保留一个在运行")
                except Exception:
                    pass
                # 定时测速换线后要刷新界面 —— 否则界面还显示旧线路,
                # 用户以为"自动测速没生效"。
                try:
                    from auto_tasks import set_route_sink
                    set_route_sink(lambda name: (self.sig.status.emit(),
                                                 self.sig.nodes.emit()))
                except Exception:
                    pass
                fetched = ensure_fresh()
                if fetched:
                    self.sig.log.emit("✓ 启动时已自动抓取最新节点")
                    self.sig.nodes.emit()
                    self.sig.status.emit()
                # 测速结果太旧或没有 → 先测速一次 (测速会把 BEST 组切到最优线路)
                has_nodes = self._nodes_ready()
                if not has_nodes or self._results_stale():
                    self.sig.log.emit("没有测速结果, 开始自动测速…" if not has_nodes
                                      else "测速结果已过期, 开始自动测速…")
                    # Event 必须**先建好再发起测速** —— 反过来会有竞态:
                    # 测速很快结束时 set 的是 None, 这里新建的 Event 永远不会被 set,
                    # 启动流程会干等到 900 秒超时。
                    self._test_wait_done = threading.Event()
                    # on_test 必须在界面线程发起 (它要操作按钮), 用信号跨线程回主线程
                    # auto=True: 启动自动测速 —— 用户此时再点「测速选最优」不能把它取消,
                    # 而是排队等它结束后再测一轮 (否则 600ms 自动测速会被误点取消 → 不切节点)
                    self.sig.start_test.emit(True, True)
                    # 等测速跑完再启动核心, 否则会用旧线路建配置
                    ev = self._test_wait_done
                    if ev.wait(timeout=900):
                        self.sig.log.emit("启动测速完成")
                    else:
                        self.sig.log.emit("!! 测速超时, 按当前线路继续")
                    # 只有还指向**自己**这个 Event 才置空 —— 别人可能已经换了
                    if self._test_wait_done is ev:
                        self._test_wait_done = None
                # 核心没跑起来时, 用当前最优线路启动代理
                if not core_running():
                    proxies = load_proxies()
                    if proxies:
                        names = [p["name"] for p in proxies]
                        # 启动线路的选择顺序统一走 proxy_test.resolve_start_route
                        # (CLI 用的是同一个函数, 两边规则不许各写一份)。
                        from proxy_test import resolve_start_route
                        best, pend_id = resolve_start_route(names)
                        if not best:
                            best = names[0]
                        # 持锁: 定时测速线程可能正在写配置/切线路, 不加锁会
                        # 出现"写了一半的配置 + 别人的 BEST 成员"。
                        with CORE_LOCK:
                            write_config(proxies, best)
                            if apply_config():
                                ok_mnt, _ = mount_best(best)
                                if ok_mnt:
                                    # 记下"这一轮结果已挂载" —— 否则下次启动
                                    # 会又拿同一轮结果重新顶一次。
                                    try:
                                        from proxy_test import read_latest_result
                                        data, _b, rid = read_latest_result()
                                        if pend_id and rid == pend_id:
                                            mark_mounted(str(data.get("updated_at") or ""),
                                                         best, rid)
                                    except Exception:
                                        pass
                                if ok_mnt:
                                    self._live_route = best
                                self.sig.log.emit(f"{'✓' if ok_mnt else '!!'} 已自动启动代理 "
                                                  f"127.0.0.1:{MIXED_PORT}  线路: {best}")
                            else:
                                self.sig.log.emit("!! 自动启动核心失败")
                else:
                    # 核心已经在跑 → 确保当前线路 == 最新一轮测速的最优。
                    # "新的顶替旧的"就落在这里: 换了新一轮测速结果但没挂上,
                    # 或者核心刚起来还停在配置里的默认线路, 都在这儿纠正。
                    try:
                        from proxy_test import ensure_latest_mounted
                        ok_mnt, mnt_name = ensure_latest_mounted(
                            log_fn=lambda m: self.sig.log.emit(m))
                        if ok_mnt and mnt_name:
                            self._live_route = mnt_name
                            self.sig.log.emit(f"✓ 当前线路已对齐最新最优: {mnt_name[:44]}")
                    except Exception as e:
                        self.sig.log.emit(f"!! 对齐最新最优线路失败: {type(e).__name__}: {e}")
                self._scheduler = AutoScheduler(log_fn=lambda m: self.sig.log.emit(m))
                self._scheduler.start()
                self.sig.log.emit("自动任务已启动: 每天 08:00 抓取, 每 6 小时测速")
                self.sig.status.emit()
            except Exception as e:
                self.sig.log.emit(f"自动任务启动失败: {type(e).__name__}: {e}")
        threading.Thread(target=work, daemon=True, name="startup-auto").start()

    # ------------------------------------------------------------ 构建界面
    def _build(self):
        root = QWidget()
        root.setObjectName("root")
        self.setCentralWidget(root)
        lay = QVBoxLayout(root)
        lay.setContentsMargins(18, 14, 18, 12)
        lay.setSpacing(10)

        # 顶部标题栏
        top = QHBoxLayout()
        title = QLabel("免费节点代理管家")
        tf = QFont("Microsoft YaHei UI", 14)
        tf.setBold(True)
        title.setFont(tf)
        top.addWidget(title)
        top.addStretch(1)
        self.lbl_core = QLabel("● 核心未启动")
        self.lbl_core.setStyleSheet(f"color: {MUTED}; font-size: 9pt;")
        top.addWidget(self.lbl_core)
        lay.addLayout(top)

        # 状态卡
        card = QFrame()
        card.setObjectName("card")
        cg = QGridLayout(card)
        cg.setContentsMargins(16, 12, 16, 12)
        cg.setHorizontalSpacing(10)
        cg.setVerticalSpacing(4)
        self.lbl_route = QLabel("当前线路: —")
        bf = QFont("Microsoft YaHei UI", 10)
        bf.setBold(True)
        self.lbl_route.setFont(bf)
        self.lbl_route.setWordWrap(True)
        cg.addWidget(self.lbl_route, 0, 0, Qt.AlignLeft | Qt.AlignVCenter)
        self.lbl_google = QLabel("")
        self.lbl_google.setStyleSheet(f"color: {MUTED}; font-size: 9pt;")
        cg.addWidget(self.lbl_google, 0, 1, Qt.AlignRight | Qt.AlignVCenter)
        self.lbl_stats = QLabel("")
        self.lbl_stats.setStyleSheet(f"color: {MUTED}; font-size: 9pt;")
        self.lbl_stats.setWordWrap(True)
        cg.addWidget(self.lbl_stats, 1, 0, 1, 2, Qt.AlignLeft)
        cg.setColumnStretch(0, 1)
        lay.addWidget(card)

        # 主按钮行
        btn_row = QHBoxLayout()
        btn_row.setSpacing(8)
        self.btn_start = self._btn("▶ 启动代理", self.on_start, accent=True)
        self.btn_global = self._btn("🌐 全局代理: 关", self.on_toggle_global)
        self.btn_test = self._btn("⚡ 测速选最优", self._on_test_btn)
        self.btn_fetch = self._btn("⬇ 抓取节点", self.on_fetch)
        self.btn_off = self._btn("■ 关闭代理", self.on_off)
        for b in (self.btn_start, self.btn_global, self.btn_test, self.btn_fetch, self.btn_off):
            btn_row.addWidget(b)
        btn_row.addStretch(1)
        lay.addLayout(btn_row)

        # 测速进度条
        self.test_bar = QProgressBar()
        self.test_bar.setRange(0, 100)
        self.test_bar.setValue(0)
        self.test_bar.setTextVisible(False)
        self.test_bar.setFixedHeight(8)
        lay.addWidget(self.test_bar)
        self.lbl_test = QLabel("")
        self.lbl_test.setStyleSheet(f"color: {MUTED}; font-size: 9pt;")
        lay.addWidget(self.lbl_test)

        # 标签页
        self.tabs = QTabWidget()
        self.tab_smart = QWidget()
        self.tab_route = QWidget()
        self.tab_log = QWidget()
        self.tabs.addTab(self.tab_smart, "  智能模式  ")
        self.tabs.addTab(self.tab_route, "  手动选线路  ")
        self.tabs.addTab(self.tab_log, "  运行日志  ")
        lay.addWidget(self.tabs, 1)
        self._build_smart()
        self._build_route()
        self._build_log()

        # 底部: 系统集成
        foot = QHBoxLayout()
        foot.setSpacing(10)
        self.chk_autostart = QCheckBox("开机自启")
        self.chk_autostart.toggled.connect(self.on_toggle_autostart)
        foot.addWidget(self.chk_autostart)
        foot.addWidget(self._btn("🖥 桌面快捷方式", self.on_make_shortcut))
        foot.addStretch(1)
        self.lbl_app = QLabel("")
        self.lbl_app.setStyleSheet(f"color: {MUTED}; font-size: 9pt;")
        foot.addWidget(self.lbl_app)
        lay.addLayout(foot)
        self._refresh_app_status()

    def _btn(self, text, slot, accent=False, card=False):
        b = QPushButton(text)
        if accent:
            b.setProperty("accent", "true")
        if card:
            b.setProperty("card", "true")
        b.setCursor(Qt.PointingHandCursor)
        if slot is not None:
            b.clicked.connect(slot)
        return b

    @staticmethod
    def _set_prop(w, name, value):
        if w.property(name) == value:
            return
        w.setProperty(name, value)
        w.style().unpolish(w)
        w.style().polish(w)

    # ------------------------------------------------------------ 智能模式
    def _build_smart(self):
        lay = QVBoxLayout(self.tab_smart)
        lay.setContentsMargins(16, 12, 16, 12)
        lay.setSpacing(8)

        hint = QLabel("智能模式 · 只有这里的应用和下载走代理，系统其它流量直连")
        hint.setStyleSheet(f"color: {MUTED}; font-size: 9pt;")
        lay.addWidget(hint)

        # 地址栏
        bar = QHBoxLayout()
        bar.addWidget(QLabel("🌐"))
        self.ent_url = QLineEdit("https://www.google.com")
        self.ent_url.returnPressed.connect(self.on_open_url)
        bar.addWidget(self.ent_url, 1)
        bar.addWidget(self._btn("用浏览器打开", self.on_open_url, accent=True))
        lay.addLayout(bar)

        # 应用卡片区
        hint2 = QLabel("外网应用（点一下，只让这个应用走代理；浏览器用你原来的配置，启动前会自动关闭已开的浏览器）")
        hint2.setStyleSheet(f"color: {MUTED}; font-size: 9pt;")
        hint2.setWordWrap(True)
        lay.addWidget(hint2)
        self.app_host = QWidget()
        self.app_grid = QGridLayout(self.app_host)
        self.app_grid.setContentsMargins(0, 0, 0, 0)
        self.app_grid.setHorizontalSpacing(10)
        self.app_grid.setVerticalSpacing(10)
        self.app_grid.setAlignment(Qt.AlignLeft | Qt.AlignTop)
        lay.addWidget(self.app_host, 0)
        self._render_apps()

        # 下载区
        dl_title = QLabel("外网下载（经代理下载到 下载/freevpn_downloads）")
        dl_title.setFont(QFont("Microsoft YaHei UI", 10, QFont.Bold))
        lay.addWidget(dl_title)
        dbar = QHBoxLayout()
        self.ent_dl = QLineEdit()
        self.ent_dl.setPlaceholderText("粘贴下载链接 (https://...)")
        self.ent_dl.returnPressed.connect(self.on_download)
        dbar.addWidget(self.ent_dl, 1)
        self.btn_dl = self._btn("⬇ 下载", self.on_download, accent=True)
        dbar.addWidget(self.btn_dl)
        self.btn_dl_cancel = self._btn("✕ 取消下载", self.on_cancel_download)
        self.btn_dl_cancel.setVisible(False)
        dbar.addWidget(self.btn_dl_cancel)
        lay.addLayout(dbar)
        self.dl_bar = QProgressBar()
        self.dl_bar.setRange(0, 100)
        self.dl_bar.setValue(0)
        self.dl_bar.setTextVisible(False)
        self.dl_bar.setFixedHeight(8)
        lay.addWidget(self.dl_bar)
        self.lbl_dl = QLabel("")
        self.lbl_dl.setStyleSheet(f"color: {MUTED}; font-size: 9pt;")
        lay.addWidget(self.lbl_dl)
        lay.addStretch(1)

    def _render_apps(self):
        while self.app_grid.count():
            item = self.app_grid.takeAt(0)
            w = item.widget()
            if w is not None:
                # setParent(None) 立刻从控件树摘掉 (只 deleteLater 的话, 旧卡片在
                # 事件循环处理延迟删除之前仍会被 findChildren/布局看到 → 重渲染后
                # 卡片数量翻倍/重复点击).
                w.setParent(None)
                w.deleteLater()
        apps = smart_tools.load_apps()
        for i, app in enumerate(apps):
            name = app.get("name", "?")
            short = name if len(name) <= 12 else name[:11] + "…"
            icon = "🌍" if app.get("browser") else "🧩"
            b = QPushButton(f"{icon}\n{short}")
            b.setProperty("card", "true")
            b.setFixedSize(150, 96)
            b.setCursor(Qt.PointingHandCursor)
            b.clicked.connect(lambda checked=False, a=app: self.on_launch_app(a))
            self.app_grid.addWidget(b, i // 4, i % 4)
        add = QPushButton("＋\n添加应用")
        add.setProperty("card", "true")
        add.setFixedSize(150, 96)
        add.setCursor(Qt.PointingHandCursor)
        add.clicked.connect(self.on_add_app)
        self.app_grid.addWidget(add, len(apps) // 4, len(apps) % 4)

    # ------------------------------------------------------------ 手动选线路
    def _build_route(self):
        lay = QVBoxLayout(self.tab_route)
        lay.setContentsMargins(16, 12, 16, 12)
        lay.setSpacing(8)

        top = QHBoxLayout()
        top.addWidget(QLabel("搜索节点:"))
        self.ent_search = QLineEdit()
        self.ent_search.setFixedWidth(240)
        # 搜索用 250ms 防抖: 每敲一个字就重读一遍 YAML + 重建整张表, 会卡到打字发木
        self.ent_search.textChanged.connect(self._on_search_changed)
        top.addWidget(self.ent_search)
        top.addWidget(self._btn("⟳ 重新测速", self._on_retest_btn))
        top.addSpacing(8)
        top.addWidget(QLabel("选线模式:"))
        self.cmb_mode = QComboBox()
        for _m, _lb in (("latency", "延迟最低"), ("access", "访问最快"),
                        ("download", "下载最快")):
            self.cmb_mode.addItem(_lb, _m)
        self.cmb_mode.setToolTip(
            "决定「测速 / 启动代理」按什么选线路：\n"
            "  延迟最低（默认）：延迟最小的线路，延迟测完就能连\n"
            "  访问最快：双站都可用的优先，再比延迟\n"
            "  下载最快：下载速度最高的优先（需后台测速完成）")
        self.cmb_mode.currentIndexChanged.connect(self.on_mode_changed)
        top.addWidget(self.cmb_mode)
        top.addSpacing(8)
        top.addWidget(QLabel("当前:"))
        self.lbl_sel = QLabel("—")
        self.lbl_sel.setStyleSheet(f"color: {ACCENT}; font-weight: bold;")
        top.addWidget(self.lbl_sel)
        top.addStretch(1)
        lay.addLayout(top)

        legend = QHBoxLayout()
        legend.setSpacing(6)
        lg = QLabel("延迟:")
        lg.setStyleSheet(f"color: {MUTED}; font-size: 9pt;")
        legend.addWidget(lg)
        for txt, color in ((f"≤{FAST_MS}ms 优", GREEN), (f"≤{OK_MS}ms 中", ORANGE),
                           (f">{OK_MS}ms 慢", RED)):
            l = QLabel(f"● {txt}")
            l.setStyleSheet(f"color: {color}; font-size: 9pt;")
            legend.addWidget(l)
            legend.addSpacing(6)
        note = QLabel("（按所选「选线模式」排序；连不上的节点不显示）")
        note.setStyleSheet(f"color: {MUTED}; font-size: 9pt;")
        legend.addWidget(note)
        legend.addStretch(1)
        lay.addLayout(legend)

        self.tree = QTreeWidget()
        self.tree.setColumnCount(4)
        self.tree.setHeaderLabels(["延迟", "站点", "速度", "节点"])
        self.tree.setRootIsDecorated(False)
        self.tree.setUniformRowHeights(True)
        hdr = self.tree.header()
        hdr.setStretchLastSection(True)
        hdr.setDefaultAlignment(Qt.AlignLeft | Qt.AlignVCenter)
        self.tree.setColumnWidth(0, 100)
        self.tree.setColumnWidth(1, 100)
        self.tree.setColumnWidth(2, 90)
        self.tree.itemDoubleClicked.connect(lambda *_: self.on_use_node())
        lay.addWidget(self.tree, 1)

        btns = QHBoxLayout()
        btns.setSpacing(8)
        btns.addWidget(self._btn("使用选中节点", self.on_use_node, accent=True))
        btns.addWidget(self._btn("＋ 添加自定义线路", self.on_add_route))
        self.lbl_count = QLabel("")
        self.lbl_count.setStyleSheet(f"color: {MUTED}; font-size: 9pt;")
        btns.addWidget(self.lbl_count)
        btns.addStretch(1)
        lay.addLayout(btns)

    def _fill_nodes(self):
        """按延迟从低到高填入列表; 匹配用节点身份 (协议+服务器+端口+凭据)。"""
        q = self.ent_search.text().strip().lower()
        try:
            local = load_proxies()
        except Exception:
            local = []

        # ★ 标记要跟**核心实际生效**的线路一致, 而不是 state["best"]。
        # _live_route 由后台轮询 + 操作后的乐观更新维护; 界面线程不做 HTTP。
        cur_best = self._live_route
        if not cur_best:
            try:
                cur_best = load_state().get("route") or ""
            except Exception:
                cur_best = ""

        # 过滤 / 去重 / 排序 / 星标判定集中在 gui_presenter (无 Qt, 可单测)
        # 排序跟着选线模式走 (延迟最低 / 访问最快 / 下载最快)
        rows = route_rows(self._load_results(), local, cur_best, q,
                          self._select_mode or "latency")

        self.tree.clear()
        shown = 0
        for row in rows:
            name = row["name"]
            label = f"★ {name}" if row["current"] else name
            item = QTreeWidgetItem([f"{row['delay_ms']} ms", row["site"], row["speed"], label])
            color = GREEN if row["delay_ms"] <= FAST_MS else (
                ORANGE if row["delay_ms"] <= OK_MS else RED)
            item.setForeground(0, QColor(color))
            item.setForeground(1, QColor(MUTED))
            item.setForeground(2, QColor(MUTED))
            item.setForeground(3, QColor(FG))
            item.setData(0, Qt.UserRole, name)
            if row["current"]:
                # 当前线路: 标 ★ 并加粗, 一眼看出启动后选中了哪条
                font = item.font(3)
                font.setBold(True)
                item.setFont(3, font)
            self.tree.addTopLevelItem(item)
            shown += 1
        try:
            from proxy_test import mode_label as _ml
            _mlabel = _ml(self._select_mode or "latency")
        except Exception:
            _mlabel = "延迟最低"
        self.lbl_count.setText(f"共 {shown} 个可用节点（排序: {_mlabel}）" if shown
                               else "暂无可用节点，请先测速")

    def _on_search_changed(self, _text: str):
        """搜索框防抖: 停止输入 250ms 后再重建列表。"""
        if self._search_timer is not None:
            self._search_timer.stop()
        self._search_timer = QTimer(self)
        self._search_timer.setSingleShot(True)
        self._search_timer.timeout.connect(self._fill_nodes)
        self._search_timer.start(250)

    def on_use_node(self):
        item = self.tree.currentItem()
        if item is None:
            sel = self.tree.selectedItems()
            item = sel[0] if sel else None
        if item is None:
            return
        name = item.data(0, Qt.UserRole) or ""
        if not name:
            return
        self.lbl_sel.setText(name)

        def work():
            # 切换失败要**如实报错**, 而且不能把 state 写成"已切换" ——
            # 旧代码无条件写 state["best"], 界面显示的新线路和实际生效的不一致。
            ok = set_group("BEST", name)
            if ok:
                ok = set_group("PROXY", "BEST")
            if ok:
                # 手动选线**只改 route** (实际生效的线路), 不动 best ——
                # best 是"最新一轮测速选出的最优", 手动选线不该把它覆盖掉,
                # 否则下一轮测速就再也选不出新的最优了。
                # 只写具体字段: 传整份 state 快照会把读到的旧值一起写回,
                # 覆盖掉后台线程刚写的字段 (比如 auto_last_test / best)。
                patch = {"route": name, "manual": True,
                         "route_at": time.strftime("%Y-%m-%d %H:%M:%S")}
                # 这条线路自己的实测数据写进 route_* (与 CLI 的 route use / gui_backend
                # 同一口径): 否则 顶部统计在"手动线路"状态下读 route_delay/route_mbps
                # 都是空 → 切了线路却看不到它的延迟/速度。
                try:
                    from proxy_test import read_latest_result
                    _data, _b, _rid = read_latest_result()
                    raw = next((x for x in (_data.get("results") or [])
                                if x.get("name") == name), None)
                except Exception:
                    raw = None
                if raw:
                    ds = [x for x in (raw.get("delay_G"), raw.get("delay_H"))
                          if isinstance(x, int) and not isinstance(x, bool)]
                    patch.update({"route_tags": raw.get("tags") or [],
                                  "route_delay": min(ds) if ds else None,
                                  "route_delay_G": raw.get("delay_G"),
                                  "route_delay_H": raw.get("delay_H"),
                                  "route_mbps": raw.get("mbps") or 0})
                # 一次写入全量: 分两次写会出现 "route 改了但 route_* 还是旧的" 的
                # 中间态 —— 界面此时读到的统计数字属于上一条线路 (张冠李戴)。
                save_state(patch)
                # 立刻反映到顶部/列表, 不等下一次轮询
                self._live_route = name
                self.sig.log.emit(f"✓ 切换线路: {name}")
            else:
                self.sig.log.emit(f"✗ 切换线路失败: {name} (核心未运行或 API 拒绝)")
            self.sig.status.emit()
            self.sig.nodes.emit()
        threading.Thread(target=work, daemon=True).start()

    def on_add_route(self):
        """粘贴自建线路 URI 或订阅链接, 加入后自动刷新列表。"""
        dlg = QDialog(self)
        dlg.setWindowTitle("添加自定义线路")
        dlg.resize(640, 380)
        dlg.setStyleSheet(f"QDialog {{ background-color: {PANEL}; }}")
        dl = QVBoxLayout(dlg)

        class _Sig(QObject):
            done = Signal(str)

        sig = _Sig()

        tip = QLabel("粘贴 vmess:// / vless:// / trojan:// / ss:// 等链接，\n或订阅地址（每行一个），支持 base64 订阅：")
        tip.setStyleSheet(f"color: {MUTED}; font-size: 9pt;")
        dl.addWidget(tip)
        txt = QPlainTextEdit()
        txt.setStyleSheet("background-color: #232733; color: #e8eaf0; font-family: Consolas;")
        dl.addWidget(txt, 1)
        bar = QHBoxLayout()
        lbl = QLabel("")
        lbl.setStyleSheet(f"color: {MUTED}; font-size: 9pt;")
        bar.addWidget(lbl, 1)
        btn = self._btn("加入线路", None, accent=True)
        bar.addWidget(btn)
        dl.addLayout(bar)
        sig.done.connect(lbl.setText)

        def do_add():
            text = txt.toPlainText().strip()
            if not text:
                return
            sig.done.emit("解析中…")

            def work():
                try:
                    added, failed = add_custom_routes(text)
                    self.sig.log.emit(f"自定义线路: 新增 {added} 个, 失败 {failed} 行")
                    sig.done.emit(f"新增 {added} 个，失败 {failed} 行")
                    self.sig.apps.emit()
                    self.sig.nodes.emit()
                except Exception as e:
                    sig.done.emit(f"失败: {e}")
            threading.Thread(target=work, daemon=True).start()

        btn.clicked.connect(do_add)
        dlg.exec()

    # ------------------------------------------------------------ 日志页
    def _build_log(self):
        lay = QVBoxLayout(self.tab_log)
        lay.setContentsMargins(12, 12, 12, 12)
        self.txt_log = QPlainTextEdit()
        self.txt_log.setReadOnly(True)
        self.txt_log.setMaximumBlockCount(3000)
        lay.addWidget(self.txt_log)

    def append_log(self, text):
        self.txt_log.appendPlainText(text.rstrip())
        sb = self.txt_log.verticalScrollBar()
        sb.setValue(sb.maximum())

    # ------------------------------------------------------------ 信号接线
    def _connect(self):
        s = self.sig
        s.log.connect(self.append_log)
        s.status.connect(self.refresh_status)
        s.busy.connect(self._set_busy)
        s.apps.connect(self._render_apps)
        s.nodes.connect(self._fill_nodes)
        s.testprog.connect(self._on_testprog)
        s.dl.connect(self._on_dl)
        s.dl_done.connect(self._on_dl_done)
        s.google.connect(self._on_google)
        s.msg.connect(self._on_msg)
        s.appstatus.connect(self._refresh_app_status)
        # 后台线程 → 界面线程: 测速必须在界面线程发起 (它要操作按钮/进度条)
        s.start_test.connect(self._on_start_test)
        s.queued_test.connect(self._on_queued_test)
        s.remount_best.connect(self._on_remount_best)
        s.speed_done.connect(self._on_speed_done)

    def _on_start_test(self, remount: bool, auto: bool = False):
        """后台线程请求在界面线程发起测速 (跨线程直接调 QWidget 方法不安全)。"""
        self.on_test(remount=remount, auto=auto)

    def _on_queued_test(self, remount: bool, force: bool):
        """自动测速结束后接力发起用户排队的那一轮测速 (界面线程)。"""
        self.on_test(remount=remount, force=force)

    def _on_remount_best(self):
        """用最新一轮测速结果顶替当前线路 (界面线程入口)。"""
        def work():
            try:
                self._remount_latest()
            except Exception as e:
                self.sig.log.emit(f"!! 挂载最新最优线路失败: {type(e).__name__}: {e}")
            finally:
                self.sig.status.emit()
        threading.Thread(target=work, daemon=True).start()

    def _remount_latest(self):
        """把 **最新一轮测速结果** 里的最优线路挂到 BEST/PROXY。

        这是"用新的顶替旧的"的唯一落地点: 不看上一轮挂的是哪条, 一律以
        speedtest_results.json 里最新选出的最优线路为准。
        """
        from proxy_test import remount_latest_best
        ok, name = remount_latest_best(log_fn=lambda m: self.sig.log.emit(m))
        if ok:
            # 只更新 route (实际生效的线路); best 由测速结果决定。
            save_state({"route": name, "manual": False,
                        "route_at": time.strftime("%Y-%m-%d %H:%M:%S")})
            self._live_route = name
            self.sig.status.emit()
            self.sig.nodes.emit()
        return ok, name

    def _on_testprog(self, pct, txt):
        self.test_bar.setValue(int(pct))
        self.lbl_test.setText(txt)

    def _on_dl(self, done, total, speed):
        if total:
            self.dl_bar.setValue(int(done / total * 100))
            self.lbl_dl.setText(f"{done / 1048576:.1f} / {total / 1048576:.1f} MB  "
                                f"{speed / 1048576:.2f} MB/s")
        else:
            self.dl_bar.setValue(0)
            self.lbl_dl.setText(f"{done / 1048576:.1f} MB  {speed / 1048576:.2f} MB/s")

    def _on_dl_done(self, text):
        self.lbl_dl.setText(text)
        if text.startswith("✓"):
            self.dl_bar.setValue(100)
        else:
            self.dl_bar.setValue(0)
        self.btn_dl_cancel.setVisible(False)

    def _reset_google(self):
        """核心未运行: 标签清空, 在途探测作废 (不能稍后把"可达/不可达"又点亮)。"""
        self._probe_seq += 1
        self._probe_inflight = None
        self._probe_verdict = None
        self._probe_route = None
        self.lbl_google.setText("")
        self.lbl_google.setStyleSheet(f"color: {MUTED}; font-size: 9pt;")

    def _request_google_probe(self):
        """UI 线程: 按需发起一次 Google 可达探测 (三态 + 序号, 过期/跨线路结果丢弃)。

        * ok → 可达;  fail → 明确不可达;  timeout → 探测超时(未确定), 不能当不可达显示
        * 线路变了 (换线/切模式/重启) → 旧结论作废, 立刻显示"检测中"并重新探测
        * 测速进行中不探测 (核心在重载配置/满载, 探测容易超时 → 误判不可达)
        """
        if self._test_running:
            return
        if self._probe_route != self._live_route:
            self._probe_route = self._live_route
            self._probe_verdict = None
            self._probe_seq += 1
            self._probe_inflight = None
            self.lbl_google.setText("… Google 检测中")
            self.lbl_google.setStyleSheet(f"color: {MUTED}; font-size: 9pt;")
        if self._probe_inflight is not None:
            return
        self._probe_seq += 1
        token = self._probe_seq
        self._probe_inflight = token

        def ping():
            try:
                verdict = probe_google_via_proxy(MIXED_PORT, attempts=2, timeout=6.0)
            except Exception:
                verdict = PROBE_TIMEOUT
            self.sig.google.emit(token, str(verdict))

        threading.Thread(target=ping, daemon=True, name="google-probe").start()

    def _on_google(self, token, verdict):
        if token != self._probe_seq:
            return                       # 过期探测 (线路已切换/已重置) → 丢弃, 不覆盖新结论
        self._probe_inflight = None
        self._probe_verdict = verdict
        if verdict == PROBE_OK:
            self.lbl_google.setText("✓ Google 可达")
            self.lbl_google.setStyleSheet(f"color: {GREEN}; font-size: 9pt;")
        elif verdict == PROBE_FAIL:
            self.lbl_google.setText("✗ Google 不可达")
            self.lbl_google.setStyleSheet(f"color: {RED}; font-size: 9pt;")
        else:
            self.lbl_google.setText("… Google 探测超时 (未确定)")
            self.lbl_google.setStyleSheet(f"color: {ORANGE}; font-size: 9pt;")

    def _on_msg(self, text):
        QMessageBox.information(self, "提示", text)

    def _set_busy(self, busy: bool):
        """忙闲状态用**计数器**管理 —— 单一 bool 在并发时会互相覆盖:
        后台自动任务和用户手动操作同时进行, 后一个的 busy(False) 会把前一个的
        busy(True) 冲掉, 界面于是显示"空闲"但后台其实还在跑。"""
        self._ops = max(0, self._ops + (1 if busy else -1))
        self._set_busy_state()

    def _set_busy_state(self):
        self._busy = self._ops > 0
        state = not self._busy
        for b in (self.btn_start, self.btn_test, self.btn_off, self.btn_fetch, self.btn_global):
            b.setEnabled(state)
        try:
            self.cmb_mode.setEnabled(state)     # 测速进行中不允许切换选线模式
        except Exception:
            pass
        if self._test_running:
            self.btn_off.setEnabled(True)
            self.btn_test.setEnabled(True)
            # 自动测速中: 按钮不再是"取消" —— 点它 = 排队重测 (保护启动自动测速)
            self.btn_test.setText("⏳ 自动测速中…" if self._test_auto else "✕ 取消测速")
        else:
            self.btn_test.setText("⚡ 测速选最优")

    # ------------------------------------------------------------ 状态刷新
    def refresh_status(self):
        """刷新顶部状态。

        **核心存活检查不能放在界面线程** —— core_running() 是一次 HTTP 往返
        (最长阻塞 2 秒), 界面会直接卡住 2 秒, 点按钮都没反应。
        这里只用缓存值, 由后台轮询线程更新。
        """
        running = self._core_running
        self.lbl_core.setText("● 核心运行中" if running else "● 核心未启动")
        self.lbl_core.setStyleSheet(f"color: {GREEN if running else MUTED}; font-size: 9pt;")
        st = load_state()
        sp = get_system_proxy()
        global_on = sp.get("enabled") and str(sp.get("server", "")).startswith("127.0.0.1")
        self.btn_global.setText("🌐 全局代理: 开" if global_on else "🌐 全局代理: 关")
        self._set_prop(self.btn_global, "accent", "true" if global_on else "false")
        # "当前线路" = 核心实际在跑的那条 (不是最新测速的最优)。
        # 拼接口径集中在 gui_presenter (无 Qt, 可单测), 避免两处各写一份写歪:
        # 尤其 route != best 时标签/延迟要用本条线路的, 不能拿最优那条张冠李戴。
        route = self._live_route or st.get("route") or st.get("best") or "—"
        self.lbl_route.setText(route_text(st, route))
        self.lbl_stats.setText(stats_text(st, route))
        # 选线模式跟着 state 走 (CLI 改了也能同步), 下拉框不回环触发切换
        mode = str(st.get("select_mode") or "latency")
        self._select_mode = mode
        try:
            idx = self.cmb_mode.findData(mode)
            if idx >= 0 and idx != self.cmb_mode.currentIndex():
                self.cmb_mode.blockSignals(True)
                self.cmb_mode.setCurrentIndex(idx)
                self.cmb_mode.blockSignals(False)
        except Exception:
            pass
        if running:
            self._request_google_probe()
        else:
            self._reset_google()

    def _poll_core(self):
        """后台轮询核心存活状态 (不在界面线程做 HTTP)。"""
        # 注意: self._closing 是 threading.Event, 它的**对象本身永远为真**,
        # 所以必须用 .is_set() 判断"是否已请求关闭"。
        # 写成 `while not self._closing:` → 循环体一次都不执行 →
        # _core_running 永远是 False → 界面一直显示"核心未启动",
        # 当前线路也永远读不到。
        while not self._closing.is_set():
            try:
                running = core_running()
            except Exception:
                running = False
            # 顺带取一次**实际生效**的线路 —— 顶部"当前线路"和列表里的 ★
            # 都要跟着核心真正在跑的那条走, 不能只信 state.json。
            live = ""
            if running:
                try:
                    live = current_route()
                except Exception:
                    live = ""
            changed = running != self._core_running or live != self._live_route
            self._live_route = live
            if changed:
                self._core_running = running
                self.sig.status.emit()
            # 可被 _kick_live_refresh() 立刻唤醒: 刚发生过线路切换时不必干等满 3 秒
            self._poll_tick.wait(3)
            self._poll_tick.clear()

    def _kick_live_refresh(self):
        """唤醒轮询线程, 让它尽快用核心里的真实线路校正界面 (_live_route)。

        界面显示"当前线路"/列表 ★ 用的是 _live_route。若只在每次操作时乐观写入,
        一旦核心状态被外部改变 (计划任务、另一个副本), 界面不会自己跟上 —— 所以
        保留轮询作兜底, 但把固定 3 秒改成"可唤醒", 操作后立刻校正一次。
        """
        self._poll_tick.set()

    # ------------------------------------------------------------ 系统集成
    def _refresh_app_status(self):
        try:
            import app_launcher
            st = app_launcher.status()
            self.chk_autostart.blockSignals(True)
            self.chk_autostart.setChecked(bool(st["autostart"]))
            self.chk_autostart.blockSignals(False)
            mode = "安装版" if st["mode"] == "exe" else "源码运行"
            has_sc = (app_launcher.desktop_dir() / f"{app_launcher.APP_NAME}.lnk").exists()
            self.lbl_app.setText(f"{mode} · 桌面快捷方式{'已创建' if has_sc else '未创建'}")
        except Exception as e:
            self.lbl_app.setText(f"系统集成不可用: {type(e).__name__}")

    def on_toggle_autostart(self, _checked=None):
        want = bool(self.chk_autostart.isChecked())

        def work():
            try:
                import app_launcher
                info = app_launcher.apply_actions(autostart=want)
                if info.get("installed"):
                    self.sig.log.emit(f"✓ 已安装到: {info['installed']}")
                cmd = app_launcher.autostart_command()
                self.sig.log.emit(f"✓ 开机自启已{'开启' if want else '关闭'}: {cmd}")
            except Exception as e:
                self.sig.log.emit(f"!! 设置开机自启失败: {type(e).__name__}: {e}")
            finally:
                self.sig.appstatus.emit()
        threading.Thread(target=work, daemon=True).start()

    def on_make_shortcut(self):
        def work():
            try:
                import app_launcher
                info = app_launcher.apply_actions(shortcut=True, start_menu=True)
                if info.get("installed"):
                    self.sig.log.emit(f"✓ 已安装到: {info['installed']}")
                desk = info["desktop"]
                self.sig.log.emit(f"✓ 桌面快捷方式已创建: {desk}")
                self.sig.msg.emit(f"快捷方式已创建：\n{desk}\n\n可在桌面双击启动。")
            except Exception as e:
                self.sig.log.emit(f"!! 创建快捷方式失败: {type(e).__name__}: {e}")
                self.sig.msg.emit(f"创建快捷方式失败：{e}")
            finally:
                self.sig.appstatus.emit()
        threading.Thread(target=work, daemon=True).start()

    # ------------------------------------------------------------ 按钮动作
    def _run_bg(self, fn):
        def wrap():
            try:
                fn()
            except Exception as e:
                self.sig.log.emit(f"!! {type(e).__name__}: {e}")
            finally:
                self.sig.busy.emit(False)
                self.sig.status.emit()
                # 操作后立刻唤醒轮询线程校正「核心是否在跑 / 实际线路」
                # (否则最多会有 3 秒界面与真实状态不一致)
                self._kick_live_refresh()
        self._set_busy(True)
        threading.Thread(target=wrap, daemon=True).start()

    def on_start(self):
        def work():
            proxies = load_proxies()
            if not proxies:
                self.sig.msg.emit("没有可用节点，先运行 python fetch_nodes.py 抓取节点")
                return
            names = [p["name"] for p in proxies]
            # 启动线路的规则统一走 proxy_test.resolve_start_route:
            # ①最新一轮测速结果**还没挂载过** → 用它 (新的顶替旧的)
            # ②用户当前线路 (route) ③最新最优 (best) ④第一个节点兜底
            # 这样手动选过的线路在重启核心后不会被悄悄改掉, 而新一轮测速
            # 出来后又能真的顶替上去。
            from proxy_test import resolve_start_route
            best, pend_id = resolve_start_route(names)
            if not best:
                best = names[0]
            # 持锁: 定时测速线程可能正在写配置/切线路, 不加锁会出现
            # "写了一半的配置 + 别人的 BEST 成员"。
            with CORE_LOCK:
                write_config(proxies, best)
                if not apply_config():
                    self.sig.log.emit("!! 核心启动失败")
                    return
                # set_group 的返回值**不能忽略** —— 核心拒绝切换时如果装作成功,
                # 界面显示的线路和实际跑的不是一条, 用户完全无从察觉。
                if not set_group("BEST", best):
                    self.sig.log.emit(f"!! 核心拒绝了线路切换: {best[:44]}")
                elif not set_group("PROXY", "BEST"):
                    self.sig.log.emit("!! 核心拒绝了 PROXY → BEST 切换")
                else:
                    set_route_state(best, manual=False)
                    if pend_id:
                        try:
                            from proxy_test import read_latest_result
                            data, _b, rid = read_latest_result()
                            if rid and rid == pend_id:
                                mark_mounted(str(data.get("updated_at") or ""), best, rid)
                        except Exception:
                            pass
            # 启动后的出网复核 (三态): ok → 正常; timeout → 未确定(不换线/不报不可达);
            # fail → 与测速后复核共用 verify_exit_failover, 在候选里换到确认能出网的线路。
            verdict = None
            try:
                from proxy_test import verify_exit_failover
                r_exit = verify_exit_failover(log_fn=lambda m: self.sig.log.emit(m), names=names)
                verdict = r_exit.get("verdict")
                if verdict == PROBE_OK and r_exit.get("switched"):
                    best = r_exit.get("route") or best
            except Exception as e:
                self.sig.log.emit(f"!! 出网复核失败: {type(e).__name__}: {e}")
            if verdict == PROBE_OK:
                self.sig.log.emit(f"✓ 代理已启动 127.0.0.1:{MIXED_PORT} (系统代理未改动)")
                self.sig.log.emit(f"  线路: {best}  Google 可达")
            elif verdict == PROBE_TIMEOUT:
                self.sig.log.emit(f"⚠ 代理已启动 127.0.0.1:{MIXED_PORT}, 但 Google 出网探测超时 (未确定)")
                self.sig.log.emit(f"  线路: {best} —— 这不代表不可达, 稍后会自动重新探测; "
                                  f"也可点「⚡ 测速选最优」")
            elif verdict == PROBE_FAIL:
                self.sig.log.emit(f"⚠ 代理已启动但当前线路确定不通 127.0.0.1:{MIXED_PORT}  线路: {best}")
                self.sig.log.emit("  建议点「⚡ 测速选最优」重新选一条")
            else:
                self.sig.log.emit(f"✓ 代理已启动 127.0.0.1:{MIXED_PORT} (系统代理未改动)  线路: {best}")
            # 启动流程结束后, 界面立刻显示这一轮真正生效的线路
            self._live_route = best
        self._run_bg(work)

    def on_toggle_global(self):
        sp = get_system_proxy()
        on = sp.get("enabled") and str(sp.get("server", "")).startswith("127.0.0.1")
        if not on:
            ret = QMessageBox.question(
                self, "开启全局代理",
                "将把 Windows 系统代理改为 127.0.0.1:7890。\n\n"
                "原设置会自动备份，可随时点按钮关闭恢复。\n"
                "如遇网络异常，点「全局代理」按钮即可关闭。",
                QMessageBox.Yes | QMessageBox.No, QMessageBox.No)
            if ret != QMessageBox.Yes:
                return
            if not self._core_running:
                self._run_bg(self._start_then_global)
                return
            set_system_proxy(True)
        else:
            set_system_proxy(False)
        self.refresh_status()

    def _start_then_global(self):
        proxies = load_proxies()
        if not proxies:
            self.sig.msg.emit("没有可用节点")
            return
        names = [p["name"] for p in proxies]
        # 与命令行版共用同一套"启动用哪条线路"的规则
        from proxy_test import resolve_start_route
        best, pend_id = resolve_start_route(names)
        if not best:
            self.sig.msg.emit("没有可用节点")
            return
        with CORE_LOCK:
            write_config(proxies, best)
            if not apply_config():
                self.sig.log.emit("!! 核心启动失败, 未开启全局代理")
                return
            if not set_group("BEST", best):
                self.sig.log.emit(f"!! 核心拒绝了线路切换: {best[:44]}")
            elif not set_group("PROXY", "BEST"):
                self.sig.log.emit("!! 核心拒绝了 PROXY → BEST 切换")
            else:
                set_route_state(best, manual=False)
                if pend_id:
                    try:
                        from proxy_test import read_latest_result
                        data, _b, rid = read_latest_result()
                        if rid and rid == pend_id:
                            mark_mounted(str(data.get("updated_at") or ""), best, rid)
                    except Exception:
                        pass
            set_system_proxy(True)
            self.sig.log.emit("✓ 全局代理已开启 (原设置已备份)")

    # ------------------------------------------------------------ 选线模式 / 后台下载测速
    def on_mode_changed(self, index):
        """下拉框切换选线模式 → 按最新结果重新选优并挂载 (用户主动动作)。"""
        try:
            mode = str(self.cmb_mode.itemData(index) or "latency")
        except Exception:
            mode = "latency"
        self._select_mode = mode
        try:
            from proxy_test import set_select_mode
            set_select_mode(mode)        # 立刻落盘: 刷新/列表排序马上按新模式
        except Exception:
            pass
        self._fill_nodes()
        self._apply_mode(mode)

    def _apply_mode(self, mode: str, quiet: bool = False):
        def work():
            try:
                from proxy_test import apply_select_mode, get_select_mode
                info = apply_select_mode(mode, log_fn=lambda m: None if quiet else self.sig.log.emit(m))
                self._select_mode = info.get("mode") or get_select_mode()
                if info.get("error"):
                    self.sig.log.emit(f"!! {info.get('error')}")
                    return
                if info.get("best"):
                    self._live_route = info.get("route") or info.get("best") or self._live_route
                else:
                    self.sig.log.emit("还没有可用测速结果, 选线模式会在下次测速后生效")
                # 「下载最快」需要速度数据: 还没有就后台补测 (不阻塞, 不影响当前线路)
                if self._select_mode == "download" and info.get("best"):
                    try:
                        from proxy_test import spawn_speed_phase, speed_running
                        data = json.loads(RESULT_FILE.read_text(encoding="utf-8"))
                        rows = data.get("results") or []
                        if rows and not any(r.get("mbps") for r in rows) and not speed_running():
                            ridd = str(data.get("result_id") or data.get("updated_at") or "")
                            if spawn_speed_phase(ridd, top=10,
                                                 log_fn=lambda m: self.sig.log.emit(m)):
                                self.sig.log.emit("尚无下载速度数据 → 已在后台补测 (不影响当前线路)")
                    except Exception:
                        pass
            except Exception as e:
                self.sig.log.emit(f"!! 切换选线模式失败: {type(e).__name__}: {e}")
            finally:
                self.sig.status.emit()
                self.sig.nodes.emit()
        threading.Thread(target=work, daemon=True, name="apply-mode").start()

    def _on_speed_done(self, rid: str, payload: str):
        """后台下载测速完成 (信号从 speed-phase 线程送到界面线程)。"""
        try:
            s = json.loads(payload) if payload else {}
        except Exception:
            s = {}
        if s.get("ok"):
            self.sig.log.emit(f"✓ 后台下载测速完成: 测了 {s.get('measured', 0)} 个节点, "
                              f"最快 {str(s.get('fastest', ''))[:36]} {s.get('fastest_mbps', 0)} Mbps")
        elif s.get("error"):
            self.sig.log.emit(f"后台下载测速: {s.get('error')}")
        self.sig.status.emit()
        self.sig.nodes.emit()
        # 用户选的正是「下载最快」→ 速度数据到手后按新模式重新选优/挂载
        # (其它模式下, 后台测速只更新速度展示, 绝不改线路)
        try:
            from proxy_test import get_select_mode
            latest = str(load_state().get("result_id") or "")
            if get_select_mode() == "download" and rid and rid == latest:
                self._apply_mode("download", quiet=True)
        except Exception:
            pass

    def _queue_retest(self):
        """自动测速进行中用户又点了测速/重新测速: 不取消自动测速, 排队一轮重测。"""
        self._test_pending_args = {"remount": True, "force": True}
        self.sig.log.emit("自动测速进行中 —— 不取消它; 本轮结束后会立即重新测速并切到最新最优…")

    def _on_test_btn(self):
        """顶部「测速选最优」按钮: 测速中则取消 (自动测速除外 —— 排队重测)。"""
        if self._test_running:
            if self._test_auto:
                self._queue_retest()
                return
            self.on_cancel_test()
        else:
            self.on_test(remount=True)

    def _on_retest_btn(self):
        """手动选线路页的「重新测速」: 重测 + 用最新一轮结果**顶替**旧线路。

        force=True 的含义: 测完之后不管本轮是否选出了"新的"最优, 都按
        speedtest_results.json 里**最新**的那条重新挂载 —— 新的顶替旧的。
        """
        if self._test_running:
            if self._test_auto:
                self._queue_retest()
                return
            self.on_cancel_test()
            return
        self.on_test(remount=True, force=True)

    def on_test(self, remount: bool = True, force: bool = False, auto: bool = False):
        """后台全量测速: 不阻塞界面, 可随时取消; 并发拉高提速。

        remount=True  测完后把本轮最优线路挂到 BEST/PROXY (新的顶替旧的),
                      并做一次真实出网复核 (不通就在 Top-N 候选里自动换线)
        force=True    测完后再按**最新结果文件**强制重新挂载一次
                      (「重新测速」按钮) —— 新的顶替旧的, 不看上一轮挂的是哪条
        auto=True     启动自动测速: 用户再点测速按钮只排队重测, 不会把自动测速取消
        """
        if self._test_running:
            if not auto:
                # 用户又点了一轮 (或自动测速期间点了重测): 排队, 等当前这轮结束再测
                if self._test_pending_args is None:
                    self._test_pending_args = {"remount": remount, "force": force}
                    self.sig.log.emit("测速已在进行中 —— 本轮结束后会立即再测一轮")
            # **必须放行等待方** —— 启动流程在等这个 Event, 不放行的话它会
            # 干等到 900 秒超时。已经在跑的测速同样会产出新结果, 等它就行。
            if self._test_wait_done is not None:
                self._test_wait_done.set()
            return
        self._test_running = True
        self._test_auto = bool(auto)
        self._test_cancel = threading.Event()

        def prog(done, total, alive):
            pct = done / max(total, 1) * 100
            self.sig.testprog.emit(pct, f"测速中 {done}/{total} 任务  已存活 {alive} 个节点")

        def log_fn(msg):
            self.sig.log.emit(msg)

        cancel = self._test_cancel
        # 捕获 Event 引用: 启动流程可能在测速过程中把它置空, finally 里
        # 用捕获的引用, 避免"set 到 None"导致等待方永远等不到。
        wait_done = self._test_wait_done
        fin = {"text": "测速完成"}   # finally 里写到进度条旁边的文案

        def work():
            try:
                from proxy_test import run_test
                res = run_test(limit=0, workers=64, timeout_ms=5000, top=10,
                               do_speed=True, alive_only=False,
                               progress=prog, cancel=cancel, log_fn=log_fn,
                               mount=remount, verify_exit=bool(remount))
                if res["ok"]:
                    s = res["summary"]
                    try:
                        from proxy_test import mode_label as _ml
                        _mlabel = _ml(s.get("select_mode") or self._select_mode)
                    except Exception:
                        _mlabel = str(s.get("select_mode") or "")
                    self.sig.log.emit(f"✓ 测速完成: 最优 {s.get('best', '')[:44]}  "
                                      f"(选线模式: {_mlabel})  "
                                      f"谷歌通 {s['google_ok']}  GitHub通 {s['github_ok']}  双通 {s['both_ok']}")
                    # 乐观更新"实际生效线路": 测速刚结束时轮询缓存还停在上一轮,
                    # 直接把本轮结果写进去, 界面立刻显示新线路 (不必等 3 秒轮询)。
                    new_route = str(s.get("route") or s.get("best") or "")
                    if new_route:
                        self._live_route = new_route
                    if s.get("speed_pending"):
                        fin["text"] = "测速完成 (线路已生效) · 后台下载测速中…"
                    # run_test 已经把 BEST 组切到最优, 这里只补一条明确的确认, 便于用户核对
                    if remount:
                        verdict = s.get("exit_verdict")
                        if s.get("mounted"):
                            self.sig.log.emit(f"✓ 当前线路已自动切到最优: {s.get('best', '')[:44]}")
                            if verdict == PROBE_TIMEOUT:
                                # 三态: 超时 = 未确定, 不能当不可达, 也不能换线
                                self.sig.log.emit("… 出网探测超时 (未确定): 这不代表 Google 不可达, "
                                                  "线路保持不动, 稍后会自动重新探测")
                            elif verdict == PROBE_OK and s.get("route") and s.get("route") != s.get("best"):
                                self.sig.log.emit(f"✓ 真实出网复核: 测速最优实际出网不通, 已自动换到 "
                                                  f"{str(s.get('route'))[:44]}")
                            elif verdict == PROBE_FAIL:
                                self.sig.log.emit("!! 测速选出的最优线路真实出网不通 (Google/GitHub 明确失败), "
                                                  "候选线路也没能出网; 可再点「⟳ 重新测速」")
                        else:
                            self.sig.log.emit("!! 最优线路未能挂载 (核心未运行或 API 拒绝), 请手动重试")
                            # 挂载失败时再按结果文件重试一次 —— 核心可能刚好是
                            # 测速期间才起来的
                            self._remount_latest()
                    if force and remount:
                        # 「重新测速」的语义: 一律以**最新一轮结果**为准重新挂载,
                        # 新的顶替旧的 (哪怕本轮选出的最优跟上一轮同名)
                        self._remount_latest()
                else:
                    self.sig.log.emit(f"测速结束: {res.get('error') or '完成'}")
                    if res.get("error") == "所有节点均不可用":
                        st = load_state()
                        if st.get("best"):
                            self.sig.log.emit(f"(保留上次选中的线路: {st['best'][:44]})")
                    elif res.get("cancelled"):
                        self.sig.log.emit("(已取消, 线路与测速结果保持原样)")
            except Exception as e:
                self.sig.log.emit(f"!! 测速异常: {type(e).__name__}: {e}")
            finally:
                self._test_running = False
                self._test_auto = False
                if wait_done is not None:
                    wait_done.set()
                self.sig.testprog.emit(100 if not cancel.is_set() else 0,
                                       fin["text"] if not cancel.is_set() else "已取消")
                self.sig.busy.emit(False)
                self.sig.status.emit()
                self.sig.nodes.emit()
                self.sig.apps.emit()
                # 让轮询线程尽快用核心里的真实线路校正一遍 (兜底外部改动)
                self._kick_live_refresh()
                pending = self._test_pending_args
                self._test_pending_args = None
                if pending:
                    # 排队的那一轮: 通过信号回到界面线程发起 (不能在工作线程里动按钮)
                    self.sig.queued_test.emit(bool(pending.get("remount", True)),
                                              bool(pending.get("force", True)))
        self._set_busy(True)
        self.btn_off.setEnabled(True)
        threading.Thread(target=work, daemon=True).start()

    def on_cancel_test(self):
        if self._test_cancel is not None:
            self._test_cancel.set()
            self.lbl_test.setText("正在取消…")

    def on_fetch(self):
        """后台抓取最新节点, 完成后自动刷新列表。"""
        if self._fetch_running:
            return
        self._fetch_running = True

        def work():
            try:
                self.sig.log.emit("开始抓取节点…")
                from fetch_nodes import run_fetch
                from auto_tasks import mark_fetched_today
                stats = run_fetch(days=5, max_articles=2, outdir=str(ROOT / "output"))
                n = stats.get("_total_uris", 0)
                if n:
                    mark_fetched_today()
                self.sig.log.emit(f"抓取完成: {n} 个 URI / {stats.get('_clash_nodes', 0)} 个 Clash 节点")
                self.sig.nodes.emit()
            except Exception as e:
                self.sig.log.emit(f"!! 抓取异常: {type(e).__name__}: {e}")
            finally:
                self._fetch_running = False
                self.sig.busy.emit(False)
                self.sig.status.emit()
        self._set_busy(True)
        threading.Thread(target=work, daemon=True).start()

    def on_off(self):
        def work():
            set_system_proxy(False)
            if stop_core():
                self.sig.log.emit("✓ 已关闭代理 (系统代理已恢复)")
            else:
                self.sig.log.emit("!! 系统代理已恢复, 但核心进程未能结束 "
                                  "(可能缺少权限), 可在任务管理器里手动结束 mihomo.exe")
        self._run_bg(work)

    def on_open_url(self):
        url = self.ent_url.text().strip()
        if not url:
            return
        if not url.startswith(("http://", "https://")):
            url = "https://" + url
        apps = smart_tools.load_apps()
        app = next((a for a in apps if a.get("browser")), None)
        if not app:
            self.sig.msg.emit("未找到 Edge/Chrome")
            return
        self._launch(app, url)

    def on_launch_app(self, app):
        self._launch(app, None)

    def _launch(self, app, url):
        # 防连点重入: 同一时刻只允许一路启动 —— 否则第二下会在第一下刚拉起
        # 浏览器后又去 taskkill + 重新拉起 (用户看到的就是"重复拉起 + 反复弹窗")。
        if self._launching:
            self.sig.log.emit(f"{app.get('name', '应用')} 正在启动中, 请稍候…")
            return
        self._launching = True

        def work():
            try:
                # 不能用界面线程的 3 秒轮询缓存判断核心状态: 刚点完「启动代理」
                # 或自动启动后的几秒内缓存还是 False, 会误报"请先点启动代理"
                # (CLI 的 app launch 是现查 core_running(), 两边行为必须一致)。
                # 现查放在后台线程, 不在界面线程做 HTTP。
                if not (self._core_running or core_running()):
                    self.sig.msg.emit("请先点「启动代理」，再启动应用")
                    return
                smart_tools.launch_app(app, MIXED_PORT, url)
                mode = "独立配置" if app.get("isolated") else "系统原配置"
                self.sig.log.emit(f"✓ 启动 {app['name']} ({mode}, 走代理)")
            except Exception as e:
                self.sig.msg.emit(str(e))
            finally:
                self._launching = False
        threading.Thread(target=work, daemon=True, name="launch-app").start()

    def on_add_app(self):
        path, _ = QFileDialog.getOpenFileName(self, "选择程序 (exe)", "",
                                              "程序 (*.exe);;所有文件 (*.*)")
        if not path:
            return
        name = Path(path).stem
        smart_tools.add_app(name, path)
        self._render_apps()
        self.sig.log.emit(f"已添加应用: {name}")

    def on_download(self):
        url = self.ent_dl.text().strip()
        if not url:
            return
        if self._dl_running:
            # 重复点击会起两个下载线程抢同一个 .part 文件, 互相写坏
            self.sig.log.emit("已有下载在进行中, 请等待或点「取消下载」")
            return
        if not self._core_running:
            self.sig.msg.emit("请先点「启动代理」，再下载")
            return

        self._dl_running = True
        cancel = threading.Event()
        self._dl_cancel = cancel
        self.btn_dl_cancel.setVisible(True)

        def work():
            try:
                p = smart_tools.download_file(
                    url,
                    progress=lambda d, t, s: self.sig.dl.emit(d, t, s),
                    cancel=cancel)
                self.sig.dl_done.emit(f"✓ 下载完成: {p}")
                self.sig.log.emit(f"✓ 下载完成: {p}")
            except InterruptedError:
                self.sig.dl_done.emit("已取消")
                self.sig.log.emit("下载已取消 (已下载部分保留, 下次可续传)")
            except Exception as e:
                self.sig.log.emit(f"下载失败: {e}")
                self.sig.dl_done.emit("下载失败")
            finally:
                self._dl_running = False
                self._dl_cancel = None
        threading.Thread(target=work, daemon=True).start()

    def on_cancel_download(self):
        if self._dl_cancel is not None:
            self._dl_cancel.set()
            self.lbl_dl.setText("正在取消…")

    def closeEvent(self, event):
        # 关闭前把后台线程停掉: 否则测速/下载线程会在窗口消失后继续跑,
        # 还会往已销毁的控件上 emit 信号
        self._closing.set()
        if self._scheduler:
            try:
                self._scheduler.stop()
            except Exception:
                pass
        if self._test_cancel is not None:
            self._test_cancel.set()
        if self._dl_cancel is not None:
            self._dl_cancel.set()
        try:
            from proxy_test import cancel_speed
            cancel_speed(wait=False)      # 关闭窗口: 叫停后台下载测速线程, 不留悬挂线程
        except Exception:
            pass
        self._timer.stop()
        self._poll_tick.set()   # 让轮询线程尽快退出
        event.accept()


LAUNCHER_FLAGS = ("--install", "--shortcut", "--start-menu", "--autostart", "--status",
                  "--selfcheck", "--once-fetch", "--once-test", "--install-task")
# 默认界面 = 咖啡豆风格 (gui_coffee, 走无头后端 gui_backend);
# `--classic` 回到旧的多标签界面 (App, 仍用同一套 proxy_common/proxy_test 后端)。


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    # 打包后没有 python 解释器, 系统集成命令复用同一入口
    if any(a in LAUNCHER_FLAGS for a in argv):
        try:
            import app_launcher
            return app_launcher.main(argv)
        except SystemExit:
            raise
        except BaseException as e:
            # 窗口模式 (console=False) 下未捕获异常会弹 PyInstaller 崩溃
            # 对话框, 进程永远不退出 —— 用户只看到"卡住"。
            # 这里统一吞掉, 写日志, 返回非零退出码。
            _fatal("launcher", e)
            return 1
    try:
        os.chdir(ROOT)
    except Exception:
        pass
    app = QApplication(sys.argv)
    classic = "--classic" in argv
    if classic:
        app.setStyleSheet(QSS)        # 旧界面的全局 QSS 只给经典界面用
    if not acquire_single_instance():
        QMessageBox.information(
            None, "windoworld 代理管家",
            "已有一个 windoworld 窗口在运行。\n\n"
            "同时开两个窗口会各跑一套自动测速/定时任务并抢同一个代理核心 (7890/9090)，\n"
            "请切换到已打开的窗口 (任务栏)，或先关掉它再启动。")
        return 0
    try:
        import app_launcher
        icon = app_launcher.icon_path()
        if icon:
            app.setWindowIcon(QIcon(icon))
    except Exception:
        pass
    if classic:
        w = App()
    else:
        # 新前端: 咖啡豆风格 —— 只做点击/信号转发/状态显示, 业务走无头后端 gui_backend.Backend
        from gui_coffee import CoffeeWindow
        w = CoffeeWindow()
    w.show()
    return app.exec()


_single_instance_handle = None


def acquire_single_instance(name: str = r"Local\WindoworldProxyManager") -> bool:
    """桌面版单实例约束: 已有一个 windoworld GUI 在跑时返回 False。

    两个 GUI 同时跑会各自执行启动自动测速 + 定时任务 + 抢同一个核心/端口,
    用户看到的是"重复弹窗 / 线路乱跳 / 逻辑崩了"。用 Windows 命名互斥量实现,
    进程退出 (句柄关闭) 自动释放; 非 Windows 或无权限时不做限制 (不阻塞启动)。
    """
    global _single_instance_handle
    if sys.platform != "win32":
        return True
    try:
        import ctypes
        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        k32.CreateMutexW.restype = ctypes.c_void_p
        k32.CreateMutexW.argtypes = [ctypes.c_void_p, ctypes.c_bool, ctypes.c_wchar_p]
        h = k32.CreateMutexW(None, False, name)
        err = ctypes.get_last_error()
        if not h:
            return True
        if err == 183:                    # ERROR_ALREADY_EXISTS
            try:
                k32.CloseHandle.argtypes = [ctypes.c_void_p]
                k32.CloseHandle(h)
            except Exception:
                pass
            return False
        _single_instance_handle = h
        return True
    except Exception:
        return True


def release_single_instance() -> None:
    """释放单实例互斥量 (正常退出/测试用)。"""
    global _single_instance_handle
    if _single_instance_handle:
        try:
            import ctypes
            k32 = ctypes.WinDLL("kernel32", use_last_error=True)
            k32.CloseHandle.argtypes = [ctypes.c_void_p]
            k32.CloseHandle(_single_instance_handle)
        except Exception:
            pass
        _single_instance_handle = None


def _fatal(stage: str, exc: BaseException) -> None:
    """记录致命错误 (窗口模式没有 stdout, 只能写文件)。"""
    try:
        import datetime
        from pathlib import Path as _P
        d = _P(ROOT) / "runtime"
        try:
            d.mkdir(parents=True, exist_ok=True)
            with open(d / "app_error.log", "a", encoding="utf-8") as f:
                f.write(f"[{datetime.datetime.now():%Y-%m-%d %H:%M:%S}] {stage}: "
                        f"{type(exc).__name__}: {exc}\n")
        except Exception:
            pass
        try:
            from PySide6.QtWidgets import QMessageBox
            QMessageBox.critical(None, "windoworld 启动失败",
                                 f"{stage} 阶段出错：\n{type(exc).__name__}: {exc}")
        except Exception:
            pass
    except Exception:
        pass


if __name__ == "__main__":
    sys.exit(main())
