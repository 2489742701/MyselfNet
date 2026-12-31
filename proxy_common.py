#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
代理公共层: 核心管理 / 配置生成 / 系统代理开关 / mihomo API
===========================================================
供 proxy_test.py / proxy_on.py / proxy_off.py / proxy_gui.py / download.py 共用。

设计要点:
- 核心用 mihomo (Clash.Meta), 配置动态生成到 runtime/config.yaml
- 节点来源 = output/clash.yaml + nodes.txt 经 uri_to_clash 转换补全 (hysteria2/reality/xhttp/wireguard...)
- 系统代理写 Windows 注册表 (HKCU Internet Settings) 并通知 WinINet 刷新
- 运行时状态 (secret / best / 端口) 存 runtime/state.json
"""

from __future__ import annotations

import ctypes
import contextlib
import json
import os
import socket
import subprocess
import sys
import threading
import time
import urllib.parse as up
import zipfile
from io import BytesIO
from pathlib import Path

import requests
import yaml

try:
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8")
except Exception:
    pass

# 打包成 exe 后 (PyInstaller) __file__ 在临时/内部目录, 可写数据要放在 exe 旁边
ROOT = (Path(sys.executable).resolve().parent if getattr(sys, "frozen", False)
        else Path(__file__).resolve().parent)
_IS_WIN = sys.platform == "win32"
# 桌面版是窗口程序 (console=False), 没有控制台可继承: 调 powershell/taskkill
# 这类控制台程序时不带 CREATE_NO_WINDOW 就会新开一个 CMD 黑框闪一下。
CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
CORE_NAME = "mihomo.exe" if _IS_WIN else "mihomo"
CORE_EXE = ROOT / "core" / CORE_NAME
RUNTIME = ROOT / "runtime"
CONFIG_FILE = RUNTIME / "config.yaml"
STATE_FILE = RUNTIME / "state.json"
CORE_LOG = RUNTIME / "core.log"
RESULT_FILE = RUNTIME / "speedtest_results.json"
SITE_TAGS_FILE = RUNTIME / "site_tags.json"
BEST_FILE = RUNTIME / "best.json"
NODES_FILE = ROOT / "output" / "nodes.txt"
CLASH_FILE = ROOT / "output" / "clash.yaml"
ALIVE_FILE = ROOT / "output" / "alive_nodes.json"
URI_CACHE = RUNTIME / "uri_proxies.json"
CUSTOM_FILE = RUNTIME / "custom_routes.json"
DEAD_FILE = RUNTIME / "dead_nodes.json"
BAN_FILE = RUNTIME / "ban_nodes.json"     # 硬封禁: 从节点池物理移除 (与失效表"排末尾可复活"不同)
G_HISTORY_FILE = RUNTIME / "g_history.json"   # 每节点近 N 轮 Google 可达性 (抖动判定)

# 测速断点缓存: 一轮延迟测速被取消时, 已测过的节点结果先存这里 (带 result_id)。
# 正式结果落盘后即删除。用途: 用户中途关掉程序, 下次测速自动从已测进度继续。
PARTIAL_FILE = RUNTIME / "speedtest_partial.json"
REPORT_FILE = ROOT / "output" / "report.json"
# 核心鉴权密钥的旁路副本: state.json 万一损坏 (解析失败), 密钥还能从这里恢复。
# 少了它, 状态文件一坏 → 密钥丢失 → 核心 API 401 → 再也连不上。
SECRET_FILE = RUNTIME / "secret.txt"

MIXED_PORT = 7890          # 给本机程序用的代理端口 (HTTP+SOCKS)
CONTROLLER_PORT = 9090     # mihomo 控制 API
SPEEDTEST_PORT = 7891      # 固定走 SPEEDTEST 组的测速端口
CORE_VERSION = "v1.19.35"
CORE_MIRRORS = [
    "https://ghproxy.net/https://github.com",
    "https://gh-proxy.com/https://github.com",
    "https://github.com",
]
GOOGLE_TEST_URL = "https://www.google.com/generate_204"
GITHUB_TEST_URL = "https://api.github.com/rate_limit"

# 全局互斥锁: 手动测速、定时测速、启动流程会并发地改同一份 config.yaml /
# BEST 组 / state.json —— 不加锁会互相覆盖, 甚至测出"对方节点的速度"。
# 所有会碰核心 / 配置 / 状态的入口都必须持有它。
CORE_LOCK = threading.RLock()
# 站点标签: G=Google, H=GitHub
TEST_SITES = {"G": GOOGLE_TEST_URL, "H": GITHUB_TEST_URL}
SPEED_TEST_URL = "https://dl.google.com/go/go1.23.0.windows-amd64.zip"


_log_sink = None


def set_log_sink(fn) -> None:
    """把本模块的日志转给 GUI (GUI 启动时调用)。传 None 恢复打印到控制台。"""
    global _log_sink
    _log_sink = fn


def log(msg: str) -> None:
    """统一日志出口: 有 GUI 回调就交给 GUI, 否则打印到控制台。"""
    if _log_sink is not None:
        try:
            _log_sink(msg)
            return
        except Exception:
            pass
    print(f"[{time.strftime('%H:%M:%S')}] {msg}", flush=True)


def as_delay(v) -> int | None:
    """把延迟值归一成 int (毫秒), 非法值一律 None。

    为什么需要它: 旧版本测速代码把 (name, tag, delay) 三元组整个塞进了
    delay_G / delay_H, 于是结果文件里出现
        "delay_G": ["DE德国 01", "G", null]
    这种脏数据。连锁后果:
      * ok_g / ok_h 统计: 非空 list 一律算"通" → 3375 个节点全算通
      * min() 拿 list 参与比较 → 排序失效
      * GUI 里 `dg, dh = st.get("best_delay_G"), st.get("best_delay_H")`
        按两个变量解包 → ValueError: too many values to unpack

    这里做一次性清洗: list/tuple 取最后一项, 再尝试转 int;
    转不了或非正数 → None (表示"没测出来")。
    """
    if v is None or isinstance(v, bool):
        return None
    if isinstance(v, (list, tuple)):
        v = v[-1] if v else None
    if v is None:
        return None
    try:
        n = int(v)
    except (TypeError, ValueError):
        return None
    return n if n > 0 else None


# ---------------------------------------------------------------- 状态
_secret_cache: str | None = None
# 状态读-改-写用的独立锁。
# 为什么不复用 CORE_LOCK: 测速全程持有 CORE_LOCK (可能几分钟), 而写状态
# (比如定时任务记时间戳) 不能被它堵住 —— 否则界面上的"手动选线路"要等
# 测速结束才能生效。状态锁只保护 state.json 本身, 粒度小、持有时间短。
_STATE_LOCK = threading.RLock()
# 最近一次成功读到的状态 (state.json 损坏时用来兜底, 至少别把 secret 弄丢)
_state_backup: dict = {}


def _write_json(path: Path, obj) -> None:
    """原子写 JSON: 先写临时文件再 os.replace。

    非原子写会留下半截文件 —— state.json 一旦损坏, 里面的 secret 就丢了,
    mihomo 的 API 鉴权随之失效 (401), 核心从此再也连不上。

    两个 Windows 上的坑 (实测踩过):
      * 临时文件名必须是**每个写者独有**的 (带 pid/线程号): 否则两个线程同时
        写同一路径会共用同一个 .tmp 文件, 内容互相踩 → 写出来的 JSON 是坏的;
      * 读者刚打开 state.json 时, 写者的 os.replace 会抛
        PermissionError(WinError 5, 拒绝访问) —— Windows 上文件只要被打开
        (不带 FILE_SHARE_DELETE) 就不能被替换。读者(界面刷新/快照)几毫秒就关,
        所以这里短暂重试; 最后仍失败才抛。
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f"{path.name}.{os.getpid()}.{threading.get_ident()}.tmp")
    tmp.write_text(json.dumps(obj, ensure_ascii=False, indent=2), encoding="utf-8")
    last: Exception | None = None
    for i in range(12):
        try:
            os.replace(str(tmp), str(path))
            return
        except PermissionError as e:
            last = e
            time.sleep(0.01 * (i + 1))       # 让读者先把文件关掉
    try:
        tmp.unlink()
    except OSError:
        pass
    raise last if last is not None else OSError("os.replace 失败")


def load_state() -> dict:
    """读运行时状态 (合并语义由 save_state 负责)。

    这里持 `_STATE_LOCK` (RLock, save_state 内部也会调本函数, 可重入):
    与写者的读-改-写互斥, 避免 Windows 上"写者 os.replace / 读者正读"撞车
    (见 _write_json 的说明)。
    """
    with _STATE_LOCK:
        return _load_state_locked()


def _load_state_locked() -> dict:
    RUNTIME.mkdir(parents=True, exist_ok=True)
    if STATE_FILE.exists():
        try:
            d = json.loads(STATE_FILE.read_text(encoding="utf-8"))
            if isinstance(d, dict):
                _state_backup.clear()
                _state_backup.update(d)
                return _migrate_state(d)
            return {}
        except Exception as e:
            # state.json 损坏时**先备份再兜底**: 直接返回 {} 会让下一次
            # save_state 把整个状态 (含核心鉴权 secret) 覆盖成空,
            # 核心从此一直 401。备份文件留给人工排查。
            log(f"!! state.json 解析失败 ({type(e).__name__}), 已备份并使用上一次可用状态")
            try:
                bak = STATE_FILE.with_name(f"state.corrupt-{time.strftime('%Y%m%d-%H%M%S')}.json")
                STATE_FILE.replace(bak)
            except Exception:
                pass
            if _state_backup:
                return dict(_state_backup)
    return {}


def _read_state_raw() -> dict:
    """读 state.json 原始内容 (不做迁移), 供迁移逻辑比对"改了什么"。"""
    if not STATE_FILE.exists():
        return {}
    try:
        d = json.loads(STATE_FILE.read_text(encoding="utf-8"))
    except Exception:
        return {}
    return d if isinstance(d, dict) else {}


def _migrate_state(st: dict) -> dict:
    """把旧版本 state.json 的遗留字段迁移到新语义 (幂等, 纯内存操作)。

    - ok_count: 老版本的冗余计数 (与 ok_g / ok_h / ok_both 重复)。新代码
      根本不写它, 但旧文件里还留着 → 删掉, 免得脚本/界面读到两个互相矛盾
      的计数 (实测旧文件里是 13, 新版统计是 47/52/46)。
    - manual: 老版本在没有 route 字段时也会写 manual=true (那时它指的是
      "best 是手动定的")。新版本 manual 的含义是"用户手动选的线路记在 route 里",
      没有 route 就谈不上手动 → 清成 False, 否则启动流程会误以为要保留手动线路。
    """
    if "ok_count" in st:
        st.pop("ok_count", None)
    if st.get("manual") and not st.get("route"):
        st["manual"] = False
    return st


def migrate_state() -> dict:
    """持久化一次状态迁移 (启动时调用一次)。返回迁移后的状态。

    只在磁盘内容真的需要改时才写文件 —— 避免每次启动都无意义地改写
    state.json (改写会触发文件时间戳变化, 干扰其它进程的监控)。
    """
    with _STATE_LOCK:
        raw = _read_state_raw()
        new = _migrate_state(dict(raw))
        if new != raw:
            RUNTIME.mkdir(parents=True, exist_ok=True)
            _write_json(STATE_FILE, new)
            removed = sorted(set(raw) - set(new))
            changed = sorted(k for k in set(raw) & set(new) if raw[k] != new[k])
            log(f"状态文件已迁移: 移除 {removed or '无'}  修正 {changed or '无'}")
        _state_backup.clear()
        _state_backup.update(new)
        sec = new.get("secret")
        global _secret_cache
        _secret_cache = sec if isinstance(sec, str) and sec else None
        _write_secret_sidecar(_secret_cache)
        return new


def save_state(state: dict) -> None:
    """保存运行时状态。

    **合并语义**: 以磁盘上的内容为基础, 再盖上调用方传的字段。

    原因: 调用方经常只传自己关心的几个字段 (如 {"best": ...}), 直接覆盖会把
    核心鉴权用的 secret 抹掉 → mihomo API 401 → 核心永远连不上。
    同样, 手动测速与定时测速各写一份 state 快照时, 后写的会把先写的字段
    (如 auto_last_fetch_day / auto_last_test) 一起抹掉 —— 合并可避免这种丢失更新。
    """
    global _secret_cache
    # 读-改-写全程持锁: 否则两个线程各拿一份旧快照再写回, 后写的会把
    # 先写的字段 (best / mounted_best_at / auto_last_test) 一起抹掉。
    with _STATE_LOCK:
        st = load_state()
        st.update(state)
        RUNTIME.mkdir(parents=True, exist_ok=True)
        _write_json(STATE_FILE, st)
    _state_backup.clear()
    _state_backup.update(st)
    sec = st.get("secret")
    _secret_cache = sec if isinstance(sec, str) and sec else None
    _write_secret_sidecar(_secret_cache)


def update_state(**fields) -> dict:
    """原子地更新 state 的若干字段 (读-改-写全程持锁), 返回合并后的状态。

    用它替代 "load_state() → 改几个键 → save_state(整个快照)" 的写法:
    后者会把调用方**读到那一刻**的旧快照一起写回去, 覆盖掉别人刚写的字段。
    """
    with _STATE_LOCK:
        st = load_state()
        st.update(fields)
        RUNTIME.mkdir(parents=True, exist_ok=True)
        _write_json(STATE_FILE, st)
    _state_backup.clear()
    _state_backup.update(st)
    sec = st.get("secret")
    global _secret_cache
    _secret_cache = sec if isinstance(sec, str) and sec else None
    _write_secret_sidecar(_secret_cache)
    return st


def _write_secret_sidecar(secret: str | None) -> None:
    """把密钥同步到 runtime/secret.txt (state.json 损坏时的救命副本)。"""
    if not secret:
        return
    try:
        SECRET_FILE.parent.mkdir(parents=True, exist_ok=True)
        if SECRET_FILE.exists() and SECRET_FILE.read_text(encoding="utf-8").strip() == secret:
            return
        tmp = SECRET_FILE.with_name(SECRET_FILE.name + ".tmp")
        tmp.write_text(secret, encoding="utf-8")
        os.replace(str(tmp), str(SECRET_FILE))
    except Exception:
        pass


def get_secret(state: dict | None = None) -> str:
    """取核心 API 的鉴权密钥 (没有就生成一个并落盘)。"""
    global _secret_cache
    if state is None:
        state = load_state()
    sec = state.get("secret")
    if not sec and SECRET_FILE.exists():
        # state.json 损坏/被清空时, 从旁路文件恢复 —— 换密钥会导致核心 401。
        try:
            sec = SECRET_FILE.read_text(encoding="utf-8").strip()
        except Exception:
            sec = None
    if not sec:
        import secrets
        sec = secrets.token_hex(12)
        state["secret"] = sec
        save_state(state)
    _secret_cache = sec
    try:
        SECRET_FILE.parent.mkdir(parents=True, exist_ok=True)
        if not SECRET_FILE.exists() or SECRET_FILE.read_text(encoding="utf-8").strip() != sec:
            SECRET_FILE.write_text(sec, encoding="utf-8")
    except Exception:
        pass
    return sec


# ---------------------------------------------------------------- 线路真源
# state.json 里两个字段含义不同, **不能混用**:
#   best  = 最新一轮测速选出的最优线路 (真源: "当前应该用哪条")
#   route = 实际生效的线路 (可能与 best 不同 —— 用户手动换过, 或测速后没挂上)
# 把两者混成一个字段的后果: 手动选线会把"最优"覆盖掉, 之后测速选不出
# 新的最优; 反过来测速写 state 时会把用户刚选好的线路冲掉。
def current_best(state: dict | None = None) -> str:
    """当前应使用的线路名: 实际生效线路 → 最新测速最优。"""
    st = state if state is not None else load_state()
    return str(st.get("route") or st.get("best") or "")


def set_route_state(name: str, manual: bool = False) -> None:
    """记录实际生效的线路 (state["route"]) 与来源。"""
    update_state(route=name, manual=bool(manual),
                 route_at=time.strftime("%Y-%m-%d %H:%M:%S"))


def mark_mounted(result_at: str, name: str, result_id: str = "",
                 manual: bool = False) -> None:
    """标记"这一轮测速结果已经挂载过了"。

    result_at = 测速结果文件里的 updated_at 字段。启动时靠它判断:
    最新一轮测速是不是**已经**挂过了 —— 挂过了就不重复动用户的线路,
    没挂过 (换了新一轮测速结果) 就用新的顶替旧的。

    result_id = 该轮结果的唯一标识 (推荐用时间戳字符串 float, 见
    proxy_test.result_id())。只用 updated_at (秒级字符串) 判断不够:
    同一秒内跑完两轮测速时, 两轮的 updated_at 完全一样 → 第二轮会被
    误判成"已经挂载过", 新结果就顶不掉旧的。

    manual=False 是默认: 自动挂载 = 不是用户手动选的。只有恢复用户手动
    线路时才传 manual=True, 否则下次启动又会被最新最优顶掉。
    """
    fields = {
        "mounted_best_at": str(result_at or ""),
        "mounted_result_id": str(result_id or ""),
        "route": name,
        "route_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        # 自动挂载 = 不是用户手动选的 —— 手动标记必须清掉, 否则下次启动
        # 会以为"用户手动选过线路"而把新结果顶掉。
        "manual": bool(manual),
    }
    update_state(**fields)


def api_base() -> str:
    return f"http://127.0.0.1:{CONTROLLER_PORT}"


def _no_proxy() -> dict:
    # 本地 API 请求必须绕过系统代理 (开启系统代理后 urllib 可能自动读取注册表)
    return {"http": None, "https": None}


def _auth_header() -> dict:
    global _secret_cache
    if not _secret_cache:
        _secret_cache = get_secret()
    return {"Authorization": f"Bearer {_secret_cache}"}


def api_get(path: str, timeout: float = 5) -> requests.Response:
    r = requests.get(api_base() + path, headers=_auth_header(), timeout=timeout, proxies=_no_proxy())
    if r.status_code == 401:
        # secret 与 state.json 不同步时重读一次再试, 否则核心永远连不上
        global _secret_cache
        _secret_cache = None
        st = load_state()
        if st.get("secret"):
            r = requests.get(api_base() + path, headers={"Authorization": f"Bearer {st['secret']}"},
                             timeout=timeout, proxies=_no_proxy())
    return r


def api_put(path: str, payload: dict, timeout: float = 5) -> requests.Response:
    r = requests.put(api_base() + path, headers=_auth_header(), json=payload,
                     timeout=timeout, proxies=_no_proxy())
    if r.status_code == 401:
        global _secret_cache
        _secret_cache = None
        st = load_state()
        if st.get("secret"):
            r = requests.put(api_base() + path, headers={"Authorization": f"Bearer {st['secret']}"},
                             json=payload, timeout=timeout, proxies=_no_proxy())
    return r


def traffic_snapshot() -> dict | None:
    """读 mihomo /traffic 的**一次采样**: 当前上行/下行速度 (bytes/s)。

    /traffic 是长连接流式接口, 流着读会占死一个连接 —— 这里只取第一行就断开,
    语义是"此刻瞬时速率", 由调用方 (GUI 轮询) 自己算累计/均值。
    核心没在跑 / API 不可达 → None (调用方显示 --)。
    """
    try:
        with requests.get(api_base() + "/traffic", headers=_auth_header(),
                          timeout=3, proxies=_no_proxy(), stream=True) as r:
            if r.status_code != 200:
                return None
            line = r.raw.readline() if hasattr(r, "raw") else next(r.iter_lines(), None)
            if isinstance(line, bytes):
                line = line.decode("utf-8", "replace")
            import json as _json
            d = _json.loads(line)
            return {"up": int(d.get("up", 0)), "down": int(d.get("down", 0))}
    except Exception:
        return None


# ---------------------------------------------------------------- 核心
def core_available() -> bool:
    return CORE_EXE.exists()


def ensure_core() -> bool:
    """确保 mihomo 存在 (Windows/Linux); 缺失时从镜像下载。"""
    if core_available():
        return True
    RUNTIME.mkdir(parents=True, exist_ok=True)
    CORE_EXE.parent.mkdir(parents=True, exist_ok=True)
    if _IS_WIN:
        asset = f"mihomo-windows-amd64-{CORE_VERSION}.zip"
    else:
        asset = f"mihomo-linux-amd64-{CORE_VERSION}.gz"
    import gzip as _gzip
    for base in CORE_MIRRORS:
        url = f"{base}/MetaCubeX/mihomo/releases/download/{CORE_VERSION}/{asset}"
        try:
            log(f"下载代理核心: {url}")
            r = requests.get(url, headers={"User-Agent": "Mozilla/5.0"}, timeout=180)
            if r.status_code != 200:
                log(f"  HTTP {r.status_code}, 跳过")
                continue
            if asset.endswith(".zip"):
                if r.content[:2] != b"PK":
                    continue
                with zipfile.ZipFile(BytesIO(r.content)) as z:
                    exe = next((n for n in z.namelist() if n.lower().endswith(".exe")), None)
                    if not exe:
                        continue
                    payload = z.read(exe)
            else:
                if r.content[:2] != b"\x1f\x8b":
                    continue
                payload = _gzip.decompress(r.content)
            # 原子落盘: 直接写会让 core_available() 把半截文件当成有效核心
            tmp = CORE_EXE.with_name(CORE_EXE.name + ".tmp")
            tmp.write_bytes(payload)
            os.replace(str(tmp), str(CORE_EXE))
            if not _IS_WIN:
                CORE_EXE.chmod(0o755)
            log(f"核心已就绪: {CORE_EXE}")
            return True
        except Exception as e:
            log(f"  失败: {type(e).__name__}: {e}")
    log("!! 核心下载失败, 请手动下载 mihomo 放到 core/ 目录")
    return False


# ---------------------------------------------------------------- 节点
def _proxy_key(p: dict) -> tuple:
    cred = p.get("uuid") or p.get("password") or p.get("private-key") or p.get("auth-str") or ""
    try:
        port = int(p.get("port") or 0)
    except (TypeError, ValueError):
        port = 0
    # 身份键必须把 SNI / 插件 / 用户名算进去:
    # 同一台机场的多个节点常常 server+port 完全相同, 只靠这四项会被当成
    # 同一条 → 去重时被丢掉, 失效表里也会互相连坐 (一个挂掉整组拉黑)。
    extra = str(p.get("servername") or p.get("sni") or "")
    plugin = str(p.get("plugin") or "")
    user = str(p.get("username") or "")
    return (str(p.get("type")), str(p.get("server", "")).lower(), port, str(cred),
            extra, plugin, user)


def load_custom_routes() -> list[dict]:
    """读取用户自己添加的线路 (URI 列表), 转换为 Clash 节点。"""
    if not CUSTOM_FILE.exists():
        return []
    try:
        items = json.loads(CUSTOM_FILE.read_text(encoding="utf-8"))
    except Exception:
        return []
    from uri_to_clash import uri_to_proxy
    out: list[dict] = []
    for i, item in enumerate(items if isinstance(items, list) else []):
        if isinstance(item, dict) and item.get("server") and item.get("type"):
            p = dict(item)
        else:
            p = uri_to_proxy(str(item))
        if not p:
            continue
        p["name"] = f"自定义·{p.get('name') or i}"
        out.append(p)
    return out


def add_custom_routes(text: str) -> tuple[int, int]:
    """添加自定义线路: 每行一个 URI, 或订阅 URL (http/https)。

    返回 (新增节点数, 失败行数)。订阅内容会自动 base64 解码并提取 URI。
    """
    import base64 as _b64

    from fetch_nodes import URI_RE, extract_uris
    from uri_to_clash import uri_to_proxy

    RUNTIME.mkdir(parents=True, exist_ok=True)
    items: list = []
    if CUSTOM_FILE.exists():
        try:
            items = json.loads(CUSTOM_FILE.read_text(encoding="utf-8"))
            if not isinstance(items, list):
                items = []
        except Exception:
            items = []
    # CUSTOM_FILE 允许存 dict (load_custom_routes 支持), 直接 set() 会 TypeError
    existing = {it if isinstance(it, str) else json.dumps(it, ensure_ascii=False, sort_keys=True)
                for it in items}
    added, failed = 0, 0

    def _add_uri(u: str) -> None:
        nonlocal added, failed
        u = u.strip()
        if not u:
            return
        p = uri_to_proxy(u)
        if not p:
            failed += 1
            return
        if u in existing:
            return
        existing.add(u)
        items.append(u)
        added += 1

    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        if line.lower().startswith(("http://", "https://")):
            # 订阅地址: 先直连, 失败再走本地代理
            content = None
            for proxies in ({}, {"http": f"http://127.0.0.1:{MIXED_PORT}",
                                 "https": f"http://127.0.0.1:{MIXED_PORT}"}):
                try:
                    r = requests.get(line, headers={"User-Agent": "Mozilla/5.0"}, timeout=20,
                                     proxies=proxies)
                    if r.status_code == 200:
                        content = r.content
                        break
                except Exception:
                    continue
            if not content:
                failed += 1
                continue
            txt = content.decode("utf-8", errors="replace")
            uris = extract_uris(txt)
            if not uris:
                try:
                    dec = _b64.b64decode("".join(txt.split()) + "===").decode("utf-8", "replace")
                    uris = URI_RE.findall(dec)
                except Exception:
                    uris = []
            if not uris:
                failed += 1
            for u in uris:
                _add_uri(u)
        elif "://" in line:
            _add_uri(line)
        else:
            failed += 1

    CUSTOM_FILE.write_text(json.dumps(items, ensure_ascii=False, indent=2), encoding="utf-8")
    return added, failed


# 失效判定: 连续失败多少次才真正拉黑 (避免偶发超时误杀好节点)
# 第一次失败只记为"暂时无效", 节点仍保留、仍可重测; 第二次还失败才剔除 (一共两次机会)
DEAD_THRESHOLD = 2
# 失效记录保留时长 (小时); 超过就自动遗忘, 给节点重新证明自己的机会
DEAD_TTL_HOURS = 7 * 24


def _dead_entry(v) -> dict | None:
    """兼容旧格式: 旧版直接存时间戳 float, 新版存 {fails, last_fail, first_fail}。"""
    if isinstance(v, dict):
        return v
    if isinstance(v, (int, float)):
        return {"fails": DEAD_THRESHOLD, "last_fail": float(v), "first_fail": float(v)}
    return None


def load_dead() -> dict:
    """读取失效表: {节点身份: {fails: 连续失败次数, last_fail, first_fail}}。"""
    if not DEAD_FILE.exists():
        return {}
    try:
        d = json.loads(DEAD_FILE.read_text(encoding="utf-8"))
        return d if isinstance(d, dict) else {}
    except Exception:
        return {}


def save_dead(dead: dict) -> None:
    RUNTIME.mkdir(parents=True, exist_ok=True)
    _write_json(DEAD_FILE, dead)


def record_results(results: list[dict]) -> dict:
    """处理一轮测速结果 (按节点身份), 更新失效表。

    - 测通的节点: 立刻从失效表移除 (恢复可用)
    - 测不通的节点: 累计连续失败次数; 只有达到 DEAD_THRESHOLD 次才标记失效
    - 超过 DEAD_TTL_HOURS 没再失败的旧记录自动遗忘
    - **整轮全军覆没时不动失效表**: 本机断网 / DNS 被劫持等会让所有节点
      同时测不通, 此时若照常累计失败, 一次网络抖动就会把所有节点拉黑。
    """
    dead = load_dead()
    now = time.time()
    recovered = 0
    newly_dead = 0
    newly_banned = 0
    ok_count = sum(1 for r in results if r.get("ok"))
    if results and ok_count == 0:
        # 一个都测不通 —— 判定为本机网络问题, 保留原失效表
        return {"recovered": 0, "newly_dead": 0, "newly_banned": 0,
                "total": len(dead), "skipped": True}
    # 旧格式失效记录迁移: 旧身份键只有 4 段 (协议|服务器|端口|凭据), 新身份键
    # 有 7 段。旧记录不迁移的话, 之前拉黑的节点会被集体"复活"。
    #
    # 难点: 同一台机场的多个节点前四项经常完全相同 → 一个旧键可能对应多个节点,
    # 失败记录归属不明。处理原则:
    #   - 本轮该组**全部测通** → 旧记录作废 (节点都活了, 黑名单没意义)
    #   - 组内有人失败 → 把旧记录迁移给其中一个失败节点的新键, 旧键删除。
    #     这样失败的节点保住黑名单, 而测通的兄弟节点不会被牵连 (否则它会被
    #     永远压在候选池末尾, 再也拿不到自动选路的机会)。
    by_legacy: dict[str, list[dict]] = {}
    for r in results:
        ident = r.get("id") or ""
        if not ident:
            continue
        by_legacy.setdefault(legacy_from_identity(ident), []).append(r)
    for lk, rs in by_legacy.items():
        if lk not in dead:
            continue
        tested_rs = [r for r in rs if r.get("tested") is not False]
        if not tested_rs:
            continue
        failed_rs = [r for r in tested_rs if not r.get("ok")]
        if not failed_rs:
            dead.pop(lk, None)
            continue
        target = failed_rs[0].get("id") or ""
        if target and target != lk:
            if target not in dead:
                dead[target] = dead.pop(lk)
            else:
                dead.pop(lk, None)
    for r in results:
        ident = r.get("id") or ""
        if not ident:
            continue
        # **没测到的节点不算失败** —— 取消测速时未测节点会被这里误判成失效,
        # 连着取消两次就能把整个节点池拉黑。tested=False 一律跳过。
        if r.get("tested") is False:
            continue
        if r.get("ok"):
            # 测通即恢复: 新旧两种身份都要清 —— 旧键可能还挂在失效表里
            # (迁移不了一对多的老记录), 不清的话节点复活了仍被当坏节点丢弃。
            lk = legacy_from_identity(ident)
            if ident in dead:
                dead.pop(ident, None)
                recovered += 1
            # 旧键只在"本轮该组没人失败"时才清 —— 组里还有人失败, 旧键还得
            # 继续兜住那些坏节点。
            if lk in dead and not any(
                    x.get("id") and legacy_from_identity(x["id"]) == lk
                    and x.get("tested") is not False and not x.get("ok")
                    for x in by_legacy.get(lk, [])):
                dead.pop(lk, None)
                recovered += 1
            continue
        e = _dead_entry(dead.get(ident)) or {"fails": 0, "first_fail": now, "last_fail": now}
        prev_fails = int(e.get("fails", 0))   # 必须在 +1 **之前**取: e 与表中对象同引用,
        e["fails"] = prev_fails + 1           # 事后再取 prev 只会拿到刚写的新值, 事件永不触发
        e["last_fail"] = now
        e.setdefault("first_fail", now)
        if e["fails"] >= DEAD_THRESHOLD and prev_fails < DEAD_THRESHOLD:
            newly_dead += 1
            # 已经给过两次机会 (DEAD_THRESHOLD): 永久移出节点池, 不再给第三次
            if ban_node(ident, reason=f"连续 {int(e['fails'])} 次测速连不上"):
                newly_banned += 1
        dead[ident] = e
    # 清理过期记录: 以 **首次失败时间** 为准, 而不是 last_fail ——
    # 用 last_fail 的话每次失败都会刷新时间戳, 黑名单永远不会过期。
    dead = {k: v for k, v in dead.items()
            if now - float((_dead_entry(v) or {}).get("first_fail", 0)) < DEAD_TTL_HOURS * 3600}
    save_dead(dead)
    return {"recovered": recovered, "newly_dead": newly_dead,
            "newly_banned": newly_banned, "total": len(dead)}


G_WINDOW = 5        # 抖动回溯窗口 (轮)
G_FLIPS = 3         # 窗口内绿↔红翻转达到此次数 → 判抖动
G_MIN_LEN = 4       # 至少积累这么多轮才判定 (防早期误伤)

_GH_CACHE: tuple = (None, None)   # (stat指纹, 历史表) —— 排序键逐行查, 必须有缓存


def load_g_history() -> dict:
    """节点身份 → {"recent": [近 N 轮 Google 是否可达], ...}; 带文件指纹缓存。"""
    global _GH_CACHE
    try:
        st = G_HISTORY_FILE.stat()
        key = (str(G_HISTORY_FILE), st.st_mtime_ns, st.st_size)
    except Exception:
        return {}
    if _GH_CACHE[0] == key:
        return _GH_CACHE[1]
    try:
        h = json.loads(G_HISTORY_FILE.read_text(encoding="utf-8"))
        if not isinstance(h, dict):
            h = {}
    except Exception:
        h = {}
    _GH_CACHE = (key, h)
    return h


def save_g_history(h: dict) -> None:
    global _GH_CACHE
    try:
        _write_json(G_HISTORY_FILE, h)
    except Exception as e:
        log(f"写入 {G_HISTORY_FILE.name} 失败: {type(e).__name__}: {e}")
        return
    try:
        st = G_HISTORY_FILE.stat()
        _GH_CACHE = ((str(G_HISTORY_FILE), st.st_mtime_ns, st.st_size), h)
    except Exception:
        pass


def record_g_history(results: list[dict]) -> int:
    """每轮测速后追加各节点 Google 可达性 (按身份)。返回当前被判抖动的节点数。

    未测的节点 (tested=False, 如取消) 不记 —— 否则取消两轮就会造出假抖动。
    """
    hist = load_g_history()
    for r in results or []:
        ident = str(r.get("id") or "")
        if not ident or r.get("tested") is False:
            continue
        ok_g = "G" in (r.get("tags") or [])
        e = hist.setdefault(ident, {})
        e["recent"] = (list(e.get("recent") or []) + [bool(ok_g)])[-G_WINDOW:]
        e["updated_at"] = time.time()
    save_g_history(hist)
    return sum(1 for ident in hist if is_flapping(ident))


def is_flapping(ident: str) -> bool:
    """抖动判定: 近 G_WINDOW 轮里绿↔红翻转 ≥G_FLIPS 次且成功率 <80%。

    「经常一块绿一块红」的节点从不触发连续失败, 失效表管不到它, 但线路会一直晃;
    这里把它标出来 —— 选线排序自动降到末尾 (见 proxy_test.result_rank_key),
    列表显示「[抖]」。稳定全绿/连续全败都不算 (后者归失效表)。
    """
    e = load_g_history().get(str(ident))
    seq = list((e or {}).get("recent") or [])
    if len(seq) < G_MIN_LEN:
        return False
    flips = sum(1 for a, b in zip(seq, seq[1:]) if a != b)
    succ = sum(1 for x in seq if x)
    return flips >= G_FLIPS and succ * 5 < len(seq) * 4


# ---------------------------------------------------------------- 硬封禁 (给两次机会→删除)
_BAN_CACHE: tuple = (None, {})


def load_bans() -> dict:
    """被封禁的节点身份 → {"reason","banned_at"}; 带文件指纹缓存。"""
    global _BAN_CACHE
    try:
        st = BAN_FILE.stat()
        key = (str(BAN_FILE), st.st_mtime_ns, st.st_size)
    except Exception:
        return {}
    if _BAN_CACHE[0] == key:
        return _BAN_CACHE[1]
    try:
        d = json.loads(BAN_FILE.read_text(encoding="utf-8"))
        bans = dict((d.get("nodes") or {})) if isinstance(d, dict) else {}
    except Exception:
        bans = {}
    _BAN_CACHE = (key, bans)
    return bans


def save_bans(bans: dict) -> None:
    global _BAN_CACHE
    try:
        _write_json(BAN_FILE, {"version": 1, "nodes": bans})
    except Exception as e:
        log(f"写入 {BAN_FILE.name} 失败: {e}")
        return
    try:
        st = BAN_FILE.stat()
        _BAN_CACHE = ((str(BAN_FILE), st.st_mtime_ns, st.st_size), bans)
    except Exception:
        pass


def is_banned(ident: str) -> bool:
    return str(ident) in load_bans()


def ban_node(ident: str, reason: str = "反复连不上") -> bool:
    """把节点永久移出节点池 (所有来源统一在 load_proxies 里过滤)。

    与失效表的区别: 失效=排末尾+7 天自动复活+测通即回; 封禁=**删除**, 只有
    人工 `windoworld-cli node ban undo` 能恢复。用户拍板: "给两次机会,
    下次还这样就把它删掉" —— 两次 = record_results 的 DEAD_THRESHOLD。
    """
    ident = str(ident)
    bans = load_bans()
    if ident in bans:
        return False
    bans[ident] = {"reason": reason, "banned_at": time.strftime("%Y-%m-%d %H:%M:%S")}
    save_bans(bans)
    log(f"⛔ 已把节点移出节点池 ({reason}): {ident}")
    return True


def unban_node(ident: str) -> bool:
    """恢复一个被封禁的节点 (回到节点池, 下一轮测速起参与)。"""
    bans = load_bans()
    if str(ident) not in bans:
        return False
    bans.pop(str(ident), None)
    save_bans(bans)
    log(f"✓ 已恢复节点: {ident}")
    return True


def mark_dead(identities: list[str], ttl_hours: int = DEAD_TTL_HOURS) -> int:
    """兼容旧接口: 直接标记失效 (会按连续失败阈值处理)。"""
    results = [{"id": k, "ok": False} for k in identities if k]
    return record_results(results)["newly_dead"]


def is_dead(ident: str) -> bool:
    dead = load_dead()
    # 新旧两种身份都认 —— 失效表里可能还挂着旧格式的 4 段键
    for k in (ident, legacy_from_identity(ident)):
        e = _dead_entry(dead.get(k))
        if e and int(e.get("fails", 0)) >= DEAD_THRESHOLD:
            return True
    return False


def prune_dead(proxies: list[dict]) -> tuple[list[dict], int]:
    """剔除已确认失效的节点, 返回 (剩余节点, 剔除数)。

    失效表按节点身份 (协议+服务器+端口+凭据) 记录, 不按名称 —— 名称会随抓取批次
    变化 (如 [uriN] 后缀), 按名称记会误删或漏删。
    只有连续失败达到阈值的节点才会被剔除, 好节点始终保留。
    """
    dead = load_dead()
    if not dead:
        return proxies, 0
    # 只取达到失败阈值的身份, 一次算出集合, 避免逐个读文件
    dead_ids = {k for k, v in dead.items()
                if (_dead_entry(v) or {}).get("fails", 0) >= DEAD_THRESHOLD}
    if not dead_ids:
        return proxies, 0
    keep = []
    for p in proxies:
        if identity_variants(p) & dead_ids:
            continue
        keep.append(p)
    return keep, len(proxies) - len(keep)


def proxy_identity(p: dict) -> str:
    """节点的稳定身份标识 (跨抓取批次不变)。"""
    # _proxy_key 的字段数会随需求增长 (SNI / plugin / 用户名 加进来后是 7 个),
    # 这里**不能**写死成 4 个变量解包 —— 否则每次给 _proxy_key 加字段, 所有
    # 调用 proxy_identity 的地方都会炸 "too many values to unpack",
    # 表现就是"加载节点失败 / 测速异常", 但根因藏在几行之外。
    # 身份必须包含全部关键字段: 同一台机场的多个节点常常 server+port+凭据
    # 完全相同, 只看前四项会让它们互相连坐 (一条挂了整组被拉黑)。
    return "|".join(str(x) for x in _proxy_key(p))


def legacy_identity(p: dict) -> str:
    """旧版身份标识 (仅协议+服务器+端口+凭据 四项)。

    历史版本的身份键只有这四项, 失效表 dead_nodes.json 里 4609 条老记录全是这个
    格式。换成新身份键 (加 SNI/plugin/用户名) 之后, 老记录会全部"对不上号" →
    节点被集体复活, 之前辛苦拉黑的 70 个坏节点会重新混进候选池。
    所以: 查失效表时新旧两种身份都认, 写入时统一迁移到新格式。
    """
    t, server, port, cred, _extra, _plugin, _user = _proxy_key(p)
    return f"{t}|{server}|{port}|{cred}"


def identity_variants(p: dict) -> set[str]:
    """节点的所有可用身份标识 (新格式 + 旧格式), 查失效表时都要认。"""
    return {proxy_identity(p), legacy_identity(p)}


def legacy_from_identity(ident: str) -> str:
    """从新格式身份反推旧格式身份 (旧格式 = 新格式的前 4 段)。

    新身份是 "|".join(_proxy_key(p)), 而 _proxy_key 的前四项 (协议/服务器/端口/凭据)
    恰好就是旧版身份的全部内容 —— 所以两种格式可以互相推导, 不需要额外维护映射表。
    """
    parts = ident.split("|")
    if len(parts) >= 4:
        return "|".join(parts[:4])
    return ident
def run_fetch(timeout: int = 600) -> tuple[bool, str]:
    """调用 fetch_nodes.py 抓取最新节点 (自动任务用), 返回 (成功, 摘要)。"""
    import subprocess as _sp
    script = ROOT / "fetch_nodes.py"
    if not script.exists():
        return False, "fetch_nodes.py 不存在"
    try:
        r = _sp.run([sys.executable, str(script), "--days", "5", "--max-articles", "2"],
                    cwd=str(ROOT), capture_output=True, text=True, encoding="utf-8",
                    errors="replace", timeout=timeout,
                    creationflags=getattr(_sp, "CREATE_NO_WINDOW", 0))
        tail = (r.stdout or "").strip().splitlines()[-3:]
        return r.returncode == 0, "\n".join(tail)
    except Exception as e:
        return False, f"{type(e).__name__}: {e}"


def data_age_hours() -> float | None:
    """output 数据距现在多少小时 (None = 没有数据)。"""
    try:
        rep = json.loads(REPORT_FILE.read_text(encoding="utf-8"))
        ts = rep.get("updated_at")
        if not ts:
            return None
        import datetime as _dt
        t = _dt.datetime.fromisoformat(ts)
        return (_dt.datetime.now() - t).total_seconds() / 3600
    except Exception:
        return None


def load_proxies(use_cache: bool = True, include_dead: bool = True) -> list[dict]:
    """合并 output/clash.yaml 与 nodes.txt 转换结果, 返回去重后的节点列表。

    include_dead=True (默认) 时**不剔除**已失效节点, 只把它们排到最后。
    原因: 失效节点一旦从测试集里剔除, 就再也没机会被测速, 节点"复活"后
    永远无法恢复 (失效表的自愈机制形同虚设)。保留它们, record_results 才有机会
    把恢复的节点从失效表里救回来; build_config 再把失效节点排除出 AUTO 组,
    不影响自动选路。
    """
    proxies: list[dict] = []
    seen: set[tuple] = set()
    # 用户自己搭的线路排最前面
    for p in load_custom_routes():
        k = _proxy_key(p)
        if k in seen:
            continue
        seen.add(k)
        proxies.append(p)
    if CLASH_FILE.exists():
        try:
            data = yaml.safe_load(CLASH_FILE.read_text(encoding="utf-8"))
            for p in (data or {}).get("proxies") or []:
                if not isinstance(p, dict) or not p.get("server") or not p.get("port"):
                    continue
                k = _proxy_key(p)
                if k in seen:
                    continue
                seen.add(k)
                proxies.append(p)
        except Exception as e:
            log(f"clash.yaml 读取失败: {e}")

    # nodes.txt 转换补全 (hysteria2 / reality / xhttp / wireguard / ss-2022 ...)
    try:
        from uri_to_clash import convert_all
        if NODES_FILE.exists():
            uris = [l.strip() for l in NODES_FILE.read_text(encoding="utf-8").splitlines() if l.strip()]
            extra: list[dict] = []
            if use_cache and URI_CACHE.exists() and URI_CACHE.stat().st_mtime >= NODES_FILE.stat().st_mtime:
                try:
                    extra = json.loads(URI_CACHE.read_text(encoding="utf-8"))
                except Exception:
                    extra = []
            if not extra:
                extra = convert_all(uris)
                try:
                    URI_CACHE.write_text(json.dumps(extra, ensure_ascii=False, indent=1), encoding="utf-8")
                except Exception:
                    pass
            for p in extra:
                k = _proxy_key(p)
                if k in seen:
                    continue
                seen.add(k)
                proxies.append(p)
    except Exception as e:
        log(f"URI 转换补全失败: {e}")

    # 硬封禁 (删除): 反复连不上的节点直接从池子里消失, 所有来源统一过滤。
    # 与失效表不同: 不给复活机会, 只能人工 node ban undo 恢复。
    bans = load_bans()
    if bans:
        before = len(proxies)
        proxies = [p for p in proxies if not (identity_variants(p) & set(bans))]
        removed = before - len(proxies)
        if removed:
            log(f"已移除 {removed} 个被封禁节点")

    # 失效节点处理
    # include_dead=False: 直接剔除 (给 build_config 之类的场景用)
    # include_dead=True : 保留但**排到最后**, 并打上 _dead 标记
    #   失效节点仍要参与测速 —— 否则节点"复活"后永远无法被救回失效表,
    #   自愈机制形同虚设; 但排在最后保证它们不会挤占测速候选的前排名额。
    dead_ids = {k for k, v in load_dead().items()
                if (_dead_entry(v) or {}).get("fails", 0) >= DEAD_THRESHOLD}
    alive: list[dict] = []
    dead_list: list[dict] = []
    for p in proxies:
        if dead_ids and (identity_variants(p) & dead_ids):
            p["_dead"] = True
            dead_list.append(p)
        else:
            alive.append(p)
    if include_dead:
        proxies = alive + dead_list
        pruned = 0
    else:
        proxies = alive
        pruned = len(dead_list)

    # 名称唯一化 (mihomo 不允许重名)
    names: set[str] = set()
    for i, p in enumerate(proxies):
        name = str(p.get("name") or f"{p.get('type')}-{i}")
        base, n = name, 2
        while name in names:
            name = f"{base} #{n}"
            n += 1
        names.add(name)
        p["name"] = name
    if pruned:
        log(f"已剔除 {pruned} 个失效节点 (剩余 {len(proxies)})")
    elif dead_list:
        log(f"{len(dead_list)} 个失效节点保留在列表末尾, 待复活重测")
    return proxies


# ---------------------------------------------------------------- 配置
def _dead_names(proxies: list[dict]) -> set[str]:
    """返回列表中已判定失效的节点名集合 (load_proxies 打的 _dead 标记)。"""
    return {p["name"] for p in proxies if p.get("_dead")}


def build_config(proxies: list[dict], best: str | None = None) -> dict:
    names = [p["name"] for p in proxies]
    if not names:
        raise ValueError("没有可用节点")
    best = best if best in names else names[0]
    others = [n for n in names if n != best]
    # AUTO 组是 url-test 自动选路: 已知失效的节点不参与, 否则自动组会
    # 把流量切到刚被判定失效的节点上 (失效节点仍留在 BEST 里, 可手动选)
    dead = _dead_names(proxies)
    auto_names = [best] + [n for n in others if n not in dead][:60]
    # _dead 只是内部标记, 不能写进 mihomo 配置 (核心会拒绝未知字段)
    clean = [{k: v for k, v in p.items() if not k.startswith("_")} for p in proxies]
    return {
        "mixed-port": MIXED_PORT,
        "bind-address": "127.0.0.1",
        "allow-lan": False,
        "mode": "rule",
        "log-level": "warning",
        "ipv6": False,
        "external-controller": f"127.0.0.1:{CONTROLLER_PORT}",
        "secret": get_secret(),
        "proxies": clean,
        "proxy-groups": [
            {"name": "PROXY", "type": "select", "proxies": ["BEST", "AUTO"] + others},
            {"name": "BEST", "type": "select", "proxies": [best] + others},
            {"name": "AUTO", "type": "url-test", "proxies": auto_names or [best],
             "url": GOOGLE_TEST_URL, "interval": 600, "tolerance": 50},
            {"name": "SPEEDTEST", "type": "select", "proxies": [best] + others},
        ],
        "listeners": [
            {"name": "speedtest", "type": "mixed", "port": SPEEDTEST_PORT,
             "listen": "127.0.0.1", "proxy": "SPEEDTEST"},
        ],
        "rules": ["MATCH,PROXY"],
        "dns": {
            "enable": True,
            "ipv6": False,
            "enhanced-mode": "fake-ip",
            "fake-ip-range": "198.18.0.1/16",
            "default-nameserver": ["223.5.5.5", "119.29.29.29"],
            "nameserver": ["223.5.5.5", "119.29.29.29"],
        },
    }


def write_config(proxies: list[dict], best: str | None = None) -> Path:
    """把配置写到 runtime/config.yaml (原子写 + 跨进程文件锁)。

    为什么要原子写: 直接 write_text 会先清空文件再逐块写, 期间核心正好
    去读这个文件就会拿到半截 YAML → 核心启动失败/配置被清空。
    为什么要文件锁: GUI、CLI、定时测速是**不同进程**, CORE_LOCK (线程锁)
    管不到它们 —— 两个进程同时写配置会互相覆盖, 最后留在盘上的那份
    可能属于另一个进程 (节点列表 / BEST 成员对不上, 测速结果全是 404)。
    """
    RUNTIME.mkdir(parents=True, exist_ok=True)
    with _config_file_lock():
        cfg = build_config(proxies, best)
        text = yaml.safe_dump(cfg, allow_unicode=True, sort_keys=False, width=200)
        tmp = CONFIG_FILE.with_name(CONFIG_FILE.name + ".tmp")
        tmp.write_text(text, encoding="utf-8")
        os.replace(str(tmp), str(CONFIG_FILE))
    return CONFIG_FILE


@contextlib.contextmanager
def _config_file_lock(timeout: float = 30.0):
    """跨进程文件锁 (runtime/config.lock), 防止多个进程同时写 config.yaml。"""
    RUNTIME.mkdir(parents=True, exist_ok=True)
    lock = RUNTIME / "config.lock"
    deadline = time.time() + timeout
    fd = None
    while True:
        try:
            fd = os.open(str(lock), os.O_CREAT | os.O_EXCL | os.O_WRONLY)
            break
        except FileExistsError:
            # 锁文件过期(进程崩溃留下的) → 强行清掉重试
            try:
                age = time.time() - lock.stat().st_mtime
                if age > timeout:
                    lock.unlink(missing_ok=True)
                    continue
            except Exception:
                pass
            if time.time() > deadline:
                log("!! 获取配置锁超时, 继续写入 (可能有另一个进程也在改配置)")
                try:
                    yield
                finally:
                    # 超时降级路径也必须清理: 不清理的话, 若另一进程已死,
                    # 这个孤儿锁要等下一次"过期判定"才有人敢动它。
                    try:
                        lock.unlink(missing_ok=True)
                    except Exception:
                        pass
                return
            time.sleep(0.15)
    try:
        os.write(fd, str(os.getpid()).encode("ascii"))
    except Exception:
        pass
    try:
        os.close(fd)
        fd = None
        yield
    finally:
        if fd is not None:
            try:
                os.close(fd)
            except Exception:
                pass
        try:
            lock.unlink(missing_ok=True)
        except Exception:
            pass


# ---------------------------------------------------------------- 进程
def core_running() -> bool:
    try:
        r = api_get("/version", timeout=2)
        return r.status_code == 200
    except Exception:
        return False


def detect_foreign_core() -> bool:
    r"""有没有"另一个 windoworld 副本"的核心正占着 9090 端口。

    桌面版装在 ...\Programs\windoworld、CLI 装在 ...\Programs\windoworld-cli,
    各有独立 runtime / secret, 却绑定同一组端口 7890/9090/7891。9090 有响应
    但用本副本的 secret 拿不到 /version (401) → 核心是别的副本启动的:
    同时操作会互抢线路 (一个写 config、一个 401、或 start_core 兜底把对方核心杀掉)。
    这里只做"运行前提示", 不自动杀进程, 也不改任何配置。
    """
    try:
        r = requests.get(api_base() + "/version",
                         headers={"Authorization": f"Bearer {get_secret()}"},
                         timeout=2, proxies=_no_proxy())
        return r.status_code == 401
    except Exception:
        return False


def apply_config() -> bool:
    """启动核心, 或让已运行的核心重载 runtime/config.yaml。"""
    if core_running():
        return reload_config()
    return start_core()


def start_core() -> bool:
    """启动 mihomo (已在运行则直接返回 True)。

    记录 pid 到 runtime/core.pid; 启动前先清理"占着端口但 API 不通"的僵尸
    实例 (上次异常退出留下的), 否则新核心会因 7890/9090 被占用而启动失败。
    """
    if core_running():
        # 9090 有响应 ≠ 是"我们的"核心: 其它副本 (安装版/CLI/开发目录) 的
        # 核心也占着这个端口, 但各自的 secret 不同。secret 对不上时必须
        # 清掉重启, 否则后面所有 API 调用都 401, 表现为"启动了却控制不了"。
        try:
            r = requests.get(api_base() + "/version",
                             headers={"Authorization": f"Bearer {get_secret()}"},
                             timeout=2, proxies=_no_proxy())
        except Exception:
            r = None
        if r is not None and r.status_code == 200:
            return True
        log("检测到其它副本 (CLI / 另一个安装目录) 的核心占着 9090 且 secret 不同: "
            "将清理并重启本副本核心; 建议同一时间只运行一个 windoworld 版本")
    if not ensure_core():
        return False
    RUNTIME.mkdir(parents=True, exist_ok=True)
    creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    # 明确传 --secret, 避免 config.yaml 里残留的旧 secret 与 state.json 不一致
    secret = get_secret()
    # 清理占端口的僵尸实例 (API 不通但进程还在)
    _kill_stale_core()
    # 日志句柄必须在这里就关掉: 传进 Popen 的是子进程继承的副本, 但 Python
    # 这边的句柄不关 → 每启动一次核心就漏一个文件句柄, 反复重启会耗尽句柄。
    logf = open(CORE_LOG, "a", encoding="utf-8")
    try:
        try:
            proc = subprocess.Popen([str(CORE_EXE), "-d", str(RUNTIME), "-f", str(CONFIG_FILE), "-secret", secret],
                                    stdout=logf, stderr=subprocess.STDOUT, creationflags=creationflags,
                                    cwd=str(ROOT))
        except Exception as e:
            log(f"启动核心失败: {type(e).__name__}: {e}")
            return False
    finally:
        try:
            logf.close()
        except Exception:
            pass
    try:
        (RUNTIME / "core.pid").write_text(str(proc.pid), encoding="utf-8")
    except Exception:
        pass
    for _ in range(100):
        if core_running():
            log("代理核心已启动")
            return True
        if proc.poll() is not None:
            log(f"核心进程已退出 (返回码 {proc.returncode}), 请查看 runtime/core.log")
            return False
        time.sleep(0.2)
    log("代理核心启动超时, 请查看 runtime/core.log")
    # 超时了就把这个半死不活的进程杀掉 —— 否则它占着 7890/9090 端口,
    # 下次 start_core 会因为"端口被占"失败, 而 core.pid 还指着这个僵尸。
    try:
        proc.kill()
        try:
            proc.wait(timeout=5)
        except Exception:
            pass
    except Exception:
        pass
    try:
        (RUNTIME / "core.pid").unlink(missing_ok=True)
    except Exception:
        pass
    return False


def _all_mihomo_pids() -> list[int]:
    """机器上所有 mihomo 进程的 pid (不按 runtime 目录过滤)。"""
    pids: list[int] = []
    if _IS_WIN:
        ps = ("Get-CimInstance Win32_Process -Filter \"Name='mihomo.exe'\" | "
              "ForEach-Object { $_.ProcessId }")
        try:
            r = subprocess.run(["powershell", "-NoProfile", "-Command", ps],
                               capture_output=True, text=True, encoding="utf-8", errors="replace",
                               timeout=20, creationflags=CREATE_NO_WINDOW)
            for line in (r.stdout or "").split():
                if line.strip().isdigit():
                    pids.append(int(line.strip()))
        except Exception:
            pass
    else:
        try:
            r = subprocess.run(["pgrep", "-x", CORE_NAME], capture_output=True,
                               text=True, encoding="utf-8", errors="replace", timeout=10,
                               creationflags=CREATE_NO_WINDOW)
            for line in (r.stdout or "").split():
                if line.strip().isdigit():
                    pids.append(int(line.strip()))
        except Exception:
            pass
    return pids


def _ports_busy() -> bool:
    """7890/9090 任一端口被占用 (说明有核心实例活着, 无论它是谁启动的)。"""
    for port in (MIXED_PORT, CONTROLLER_PORT):
        s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        s.settimeout(0.5)
        try:
            if s.connect_ex(("127.0.0.1", port)) == 0:
                return True
        except Exception:
            pass
        finally:
            try:
                s.close()
            except Exception:
                pass
    return False


def _kill_pids(pids: list[int]) -> int:
    for pid in pids:
        try:
            if _IS_WIN:
                subprocess.run(["taskkill", "/F", "/PID", str(pid)], capture_output=True,
                               timeout=15, creationflags=CREATE_NO_WINDOW)
            else:
                os.kill(pid, 9)
        except Exception:
            pass
    if pids:
        time.sleep(0.6)
    return len(pids)


def _core_pids() -> list[int]:
    """找出本工具启动的 mihomo 进程 pid (按命令行里的 runtime 目录匹配)。"""
    pids: list[int] = []
    if _IS_WIN:
        ps = (f"Get-CimInstance Win32_Process -Filter \"Name='mihomo.exe'\" | "
              f"Where-Object {{ $_.CommandLine -like '*{str(RUNTIME).replace(chr(39), chr(39)*2)}*' }} | "
              f"ForEach-Object {{ $_.ProcessId }}")
        try:
            r = subprocess.run(["powershell", "-NoProfile", "-Command", ps],
                               capture_output=True, text=True, encoding="utf-8", errors="replace",
                               timeout=20, creationflags=CREATE_NO_WINDOW)
            for line in (r.stdout or "").split():
                if line.strip().isdigit():
                    pids.append(int(line.strip()))
        except Exception:
            pass
    else:
        try:
            r = subprocess.run(["pgrep", "-f", str(CONFIG_FILE)], capture_output=True,
                               text=True, encoding="utf-8", errors="replace", timeout=10,
                               creationflags=CREATE_NO_WINDOW)
            for line in (r.stdout or "").split():
                if line.strip().isdigit():
                    pids.append(int(line.strip()))
        except Exception:
            pass
    return pids


def _kill_stale_core() -> int:
    """结束本工具相关的核心实例, 返回杀掉的进程数。

    先按命令行里的 runtime 目录匹配本副本启动的实例; 匹配不到但 7890/9090
    仍被占用时, 说明核心是其它副本 (安装版 GUI / dist CLI / 开发目录各自
    独立 runtime) 启动的残留实例 —— 本工具独占这两个端口, 留着它必然
    端口冲突 + API 鉴权 (secret) 混乱, 所以兜底清掉所有 mihomo 进程。
    """
    pids = _core_pids()
    if not pids and _ports_busy():
        pids = _all_mihomo_pids()
        if pids:
            log(f"端口被其它实例的核心占用, 兜底清理 {len(pids)} 个 mihomo 进程")
    if not pids:
        try:
            (RUNTIME / "core.pid").unlink(missing_ok=True)
        except Exception:
            pass
        return 0
    _kill_pids(pids)
    log(f"已结束 {len(pids)} 个核心进程")
    try:
        (RUNTIME / "core.pid").unlink(missing_ok=True)
    except Exception:
        pass
    return len(pids)


def stop_core() -> bool:
    """停止 mihomo (Windows: 按命令行匹配本工具启动的实例; 其它: pkill -f 配置路径)。"""
    if not core_running():
        # API 不通但进程还在 (僵尸): 也要清掉, 否则端口一直被占着
        _kill_stale_core()
        return True
    _kill_stale_core()
    for _ in range(30):
        if not core_running():
            log("代理核心已停止")
            return True
        time.sleep(0.1)
    return not core_running()


def reload_config() -> bool:
    """让 mihomo 热重载 runtime/config.yaml。"""
    try:
        r = api_put("/configs?force=true", {"path": str(CONFIG_FILE)})
        return r.status_code in (200, 204)
    except Exception:
        return False


# ---------------------------------------------------------------- 系统代理
_INTERNET_SETTINGS = r"Software\Microsoft\Windows\CurrentVersion\Internet Settings"
_OVERRIDE = "localhost;127.*;10.*;172.16.*;172.17.*;172.18.*;172.19.*;172.20.*;172.21.*;172.22.*;172.23.*;172.24.*;172.25.*;172.26.*;172.27.*;172.28.*;172.29.*;172.30.*;172.31.*;192.168.*;<local>"


def _notify_wininet() -> None:
    try:
        wininet = ctypes.windll.Wininet
        wininet.InternetSetOptionW(0, 39, 0, 0)  # INTERNET_OPTION_SETTINGS_CHANGED
        wininet.InternetSetOptionW(0, 37, 0, 0)  # INTERNET_OPTION_REFRESH
    except Exception:
        pass


SYSTEM_PROXY_BACKUP = RUNTIME / "system_proxy_backup.json"


def _read_system_proxy() -> dict:
    if os.name != "nt":
        return {"ProxyEnable": 0, "ProxyServer": "", "ProxyOverride": ""}
    import winreg
    out = {"ProxyEnable": 0, "ProxyServer": "", "ProxyOverride": ""}
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, _INTERNET_SETTINGS) as k:
            for name in out:
                try:
                    out[name] = winreg.QueryValueEx(k, name)[0]
                except FileNotFoundError:
                    pass
    except Exception:
        pass
    return out


def set_system_proxy(enable: bool, host: str = "127.0.0.1", port: int = MIXED_PORT) -> bool:
    """开启/关闭 Windows 系统代理 (全局代理)。

    开启前把原始值备份到 runtime/system_proxy_backup.json; 关闭时按备份还原
    (ProxyServer / ProxyOverride 原样恢复, ProxyEnable 置 0), 避免破坏本机原有设置。
    """
    if os.name != "nt":
        log("系统代理设置仅支持 Windows")
        return False
    import winreg
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, _INTERNET_SETTINGS, 0,
                            winreg.KEY_READ | winreg.KEY_WRITE) as k:
            if enable:
                if not SYSTEM_PROXY_BACKUP.exists():
                    RUNTIME.mkdir(parents=True, exist_ok=True)
                    SYSTEM_PROXY_BACKUP.write_text(
                        json.dumps(_read_system_proxy(), ensure_ascii=False, indent=2), encoding="utf-8")
                winreg.SetValueEx(k, "ProxyEnable", 0, winreg.REG_DWORD, 1)
                winreg.SetValueEx(k, "ProxyServer", 0, winreg.REG_SZ, f"{host}:{port}")
                winreg.SetValueEx(k, "ProxyOverride", 0, winreg.REG_SZ, _OVERRIDE)
            else:
                backup = {}
                if SYSTEM_PROXY_BACKUP.exists():
                    try:
                        backup = json.loads(SYSTEM_PROXY_BACKUP.read_text(encoding="utf-8"))
                    except Exception:
                        backup = {}
                winreg.SetValueEx(k, "ProxyEnable", 0, winreg.REG_DWORD, 0)
                if "ProxyServer" in backup:
                    winreg.SetValueEx(k, "ProxyServer", 0, winreg.REG_SZ, str(backup["ProxyServer"]))
                if "ProxyOverride" in backup:
                    winreg.SetValueEx(k, "ProxyOverride", 0, winreg.REG_SZ, str(backup["ProxyOverride"]))
        _notify_wininet()
        log("系统代理已" + ("开启: " if enable else "关闭"))
        if not enable and SYSTEM_PROXY_BACKUP.exists():
            try:
                SYSTEM_PROXY_BACKUP.unlink()
            except Exception:
                pass
        return True
    except Exception as e:
        log(f"设置系统代理失败: {type(e).__name__}: {e}")
        return False


def get_system_proxy() -> dict:
    if os.name != "nt":
        return {"enabled": False, "server": ""}
    import winreg
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, _INTERNET_SETTINGS) as k:
            try:
                enabled = winreg.QueryValueEx(k, "ProxyEnable")[0]
            except FileNotFoundError:
                enabled = 0
            try:
                server = winreg.QueryValueEx(k, "ProxyServer")[0]
            except FileNotFoundError:
                server = ""
        return {"enabled": bool(enabled), "server": server}
    except Exception:
        return {"enabled": False, "server": ""}


# ---------------------------------------------------------------- 测试
def delay_test(name: str, url: str = GOOGLE_TEST_URL, timeout: int = 5000) -> int | None:
    """通过 mihomo API 测单节点对 URL 的延迟 (ms), 失败返回 None。"""
    q = up.urlencode({"timeout": timeout, "url": url})
    try:
        r = api_get(f"/proxies/{up.quote(name, safe='')}/delay?{q}", timeout=timeout / 1000 + 4)
        if r.status_code == 200:
            return int(r.json().get("delay") or 0) or None
    except Exception:
        pass
    return None


def set_group(name: str, target: str) -> bool:
    try:
        r = api_put(f"/proxies/{up.quote(name, safe='')}", {"name": target}, timeout=5)
        return r.status_code in (200, 204)
    except Exception:
        return False


def group_now(name: str) -> str:
    """读取某个代理组当前选中的成员名 (核心不在线时返回空串)。"""
    try:
        r = api_get(f"/proxies/{up.quote(name, safe='')}", timeout=3)
        if r.status_code == 200:
            return str((r.json() or {}).get("now") or "")
    except Exception:
        pass
    return ""


def current_route() -> str:
    """当前实际生效的线路名 (PROXY → BEST → 具体节点)。"""
    now = group_now("PROXY")
    if now == "BEST":
        now = group_now("BEST")
    return now


def mount_best(name: str | None = None, start_if_needed: bool = True,
               manual: bool = False) -> tuple[bool, str]:
    """把指定线路挂载到 BEST 组, 并让 PROXY 组指向 BEST。

    返回 (是否成功, 线路名)。这是"挂载最新最优线路"的唯一入口:
    - 先保证核心在跑 (必要时启动), 否则 set_group 一定失败
    - BEST 组指向目标线路, PROXY 组指向 BEST (规则 MATCH,PROXY)
    - 任何一步失败都如实返回 False, 不静默吞掉

    name 为空时取 state.json 里的当前线路。
    manual=True 用于"恢复用户手动选过的线路" —— 恢复时必须保留手动标记,
    否则 state["manual"] 被清成 False, 下次启动又会被最新最优顶掉。

    成功后会写 state["route"] —— 记录**实际生效**的线路, 与 state["best"]
    (最新一轮测速选出的最优) 分开存。界面显示"当前线路"用 route,
    判断"要不要重新挂载"用 best。
    """
    with CORE_LOCK:
        if not name:
            name = current_best()
        if not name:
            return False, ""
        if not core_running():
            if not start_if_needed:
                return False, name
            if not start_core():
                log("!! 挂载失败: 核心启动不了, 无法切换线路")
                return False, name
        ok_best = set_group("BEST", name)
        ok_proxy = set_group("PROXY", "BEST")
        if not ok_best:
            log(f"!! 挂载失败: BEST 组切换到 {name[:44]} 被核心拒绝")
            return False, name
        if not ok_proxy:
            log("!! 挂载失败: PROXY 组切到 BEST 被核心拒绝")
            return False, name
        set_route_state(name, manual=manual)
        return True, name


def mount_route(name: str, *, manual: bool = False,
                result_at: str = "", result_id: str = "",
                start_if_needed: bool = True) -> tuple[bool, str]:
    """挂载指定线路并统一处理"已在线路上"的判定 + mark_mounted。

    **所有**"切到某条线路并记挂载"的地方都走这一个函数 (原来这段
    `live==name → mark_mounted, 否则 mount_best+mark_mounted` 的判定
    抄了六份: proxy_test 四处 + gui_backend._do_startup +
    windoworld_cli._start_proxy, 修一处漏五处)。

    语义:
    - 核心**已在跑**且 live 已经等于 name → 不再动核心 (不切换、不打断
      已有连接), 只补 mark_mounted (state 可能落后于核心)。
    - 否则 mount_best (内部保证核心在跑/启动, 切 BEST+PROXY, 写 route)。
    - ok 且调用方给了 result_at/result_id → mark_mounted; manual 只对
      "恢复用户手动选过的线路"为 True (保留手动标记, 见 mark_mounted)。

    返回 (是否挂载成功, 生效线路名)。
    """
    ok, got = False, name
    live = current_route()
    if core_running() and live and live == name:
        # 已在这条线路上: 不重复切 (切换会让 mihomo 重放连接, 打断下载)。
        ok, got = True, name
    else:
        ok, got = mount_best(name, start_if_needed=start_if_needed, manual=manual)
    if ok and (result_at or result_id):
        mark_mounted(result_at, got, result_id, manual=manual)
    return ok, got


def ensure_mounted_full(proxies: list[dict], best: str, pend_id: str = "",
                        log_fn=None) -> bool:
    """持锁完成 write_config → apply_config → mount_route → 按需 mark_mounted。

    `_do_startup` (GUI 启动核心) 与 `_start_proxy` (CLI 启动代理) 原来各
    抄一份的这段流程的唯一实现。调用方**必须已持有 CORE_LOCK** (两个调用
    点原本就在 with CORE_LOCK 里做这些事)。

    pend_id = pending_best() 给出的该轮结果标识: 只有本轮结果 (rid 相同)
    真正生效时才 mark_mounted —— 否则下次启动又会顶一次。
    """
    _log = log_fn or log
    write_config(proxies, best)
    if not apply_config():
        return False
    ok_mnt, _mnt_name = mount_route(best)
    if ok_mnt and pend_id:
        try:
            from proxy_test import read_latest_result  # 延迟导入避免循环依赖
            data, _b, rid = read_latest_result()
            if rid and rid == pend_id:
                mark_mounted(str(data.get("updated_at") or ""), best, rid)
        except Exception:
            pass
    _log(f"已启动代理 127.0.0.1:{MIXED_PORT}  线路: {best}"
         if ok_mnt else f"核心已启动但挂载线路 {best} 失败")
    return ok_mnt


def ssl_available() -> bool:
    """当前进程能不能做 HTTPS (打包版缺 OpenSSL DLL 时会是 False)。

    打包版里 _ssl.pyd 与 libssl/libcrypto 版本不匹配 (比如构建机 PATH 上有 Git 的
    openssl DLL 被误收进去) 时, `import ssl` 会抛 ImportError, urllib3 把 ssl 当作
    不存在 → 任何 HTTPS 请求都报 "Can't connect to HTTPS URL because the SSL module
    is not available"。以前没人看得见这个错误, 界面上只会显示"✗ Google 不可达"。
    """
    try:
        import ssl  # noqa: F401
        import urllib3.connection as _uc
        return getattr(_uc, "ssl", None) is not None
    except Exception:
        return False


# 探测结果的三种含义 (不能把"超时没测出来"当成"不可达"):
PROBE_OK = "ok"            # 明确能通 (HTTP 200/204)
PROBE_FAIL = "fail"        # 明确不通 (HTTP 非 200/204 / 连接被重置 / TLS 失败, 重试后仍如此)
PROBE_TIMEOUT = "timeout"  # 探测超时或只有超时/网络错误 → 未确定, 不能当不可达


def _probe_url_via_proxy(url: str, port: int = MIXED_PORT, attempts: int = 2,
                         timeout: float = 8.0, backoff: float = 0.15,
                         ok_codes: tuple = (200, 204)) -> str:
    """经本地代理端口探一个 URL, 返回三态 (ok / fail / timeout)。

    * 单次超时 / 瞬时网络错误不能直接判"不可达": 先重试 attempts-1 次;
    * 只要有任何一次是超时 → 结论是"未确定"(timeout), 不是 fail;
    * 只有每次都是明确的失败 (HTTP 状态不对 / 连接被重置) 才返回 fail。
    """
    proxies = {"http": f"http://127.0.0.1:{port}", "https": f"http://127.0.0.1:{port}"}
    saw_timeout = False
    last = ""
    for i in range(max(1, int(attempts))):
        try:
            r = requests.get(url, timeout=timeout, allow_redirects=False, proxies=proxies)
            if r.status_code in ok_codes:
                return PROBE_OK
            last = f"HTTP {r.status_code}"
        except requests.exceptions.Timeout as e:
            saw_timeout = True
            last = f"Timeout: {e}"
        except Exception as e:            # ConnectionError / ProxyError / SSLError …
            last = f"{type(e).__name__}: {e}"
        if i + 1 < attempts:
            time.sleep(backoff)
    log(f"探测 {url} 未通过 ({last}) → " + ("探测超时(未确定)" if saw_timeout else "明确不通"))
    return PROBE_TIMEOUT if saw_timeout else PROBE_FAIL


def probe_google_via_proxy(port: int = MIXED_PORT, attempts: int = 2,
                          timeout: float = 8.0, backoff: float = 0.15) -> str:
    """经本地代理访问 Google 204 端点的三态判定: ok / fail / timeout。"""
    return _probe_url_via_proxy(GOOGLE_TEST_URL, port, attempts, timeout, backoff,
                                (200, 204))


def probe_github_via_proxy(port: int = MIXED_PORT, attempts: int = 2,
                           timeout: float = 8.0, backoff: float = 0.15) -> str:
    """经本地代理访问 GitHub API 的三态判定: ok / fail / timeout。"""
    return _probe_url_via_proxy(GITHUB_TEST_URL, port, attempts, timeout, backoff, (200,))


def probe_exit(port: int = MIXED_PORT, attempts: int = 2, timeout: float = 6.0,
               backoff: float = 0.15) -> str:
    """当前线路 (7890 → PROXY → BEST) 能否真正出网: ok / fail / timeout。

    Google 优先; Google 没通再看 GitHub (rate_limit 被限流会回 403 —— 归为 fail,
    所以只要 Google 通就不会因为 GitHub 限流被误判)。没有任何一次成功、且出现过
    超时 → 未确定; 全部是明确失败才算"确定不通"。
    """
    g = probe_google_via_proxy(port, attempts=attempts, timeout=timeout, backoff=backoff)
    if g == PROBE_OK:
        return PROBE_OK
    h = probe_github_via_proxy(port, attempts=attempts, timeout=timeout, backoff=backoff)
    if h == PROBE_OK:
        return PROBE_OK
    if g == PROBE_TIMEOUT or h == PROBE_TIMEOUT:
        return PROBE_TIMEOUT
    return PROBE_FAIL


def check_google_via_proxy(port: int = MIXED_PORT, timeout: float = 8) -> bool:
    """经本地代理访问 Google 204 端点, 校验线路真实可用 (布尔兼容接口)。

    只有**明确探测到 200/204** 才返回 True; 想区分"未确定"请用
    probe_google_via_proxy() 拿三态结果。
    """
    return probe_google_via_proxy(port, attempts=2, timeout=timeout) == PROBE_OK


def check_github_via_proxy(port: int = MIXED_PORT, timeout: float = 8) -> bool:
    """经本地代理访问 GitHub API, 校验线路对 GitHub 可用 (布尔兼容接口)。"""
    return probe_github_via_proxy(port, attempts=2, timeout=timeout) == PROBE_OK
