# Android 4.1/4.4 旧机 · 全局 VPN（Retro41）— 导航入口

> 目标：让旧安卓手机**独立**跑节点池出站（不依赖 PC）。工程在 `_android/retro41/`，主要维护分支 `android-retro41`。

## 文档

- **总账（先读这个）**：[`_android/retro41/docs/问题与踩坑记录.md`](../_android/retro41/docs/问题与踩坑记录.md)
  未解问题清单、已闭环坑表（现象→根因→修法→证据）、环境血泪、复现验收命令。
- **工程说明**：[`_android/retro41/README.md`](../_android/retro41/README.md)（链路、构建、资产来源）。
- **排障环境速查**：模拟器启动 `wmic process call create "...emulator.exe -avd api16_x86"`；自动化测试 `adb shell am broadcast -a com.windoworld.retro41.RUN_TEST`。

## 现状一句话

Google generate_204=204 / example.com=200 / 国内白名单（百度）直连=200 稳定通过；正式运行不需要 root。已知边界见总账 §1（bing 系在当前模拟器链路下 TLS 被必应边缘拒绝，待真机复验）。
