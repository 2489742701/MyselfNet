# -*- coding: utf-8 -*-
"""
windoworld 命令行版 (CLI)
========================
纯命令行, 无 GUI 依赖; 复用 proxy_common / proxy_test / smart_tools / app_launcher。

常用:
  windoworld-cli status                  查看状态
  windoworld-cli --gui start|stop|test|fetch|route use|app launch
                                         —— 驱动正在运行的桌面版 (前后端同一套状态机);
                                         桌面版没在跑则报错, 需本地执行时去掉 --gui
  windoworld-cli start [--system]        启动代理 (最优线路, 默认只开本机端口)
  windoworld-cli stop [--keep-core]      关闭代理
  windoworld-cli test [--limit N]        测速并保留最优线路
  windoworld-cli fetch                   抓取最新节点
  windoworld-cli route list [--search X] 列出手动选线路列表
  windoworld-cli route use <序号|名称>   切换线路
  windoworld-cli route add <URI|订阅链接> 添加自定义线路
  windoworld-cli node list|undo [序号]    被自动删除的节点: 查看/恢复 (两次机会已给才删)
  windoworld-cli app launch|close <名>   启动 / 结束应用 (close = 软件盒「退出」的命令行版)
  windoworld-cli download <URL>          经代理下载 (断点续传)
  windoworld-cli app list|launch|add     应用启动器
  windoworld-cli serve                   常驻: 启动代理 + 自动抓取/测速
  windoworld-cli autostart on|off        开机自启 (指向 serve)
  windoworld-cli shortcut                创建桌面快捷方式
  windoworld-cli install                 安装到用户目录 (避免被安全软件拦截)
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
from pathlib import Path

import proxy_test as pt
import smart_tools          # 模块级: _find_app/cmd_app/via_gui 都要用它, 别再按需 import

from proxy_common import (
    BEST_FILE, CORE_LOCK, MIXED_PORT, RESULT_FILE, ROOT, RUNTIME,
    as_delay, check_github_via_proxy, check_google_via_proxy, core_running, current_best,
    current_route, data_age_hours, ensure_mounted_full,
    get_system_proxy, load_proxies, load_state, log, mark_mounted, proxy_identity, save_state,
    set_group, set_route_state, set_system_proxy, apply_config, stop_core, write_config,
)

try:
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8")
except Exception:
    pass

APP_NAME = "windoworld-cli"
RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
# GUI 版在同一个 Run 键下的自启项; 两个版本同时自启会各起一个进程抢同一个 mihomo 核心
GUI_AUTOSTART_NAME = "windoworld"


# ---------------------------------------------------------------- 状态

def cmd_status(args: argparse.Namespace) -> int:
    st = load_state()
    running = core_running()
    print("windoworld 代理管家 (CLI)")
    print(f"核心      : {'● 运行中' if running else '○ 未启动'}  (127.0.0.1:{MIXED_PORT})")
    best = st.get("best") or "—"
    tags = "/".join(st.get("best_tags") or [])
    # "当前线路" = 核心实际在跑的那条 (route); "最新最优" = best。
    # 两者分开显示, 用户一眼能看出手动选过线路没有生效。
    route = current_route() or st.get("route") or ""
    if route and route != best:
        # 当前线路是用户手动选的那条 → 它的实测数据在 route_* 里,
        # 用 best_* 显示就是把别的节点的延迟贴到它头上 (张冠李戴)。
        rtags = "/".join(st.get("route_tags") or [])
        print(f"当前线路  : {route}" + (f"  [{rtags}]" if rtags else ""))
        print(f"最新最优  : {best}" + (f"  [{tags}]" if tags else ""))
    else:
        print(f"当前线路  : {route or best}" + (f"  [{tags}]" if tags else ""))
    parts = []
    if route and route != best:
        dg = as_delay(st.get("route_delay_G"))
        dh = as_delay(st.get("route_delay_H"))
        mbps = st.get("route_mbps")
    else:
        dg = as_delay(st.get("best_delay_G"))
        dh = as_delay(st.get("best_delay_H"))
        mbps = st.get("best_mbps")
    if dg:
        parts.append(f"谷歌 {dg}ms")
    if dh:
        parts.append(f"GitHub {dh}ms")
    if mbps:
        parts.append(f"{mbps} Mbps")
    if st.get("tested_at"):
        parts.append(f"测于 {st['tested_at']}")
    if parts:
        print("测速结果  : " + "  ·  ".join(parts))
    sp = get_system_proxy()
    on = sp.get("enabled") and str(sp.get("server", "")).startswith("127.0.0.1")
    print(f"系统代理  : {'开 ' + str(sp.get('server', '')) if on else '关'}")
    age = data_age_hours()
    print("节点数据  : " + (f"{age:.1f} 小时前更新" if age is not None else "无 (请先 fetch)"))
    frozen = bool(getattr(sys, "frozen", False))
    print(f"运行方式  : {'安装版 exe' if frozen else '源码运行'}")
    print(f"开机自启  : {'开' if _cli_autostart() else '关'}")
    return 0


def _cli_autostart() -> bool:
    """CLI 自己的开机自启项 (Run 值名 windoworld-cli)。"""
    import winreg
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY) as k:
            winreg.QueryValueEx(k, APP_NAME)
            return True
    except OSError:
        return False


# ---------------------------------------------------------------- 代理
def _start_proxy(verify: bool = True, system: bool = False) -> tuple[bool, bool]:
    """启动/重载核心并走最优线路。返回 (核心是否就绪, Google 是否可达)。"""
    proxies = load_proxies()
    if not proxies:
        log("!! 没有可用节点, 先运行 windoworld-cli fetch")
        return False, False
    try:
        from proxy_common import detect_foreign_core
        if detect_foreign_core():
            log("⚠ 检测到另一个 windoworld 副本 (桌面版/其它安装目录) 的核心占着 9090 端口: "
                "两个版本共用 7890/9090, 同时使用会互抢线路; 建议只保留一个在运行")
    except Exception:
        pass
    st = load_state()
    names = [p["name"] for p in proxies]
    # 线路选择顺序统一走 proxy_test.resolve_start_route (与 GUI 同一个函数,
    # 两边规则不许各写一份, 否则命令行和界面会选出不同的线路):
    #  1) 最新一轮测速结果**还没挂载过** → 用它 ("新的顶替旧的")
    #  2) 用户当前实际在跑的那条 (route 优先)
    #  3) 最新测速的最优
    #  4) 第一个节点 (兜底)
    try:
        from proxy_test import resolve_start_route
        best, pend_id = resolve_start_route(names)
    except Exception:
        pend_id = ""
        best = current_best(st)
        if best not in names:
            best = st.get("best") if st.get("best") in names else names[0]
    if st.get("best") not in names:
        log("!! 尚未测速 (或最优节点已失效), 暂用第一个节点; 建议运行 windoworld-cli test")
    # 持锁: GUI 进程可能同时在写配置/切线路, 不加锁会出现两个人抢核心。
    # write_config → apply_config → 挂载 → 按需 mark_mounted 收拢在
    # ensure_mounted_full (与 GUI 启动流程同一份实现)。
    with CORE_LOCK:
        if not ensure_mounted_full(proxies, best, pend_id=pend_id):
            return False, False
    log(f"当前线路: {best}")
    log(f"本机代理端口: 127.0.0.1:{MIXED_PORT} (HTTP/SOCKS5)")
    if system:
        set_system_proxy(True)
    ok = False
    if verify:
        for _ in range(3):
            if check_google_via_proxy(MIXED_PORT):
                ok = True
                break
            time.sleep(1)
        log("✓ Google 连通正常" if ok else "✗ Google 连通失败 — 该线路可能已失效, 建议重新运行 windoworld-cli test")
    else:
        ok = True
    return True, ok


def cmd_start(args: argparse.Namespace) -> int:
    core_ok, google_ok = _start_proxy(verify=True, system=getattr(args, "system", False))
    if not core_ok:
        return 1
    return 0 if google_ok else 2


def cmd_stop(args: argparse.Namespace) -> int:
    set_system_proxy(False)
    if not getattr(args, "keep_core", False):
        if not stop_core():
            print("!! 系统代理已关闭, 但核心进程未能结束 (可能缺少权限), "
                  "可在任务管理器里手动结束 mihomo.exe")
            return 1
    print("✓ 代理已关闭" + (" (核心保留)" if getattr(args, "keep_core", False) else ""))
    return 0


def cmd_serve(args: argparse.Namespace) -> int:
    """常驻: 启动代理 + 自动抓取/测速, 适合开机自启。"""
    core_ok, _ = _start_proxy(verify=False)
    if not core_ok:
        return 1
    from auto_tasks import AutoScheduler
    sched = AutoScheduler(log_fn=print)
    sched.start()
    log("自动任务已启动 (每天 08:00 抓取, 每 6 小时测速); Ctrl+C 退出")
    try:
        while True:
            time.sleep(60)
    except KeyboardInterrupt:
        sched.stop()
    return 0


# ---------------------------------------------------------------- 测速/抓取
def cmd_test(args: argparse.Namespace) -> int:
    from proxy_test import run_test, mode_label
    log(f"开始测速: limit={args.limit or '全部'} workers={args.workers} top={args.top}")
    # CLI 是前台命令: 下载测速同步跑完再返回 (async_speed=False);
    # 桌面版则是延迟测速+挂载完成后, 下载速度放后台异步测 (不阻塞连接/界面)。
    res = run_test(limit=args.limit, workers=args.workers, timeout_ms=args.timeout,
                   top=args.top, do_speed=not args.no_speed, verify_exit=True,
                   async_speed=False)
    if res.get("ok"):
        s = res.get("summary", {})
        print(f"✓ 测速完成: 最优 {s.get('best', '')}  (选线模式: {mode_label(s.get('select_mode'))})  "
              f"谷歌通 {s.get('google_ok', 0)}  GitHub通 {s.get('github_ok', 0)}  双通 {s.get('both_ok', 0)}")
        verdict = s.get("exit_verdict")
        if verdict == "timeout":
            print("… 真实出网探测超时 (未确定): 这不代表 Google 不可达, 线路保持原样, 稍后会自动重试")
        elif verdict == "fail":
            print("!! 真实出网复核未通过 (最优及候选线路都确定出不了网), 线路保持原样")
        elif verdict == "ok" and s.get("route") and s.get("route") != s.get("best"):
            print(f"✓ 真实出网复核: 测速最优实际出网不通, 已自动换到 {s.get('route')}")
        return 0
    print(f"测速失败: {res.get('error') or '未知错误'}")
    return 1


def cmd_fetch(args: argparse.Namespace) -> int:
    from fetch_nodes import run_fetch as fetch
    log("开始抓取节点…")
    stats = fetch(days=args.days, max_articles=args.max_articles, outdir=str(ROOT / "output"))
    n = stats.get("_total_uris", 0)
    c = stats.get("_clash_nodes", 0)
    print(f"✓ 抓取完成: {n} 个 URI / {c} 个 Clash 节点")
    return 0 if (n or c) else 1


# ---------------------------------------------------------------- 线路
def _route_rows() -> list[dict]:
    """读取测速结果, 关联本地节点, 排出可用线路 (双站优先, 再按最低延迟)。"""
    try:
        data = json.loads(RESULT_FILE.read_text(encoding="utf-8"))
        rows = [r for r in data.get("results", []) if r.get("ok")]
    except Exception:
        rows = []
    try:
        local = load_proxies()
    except Exception:
        local = []
    idents = {proxy_identity(p): p for p in local}
    by_name = {p["name"]: p for p in local}

    def best_delay(r: dict) -> int:
        # 与 GUI / pick_best 共用 proxy_test.min_delay (唯一口径)
        return pt.min_delay(r)

    from proxy_test import result_rank_key, get_select_mode
    _mode = get_select_mode()

    def sort_key(r: dict):
        # 与 GUI / pick_best 共用同一口径 (按当前选线模式排序, 不再各写一份)
        return result_rank_key(r, _mode)

    out: list[dict] = []
    seen: set[str] = set()
    for r in sorted(rows, key=sort_key):
        p = idents.get(r.get("id") or "")
        if p is None:
            p = by_name.get(r.get("name", ""))
        if p is None:
            continue
        ident = proxy_identity(p)
        if ident in seen:
            continue
        seen.add(ident)
        item = dict(r)
        item["name"] = p["name"]
        item["delay"] = best_delay(r)
        out.append(item)
    return out


def cmd_route_list(args: argparse.Namespace) -> int:
    rows = _route_rows()
    q = (args.search or "").strip().lower()
    if q:
        rows = [r for r in rows if q in r["name"].lower()]
    if args.limit:
        rows = rows[:args.limit]
    if not rows:
        print("暂无可用线路 (先运行 windoworld-cli test)")
        return 0
    st = load_state()
    cur = current_route() or st.get("route") or ""
    print(f"{'#':>3}  {'延迟':>8}  {'站点':<10}  {'速度':>9}  节点")
    for i, r in enumerate(rows, 1):
        tags = r.get("tags") or []
        site = "谷歌+GitHub" if len(tags) == 2 else ("谷歌" if "G" in tags else "GitHub")
        mbps = r.get("mbps") or 0
        mark = "  ★当前" if r["name"] == cur else ""
        print(f"{i:>3}  {str(r['delay']) + 'ms':>8}  {site:<10}  {mbps:>7.2f}M  {r['name']}{mark}")
    print(f"共 {len(rows)} 条可用线路")
    return 0


def _resolve_target(target: str) -> tuple[str | None, dict | None]:
    """把 route use 的目标 (序号/名称片段) 解析成 (最终名称, 该行数据)。

    序号按当前选线模式排序 (与 route list 同序); 名称支持唯一片段匹配。
    解析不了时打印原因并返回 (None, None)。本地执行与 --gui 驱动共用。
    """
    proxies = load_proxies()
    names = [p["name"] for p in proxies]
    if not names:
        print("没有可用节点, 先运行 windoworld-cli fetch")
        return None, None
    if target.isdigit():
        rows = _route_rows()
        idx = int(target) - 1
        if idx < 0 or idx >= len(rows):
            print(f"序号超出范围 (1~{len(rows)})")
            return None, None
        return rows[idx]["name"], rows[idx]
    name = target
    if target not in names:
        hits = [n for n in names if target.lower() in n.lower()]
        if len(hits) == 1:
            name = hits[0]
        elif not hits:
            print(f"未找到节点: {target}")
            return None, None
        else:
            print(f"匹配到多个节点 ({len(hits)} 个), 请输入更完整的名称:")
            for h in hits[:15]:
                print("  " + h)
            return None, None
    row = next((r for r in _route_rows() if r["name"] == name), None)
    return name, row


def cmd_route_use(args: argparse.Namespace) -> int:
    name, row = _resolve_target(args.target)
    if name is None:
        return 1
    proxies = load_proxies()
    names = [p["name"] for p in proxies]
    running = core_running()
    switched = True
    if running:
        switched = bool(set_group("BEST", name) and set_group("PROXY", "BEST"))
    # 手动选线只改 route (实际生效的线路), **不动 best** ——
    # best 是"最新一轮测速选出的最优", 覆盖它会让下一轮测速选不出新最优。
    # 该线路的实测数据写进 **route_tags / route_delay / route_mbps** ——
    # 不能写 best_*: 那是"最新一轮测速选出的最优"的字段, 手动选线会把它
    # 污染掉, 下一轮测速就再也选不出新的最优了。
    # route 信息与实测数据**一次写全**: 拆两次磁盘写会出现"route 改了但
    # route_* 还是上一条线路"的中间态。
    if row is None:
        for r in _route_rows():
            if r["name"] == name:
                row = r
                break
    patch = {"route": name, "manual": True,
             "route_at": time.strftime("%Y-%m-%d %H:%M:%S")}
    if row:
        patch.update({"route_tags": row.get("tags") or [],
                      "route_delay": row.get("delay"),
                      "route_delay_G": row.get("delay_G"),
                      "route_delay_H": row.get("delay_H"),
                      "route_mbps": row.get("mbps") or 0})
    save_state(patch)
    if not running:
        print(f"✓ 已选择线路: {name} (核心未运行, 下次 start 生效)")
        return 0
    print(f"{'✓' if switched else '✗'} 已切换线路: {name}")
    return 0 if switched else 1


def cmd_route_add(args: argparse.Namespace) -> int:
    from proxy_common import add_custom_routes
    text = "\n".join(args.lines)
    added, failed = add_custom_routes(text)
    print(f"自定义线路: 新增 {added} 个, 失败 {failed} 行")
    return 0 if added or not failed else 1


def cmd_selfcheck(args: argparse.Namespace) -> int:
    """环境自检: 重点是打包版里的 HTTPS/SSL 能力 (坏了界面就会一直显示 Google 不可达)。"""
    try:
        from proxy_common import CORE_EXE, ssl_available
    except Exception as e:
        print(f"自检失败: {type(e).__name__}: {e}")
        return 1
    https_ok = ssl_available()
    print("windoworld 环境自检")
    print(f"HTTPS/SSL : {'✓ 正常' if https_ok else '✗ 不可用 (_ssl / OpenSSL DLL 不配套; 打包时要带上 Python 自带的 libssl/libcrypto)'}")
    print(f"核心文件  : {'✓ 存在' if CORE_EXE.exists() else '✗ 缺失: ' + str(CORE_EXE)}")
    print(f"运行方式  : {'安装版 exe' if getattr(sys, 'frozen', False) else '源码运行'}")
    return 0 if https_ok else 2


# ---------------------------------------------------------------- 下载/应用
def _ensure_core() -> bool:
    if core_running():
        return True
    core_ok, _ = _start_proxy(verify=False)
    return core_ok


def cmd_download(args: argparse.Namespace) -> int:
    import smart_tools
    if not _ensure_core():
        return 1
    last = [0.0]

    def show(done: int, total: int, speed: float) -> None:
        now = time.time()
        if now - last[0] >= 1.0 or (total and done >= total):
            last[0] = now
            pct = f"{done / total * 100:5.1f}%" if total else "  ..."
            print(f"  {done / 1048576:8.1f} MB  {pct}  {speed / 1048576:6.2f} MB/s", flush=True)

    try:
        p = smart_tools.download_file(
            args.url, Path(args.out) if args.out else None,
            progress=show, filename=args.filename)
    except Exception as e:
        print(f"✗ 下载失败: {type(e).__name__}: {e}")
        return 1
    print(f"✓ 下载完成: {p}")
    return 0


def _find_app(key: str) -> dict | None:
    """按名字/路径片段找应用 (唯一匹配); 本地执行与 --gui 驱动共用。"""
    apps = smart_tools.load_apps()
    k = key.lower()
    return next((a for a in apps if k in a["name"].lower() or k in a["exe"].lower()), None)


def cmd_app(args: argparse.Namespace) -> int:
    import smart_tools
    if args.app_cmd == "list":
        apps = smart_tools.load_apps()
        if not apps:
            print("还没有应用, 用 windoworld-cli app add <exe> 添加")
            return 0
        for a in apps:
            flag = " (浏览器)" if a.get("browser") else ""
            print(f"- {a['name']}: {a['exe']}{flag}")
        return 0
    if args.app_cmd == "add":
        exe = Path(args.exe).expanduser()
        if not exe.exists():
            print(f"找不到程序: {exe}")
            return 1
        name = args.name or exe.stem
        smart_tools.add_app(name, str(exe))
        print(f"✓ 已添加应用: {name}")
        return 0
    if args.app_cmd == "launch":
        app = _find_app(args.name)
        if not app:
            print(f"未找到应用: {args.name} (用 app list 查看)")
            return 1
        if not _ensure_core():
            return 1
        try:
            smart_tools.launch_app(app, MIXED_PORT, args.url)
        except Exception as e:
            print(f"✗ 启动失败: {type(e).__name__}: {e}")
            return 1
        print(f"✓ 已启动: {app['name']} (走代理 127.0.0.1:{MIXED_PORT})")
        return 0
    if args.app_cmd == "close":
        app = _find_app(args.name)
        if not app:
            print(f"未找到应用: {args.name} (用 app list 查看)")
            return 1
        from smart_tools import close_running_app
        ok = close_running_app(app["exe"])
        name = Path(app["exe"]).name
        print(f"✓ 已退出 {name}" if ok else f"✗ {name} 未在运行或退出失败")
        return 0 if ok else 1
    return 0


# ---------------------------------------------------------------- 节点封禁 (删除)
def cmd_node(args: argparse.Namespace) -> int:
    """硬封禁管理: list 查看被删节点 / undo 恢复 (自动删除发生在测速汇总时)。"""
    from proxy_common import load_bans, unban_node

    bans = load_bans()
    if args.node_cmd == "list":
        if not bans:
            print("没有被封禁的节点")
            return 0
        for i, (ident, info) in enumerate(bans.items(), 1):
            when = str((info or {}).get("banned_at") or "")
            why = str((info or {}).get("reason") or "")
            print(f"{i:>3}  {ident}   [{why} · {when}]")
        print(f"共 {len(bans)} 个已移出节点池; 恢复: windoworld-cli node undo <序号>")
        return 0
    target = args.target
    ident = None
    if target.isdigit():
        keys = list(bans.keys())
        idx = int(target) - 1
        if 0 <= idx < len(keys):
            ident = keys[idx]
    elif target in bans:
        ident = target
    if ident is None:
        print(f"未找到封禁项: {target} (用 windoworld-cli node list 查看)")
        return 1
    ok = unban_node(ident)
    print(f"✓ 已恢复节点: {ident}" if ok else "恢复失败")
    return 0 if ok else 1


# ---------------------------------------------------------------- GUI 控制面 (--gui)
def _runtime_candidates() -> list[Path]:
    """可能存放运行中桌面版状态的目录: 本进程 runtime + 标准安装位。

    源码版 CLI 与安装版 GUI 是两个 runtime (开发目录 vs %LOCALAPPDATA%\\Programs),
    双端一体要求"谁开着听谁的": 心跳最新的那个就是正在运行的桌面版。
    """
    out = [RUNTIME]
    base = os.environ.get("LOCALAPPDATA")
    if base:
        out.append(Path(base) / "Programs" / "windoworld" / "runtime")
    return out


def _gui_ctl() -> tuple[Path, float] | None:
    """找到 enabled 且心跳新鲜的 gui_ctl.json; 返回 (路径, 年龄秒) 或 None。"""
    now = time.time()
    for rt in _runtime_candidates():
        f = rt / "gui_ctl.json"
        try:
            info = json.loads(f.read_text(encoding="utf-8"))
            age = now - f.stat().st_mtime
            if info.get("enabled") and age < 10.0:
                return f, age
        except Exception:
            continue
    return None


def gui_alive() -> bool:
    """桌面版是否在跑 (任一 runtime 的控制面心跳新鲜)。"""
    return _gui_ctl() is not None


def post_to_gui(cmd: str, args: dict | None = None, wait_s: float = 10.0):
    """把命令投进运行中桌面版的 ctl/inbox, 等 ctl/done 同名回执。返回 (ok, msg)。

    超时不视为失败: 后端 cmd_* 都是"受理即返回", 长任务进度在界面里看。
    """
    import uuid
    hit = _gui_ctl()
    if hit is None:
        return False, "找不到在跑的桌面版"
    rt = hit[0].parent
    inbox = rt / "ctl" / "inbox"
    done_dir = rt / "ctl" / "done"
    try:
        inbox.mkdir(parents=True, exist_ok=True)
        done_dir.mkdir(parents=True, exist_ok=True)
    except Exception as e:
        return False, f"控制面不可写: {e}"
    rid = f"cli-{int(time.time())}-{uuid.uuid4().hex[:6]}.json"
    req = {"cmd": cmd, "args": args or {}, "from": APP_NAME}
    try:
        # 原子投递: 避免处理方读到写了一半的请求
        tmp = inbox / (rid + ".tmp")
        tmp.write_text(json.dumps(req, ensure_ascii=False), encoding="utf-8")
        tmp.replace(inbox / rid)
    except Exception as e:
        return False, f"投递失败: {e}"
    deadline = time.time() + wait_s
    while time.time() < deadline:
        f = done_dir / rid
        if f.exists():
            try:
                res = json.loads(f.read_text(encoding="utf-8"))
            except Exception:
                res = {}
            return bool(res.get("ok")), str(res.get("msg") or "")
        time.sleep(0.2)
    return True, "(界面侧已受理, 长任务进度请在桌面版中查看)"


def via_gui(args, use_gui: bool) -> int | None:
    """--gui 模式: 能驱动的命令交给运行中的桌面版执行; 返回退出码或 None (=仍走本地)。"""
    if not use_gui:
        return None
    c = getattr(args, "cmd", None)
    rc: int | None = None
    if c in ("start", "stop", "test", "fetch"):
        ok, m = post_to_gui(c)
        print(m)
        rc = 0 if ok else 1
    elif c == "route" and getattr(args, "route_cmd", None) == "use":
        name, _row = _resolve_target(args.target)
        if name is None:
            return 1
        ok, m = post_to_gui("route_use", {"name": name})
        print(m)
        rc = 0 if ok else 1
    elif c == "app" and args.app_cmd == "launch":
        app = _find_app(args.name)
        if app is None:
            print(f"未找到应用: {args.name} (用 app list 查看)")
            return 1
        ok, m = post_to_gui("launch_app", {"exe": app["exe"]})
        print(m)
        rc = 0 if ok else 1
    elif c == "app" and args.app_cmd == "close":
        app = _find_app(args.name)
        if app is None:
            print(f"未找到应用: {args.name} (用 app list 查看)")
            return 1
        ok, m = post_to_gui("close_app", {"exe": app["exe"]})
        print(m)
        rc = 0 if ok else 1
    if rc is not None:
        return rc
    print("(该命令不驱动界面, 在本地直接执行)")
    return None


# ---------------------------------------------------------------- 系统集成
def _cli_install_dir() -> Path:
    base = os.environ.get("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
    return Path(base) / "Programs" / APP_NAME


def _frozen_root() -> Path | None:
    if not getattr(sys, "frozen", False):
        return None
    return Path(sys.executable).resolve().parent


def _cli_install() -> Path:
    src = _frozen_root()
    if src is None:
        raise RuntimeError("源码运行不需要安装")
    dst = _cli_install_dir()
    exe = dst / f"{APP_NAME}.exe"
    if src == dst:
        return exe
    dst.mkdir(parents=True, exist_ok=True)
    import shutil
    for item in src.iterdir():
        target = dst / item.name
        if item.is_dir():
            if item.name in ("output", "runtime") and target.exists():
                continue
            shutil.copytree(item, target, dirs_exist_ok=True)
        else:
            try:
                shutil.copy2(item, target)
            except PermissionError:
                raise RuntimeError(f"复制失败, 文件正被占用: {target}\n请关闭正在运行的 windoworld-cli 后重试")
    return exe


def _installed_exe() -> Path | None:
    e = _cli_install_dir() / f"{APP_NAME}.exe"
    return e if e.exists() else None


def _autostart_command(exe: Path, extra: str = "") -> str:
    """Run 键值: 用隐藏窗口的 PowerShell 启动 serve (常驻代理+定时任务)。"""
    return (f'powershell -NoProfile -WindowStyle Hidden -Command "& \'{exe}\' {extra}serve"')


def cmd_install(args: argparse.Namespace) -> int:
    try:
        exe = _cli_install()
    except Exception as e:
        print(f"✗ 安装失败: {e}")
        return 1
    print(f"✓ 已安装: {exe}")
    print(f"  目录: {exe.parent}")
    try:
        if _ensure_user_path(exe.parent):
            print("✓ 已把安装目录加入用户 PATH (新开的终端里可直接运行 windoworld-cli)")
        else:
            print("  安装目录已在用户 PATH 中")
    except Exception as e:
        print(f"  提示: 未能自动写入用户 PATH ({type(e).__name__}: {e})")
        print(f"  可手动把该目录加入 PATH, 或直接用完整路径运行: {exe}")
    return 0


def _ensure_user_path(dirpath: Path) -> bool:
    """把安装目录加入 HKCU\\Environment\\Path (无需管理员)。返回是否新增。"""
    import ctypes
    import winreg
    target = os.path.normcase(str(dirpath).rstrip("\\"))
    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, "Environment", 0,
                        winreg.KEY_READ | winreg.KEY_SET_VALUE) as k:
        try:
            cur, typ = winreg.QueryValueEx(k, "Path")
        except FileNotFoundError:
            cur, typ = "", winreg.REG_EXPAND_SZ
        parts = [p for p in str(cur).split(";") if p]
        if any(os.path.normcase(os.path.expandvars(p).strip().rstrip("\\")) == target for p in parts):
            return False
        parts.append(str(dirpath))
        winreg.SetValueEx(k, "Path", 0, typ or winreg.REG_EXPAND_SZ, ";".join(parts))
    try:
        res = ctypes.c_ulong()
        ctypes.windll.user32.SendMessageTimeoutW(0xFFFF, 0x000D, 0, "Environment",
                                                 0x0002, 5000, ctypes.byref(res))
    except Exception:
        pass
    return True


def cmd_autostart(args: argparse.Namespace) -> int:
    import winreg
    want = args.state == "on"
    inst = _installed_exe()
    extra = ""
    if inst is not None:
        exe = inst
    elif getattr(sys, "frozen", False):
        exe = Path(sys.executable).resolve()
    else:
        # 源码运行: 用 pythonw 跑 windoworld_cli.py serve
        py = Path(sys.executable).resolve()
        pyw = py.with_name("pythonw.exe")
        exe = pyw if pyw.exists() else py
        extra = f'"{Path(__file__).resolve()}" '
    if want:
        cmd = _autostart_command(exe, extra)
        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY, 0, winreg.KEY_SET_VALUE) as k:
                winreg.SetValueEx(k, APP_NAME, 0, winreg.REG_SZ, cmd)
                # 与 GUI 版互斥: 删掉 GUI 的自启项, 避免开机同时起两个进程抢核心
                try:
                    winreg.DeleteValue(k, GUI_AUTOSTART_NAME)
                except FileNotFoundError:
                    pass
        except PermissionError:
            print("✗ 写注册表被拒绝 (可能被安全软件拦截)。请先运行: windoworld-cli install, 再用安装版设置")
            return 1
        print(f"✓ 开机自启已开启: {cmd}")
    else:
        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY, 0, winreg.KEY_SET_VALUE) as k:
                winreg.DeleteValue(k, APP_NAME)
        except FileNotFoundError:
            pass
        except PermissionError:
            print("✗ 修改注册表被拒绝")
            return 1
        print("✓ 开机自启已关闭")
    return 0


def cmd_shortcut(args: argparse.Namespace) -> int:
    import app_launcher
    inst = _installed_exe()
    exe = inst or (_frozen_root() / f"{APP_NAME}.exe" if _frozen_root() else None)
    if exe is None or not exe.exists():
        print("✗ 找不到可执行文件 (源码运行不创建 exe 快捷方式)")
        return 1
    # app_launcher.create_shortcut(path, exe) 支持指定目标 exe; 快捷方式名用 windoworld-cli
    path = app_launcher.desktop_dir() / f"{APP_NAME}.lnk"
    try:
        app_launcher.create_shortcut(path, exe)
    except Exception as e:
        print(f"✗ 创建快捷方式失败: {type(e).__name__}: {e}")
        return 1
    print(f"✓ 桌面快捷方式已创建: {path}")
    return 0


# ---------------------------------------------------------------- 入口
def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(
        prog="windoworld-cli",
        description="windoworld 代理管家 命令行版 (自动测速优选 + 代理下载)",
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    sub = ap.add_subparsers(dest="cmd")

    ap.add_argument("--gui", action="store_true",
                    help="驱动正在运行的桌面版执行 (start/stop/test/fetch/route use/app launch); "
                         "也可用环境变量 WINDOWORLD_GUI=1 代替")

    p = sub.add_parser("status", help="查看代理/线路/系统集成状态")
    p.set_defaults(func=cmd_status)

    p = sub.add_parser("selfcheck", help="环境自检 (HTTPS/SSL 能力、核心文件等)")
    p.set_defaults(func=cmd_selfcheck)

    p = sub.add_parser("start", help="启动代理 (最优线路, 默认只开本机端口)")
    p.add_argument("--system", action="store_true", help="同时开启 Windows 系统代理")
    p.set_defaults(func=cmd_start)

    p = sub.add_parser("stop", help="关闭代理 (关系统代理 + 停核心)")
    p.add_argument("--keep-core", action="store_true", help="只关系统代理, 保留核心")
    p.set_defaults(func=cmd_stop)

    p = sub.add_parser("serve", help="常驻: 启动代理 + 自动抓取/测速 (开机自启用)")
    p.set_defaults(func=cmd_serve)

    p = sub.add_parser("test", help="测速并保留最优线路")
    p.add_argument("--limit", type=int, default=0, help="只测前 N 个节点 (默认全部)")
    p.add_argument("--workers", type=int, default=16, help="并发数 (默认16)")
    p.add_argument("--timeout", type=int, default=5000, help="单节点超时 ms (默认5000)")
    p.add_argument("--top", type=int, default=8, help="下载测速候选数 (默认8)")
    p.add_argument("--no-speed", action="store_true", help="只测延迟, 不做下载测速")
    p.set_defaults(func=cmd_test)

    p = sub.add_parser("fetch", help="抓取最新节点")
    p.add_argument("--days", type=int, default=5, help="回溯天数 (默认5)")
    p.add_argument("--max-articles", type=int, default=2, help="最多抓几篇每日帖")
    p.set_defaults(func=cmd_fetch)

    p = sub.add_parser("route", help="手动选线路")
    rsub = p.add_subparsers(dest="route_cmd")
    rp = rsub.add_parser("list", help="列出可用线路")
    rp.add_argument("--search", default="", help="按名称过滤")
    rp.add_argument("--limit", type=int, default=30, help="最多显示条数 (默认30)")
    rp.set_defaults(func=cmd_route_list)
    rp = rsub.add_parser("use", help="切换到指定线路 (序号或名称)")
    rp.add_argument("target", help="route list 里的序号, 或节点名称/片段")
    rp.set_defaults(func=cmd_route_use)
    rp = rsub.add_parser("add", help="添加自定义线路 (URI 或订阅链接)")
    rp.add_argument("lines", nargs="+", help="每行一个 URI 或订阅地址")
    rp.set_defaults(func=cmd_route_add)

    p = sub.add_parser("download", help="经代理下载文件 (断点续传)")
    p.add_argument("url")
    p.add_argument("--out", help="保存目录 (默认 下载/freevpn_downloads)")
    p.add_argument("--filename", help="保存文件名")
    p.set_defaults(func=cmd_download)

    p = sub.add_parser("app", help="应用启动器: list / launch / add / close")
    asub = p.add_subparsers(dest="app_cmd")
    rp = asub.add_parser("list", help="列出应用")
    rp.set_defaults(func=cmd_app)
    rp = asub.add_parser("launch", help="启动应用 (只让该应用走代理)")
    rp.add_argument("name", help="应用名 (如 edge / chrome)")
    rp.add_argument("--url", help="启动时打开的网址")
    rp.set_defaults(func=cmd_app)
    rp = asub.add_parser("add", help="添加应用")
    rp.add_argument("exe", help="程序 exe 路径")
    rp.add_argument("--name", help="显示名称")
    rp.set_defaults(func=cmd_app)
    rp = asub.add_parser("close", help="结束某应用的全部进程 (软件盒「退出」的命令行版)")
    rp.add_argument("name", help="应用名 (如 edge)")
    rp.set_defaults(func=cmd_app)

    p = sub.add_parser("install", help="把当前打包目录安装到 %%LOCALAPPDATA%%\\Programs\\windoworld-cli")
    p.set_defaults(func=cmd_install)

    p = sub.add_parser("autostart", help="开机自启: on / off")
    p.add_argument("state", choices=["on", "off"])
    p.set_defaults(func=cmd_autostart)

    p = sub.add_parser("shortcut", help="创建桌面快捷方式")
    p.set_defaults(func=cmd_shortcut)

    p = sub.add_parser("node", help="节点封禁管理 (反复连不上的节点会被自动删除): list / undo")
    nsub = p.add_subparsers(dest="node_cmd")
    np_ = nsub.add_parser("list", help="列出已被移出节点池的节点")
    np_.set_defaults(func=cmd_node)
    np_ = nsub.add_parser("undo", help="恢复某个被删除的节点")
    np_.add_argument("target", help="list 里的序号或完整身份串")
    np_.set_defaults(func=cmd_node)

    return ap


def main(argv: list[str] | None = None) -> int:
    # 打包成 exe 后相对路径 (output/runtime) 统一以 exe 所在目录为基准
    try:
        os.chdir(ROOT)
    except Exception:
        pass
    # 旧版本遗留的 state.json 字段先迁移一次 (与 GUI 同一套逻辑)。
    try:
        from proxy_common import migrate_state
        migrate_state()
    except Exception:
        pass
    ap = build_parser()
    args = ap.parse_args(argv)
    use_gui = bool(getattr(args, "gui", False)) or os.environ.get("WINDOWORLD_GUI") == "1"
    if use_gui and getattr(args, "func", None) is not None:
        c = getattr(args, "cmd", None)
        driven = (c in ("start", "stop", "test", "fetch")
                  or (c == "route" and getattr(args, "route_cmd", None) == "use")
                  or (c == "app" and getattr(args, "app_cmd", None) in ("launch", "close")))
        if driven and not gui_alive():
            print("!! 桌面版没在运行 (控制面心跳缺失): 无法 --gui 驱动。")
            print("   先启动 windoworld, 或去掉 --gui 走本地模式。")
            return 2
        routed = via_gui(args, True)
        if routed is not None:
            return routed
    if not getattr(args, "func", None):
        ap.print_help()
        return 0
    if getattr(args, "cmd", None) == "route" and not getattr(args, "route_cmd", None):
        ap.parse_args(["route", "--help"])
        return 0
    if getattr(args, "cmd", None) == "app" and not getattr(args, "app_cmd", None):
        ap.parse_args(["app", "--help"])
        return 0
    if getattr(args, "cmd", None) == "node" and not getattr(args, "node_cmd", None):
        ap.parse_args(["node", "--help"])
        return 0
    try:
        return int(args.func(args) or 0)
    except KeyboardInterrupt:
        print("已取消")
        return 130
    except Exception as e:
        print(f"!! {type(e).__name__}: {e}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
