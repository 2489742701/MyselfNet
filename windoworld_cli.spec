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


# ---------------------------------------------------------------- 只用 Python 自带的 OpenSSL DLL
def _own_openssl_dlls():
    r"""必须把 Python 自带 DLLs 目录里的 libssl/libcrypto 显式打进 binaries。

    踩过的坑 (根因): 构建机的 PATH 上有 Git for Windows 的 mingw64/bin 里的 libssl-3-x64.dll /
    libcrypto-3-x64.dll —— 文件名和 Python 3.13 的 _ssl.pyd 要的一模一样, 但不是同一份
    (符号不全)。PyInstaller 的依赖扫描会收到那份 Git 的 DLL, 结果打包出来的 exe 里
    `import _ssl` 报 "DLL load failed while importing _ssl: 找不到指定的程序" →
    requests 所有 HTTPS 请求 ImportError("Can't connect to HTTPS URL because the SSL
    module is not available") → 界面永远 "✗ Google 不可达"、下载测速全 0,
    而 CLI 版 (没打进 PySide6, 依赖扫描收到的是对的 DLL) 一切正常 ——
    这就是"桌面版和 CLI 版表现不一样"的根因之一。
    """
    import glob
    import os
    import sys as _sys
    _d = os.path.join(_sys.base_prefix, "DLLs")
    out = []
    for _pat in ("libssl-3*.dll", "libcrypto-3*.dll"):
        for _p in sorted(glob.glob(os.path.join(_d, _pat))):
            out.append((_p, "."))
    return out


block_cipher = None

a = Analysis(
    ['windoworld_cli.py'],
    pathex=['.'],
    binaries=_own_openssl_dlls(),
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
