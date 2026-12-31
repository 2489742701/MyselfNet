#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
智能模式工具箱: 应用启动器 + 代理下载
=====================================
- 应用启动器: 双击启动 Edge/Chrome 或用户自己添加的程序, 只让该程序走本地代理
  (不修改系统代理)。浏览器用独立 --user-data-dir, 否则已打开的 Edge 会吞掉参数。
- 下载器: 经本地代理下载文件, 支持断点续传、进度回调、速度统计。

被 proxy_gui.py 调用, 也可以命令行使用:
  python smart_tools.py --list
  python smart_tools.py --launch edge --url https://www.google.com
  python smart_tools.py --download https://example.com/a.zip
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

import requests

from proxy_common import MIXED_PORT, ROOT, RUNTIME, log

try:
    sys.stdout.reconfigure(encoding="utf-8")
except Exception:
    pass

APPS_FILE = RUNTIME / "apps.json"
DOWNLOAD_DIR = Path(os.environ.get("USERPROFILE", str(Path.home()))) / "Downloads" / "freevpn_downloads"


def _proxy_url(port: int = MIXED_PORT) -> str:
    return f"http://127.0.0.1:{port}"


def proxy_env(port: int = MIXED_PORT) -> dict:
    """给子进程用的代理环境变量 (只影响该子进程及其子进程)。"""
    p = _proxy_url(port)
    env = os.environ.copy()
    for k in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "http_proxy", "https_proxy", "all_proxy"):
        env[k] = p
    env["NO_PROXY"] = "localhost,127.0.0.1,::1"
    env["no_proxy"] = env["NO_PROXY"]
    return env


# ---------------------------------------------------------------- 应用列表
def _find_exe(*candidates: str) -> str | None:
    for c in candidates:
        if c and Path(c).exists():
            return c
    return None


def _resolve_exe(exe: str) -> str:
    """解析程序路径: 支持相对路径 (相对本工具目录 / PATH 查找) 与环境变量。"""
    e = os.path.expandvars(exe)
    if Path(e).exists():
        return str(Path(e))
    # 相对本目录
    p = ROOT / e
    if p.exists():
        return str(p)
    # 仅文件名 → 在 PATH 里找
    if not Path(e).is_absolute() and "." in e:
        found = shutil.which(e)
        if found:
            return found
    return exe


def default_apps() -> list[dict]:
    pf = os.environ.get("ProgramFiles", r"C:\Program Files")
    pf86 = os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)")
    local = os.environ.get("LOCALAPPDATA", "")
    edge = _find_exe(
        pf86 + r"\Microsoft\Edge\Application\msedge.exe",
        pf + r"\Microsoft\Edge\Application\msedge.exe",
        r"%ProgramFiles(x86)%\Microsoft\Edge\Application\msedge.exe",
    )
    chrome = _find_exe(
        pf + r"\Google\Chrome\Application\chrome.exe",
        pf86 + r"\Google\Chrome\Application\chrome.exe",
        local + r"\Google\Chrome\Application\chrome.exe",
        r"%ProgramFiles%\Google\Chrome\Application\chrome.exe",
    )
    apps = [
        # Edge 每台 Windows 机器都有, 永远默认添加 (找不到绝对路径时存相对描述, 启动时再解析)
        {"name": "Edge", "exe": edge or r"%ProgramFiles(x86)%\Microsoft\Edge\Application\msedge.exe",
         "args": [], "browser": True, "isolated": False, "home": "https://www.google.com"},
    ]
    if chrome:
        apps.append({"name": "Chrome", "exe": chrome, "args": [], "browser": True,
                     "isolated": False, "home": "https://www.google.com"})
    return apps


def load_apps() -> list[dict]:
    """读取用户应用列表 (含默认浏览器); 不存在时写入默认列表。

    存的 exe 路径在返回前经 _resolve_exe 解析 (支持相对路径/环境变量/PATH),
    所以换机器或程序挪位置后仍能用。
    """
    RUNTIME.mkdir(parents=True, exist_ok=True)
    if APPS_FILE.exists():
        try:
            apps = json.loads(APPS_FILE.read_text(encoding="utf-8"))
            if isinstance(apps, list):
                have = {(a.get("name"), a.get("exe")) for a in apps if isinstance(a, dict)}
                for d in default_apps():
                    if (d["name"], d["exe"]) not in have and not any(
                            a.get("name") == d["name"] for a in apps):
                        apps.append(d)
                out = []
                for a in apps:
                    if not (isinstance(a, dict) and a.get("exe")):
                        continue
                    a = dict(a)
                    a["exe"] = _resolve_exe(a["exe"])
                    if Path(a["exe"]).exists():
                        out.append(a)
                return out
        except Exception:
            pass
    apps = default_apps()
    save_apps(apps)
    return apps


def save_apps(apps: list[dict]) -> None:
    RUNTIME.mkdir(parents=True, exist_ok=True)
    APPS_FILE.write_text(json.dumps(apps, ensure_ascii=False, indent=2), encoding="utf-8")


def add_app(name: str, exe: str, args: list[str] | None = None, browser: bool = False) -> dict:
    apps = load_apps()
    app = {"name": name.strip() or Path(exe).stem, "exe": str(Path(exe)), "args": args or [],
           "browser": browser, "home": "https://www.google.com" if browser else ""}
    apps = [a for a in apps if a.get("exe", "").lower() != app["exe"].lower()]
    apps.append(app)
    save_apps(apps)
    return app


def remove_app(exe: str) -> None:
    apps = [a for a in load_apps() if a.get("exe", "").lower() != exe.lower()]
    save_apps(apps)


CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


# ---------------------------------------------------------------- 真实图标提取
_ICON_CACHE: dict[str, str | None] = {}      # exe 路径 → PNG base64 (None=取不到)


def exe_icon_b64(exe: str) -> str | None:
    """提取 exe 的真实图标, 返回 48x48 PNG 的 base64 (取不到返回 None)。

    用 Win32 SHGetFileInfoW 拿 HICON → GetDIBits 转 RGBA → Pillow 转 PNG。
    结果按 exe 路径缓存 (进程内), 避免每次刷新列表都重取。
    非 Windows / 无 Pillow / 提取失败一律返回 None, 前端回退到 emoji。
    """
    if os.name != "nt" or not exe:
        return None
    exe = str(Path(exe))
    if exe in _ICON_CACHE:
        return _ICON_CACHE[exe]
    b64: str | None = None
    try:
        import base64
        import ctypes
        from PIL import Image  # Pillow: 项目打包环境自带
        import io

        class SHFILEINFOW(ctypes.Structure):
            _fields_ = [("hIcon", ctypes.c_void_p), ("iIcon", ctypes.c_int),
                        ("dwAttributes", ctypes.c_uint32),
                        ("szDisplayName", ctypes.c_wchar * 260),
                        ("szTypeName", ctypes.c_wchar * 80)]

        SHGFI_ICON = 0x000000100
        SHGFI_LARGEICON = 0x000000000
        shinfo = SHFILEINFOW()

        ok = ctypes.windll.shell32.SHGetFileInfoW(
            str(exe), 0, ctypes.byref(shinfo),
            ctypes.sizeof(shinfo), SHGFI_ICON | SHGFI_LARGEICON)
        if ok and shinfo.hIcon:
            hdc = ctypes.windll.user32.GetDC(None)
            try:
                # 48x48 帧足够 UI 显示; GetIconInfo→位图→DIB 像素
                class ICONINFO(ctypes.Structure):
                    _fields_ = [("fIcon", ctypes.c_int), ("xHotspot", ctypes.c_uint32),
                                ("yHotspot", ctypes.c_uint32), ("hbmMask", ctypes.c_void_p),
                                ("hbmColor", ctypes.c_void_p)]
                ii = ICONINFO()
                if ctypes.windll.user32.GetIconInfo(shinfo.hIcon, ctypes.byref(ii)):
                    bmp = ii.hbmColor or ii.hbmMask
                    class BITMAP(ctypes.Structure):
                        _fields_ = [("bmType", ctypes.c_int), ("bmWidth", ctypes.c_int),
                                    ("bmHeight", ctypes.c_int), ("bmWidthBytes", ctypes.c_int),
                                    ("bmPlanes", ctypes.c_uint16), ("bmBitsPixel", ctypes.c_uint16),
                                    ("bmBits", ctypes.c_void_p)]
                    bm = BITMAP()
                    if ctypes.windll.gdi32.GetObjectW(bmp, ctypes.sizeof(bm), ctypes.byref(bm)) \
                            and bm.bmWidth > 0:
                        w, h = bm.bmWidth, bm.bmHeight
                        class BITMAPINFOHEADER(ctypes.Structure):
                            _fields_ = [("biSize", ctypes.c_uint32), ("biWidth", ctypes.c_int),
                                        ("biHeight", ctypes.c_int), ("biPlanes", ctypes.c_uint16),
                                        ("biBitCount", ctypes.c_uint16), ("biCompression", ctypes.c_uint32),
                                        ("biSizeImage", ctypes.c_uint32), ("biXPelsPerMeter", ctypes.c_int),
                                        ("biYPelsPerMeter", ctypes.c_int),
                                        ("biClrUsed", ctypes.c_uint32), ("biClrImportant", ctypes.c_uint32)]
                        bi = BITMAPINFOHEADER()
                        bi.biSize = ctypes.sizeof(BITMAPINFOHEADER)
                        bi.biWidth = w
                        bi.biHeight = -h          # 负数 = 自顶向下行序
                        bi.biPlanes = 1
                        bi.biBitCount = 32
                        bi.biCompression = 0      # BI_RGB
                        buf = ctypes.create_string_buffer(w * h * 4)
                        class BITMAPINFO(ctypes.Structure):
                            _fields_ = [("bmiHeader", BITMAPINFOHEADER),
                                        ("bmiColors", ctypes.c_uint32 * 1)]
                        bmi = BITMAPINFO()
                        bmi.bmiHeader = bi
                        got = ctypes.windll.gdi32.GetDIBits(
                            hdc, bmp, 0, h, buf, ctypes.byref(bmi), 0)  # DIB_RGB_COLORS=0
                        if got:
                            img = Image.frombuffer("RGBA", (w, h), buf.raw, "raw", "BGRA", 0, 1)
                            out = io.BytesIO()
                            img.save(out, "PNG")
                            b64 = base64.b64encode(out.getvalue()).decode("ascii")
                    if ii.hbmColor:
                        ctypes.windll.gdi32.DeleteObject(ii.hbmColor)
                    if ii.hbmMask:
                        ctypes.windll.gdi32.DeleteObject(ii.hbmMask)
            finally:
                ctypes.windll.user32.ReleaseDC(None, hdc)
            ctypes.windll.user32.DestroyIcon(shinfo.hIcon)
    except Exception:
        b64 = None
    _ICON_CACHE[exe] = b64
    return b64


def _proc_running(exe: str) -> bool:
    name = Path(exe).name.lower()
    # CREATE_NO_WINDOW 必须加: GUI 版 (windoworld.exe, console=False) 调这里时,
    # 没有 flag 的 subprocess 会弹一个 CMD 黑框 —— close_running_browser 每
    # 0.4s 轮询一次 tasklist, 用户看到的就是"反复跳 CMD"。
    # timeout 必须有: tasklist 在系统异常 (WMI 损坏/杀软拦截) 时会挂起,
    # 没有它 launch_app 会永远卡住, 前端只能靠看门狗复位
    out = subprocess.run(["tasklist", "/FI", f"IMAGENAME eq {name}"],
                         capture_output=True, text=True, creationflags=CREATE_NO_WINDOW,
                         timeout=5)
    return name in (out.stdout or "").lower()


def close_running_app(exe: str, timeout: float = 8.0) -> bool:
    """结束指定程序的全部进程 (软件盒「退出」也用它)。

    先尝试正常关闭 (保留会话), 超时才强制结束。标签页可通过浏览器的
    "恢复" 按钮 或 Ctrl+Shift+T 找回。
    """
    name = Path(exe).name
    if not _proc_running(exe):
        return True
    try:
        subprocess.run(["taskkill", "/IM", name], capture_output=True,
                       creationflags=CREATE_NO_WINDOW, timeout=5)
    except Exception:
        pass
    deadline = time.time() + timeout
    while time.time() < deadline:
        if not _proc_running(exe):
            return True
        time.sleep(0.4)
    try:
        subprocess.run(["taskkill", "/IM", name, "/F"], capture_output=True,
                       creationflags=CREATE_NO_WINDOW, timeout=5)
        time.sleep(1.0)
    except Exception:
        pass
    return not _proc_running(exe)


def close_running_browser(exe: str, timeout: float = 8.0) -> bool:
    """浏览器关闭 (旧名, 语义并入 close_running_app; 保留以免破坏既有调用)。"""
    return close_running_app(exe, timeout)


def launch_app(app: dict, port: int = MIXED_PORT, url: str | None = None) -> subprocess.Popen:
    """启动应用并让它走本地代理。

    浏览器默认使用**系统原有配置** (书签/登录/扩展不变, 与平时一样), 只附加
    --proxy-server 参数; 仅当 app 里显式设 isolated=True 时才用独立配置目录。
    注意: 默认配置启动前必须先关闭正在运行的浏览器实例 (否则参数被忽略)。
    非浏览器应用只注入代理环境变量, 不做任何隔离。
    """
    exe = app.get("exe", "")
    if not exe or not Path(exe).exists():
        raise FileNotFoundError(f"找不到程序: {exe}")
    args = list(app.get("args") or [])
    if app.get("browser"):
        args.append(f"--proxy-server={_proxy_url(port)}")
        use_isolated = bool(app.get("isolated"))
        if not use_isolated and not close_running_browser(exe):
            # 关不干净 (常驻后台/被别的进程占用): 强杀也可能立刻复活, 而新的代理
            # 参数会被旧实例忽略。降级用独立配置目录打开 —— 保证"打得开、而且
            # 一定走代理"; 调用方会把降级显示出来, 不让用户以为程序坏了。
            use_isolated = True
        if use_isolated:
            profile = RUNTIME / ("browser_profile_" + Path(exe).stem)
            profile.mkdir(parents=True, exist_ok=True)
            args += [f"--user-data-dir={profile}", "--no-first-run", "--no-default-browser-check"]
        target = url or app.get("home") or "https://www.google.com"
        args.append(target)
    elif url:
        args.append(url)
    creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if not app.get("browser") else 0
    return subprocess.Popen([exe] + args, env=proxy_env(port), creationflags=creationflags)


# ---------------------------------------------------------------- 下载
def download_file(url: str, dest_dir: Path | None = None, port: int = MIXED_PORT,
                  progress=None, use_proxy: bool = True, timeout: float = 20,
                  filename: str | None = None, cancel=None, retries: int = 20) -> Path:
    """经本地代理下载, 支持断点续传与自动重试 (免费线路常中途断流)。

    progress(done_bytes, total_bytes_or_0, speed_bps) 回调; cancel 是 threading.Event。
    失败/超时会自动从 .part 文件续传, 最多 retries 次。
    """
    dest_dir = Path(dest_dir or DOWNLOAD_DIR)
    dest_dir.mkdir(parents=True, exist_ok=True)
    proxies = {"http": _proxy_url(port), "https": _proxy_url(port)} if use_proxy else None

    name = filename or url.split("?")[0].rstrip("/").rsplit("/", 1)[-1] or "download.bin"
    # 处理 Content-Disposition 的文件名由调用方决定; 这里做基本安全过滤
    name = "".join(ch for ch in name if ch not in '<>:"/\\|?*').strip() or "download.bin"
    final = dest_dir / name
    part = dest_dir / (name + ".part")

    total = 0
    last_error = ""
    for attempt in range(1, retries + 1):
        if cancel is not None and cancel.is_set():
            raise InterruptedError("已取消")
        existing = part.stat().st_size if part.exists() else 0
        # 禁用压缩: 断点续传的字节偏移必须对应原始文件, 否则 gzip 解码后 Range 会错位
        headers = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)",
                   "Accept-Encoding": "identity"}
        if existing:
            headers["Range"] = f"bytes={existing}-"
        try:
            r = requests.get(url, headers=headers, stream=True, timeout=timeout, proxies=proxies)
            if r.status_code == 416:  # 已下载完
                r.close()
                part.replace(final)
                return final
            if r.status_code not in (200, 206):
                r.close()
                raise RuntimeError(f"HTTP {r.status_code}")
            mode = "ab" if r.status_code == 206 and existing else "wb"
            if mode == "wb":
                existing = 0
            cl = r.headers.get("content-length")
            if cl and cl.isdigit():
                total = int(cl) + existing
            elif r.status_code == 200:
                total = 0
            t0 = time.time()
            done = existing
            last_report = 0.0
            try:
                with open(part, mode) as f:
                    for chunk in r.iter_content(65536):
                        if cancel is not None and cancel.is_set():
                            raise InterruptedError("已取消")
                        if not chunk:
                            continue
                        f.write(chunk)
                        done += len(chunk)
                        now = time.time()
                        if progress and (now - last_report >= 0.2 or (total and done >= total)):
                            last_report = now
                            speed = (done - existing) / max(now - t0, 0.001)
                            progress(done, total, speed)
            finally:
                r.close()
            part.replace(final)
            if progress:
                progress(done, total or done, (done - existing) / max(time.time() - t0, 0.001))
            return final
        except InterruptedError:
            raise
        except Exception as e:
            last_error = f"{type(e).__name__}: {str(e)[:80]}"
            if attempt >= retries:
                break
            # 稍等后从 .part 续传
            for _ in range(20):
                if cancel is not None and cancel.is_set():
                    raise InterruptedError("已取消")
                time.sleep(0.1)
            if progress:
                try:
                    progress(part.stat().st_size if part.exists() else 0, total, 0)
                except Exception:
                    pass
    raise RuntimeError(f"下载失败 (已重试 {retries} 次): {last_error}")


# ---------------------------------------------------------------- CLI
def main() -> int:
    import argparse
    ap = argparse.ArgumentParser(description="智能模式工具箱")
    ap.add_argument("--list", action="store_true", help="列出应用")
    ap.add_argument("--launch", help="按名称启动应用 (如 edge)")
    ap.add_argument("--url", help="启动时打开的网址")
    ap.add_argument("--download", help="经代理下载 URL")
    ap.add_argument("--out", help="下载目录")
    ap.add_argument("--port", type=int, default=MIXED_PORT)
    args = ap.parse_args()
    if args.list:
        for a in load_apps():
            print(f"- {a['name']}: {a['exe']}")
        return 0
    if args.launch:
        apps = load_apps()
        key = args.launch.lower()
        app = next((a for a in apps if key in a["name"].lower() or key in a["exe"].lower()), None)
        if not app:
            log(f"未找到应用: {args.launch}")
            return 1
        launch_app(app, args.port, args.url)
        log(f"已启动: {app['name']} (代理 127.0.0.1:{args.port})")
        return 0
    if args.download:
        last = [0]

        def show(done, total, speed):
            if time.time() - last[0] > 1:
                last[0] = time.time()
                pct = f"{done / total * 100:.1f}%" if total else ""
                log(f"  {done / 1048576:.1f} MB {pct}  {speed / 1048576:.2f} MB/s")
        p = download_file(args.download, Path(args.out) if args.out else None, args.port, progress=show)
        log(f"下载完成: {p}")
        return 0
    ap.print_help()
    return 0


if __name__ == "__main__":
    sys.exit(main())
