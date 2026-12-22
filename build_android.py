#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
windoworld 安卓端构建脚本 (不依赖 Gradle, 全离线)
================================================
流程: javac → d8 → aapt2 打包资源 → zip 组装 → apksigner 签名

依赖: Android SDK build-tools + JDK (Android Studio 自带即可)

用法: python build_android.py [--install]
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import zipfile
from pathlib import Path

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass

ROOT = Path(__file__).resolve().parent
APP = ROOT / "android" / "app"
SRC = APP / "src"
RES = APP / "res"
ASSETS = APP / "assets"
LIBS = APP / "libs"
BUILD = ROOT / "android" / "build"
CORE_GZ = ROOT / "android" / "mihomo-arm64.gz"
CORE_BIN = LIBS / "mihomo"

SDK = Path(os.environ.get("LOCALAPPDATA", "")) / "Android" / "Sdk"
BUILD_TOOLS = SDK / "build-tools" / "36.1.0"
ANDROID_JAR = SDK / "platforms" / "android-36" / "android.jar"
JBR = Path(r"C:\Program Files\Android\Android Studio\jbr\bin")


def short_path(p: Path) -> str:
    """aapt2 不支持中文路径, 用 Windows 8.3 短路径绕过。"""
    import ctypes
    buf = ctypes.create_unicode_buffer(1024)
    r = ctypes.windll.kernel32.GetShortPathNameW(str(p), buf, 1024)
    if r and buf.value:
        return buf.value
    return str(p)


def run(cmd: list[str], **kw) -> subprocess.CompletedProcess:
    print("+", " ".join(str(c) for c in cmd)[:160])
    # d8.bat / apksigner.bat 依赖 JAVA_HOME, 这里统一指向 Android Studio 自带 JDK
    env = dict(os.environ)
    env["JAVA_HOME"] = str(JBR.parent)
    env["PATH"] = str(JBR) + os.pathsep + env.get("PATH", "")
    kw.setdefault("env", env)
    r = subprocess.run([str(c) for c in cmd], capture_output=True, text=True,
                       encoding="utf-8", errors="replace", **kw)
    if r.returncode != 0:
        out = (r.stdout or "")[-3000:]
        err = (r.stderr or "")[-3000:]
        sys.stdout.write("STDOUT:\n" + out + "\nSTDERR:\n" + err + "\n")
        sys.stdout.flush()
        raise SystemExit(f"命令失败: {cmd[0]}")
    return r


def ensure_core() -> None:
    """确保 libs/mihomo 存在 (从 gz 解压)。"""
    if CORE_BIN.exists() and CORE_BIN.stat().st_size > 1_000_000:
        print(f"核心已就绪: {CORE_BIN.stat().st_size // 1048576} MB")
        return
    if not CORE_GZ.exists():
        raise SystemExit("缺少 android/mihomo-arm64.gz, 先下载核心")
    import gzip
    with gzip.open(CORE_GZ, "rb") as f:
        data = f.read()
    LIBS.mkdir(parents=True, exist_ok=True)
    CORE_BIN.write_bytes(data)
    print(f"核心已解压: {len(data) // 1048576} MB")


def main() -> int:
    install = "--install" in sys.argv
    for p in (BUILD_TOOLS, ANDROID_JAR, JBR / "javac.exe"):
        if not p.exists():
            raise SystemExit(f"缺少构建工具: {p}")
    ensure_core()

    if BUILD.exists():
        shutil.rmtree(BUILD)
    (BUILD / "classes").mkdir(parents=True)
    (BUILD / "dex").mkdir(parents=True)

    # 1) 编译 Java
    javac = JBR / "javac.exe"
    sources = [str(p) for p in SRC.rglob("*.java")]
    if not sources:
        raise SystemExit("没有 Java 源文件")
    run([javac, "-source", "8", "-target", "8", "-encoding", "UTF-8",
         "-bootclasspath", str(ANDROID_JAR), "-classpath", str(ANDROID_JAR),
         "-d", str(BUILD / "classes")] + sources)
    print(f"编译完成: {len(sources)} 个源文件")

    # 2) d8 转 dex
    classes = list((BUILD / "classes").rglob("*.class"))
    run([BUILD_TOOLS / "d8.bat", "--lib", str(ANDROID_JAR),
         "--output", str(BUILD / "dex"), "--min-api", "24"] + [str(c) for c in classes])
    print("dex 生成完成")

    # 3) aapt2 编译资源 + 链接 (路径走 8.3 短名, 规避中文路径问题)
    res_flat = BUILD / "res.zip"
    run([BUILD_TOOLS / "aapt2.exe", "compile", "--dir", short_path(RES),
         "-o", short_path(res_flat)])
    apk_unsigned = BUILD / "app-unsigned.apk"
    run([BUILD_TOOLS / "aapt2.exe", "link",
         "-o", short_path(apk_unsigned),
         "-I", short_path(ANDROID_JAR),
         "--manifest", short_path(APP / "AndroidManifest.xml"),
         "--min-sdk-version", "24", "--target-sdk-version", "33",
         "--version-code", "1", "--version-name", "1.0",
         "--auto-add-overlay",
         short_path(res_flat)])
    print("资源打包完成")

    # 4) 组装 APK: classes.dex + assets/mihomo + jniLibs/libmihomo.so
    with zipfile.ZipFile(apk_unsigned, "a", zipfile.ZIP_DEFLATED) as z:
        for dex in (BUILD / "dex").glob("*.dex"):
            z.write(dex, dex.name)
        # 核心作为 assets 打进 APK (存储格式, 避免解压失败)
        z.write(CORE_BIN, "assets/mihomo", compress_type=zipfile.ZIP_STORED)
        # 同时作为 native lib 打包 (Android 10+ 只允许执行 nativeLibraryDir 里的二进制)
        native = APP / "jniLibs" / "arm64-v8a" / "libmihomo.so"
        if native.exists():
            z.write(native, "lib/arm64-v8a/libmihomo.so", compress_type=zipfile.ZIP_STORED)
            print("已打包 native 库: lib/arm64-v8a/libmihomo.so")
    print("APK 组装完成 (含核心)")

    # 5) zipalign
    aligned = BUILD / "app-aligned.apk"
    run([BUILD_TOOLS / "zipalign.exe", "-f", "-p", "4", str(apk_unsigned), str(aligned)])

    # 6) 签名
    ks = ROOT / "android" / "windoworld.keystore"
    if not ks.exists():
        run([JBR / "keytool.exe", "-genkeypair", "-keystore", str(ks),
             "-alias", "windoworld", "-keyalg", "RSA", "-keysize", "2048",
             "-validity", "10000", "-storepass", "windoworld",
             "-keypass", "windoworld", "-dname", "CN=windoworld, OU=dev, O=windoworld, C=CN"])
        print("签名证书已生成")
    final = ROOT / "android" / "windoworld.apk"
    run([BUILD_TOOLS / "apksigner.bat", "sign",
         "--ks", str(ks), "--ks-pass", "pass:windoworld",
         "--key-pass", "pass:windoworld", "--ks-key-alias", "windoworld",
         "--out", str(final), str(aligned)])
    print(f"✓ APK 已生成: {final}  ({final.stat().st_size / 1048576:.1f} MB)")

    if install:
        adb = SDK / "platform-tools" / "adb.exe"
        run([adb, "install", "-r", str(final)])
        run([adb, "shell", "am", "start", "-n", "com.windoworld.app/.MainActivity"])
        print("✓ 已安装并启动")
    return 0


if __name__ == "__main__":
    sys.exit(main())
