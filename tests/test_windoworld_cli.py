# -*- coding: utf-8 -*-
"""windoworld_cli 的 GUI 控制面 (--gui) 契约: 投递/回执/存活判定/缺界面报错。"""
import argparse
import json
import os
import threading
import time


def test_gui_alive_false_when_absent(iso, monkeypatch):
    import windoworld_cli as wc
    monkeypatch.setattr(wc, "_runtime_candidates", lambda: [wc.RUNTIME])
    assert wc.gui_alive() is False


def test_gui_alive_true_only_with_fresh_heartbeat(iso, monkeypatch):
    import windoworld_cli as wc
    monkeypatch.setattr(wc, "_runtime_candidates", lambda: [wc.RUNTIME])
    ctl = wc.RUNTIME / "gui_ctl.json"
    ctl.write_text(json.dumps({"enabled": True, "pid": 1}), encoding="utf-8")
    assert wc.gui_alive() is True
    old = time.time() - 600                       # 心跳陈旧 = 界面早已退出
    os.utime(ctl, (old, old))
    assert wc.gui_alive() is False


def test_post_to_gui_roundtrip(iso, monkeypatch):
    """投递→回执往返: 假桌面版线程消费 inbox 并写 done (与后端同语义)。"""
    import windoworld_cli as wc
    monkeypatch.setattr(wc, "_runtime_candidates", lambda: [wc.RUNTIME])
    # 模拟"桌面版正在跑": 新鲜的控制面心跳
    (wc.RUNTIME / "gui_ctl.json").write_text('{"enabled": true}', encoding="utf-8")

    def server():
        inbox = wc.RUNTIME / "ctl" / "inbox"
        done = wc.RUNTIME / "ctl" / "done"
        for _ in range(80):
            for f in inbox.glob("*.json"):
                if (done / f.name).exists():
                    continue
                req = json.loads(f.read_text(encoding="utf-8"))
                (done / f.name).write_text(json.dumps(
                    {"ok": True, "msg": "已在界面侧受理: " + req["cmd"]}),
                    encoding="utf-8")
            time.sleep(0.1)

    threading.Thread(target=server, daemon=True).start()
    ok, msg = wc.post_to_gui("fetch")
    assert ok and "fetch" in msg


def test_post_to_gui_timeout_treated_as_accepted(iso, monkeypatch):
    """没有处理方时按"已受理"返回 (cmd_* 本就受理即返回, 进度在界面看)。"""
    import windoworld_cli as wc
    monkeypatch.setattr(wc, "_runtime_candidates", lambda: [wc.RUNTIME])
    (wc.RUNTIME / "gui_ctl.json").write_text('{"enabled": true}', encoding="utf-8")
    ok, msg = wc.post_to_gui("test", wait_s=1.0)
    assert ok and "已受理" in msg


def test_main_gui_without_desktop_errors(iso, monkeypatch, capsys):
    """--gui 但桌面版不在跑: 驱动类命令必须明确报错, 而不是静默走本地。"""
    import windoworld_cli as wc
    monkeypatch.setattr(wc, "_runtime_candidates", lambda: [wc.RUNTIME])
    monkeypatch.setenv("WINDOWORLD_GUI", "1")
    assert wc.main(["test"]) == 2
    assert "桌面版没在运行" in capsys.readouterr().out


def test_via_gui_passes_local_commands_through(iso, capsys):
    """status/selfcheck 这类不驱动界面的命令, --gui 下仍走本地执行。"""
    import windoworld_cli as wc
    args = argparse.Namespace(cmd="selfcheck", func=wc.cmd_selfcheck)
    assert wc.via_gui(args, True) is None
    assert "本地直接执行" in capsys.readouterr().out


def test_node_list_and_undo(iso, capsys):
    """node list 列出被自动删除的节点; node undo <序号> 恢复到节点池。"""
    import windoworld_cli as wc
    import proxy_common as pc
    ident = "vless|bad.com|443|u7"
    pc.ban_node(ident, reason="反复连不上")
    assert wc.main(["node", "list"]) == 0
    out = capsys.readouterr().out
    assert "bad.com" in out and "反复连不上" in out
    assert wc.main(["node", "undo", "1"]) == 0
    assert not pc.is_banned(ident)


def test_app_close_command(iso, monkeypatch, capsys):
    """app close <名>: 按映像名结束该应用全部进程 (软件盒「退出」的命令行版)。"""
    import windoworld_cli as wc
    import smart_tools
    fake = {"name": "DemoApp", "exe": r"C:\Program Files\Demo\app.exe"}
    monkeypatch.setattr(smart_tools, "load_apps", lambda: [fake])
    closed = {}
    monkeypatch.setattr(smart_tools, "close_running_app",
                        lambda exe, timeout=8.0: closed.setdefault("exe", exe) and True)
    assert wc.main(["app", "close", "demo"]) == 0
    assert closed.get("exe") == fake["exe"]
    assert "已退出 app.exe" in capsys.readouterr().out


def test_via_gui_app_close(iso, monkeypatch, capsys):
    """--gui app close 也走信箱驱动运行中的桌面版。"""
    import windoworld_cli as wc
    import smart_tools
    fake = {"name": "DemoApp", "exe": r"C:\Program Files\Demo\app.exe"}
    monkeypatch.setattr(smart_tools, "load_apps", lambda: [fake])
    monkeypatch.setattr(wc, "_runtime_candidates", lambda: [wc.RUNTIME])
    (wc.RUNTIME / "gui_ctl.json").write_text('{"enabled": true}', encoding="utf-8")

    def server():
        inbox = wc.RUNTIME / "ctl" / "inbox"
        done = wc.RUNTIME / "ctl" / "done"
        for _ in range(80):
            for f in inbox.glob("*.json"):
                if (done / f.name).exists():
                    continue
                req = json.loads(f.read_text(encoding="utf-8"))
                (done / f.name).write_text(json.dumps(
                    {"ok": True, "msg": "已在界面侧受理: " + req["cmd"]}), encoding="utf-8")
            time.sleep(0.1)

    threading.Thread(target=server, daemon=True).start()
    args = argparse.Namespace(cmd="app", app_cmd="close", name="demo")
    rc = wc.via_gui(args, True)
    assert rc == 0
    assert "close_app" in capsys.readouterr().out
