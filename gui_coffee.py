# -*- coding: utf-8 -*-
"""咖啡豆风格前端 (PySide6) —— 「前端层」：只做 点击 / 信号转发 / 状态显示。

参考稿: docs/frontend-ref/前端参考.py (视觉/布局) + docs/frontend-ref/前段参考.html
(同一套主题变量)。参考稿里的占位假数据 (random 测速、900ms 模拟、写死的 nodes/logs)
在这里**全部不保留** —— 所有显示都来自 `gui_backend.Backend` 的 snapshot()/nodes()
与事件; 每个按钮都转发成 Backend 的 cmd_*() 命令。

契约见 docs/frontend_contract.md。
"""
from __future__ import annotations

import base64
import threading
import time
from pathlib import Path   # 行按钮兜底名 (Path(exe).stem); 缺了会在点击时静默抛 NameError
from PySide6.QtCore import (Property, QEasingCurve, QObject, QPoint, QParallelAnimationGroup,
    QPropertyAnimation, QSize, Qt, QTimer, Signal)
from PySide6.QtGui import QBrush, QColor, QIcon, QLinearGradient, QPainter, QPen
from PySide6.QtWidgets import (
    QDialog, QFileDialog, QFrame, QGraphicsDropShadowEffect, QHBoxLayout, QInputDialog, QLabel,
    QLineEdit, QMessageBox, QPlainTextEdit, QProgressBar, QPushButton, QScrollArea,
    QSizePolicy, QVBoxLayout, QWidget,
)

from gui_backend import Backend
from app_launcher import icon_path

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

FAST_MS = 200      # 固定档兜底 (没有相对基准时; 与参考稿一致)
OK_MS = 400
REL_PARITY = 1.25  # 相对分档: ≤ 本批最快 × 1.25 → 绿 (与最快基本持平)
REL_MID = 2.0      # ≤ 本批最快 × 2 → 黄; 更高 → 红
MAX_NODE_ROWS = 200


def _delay_level(delay_ms, best_ms) -> str:
    """延迟相对分档: 以本批候选的**最快延迟**为基准 (用户拍板"用相对的方式")。

    全池偏慢 (最快的也 700+ ms) 时, 只有明显掉队的才标黄/红;
    全池偏快 (100ms 级) 时比例同样收紧, 不会再拿 200/400 的绝对线误判。
    没有基准 (还没测速) 时退回固定档, 保证不退化。纯展示, 不影响选线口径。
    """
    if delay_ms is None:
        return "muted"
    d = int(delay_ms)
    if best_ms and best_ms > 0:
        if d <= best_ms * REL_PARITY:
            return "green"
        if d <= best_ms * REL_MID:
            return "yellow"
        return "red"
    if d < FAST_MS:
        return "green"
    if d < OK_MS:
        return "yellow"
    return "red"


def _ping_color(theme: dict, delay_ms, best_ms=None) -> str:
    """配色: green=抹茶 / yellow=肉桂 / red=焙茶; 没测出延迟 → 灰。"""
    level = _delay_level(delay_ms, best_ms)
    return {"green": theme["accent_on"], "yellow": theme["accent_warn"],
            "red": theme["accent_err"]}.get(level, theme["text_sub"])


# ---------------------------------------------------------------- 通用 QSS 模板 (消除内联 setStyleSheet 重复)
def _soft_button_qss(t: dict, radius: int = 12, height_font: str = "12.5px") -> str:
    """软底色主按钮 (设置弹窗里的整行按钮)。"""
    return (f"QPushButton {{ background: {t['bg_soft']}; color: {t['text_main']};"
            f" border-radius: {radius}px; padding: 0 12px; font-size: {height_font};"
            f" font-weight: 600; text-align: left; }}"
            f"QPushButton:hover {{ background: {t['bg_soft_hover']}; }}")


def _pop_anim(dialog) -> QPropertyAnimation:
    """弹窗「圆滚滚」弹出动画: 缩放 0.6→1 (OutBack 过冲回弹) + 淡入, 260ms。

    过冲 = OutBack 的曲线超过 1 再落回来, 面板视觉上像果冻一样鼓一下再收住。
    """
    geo = dialog.frameGeometry()
    # setFixedSize 会把尺寸动画钉死 (resize 被钳制): 先解除固定, 动画结束再锁回。
    dialog._lock_size(False)

    a_size = QPropertyAnimation(dialog, b"size")
    a_size.setDuration(260)
    a_size.setStartValue(QSize(int(geo.width() * 0.6), int(geo.height() * 0.6)))
    a_size.setEndValue(QSize(geo.width(), geo.height()))
    a_size.setEasingCurve(QEasingCurve.OutBack)

    a_fade = QPropertyAnimation(dialog, b"windowOpacity")
    a_fade.setDuration(160)
    a_fade.setStartValue(0.0)
    a_fade.setEndValue(1.0)
    a_fade.setEasingCurve(QEasingCurve.OutQuad)

    def _keep_center():
        """缩放时保持弹窗中心不动 (size 动画默认钉住左上角, 会往右下歪)。"""
        g = dialog.frameGeometry()
        g.moveCenter(geo.center())
        dialog.move(g.topLeft())

    a_size.valueChanged.connect(lambda _v: _keep_center())
    group = QParallelAnimationGroup(dialog)
    group.addAnimation(a_size)
    group.addAnimation(a_fade)
    group.finished.connect(lambda: dialog._lock_size(True))
    return group


def _back_anim(dialog) -> QParallelAnimationGroup:
    """弹窗「返回键」收起动画: 缩小 1→0.6 (InBack) + 淡出, 结束后回调 _finish_back。

    与 _pop_anim 对称: 打开是果冻鼓开 (OutBack), 返回是果冻咽下去 (InBack), Q 弹不生硬。
    """
    geo = dialog.frameGeometry()
    dialog._lock_size(False)   # 同 _pop_anim: 不解除固定, 缩放会被 Qt 钳掉

    a_size = QPropertyAnimation(dialog, b"size")
    a_size.setDuration(240)
    a_size.setStartValue(QSize(geo.width(), geo.height()))
    a_size.setEndValue(QSize(int(geo.width() * 0.6), int(geo.height() * 0.6)))
    a_size.setEasingCurve(QEasingCurve.InBack)

    a_fade = QPropertyAnimation(dialog, b"windowOpacity")
    a_fade.setDuration(180)
    a_fade.setStartValue(1.0)
    a_fade.setEndValue(0.0)
    a_fade.setEasingCurve(QEasingCurve.InQuad)

    def _keep_center():
        """缩小时同样保持中心不动 (与弹出动画同一套居中逻辑)。"""
        g = dialog.frameGeometry()
        g.moveCenter(geo.center())
        dialog.move(g.topLeft())

    a_size.valueChanged.connect(lambda _v: _keep_center())
    group = QParallelAnimationGroup(dialog)
    group.addAnimation(a_size)
    group.addAnimation(a_fade)
    group.finished.connect(dialog._finish_back)
    return group


def _status_pill_qss(t: dict, bg: str, color: str) -> str:
    """主窗口右上角状态胶囊 (三分支共用同一布局, 只有底色/前景色不同)。"""
    return (f"QLabel#StatusPill {{ background: {bg}; color: {color};"
            f" border-radius: 12px; padding: 5px 11px; font-size: 11.5px;"
            f" font-weight: 700; }}")


def _global_btn_qss(t: dict, on: bool) -> str:
    """主窗口「全局代理」按钮: 开=主色实心, 关=软底可 hover。"""
    if on:
        return (f"QPushButton {{ background: {t['primary']}; color: #FFFBF7; border: none;"
                f" border-radius: 14px; font-size: 13px; font-weight: 600; }}")
    return (f"QPushButton {{ background: {t['bg_soft']}; color: {t['text_main']}; border: none;"
            f" border-radius: 14px; font-size: 13px; font-weight: 600; }}"
            f"QPushButton:hover {{ background: {t['bg_soft_hover']}; }}")


# ---------------------------------------------------------------- 桥: 后台线程 → 界面线程
class _Bridge(QObject):
    """后台事件 → 界面线程 的 Qt 信号桥。

    gui_backend.Backend 的回调是在 worker 线程里被调的, 直接碰控件不安全;
    这里把它们转成 Qt 信号 (信号在后台线程 emit, 接收槽在界面线程 → Qt 自动排队)。
    """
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
        """圆形电源按钮: 108x108, 自己画 (渐变圆 + 电源图标 + 呼吸光环, 参考稿的 PowerButton)。"""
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
        """Qt 动画属性 getter: 当前呼吸光环相位 (0..1)。"""
        return self.pulse

    def setPulseValue(self, val: float):
        """Qt 动画属性 setter: 每帧由 QPropertyAnimation 驱动, 触发 paintEvent 重绘。"""
        self.pulse = val
        self.update()

    # 注意: 必须用 PySide6 的 Property (不是 Python 内置 property) 声明为 Qt 属性,
    # 否则 QPropertyAnimation(b"pulseValue") 找不到该属性, 呼吸光环动画不生效
    # (stderr 会刷 "trying to animate a non-existing property pulseValue")。
    pulseValue = Property(float, getPulseValue, setPulseValue)

    def set_state(self, running: bool, label: str, busy: bool = False):
        """按后端真实状态设置外观: running=核心在跑(绿色+呼吸光环), busy=忙碌(灰色禁用态)。

        呼吸光环只在「真的在跑且不在忙」时动 (忙的时候该显示"启动中…"这类文案, 不是光环)。
        label 由前端根据 snapshot 算好 (开始加速 / 停止加速 / 启动中… / 处理中…)。
        """
        self.running = bool(running)
        self.busy = bool(busy)
        self.label = label
        # 呼吸光环只在"看得见"的时候跑: 窗口隐藏/offscreen 时继续每帧重绘是纯空耗
        # (弱机器/CI runner 上会把界面线程长期占满, 表现为"越来越卡、最后像卡死")
        animate = self.running and not self.busy and self.isVisible()
        if animate:
            if self._anim.state() != QPropertyAnimation.Running:
                self._anim.start()
        else:
            self._anim.stop()
            self.pulse = 0.0
        self.update()

    def showEvent(self, event):
        super().showEvent(event)
        self.set_state(self.running, self.label, self.busy)

    def hideEvent(self, event):
        self._anim.stop()
        super().hideEvent(event)

    def set_theme(self, theme: dict):
        """主题切换时换配色字典并重绘 (光环/主圆/图标颜色都从 theme 取)。"""
        self.theme = theme
        self.update()

    def paintEvent(self, event):
        """自绘: 呼吸光环(运行中) → 渐变主圆 (颜色按 running/busy/按下 区分) → 电源图标 + 文案。"""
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
        """弹窗基类 (参考稿 BasePopupDialog): 无边框圆角面板 + 标题栏(× 关闭) + 可滚动内容区。

        非模态 (setModal(False) + show()): 方便主窗口与弹窗并存, 也让离屏测试不用 exec() 阻塞。
        """
        super().__init__(parent)
        self.setWindowFlags(Qt.FramelessWindowHint | Qt.Dialog)
        self.setAttribute(Qt.WA_TranslucentBackground)
        self.setModal(False)
        self.setFixedSize(*size)
        self._base_size = tuple(size)     # 动画缩放后要能复位回的基准尺寸
        self.anim_enabled = True          # 「界面动效」开关 (设置里可关, 打开时由主窗注入)

        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        self.panel = QFrame()
        self.panel.setObjectName("PopupPanel")
        outer.addWidget(self.panel)

        layout = QVBoxLayout(self.panel)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)

        header = QFrame()
        self._header = header               # 标题栏 = 拖动把手 (无边框窗口靠它移动)
        header.setObjectName("PopupHeader")
        header.setCursor(Qt.CursorShape.OpenHandCursor)
        h_layout = QHBoxLayout(header)
        h_layout.setContentsMargins(12, 10, 12, 10)
        title_lbl = QLabel(title)
        title_lbl.setStyleSheet("font-size: 13.5px; font-weight: 700;")
        # 返回键 (‹): 播 Q 弹收起动画后回主窗口 —— 与右上角 × (直接隐藏) 并存
        self.btn_back = QPushButton("‹")
        self.btn_back.setFixedSize(26, 26)
        self.btn_back.setCursor(Qt.PointingHandCursor)
        self.btn_back.setToolTip("返回")
        self.btn_back.clicked.connect(self.go_back)
        self.btn_close = QPushButton("×")
        self.btn_close.setFixedSize(26, 26)
        self.btn_close.setCursor(Qt.PointingHandCursor)
        self.btn_close.clicked.connect(self.hide)
        h_layout.addWidget(self.btn_back)
        h_layout.addSpacing(6)
        h_layout.addWidget(title_lbl)
        h_layout.addStretch()
        # 顶栏右侧自带一份状态区 (G 三态 + 运行/忙碌胶囊): 主窗被弹窗挡住时,
        # 「现在在做什么」仍然可见 (用户要求, 尤其线路列表).
        self.lbl_g = QLabel("G")
        self.lbl_g.setFixedSize(20, 20)
        self.lbl_g.setAlignment(Qt.AlignCenter)
        self.lbl_g.hide()          # 未检测时整枚隐藏 (不留空框)
        self.lbl_pop_status = QLabel("")
        self.lbl_pop_status.setObjectName("StatusPill")
        self.lbl_pop_status.setMinimumWidth(132)   # 与主窗同口径, 文案不被截断
        h_layout.addWidget(self.lbl_g)
        h_layout.addSpacing(6)
        h_layout.addWidget(self.lbl_pop_status)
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
        self._pop_group = None            # 圆滚滚弹出动画 (每次 show() 重放)
        self._back_group = None           # 返回键收起动画 (防重入)
        self._drag_pos: QPoint | None = None
        self._window = parent             # 主窗口 (状态区数据源; 可能为 None)
        self.theme = dict(theme)          # 状态胶囊配色直接用主题变量

    # ---- 无边框窗口拖动: 按住标题栏 (用户报障: "打开二级菜单之后也可以移动这个 app")
    #      限定标题栏而不是整个窗口 —— 内容区有列表/滚动条, 全屏可拖会和滚动/点击打架。
    def mousePressEvent(self, event):
        super().mousePressEvent(event)
        try:
            if self._header.geometry().contains(event.position().toPoint()):
                self._drag_pos = (event.globalPosition().toPoint()
                                  - self.frameGeometry().topLeft())
        except Exception:
            self._drag_pos = None

    def mouseMoveEvent(self, event):
        super().mouseMoveEvent(event)
        if self._drag_pos is not None and (event.buttons() & Qt.LeftButton):
            self.move(event.globalPosition().toPoint() - self._drag_pos)

    def mouseReleaseEvent(self, event):
        super().mouseReleaseEvent(event)
        self._drag_pos = None

    def _lock_size(self, lock: bool = True):
        """锁定/解锁窗口尺寸。

        setFixedSize 的含义是最小=最大=该尺寸, Qt 会钳掉一切 resize() ——
        缩放动画 (QPropertyAnimation(b"size")) 因此完全失效 (实测宽度恒定)。
        所以动画前解锁, 动画结束后锁回; setFixedSize 自带一次 resize 到基准,
        顺带把被中途 stop 留下的半截尺寸复位干净。
        """
        if lock:
            self.setFixedSize(*self._base_size)
        else:
            self.setMinimumSize(0, 0)
            self.setMaximumSize(16777215, 16777215)   # = QWIDGETSIZE_MAX

    def showEvent(self, event):
        """每次显示都重放弹出动画 (缩放过冲回弹 + 淡入)。"""
        super().showEvent(event)
        # 上次收起动画可能停在缩小/半透明状态: 先复位尺寸与不透明度, 弹出动画才干净
        self.setWindowOpacity(1.0)
        self.setFixedSize(*self._base_size)
        if self._pop_group is not None:
            self._pop_group.stop()
        # 打开瞬间就有状态 (不等下一个后端事件); 失败也不影响显示
        try:
            if self._window is not None:
                self.refresh_status(self._window.backend.snapshot())
        except Exception:
            pass
        if not self.anim_enabled:
            return                      # 「界面动效」关闭: 复位后直接全尺寸显示, 无缩放
        self._pop_group = _pop_anim(self)
        self._pop_group.start()

    def go_back(self):
        """返回键: 播放收起动画 (InBack 缩小+淡出), finished 里真正 hide()。

        动画期间再点返回直接忽略 (_back_group 防重入); × 关闭不走动画 (保持原行为)。
        """
        if self._back_group is not None and self._back_group.state() == QPropertyAnimation.Running:
            return
        if self._pop_group is not None:
            self._pop_group.stop()
        self._back_group = _back_anim(self)
        self._back_group.start()

    def refresh_status(self, snap: dict) -> None:
        """顶栏自带的状态区 (G 三态 + 运行/忙碌胶囊), 与主窗同一口径。

        文案直接问主窗的 _status_text (避免两处规则漂移); 配色用主题变量。
        """
        t = self.theme
        text = ""
        win = getattr(self, "_window", None)
        if win is not None and hasattr(win, "_status_text"):
            try:
                text = win._status_text(snap)
            except Exception:
                text = ""
        self.lbl_pop_status.setText(text)
        self.lbl_pop_status.setVisible(bool(text))
        core, test = snap.get("core") or {}, snap.get("test") or {}
        if test.get("running") or (snap.get("speed") or {}).get("pending"):
            bg, fg = "rgba(139,94,60,0.14)", t["primary"]
        elif core.get("running"):
            bg, fg = "rgba(91,140,90,0.16)", t["accent_on"]
        else:
            bg, fg = t["bg_soft"], t["text_sub"]
        self.lbl_pop_status.setStyleSheet(_status_pill_qss(t, bg, fg))
        g = snap.get("google") or {}
        if not g.get("verdict"):
            self.lbl_g.hide()
            return
        self.lbl_g.show()
        b = {"ok": t["accent_on"], "fail": t["accent_err"],
             "warn": t["accent_warn"]}.get(g.get("level"), t["bg_soft"])
        self.lbl_g.setToolTip(g.get("hint") or "")
        self.lbl_g.setStyleSheet(
            f"color:#fff; background:{b}; border-radius:10px;"
            f"font-size:11px; font-weight:700;")

    def _finish_back(self):
        """收起动画结束: 真正藏掉并复位 (尺寸/不透明度), 下次打开弹出动画从头放。"""
        self.hide()
        self.setWindowOpacity(1.0)
        self.setFixedSize(*self._base_size)

    def apply_theme(self, t: dict):
        """把主题色刷到弹窗面板/按钮 (颜色都来自 DEFAULT_THEME, 改主题只改那一处)。"""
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
            /* 美化原生滚动条: 细圆角、主题色; 去掉上下箭头与分页空白, 不再是那条丑粗灰条 */
            QScrollBar:vertical {{ background: transparent; width: 8px; margin: 0; }}
            QScrollBar::handle:vertical {{ background: {t['primary']}55; border-radius: 4px; min-height: 26px; }}
            QScrollBar::handle:vertical:hover {{ background: {t['primary']}; }}
            QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {{ height: 0; border: none; }}
            QScrollBar::up-arrow:vertical, QScrollBar::down-arrow:vertical {{ image: none; border: none; }}
            QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical {{ background: transparent; }}
            QWidget {{ background: transparent; }}
        """)


# ---------------------------------------------------------------- 线路选择弹窗
class NodesDialog(BasePopupDialog):
    """线路选择: 选线模式 (延迟最低/访问最快/下载最快) + 节点列表 + 重新测速 + 自定义线路。

    数据全部来自 `backend.nodes()` / backend.snapshot() —— 没有任何写死的节点。
    """

    def __init__(self, backend: Backend, theme: dict, parent=None):
        """线路选择弹窗: 选线模式 3 选 1 + 搜索 + ⟳ 重新测速 + ＋ 自定义线路 + 节点列表。

        所有行来自 `backend.nodes()` (真结果), 当前线路带 ★; 点击行 → backend.cmd_select_node()。
        """
        super().__init__("选择加速线路", theme, parent, size=(420, 620))
        self.backend = backend
        self.theme = dict(theme)
        self.row_buttons: dict[str, QPushButton] = {}     # 节点名 → 行按钮 (与列表一一对应)
        self.row_labels: dict[str, tuple] = {}            # 节点名 → (名称/速度/延迟/G标) 子标签
        self._row_qss_ready = False                       # 行样式只挂一次, 不逐行编译
        self._placeholder: QLabel | None = None           # 空态占位行 (复用)
        self._row_sig: dict[str, tuple] = {}              # 行显示签名: 内容没变就跳过刷新
        self._search_timer = QTimer(self)                 # 搜索防抖: 连击只刷最后一次
        self._search_timer.setSingleShot(True)
        self._search_timer.timeout.connect(self.reload_rows)
        _t0 = self.theme                                 # G 标两种配色各备一份, 避免逐行格式化
        self._gmark_qss_on = (f"color:#fff; background:{_t0['accent_on']}; border-radius:8px;"
                              f" font-size:10px; font-weight:700;")
        self._gmark_qss_off = (f"color:#fff; background:{_t0['accent_err']}; border-radius:8px;"
                               f" font-size:10px; font-weight:700;")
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

    @property
    def row_names(self) -> list[str]:
        """当前列表里的节点名 (按显示顺序) —— 直接从 row_buttons 推出来, 不另存一份。"""
        return list(self.row_buttons)

    @staticmethod
    def _mode_qss(t: dict) -> str:
        """选线模式按钮 (延迟/手动/均衡) 的 QSS: 未选中灰底, 选中主色底。"""
        return (f"QPushButton {{ background: {t['bg_soft']}; color: {t['text_sub']};"
                f" border: none; border-radius: 10px; font-size: 12px; font-weight: 600; }}"
                f"QPushButton:checked {{ background: {t['primary']}; color: #FFFBF7; }}")

    def _on_search(self, _text: str):
        """搜索框变化 → 延迟一小会儿再刷新 (防抖)。

        逐字输入时每敲一键就全量刷 200 行会连续卡顿; 停手 120ms 后只刷一次,
        配合行内容差量更新 (见 _update_row), 单次刷新只剩布局成本。
        """
        self._search_timer.start(120)

    def _on_custom(self):
        """「＋ 自定义线路」: 粘贴 URI/订阅 → 交给后端 add_custom_routes (成功后 nodes 事件会刷新列表)。"""
        text, ok = QInputDialog.getMultiLineText(
            self, "添加自定义线路",
            "粘贴 vmess:// / vless:// / trojan:// / ss:// 链接或订阅地址（每行一个）:")
        if ok and text and text.strip():
            self.backend.cmd_add_custom_routes(text.strip())

    def update_mode_buttons(self):
        """只同步 3 个模式按钮的选中态 (轻量, 每次 status 刷新都调; 不重建列表)。"""
        mode = self.backend.snapshot()["mode"]["id"]
        for m, b in self.mode_buttons.items():
            b.setChecked(m == mode)

    @staticmethod
    def _row_qss(t: dict) -> str:
        """节点行统一样式 (整表只挂一次; 每行不再各自编译 QSS)。"""
        return (
            f"QPushButton.NodeRow {{ background: {t['bg_soft']}; border: 1px solid transparent;"
            f" border-radius: 12px; padding: 0 8px; text-align: left; }}"
            f"QPushButton.NodeRow:hover {{ background: {t['bg_soft_hover']}; }}"
            f"QPushButton.NodeRow[current=\"true\"] {{ background: #FFFFFF;"
            f" border-color: {t['primary']}; }}")

    def _make_row(self, r: dict) -> QPushButton:
        """新建一行 (仅在出现新节点时才调用)。"""
        name = str(r.get("name") or "")
        btn = QPushButton()
        btn.setObjectName("NodeRow")
        btn.setCursor(Qt.PointingHandCursor)
        btn.setFixedHeight(42)
        inner = QHBoxLayout(btn)
        inner.setContentsMargins(6, 0, 6, 0)
        gmark = QLabel("G")
        gmark.setFixedSize(16, 16)
        gmark.setAlignment(Qt.AlignCenter)
        nm = QLabel()
        nm.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Preferred)
        sl = QLabel()
        pl = QLabel()
        inner.addWidget(gmark)
        inner.addWidget(nm, 1)
        inner.addWidget(sl)
        inner.addWidget(pl)
        btn.clicked.connect(lambda _=False, n=name: self._pick(n))
        self.row_labels[name] = (nm, sl, pl, gmark)
        self._update_row(btn, r)
        return btn

    def _update_row(self, btn: QPushButton, r: dict) -> None:
        """刷新一行的文本/配色 (不重建控件, 不逐行编译 QSS)。"""
        name = str(r.get("name") or "")
        parts = self.row_labels.get(name)
        if not parts:
            return
        nm, sl, pl, gm = parts
        cur = bool(r.get("current"))
        ping = r.get("delay_ms")
        dead = bool(r.get("_dead"))
        flapping = bool(r.get("flap"))
        disp = ("★ " if cur else "") + (name if len(name) <= 22 else name[:21] + "…")
        if dead:
            disp += " [停]"
        elif flapping:
            disp += " [抖]"
        sig = (disp, str(r.get("speed") or "—"),
               f"{ping}ms" if ping is not None else "—", bool(r.get("g_ok")),
               getattr(self._window, "_fastest_ms", None))   # 基准变 → 颜色要重算
        if self._row_sig.get(name) == sig:
            return                      # 内容与上轮一致: 跳过整行刷新 (搜索场景大头)
        self._row_sig[name] = sig
        t = self.theme
        nm.setText(disp)
        nm.setStyleSheet(f"color: {t['text_sub'] if dead else (t['accent_warn'] if flapping else t['text_main'])};")
        nm.setToolTip("连续失败达到阈值, 已从自动选线中停用 (测通会自动恢复)" if dead
                      else ("Google 可达性反复横跳, 已降级为不主动选用" if flapping else ""))
        sl.setText(str(r.get("speed") or "—"))
        pl.setText(f"{ping}ms" if ping is not None else "—")
        # 相对分档基准在主窗 (_render 每轮刷新); 注意基类存的是 _window,
        # 不能用 self.window (那是 QWidget 的方法, 永远取不到基准)
        best = getattr(self._window, "_fastest_ms", None)
        pl.setStyleSheet(
            f"color: {_ping_color(t, ping, best)};"
            f" font-size: 11.5px; font-weight: 700;")
        gok = bool(r.get("g_ok"))
        gm.setStyleSheet(self._gmark_qss_on if gok else self._gmark_qss_off)
        gm.setToolTip("本节点本轮可通 Google" if gok else "本轮未测到 Google 延迟")
        want = "true" if cur else "false"
        if btn.property("current") != want:
            btn.setProperty("current", want)
            st = btn.style()
            st.unpolish(btn)
            st.polish(btn)

    def reload_rows(self):
        """按后端最新数据刷新列表: **复用已有行**, 只增删差异部分 (切排序不再整表重建)。

        用户报障「切换排序很卡」—— 100+ 节点时每行新建按钮/标签 + 编译 QSS,
        在界面线程要 ~100ms; 现在只有新出现的行才建控件, 其余只改文本。
        """
        q = self.ent_search.text().strip().lower()
        rows = self.backend.nodes(query=q, limit=MAX_NODE_ROWS)
        t = self.theme
        if not self._row_qss_ready:
            self.list_host.setStyleSheet(self._row_qss(t))
            self._row_qss_ready = True

        wanted = {r["name"]: r for r in rows}

        # 1) 删掉不再需要的行
        for name, btn in list(self.row_buttons.items()):
            if name not in wanted:
                self.list_layout.removeWidget(btn)
                btn.setParent(None)
                btn.deleteLater()
                del self.row_buttons[name]
                self.row_labels.pop(name, None)
                self._row_sig.pop(name, None)

        # 2) 新增缺失行 + 更新全部行内容; 顺序不符才挪位置
        for idx, r in enumerate(rows):
            name = r["name"]
            btn = self.row_buttons.get(name)
            if btn is None:
                btn = self._make_row(r)
                self.row_buttons[name] = btn
                self.list_layout.insertWidget(idx, btn)
            else:
                self._update_row(btn, r)
                cur_idx = self.list_layout.indexOf(btn)
                if 0 <= cur_idx != idx:
                    self.list_layout.removeWidget(btn)
                    self.list_layout.insertWidget(idx, btn)

        # 3) 空态占位行 (复用一个实例)
        has_ph = (self._placeholder is not None
                  and self.list_layout.indexOf(self._placeholder) >= 0)
        if rows:
            if has_ph:
                self.list_layout.removeWidget(self._placeholder)
                self._placeholder.setParent(None)
                self._placeholder.deleteLater()
                self._placeholder = None
                has_ph = False
        elif not has_ph:
            total = self.backend.snapshot()["node_count"]
            ph = QLabel("⏳ 节点测速后显示在这里" if total else
                        "没有节点，请回到主界面点「拉取测速」")
            ph.setAlignment(Qt.AlignCenter)
            ph.setStyleSheet(f"color: {t['text_sub']}; font-size: 12px; padding: 24px 0;")
            self.list_layout.addWidget(ph)
            self._placeholder = ph
            has_ph = True
        total = self.backend.snapshot()["node_count"]
        if rows:
            self.lbl_count.setText(f"共 {total} 个可用节点" + ("（已搜索）" if q else ""))
        else:
            if q:
                self.lbl_count.setText("没有匹配的节点")
            elif total:
                self.lbl_count.setText(f"共 {total} 个节点尚未测速，点「拉取测速」后即可选择")
            else:
                self.lbl_count.setText("暂无可用节点，请先点「拉取测速」")
        self.update_mode_buttons()


    def _pick(self, name: str):
        """点了某个节点行: 转发给后端手动选线, 并关掉弹窗 (参考稿行为)。"""
        self.backend.cmd_select_node(name)
        self.hide()
    def refresh_all(self):
        """打开弹窗时调: 模式按钮 + 节点列表都按最新后端状态重建。"""
        self.update_mode_buttons()
        self.reload_rows()


# ---------------------------------------------------------------- 设置与日志弹窗
class SettingsDialog(BasePopupDialog):
    """设置与运行日志: 开机自启(真) / 桌面快捷方式(真) / 打开 Edge(真) / 日志(真) / 退出。"""

    def __init__(self, window, backend: Backend, theme: dict, parent=None):
        """设置与日志弹窗: 开机自启(真开关) / 桌面快捷方式 / 打开 Edge(走代理) / 退出 / 真实日志。

        开关状态、日志文本都不是写死的: 由 CoffeeWindow 在每次 _render() 时用
        snapshot()["autostart"] 与后端 log 事件流来刷新 (refresh)。
        """
        super().__init__("设置与日志", theme, parent, size=(380, 560))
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

        row_anim = QFrame()
        row_anim.setStyleSheet(f"background: {t['bg_soft']}; border-radius: 12px;")
        ra = QHBoxLayout(row_anim)
        ra.setContentsMargins(12, 8, 12, 8)
        lbl_anim = QLabel("界面动效")
        lbl_anim.setStyleSheet(f"color: {t['text_main']}; font-size: 12.5px; font-weight: 600;")
        lbl_anim.setToolTip("打开二级菜单时的居中缩放放大动效 (可关闭)")
        self.btn_animation = QPushButton("开")
        self.btn_animation.setFixedSize(46, 24)
        self.btn_animation.setCursor(Qt.PointingHandCursor)
        self.btn_animation.clicked.connect(self._toggle_animation)
        ra.addWidget(lbl_anim)
        ra.addStretch()
        ra.addWidget(self.btn_animation)
        self.body_layout.addWidget(row_anim)

        self.btn_shortcut = QPushButton("创建桌面快捷方式")
        self.btn_shortcut.clicked.connect(self.backend.cmd_make_shortcut)
        self.btn_shortcut.setCursor(Qt.PointingHandCursor)
        self.btn_shortcut.setFixedHeight(38)
        self.btn_shortcut.setStyleSheet(_soft_button_qss(t))
        self.body_layout.addWidget(self.btn_shortcut)

        self.btn_edge = QPushButton("打开 Edge（走代理）")
        self.btn_edge.clicked.connect(lambda: self.backend.cmd_launch_browser())
        self.btn_edge.setCursor(Qt.PointingHandCursor)
        self.btn_edge.setFixedHeight(38)
        self.btn_edge.setStyleSheet(self.btn_shortcut.styleSheet())
        self.body_layout.addWidget(self.btn_edge)

        # 手动回归: 立即跑一遍完整检查 (列表/快照/核心/线路/出网/系统代理),
        # 结果走后端日志流 (这里点一下, "运行日志"框里就能看到逐项结论)
        self.btn_regression = QPushButton("↻ 立即回归检查")
        self.btn_regression.clicked.connect(self._run_regression)
        self.btn_regression.setCursor(Qt.PointingHandCursor)
        self.btn_regression.setFixedHeight(38)
        self.btn_regression.setToolTip("检查节点列表能否刷出来、连接能否正常连、展示数据是否完整\n(每轮测速完成后也会自动跑一次)")
        self.btn_regression.setStyleSheet(self.btn_shortcut.styleSheet())
        self.body_layout.addWidget(self.btn_regression)

        # 软件内更新: 版本信息行 + 覆盖安装按钮 (数据来自 cmd_update_status, 不写死)
        row_upd = QFrame()
        row_upd.setStyleSheet(f"background: {t['bg_soft']}; border-radius: 12px;")
        ul = QHBoxLayout(row_upd)
        ul.setContentsMargins(12, 8, 12, 8)
        self.lbl_version = QLabel("版本: —")
        self.lbl_version.setStyleSheet(
            f"color: {t['text_sub']}; font-size: 11px; font-weight: 600;")
        self.btn_install = QPushButton("安装/更新")
        self.btn_install.setFixedSize(84, 24)
        self.btn_install.setCursor(Qt.PointingHandCursor)
        self.btn_install.setToolTip("把当前版本覆盖安装到用户目录\n(数据/配置保留, 快捷方式不用重建)")
        self.btn_install.clicked.connect(self.backend.cmd_install_update)
        ul.addWidget(self.lbl_version)
        ul.addStretch()
        ul.addWidget(self.btn_install)
        self.body_layout.addWidget(row_upd)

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
        """点开关: 取后端说的当前状态取反, 交给 cmd_autostart (真正写计划任务/注册表)。"""
        cur = bool(self.backend.snapshot()["autostart"])
        self.backend.cmd_autostart(not cur)

    def _toggle_animation(self):
        """点「界面动效」开关: 与自启同一模式, 取反后交 cmd_set_animation 持久化。"""
        cur = bool(self.backend.snapshot().get("animation", True))
        self.backend.cmd_set_animation(not cur)

    def _run_regression(self):
        """「立即回归检查」: 后台线程跑 run_regression(manual), 日志流自动显示结论。"""
        self.btn_regression.setEnabled(False)
        self.btn_regression.setText("⏳ 回归检查中…")

        def done(_report):
            self.btn_regression.setEnabled(True)
            self.btn_regression.setText("↻ 立即回归检查")

        threading.Thread(target=lambda: done(self.backend.run_regression()),
                         daemon=True, name="ui-regression").start()

    def refresh(self, snap: dict, logs: list[str]):
        """用后端真实状态刷新: 自启开关状态 + 日志 + 信息行。"""
        t = self.theme
        on = bool(snap.get("autostart"))
        self.btn_autostart.setText("开" if on else "关")
        self.btn_autostart.setStyleSheet(
            f"QPushButton {{ background: {t['primary'] if on else '#D6C8BA'};"
            f" color: {'#FFFBF7' if on else t['text_main']}; border-radius: 12px;"
            f" font-size: 11.5px; font-weight: 700; }}")
        anim = bool(snap.get("animation", True))
        self.btn_animation.setText("开" if anim else "关")
        self.btn_animation.setStyleSheet(
            f"QPushButton {{ background: {t['primary'] if anim else '#D6C8BA'};"
            f" color: {'#FFFBF7' if anim else t['text_main']}; border-radius: 12px;"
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
        # 版本行: 运行版本 = 安装版本 (或源码) → 灰色; 有更新/未安装 → 主色提醒
        u = self.backend.cmd_update_status()
        rv, iv = u.get("running") or "dev", u.get("installed") or "未安装"
        if u.get("needs_install") or u.get("update_available"):
            self.lbl_version.setText(f"版本: {rv} (安装目录: {iv})")
            self.lbl_version.setStyleSheet(
                f"color: {t['primary']}; font-size: 11px; font-weight: 700;")
        else:
            self.lbl_version.setText(f"版本: {rv} ✓")
            self.lbl_version.setStyleSheet(
                f"color: {t['text_sub']}; font-size: 11px; font-weight: 600;")


# ---------------------------------------------------------------- 软件盒子弹窗
class AppsDialog(BasePopupDialog):
    """软件盒子: 走代理启动的应用列表 (默认 Edge/Chrome) + 添加/移除。

    数据全部来自 backend.cmd_apps() (smart_tools.load_apps) —— 没有写死的假应用;
    添加/移除/启动都转发成 backend.cmd_* 命令。
    """

    ROW_H = 42

    def __init__(self, window, backend: Backend, theme: dict, parent=None):
        """window 只用来打开后居中/托举, backend 转发命令, theme 快照一份供局部配色。"""
        super().__init__("软件盒子", theme, parent, size=(380, 520))
        self.window = window
        self.backend = backend
        self.theme = dict(theme)

        t = self.theme
        hint = QLabel("列表里的软件启动时自动走代理 (127.0.0.1:7890)。")
        hint.setWordWrap(True)
        hint.setStyleSheet(f"color: {t['text_sub']}; font-size: 10.5px;")
        self.body_layout.addWidget(hint)

        self.list_layout = QVBoxLayout()
        self.list_layout.setContentsMargins(0, 0, 0, 0)
        self.list_layout.setSpacing(6)
        self.body_layout.addLayout(self.list_layout)

        add = QHBoxLayout()
        add.setSpacing(6)
        self.btn_add = QPushButton("＋ 添加软件…")
        self.btn_add.setFixedHeight(38)
        self.btn_add.setCursor(Qt.PointingHandCursor)
        self.btn_add.setStyleSheet(_soft_button_qss(t))
        self.btn_add.clicked.connect(self._add_app)
        self.btn_reload = QPushButton("⟳")
        self.btn_reload.setFixedSize(38, 38)
        self.btn_reload.setCursor(Qt.PointingHandCursor)
        self.btn_reload.setToolTip("刷新列表")
        self.btn_reload.clicked.connect(self.reload_rows)
        add.addWidget(self.btn_add, 1)
        add.addWidget(self.btn_reload)
        self.body_layout.addLayout(add)
        self.body_layout.addStretch(1)

        self._app_rows: dict[str, QPushButton] = {}   # exe → 行按钮
        self._kill_rows: dict[str, QPushButton] = {}  # exe → 「退出」按钮 (运行中才显示)
        self._state_rows: dict[str, QLabel] = {}      # exe → 右侧代理状态标签
        self.reload_rows()
        # 运行态轮询 (只在弹窗可见时): 程序跑起来 → 行尾出现「✕ 退出」
        self._alive_timer = QTimer(self)
        self._alive_timer.setInterval(2000)
        self._alive_timer.timeout.connect(self.refresh_running_state)

    def _kill_row_qss(self) -> str:
        """行尾「退出」小按钮 (警示色描边, 悬停反白)。"""
        t = self.theme
        return (f"QPushButton {{ background: {t['bg_soft']}; color: {t['accent_err']};"
                f" border-radius: 10px; font-size: 11px; font-weight: 700; padding: 0 8px; }}"
                f"QPushButton:hover {{ background: {t['accent_err']}; color: #fff; }}")

    def refresh_running_state(self):
        """按后端探活刷新各行「退出」按钮显隐 (= 程序是否还在跑) 与右侧代理状态标签。"""
        t = self.theme
        for exe, kb in getattr(self, "_kill_rows", {}).items():
            try:
                running = bool(self.backend.cmd_app_running(exe))
                proxied = bool(getattr(self.backend, "cmd_app_proxied", lambda _e: False)(exe))
                kb.setVisible(running)
                st = self._state_rows.get(exe)
                if st is not None:
                    if proxied:
                        st.setText("● 已代理")
                        st.setStyleSheet(f"color:{t['accent_on']}; font-size:10.5px; font-weight:700;")
                    elif running:
                        # 在跑但不是经盒子代理启动的 (比如用户自己打开的 Edge) —— 明确区分,
                        # 不再把"进程存在"误当成"已代理"
                        st.setText("○ 运行中 · 未代理")
                        st.setStyleSheet(f"color:{t['text_sub']}; font-size:10.5px;")
                    else:
                        st.setText("○ 未代理")
                        st.setStyleSheet(f"color:{t['text_sub']}; font-size:10.5px;")
            except Exception:
                pass

    def showEvent(self, event):
        super().showEvent(event)
        self._alive_timer.start()
        QTimer.singleShot(300, self.refresh_running_state)

    def hideEvent(self, event):
        self._alive_timer.stop()
        super().hideEvent(event)

    def _row_qss(self, current: bool) -> str:
        """软件行按钮 QSS (与线路行同款: 白底圆角, 启动过的行加主色描边)。"""
        t = self.theme
        border = t["primary"] if current else t["border"]
        return (f"QPushButton {{ background: #FFFFFF; color: {t['text_main']};"
                f" border: 1px solid {border}; border-radius: 12px; font-size: 12px;"
                f" font-weight: 600; text-align: left; padding: 0 12px; }}"
                f"QPushButton:hover {{ border-color: {t['primary']}; }}")

    def reload_rows(self):
        """按 backend.cmd_apps() 重建软件列表 (全删重建, 行数少这样最简单可靠)。"""
        t = self.theme
        while self.list_layout.count():
            item = self.list_layout.takeAt(0)
            w = item.widget()
            if w is not None:
                w.deleteLater()
        self._app_rows.clear()
        self._kill_rows.clear()
        self._state_rows.clear()
        apps = self.backend.cmd_apps()
        for a in apps:
            exe = str(a.get("exe") or "")
            row = QWidget()
            hbox = QHBoxLayout(row)
            hbox.setContentsMargins(0, 0, 0, 0)
            hbox.setSpacing(6)
            btn = QPushButton(a.get("name") or Path(exe).stem)
            btn.setIcon(self._app_icon(a.get("icon_b64")))
            btn.setIconSize(QSize(22, 22))
            btn.setFixedHeight(self.ROW_H)
            btn.setCursor(Qt.PointingHandCursor)
            btn.setToolTip(exe)
            btn.setStyleSheet(self._row_qss(False))
            btn.clicked.connect(lambda _=False, e=exe: self._launch(e))
            hbox.addWidget(btn, 1)
            # 「退出」: 程序跑起来才出现 (每 2s 探活), 点了结束它的全部进程
            kb = QPushButton("✕ 退出")
            kb.setFixedSize(72, self.ROW_H)
            kb.setCursor(Qt.PointingHandCursor)
            kb.setToolTip(f"结束 {Path(exe).name} 的全部进程 (先正常关闭, 不行再强杀)")
            kb.setStyleSheet(self._kill_row_qss())
            kb.clicked.connect(lambda _=False, e=exe: self._close_app(e))
            kb.hide()
            hbox.addWidget(kb)
            # 右侧代理状态: 「● 已代理」= 经盒子走代理启动且在跑; 否则「○ 未代理」
            st = QLabel("○ 未代理")
            st.setStyleSheet(f"color:{t['text_sub']}; font-size:10.5px;")
            st.setFixedWidth(96)
            hbox.addWidget(st)
            self.list_layout.addWidget(row)
            self._app_rows[exe] = btn
            self._kill_rows[exe] = kb
            self._state_rows[exe] = st
        if not apps:
            empty = QLabel("还没有软件, 点「＋ 添加软件…」加一个")
            empty.setStyleSheet(f"color: {self.theme['text_sub']}; font-size: 11px;")
            empty.setAlignment(Qt.AlignCenter)
            self.list_layout.addWidget(empty)

    @staticmethod
    def _app_icon(b64: str | None) -> QIcon:
        """base64 PNG → QIcon (后端取不到图标时返回空 QIcon, 按钮就只有文字)。"""
        if not b64:
            return QIcon()
        try:
            from PySide6.QtGui import QPixmap
            pm = QPixmap()
            pm.loadFromData(base64.b64decode(b64))
            return QIcon(pm) if not pm.isNull() else QIcon()
        except Exception:
            return QIcon()

    def _launch(self, exe: str):
        """点某行 → 后端走代理启动该软件 (防连点/前置检查都在后端)。

        立刻: ①关掉软件盒回到主界面 ②在主窗口底部弹「正在打开 XX…」。
        启动浏览器可能要先关旧实例 (最长 8s+), 不回到主界面给提示的话,
        弹窗挡着 toast, 用户会以为点了没反应 (本次报障)。
        """
        btn = self._app_rows.get(exe)
        try:
            name = btn.text() if btn else Path(exe).stem
        except Exception:
            # exe 与行不同步 (apps.json 刚变过) 时也不能让槽函数抛异常 ——
            # 那会表现为"点了完全没反应" (异常被 Qt 吞掉, 用户看不到提示)
            name = str(exe or "软件")
        self.hide()                        # 二级菜单收起, 提示回到一级界面上可见
        if self.window is not None and hasattr(self.window, "show_toast"):
            self.window.show_toast(f"正在打开 {name}…", 4000)
        self.backend.cmd_launch_app(exe)

    def _close_app(self, exe: str):
        """点「退出」→ 后端结束该软件的全部进程 (taskkill 先礼后兵)。

        用户报障: 启动 Edge 后软件盒里没有"关闭退出"的出口。程序还在跑时
        行尾会有这个按钮; 点了立刻提示 + 稍后按钮自动消失。
        """
        name = Path(exe).name
        if self.window is not None and hasattr(self.window, "show_toast"):
            self.window.show_toast(f"正在退出 {name}…", 2500)
        self.backend.cmd_close_app(exe)
        # 立即回读一次状态, 让按钮马上消失 (不用等下一轮 2s 轮询)
        QTimer.singleShot(900, self.refresh_running_state)

    def _add_app(self):
        """选一个 exe 加进软件盒子 (QFileDialog; 名字默认取文件名)。"""
        path, _f = QFileDialog.getOpenFileName(
            self, "选择程序", "",
            "程序 (*.exe);;所有文件 (*.*)")
        if not path:
            return
        if self.backend.cmd_add_app("", path):
            self.reload_rows()


# ---------------------------------------------------------------- 主窗口 (咖啡豆卡片)
class CoffeeWindow(QWidget):
    """主界面 (316x316 卡片 + 两个弹窗)。纯前端: 只读 snapshot / 转发 cmd_* / 收事件。"""

    def __init__(self, backend: Backend | None = None, auto: bool = True, theme: dict | None = None):
        """咖啡豆主窗口 (348 外框 / 316x316 卡片)。

        backend: 无头后端 (测试可注入); auto=True 时 600ms 后让后端跑启动自动化
        (抓取/测速/启动核心), auto=False 给离屏测试用 (不触发任何网络动作)。
        theme: 覆盖 DEFAULT_THEME 里的颜色 (将来换肤只传这一份字典)。
        """
        super().__init__()
        self.theme = DEFAULT_THEME.copy()
        if theme:
            self.theme.update(theme)
        self.backend = backend or Backend()
        self._logs: list[str] = []
        self._nodes_dialog: NodesDialog | None = None
        self._settings_dialog: SettingsDialog | None = None
        self._apps_dialog: AppsDialog | None = None
        self._snap: dict = self.backend.snapshot()
        self._fastest_ms = None         # 延迟配色基准 (相对分档; _render 每轮刷新)
        self._drag_pos: QPoint | None = None

        self.setWindowFlags(Qt.FramelessWindowHint)
        self.setAttribute(Qt.WA_TranslucentBackground)
        self.setFixedSize(348, 392)          # 留出阴影边距, 内部卡片 316x360 (纵向拉伸版)
        # 任务栏/Alt-Tab 小图标 (无边框窗口不会自动继承 app icon 之外的画面, 仍需显式设置)
        if icon_path():
            self.setWindowIcon(QIcon(icon_path()))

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

        # 主线程假死自检 (用户报障"崩掉/无响应"): 独立守护线程看心跳,
        # 主线程卡死超过 12s 就把所有 Python 线程栈 dump 到 runtime/ui_hang_dump.txt
        self._beat = time.time()
        self._start_liveness_guard()

        if auto:
            # 启动自动化 (抓取/测速/启动核心/定时任务) 由后端跑, 前端不等它
            QTimer.singleShot(600, self.backend.startup)

        # 预热软件盒子: 后台线程跑一次 cmd_apps() —— 首次图标提取 (SHGetFileInfo)
        # 有磁盘开销, 预热后 open_apps 就是纯内存, 打开二级菜单不再卡。
        threading.Thread(target=self.backend.cmd_apps, daemon=True,
                         name="prewarm-apps").start()

        # CLI 控制面: 运行中的桌面版接受 windoworld-cli --gui 指挥 (同一套 cmd_*)
        try:
            self.backend.start_control()
        except Exception:
            pass

    # ------------------------------------------------------------ 构建界面
    def _build_ui(self):
        """搭界面: 顶栏(⚙ + Google 三态 + 状态胶囊) / 电源按钮 / 进度条 / 全局+拉取测速 / 当前线路条 / toast。"""
        outer = QVBoxLayout(self)
        outer.setContentsMargins(16, 16, 16, 16)

        self.card = QFrame()
        self.card.setObjectName("MainCard")
        self.card.setFixedSize(316, 360)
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
        self.lbl_google = QLabel("G")
        self.lbl_google.setFixedSize(20, 20)
        self.lbl_google.setAlignment(Qt.AlignCenter)
        self.lbl_google.hide()          # 未检测时整枚隐藏 (不留空框)
        self.lbl_google.setStyleSheet(
            f"color:#fff; background:{self.theme['bg_soft']}; border-radius:10px;"
            f"font-size:11px; font-weight:700;")
        self.lbl_status = QLabel("● 未加速")
        self.lbl_status.setObjectName("StatusPill")
        # 「显示全」: 状态文案变长时(正在获取 x% / 下载测速中…)给足宽度, 不被挤成省略号
        self.lbl_status.setMinimumWidth(132)
        top.addWidget(self.btn_settings)
        # 最小化 (无边框窗口靠它收进任务栏; 之前一次工作区回退把它弄丢了)
        self.btn_min = QPushButton("—")
        self.btn_min.setFixedSize(36, 36)
        self.btn_min.setCursor(Qt.PointingHandCursor)
        self.btn_min.setToolTip("最小化到任务栏")
        self.btn_min.clicked.connect(self.showMinimized)
        top.addWidget(self.btn_min)
        self.btn_close = QPushButton("✕")
        self.btn_close.setFixedSize(36, 36)
        self.btn_close.setCursor(Qt.PointingHandCursor)
        self.btn_close.setToolTip("关闭程序")
        self.btn_close.clicked.connect(self._on_close_requested)
        top.addWidget(self.btn_close)
        top.addStretch(1)
        top.addWidget(self.lbl_google)
        top.addWidget(self.lbl_status)
        # 后台任务指示 (有任务时显示「⚙ 拉取节点… / 测速 45%」), 点击打开任务面板
        self.lbl_jobs = QLabel("")
        self.lbl_jobs.setCursor(Qt.PointingHandCursor)
        self.lbl_jobs.setToolTip("后台任务 (点击查看/暂停/停止)")
        self.lbl_jobs.mousePressEvent = lambda _e: self._open_jobs()
        # 常驻入口: 没任务也显示「后台任务」, 永远点得开面板 (不再是有任务才现身)
        self.lbl_jobs.setText("☰ 后台任务")
        self.lbl_jobs.setStyleSheet(f"color:{self.theme['text_sub']}; font-size:11px;")
        # 「显示全」: 最长可能是「⚙ 测速 · 测速中 12/80 任务 (+2)」, 给足宽度
        self.lbl_jobs.setMinimumWidth(150)
        top.addWidget(self.lbl_jobs)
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
        # 进度条不再单独占一行: 移到「上下行」那一行内(↓与↑之间),
        # 这样"加载中/测速中"的进度指示就落在网速数据的位置上。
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

        # 实时网速行 (参考稿 traffic-row): 核心在线才显示; ↓ 下行=绿 / ↑ 上行=橘
        # 中间夹「测速/加载进度条」(正在获取 x% / 测速 x%) —— 与用户口径一致:
        # 加载指示就放在上下行这个位置。
        traffic = QHBoxLayout()
        traffic.setSpacing(12)
        self.lbl_traffic_down = QLabel("↓ 0 KB/s")
        self.lbl_traffic_up = QLabel("↑ 0 KB/s")
        tsub = f"font-size: 11px; font-weight: 700;"
        self.lbl_traffic_down.setStyleSheet(f"color: {self.theme['accent_on']}; {tsub}")
        self.lbl_traffic_up.setStyleSheet(f"color: {self.theme['accent_warn']}; {tsub}")
        traffic.addStretch(1)
        traffic.addWidget(self.lbl_traffic_down)
        traffic.addWidget(self.prog)
        traffic.addWidget(self.lbl_traffic_up)
        traffic.addStretch(1)
        self.lbl_traffic_down.hide()
        self.lbl_traffic_up.hide()
        self.prog.hide()
        layout.addLayout(traffic)

        layout.addSpacing(6)

        # 软件盒行: 一键打开软件盒子 (添加/启动走代理的软件)
        self.btn_apps = QPushButton("📦 软件盒子")
        self.btn_apps.setFixedHeight(40)
        self.btn_apps.setCursor(Qt.PointingHandCursor)
        self.btn_apps.setToolTip("添加软件, 启动时自动走代理")
        self.btn_apps.clicked.connect(self.open_apps)
        layout.addWidget(self.btn_apps)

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

        # 下载测速进度条 (参考稿 speed-bar): 后台逐节点下载测速时显示节点内字节进度
        self.speed_prog = QProgressBar()
        self.speed_prog.setRange(0, 100)
        self.speed_prog.setTextVisible(False)
        self.speed_prog.setFixedHeight(4)
        self.speed_prog.setFixedWidth(180)
        self.speed_prog.setStyleSheet(self.prog.styleSheet())
        self.speed_prog.hide()
        layout.addSpacing(12)
        layout.addWidget(self.speed_prog, alignment=Qt.AlignHCenter)

        # 轻提示 (参考稿 mini-toast)
        self.lbl_toast = QLabel(self.card)
        self.lbl_toast.setAlignment(Qt.AlignCenter)
        self.lbl_toast.setStyleSheet(
            "background: rgba(74, 55, 40, 0.9); color: #FFFBF7; font-size: 11.5px;"
            " border-radius: 12px; padding: 5px 12px;")
        self.lbl_toast.hide()

    # ------------------------------------------------------------ 主题
    def apply_theme(self, theme: dict):
        """应用主题 (参考稿色值): 更新卡片 QSS + 电源按钮配色。改样貌只动 DEFAULT_THEME。"""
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
        """把后端事件接到 Qt 桥 (后端回调在后台线程 → 信号排队到界面线程的槽)。"""
        b = self.backend
        brid = self._bridge
        b.on("log", lambda m: brid.log.emit(str(m)))
        b.on("status", lambda: brid.status.emit())
        b.on("testprog", lambda pct, txt: brid.testprog.emit(float(pct or 0.0), str(txt or "")))
        b.on("speed_done", lambda rid, summary: brid.speed_done.emit(str(rid), summary))
        b.on("msg", lambda m: brid.msg.emit(str(m)))
        b.on("nodes", lambda: brid.nodes.emit())
        # 只刷新显示的三个事件直接接 _render (Qt 允许槽的参数比信号少);
        # 需要额外处理的 (日志/提示/节点列表重载) 才单独写槽。
        brid.log.connect(self._on_log)
        brid.status.connect(self._render)
        brid.testprog.connect(self._render)
        brid.speed_done.connect(self._render)
        brid.msg.connect(self._on_msg)
        brid.nodes.connect(self._on_nodes_event)

    # ------------------------------------------------------------ 后端事件
    def _on_log(self, text: str):
        """收一行后端日志: 存进 _logs (只留最近 400 行); 设置弹窗开着就顺手刷它的日志框。"""
        self._logs.append(text)
        if len(self._logs) > 400:
            self._logs = self._logs[-400:]
        if self._settings_dialog is not None and self._settings_dialog.isVisible():
            self._settings_dialog.refresh(self.backend.snapshot(), self._logs)

    def _on_msg(self, text: str):
        """后端提醒 (msg 事件) → 界面 toast (不弹模态框; 换行压成一行, 过长截断)。"""
        self.show_toast(text.replace("\n", " ")[:60])

    def _on_nodes_event(self):
        """节点/线路列表变了 (nodes 事件): 刷新主界面; 线路弹窗开着就重建它的列表。"""
        self._render()
        if self._nodes_dialog is not None and self._nodes_dialog.isVisible():
            self._nodes_dialog.reload_rows()

    def _confirm_close(self) -> bool:
        """关闭确认框 (独立成方法便于测试替换, 也避免离屏下 exec 阻塞)。"""
        box = QMessageBox(self)
        box.setWindowTitle("关闭程序")
        box.setText("核心正在运行，关闭程序会同时停止代理。\n确定要退出吗？")
        box.setStandardButtons(QMessageBox.Yes | QMessageBox.No)
        box.setDefaultButton(QMessageBox.No)     # 默认停在"否", 防手滑
        return box.exec() == QMessageBox.Yes

    def _on_close_requested(self):
        """点 ✕: 核心在跑才需要二次确认 (那时"会停止代理"才成立); 没在跑直接关。"""
        try:
            running = bool(self.backend.snapshot()["core"]["running"])
        except Exception:
            running = False
        if running and not self._confirm_close():
            return
        self.close()

    def _start_liveness_guard(self) -> None:
        """守护线程: 主线程停止更新心跳 >12s 就 dump 线程栈 (不阻塞任何业务)。

        定时器由主线程驱动, 它不再跑 = 消息泵被堵; 本线程不受影响, 因此能在
        "界面无响应"时留下现场 (Python 栈足够指出卡在哪个槽/哪次 IO)。
        """
        import faulthandler

        def guard():
            while True:
                time.sleep(5)
                last = getattr(self, "_beat", 0.0)
                if time.time() - last < 12.0:
                    continue
                try:
                    import proxy_common as pc
                    path = Path(pc.RUNTIME) / "ui_hang_dump.txt"
                    with open(path, "w", encoding="utf-8") as fh:
                        fh.write(f"# 主线程 {time.time() - last:.0f}s 没有心跳\n")
                        faulthandler.dump_traceback(file=fh, all_threads=True)
                except Exception:
                    pass

        threading.Thread(target=guard, daemon=True, name="ui-liveness").start()

    def _on_timer(self):
        """8 秒定时: 让后端按需重探一次 Google (三态), 并重画 (兜底外部变化)。"""
        self._beat = time.time()      # 心跳: 供假死自检使用
        self.backend.tick()
        self._render()

    # ------------------------------------------------------------ 提示
    def show_toast(self, text: str, ms: int = 1800):
        """在卡片底部显示一条轻提示 (参考稿 mini-toast), ms 毫秒后自动隐藏。"""
        self.lbl_toast.setText(text)
        self.lbl_toast.adjustSize()
        w = min(self.lbl_toast.width(), self.card.width() - 40)
        self.lbl_toast.setFixedWidth(w)
        self.lbl_toast.move((self.card.width() - w) // 2, self.card.height() - 70)
        self.lbl_toast.show()
        self.lbl_toast.raise_()
        self._toast_timer.start(ms)

    def _hide_toast(self):
        """toast 定时到点 → 隐藏。"""
        self.lbl_toast.hide()

    @staticmethod
    def _fmt_speed(bps) -> str:
        """bytes/s → 人话 (参考稿 fmtSpeed): <1MB 用 KB/s, 否则 MB/s (1 位小数)。"""
        bps = int(bps or 0)
        if bps <= 0:
            return "0 KB/s"
        if bps < 1024 * 1024:
            return f"{bps // 1024} KB/s"
        return f"{bps / 1024 / 1024:.1f} MB/s"

    # ------------------------------------------------------------ 后台任务面板 (顶栏「⚙」点开)
    def _open_jobs(self):
        """非模态任务面板: 每个后台任务一行 (名称/进度/状态/最近动态 + 「停止」按钮)。"""
        dlg = QDialog(self)
        dlg.setWindowTitle("后台任务")
        dlg.setFixedSize(460, 320)
        v = QVBoxLayout(dlg)
        hint = QLabel("启动抓取 / 测速 / 下载测速等长任务都在这里跑; 前台连接不受影响。")
        hint.setStyleSheet(f"color:{self.theme['text_sub']}; font-size:11px;")
        v.addWidget(hint)
        sc = QScrollArea()
        sc.setWidgetResizable(True)
        inner = QWidget()
        rows_box = QVBoxLayout(inner)
        rows_box.addStretch(1)
        sc.setWidget(inner)
        v.addWidget(sc, 1)

        def refresh():
            jobs = self.backend.snapshot().get("jobs") or []
            while rows_box.count() > 1:
                it = rows_box.takeAt(0)
                w = it.widget()
                if w is not None:
                    w.deleteLater()
            if not jobs:
                empty = QLabel("当前没有后台任务。启动时的抓取/预检、测速会出现在这里；\n"
                               "它们在后台跑, 前台连接不受影响。")
                empty.setStyleSheet(f"color:{self.theme['text_sub']}; font-size:11.5px;")
                rows_box.insertWidget(rows_box.count() - 1, empty)
                return
            for j in reversed(jobs[-40:]):
                st = {"running": "运行中", "stopping": "停止中…",
                      "done": "完成", "error": "失败"}.get(j["state"], str(j["state"]))
                txt = f"{j['name']}   [{st}]"
                if int(j.get("progress") or 0) > 0:
                    txt += f"  {int(j['progress'])}%"
                if j.get("text"):
                    txt += f"\n{str(j['text'])[:80]}"
                row = QFrame()
                lay = QHBoxLayout(row)
                lab = QLabel(txt)
                lab.setStyleSheet(f"color:{self.theme['text']}; font-size:11.5px;")
                lay.addWidget(lab, 1)
                btn = QPushButton("停止")
                btn.setFixedWidth(56)
                btn.setEnabled(j["state"] == "running")
                btn.clicked.connect(
                    lambda _=False, i=j["id"]: (self.backend.job_stop(i), self.kick()))
                lay.addWidget(btn)
                rows_box.insertWidget(rows_box.count() - 1, row)

        tm = QTimer(dlg)
        tm.timeout.connect(refresh)
        tm.start(1000)
        dlg.finished.connect(tm.stop)
        refresh()
        dlg.show()      # 非模态: 不挡主界面 (边干活边看)

    # ------------------------------------------------------------ 状态渲染 (只读 snapshot)
    def _status_text(self, snap: dict) -> str:
        """状态胶囊文案, 优先级: 测速中 > 其它忙碌 > 后台下载测速 > 加速中/未加速。

        这样测速时不会只看到"加速中"而不知道正在测 (参考稿里没有忙状态, 这是按后端的
        busy/test/speed 真实状态补上的)。
        """
        test = snap["test"]
        busy = snap["busy"]
        if test["running"]:
            if test["auto"]:
                # 启动自动化里的首次/每日长测速也走 auto=True: 胶囊写清是自动任务,
                # 免得用户以为程序卡死 (首次全量测速最长约 15 分钟)
                return f"● 正在获取 {int(test['progress'])}%"
            return f"● 测速中 {int(test['progress'])}%"
        if snap.get("launching"):
            return "● 正在打开软件…"
        if snap["speed"]["pending"]:
            return "● 下载测速中…"
        # 注意: 长流程忙碌文案 (「启动中…」「抓取节点中…」「挂载中…」) **不进胶囊** ——
        # 用户明确不要它们占着状态位; 进行中的动作由顶栏「⚙ 后台任务」指示与
        # 「上下行」行内的「正在准备…」呈现, 这里只报稳定结论。
        return "● 加速中" if snap["core"]["running"] else "● 未加速"

    def _render(self):
        """**唯一**的显示刷新入口: 只读 backend.snapshot(), 不写任何业务状态。

        什么时候调: 初始化、每个后端事件 (status/testprog/speed_done/nodes)、8 秒定时、
        以及测试里直接调。按钮文案/可用性都从 snapshot 推 (如测速中 = 「✕ 取消测速」,
        自动测速中 = 「⏳ 自动测速中…」可点=排队, 忙 = 禁用), 不在前端写业务分支。
        """
        snap = self.backend.snapshot()
        self._snap = snap
        t = self.theme
        core, test, busy = snap["core"], snap["test"], snap["busy"]
        running = bool(core["running"])

        # 延迟配色基准 = 当前候选里的最快延迟 (相对分档; 无数据则 None → 固定档兜底)
        try:
            pings = [r.get("delay_ms") for r in self.backend.nodes("", 200)
                     if r.get("delay_ms")]
            self._fastest_ms = min(pings) if pings else None
        except Exception:
            self._fastest_ms = None

        # ---- 状态胶囊 (忙碌=主色淡底 / 加速中=绿 / 空闲=灰)
        self.lbl_status.setText(self._status_text(snap))
        # ---- 顶栏「后台任务」指示: 有任务在跑就在胶囊右边写明在做什么, 点击开面板
        jobs = [j for j in (snap.get("jobs") or [])
                if j.get("state") in ("running", "stopping")]
        if jobs:
            j0 = jobs[0]
            txt = f"⚙ {j0['name']}"
            if j0.get("text"):
                txt += f" · {j0['text'][:24]}"
            elif int(j0.get("progress") or 0) > 0:
                txt += f" {int(j0['progress'])}%"
            if len(jobs) > 1:
                txt += f" (+{len(jobs) - 1})"
            self.lbl_jobs.setText(txt)
            self.lbl_jobs.setStyleSheet(
                f"color:{t['primary']}; font-size:11px; font-weight:700;")
        else:
            # 无任务: 入口仍在, 面板里会写明「当前没有后台任务」
            self.lbl_jobs.setText("☰ 后台任务")
            self.lbl_jobs.setStyleSheet(
                f"color:{t['text_sub']}; font-size:11px;")
        if test["running"] or snap["speed"]["pending"]:
            self.lbl_status.setStyleSheet(
                _status_pill_qss(t, "rgba(139,94,60,0.14)", t["primary"]))
        elif running:
            self.lbl_status.setStyleSheet(
                _status_pill_qss(t, "rgba(91,140,90,0.16)", t["accent_on"]))
        else:
            self.lbl_status.setStyleSheet(_status_pill_qss(t, t["bg_soft"], t["text_sub"]))

        # ---- Google 三态徽标: 恒为一枚「G」小方块, 颜色随状态 (绿/红/黄), 悬停给完整结论;
        #      核心没跑 = 未检测 → 整个隐藏, 不留空框。
        g = snap["google"]
        if not g or not g.get("verdict"):
            self.lbl_google.hide()
        else:
            self.lbl_google.show()
            bg = {"ok": t["accent_on"], "fail": t["accent_err"],
                  "warn": t["accent_warn"]}.get(g.get("level"), t["bg_soft"])
            self.lbl_google.setToolTip(g.get("hint") or "")
            self.lbl_google.setStyleSheet(
                f"color:#fff; background:{bg}; border-radius:10px;"
                f"font-size:11px; font-weight:700;")

        # ---- 电源按钮 (忙碌/取消/排队都由 snapshot 决定; 不写死)
        if busy["active"] and not test["running"]:
            label = "处理中…"
            bl = busy["label"] or ""
            if "初始化" in bl or "启动" in bl:
                label = "启动中…"
            elif "停止" in bl:
                label = "停止中…"
            self.power_btn.set_state(running, label, busy=True)
            self.power_btn.setEnabled(False)
        else:
            if test["running"]:
                # 获取/测速阶段核心已起但还没确认可用线路: 主按钮不该写「停止加速」
                # (此时停了也没意义), 显示进行中的百分比, 与胶囊口径一致。
                self.power_btn.set_state(running, f"正在获取 {int(test['progress'])}%", busy=True)
            else:
                self.power_btn.set_state(running, "停止加速" if running else "开始加速", busy=False)
            self.power_btn.setEnabled(not busy["active"])

        # ---- 全局代理按钮
        g_on = bool(snap["system_proxy"]["on"])
        self.btn_global.setText("🌐 全局: 开" if g_on else "🌐 全局: 关")
        self.btn_global.setStyleSheet(_global_btn_qss(t, g_on))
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

        # ---- 进度条 (放在「上下行」那一行内): 测速中 / 启动流程忙碌(抓取·测速·挂载)时可见
        busy = snap.get("busy_label") or ""
        if test["running"] or busy:
            pct = int(test.get("progress") or 0)
            self.prog.setValue(pct)
            self.prog.show()
        else:
            self.prog.hide()

        # ---- 实时网速 (参考稿 renderTraffic): 只在核心在线时显示, 数据是轮询线程 2s 采样
        #      获取/测速未完成前不摆 ↑0 KB/s ↓0 KB/s 占位, 直接写明「正在获取…」+ 百分比,
        #      拿到可用线路后才换成真实上下行。
        traffic = snap.get("traffic") or {}
        for w in (self.lbl_traffic_down, self.lbl_traffic_up):
            w.setVisible(running)
        if running:
            if test["running"] or busy:
                self.lbl_traffic_down.setText(
                    f"正在获取 {int(test.get('progress') or 0)}%" if test["running"]
                    else "正在准备…")
                self.lbl_traffic_up.setText("")
            else:
                self.lbl_traffic_down.setText("↓ " + self._fmt_speed(traffic.get("down")))
                self.lbl_traffic_up.setText("↑ " + self._fmt_speed(traffic.get("up")))

        # ---- 下载测速进度条 (参考稿 speed-bar): 有节点内字节进度或节点计数才显示
        sp = snap["speed"]
        p = sp.get("progress") or {}
        p_max, p_total = int(p.get("max") or 0), int(p.get("total") or 0)
        active = bool(sp["pending"]) and (p_max > 0 or int(p.get("idx") or 0) > 0)
        if active:
            if p_max > 0:
                frac = int(p.get("bytes") or 0) / p_max
            elif p_total > 0:
                frac = int(p.get("idx") or 0) / p_total
            else:
                frac = 0.0
            self.speed_prog.setValue(int(min(100.0, max(0.0, frac * 100.0))))
            self.speed_prog.show()
        else:
            self.speed_prog.hide()

        # ---- 底部: 当前线路 + 延迟 (真实来自 state/结果)
        route = core.get("route") or ""
        name_txt = route if len(route) <= 18 else route[:17] + "…"
        tags = "/".join(core.get("tags") or [])
        self.lbl_mode_name.setText("☕ " + (name_txt or "尚未选线") + (f"  [{tags}]" if tags else ""))
        self.lbl_mode_name.setToolTip(core.get("route_text") or "")
        dl = core.get("delay_ms")
        self.lbl_mode_ping.setText((f"{dl}ms" if dl is not None else "—") + "  ›")
        # 延迟颜色按本批最快做相对分档 (基准见 _render 顶部), 底部线路条同口径
        self.lbl_mode_ping.setStyleSheet(
            f"color: {_ping_color(self.theme, dl, getattr(self, '_fastest_ms', None))};"
            f" font-size: 11px;")
        self.btn_mode.setEnabled(True)

        # ---- 弹窗同步 (只读 snapshot / 真实日志)
        if self._nodes_dialog is not None and self._nodes_dialog.isVisible():
            self._nodes_dialog.update_mode_buttons()
            self._nodes_dialog.btn_retest.setText(
                "✕ 取消测速" if (test["running"] and not test["auto"]) else "⟳ 重新测速")
        if self._settings_dialog is not None and self._settings_dialog.isVisible():
            self._settings_dialog.refresh(snap, self._logs)
        # 顶栏状态区同步: 主窗被二级菜单挡住时, 弹窗头部那份 (G + 胶囊) 跟着变
        for dlg in (self._nodes_dialog, self._settings_dialog, self._apps_dialog):
            if dlg is not None and dlg.isVisible():
                try:
                    dlg.refresh_status(snap)
                except Exception:
                    pass

    # ------------------------------------------------------------ 点击处理 (只转发给后端)
    def _on_power(self):
        """主按钮点击 → 后端 cmd_toggle_power (核心在跑就停、没跑就启; 判断在后端)。"""
        self.backend.cmd_toggle_power()

    def _on_global(self):
        """🌐 全局代理按钮: 开之前弹一次确认 (改的是 Windows 系统代理, 要用户点头);
        关不需要确认。真正的开关动作交给 backend.cmd_global(on)。"""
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
        """「拉取测速」按钮 → backend.cmd_fetch_and_test()。

        后端按当前状态决定语义: 空闲→抓取+测速; 测速中→取消(用户测速)/排队(自动测速);
        抓取中→忽略。前端不写这些判断 (避免两处口径)。
        """
        self.backend.cmd_fetch_and_test()

    # ------------------------------------------------------------ 弹窗
    def _center_dialog(self, dlg):
        """二级菜单默认居中于主窗口 (用户反馈: 以前固定在左上偏移, 会跑到两边去)。

        先 adjustSize 拿到真实大小, 再按父窗口几何求中心; 最后钳制在屏幕可用区内,
        避免超大列表/副屏组合下被顶出屏幕。
        """
        try:
            # 「界面动效」开关 (设置里可关): 打开时注入; 关掉后弹窗立即全尺寸出现
            dlg.anim_enabled = bool(self.backend.snapshot().get("animation", True))
        except Exception:
            pass
        try:
            dlg.adjustSize()
        except Exception:
            pass
        p = self.geometry()
        d = dlg.size()
        if not p.isValid() or p.width() <= 0 or d.width() <= 0:
            return
        # 允许负偏移: 弹窗比主窗更宽/更高时也要几何居中 (用户: "正好在程序上层中间")
        x = p.x() + (p.width() - d.width()) // 2
        y = p.y() + (p.height() - d.height()) // 2
        scr = self.screen().availableGeometry()
        # 只在"整块都在屏幕外"时才拉回; 否则保持几何居中 (父窗口贴边时弹窗略出屏是正常的)
        if x + d.width() <= scr.x():
            x = scr.x()
        elif x >= scr.right():
            x = scr.right() - d.width()
        if y + d.height() <= scr.y():
            y = scr.y()
        elif y >= scr.bottom():
            y = scr.bottom() - d.height()
        dlg.move(x, y)

    def open_nodes(self):
        """打开线路弹窗 (懒创建, 之后复用同一个实例; 每次打开都按后端最新状态重建列表)。"""
        if self._nodes_dialog is None:
            self._nodes_dialog = NodesDialog(self.backend, self.theme, self)
        self._nodes_dialog.refresh_all()
        self._center_dialog(self._nodes_dialog)
        self._nodes_dialog.show()
        self._nodes_dialog.raise_()

    def open_settings(self):
        """打开设置/日志弹窗 (同上, 懒创建 + 打开时用真实状态刷新)。"""
        if self._settings_dialog is None:
            self._settings_dialog = SettingsDialog(self, self.backend, self.theme, self)
        self._settings_dialog.refresh(self.backend.snapshot(), self._logs)
        self._center_dialog(self._settings_dialog)
        self._settings_dialog.show()
        self._settings_dialog.raise_()

    def open_apps(self):
        """打开软件盒子弹窗 (懒创建; 每次打开都按 apps.json 重建列表)。"""
        if self._apps_dialog is None:
            self._apps_dialog = AppsDialog(self, self.backend, self.theme, self)
        self._apps_dialog.reload_rows()
        self._center_dialog(self._apps_dialog)
        self._apps_dialog.show()
        self._apps_dialog.raise_()

    # ------------------------------------------------------------ 无边框拖动
    def mousePressEvent(self, event):
        """无边框窗口拖动 (参考稿做法): 记下按下点相对窗口左上角的偏移。"""
        if event.button() == Qt.LeftButton:
            self._drag_pos = event.globalPosition().toPoint() - self.frameGeometry().topLeft()

    def mouseMoveEvent(self, event):
        """按住左键移动 → 跟着鼠标挪窗口。"""
        if self._drag_pos is not None and (event.buttons() & Qt.LeftButton):
            self.move(event.globalPosition().toPoint() - self._drag_pos)

    def mouseReleaseEvent(self, event):
        """松开鼠标 → 结束拖动。"""
        self._drag_pos = None

    def closeEvent(self, event):
        """关窗: 停定时器 → backend.close() (取消测速/后台下载测速、停轮询线程) → 藏掉弹窗。"""
        self._timer.stop()
        try:
            self.backend.close()
        except Exception:
            pass
        if self._nodes_dialog is not None:
            self._nodes_dialog.hide()
        if self._settings_dialog is not None:
            self._settings_dialog.hide()
        if self._apps_dialog is not None:
            self._apps_dialog.hide()
        event.accept()
        super().closeEvent(event)
