# -*- coding: utf-8 -*-
"""重放 _make_ui_shots 的映射逻辑, 验证隔离是否真的生效。"""
import os
import sys
from pathlib import Path

sys.path.insert(0, '.')
sys.path.insert(0, 'tests')
ROOT = Path('.').resolve()
RUN = ROOT / 'tests' / 'shots' / '_run'
os.environ['QT_QPA_PLATFORM'] = 'offscreen'

import proxy_common as pc
import proxy_test as pt
import smart_tools
import auto_tasks

mods = [pc, pt, smart_tools, auto_tasks]
for m in mods:
    for name, val in list(vars(m).items()):
        if name.startswith('__') or not isinstance(val, Path):
            continue
        try:
            rel = val.resolve().relative_to(ROOT)
        except Exception:
            continue
        setattr(m, name, RUN / rel)

print('pc.RESULT_FILE =', pc.RESULT_FILE)
print('pc.RUNTIME     =', pc.RUNTIME)
print('RESULT_FILE under _run:', str(RUN) in str(pc.RESULT_FILE))

import gui_backend
print('gui_backend has RESULT_FILE attr:', hasattr(gui_backend, 'RESULT_FILE'))
# gui_backend 里访问 pc.RESULT_FILE 是动态属性 → 已隔离; from-import 里没有 Path
import gui_presenter
print('gui_presenter Path consts:',
      [n for n, v in vars(gui_presenter).items()
       if not n.startswith('__') and isinstance(v, Path)])
