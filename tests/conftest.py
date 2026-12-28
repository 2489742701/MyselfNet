# -*- coding: utf-8 -*-
"""测试公共设施: 运行时隔离 + 假 mihomo 网络层 + 离屏 Qt。

只围绕两个主题 (用户要求):
  * 网络层: 核心 API / 测速 / 选优 / 挂载 / 线路切换
  * 前端点击切换: 测速按钮连续点击、取消、重新测速、刷新、Edge 启动 / CMD 窗口

所有测试都不碰真实的 runtime/ 目录, 也不真正启动 mihomo —— 网络边界全部由
FakeCore (tests/fake_mihomo.py) 在 requests 层替身, 业务代码走真的。
"""
from __future__ import annotations

import os
import sys
import threading
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

# 必须在 import PySide6 之前设置, 否则测试机器上会弹真窗口
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import proxy_common as pc          # noqa: E402
import proxy_test as pt            # noqa: E402


# ---------------------------------------------------------------- 运行时隔离
def _iter_path_attrs(mod):
    for name, val in list(vars(mod).items()):
        if name.startswith("__"):
            continue
        if isinstance(val, Path):
            yield name, val


def _remap_module(mod, orig_root: Path, tmp_root: Path, monkeypatch):
    """把模块里所有指向项目目录的 Path 常量映射到 tmp 隔离目录。

    包括 from-import 绑定的副本 (RESULT_FILE/BEST_FILE/RUNTIME/APPS_FILE/TASK_FILE…),
    这样不管哪一个模块读写状态都不会污染真实目录。
    """
    for name, val in _iter_path_attrs(mod):
        try:
            rel = val.resolve().relative_to(orig_root.resolve())
        except Exception:
            continue
        new = tmp_root / rel
        if new.parent.exists() or True:
            monkeypatch.setattr(mod, name, new)


@pytest.fixture()
def iso(tmp_path, monkeypatch):
    """整个运行时 (state/result/config/apps/…) 隔离到 tmp_path/iso。"""
    orig_root = pc.ROOT
    tmp_root = tmp_path / "iso"
    (tmp_root / "runtime").mkdir(parents=True, exist_ok=True)
    (tmp_root / "output").mkdir(parents=True, exist_ok=True)

    mods = [pc, pt]
    for name in ("smart_tools", "auto_tasks", "windoworld_cli", "windoworld_gui",
                 "gui_classic", "gui_backend", "gui_coffee"):
        try:
            mods.append(__import__(name))
        except Exception:
            pass
    for mod in mods:
        _remap_module(mod, orig_root, tmp_root, monkeypatch)

    # 进程级缓存/全局: 必须随目录一起清, 否则读到上一个测试的 secret / 测速结果
    monkeypatch.setattr(pc, "_secret_cache", "", raising=False)
    monkeypatch.setattr(pc, "_state_backup", {}, raising=False)
    monkeypatch.setattr(pc, "_log_sink", None, raising=False)
    try:
        import gui_classic
        monkeypatch.delattr(gui_classic.App, "_results_cache", raising=False)
    except Exception:
        pass
    yield tmp_root


@pytest.fixture()
def fake_proxies(iso):
    """往隔离目录写 3 个最小可用 clash 节点。"""
    import yaml
    nodes = [{"name": f"节点{i}", "type": "socks5", "server": "127.0.0.1",
              "port": 10080 + i, "username": "u", "password": f"p{i}"}
             for i in range(3)]
    pc.CLASH_FILE.write_text(yaml.safe_dump({"proxies": nodes}, allow_unicode=True),
                             encoding="utf-8")
    return nodes


# ---------------------------------------------------------------- 假核心
@pytest.fixture()
def core(iso, monkeypatch):
    """FakeCore 顶替 requests.get / requests.put (网络边界)。

    FakeCore 会读真实写出的 runtime/config.yaml 来维护节点/组成员 —— 所以
    "没写配置 / 没 reload 配置就测不到新节点"这类真实语义也被保留。
    """
    import requests
    from fake_mihomo import FakeCore
    fc = FakeCore()

    def fake_get(url, *a, **kw):
        return fc.handle_get(url, **kw)

    def fake_put(url, *a, **kw):
        return fc.handle_put(url, **kw)

    monkeypatch.setattr(requests, "get", fake_get)
    monkeypatch.setattr(requests, "put", fake_put)
    return fc


# ---------------------------------------------------------------- 离屏 Qt
@pytest.fixture()
def qapp():
    try:
        from PySide6 import QtWidgets
    except ImportError:
        pytest.skip("PySide6 未安装")
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    yield app
    for _ in range(5):
        app.processEvents()


@pytest.fixture()
def no_modal(qapp, monkeypatch):
    """禁止 QMessageBox 模态弹窗 (离屏下 exec() 会永远阻塞)。记录被拦下的消息。"""
    from PySide6 import QtWidgets
    seen = []

    def _text(a):
        # QMessageBox.information(parent, title, text) → 第 3 个参数是正文
        return str(a[2]) if len(a) > 2 else (str(a[1]) if len(a) > 1 else "")

    monkeypatch.setattr(QtWidgets.QMessageBox, "information",
                        staticmethod(lambda *a, **k: seen.append(("info", _text(a))) or 0))
    monkeypatch.setattr(QtWidgets.QMessageBox, "warning",
                        staticmethod(lambda *a, **k: seen.append(("warn", _text(a))) or 0))
    monkeypatch.setattr(QtWidgets.QMessageBox, "question",
                        staticmethod(lambda *a, **k: (seen.append(("question", _text(a)))
                                                      or QtWidgets.QMessageBox.No)))
    return seen


@pytest.fixture()
def app(iso, qapp, no_modal, monkeypatch):
    """离屏实例化旧版主窗口 (auto=False: 不触发启动自动化、自动抓取与定时器)。

    旧前端已废弃迁至 gui_classic (windoworld_gui 现在只是薄入口); 这批用例
    测的是历史行为兼容, 不测新前端 (新前端用例见 test_gui_coffee.py)。
    """
    import gui_classic
    a = gui_classic.App(auto=False)
    # 离屏下也让窗口处于"已显示"状态: 否则子控件的 isVisible() 永远 False
    # (isHidden() 才是控件自身的显隐状态), 依赖 isVisible() 的按钮用例会误报。
    try:
        a.show()
    except Exception:
        pass
    a._closing.set()          # 让 _poll_core 轮询线程尽快退出
    a._poll_tick.set()        # 立刻唤醒它 (否则它会先 wait 3 秒)
    # 等它真的退出: 否则它可能在用例执行中途才跑第一次迭代 (core_running 读到了
    # FakeCore → 把 _core_running 改回 True + emit status → 用例被"野"信号干扰)
    for _t in threading.enumerate():
        if _t is not threading.current_thread() and _t.name == "core-poll":
            _t.join(2.0)
    yield a
    a._closing.set()
    a.deleteLater()
    for _ in range(5):
        qapp.processEvents()


# ---------------------------------------------------------------- 等待工具
def pump_until(qapp, cond, timeout: float = 10.0, step: float = 0.02) -> bool:
    """驱动 Qt 事件循环直到 cond() 成立 (跨线程信号需要事件循环才会送达槽)。"""
    deadline = time.time() + timeout
    while time.time() < deadline:
        qapp.processEvents()
        if cond():
            return True
        time.sleep(step)
    qapp.processEvents()
    return bool(cond())


def wait_until(cond, timeout: float = 10.0, step: float = 0.02) -> bool:
    deadline = time.time() + timeout
    while time.time() < deadline:
        if cond():
            return True
        time.sleep(step)
    return bool(cond())


def live_threads() -> list[threading.Thread]:
    return [t for t in threading.enumerate()
            if t is not threading.current_thread() and not t.daemon]