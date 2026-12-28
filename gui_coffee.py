# -*- coding: utf-8 -*-
"""咖啡豆风格前端 (PySide6) —— 「前端层」：只做 点击 / 信号转发 / 状态显示。

参考稿: docs/frontend-ref/前端参考.py (视觉/布局) + docs/frontend-ref/前段参考.html
(同一套主题变量)。参考稿里的占位假数据 (random 测速、900ms 模拟、写死的 nodes/logs)
在这里**全部不保留** —— 所有显示都来自 `gui_backend.Backend` 的 snapshot()/nodes()
与事件; 每个按钮都转发成 Backend 的 cmd_*() 命令。

契约见 docs/frontend_contract.md。
"""
from __future__ import annotations

from PySide6.QtCore import QEasingCurve, QObject, QPoint, QPropertyAnimation, Qt, QTimer, Signal
from PySide6.QtGui import QBrush, QColor, QLinearGradient, QPainter, QPen
from PySide6.QtWidgets import (
    QDialog, QFrame, QGraphicsDropShadowEffect, QHBoxLayout, QInputDialog, QLabel,
    QLineEdit, QMessageBox, QPlainTextEdit, QProgressBar, QPushButton, QScrollArea,
    QVBoxLayout, QWidget,
)

from gui_backend import Backend

# ---------------------------------------------------------------- 主题 (与参考稿一致)
DEFAULT_THEME = {
    "bg_canvas": "#F3ECE4",
    "bg_card": "#FFFBF7",
    "bg_soft": "#F0E6DC",
    "bg_soft_hover": "#E5D7C8",
    "primary": "#8B5E3C",
    "primary_light": "#9C6B46",
    "primary_hover": "#734C2F",
    "accent_on": "#5B8C5A",
    "accent_on_light": "#6EA16D",
    "accent_warn": "#D98A4E",
    "accent_err": "#C85A53",
    "text_main": "#4A3728",
    "text_sub": "#8F7A68",
    "border": "#E8DDD2",
    "log_bg": "#3D2E22",
    "log_fg": "#F3E9DE",
}

FAST_MS = 200      # 延迟配色 (与参考稿节点弹窗一致)
OK_MS = 400
MAX_NODE_ROWS = 200


def _ping_color(theme: dict, delay_ms) -> str:
    if delay_ms is None:
        return theme["text_sub"]
    if delay_ms < FAST_MS:
        return theme["accent_on"]
    if delay_ms < OK_MS:
        return theme["accent_warn"]
    return theme["accent_err"]


# ---------------------------------------------------------------- 桥: 后台线程 → 界面线程
class _Bridge(QObject):
    log = Signal(str)
    status = Signal()
    testprog = Signal(float, str)
    speed_done = Signal(str, object)
    msg = Signal(str)
    nodes = Signal()


# ---------------------------------------------------------------- 中央电源按钮 (参考稿 PowerButton)
class PowerButton(QPushButton):
    """中间圆形加速按钮 + 运行时呼吸光环。文案随真实状态 (开始加速/停止加速/启动中…)。"""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setFixedSize(108, 108)
        self.setCursor(Qt.PointingHandCursor)
        self.running = False
        self.busy = False
        self.label = "开始加速"
        self.pulse = 0.0
        self.theme = DEFAULT_THEME.copy()

        self._anim = QPropertyAnimation(self, b"pulseValue")
        self._anim.setDuration(2200)
        self._anim.setStartValue(0.0)
        self._anim.setEndValue(1.0)
        self._anim.setEasingCurve(QEasingCurve.OutCubic)
        self._anim.setLoopCount(-1)

    def getPulseValue(self) -> float:
        return self.pulse

    def setPulseValue(self, val: float):
        self.pulse = val
        self.update()

    pulseValue = property(getPulseValue, setPulseValue)

    def set_state(self, running: bool, label: str, busy: bool = False):
        self.running = bool(running)
        self.busy = bool(busy)
        self.label = label
        if self.running and not self.busy:
            if not self._anim.state() == QPropertyAnimation.Running:
                self._anim.start()
        else:
            self._anim.stop()
            self.pulse = 0.0
        self.update()

    def set_theme(self, theme: dict):
        self.theme = theme
        self.update()

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        rect = self.rect()
        cx, cy = rect.width() / 2, rect.height() / 2
        radius = 48.0
        t = self.theme

        if self.running and not self.busy:      # 呼吸光环 (只在真的在跑时)
            ring_r = radius + 4.0 + self.pulse * 12.0
            alpha = int((1.0 - self.pulse) * 140)
            ring_color = QColor(t["accent_on"])
            ring_color.setAlpha(max(0, min(255, alpha)))
            painter.setPen(QPen(ring_color, 2.0))
            painter.setBrush(Qt.NoBrush)
            painter.drawEllipse(QPoint(int(cx), int(cy)), int(ring_r), int(ring_r))

        grad = QLinearGradient(cx - radius, cy - radius, cx + radius, cy + radius)
        if self.running and not self.busy:
            c1 = QColor(t["accent_on_light"])
            c2 = QColor(t["accent_on"])
        elif self.isDown():
            c1 = QColor(t["primary_hover"])
            c2 = QColor(t["primary_hover"])
        elif self.busy or not self.isEnabled():
            c1 = QColor(t["bg_soft_hover"])
            c2 = QColor(t["bg_soft_hover"])
        else:
            c1 = QColor(t["primary_light"])
            c2 = QColor(t["primary"])
        grad.setColorAt(0.0, c1)
        grad.setColorAt(1.0, c2)
        painter.setPen(Qt.NoPen)
        painter.setBrush(QBrush(grad))
        painter.drawEllipse(QPoint(int(cx), int(cy)), int(radius), int(radius))

        text_color = "#FFFBF7" if not (self.busy or not self.isEnabled()) else t["text_sub"]
        painter.setPen(QPen(QColor(text_color), 2.4, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
        arc_rect = rect.adjusted(40, 32, -40, -52)
        painter.drawArc(arc_rect, 125 * 16, 290 * 16)
        painter.drawLine(int(cx), 28, int(cx), 44)
        painter.setFont(self.font())
        painter.drawText(rect.adjusted(0, 34, 0, 0), Qt.AlignCenter, self.label)


# ---------------------------------------------------------------- 弹窗基类 (参考稿 BasePopupDialog)
class BasePopupDialog(QDialog):
    def __init__(self, title: str, theme: dict, parent=None, size=(284, 300)):
        super().__init__(parent)
        self.setWindowFlags(Qt.FramelessWindowHint | Qt.Dialog)
        self.setAttribute(Qt.WA_TranslucentBackground)
        self.setModal(False)
        self.setFixedSize(*size)

        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        self.panel = QFrame()
        self.panel.setObjectName("PopupPanel")
        outer.addWidget(self.panel)

        layout = QVBoxLayout(self.panel)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)

        header = QFrame()
        header.setObjectName("PopupHeader")
        h_layout = QHBoxLayout(header)
        h_layout.setContentsMargins(16, 10, 12, 10)
        title_lbl = QLabel(title)
        title_lbl.setStyleSheet("font-size: 13.5px; font-weight: 700;")
        self.btn_close = QPushButton("×")
        self.btn_close.setFixedSize(26, 26)
        self.btn_close.setCursor(Qt.PointingHandCursor)
        self.btn_close.clicked.connect(self.hide)
        h_layout.addWidget(title_lbl)
        h_layout.addStretch()
        h_layout.addWidget(self.btn_close)
        layout.addWidget(header)

        self.scroll = QScrollArea()
        self.scroll.setWidgetResizable(True)
        self.scroll.setFrameShape(QFrame.NoFrame)
        self.body = QWidget()
        self.body_layout = QVBoxLayout(self.body)
        self.body_layout.setContentsMargins(12, 12, 12, 12)
        self.body_layout.setSpacing(8)
        self.scroll.setWidget(self.body)
        layout.addWidget(self.scroll)

        self.apply_theme(theme)

    def apply_theme(self, t: dict):
        self.panel.setStyleSheet(f"""
            QFrame#PopupPanel {{
                background: {t['bg_card']};
                border: 1px solid {t['border']};
                border-radius: 22px;
            }}
            QFrame#PopupHeader {{ border-bottom: 1px solid {t['border']}; }}
            QLabel {{ color: {t['text_main']}; background: transparent; }}
            QPushButton {{
                background: {t['bg_soft']}; color: {t['text_main']};
                border: none; border-radius: 8px; font-size: 13px;
            }}
            QPushButton:hover {{ background: {t['bg_soft_hover']}; }}
            QScrollArea {{ background: transparent; }}
            QWidget {{ background: transparent; }}
        """)


# ---------------------------------------------------------------- 线路选择弹窗
class NodesDialog(BasePopupDialog):
    """线路选择: 选线模式 (延迟最低/访问最快/下载最快) + 节点列表 + 重新测速 + 自定义线路。

    数据全部来自 `backend.nodes()` / backend.snapshot() —— 没有任何写死的节点。
    """

    def __init__(self, backend: Backend, theme: dict, parent=None):
        super().__init__("选择加速线路", theme, parent)
        self.backend = backend
        self.theme = dict(theme)
        self.row_names: list[str] = []
        self.row_buttons: dict[str, QPushButton] = {}
        self.mode_buttons: dict[str, QPushButton] = {}
        t = self.theme

        # ---- 选线模式 3 选 1
        mode_lbl = QLabel("选线模式")
        mode_lbl.setStyleSheet(f"color: {t['text_sub']}; font-size: 11px; font-weight: 700;")
        self.body_layout.addWidget(mode_lbl)
        row = QHBoxLayout()
        row.setSpacing(6)
        for opt in backend.snapshot()["mode"]["options"]:
            b = QPushButton(opt["label"])
            b.setCheckable(True)
            b.setFixedHeight(30)
            b.setCursor(Qt.PointingHandCursor)
            b.setStyleSheet(self._mode_qss(t))
            b.clicked.connect(lambda _=False, m=opt["id"]: self.backend.cmd_set_mode(m))
            row.addWidget(b)
            self.mode_buttons[opt["id"]] = b
        self.body_layout.addLayout(row)

        # ---- 搜索 + 重新测速 + 自定义线路
        bar = QHBoxLayout()
        bar.setSpacing(6)
        self.ent_search = QLineEdit()
        self.ent_search.setPlaceholderText("搜索节点…")
        self.ent_search.setFixedHeight(30)
        self.ent_search.setStyleSheet(
            f"QLineEdit {{ background: {t['bg_soft']}; color: {t['text_main']}; border: none;"
            f" border-radius: 8px; padding: 0 8px; font-size: 12px; }}")
        self.ent_search.textChanged.connect(self._on_search)
        bar.addWidget(self.ent_search, 1)
        self.btn_retest = QPushButton("⟳ 重新测速")
        self.btn_retest.setFixedHeight(30)
        self.btn_retest.setCursor(Qt.PointingHandCursor)
        self.btn_retest.clicked.connect(self.backend.cmd_retest_click)
        bar.addWidget(self.btn_retest)
        self.body_layout.addLayout(bar)

        bar2 = QHBoxLayout()
        bar2.setSpacing(6)
        self.btn_custom = QPushButton("＋ 自定义线路")
        self.btn_custom.setFixedHeight(30)
        self.btn_custom.setCursor(Qt.PointingHandCursor)
        self.btn_custom.clicked.connect(self._on_custom)
        bar2.addWidget(self.btn_custom)
        self.lbl_count = QLabel("")
        self.lbl_count.setStyleSheet(f"color: {t['text_sub']}; font-size: 11px;")
        bar2.addWidget(self.lbl_count, 1)
        self.body_layout.addLayout(bar2)

        # ---- 节点行容器
        self.list_host = QWidget()
        self.list_layout = QVBoxLayout(self.list_host)
        self.list_layout.setContentsMargins(0, 0, 0, 0)
        self.list_layout.setSpacing(6)
        self.body_layout.addWidget(self.list_host)
        self.body_layout.addStretch(1)

    @staticmethod
    def _mode_qss(t: dict) -> str:
        return (f"QPushButton {{ background: {t['bg_soft']}; color: {t['text_sub']};"
                f" border: none; border-radius: 10px; font-size: 12px; font-weight: 600; }}"
                f"QPushButton:checked {{ background: {t['primary']}; color: #FFFBF7; }}")

    def _on_search(self, _text: str):
        self.reload_rows()

    def _on_custom(self):
        text, ok = QInputDialog.getMultiLineText(
            self, "添加自定义线路",
            "粘贴 vmess:// / vless:// / trojan:// / ss:// 链接或订阅地址（每行一个）:")
        if ok and text and text.strip():
            self.backend.cmd_add_custom_routes(text.strip())

    def update_mode_buttons(self):
        mode = self.backend.snapshot()["mode"]["id"]
        for m, b in self.mode_buttons.items():
            b.setChecked(m == mode)

    def reload_rows(self):
        """按后端真实数据重建节点列表 (延迟最低/访问最快/下载最快 排序由后端决定)。"""
        for b in list(self.row_buttons.values()):
            b.setParent(None)
            b.deleteLater()
        self.row_buttons.clear()
        self.row_names = []
        while self.list_layout.count():
            it = self.list_layout.takeAt(0)
            w = it.widget()
            if w is not None:
                w.setParent(None)
                w.deleteLater()

        q = self.ent_search.text().strip().lower()
        rows = self.backend.nodes(query=q, limit=MAX_NODE_ROWS)
        t = self.theme
        for r in rows:
            name = r["name"]
            btn = QPushButton()
            btn.setCursor(Qt.PointingHandCursor)
            btn.setFixedHeight(42)
            cur = bool(r.get("current"))
            btn.setStyleSheet(
                f"QPushButton {{ background: {'#FFFFFF' if cur else t['bg_soft']};"
                f" border: 1px solid {t['primary'] if cur else 'transparent'};"
                f" border-radius: 12px; padding: 0 8px; text-align: left; }}"
                f"QPushButton:hover {{ background: {t['bg_soft_hover']}; }}")
            inner = QHBoxLayout(btn)
            inner.setContentsMargins(6, 0, 6, 0)
            nm = QLabel(("★ " if cur else "") + (name if len(name) <= 22 else name[:21] + "…"))
            nm.setStyleSheet(f"color: {t['text_main']}; font-size: 12px; font-weight: 600;")
            ping = r.get("delay_ms")
            pl = QLabel(f"{ping}ms" if ping is not None else "—")
            pl.setStyleSheet(f"color: {_ping_color(t, ping)}; font-size: 11.5px; font-weight: 700;")
            sl = QLabel(r.get("speed", "—"))
            sl.setStyleSheet(f"color: {t['text_sub']}; font-size: 10.5px;")
            inner.addWidget(nm, 1)
            inner.addWidget(sl)
            inner.addWidget(pl)
            btn.clicked.connect(lambda _=False, n=name: self._pick(n))
            self.list_layout.addWidget(btn)
            self.row_buttons[name] = btn
            self.row_names.append(name)
        total = self.backend.snapshot()["node_count"]
        if rows:
            self.lbl_count.setText(f"共 {total} 个可用节点" + ("（已搜索）" if q else ""))
        else:
            self.lbl_count.setText("暂无可用节点，请先点「拉取测速」")
        self.update_mode_buttons()

    def _pick(self, name: str):
        self.backend.cmd_select_node(name)
        self.hide()

    def refresh_all(self):
        self.update_mode_buttons()
        self.reload_rows()


# ---------------------------------------------------------------- 设置与日志弹窗
class SettingsDialog(BasePopupDialog):
    """设置与运行日志: 开机自启(真) / 桌面快捷方式(真) / 打开 Edge(真) / 日志(真) / 退出。"""

    def __init__(self, window, backend: Backend, theme: dict, parent=None):
        super().__init__("设置与日志", theme, parent)
        self.window = window
        self.backend = backend
        self.theme = dict(theme)
        t = self.theme

        row = QFrame()
        row.setStyleSheet(f"background: {t['bg_soft']}; border-radius: 12px;")
        rl = QHBoxLayout(row)
        rl.setContentsMargins(12, 8, 12, 8)
        lbl = QLabel("开机自动启动")
        lbl.setStyleSheet(f"color: {t['text_main']}; font-size: 12.5px; font-weight: 600;")
        self.btn_autostart = QPushButton("关")
        self.btn_autostart.setFixedSize(46, 24)
        self.btn_autostart.setCursor(Qt.PointingHandCursor)
        self.btn_autostart.clicked.connect(self._toggle_autostart)
        rl.addWidget(lbl)
        rl.addStretch()
        rl.addWidget(self.btn_autostart)
        self.body_layout.addWidget(row)

        self.btn_shortcut = QPushButton("创建桌面快捷方式")
        self.btn_shortcut.clicked.connect(self.backend.cmd_make_shortcut)
        self.btn_shortcut.setCursor(Qt.PointingHandCursor)
        self.btn_shortcut.setFixedHeight(38)
        self.btn_shortcut.setStyleSheet(
            f"QPushButton {{ background: {t['bg_soft']}; color: {t['text_main']};"
            f" border-radius: 12px; padding: 0 12px; font-size: 12.5px; font-weight: 600;"
            f" text-align: left; }} QPushButton:hover {{ background: {t['bg_soft_hover']}; }}")
        self.body_layout.addWidget(self.btn_shortcut)

        self.btn_edge = QPushButton("打开 Edge（走代理）")
        self.btn_edge.clicked.connect(lambda: self.backend.cmd_launch_browser())
        self.btn_edge.setCursor(Qt.PointingHandCursor)
        self.btn_edge.setFixedHeight(38)
        self.btn_edge.setStyleSheet(self.btn_shortcut.styleSheet())
        self.body_layout.addWidget(self.btn_edge)

        self.lbl_info = QLabel("")
        self.lbl_info.setWordWrap(True)
        self.lbl_info.setStyleSheet(f"color: {t['text_sub']}; font-size: 10.5px;")
        self.body_layout.addWidget(self.lbl_info)

        log_title = QLabel("运行日志")
        log_title.setStyleSheet(f"color: {t['text_sub']}; font-size: 11.5px; font-weight: 700;")
        self.body_layout.addWidget(log_title)
        self.txt_log = QPlainTextEdit()
        self.txt_log.setReadOnly(True)
        self.txt_log.setFixedHeight(96)
        self.txt_log.setStyleSheet(
            f"QPlainTextEdit {{ background: {t['log_bg']}; color: {t['log_fg']};"
            f" border-radius: 12px; padding: 6px; font-family: Consolas, monospace; font-size: 10.5px; }}")
        self.body_layout.addWidget(self.txt_log)

        self.btn_quit = QPushButton("退出程序")
        self.btn_quit.setFixedHeight(32)
        self.btn_quit.setCursor(Qt.PointingHandCursor)
        self.btn_quit.clicked.connect(self.window.close)
        self.body_layout.addWidget(self.btn_quit)
        self.body_layout.addStretch(1)

    def _toggle_autostart(self):
        cur = bool(self.backend.snapshot()["autostart"])
        self.backend.cmd_autostart(not cur)

    def refresh(self, snap: dict, logs: list[str]):
        """用后端真实状态刷新: 自启开关状态 + 日志 + 信息行。"""
        t = self.theme
        on = bool(snap.get("autostart"))
        self.btn_autostart.setText("开" if on else "关")
        self.btn_autostart.setStyleSheet(
            f"QPushButton {{ background: {t['primary'] if on else '#D6C8BA'};"
            f" color: {'#FFFBF7' if on else t['text_main']}; border-radius: 12px;"
            f" font-size: 11.5px; font-weight: 700; }}")
        # 日志只显示真的: 后端事件流 (没有写死的假日志)
        tail = "\n".join(logs[-60:])
        if self.txt_log.toPlainText() != tail:
            self.txt_log.setPlainText(tail)
            sb = self.txt_log.verticalScrollBar()
            sb.setValue(sb.maximum())
        core = snap.get("core", {})
        self.lbl_info.setText(
            ("核心: 运行中" if core.get("running") else "核心: 未启动")
            + (f"\n当前线路: {core.get('route')}" if core.get("route") else "")
            + (f"\n{core.get('stats_text')}" if core.get("stats_text") else ""))


# ---------------------------------------------------------------- 主窗口 (咖啡豆卡片)
class CoffeeWindow(QWidget):
    """主界面 (316x316 卡片 + 两个弹窗)。纯前端: 只读 snapshot / 转发 cmd_* / 收事件。"""

    def __init__(self, backend: Backend | None = None, auto: bool = True, theme: dict | None = None):
        super().__init__()
        self.theme = DEFAULT_THEME.copy()
        if theme:
            self.theme.update(theme)
        self.backend = backend or Backend()
        self._logs: list[str] = []
        self._nodes_dialog: NodesDialog | None = None
        self._settings_dialog: SettingsDialog | None = None
        self._snap: dict = self.backend.snapshot()
        self._drag_pos: QPoint | None = None

        self.setWindowFlags(Qt.FramelessWindowHint)
        self.setAttribute(Qt.WA_TranslucentBackground)
        self.setFixedSize(348, 348)          # 留出阴影边距, 内部卡片 316x316

        self._bridge = _Bridge()
        self._build_ui()
        self._wire_backend()
        self.apply_theme(self.theme)
        self._render()

        # 定时: 让后端按需重新探测 Google (三态) —— 与测速/切线的即时探测互补
        self._timer = QTimer(self)
        self._timer.timeout.connect(self._on_timer)
        self._timer.start(8000)
        self._toast_timer = QTimer(self)
        self._toast_timer.setSingleShot(True)
        self._toast_timer.timeout.connect(self._hide_toast)

        if auto:
            # 启动自动化 (抓取/测速/启动核心/定时任务) 由后端跑, 前端不等它
            QTimer.singleShot(600, self.backend.startup)

    # ------------------------------------------------------------ 构建界面
    def _build_ui(self):
        outer = QVBoxLayout(self)
        outer.setContentsMargins(16, 16, 16, 16)

        self.card = QFrame()
        self.card.setObjectName("MainCard")
        self.card.setFixedSize(316, 316)
        shadow = QGraphicsDropShadowEffect(self.card)
        shadow.setBlurRadius(28)
        shadow.setOffset(0, 10)
        shadow.setColor(QColor(74, 55, 40, 46))
        self.card.setGraphicsEffect(shadow)
        outer.addWidget(self.card)

        layout = QVBoxLayout(self.card)
        layout.setContentsMargins(20, 20, 20, 20)
        layout.setSpacing(0)

        # 顶栏: 设置(左) + Google 三态 + 状态胶囊(右)
        top = QHBoxLayout()
        top.setSpacing(6)
        self.btn_settings = QPushButton("⚙")
        self.btn_settings.setFixedSize(36, 36)
        self.btn_settings.setCursor(Qt.PointingHandCursor)
        self.btn_settings.clicked.connect(self.open_settings)
        self.lbl_google = QLabel("")
        self.lbl_google.setStyleSheet(f"color: {self.theme['text_sub']}; font-size: 10.5px;")
        self.lbl_google.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
        self.lbl_status = QLabel("● 未加速")
        self.lbl_status.setObjectName("StatusPill")
        top.addWidget(self.btn_settings)
        top.addStretch(1)
        top.addWidget(self.lbl_google)
        top.addWidget(self.lbl_status)
        layout.addLayout(top)

        layout.addStretch(1)

        # 中央电源按钮
        self.power_btn = PowerButton()
        self.power_btn.clicked.connect(self._on_power)
        layout.addWidget(self.power_btn, alignment=Qt.AlignHCenter)

        # 测速进度条 (只在测速时显示, 参考稿没有 —— 但忙碌进度必须可见)
        self.prog = QProgressBar()
        self.prog.setRange(0, 100)
        self.prog.setTextVisible(False)
        self.prog.setFixedHeight(4)
        self.prog.setFixedWidth(180)
        self.prog.setStyleSheet(
            f"QProgressBar {{ background: {self.theme['bg_soft']}; border: none; border-radius: 2px; }}"
            f"QProgressBar::chunk {{ background: {self.theme['primary']}; border-radius: 2px; }}")
        self.prog.hide()
        layout.addSpacing(6)
        layout.addWidget(self.prog, alignment=Qt.AlignHCenter)
        layout.addStretch(1)

        # 两个辅按钮: 全局代理 & 拉取测速
        row = QHBoxLayout()
        row.setSpacing(10)
        self.btn_global = QPushButton("🌐 全局: 关")
        self.btn_global.setFixedHeight(40)
        self.btn_global.setCursor(Qt.PointingHandCursor)
        self.btn_global.clicked.connect(self._on_global)
        self.btn_refresh = QPushButton("↻ 拉取测速")
        self.btn_refresh.setFixedHeight(40)
        self.btn_refresh.setCursor(Qt.PointingHandCursor)
        self.btn_refresh.clicked.connect(self._on_refresh)
        row.addWidget(self.btn_global)
        row.addWidget(self.btn_refresh)
        layout.addLayout(row)

        layout.addSpacing(10)

        # 底部: 当前线路 (点击 → 线路/模式弹窗)
        self.btn_mode = QPushButton()
        self.btn_mode.setObjectName("ModeTrigger")
        self.btn_mode.setFixedHeight(40)
        self.btn_mode.setCursor(Qt.PointingHandCursor)
        self.btn_mode.clicked.connect(self.open_nodes)
        ml = QHBoxLayout(self.btn_mode)
        ml.setContentsMargins(12, 0, 12, 0)
        self.lbl_mode_name = QLabel("☕ 尚未选线")
        self.lbl_mode_ping = QLabel("—  ›")
        self.lbl_mode_ping.setStyleSheet(f"color: {self.theme['text_sub']}; font-size: 11px;")
        ml.addWidget(self.lbl_mode_name)
        ml.addStretch(1)
        ml.addWidget(self.lbl_mode_ping)
        layout.addWidget(self.btn_mode)

        # 轻提示 (参考稿 mini-toast)
        self.lbl_toast = QLabel(self.card)
        self.lbl_toast.setAlignment(Qt.AlignCenter)
        self.lbl_toast.setStyleSheet(
            "background: rgba(74, 55, 40, 0.9); color: #FFFBF7; font-size: 11.5px;"
            " border-radius: 12px; padding: 5px 12px;")
        self.lbl_toast.hide()

    # ------------------------------------------------------------ 主题
    def apply_theme(self, theme: dict):
        self.theme.update(theme)
        t = self.theme
        self.power_btn.set_theme(t)
        self.card.setStyleSheet(f"""
            QFrame#MainCard {{
                background: {t['bg_card']};
                border-radius: 28px;
                border: 1px solid {t['border']};
            }}
            QPushButton {{
                background: {t['bg_soft']};
                color: {t['text_main']};
                border: none;
                border-radius: 14px;
                font-size: 13px;
                font-weight: 600;
            }}
            QPushButton:hover {{ background: {t['bg_soft_hover']}; }}
            QLabel#StatusPill {{
                background: {t['bg_soft']}; color: {t['text_sub']};
                border-radius: 12px; padding: 5px 11px; font-size: 11.5px; font-weight: 700;
            }}
            QPushButton#ModeTrigger {{
                background: #FFFFFF;
                border: 1px solid {t['border']};
                border-radius: 14px;
            }}
            QPushButton#ModeTrigger:hover {{ border-color: {t['primary']}; }}
            QLabel {{ background: transparent; color: {t['text_main']}; font-size: 12.5px; font-weight: 600; }}
        """)

    # ------------------------------------------------------------ 接后端事件
    def _wire_backend(self):
        b = self.backend
        brid = self._bridge
        b.on("log", lambda m: brid.log.emit(str(m)))
        b.on("status", lambda: brid.status.emit())
        b.on("testprog", lambda pct, txt: brid.testprog.emit(float(pct or 0.0), str(txt or "")))
        b.on("speed_done", lambda rid, summary: brid.speed_done.emit(str(rid), summary))
        b.on("msg", lambda m: brid.msg.emit(str(m)))
        b.on("nodes", lambda: brid.nodes.emit())
        brid.log.connect(self._on_log)
        brid.status.connect(self._on_status_event)
        brid.testprog.connect(self._on_testprog)
        brid.speed_done.connect(self._on_speed_done)
        brid.msg.connect(self._on_msg)
        brid.nodes.connect(self._on_nodes_event)

    # ------------------------------------------------------------ 后端事件
    def _on_log(self, text: str):
        self._logs.append(text)
        if len(self._logs) > 400:
            self._logs = self._logs[-400:]
        if self._settings_dialog is not None and self._settings_dialog.isVisible():
            self._settings_dialog.refresh(self.backend.snapshot(), self._logs)

    def _on_status_event(self):
        self._render()

    def _on_testprog(self, pct: float, _txt: str):
        self._render()

    def _on_speed_done(self, _rid: str, _summary):
        self._render()

    def _on_msg(self, text: str):
        self.show_toast(text.replace("\n", " ")[:60])

    def _on_nodes_event(self):
        self._render()
        if self._nodes_dialog is not None and self._nodes_dialog.isVisible():
            self._nodes_dialog.reload_rows()

    def _on_timer(self):
        self.backend.tick()
        self._render()

    # ------------------------------------------------------------ 提示
    def show_toast(self, text: str, ms: int = 1800):
        self.lbl_toast.setText(text)
        self.lbl_toast.adjustSize()
        w = min(self.lbl_toast.width(), self.card.width() - 40)
        self.lbl_toast.setFixedWidth(w)
        self.lbl_toast.move((self.card.width() - w) // 2, self.card.height() - 70)
        self.lbl_toast.show()
        self.lbl_toast.raise_()
        self._toast_timer.start(ms)

    def _hide_toast(self):
        self.lbl_toast.hide()

    # ------------------------------------------------------------ 状态渲染 (只读 snapshot)
    def _status_text(self, snap: dict) -> str:
        test = snap["test"]
        busy = snap["busy"]
        if test["running"]:
            if test["auto"]:
                return "● 自动测速中…"
            return f"● 测速中 {int(test['progress'])}%"
        if busy["active"]:
            return f"● {busy['label'] or '处理中…'}"
        if snap["speed"]["pending"]:
            return "● 下载测速中…"
        return "● 加速中" if snap["core"]["running"] else "● 未加速"

    def _render(self):
        snap = self.backend.snapshot()
        self._snap = snap
        t = self.theme
        core, test, busy = snap["core"], snap["test"], snap["busy"]
        running = bool(core["running"])

        # ---- 状态胶囊
        self.lbl_status.setText(self._status_text(snap))
        if test["running"] or snap["speed"]["pending"]:
            self.lbl_status.setStyleSheet(
                f"QLabel#StatusPill {{ background: rgba(139,94,60,0.14); color: {t['primary']};"
                f" border-radius: 12px; padding: 5px 11px; font-size: 11.5px; font-weight: 700; }}")
        elif running:
            self.lbl_status.setStyleSheet(
                f"QLabel#StatusPill {{ background: rgba(91,140,90,0.16); color: {t['accent_on']};"
                f" border-radius: 12px; padding: 5px 11px; font-size: 11.5px; font-weight: 700; }}")
        else:
            self.lbl_status.setStyleSheet(
                f"QLabel#StatusPill {{ background: {t['bg_soft']}; color: {t['text_sub']};"
                f" border-radius: 12px; padding: 5px 11px; font-size: 11.5px; font-weight: 700; }}")

        # ---- Google 三态 (ok / 明确不可达 / 超时未确定 / 未检测)
        g = snap["google"]
        self.lbl_google.setText(g.get("short") or "")
        self.lbl_google.setToolTip(g.get("hint") or "")
        color = {"ok": t["accent_on"], "fail": t["accent_err"],
                 "warn": t["accent_warn"]}.get(g.get("level"), t["text_sub"])
        self.lbl_google.setStyleSheet(f"color: {color}; font-size: 10.5px;")

        # ---- 电源按钮 (忙碌/取消/排队都由 snapshot 决定; 不写死)
        if busy["active"] and not test["running"]:
            label = "处理中…"
            if "启动" in (busy["label"] or ""):
                label = "启动中…"
            elif "停止" in (busy["label"] or ""):
                label = "停止中…"
            self.power_btn.set_state(running, label, busy=True)
            self.power_btn.setEnabled(False)
        else:
            self.power_btn.set_state(running, "停止加速" if running else "开始加速",
                                     busy=bool(test["running"]))
            self.power_btn.setEnabled(not busy["active"])

        # ---- 全局代理按钮
        g_on = bool(snap["system_proxy"]["on"])
        self.btn_global.setText("🌐 全局: 开" if g_on else "🌐 全局: 关")
        self.btn_global.setStyleSheet(
            (f"QPushButton {{ background: {t['primary']}; color: #FFFBF7; border: none;"
             f" border-radius: 14px; font-size: 13px; font-weight: 600; }}") if g_on else
            (f"QPushButton {{ background: {t['bg_soft']}; color: {t['text_main']}; border: none;"
             f" border-radius: 14px; font-size: 13px; font-weight: 600; }}"
             f"QPushButton:hover {{ background: {t['bg_soft_hover']}; }}"))
        self.btn_global.setEnabled(not busy["active"])

        # ---- 拉取测速按钮: 文字/可用性跟真实状态 (测速中=取消 / 自动测速=排队)
        if test["running"]:
            self.btn_refresh.setText("⏳ 自动测速中…" if test["auto"] else "✕ 取消测速")
            self.btn_refresh.setEnabled(True)          # 可点: 取消 / 排队重测
        elif snap["fetch"]["running"]:
            self.btn_refresh.setText("⏳ 拉取中…")
            self.btn_refresh.setEnabled(False)
        elif busy["active"]:
            self.btn_refresh.setText("⏳ 请稍候")
            self.btn_refresh.setEnabled(False)
        else:
            self.btn_refresh.setText("↻ 拉取测速")
            self.btn_refresh.setEnabled(True)

        # ---- 进度条 (测速时可见)
        if test["running"]:
            self.prog.setValue(int(test["progress"]))
            self.prog.show()
        else:
            self.prog.hide()

        # ---- 底部: 当前线路 + 延迟 (真实来自 state/结果)
        route = core.get("route") or ""
        name_txt = route if len(route) <= 18 else route[:17] + "…"
        tags = "/".join(core.get("tags") or [])
        self.lbl_mode_name.setText("☕ " + (name_txt or "尚未选线") + (f"  [{tags}]" if tags else ""))
        self.lbl_mode_name.setToolTip(core.get("route_text") or "")
        dl = core.get("delay_ms")
        self.lbl_mode_ping.setText((f"{dl}ms" if dl is not None else "—") + "  ›")
        self.btn_mode.setEnabled(True)

        # ---- 弹窗同步 (只读 snapshot / 真实日志)
        if self._nodes_dialog is not None and self._nodes_dialog.isVisible():
            self._nodes_dialog.update_mode_buttons()
            self._nodes_dialog.btn_retest.setText(
                "✕ 取消测速" if (test["running"] and not test["auto"]) else "⟳ 重新测速")
        if self._settings_dialog is not None and self._settings_dialog.isVisible():
            self._settings_dialog.refresh(snap, self._logs)

    # ------------------------------------------------------------ 点击处理 (只转发给后端)
    def _on_power(self):
        self.backend.cmd_toggle_power()

    def _on_global(self):
        on = bool(self.backend.snapshot()["system_proxy"]["on"])
        if not on:
            ret = QMessageBox.question(
                self, "开启全局代理",
                "将把 Windows 系统代理改为 127.0.0.1:7890。\n\n"
                "原设置会自动备份，可随时点按钮关闭恢复。\n"
                "如遇网络异常，点「全局」按钮即可关闭。",
                QMessageBox.Yes | QMessageBox.No, QMessageBox.No)
            if ret != QMessageBox.Yes:
                return
            self.backend.cmd_global(True)
        else:
            self.backend.cmd_global(False)

    def _on_refresh(self):
        self.backend.cmd_fetch_and_test()

    # ------------------------------------------------------------ 弹窗
    def open_nodes(self):
        if self._nodes_dialog is None:
            self._nodes_dialog = NodesDialog(self.backend, self.theme, self)
        self._nodes_dialog.refresh_all()
        self._nodes_dialog.move(self.mapToGlobal(QPoint(32, 32)))
        self._nodes_dialog.show()
        self._nodes_dialog.raise_()

    def open_settings(self):
        if self._settings_dialog is None:
            self._settings_dialog = SettingsDialog(self, self.backend, self.theme, self)
        self._settings_dialog.refresh(self.backend.snapshot(), self._logs)
        self._settings_dialog.move(self.mapToGlobal(QPoint(32, 32)))
        self._settings_dialog.show()
        self._settings_dialog.raise_()

    # ------------------------------------------------------------ 无边框拖动
    def mousePressEvent(self, event):
        if event.button() == Qt.LeftButton:
            self._drag_pos = event.globalPosition().toPoint() - self.frameGeometry().topLeft()

    def mouseMoveEvent(self, event):
        if self._drag_pos is not None and (event.buttons() & Qt.LeftButton):
            self.move(event.globalPosition().toPoint() - self._drag_pos)

    def mouseReleaseEvent(self, event):
        self._drag_pos = None

    def closeEvent(self, event):
        self._timer.stop()
        try:
            self.backend.close()
        except Exception:
            pass
        if self._nodes_dialog is not None:
            self._nodes_dialog.hide()
        if self._settings_dialog is not None:
            self._settings_dialog.hide()
        event.accept()
        super().closeEvent(event)