# -*- coding: utf-8 -*-
"""桌面版启动路径: 点 Edge 为什么反复弹 CMD 窗口 / 会不会重复拉起。

根因回顾:
  * 桌面版 exe 是窗口程序 (spec: console=False), 没有控制台可继承 —— 它调
    tasklist / taskkill / powershell / schtasks 这类控制台程序时, 不带
    CREATE_NO_WINDOW 就会**新开一个 CMD 黑框**。CLI 版是 console=True, 子进程
    继承同一个控制台, 所以 CLI 看不到弹窗 —— 这就是"CLI 正常、桌面版有问题"。
  * launch_app 对浏览器 (isolated=False, 系统原配置) 启动前要关掉已在运行的
    Edge: 先 tasklist → taskkill → 每 0.4s 轮询一次 tasklist 直到超时 → 再 /F。
    轮询 1 秒就是 3~5 个 CMD 黑框接连弹出 —— 用户看到的就是"重复弹 CMD 窗口"。
"""
from __future__ import annotations

import ast
import subprocess
import sys
import time
import types
from pathlib import Path

import pytest

import proxy_common as pc
import smart_tools
pytest.importorskip("PySide6")   # 没有 Qt 的环境 (如 CI) 自动跳过 GUI 用例
import gui_classic  # noqa: F401  (旧界面兼容用例)
import windoworld_gui as gui   # 单实例锁在入口模块
from conftest import pump_until

ROOT = Path(__file__).resolve().parent.parent


class _Run:
    def __init__(self, stdout="", returncode=0):
        self.stdout = stdout
        self.returncode = returncode
        self.stderr = ""


class _FakeClock:
    def __init__(self):
        self.t = 1000.0
        self.sleeps = []

    def time(self):
        return self.t

    def sleep(self, s):
        self.sleeps.append(s)
        self.t += s


def _edge_exe(tmp_path: Path) -> str:
    p = tmp_path / "msedge.exe"
    p.write_bytes(b"MZ")
    return str(p)


# ---------------------------------------------------------------- 命令参数 / 只拉起一次
def test_edge_launch_builds_proxy_args_and_spawns_once(monkeypatch, tmp_path):
    exe = _edge_exe(tmp_path)
    closed, popen = [], []
    monkeypatch.setattr(smart_tools, "close_running_browser",
                        lambda e, timeout=8.0: (closed.append(e), True)[1])
    monkeypatch.setattr(smart_tools.subprocess, "Popen",
                        lambda cmd, **k: (popen.append((cmd, k)), _Run())[1])
    app = {"name": "Edge", "exe": exe, "args": [], "browser": True,
           "isolated": False, "home": "https://www.google.com"}

    smart_tools.launch_app(app, pc.MIXED_PORT)

    assert closed == [exe], "系统原配置模式启动前必须且只能关一次已运行的浏览器"
    assert len(popen) == 1, "一次点击只应拉起一个进程"
    cmd, kw = popen[0]
    assert cmd[0] == exe
    assert f"--proxy-server=http://127.0.0.1:{pc.MIXED_PORT}" in cmd
    assert "https://www.google.com" in cmd
    assert kw["env"]["HTTPS_PROXY"] == f"http://127.0.0.1:{pc.MIXED_PORT}"
    assert kw["env"]["NO_PROXY"] == "localhost,127.0.0.1,::1"


def test_non_browser_app_gets_no_window_flag(monkeypatch, tmp_path):
    exe = tmp_path / "tool.exe"
    exe.write_bytes(b"MZ")
    popen = []
    monkeypatch.setattr(smart_tools.subprocess, "Popen",
                        lambda cmd, **k: (popen.append((cmd, k)), _Run())[1])

    smart_tools.launch_app({"name": "tool", "exe": str(exe), "args": [], "browser": False},
                           pc.MIXED_PORT, "https://example.com")

    assert len(popen) == 1
    cmd, kw = popen[0]
    assert kw["creationflags"] == smart_tools.CREATE_NO_WINDOW
    assert cmd[-1] == "https://example.com"


# ---------------------------------------------------------------- CMD 窗口
def test_proc_running_passes_create_no_window(monkeypatch, tmp_path):
    """_proc_running 直接跑 tasklist —— 必须带 CREATE_NO_WINDOW。"""
    seen = []
    monkeypatch.setattr(smart_tools.subprocess, "run",
                        lambda cmd, **k: (seen.append((cmd, k)), _Run(stdout=""))[1])

    assert smart_tools._proc_running("msedge.exe") is False
    assert len(seen) == 1
    assert seen[0][0][0] == "tasklist"
    assert seen[0][1].get("creationflags") == smart_tools.CREATE_NO_WINDOW


def test_close_running_browser_polls_without_console_windows(monkeypatch):
    """关不掉时: 每 0.4s 轮询 tasklist 多次 + taskkill /F —— 每一次都不能弹 CMD。"""
    clock = _FakeClock()
    monkeypatch.setattr(smart_tools, "time", types.SimpleNamespace(time=clock.time, sleep=clock.sleep))
    seen = []

    def fake_run(cmd, **k):
        seen.append((cmd, k.get("creationflags")))
        return _Run(stdout="msedge.exe    1234 Console    1  100,000 K")   # 一直"在运行"

    monkeypatch.setattr(smart_tools.subprocess, "run", fake_run)

    ok = smart_tools.close_running_browser("msedge.exe", timeout=1.0)

    assert ok is False
    kinds = [c[0] for c, _ in seen]
    assert kinds.count("tasklist") >= 4, f"超时前每 0.4s 应轮询一次 tasklist, 实际: {kinds}"
    assert kinds.count("taskkill") == 2, "先温柔 /IM, 超时后 /F"
    assert any("/F" in c for c, _ in seen)
    assert clock.sleeps, "轮询之间必须有间隔 (不是死循环)"
    bad = [(c[0], f) for c, f in seen if f != smart_tools.CREATE_NO_WINDOW]
    assert not bad, f"这些调用没带 CREATE_NO_WINDOW, 桌面版会弹 CMD 窗口: {bad}"


def test_close_running_browser_skips_when_not_running(monkeypatch):
    seen = []
    monkeypatch.setattr(smart_tools.subprocess, "run",
                        lambda cmd, **k: (seen.append(cmd[0]), _Run(stdout="INFO: No tasks"))[1])
    assert smart_tools.close_running_browser("msedge.exe") is True
    assert seen == ["tasklist"], "浏览器没在跑时只做一次探测, 不 taskkill"


# ---------------------------------------------------------------- 源码级守卫
SUBPROCESS_MODULES = ["smart_tools.py", "proxy_common.py", "app_launcher.py", "auto_tasks.py"]
SUB_FUNCS = {"run", "Popen", "call", "check_output", "check_call"}


def test_all_subprocess_calls_in_gui_paths_suppress_console():
    """桌面版 (console=False) 能触达的所有 subprocess 调用都必须带 creationflags。

    smart_tools 的 tasklist/taskkill 已经带; 但 proxy_common 的 powershell
    (找 mihomo 进程) / taskkill (杀进程) 和 auto_tasks 的 schtasks 还没带 ——
    GUI 里点「关闭代理」/注册计划任务时同样会弹 CMD 黑框。
    """
    offenders = []
    for fname in SUBPROCESS_MODULES:
        src = (ROOT / fname).read_text(encoding="utf-8")
        tree = ast.parse(src)
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            f = node.func
            if not (isinstance(f, ast.Attribute) and f.attr in SUB_FUNCS):
                continue
            owner = f.value
            if not (isinstance(owner, ast.Name) and owner.id == "subprocess"):
                continue
            kws = {kw.arg for kw in node.keywords}
            if "creationflags" not in kws:
                offenders.append(f"{fname}:{node.lineno} subprocess.{f.attr}(...) 缺 creationflags")
    assert not offenders, "桌面版会弹 CMD 窗口:\n  " + "\n  ".join(offenders)


# ---------------------------------------------------------------- 端到端点击
def test_gui_single_instance_mutex():
    """桌面版单实例约束: 已有一个 GUI 在跑时第二个拿不到互斥量 (避免互抢核心/重复弹窗)。"""
    if sys.platform != "win32":
        pytest.skip("Windows 命名互斥量测试")
    import uuid
    gui.release_single_instance()
    name = "Local\\WindoworldTest-" + uuid.uuid4().hex
    try:
        assert gui.acquire_single_instance(name) is True
        assert gui.acquire_single_instance(name) is False, "第二个实例必须被单实例锁拦住"
        gui.release_single_instance()
        assert gui.acquire_single_instance(name) is True, "释放后可以重新获取"
    finally:
        gui.release_single_instance()


def test_gui_click_edge_card_spawns_once_without_console(app, qapp, iso, fake_proxies, core, monkeypatch, tmp_path):
    """点智能模式里的 Edge 卡片: 只 Popen 一次, 期间所有控制台子进程都不弹窗。"""
    exe = _edge_exe(tmp_path)
    edge = {"name": "Edge", "exe": exe, "args": [], "browser": True,
            "isolated": False, "home": "https://www.google.com"}
    monkeypatch.setattr(smart_tools, "load_apps", lambda: [edge])
    runs, popens = [], []
    monkeypatch.setattr(subprocess, "run",
                        lambda cmd, **k: (runs.append((cmd, k)), _Run(stdout=""))[1])
    monkeypatch.setattr(subprocess, "Popen",
                        lambda cmd, **k: (popens.append((cmd, k)), _Run())[1])
    pc.write_config(pc.load_proxies(), "节点0")
    core.boot()
    app._core_running = True
    app._render_apps()                                  # 用替身 apps 重建卡片

    from PySide6.QtWidgets import QPushButton
    card = next(b for b in app.findChildren(QPushButton) if b.text().endswith("Edge"))
    card.click()

    assert pump_until(qapp, lambda: "✓ 启动 Edge" in app.txt_log.toPlainText(), timeout=5)
    assert len(popens) == 1, "点一次 Edge 只应拉起一次"
    assert any("--proxy-server=http://127.0.0.1:7890" in c for c in popens[0][0])
    assert runs, "启动前应探测一次是否已有 Edge 在运行"
    bad = [c for c, k in runs if k.get("creationflags") != smart_tools.CREATE_NO_WINDOW]
    assert not bad, f"探测/关闭浏览器的调用没带 CREATE_NO_WINDOW: {bad}"