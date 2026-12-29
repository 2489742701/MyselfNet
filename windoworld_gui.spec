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
import shutil as _shutil
import pathlib as _pathlib2

# PyInstaller 会把 datas 放进 _internal/ (onedir 6.x 行为), 而 frozen 版找的是
# ROOT(=exe 目录)/core/mihomo.exe —— COLLECT 完成后把它复制到 exe 旁边
def _copy_core_to_exe_dir():
    src = _pathlib2.Path('dist/windoworld/_internal/core/mihomo.exe')
    dst = _pathlib2.Path('dist/windoworld/core/mihomo.exe')
    if src.exists():
        dst.parent.mkdir(parents=True, exist_ok=True)
        _shutil.copy2(src, dst)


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

# ---------------------------------------------------------------- version.txt (应用版本落盘)
# app_launcher.APP_VERSION 是唯一版本来源; 打包时写到构建目录, 安装/覆盖更新时
# 随文件一起落到安装目录 → settings 里能显示版本, update_available() 据此比较。
from app_launcher import APP_VERSION as _APP_VERSION
import pathlib as _pathlib
_version_txt = _pathlib.Path('version.txt')
try:
    _version_txt.write_text(_APP_VERSION, encoding='utf-8')
except OSError:
    pass

a = Analysis(
    ['windoworld_gui.py'],
    pathex=['.'],
    binaries=_own_openssl_dlls(),
    datas=[
        ('assets/windoworld.ico', 'assets'),
        # 代理核心本体: frozen 版 ROOT=exe 目录, proxy_common.CORE_EXE=ROOT/core/mihomo.exe。
        # 之前靠安装器另外放; GitHub Release 的 zip 要解压即用, 必须自带, 否则核心起不来
        ('core/mihomo.exe', 'core'),
        (str(_version_txt.resolve()), '.'),
    ],
    hiddenimports=[
        'proxy_common', 'proxy_test', 'proxy_on', 'proxy_off',
        'uri_to_clash', 'smart_tools', 'auto_tasks', 'fetch_nodes',
        'app_launcher', 'gui_presenter', 'gui_backend', 'gui_coffee', 'winreg',
        'gui_classic',
        # gui_backend/gui_coffee 是 main() 里延迟 import 的新前端(默认界面)+无头后端,
        # gui_classic 是 --classic 延迟 import 的旧前端(废弃, 兼容逃生门)。
        # 静态分析都看不到 → 必须显式列在 hiddenimports 里, 否则 frozen exe 里 import 失败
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
_copy_core_to_exe_dir()
