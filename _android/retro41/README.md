# Retro41 — Android 4.1 (API16) 全局 VPN PoC

> **排障总账见 [docs/问题与踩坑记录.md](docs/问题与踩坑记录.md)**：未解问题清单、已闭环坑（现象→根因→修法）、环境血泪与验收命令。

目标：**手机独立工作**——不依赖 PC 中转，在手机本机上把全机流量经节点池的代理协议送出。

## 链路（全部实测通过）

```
App「连接 VPN」
  → VpnService 建 tun0 (10.111.0.2/24, 默认路由 0.0.0.0/0, DNS 10.0.2.3)
  → tun2socks (BadVPN 1.999.130) 把全机 TCP 灌进本机 SOCKS 127.0.0.1:10808
  → sing-box 1.12.4 (socks 入站 + anytls/vless/vmess 出站, 见 assets/node.json)
  → 节点服务器出网
```

防自环用 Android 4.x 原生机制 **`VpnService.protect(int)`**（AOSP android-4.1.1_r1 就有）：
sing-box outbound 配 `protect_path`，每次拨号前把 fd 经 SCM_RIGHTS 发到 unix socket，
App 侧 `jni/TunnelNative.c::protectListen()` 建**文件系统命名空间**监听 socket
（`LocalServerSocket(String)` 只能建 abstract 命名空间，对不上 C 端 sun_path），
Java 收 fd → `protect(fd)` → 回写 1 字节回执。

## 构建

环境：Windows + Android Studio JBR + NDK r21d（本地为 junction `C:\AndroidTools\ndk21`）。

1. 内核二进制放入 `app/src/main/assets/`（**不入库**，体积约 32MB×2）：
   - `singbox_x86` / `singbox_armv7`：Go 1.23.4 + NDK r21d clang 交叉编译 sing-box v1.12.4，
     `GOOS=android GOARCH=386/arm` + `-ldflags "-extld=<clang>"`（参考 `../tools/build_sb*.bat`
     与 `.github/workflows/build-android-legacy.yml`）。
   - `tun2socks_x86` / `tun2socks_armv7`：提取自 shadowsocks-android v2.10.8 APK
     （assets/x86 与 armeabi-v7a，BadVPN tun2socks 1.999.130）。
2. `libtunnative.so`（JNI 桥）已在 `app/src/main/jniLibs/{x86,armeabi-v7a}/`，
   源码 `app/src/main/jni/TunnelNative.c`；重编命令见下。
3. `gradle :app:assembleDebug` → 装机。

```bat
set TMP=C:\AndroidTools\tools\gotmp&& set TMPDIR=%TMP%
C:\AndroidTools\ndk21\toolchains\llvm\prebuilt\windows-x86_64\bin\clang.exe ^
  --target=i686-none-linux-android16 -shared -fPIC -O2 ^
  -o app\src\main\jniLibs\x86\libtunnative.so app\src\main\jni\TunnelNative.c -llog
REM armv7: --target=armv7a-linux-androideabi16 -march=armv7-a ... jniLibs\armeabi-v7a\
```

## 已知边界（诚实记录）

- **该 anytls 节点 (62.210.15.193:55001) 对 google.com/generate_204 超时不可达**
  （PC 端扫描同结论：CF/Google 系对该线路 403/502）；example.com / github.com 可用。
  属节点能力，换节点即可，非链路缺陷。
- Android 4.1 模拟器 `ip rule` 无 per-UID fwmark 规则 ⇒ sing-tun 的
  `auto_detect_interface` 必然 ErrNoRoute，配置中 route 留空，防自环全交 protect。
- `SO_BINDTODEVICE` / `bind_interface` 在 app uid 下 EPERM，不要走。
- tun2socks 选项只认 `--opt value` 分写；fd 交付必须走 `--sock-path` 绝对路径。
