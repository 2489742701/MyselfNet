# -*- mode: python ; coding: utf-8 -*-
"""
Windoworld 桌面版 (PySide6) PyInstaller 打包配置 (onedir 模式) — CI 与本地共用
================================================================================
打包成目录: dist/windoworld/windoworld.exe + _internal/ + core/mihomo.exe
GUI 程序 (console=False), 与命令行版 windoworld-cli 共用同一套后端。

本地:   python -m PyInstaller --noconfirm --clean windoworld_gui.spec
CI:     .github/workflows/build-release.yml 调用同一 spec, 产物上传到 Release
"""

from PyInstaller.utils.hooks import collect_submodules


# ---------------------------------------------------------------- 只用 Python 自带的 OpenSSL DLL
def _own_openssl_dlls():
    r"""必须把 Python 自带 DLLs 目录里的 libssl/libcrypto 显式打进 binaries。

    踩过的坑 (根因): 构建机的 PATH 上有 Git for Windows 的 mingw64/bin 里的 libssl-3-x64.dll /
    libcrypto-3-x64.dll —— 文件名和 Python 3.13 的 _ssl.pyd 要的一模一样, 但不是同一份
    (符号不全)。PyInstaller 的依赖扫描会收到那份 Git 的 DLL, 结果打包出来的 exe 里
    `import _ssl` 报 "DLL load failed while importing _ssl: 找不到指定的程序" →
    requests 所有 HTTPS 请求 ImportError → 界面永远 "✗ Google 不可达"、下载测速全 0。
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
        ('assets/windoworld.png', 'assets'),
        # 代理核心本体: frozen 版 ROOT=exe 目录, proxy_common.CORE_EXE=ROOT/core/mihomo.exe。
        # core/mihomo.exe 不进 git (61MB), CI 在构建前由 workflow 下载到 core/ (本地构建需自备)
        ('core/mihomo.exe', 'core'),
        (str(_version_txt.resolve()), '.'),
    ],
    hiddenimports=[
        'proxy_common', 'proxy_test', 'proxy_on', 'proxy_off',
        'uri_to_clash', 'smart_tools', 'auto_tasks', 'fetch_nodes',
        'app_launcher', 'gui_presenter', 'gui_backend', 'gui_coffee', 'winreg',
        # gui_backend/gui_coffee 是 main() 里延迟 import 的界面 + 无头后端;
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
    # UPX 是体积最大杠杆 (Qt/Python DLL 普遍能压 40-60%); CI 用 choco 装 upx.exe
    upx=True,
    console=False,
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
    upx=True,
    upx_exclude=[],      # smoke/回归任一失败即可发现敏感件被压坏, 届时再逐个加入排除
    name='windoworld',
)

# PyInstaller 6.x onedir 会把 datas 放进 _internal/, 而 frozen 版找的是
# ROOT(=exe 目录)/core/mihomo.exe —— COLLECT 完成后把它复制到 exe 旁边
import shutil as _shutil
_core_src = _pathlib.Path(SPECPATH) / 'dist' / 'windoworld' / '_internal' / 'core' / 'mihomo.exe'
_core_dst = _pathlib.Path(SPECPATH) / 'dist' / 'windoworld' / 'core' / 'mihomo.exe'
if _core_src.exists():
    _core_dst.parent.mkdir(parents=True, exist_ok=True)
    _shutil.copy2(_core_src, _core_dst)
    print(f'core copied: {_core_dst}')

# ---- 瘦身: 界面只用到 QtWidgets/Core/Gui/Network; QML/Quick/PDF 整包用不到,
# 但它们会随 PySide6 依赖被拖进来 (~18MB)。这里直接删掉, 属确定性收益。
_PYSIDE_DIR = _pathlib.Path(SPECPATH) / 'dist' / 'windoworld' / '_internal' / 'PySide6'
if _PYSIDE_DIR.exists():
    _DROP_PREFIX = ("Qt6Quick", "Qt6Qml", "Qt6Pdf")
    for _p in list(_PYSIDE_DIR.iterdir()):
        if _p.name.startswith(_DROP_PREFIX):
            try:
                if _p.is_dir():
                    _shutil.rmtree(_p)
                else:
                    _p.unlink()
                print(f"[slim] removed {_p.name}")
            except Exception as _e:      # 单个删不掉不影响打包
                print(f"[slim] skip {_p.name}: {_e}")
