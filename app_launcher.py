#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
应用入口与系统集成: 桌面快捷方式 / 开始菜单 / 开机自启
======================================================
- 安装: 把打包目录复制到 %LOCALAPPDATA%\\Programs\\windoworld (下载目录里的 exe 会被
  安全软件拦截写桌面/注册表, 安装到用户目录后一切正常)
- 快捷方式: 优先指向已安装的 windoworld.exe, 源码运行时指向 pythonw.exe + proxy_gui.py
- 开机自启: 写当前用户的 Run 注册表项 (HKCU), 不需要管理员权限
- 一个模块同时服务 GUI 按钮和命令行, 打包前后行为一致

命令行:
  windoworld.exe --install                 # 安装到用户目录 + 桌面/开始菜单快捷方式
  windoworld.exe --install --autostart on  # 安装并开启开机自启
  python app_launcher.py --shortcut        # 创建桌面快捷方式
  python app_launcher.py --start-menu      # 创建开始菜单快捷方式
  python app_launcher.py --autostart on    # 开启开机自启
  python app_launcher.py --autostart off   # 关闭开机自启
  python app_launcher.py --status          # 查看当前状态
"""

from __future__ import annotations

import argparse
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

APP_NAME = "windoworld"
APP_TITLE = "windoworld 代理管家"
# 应用版本号 (发新版本时手动 +1)。打包时 windoworld_gui.spec 会把它写进构建目录的
# version.txt, 安装/更新时随文件一起落到安装目录 —— 这样「运行中的版本」和
# 「安装目录里的版本」都有据可查 (settings 里显示, 也用于更新提示)。
APP_VERSION = "1.4.5"   # 与云端 Release tag 对齐 (v1.4.4 曾出现 tag=v1.4.4/资产名=v1.4.2 的错配)
VERSION_FILE = "version.txt"
RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
CREATE_NO_WINDOW = 0x08000000
# 同一个 Run 键下 CLI 版的自启项; 两个版本同时自启会各起一个进程抢同一个 mihomo 核心
OTHER_AUTOSTART_NAMES = ("windoworld-cli",)
# 这些目录是运行数据, 升级安装时不覆盖
USER_DATA = ("output", "runtime")


def is_frozen() -> bool:
    """是否运行在 PyInstaller 打包后的 exe 里。"""
    return bool(getattr(sys, "frozen", False))


def app_root() -> Path:
    if is_frozen():
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent


def install_dir() -> Path:
    """安装位置: 当前用户目录, 不需要管理员权限, 也不会被安全软件拦。"""
    base = os.environ.get("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
    return Path(base) / "Programs" / APP_NAME


def preferred_exe() -> Path | None:
    """已安装的 exe 优先, 让快捷方式/自启指向稳定位置。"""
    e = install_dir() / f"{APP_NAME}.exe"
    return e if e.exists() else None


def install() -> Path:
    """把当前打包目录复制到 %LOCALAPPDATA%\\Programs\\windoworld。"""
    if not is_frozen():
        raise RuntimeError("源码运行时不需要安装, 直接运行 python proxy_gui.py 即可")
    exe = _install_from(app_root())
    return exe


def _install_from(src_root: Path) -> Path:
    """install()/update_from() 的共同实现: 把 src_root 覆盖复制到安装目录。

    USER_DATA (output/runtime) 是运行数据, 升级/覆盖安装永不覆盖 —— 用户数据安全。
    覆盖完成后写 version.txt (APP_VERSION), settings 里据此显示版本与更新提示。
    """
    dst = install_dir()
    exe = dst / f"{APP_NAME}.exe"
    if src_root.resolve() == dst.resolve():
        return exe
    if not (src_root / f"{APP_NAME}.exe").exists():
        raise RuntimeError(f"所选目录不是 {APP_NAME} 的构建目录 (缺 {APP_NAME}.exe): {src_root}")
    dst.mkdir(parents=True, exist_ok=True)
    try:
        for item in src_root.iterdir():
            target = dst / item.name
            if item.is_dir():
                if item.name in USER_DATA and target.exists():
                    continue
                _copy_tree(item, target)
            else:
                _copy_file(item, target)
    finally:
        _cleanup_stale(dst)
    _write_version_file(dst)
    return exe


def _write_version_file(root: Path) -> None:
    """把 APP_VERSION 写到 root\version.txt (打包目录与安装目录各一份)。"""
    try:
        (root / VERSION_FILE).write_text(APP_VERSION, encoding="utf-8")
    except OSError:
        pass


def installed_version() -> str:
    """安装目录里的版本号 (读不到 = 未安装或旧版无版本文件, 返回空串)。"""
    try:
        return (install_dir() / VERSION_FILE).read_text(encoding="utf-8").strip()
    except OSError:
        return ""


def running_version() -> str:
    """当前运行中的版本号 (frozen 读运行目录的 version.txt; 源码运行 = APP_VERSION)。

    onedir 布局里 datas (含 version.txt) 落在 _internal\ 下, exe 旁边没有 ——
    所以先找 exe 同级, 找不到再找 PyInstaller 解包根 (sys._MEIPASS)。
    两处都读不到才回退 APP_VERSION (旧版构建没写 version.txt 时显示不受影响,
    因为 APP_VERSION 就是构建时的版本)。
    """
    if not is_frozen():
        return APP_VERSION
    for root in (app_root(),
                 getattr(sys, "_MEIPASS", None) and Path(sys._MEIPASS)):
        if root:
            try:
                v = (Path(root) / VERSION_FILE).read_text(encoding="utf-8").strip()
                if v:
                    return v
            except OSError:
                pass
    return APP_VERSION


def _version_tuple(v: str) -> tuple:
    """"1.4.0" → (1, 4, 0); 解析失败当 (0,) (最旧)。"""
    try:
        return tuple(int(x) for x in v.strip().split("."))
    except ValueError:
        return (0,)


def update_available() -> bool:
    """运行中的版本比安装目录的新 → 提示「安装/更新」覆盖 (needs_install 的补充)。

    needs_install 只比较 exe 路径 (从下载目录跑新构建才触发); 这个函数补上
    「安装版已在跑, 但新构建已 --install / 将来自动下载更新」的场景。
    """
    iv, rv = installed_version(), running_version()
    return bool(iv and rv and _version_tuple(rv) > _version_tuple(iv))


def update_from(new_root: Path) -> Path:
    """软件内更新/覆盖安装: 把新构建目录复制到安装目录 (复用 install() 的全部退路)。

    与 install() 的区别: install() 只在 needs_install() 时被 apply_actions 顺手执行
    (从下载目录跑新构建的场景); update_from 是显式的「现在就覆盖」入口 ——
    支持任意新构建目录 (打包产物 / 将来自动下载的更新包解压目录)。
    """
    return _install_from(Path(new_root))


# 安装时的重试次数与间隔: 杀软扫描 / 运行中的旧版本会短暂独占文件
COPY_RETRIES = 10
COPY_RETRY_DELAY = 0.35


def _log(msg: str) -> None:
    """安装过程日志 (窗口模式没有 stdout, 只能写文件)。"""
    try:
        import datetime
        d = install_dir() / "runtime"
        d.mkdir(parents=True, exist_ok=True)
        with open(d / "installer.log", "a", encoding="utf-8") as f:
            f.write(f"[{datetime.datetime.now():%Y-%m-%d %H:%M:%S}] {msg}\n")
    except Exception:
        pass


def _external_copy(src: Path, target: Path) -> bool:
    """用外部**受信任的系统程序**复制单个文件。

    为什么需要这条退路: 本机装了 360安全卫士, 它的文件过滤驱动会按
    "进程信誉"拦截 —— 打包后的 windoworld.exe (未签名) 往安装目录写新文件
    会被拒 (WinError 5), 而同一个目录里 python.exe / powershell.exe
    写同样的内容却完全正常。让系统自带的 cmd.exe / powershell.exe 代劳
    就能绕开这个按进程信誉的拦截。
    """
    cmds = [
        ["cmd", "/c", "copy", "/Y", f'"{src}"', f'"{target}"'],
        ["powershell", "-NoProfile", "-NonInteractive", "-Command",
         f"Copy-Item -LiteralPath '{src}' -Destination '{target}' -Force"],
    ]
    for cmd in cmds:
        try:
            r = subprocess.run(cmd, capture_output=True, text=True,
                               encoding="utf-8", errors="replace", timeout=120,
                               creationflags=CREATE_NO_WINDOW)
            ok = r.returncode == 0 and target.exists()
            _log(f"  external {cmd[0]} rc={r.returncode} ok={ok}")
            if ok:
                return True
        except Exception as e:
            _log(f"  external {cmd[0]} 异常: {type(e).__name__}: {e}")
    return False


def _external_copy_tree(src: Path, target: Path) -> bool:
    """用外部受信任程序复制整个目录 (一次调用, 比逐文件快得多)。"""
    cmds = [
        # robocopy: 返回码 0~7 都算成功, >=8 才是失败
        ["robocopy", str(src), str(target), "/E", "/IS", "/IT",
         "/NFL", "/NDL", "/NJH", "/NJS", "/NP", "/R:3", "/W:1"],
        ["powershell", "-NoProfile", "-NonInteractive", "-Command",
         f"Copy-Item -Path '{src}\\*' -Destination '{target}' -Recurse -Force"],
    ]
    for cmd in cmds:
        try:
            r = subprocess.run(cmd, capture_output=True, text=True,
                               encoding="utf-8", errors="replace", timeout=600,
                               creationflags=CREATE_NO_WINDOW)
            ok = (r.returncode == 0 if cmd[0] == "powershell" else r.returncode < 8)
            _log(f"  external-tree {cmd[0]} rc={r.returncode} ok={ok}")
            if ok:
                return True
        except Exception as e:
            _log(f"  external-tree {cmd[0]} 异常: {type(e).__name__}: {e}")
    return False


def _unlock_target(target: Path) -> bool:
    """目标文件被占用时先改名让位 (Windows 允许重命名正在运行的 exe)。"""
    if not target.exists():
        return False
    for name in (target.name + ".old", target.name + ".old1"):
        old = target.with_name(name)
        try:
            if old.exists():
                old.unlink()
        except OSError:
            pass
        try:
            os.replace(target, old)
            return True
        except OSError:
            continue
    return False


def _copy_file(src: Path, target: Path, retries: int = COPY_RETRIES) -> None:
    """复制单个文件: 先写临时文件再原子替换, 失败自动重试。

    以前直接 shutil.copy2 写到目标文件, 目标被运行中的旧版本或杀软占用时
    直接抛 PermissionError; 安装版是无控制台构建, 该异常会弹出 PyInstaller
    崩溃对话框 —— 用户看到的就是"安装卡住不动"。
    """
    last: Exception | None = None
    for attempt in range(retries):
        tmp = target.with_name(target.name + ".new")
        try:
            if tmp.exists():
                try:
                    tmp.unlink()
                except OSError:
                    pass
            shutil.copyfile(src, tmp)
            try:
                shutil.copystat(src, tmp)   # 时间戳/属性失败无所谓
            except OSError:
                pass
            os.replace(tmp, target)
            return
        except PermissionError as e:
            last = e
            _log(f"copy {target.name} 被拒 (第 {attempt + 1} 次): {e}")
            # 退路 1: 直接写目标 (不经过 .new 临时文件)
            try:
                shutil.copyfile(src, target)
                _log(f"  直写目标成功: {target.name}")
                return
            except OSError as e2:
                _log(f"  直写目标也失败: {e2}")
            # 退路 2: 让系统自带的 cmd/powershell 代劳 (绕过按进程信誉的拦截)
            if _external_copy(src, target):
                _log(f"  外部复制成功: {target.name}")
                return
            _unlock_target(target)
        except OSError as e:
            last = e
        time.sleep(COPY_RETRY_DELAY * (attempt + 1))
    raise RuntimeError(
        f"复制失败, 文件可能被占用: {target}\n"
        f"请先关闭正在运行的 windoworld 再重试\n({last})")


def _copy_tree(src: Path, target: Path, retries: int = COPY_RETRIES) -> None:
    """复制目录, 同样带重试 (内部 exe/dll 也可能被旧进程占用)。"""
    last: Exception | None = None
    for attempt in range(retries):
        try:
            shutil.copytree(src, target, dirs_exist_ok=True)
            return
        except PermissionError as e:
            last = e
            _log(f"copytree {target.name} 被拒 (第 {attempt + 1} 次): {e}")
            # 退路: 让系统自带的 robocopy/powershell 代劳整目录复制
            if _external_copy_tree(src, target):
                _log(f"  外部目录复制成功: {target.name}")
                return
            if target.exists():
                for item in target.rglob("*"):
                    if item.is_file():
                        _unlock_target(item)
        except OSError as e:
            last = e
        time.sleep(COPY_RETRY_DELAY * (attempt + 1))
    raise RuntimeError(
        f"复制目录失败: {target}\n"
        f"请先关闭正在运行的 windoworld 再重试\n({last})")


def _cleanup_stale(dst: Path) -> None:
    """清理安装过程中留下的 .new/.old 临时文件 (删不掉就算了)。"""
    for item in dst.rglob("*"):
        if item.is_file() and item.name.endswith((".new", ".old", ".old1")):
            try:
                item.unlink()
            except OSError:
                pass


def needs_install() -> bool:
    """打包版没装过, 或当前运行的不是安装版 (说明有新构建) 时需要安装/更新。"""
    if not is_frozen():
        return False
    exe = preferred_exe()
    if exe is None:
        return True
    try:
        return Path(sys.executable).resolve() != exe
    except OSError:
        return True


def delegate(args: list[str]) -> bool:
    """由安装版 exe 执行系统集成: 下载目录里的 exe 写桌面/注册表会被安全软件拦截。"""
    exe = preferred_exe()
    if not is_frozen() or exe is None:
        return False
    if Path(sys.executable).resolve() == exe:
        return False
    r = subprocess.run([str(exe)] + args, capture_output=True, text=True,
                       encoding="utf-8", errors="replace", timeout=60,
                       creationflags=CREATE_NO_WINDOW)
    if r.returncode != 0:
        raise RuntimeError((r.stderr or r.stdout).strip()[:300] or f"安装版执行失败: {args}")
    return True


def apply_actions(shortcut: bool = False, start_menu: bool = False,
                  autostart: bool | None = None) -> dict:
    """GUI 统一入口: 未安装先安装, 再执行快捷方式/自启, 返回结果路径。"""
    info: dict = {"installed": "", "desktop": "", "start_menu": "", "autostart": None}
    if needs_install():
        info["installed"] = str(install())
    if shortcut:
        if not delegate(["--shortcut"]):
            make_desktop_shortcut()
        info["desktop"] = str(desktop_dir() / f"{APP_NAME}.lnk")
    if start_menu:
        if not delegate(["--start-menu"]):
            make_start_menu_shortcut()
        info["start_menu"] = str(start_menu_dir() / f"{APP_TITLE}.lnk")
    if autostart is not None:
        flag = "on" if autostart else "off"
        if not delegate(["--autostart", flag]):
            set_autostart(autostart)
        info["autostart"] = autostart
    return info


def launch_parts(exe: Path | None = None) -> tuple[str, str, str]:
    """返回 (目标程序, 命令行参数, 工作目录), 供快捷方式和自启共用。"""
    if exe is not None:
        exe = Path(exe).resolve()
        return str(exe), "", str(exe.parent)
    if is_frozen():
        exe = Path(sys.executable).resolve()
        return str(exe), "", str(exe.parent)
    py = Path(sys.executable)
    pyw = py.with_name("pythonw.exe")
    target = str(pyw if pyw.exists() else py)
    base = Path(__file__).resolve().parent
    script = base / "windoworld_gui.py"
    if not script.exists():
        script = base / "proxy_gui.py"
    return target, f'"{script}"', str(script.parent)


def icon_path() -> str:
    for p in (app_root() / "assets" / "windoworld.ico",
              app_root() / "_internal" / "assets" / "windoworld.ico"):
        if p.exists():
            return str(p)
    return ""


def _powershell(script: str, timeout: int = 30) -> str:
    r = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command", script],
                       capture_output=True, text=True, encoding="utf-8", errors="replace",
                       timeout=timeout, creationflags=CREATE_NO_WINDOW)
    if r.returncode != 0:
        msg = (r.stderr or r.stdout).strip()[:300] or "PowerShell 执行失败"
        if "拒绝访问" in msg or "denied" in msg.lower():
            msg += "\n提示: 从下载目录直接运行的 exe 会被安全软件拦截, 请先执行 --install 安装到用户目录"
        raise RuntimeError(msg)
    return (r.stdout or "").strip()


def _folder(name: str, fallback: Path) -> Path:
    """取系统真实目录 (桌面可能被 OneDrive 重定向)。"""
    try:
        s = _powershell(f"[Environment]::GetFolderPath('{name}')")
        if s and Path(s).exists():
            return Path(s)
    except Exception:
        pass
    return fallback


def desktop_dir() -> Path:
    return _folder("Desktop", Path(os.environ.get("USERPROFILE", str(Path.home()))) / "Desktop")


def start_menu_dir() -> Path:
    return _folder("Programs", Path(os.environ.get("APPDATA", "")) /
                   "Microsoft" / "Windows" / "Start Menu" / "Programs")


def _ps_str(s: str) -> str:
    return "'" + s.replace("'", "''") + "'"


def create_shortcut(path: Path, exe: Path | None = None) -> Path:
    """在指定位置创建 .lnk 快捷方式, 返回该路径。"""
    target, args, workdir = launch_parts(exe or preferred_exe())
    icon = icon_path() or target
    path.parent.mkdir(parents=True, exist_ok=True)
    script = f"""$W = New-Object -ComObject WScript.Shell
$S = $W.CreateShortcut({_ps_str(str(path))})
$S.TargetPath = {_ps_str(target)}
$S.Arguments = {_ps_str(args)}
$S.WorkingDirectory = {_ps_str(workdir)}
$S.IconLocation = {_ps_str(icon)}
$S.Description = {_ps_str(APP_TITLE)}
$S.WindowStyle = 1
$S.Save()
"""
    _powershell(script)
    return path


def make_desktop_shortcut(exe: Path | None = None) -> Path:
    return create_shortcut(desktop_dir() / f"{APP_NAME}.lnk", exe)


def make_start_menu_shortcut(exe: Path | None = None) -> Path:
    return create_shortcut(start_menu_dir() / f"{APP_TITLE}.lnk", exe)


def autostart_command(exe: Path | None = None) -> str:
    target, args, _ = launch_parts(exe or preferred_exe())
    return f'"{target}"' + (f" {args}" if args else "")


def is_autostart() -> bool:
    import winreg
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY) as k:
            v, _ = winreg.QueryValueEx(k, APP_NAME)
            return bool(v)
    except OSError:
        return False


def set_autostart(enable: bool, exe: Path | None = None) -> bool:
    """开关开机自启 (当前用户, 无需管理员)。返回设置后的状态。

    与 CLI 版互斥: 开启本版自启时自动删掉 CLI 版的自启项, 避免开机同时起两个进程抢核心。
    """
    import winreg
    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY, 0, winreg.KEY_SET_VALUE) as k:
        if enable:
            winreg.SetValueEx(k, APP_NAME, 0, winreg.REG_SZ, autostart_command(exe))
            for other in OTHER_AUTOSTART_NAMES:
                try:
                    winreg.DeleteValue(k, other)
                except FileNotFoundError:
                    pass
        else:
            try:
                winreg.DeleteValue(k, APP_NAME)
            except FileNotFoundError:
                pass
    return enable


def status() -> dict:
    target, args, workdir = launch_parts()
    return {
        "mode": "exe" if is_frozen() else "source",
        "installed": str(preferred_exe() or ""),
        "target": target,
        "args": args,
        "workdir": workdir,
        "icon": icon_path(),
        "autostart": is_autostart(),
        "autostart_cmd": autostart_command(),
    }


def _out(msg: str) -> None:
    """窗口模式 (无控制台) 下 print 可能没有 stdout。"""
    try:
        print(msg)
    except Exception:
        pass


def selfcheck() -> dict:
    """运行环境自检: 重点是打包版里的 HTTPS 能不能用。

    打包版里 `_ssl.pyd` 若配错 libssl/libcrypto (同名不同版, 比如构建机 PATH 上有
    Git 自带的 openssl DLL), `import ssl` 会失败 → requests 的 HTTPS 全部报
    "Can't connect to HTTPS URL because the SSL module is not available" →
    界面永远显示 "✗ Google 不可达"、下载测速全是 0, 而 CLI 却正常。
    """
    info = {"frozen": is_frozen(), "python": sys.version.split()[0]}
    try:
        import ssl as _ssl
        info["openssl"] = str(getattr(_ssl, "OPENSSL_VERSION", ""))
    except Exception as e:
        info["openssl"] = f"不可用: {type(e).__name__}: {e}"
    try:
        import proxy_common as _pc
        info["https"] = ("ok" if _pc.ssl_available()
                         else "缺失 (_ssl / OpenSSL DLL 不配套)")
        info["core"] = ("存在" if Path(_pc.CORE_EXE).exists() else f"缺失: {_pc.CORE_EXE}")
    except Exception as e:
        info["https"] = f"检查失败: {type(e).__name__}: {e}"
    # 新前端(gui_coffee, main() 里延迟 import) 能不能 import —— 打包忘加 hiddenimports
    # 时 exe 一启动就崩, 这里能提前发现 (CLI 版没有 PySide6, 会是"不可用: No module...").
    try:
        import gui_coffee  # noqa: F401
        info["ui"] = "gui_coffee ok"
    except Exception as e:
        info["ui"] = f"不可用: {type(e).__name__}: {e}"
    return info


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="安装、快捷方式与开机自启")
    ap.add_argument("--install", action="store_true", help="安装到用户目录并创建快捷方式")
    ap.add_argument("--shortcut", action="store_true", help="创建桌面快捷方式")
    ap.add_argument("--start-menu", action="store_true", help="创建开始菜单快捷方式")
    ap.add_argument("--autostart", choices=["on", "off"], help="开启/关闭开机自启")
    ap.add_argument("--status", action="store_true", help="查看状态")
    ap.add_argument("--selfcheck", action="store_true",
                    help="环境自检: HTTPS/SSL 能力、核心文件等")
    # 自动任务入口 —— 打包版没有 python 解释器, 计划任务必须调本 exe
    ap.add_argument("--once-fetch", action="store_true", help="立即抓取一次节点")
    ap.add_argument("--once-test", action="store_true", help="立即测速一次并挂载最优线路")
    ap.add_argument("--install-task", action="store_true", help="注册 Windows 计划任务")
    ap.add_argument("--hour", type=int, default=8, help="每日抓取时间 (小时)")
    ap.add_argument("--minute", type=int, default=0, help="每日抓取时间 (分钟)")
    args = ap.parse_args(argv)

    if args.selfcheck:
        info = selfcheck()
        for k, v in info.items():
            _out(f"{str(k):10s}{v}")
        return 0 if str(info.get("https", "")).startswith("ok") else 2

    # 自动任务类命令走 auto_tasks (不要落到下面的安装逻辑里)
    if args.once_fetch or args.once_test or args.install_task:
        from auto_tasks import main as _auto_main
        return _auto_main(["--once-fetch" if args.once_fetch else
                           "--once-test" if args.once_test else "--install-task",
                           "--hour", str(args.hour), "--minute", str(args.minute)])

    if args.install:
        try:
            exe = install()
        except Exception as e:
            _out(f"安装失败: {e}")
            _log_error("install", e)
            return 1
        _out(f"已安装: {exe}")
        if not (args.shortcut or args.start_menu or args.autostart):
            args.shortcut = args.start_menu = True

    did = args.install
    if args.shortcut:
        try:
            if not delegate(["--shortcut"]):
                _out(f"桌面快捷方式: {make_desktop_shortcut()}")
        except Exception as e:
            _out(f"桌面快捷方式创建失败: {e}")
            _log_error("shortcut", e)
            return 1
        did = True
    if args.start_menu:
        try:
            if not delegate(["--start-menu"]):
                _out(f"开始菜单快捷方式: {make_start_menu_shortcut()}")
        except Exception as e:
            _out(f"开始菜单快捷方式创建失败: {e}")
            _log_error("start-menu", e)
            return 1
        did = True
    if args.autostart:
        try:
            if not delegate(["--autostart", args.autostart]):
                set_autostart(args.autostart == "on")
        except Exception as e:
            _out(f"开机自启设置失败: {e}")
            _log_error("autostart", e)
            return 1
        _out("开机自启: " + ("已开启" if args.autostart == "on" else "已关闭"))
        did = True
    if args.status or not did:
        for k, v in status().items():
            _out(f"{k:14s}{v}")
    return 0


def _log_error(stage: str, exc: Exception) -> None:
    """安装类命令失败时写日志文件 —— 无控制台构建看不到 stdout。"""
    try:
        from pathlib import Path as _P
        d = _P(os.environ.get("LOCALAPPDATA", str(_P.home()))) / "Programs" / APP_NAME / "runtime"
        d.mkdir(parents=True, exist_ok=True)
        import datetime
        with open(d / "installer.log", "a", encoding="utf-8") as f:
            f.write(f"[{datetime.datetime.now():%Y-%m-%d %H:%M:%S}] {stage}: "
                    f"{type(exc).__name__}: {exc}\n")
    except Exception:
        pass


if __name__ == "__main__":
    sys.exit(main())
