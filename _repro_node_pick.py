# -*- coding: utf-8 -*-
"""复现"节点选择崩了": 离屏起 GUI → 开线路弹窗 → 逐节点点选 (cmd_select_node 全路径)。
跑完打印 PASS / 异常栈, 不弹真窗口。"""
import os, sys, traceback
from pathlib import Path

os.environ["QT_QPA_PLATFORM"] = "offscreen"
sys.path.insert(0, ".")

import gui_backend
from gui_coffee import CoffeeWindow

from PySide6.QtWidgets import QApplication
from PySide6.QtCore import QTimer

app = QApplication(sys.argv)

errors = []

def run():
    try:
        backend = gui_backend.Backend(auto_startup=False)
        win = CoffeeWindow(backend)
        win.show()
        app.processEvents()

        # 1) 打开线路弹窗 (真实 open_nodes 路径)
        win.open_nodes()
        app.processEvents()
        dlg = win._nodes_dialog
        assert dlg is not None and dlg.isVisible(), "弹窗没打开"
        print("nodes dialog opened, rows =", len(dlg.row_buttons))

        # 2) 逐个点行 → _pick → cmd_select_node (后端线程真实切线)
        names = list(dlg.row_buttons)
        if not names:
            print("!! 列表为空, 无行可点 (检查后端 nodes())")
        for i, n in enumerate(names[:8]):
            dlg._pick(n)
            app.processEvents()
            print(f"picked [{i}] {n!r} ok")

        # 3) 弹窗藏了? 再开一次 (二次打开路径也验一遍)
        win.open_nodes()
        app.processEvents()
        print("reopened, rows =", len(win._nodes_dialog.row_buttons))
        win._nodes_dialog.hide()

        print("PASS: no crash in node selection path")
    except Exception:
        errors.append(traceback.format_exc())
        print("CRASH:\n", errors[-1])
    finally:
        try:
            win.close()
        except Exception:
            pass
        app.quit()

QTimer.singleShot(300, run)
app.exec()
sys.exit(1 if errors else 0)
