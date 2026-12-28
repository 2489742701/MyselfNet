import random
import sys
from datetime import datetime
from PySide6.QtCore import Qt, QTimer, QPoint, QEasingCurve, QPropertyAnimation
from PySide6.QtGui import QColor, QPainter, QPen, QBrush, QLinearGradient
from PySide6.QtWidgets import (
    QApplication, QWidget, QVBoxLayout, QHBoxLayout, QPushButton,
    QLabel, QFrame, QDialog, QScrollArea, QTextEdit, QGraphicsDropShadowEffect
)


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


class PowerButton(QPushButton):
    """中间圆形加速按钮 + 运行时呼吸光环"""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setFixedSize(108, 108)
        self.setCursor(Qt.PointingHandCursor)
        self.running = False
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

    def set_running(self, running: bool):
        self.running = running
        if running:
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

        # 呼吸光环
        if self.running:
            ring_r = radius + 4.0 + self.pulse * 12.0
            alpha = int((1.0 - self.pulse) * 140)
            ring_color = QColor(self.theme["accent_on"])
            ring_color.setAlpha(max(0, min(255, alpha)))
            painter.setPen(QPen(ring_color, 2.0))
            painter.setBrush(Qt.NoBrush)
            painter.drawEllipse(QPoint(int(cx), int(cy)), int(ring_r), int(ring_r))

        # 主圆渐变
        grad = QLinearGradient(cx - radius, cy - radius, cx + radius, cy + radius)
        if self.running:
            c1 = QColor(self.theme["accent_on_light"])
            c2 = QColor(self.theme["accent_on"])
        elif self.isDown():
            c1 = QColor(self.theme["primary_hover"])
            c2 = QColor(self.theme["primary_hover"])
        else:
            c1 = QColor(self.theme["primary_light"])
            c2 = QColor(self.theme["primary"])

        grad.setColorAt(0.0, c1)
        grad.setColorAt(1.0, c2)

        painter.setPen(Qt.NoPen)
        painter.setBrush(QBrush(grad))
        painter.drawEllipse(QPoint(int(cx), int(cy)), int(radius), int(radius))

        # 电源图标
        painter.setPen(QPen(QColor("#FFFBF7"), 2.4, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
        arc_rect = rect.adjusted(40, 32, -40, -52)
        painter.drawArc(arc_rect, 125 * 16, 290 * 16)
        painter.drawLine(int(cx), 28, int(cx), 44)

        # 文案
        painter.setFont(self.font())
        painter.drawText(rect.adjusted(0, 34, 0, 0), Qt.AlignCenter, "停止加速" if self.running else "开始加速")


class BasePopupDialog(QDialog):
    """卡片内居中小弹窗基类"""

    def __init__(self, title: str, theme: dict, parent=None):
        super().__init__(parent)
        self.setWindowFlags(Qt.FramelessWindowHint | Qt.Dialog)
        self.setAttribute(Qt.WA_TranslucentBackground)
        self.setFixedSize(284, 284)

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
        close_btn = QPushButton("×")
        close_btn.setFixedSize(26, 26)
        close_btn.setCursor(Qt.PointingHandCursor)
        close_btn.clicked.connect(self.accept)

        h_layout.addWidget(title_lbl)
        h_layout.addStretch()
        h_layout.addWidget(close_btn)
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
            QFrame#PopupHeader {{
                border-bottom: 1px solid {t['border']};
            }}
            QLabel {{
                color: {t['text_main']};
                background: transparent;
            }}
            QPushButton {{
                background: {t['bg_soft']};
                color: {t['text_main']};
                border: none;
                border-radius: 8px;
                font-size: 14px;
            }}
            QPushButton:hover {{
                background: {t['bg_soft_hover']};
            }}
            QScrollArea {{
                background: transparent;
            }}
            QWidget {{
                background: transparent;
            }}
        """)


class NodesDialog(BasePopupDialog):
    """线路选择弹窗"""

    def __init__(self, nodes, selected_id, theme, on_select, parent=None):
        super().__init__("选择加速线路", theme, parent)
        for node in nodes:
            btn = QPushButton()
            btn.setCursor(Qt.PointingHandCursor)
            btn.setFixedHeight(42)
            is_sel = node["id"] == selected_id

            ping = node["ping"]
            ping_color = (
                theme["accent_on"] if ping < 200
                else theme["accent_warn"] if ping < 400
                else theme["accent_err"]
            )
            border = f"1px solid {theme['primary']}" if is_sel else "1px solid transparent"
            bg = "#FFFFFF" if is_sel else theme["bg_soft"]

            btn.setStyleSheet(f"""
                QPushButton {{
                    background: {bg};
                    border: {border};
                    border-radius: 12px;
                    padding: 0 12px;
                    text-align: left;
                }}
                QPushButton:hover {{
                    background: {theme['bg_soft_hover']};
                }}
            """)

            row = QHBoxLayout(btn)
            row.setContentsMargins(10, 0, 10, 0)
            name_lbl = QLabel(node["name"])
            name_lbl.setStyleSheet(f"color: {theme['text_main']}; font-size: 12.5px; font-weight: 600;")
            ping_lbl = QLabel(f"{ping}ms")
            ping_lbl.setStyleSheet(f"color: {ping_color}; font-size: 11.5px; font-weight: 700;")
            row.addWidget(name_lbl)
            row.addStretch()
            row.addWidget(ping_lbl)

            btn.clicked.connect(lambda _, n=node: (on_select(n), self.accept()))
            self.body_layout.addWidget(btn)

        self.body_layout.addStretch()


class SettingsDialog(BasePopupDialog):
    """设置与运行日志弹窗"""

    def __init__(self, state, theme, on_toggle_autostart, on_shortcut, parent=None):
        super().__init__("设置与日志", theme, parent)

        # 开机自启
        row = QFrame()
        row.setStyleSheet(f"background: {theme['bg_soft']}; border-radius: 12px;")
        rl = QHBoxLayout(row)
        rl.setContentsMargins(12, 8, 12, 8)
        lbl = QLabel("开机自动启动")
        lbl.setStyleSheet(f"color: {theme['text_main']}; font-size: 12.5px; font-weight: 600;")

        self.switch_btn = QPushButton("开" if state["auto_start"] else "关")
        self.switch_btn.setFixedSize(46, 24)
        self.switch_btn.setCursor(Qt.PointingHandCursor)
        self._style_switch(state["auto_start"], theme)

        def toggle():
            state["auto_start"] = not state["auto_start"]
            self.switch_btn.setText("开" if state["auto_start"] else "关")
            self._style_switch(state["auto_start"], theme)
            on_toggle_autostart(state["auto_start"])

        self.switch_btn.clicked.connect(toggle)
        rl.addWidget(lbl)
        rl.addStretch()
        rl.addWidget(self.switch_btn)
        self.body_layout.addWidget(row)

        # 桌面快捷方式
        sc_btn = QPushButton("创建桌面快捷方式")
        sc_btn.setFixedHeight(38)
        sc_btn.setCursor(Qt.PointingHandCursor)
        sc_btn.setStyleSheet(f"""
            QPushButton {{
                background: {theme['bg_soft']};
                color: {theme['text_main']};
                border-radius: 12px;
                padding: 0 12px;
                font-size: 12.5px;
                font-weight: 600;
                text-align: left;
            }}
            QPushButton:hover {{ background: {theme['bg_soft_hover']}; }}
        """)
        sc_btn.clicked.connect(on_shortcut)
        self.body_layout.addWidget(sc_btn)

        # 运行日志
        log_title = QLabel("运行日志")
        log_title.setStyleSheet(f"color: {theme['text_sub']}; font-size: 11.5px; font-weight: 700;")
        self.body_layout.addWidget(log_title)

        log_box = QTextEdit()
        log_box.setReadOnly(True)
        log_box.setFixedHeight(96)
        log_box.setPlainText("\n".join(state["logs"]))
        log_box.setStyleSheet(f"""
            QTextEdit {{
                background: {theme['log_bg']};
                color: {theme['log_fg']};
                border-radius: 12px;
                padding: 8px;
                font-family: Consolas, Monaco, monospace;
                font-size: 11px;
            }}
        """)
        self.body_layout.addWidget(log_box)

    def _style_switch(self, on: bool, t: dict):
        bg = t["primary"] if on else "#D6C8BA"
        fg = "#FFFBF7" if on else t["text_main"]
        self.switch_btn.setStyleSheet(f"""
            QPushButton {{
                background: {bg};
                color: {fg};
                border-radius: 12px;
                font-size: 11.5px;
                font-weight: 700;
            }}
        """)


class CoffeeBoosterWidget(QWidget):
    """主正方形加速工具"""

    def __init__(self, theme: dict | None = None):
        super().__init__()
        self.theme = DEFAULT_THEME.copy()
        if theme:
            self.theme.update(theme)

        self.setWindowFlags(Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint)
        self.setAttribute(Qt.WA_TranslucentBackground)
        self.setFixedSize(348, 348)  # 留出阴影边距，内部卡片 316x316

        self._drag_pos: QPoint | None = None

        self.state = {
            "running": False,
            "global_proxy": False,
            "auto_start": False,
            "selected_node_id": "smart",
            "nodes": [
                {"id": "smart", "name": "智能模式 · 自动最优", "ping": 186},
                {"id": "hk-1", "name": "HK 香港节点 01", "ping": 124},
                {"id": "jp-1", "name": "JP 日本东京", "ping": 186},
                {"id": "us-1", "name": "US 美国节点", "ping": 767},
                {"id": "sg-1", "name": "SG 新加坡", "ping": 245},
            ],
            "logs": [
                "[系统] 核心已就绪，等待加速指令",
                "[模式] 当前默认：智能模式",
            ],
        }

        self._build_ui()
        self.apply_theme(self.theme)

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

        # 顶栏：左上角设置 + 右上角状态
        top = QHBoxLayout()
        self.settings_btn = QPushButton("⚙")
        self.settings_btn.setFixedSize(36, 36)
        self.settings_btn.setCursor(Qt.PointingHandCursor)
        self.settings_btn.clicked.connect(self.open_settings)

        self.status_lbl = QLabel("● 未加速")
        self.status_lbl.setObjectName("StatusPill")

        top.addWidget(self.settings_btn)
        top.addStretch()
        top.addWidget(self.status_lbl)
        layout.addLayout(top)

        layout.addStretch()

        # 中间主按钮
        self.power_btn = PowerButton()
        self.power_btn.clicked.connect(self.toggle_power)
        layout.addWidget(self.power_btn, alignment=Qt.AlignHCenter)

        layout.addStretch()

        # 两个辅按钮：全局代理 & 重新拉取后测速
        row = QHBoxLayout()
        row.setSpacing(10)

        self.global_btn = QPushButton("🌐 全局: 关")
        self.global_btn.setFixedHeight(40)
        self.global_btn.setCursor(Qt.PointingHandCursor)
        self.global_btn.clicked.connect(self.toggle_global)

        self.refresh_btn = QPushButton("↻ 拉取测速")
        self.refresh_btn.setFixedHeight(40)
        self.refresh_btn.setCursor(Qt.PointingHandCursor)
        self.refresh_btn.clicked.connect(self.fetch_and_ping)

        row.addWidget(self.global_btn)
        row.addWidget(self.refresh_btn)
        layout.addLayout(row)

        layout.addSpacing(10)

        # 底部默认智能模式入口（点击弹出线路列表）
        self.mode_btn = QPushButton()
        self.mode_btn.setObjectName("ModeTrigger")
        self.mode_btn.setFixedHeight(40)
        self.mode_btn.setCursor(Qt.PointingHandCursor)
        self.mode_btn.clicked.connect(self.open_nodes)

        ml = QHBoxLayout(self.mode_btn)
        ml.setContentsMargins(12, 0, 12, 0)
        self.mode_name_lbl = QLabel("☕ 智能模式 · 自动最优")
        self.mode_ping_lbl = QLabel("186ms  ›")
        ml.addWidget(self.mode_name_lbl)
        ml.addStretch()
        ml.addWidget(self.mode_ping_lbl)

        layout.addWidget(self.mode_btn)

    def apply_theme(self, theme: dict):
        """供后端调用：传入自定义颜色字典即可刷新界面"""
        self.theme.update(theme)
        t = self.theme
        self.power_btn.set_theme(t)

        running_css = (
            f"background: rgba(91, 140, 90, 0.16); color: {t['accent_on']};"
            if self.state["running"]
            else f"background: {t['bg_soft']}; color: {t['text_sub']};"
        )
        global_css = (
            f"background: {t['primary']}; color: #FFFBF7;"
            if self.state["global_proxy"]
            else f"background: {t['bg_soft']}; color: {t['text_main']};"
        )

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
            QPushButton:hover {{
                background: {t['bg_soft_hover']};
            }}
            QLabel#StatusPill {{
                {running_css}
                border-radius: 12px;
                padding: 5px 11px;
                font-size: 12px;
                font-weight: 700;
            }}
            QPushButton#ModeTrigger {{
                background: #FFFFFF;
                border: 1px solid {t['border']};
                border-radius: 14px;
            }}
            QPushButton#ModeTrigger:hover {{
                border-color: {t['primary']};
            }}
            QLabel {{
                background: transparent;
                color: {t['text_main']};
                font-size: 12.5px;
                font-weight: 600;
            }}
        """)
        self.global_btn.setStyleSheet(f"QPushButton {{ {global_css} border-radius: 14px; font-size: 13px; font-weight: 600; }}")

    def add_log(self, text: str):
        ts = datetime.now().strftime("%H:%M:%S")
        self.state["logs"].append(f"[{ts}] {text}")
        self.state["logs"] = self.state["logs"][-30:]

    def toggle_power(self):
        self.state["running"] = not self.state["running"]
        self.power_btn.set_running(self.state["running"])
        self.status_lbl.setText("● 加速中" if self.state["running"] else "● 未加速")
        self.add_log("代理加速已启动" if self.state["running"] else "代理加速已停止")
        self.apply_theme(self.theme)

    def toggle_global(self):
        self.state["global_proxy"] = not self.state["global_proxy"]
        self.global_btn.setText("🌐 全局: 开" if self.state["global_proxy"] else "🌐 全局: 关")
        self.add_log("全局代理已开启" if self.state["global_proxy"] else "全局代理已关闭")
        self.apply_theme(self.theme)

    def fetch_and_ping(self):
        self.refresh_btn.setEnabled(False)
        self.refresh_btn.setText("⏳ 测速中")
        self.add_log("正在拉取最新节点并测速...")

        def finish():
            for n in self.state["nodes"]:
                n["ping"] = random.randint(80, 200) if n["id"] == "smart" else random.randint(90, 760)
            cur = next((n for n in self.state["nodes"] if n["id"] == self.state["selected_node_id"]), self.state["nodes"][0])
            self.mode_ping_lbl.setText(f"{cur['ping']}ms  ›")
            self.refresh_btn.setText("↻ 拉取测速")
            self.refresh_btn.setEnabled(True)
            self.add_log(f"测速完成，当前线路延迟 {cur['ping']}ms")

        QTimer.singleShot(850, finish)

    def open_nodes(self):
        def on_select(node):
            self.state["selected_node_id"] = node["id"]
            self.mode_name_lbl.setText(f"☕ {node['name']}")
            self.mode_ping_lbl.setText(f"{node['ping']}ms  ›")
            self.add_log(f"切换线路至：{node['name']}")

        dlg = NodesDialog(
            self.state["nodes"],
            self.state["selected_node_id"],
            self.theme,
            on_select,
            self,
        )
        dlg.move(self.mapToGlobal(QPoint(32, 32)))
        dlg.exec()

    def open_settings(self):
        dlg = SettingsDialog(
            self.state,
            self.theme,
            on_toggle_autostart=lambda on: self.add_log(f"开机自启已{'启用' if on else '关闭'}"),
            on_shortcut=lambda: self.add_log("已发送创建桌面快捷方式请求"),
            parent=self,
        )
        dlg.move(self.mapToGlobal(QPoint(32, 32)))
        dlg.exec()

    # 无边框拖拽
    def mousePressEvent(self, event):
        if event.button() == Qt.LeftButton:
            self._drag_pos = event.globalPosition().toPoint() - self.frameGeometry().topLeft()

    def mouseMoveEvent(self, event):
        if self._drag_pos is not None and (event.buttons() & Qt.LeftButton):
            self.move(event.globalPosition().toPoint() - self._drag_pos)

    def mouseReleaseEvent(self, event):
        self._drag_pos = None


if __name__ == "__main__":
    app = QApplication(sys.argv)
    w = CoffeeBoosterWidget()
    w.show()
    sys.exit(app.exec())