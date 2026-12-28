# freevpn 测试套件（聚焦：网络测速 / 节点切换 / 前端点击 / Edge 启动）

只围绕用户报障的两块：**网络（测速→选优→挂载→切换→出网检查）** 与
**前端点击切换（测速按钮、重新测速、刷新、Edge 卡片）**。不跑抓取、Android、
安装器等无关模块。

## 一键运行

```bash
# 在项目根目录
python -m pip install pytest requests PyYAML PySide6-Essentials
python -m pytest
```

* `pytest.ini` 已设置 `testpaths=tests`，默认 `-m "not live"`，所以 `python -m pytest`
  只会跑本套件，且不访问外网、不改动真实 `runtime/`、不启动真实 mihomo。
* Windows 无桌面会话时 Qt 用离屏模式（`conftest.py` 自动设置 `QT_QPA_PLATFORM=offscreen`）。
* 没有安装 PySide6 的机器/CI：三个 GUI 测试模块会自动 skip（`pytest.importorskip`），
  纯网络与 CLI 用例照常运行。

### 真实网络探测（可选、手动）

```bash
python -m pytest -m live tests/test_live_network.py
```

只做只读探测（经本机 `127.0.0.1:7890` 请求 Google `generate_204`），本机没有代理在
监听时直接跳过；不会启动/停止核心、不会改系统代理或任何系统设置。

## 文件

| 文件 | 内容 |
|---|---|
| `fake_mihomo.py` | `FakeCore`：在 `requests` 层顶替 mihomo 控制 API（`/version`、`/proxies/{name}/delay`、`/proxies/{group}`、`/configs?force=true`）与 7890/7891 代理端口；任何未识别 URL 直接报错，保证不会访问外网 |
| `conftest.py` | `iso`（把全部运行时路径映射到 tmp 目录）、`core`（安装 FakeCore）、`fake_proxies`、离屏 `qapp`、`no_modal`（拦掉会阻塞的 QMessageBox）、`app`（离屏主窗口） |
| `test_network_speedtest.py` | 选线模式（默认「延迟最低」不按速度选；access/download 口径；`select_mode` 存取与校验；`apply_select_mode` 换线；`rank_candidates` 按模式）、首轮挂载 / **第二轮切到新最优** / 同名也重挂 / 挂载被拒可重试 / 全灭不清历史 / 脏 delay 清洗 / ok 计数、**延迟阶段先挂载 + 下载测速后台异步（不阻塞、不改线路、旧轮次不覆盖新轮次、可取消、单飞）**、**出网复核三态**（fail→换线；timeout→不换线且不宣称不可达；GitHub 限流不误判；探测重试计数）、`remount_latest_best`、`resolve_start_route`、401 用 state secret 重试、核心 secret 不匹配重建、`detect_foreign_core` |
| `test_gui_clicks.py` | 离屏 Qt 真实点击：首次点击、**二次点击切换**、连点=取消不叠加（用户发起的测速）、**启动自动测速期间点击=排队重测而不是取消**、异常不锁死、重新测速 force 重挂、测速中点重测=取消、刷新状态不重测但更新 Google 标签、测速后真实出网复核自动换线（全候选不通如实报不可达）、启动代理走共用 failover、列表 ★ 跟随实际线路、刷新不改写 state、Edge 启动（缓存过期仍可拉起 / 核心真没跑才拦 / 连点只拉起一次） |
| `test_gui_display.py` | 界面显示同步：测速 / 重新测速完成后顶部「当前线路」、列表 ★、行延迟、顶部统计立刻反映本轮结果；后台 3 秒轮询缓存滞后也不能压住刚完成的新结果 |
| `test_desktop_launch.py` | Edge 命令行参数与只拉起一次、`tasklist`/`taskkill` 全部带 `CREATE_NO_WINDOW`、轮询 0.4s 次数、AST 扫描桌面版可达的 subprocess 调用是否都带 flag、点 Edge 卡片端到端、**GUI 单实例命名互斥量** |
| `test_cli_desktop_parity.py` | CLI `test` 与桌面版点测速选出同一条最优；CLI `start` 与桌面版启动代理共用 `resolve_start_route`；CLI 启动应用自动拉起核心 vs 桌面版现查核心状态；**CLI `test` 真实出网复核换线、CLI `start` 检测到其它副本核心时的告警** |
| `test_gui_buttons.py` | 按钮行为矩阵：测速三态与禁用矩阵、关闭代理、抓取成败、使用选中节点、添加线路对话框、下载/取消、全局代理询问、开机自启、快捷方式、浏览器打开、应用卡片、搜索防抖 |
| `test_gui_presenter.py` | 无 Qt 显示计算层口径单测：当前线路优先级、手动线路标签/延迟不张冠李戴、脏 delay 清洗、行过滤/去重/排序/★ |
| `test_gui_reachability_modes.py` | 本轮新增：Google 三态标签（可达 / 明确不可达 / 探测超时未确定）、过期探测不覆盖新线路、核心停清空 + 迟到结果作废、测速期间不探测、选线模式下拉框切换并挂载（延迟最低 / 访问最快 / 下载最快）、下拉框与 state 同步、后台下载测速不阻塞 UI 且不改线路、download 模式后台速度到手后自动换线、后台测速未完时再点测速按新一轮选线、手动选节点写 route_* 且顶部统计跟随、忙碌时下拉框禁用 |
| `test_packaging_ssl.py` | 打包自检：`ssl_available()` 为真、`app_launcher.selfcheck()` / `--selfcheck` 输出 https ok、CLI `selfcheck` 子命令、两个 spec 必须 `binaries=_own_openssl_dlls()`（防止 PATH 上 Git 的同名 OpenSSL DLL 再被收进 GUI 包） |
| `test_gui_coffee.py` | 新前端（咖啡豆 `gui_coffee`）+ 无头后端（`gui_backend`）契约测试（16 条）：snapshot 字段/模式枚举/契约文档同步、三种模式选项、`cmd_*` 全部存在；无 mock 源码扫描（无 random/假节点名）；状态胶囊与按钮文案（未加速/加速中/测速中%/自动测速中/启动中/取消测速/请稍候）；当前线路+延迟显示；Google 三态（可达/明确不可达/超时未确定/未检测）；电源/全局（确认框）/拉取测速（真抓取→测速→按延迟最低挂载）；测速中再点=取消（文案变「✕ 取消测速」）；自动测速中再点=排队；线路弹窗真实行（★ 当前）+ 点行切线路 + 模式 3 选 1 切线路 + 搜索/重新测速/自定义线路；设置弹窗（开机自启开关 / 快捷方式 / 打开 Edge 防连点+核心未跑提示 / 真实日志 / toast）|
| `test_live_network.py` | 真实网络探测，`live` 标记，默认不选中 |

## 相关文档

- 前端 ↔ 后端接口契约：`docs/frontend_contract.md`（`Backend.snapshot()` 字段 / 事件 / `cmd_*` 命令 / 三种选线模式 / Google 三态）
- 前端参考稿：`docs/frontend-ref/`（原始两份 + 对接契约的 `coffee_contract.html`）

## 设计约定

* 业务代码全部走真的：`proxy_common` 的 API/挂载/状态、`proxy_test.run_test` 全流程、
  `windoworld_gui` 的按钮槽与线程、`windoworld_cli` 的真实命令入口。
* 只 mock 网络传输（`requests.get/put`）与子进程（`subprocess.run/Popen`），并断言
  调用次数与 `creationflags`。
* 所有状态文件都在 pytest 的 tmp 目录，不碰仓库/安装目录的 `runtime/`。
* 当前共 123 条用例（1 条 live 默认不选中）；最近一次本地结果：`123 passed, 1 deselected`（连跑 3 次一致）。

## 界面截图证据（真实窗口）

```bash
python _make_ui_shots.py            # 真实 Qt 平台；无桌面会话时加 --offscreen
```

在 `tests/shots/` 下产出四张图 + `summary.json`：首次测速、翻转网络后「重新测速」
（顶部线路与 ★ 应变成本轮最优）、搜索、日志页。用来肉眼核对「重新测速完却显示旧的」
这类问题，脚本自身也输出 PASS/FAIL 判定。网络层同样由 `FakeCore` 顶替，不动真实环境。