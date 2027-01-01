# -*- coding: utf-8 -*-
"""核对 App 与其 fork 出的内核进程 uid —— 验证「正式运行不需要 root」。"""
import re
import subprocess

ADB = r"C:\Users\li\AppData\Local\Android\Sdk\platform-tools\adb.exe"


def sh(cmd):
    return subprocess.run([ADB, "shell", cmd], capture_output=True,
                          text=True).stdout


def uid_of(pid):
    st = sh("cat /proc/" + pid + "/status")
    m = re.search(r"^Uid:\s+(\d+)", st, re.M)
    return m.group(1) if m else "?"


out = sh("ls /proc")
rows = []
for pid in [l for l in out.splitlines() if l.isdigit()]:
    c = sh("cat /proc/" + pid + "/cmdline").replace("\0", " ").strip()
    if "singbox" in c or "tun2socks" in c:
        rows.append((pid, uid_of(pid), c[:56]))
    elif "retro41" in c:
        rows.append((pid, uid_of(pid), "APP " + c[:48]))
print("pid     uid    cmd")
for r in sorted(rows, key=lambda x: x[1]):
    print("%-7s %-6s %s" % r)
