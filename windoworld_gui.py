#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
windoworld 代理管家 (PySide6 桌面版) — 程序入口
================================================
界面统一使用咖啡豆风格前端 gui_coffee.CoffeeWindow (无头后端 gui_backend.Backend)。
旧的多标签界面已迁至 gui_classic.py (废弃状态, 仅 `--classic` 可进入), 日常勿用。

本文件只保留: 命令行/系统集成分发 (LAUNCHER_FLAGS → app_launcher)、单实例锁、
致命错误落盘 (_fatal)。业务逻辑全在 gui_backend / gui_coffee / proxy_common 等。
"""

from __future__ import annotations

import os
import sys

from PySide6.QtGui import QIcon
from PySide6.QtWidgets import QApplication, QMessageBox

from proxy_common import ROOT

LAUNCHER_FLAGS = ("--install", "--shortcut", "--start-menu", "--autostart", "--status",
                  "--selfcheck", "--once-fetch", "--once-test", "--install-task")
# 默认界面 = 咖啡豆风格 (gui_coffee, 走无头后端 gui_backend);
# `--classic` 回到旧的多标签界面 (gui_classic.App, 已废弃, 仅作兼容逃生门)。


def main(argv=None):
    """GUI 总入口: 系统集成 flags 转发 app_launcher; 其余进咖啡豆前端 (--classic 走旧界面)。"""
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
        # 旧界面 (已废弃): 模块自带全局 QSS
        from gui_classic import QSS, App
        app.setStyleSheet(QSS)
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
