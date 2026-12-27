# -*- mode: python ; coding: utf-8 -*-
"""
windoworld-cli 命令行版 PyInstaller 打包配置 (onedir 模式)
=========================================================
打包成目录: dist/windoworld-cli/windoworld-cli.exe + _internal/
控制台程序 (console=True), 直接双击/在终端里用。

运行: python -m PyInstaller --noconfirm --clean windoworld_cli.spec
安装: dist\windoworld-cli\windoworld-cli.exe install
"""

from PyInstaller.utils.hooks import collect_submodules

block_cipher = None

a = Analysis(
    ['windoworld_cli.py'],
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
        'PyQt5', 'PySide2', 'PySide6', 'IPython', 'notebook',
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
    name='windoworld-cli',
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=True,
    disable_windowed_traceback=False,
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
    name='windoworld-cli',
)
