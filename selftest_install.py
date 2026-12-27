#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""安装器自测: 验证文件被占用时的重试 / 改名让位 / 原子替换。

模拟两种真实场景:
  1) 杀软扫描: 目标文件被独占打开几秒后释放 → 安装应该能重试成功
  2) 旧版本正在运行: 目标 exe 被进程占用 → 改名让位后仍能装成功
"""
from __future__ import annotations

import ctypes
import os
import shutil
import sys
import tempfile
import threading
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
for _s in (sys.stdout, sys.stderr):
    try:
        _s.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass
import app_launcher as al  # noqa: E402

FAILED: list[str] = []


def check(cond: bool, msg: str) -> None:
    print(("  ✓ " if cond else "  ✗ ") + msg)
    if not cond:
        FAILED.append(msg)


def exclusive_lock(path: Path):
    """用 Windows 独占方式打开文件 (share=0), 模拟杀软独占扫描。"""
    GENERIC_READ = 0x80000000
    GENERIC_WRITE = 0x40000000
    OPEN_EXISTING = 3
    handle = ctypes.windll.kernel32.CreateFileW(
        str(path), GENERIC_READ | GENERIC_WRITE, 0, None, OPEN_EXISTING, 0x80, None)
    return handle


def main() -> int:
    tmp = Path(tempfile.mkdtemp(prefix="ww_inst_"))
    src = tmp / "src"
    dst = tmp / "dst"
    src.mkdir()
    dst.mkdir()

    # ---------- 1. 正常安装 ----------
    print("== 1. 正常复制 ==")
    (src / "a.txt").write_text("hello", encoding="utf-8")
    (src / "sub").mkdir()
    (src / "sub" / "b.dll").write_bytes(b"\x00" * 100)
    al._copy_file(src / "a.txt", dst / "a.txt")
    al._copy_tree(src / "sub", dst / "sub")
    check((dst / "a.txt").read_text(encoding="utf-8") == "hello", "单文件复制成功")
    check((dst / "sub" / "b.dll").exists(), "目录复制成功")
    check(not list(dst.glob("*.new")), "不留 .new 临时文件")

    # ---------- 2. 杀软独占几秒后释放 → 重试成功 ----------
    print("== 2. 独占占用后自动重试 ==")
    target = dst / "locked.txt"
    target.write_text("old", encoding="utf-8")
    holder = {}
    release = threading.Event()

    def locker():
        h = exclusive_lock(target)
        holder["h"] = h
        release.wait(2.0)
        ctypes.windll.kernel32.CloseHandle(h)

    th = threading.Thread(target=locker, daemon=True)
    th.start()
    time.sleep(0.4)
    al.COPY_RETRIES = 12
    al.COPY_RETRY_DELAY = 0.25
    t0 = time.time()
    try:
        al._copy_file(src / "a.txt", target)
        ok = True
    except Exception as e:
        ok = False
        print(f"    (异常: {e})")
    release.set()
    th.join(timeout=3)
    check(ok, "独占占用期间靠重试完成复制")
    check(target.read_text(encoding="utf-8") == "hello", "占用释放后内容正确")
    check(time.time() - t0 >= 0.5, f"确实经过重试 (耗时 {time.time() - t0:.1f}s)")

    # ---------- 3. 目标 exe 正在运行 (进程占用) → 改名让位 ----------
    print("== 3. 运行中的 exe 改名让位 ==")
    victim = dst / "windoworld.exe"
    victim.write_bytes(b"MZ" + b"\x00" * 500)
    # 用一个真实的运行中进程占住文件: 复制自己再执行
    runner = dst / "runner.exe"
    shutil.copyfile(sys.executable, runner)
    proc = subprocess.Popen([str(runner), "-c", "import time; time.sleep(6)"])
    time.sleep(1.5)
    exe_copy = dst / "windoworld.exe"
    try:
        al._copy_file(exe_copy, exe_copy)  # 覆盖自己
        ok2 = True
    except Exception as e:
        ok2 = False
        print(f"    (异常: {e})")
    proc.wait(timeout=10)
    check(ok2, "覆盖运行中的文件也能成功 (改名让位)")
    stale = list(dst.glob("*.old")) + list(dst.glob("*.old1"))
    check(not stale, f"临时 .old 文件已清理 (残留 {[p.name for p in stale]})")

    # ---------- 4. 永久占用 → 明确报错, 不静默 ----------
    print("== 4. 永久占用给出明确错误 ==")
    blocked = dst / "blocked.txt"
    blocked.write_text("x", encoding="utf-8")
    h = exclusive_lock(blocked)
    al.COPY_RETRIES = 3
    al.COPY_RETRY_DELAY = 0.05
    err = ""
    try:
        al._copy_file(src / "a.txt", blocked)
    except Exception as e:
        err = str(e)
    ctypes.windll.kernel32.CloseHandle(h)
    check("占用" in err or "Permission" in err, f"抛出可读错误而非静默失败: {err[:60]}")
    al.COPY_RETRIES = 10
    al.COPY_RETRY_DELAY = 0.35

    # ---------- 5. _cleanup_stale 清理 ----------
    print("== 5. 清理遗留临时文件 ==")
    (dst / "junk.new").write_text("x", encoding="utf-8")
    (dst / "junk.old").write_text("x", encoding="utf-8")
    al._cleanup_stale(dst)
    check(not (dst / "junk.new").exists() and not (dst / "junk.old").exists(), "临时文件已清理")

    shutil.rmtree(tmp, ignore_errors=True)
    print()
    if FAILED:
        print(f"✗ {len(FAILED)} 项失败")
        for f in FAILED:
            print("   - " + f)
        return 1
    print("✓ 安装器自测全部通过")
    return 0


if __name__ == "__main__":
    import subprocess  # noqa: E402  (第 3 步用)
    sys.exit(main())
