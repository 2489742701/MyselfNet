# -*- mode: python ; coding: utf-8 -*-
"""
windoworld 桌面版 (PySide6) PyInstaller 打包配置 (onedir 模式)
============================================================
打包成目录: dist/windoworld/windoworld.exe + _internal/
GUI 程序 (console=False), 与命令行版 windoworld-cli 共用同一套后端。

运行: python -m PyInstaller --noconfirm --clean windoworld_gui.spec
安装: dist\windoworld\windoworld.exe --install
"""

from PyInstaller.utils.hooks import collect_submodules

block_cipher = None

a = Analysis(
    ['windoworld_gui.py'],
    pathex=['.'],
    binaries=[],
    datas=[
        ('assets/windoworld.ico', 'assets'),
    ],
    hiddenimports=[
        'proxy_common', 'proxy_test', 'proxy_on', 'proxy_off',
        'uri_to_clash', 'smart_tools', 'auto_tasks', 'fetch_nodes',
        'app_launcher', 'winreg',
    ] + collect_submodules('yaml') + collect_submodules('requests'),
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[
        'matplotlib', 'numpy', 'pandas', 'scipy', 'PIL',
        'PyQt5', 'PySide2', 'IPython', 'notebook',
        'tkinter', 'curses', 'test',
    ],
    win_no_prefer_redirects=False,
    win_private_assemblies=False,
    cipher=block_cipher,
    noarchive=False,
)
pyz = PYZ(a.pure, a.zipped_data, cipher=block_cipher)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name='windoworld',
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=False,
    # True = 不弹 PyInstaller 的模态崩溃对话框。窗口模式下那个对话框
    # 永不关闭, 用户只看到"程序卡住不动", 真正的错误信息还被吞掉。
    # 我们自己的 main() 已经把异常写进 runtime/app_error.log 了。
    disable_windowed_traceback=True,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    icon='assets/windoworld.ico',
)
coll = COLLECT(
    exe,
    a.binaries,
    a.zipfiles,
    a.datas,
    strip=False,
    upx=False,
    upx_exclude=[],
    name='windoworld',
)
