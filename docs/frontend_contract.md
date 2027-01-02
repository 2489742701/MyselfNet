# 前端 ↔ 后端接口契约（windoworld 代理管家）

> 适用范围：桌面版所有前端（当前：**咖啡豆风格** `gui_coffee.py`；旧多标签界面 `windoworld_gui.App` 为 `--classic` 备用）
> 与将来任何新前端（HTML/WebView 版参考：`docs/frontend-ref/coffee_contract.html`）。
>
> 代码实现：`gui_backend.py`（无头后端 `Backend`）—— 不 import 任何 PySide6 控件；
> 业务仍然全部走 `proxy_common` / `proxy_test` / `smart_tools` / `app_launcher` / `auto_tasks`
> （与命令行 `windoworld_cli.py` 同一套后端，没有第二套业务逻辑）。

```
┌──────────────────────────── 前端层 (只做 点击 / 信号转发 / 状态显示) ────────────────────────────┐
│  gui_coffee.py  (PySide6 咖啡豆)      windoworld_gui.App (--classic 经典界面)      (将来) webview/HTML │
│      │  snapshot() / nodes() / on(事件) / cmd_*()                                                │
└──────┼───────────────────────────────────────────────────────────────────────────────────────────┘
       ▼
┌──────────── 无头后端 gui_backend.Backend（状态机编排, 没有 UI） ─────────────┐
│  忙碌计数 / 测速取消与排队(自动测速保护) / Google 三态探测 / 选线模式 / 手动选线     │
│  / 异步下载测速 / 启动自动化                                                   │
└──────┼──────────────────────────────────────────────────────────────────────┘
       ▼
proxy_common · proxy_test · smart_tools · app_launcher · auto_tasks   (与 CLI 相同的真后端)
```

---

## 1. 设计原则

1. **前端只做三件事**：把点击转成 `cmd_*()`；订阅事件刷新显示；读 `snapshot()` 渲染。
   前端不写业务分支（例如「是否该取消/排队」「哪条线路最优」「Google 是否可达」都由后端说）。
2. **后端无 UI**：`Backend` 不 import PySide6 控件；事件是普通 Python 回调（可在后台线程触发）。
   Qt 前端用 `Signal` 桥接（自动 QueuedConnection → 界面线程）。
3. **契约稳定、前端可换**：只要实现本契约，换掉 `gui_coffee.py` 的视觉/交互不影响后端。
4. **不写死、不 mock**：所有字段来自 state.json / speedtest_results.json / 真探测 / 真子进程。
   参考稿里的 `random` 测速、900ms 模拟、写死节点名在实现中全部删除。

---

## 2. 事件（后端 → 前端）

订阅：`backend.on(event, callback)` / `backend.off(event, callback)`；回调可能在工作线程里被调用。

| 事件 | 负载 | 触发时机 |
|---|---|---|
| `log` | `str` | 一行运行日志（等同于界面上「运行日志」里的一行） |
| `status` | 无 | 任一会影响 `snapshot()` 的状态变了（忙碌/测速进度/Google 结论/线路/系统代理…） |
| `testprog` | `float pct, str text` | 测速进度（0–100，文字如「测速中 1234/2500 任务 已存活 57 个节点」） |
| `speed_done` | `str result_id, dict summary` | 后台**下载**测速完成（summary 见 §5） |
| `msg` | `str` | 需要提醒用户的一句话（前端用 toast / 提示框） |
| `nodes` | 无 | 测速结果/线路列表变了 → 线路弹窗应重读 `nodes()` |

> 约定：前端不要在 `status` 回调里再调用 `refresh_google()`（会回环）；定时由 `backend.tick()` 负责。

---

## 3. 状态快照 `backend.snapshot() -> dict`

每次调用都读最新的 state/结果/探测结论（纯读，不写）。`version` 变更即契约破坏性变更。

```jsonc
{
  "version": 2,
  "core": {
    "running": true,            // 核心在线 (轮询缓存; 3 秒一次, 操作后立刻校正)
    "route": "节点1",            // 核心实际生效的线路 (live_route > state.route > state.best)
    "best": "节点1",             // 最新一轮测速选出的最优 (按当前选线模式)
    "tags": ["G", "H"],         // 当前线路的站点标签
    "delay_ms": 300,             // 当前线路延迟 ms (min(delay_G, delay_H); 没有则 null)
    "speed_mbps": 12.3,          // 当前线路下载速度 (后台测速完成后才有; 否则 null)
    "route_text": "当前线路: 节点1 [G/H] (最新最优: …) ⚠ 最新最优尚未挂载",  // 顶部「当前线路」完整文案
    "stats_text": "谷歌 300ms · GitHub 400ms · 12.3 Mbps · 测于 2026-12-28 09:43:05 · 谷歌通 157 …"
  },
  "google": {
    "verdict": "ok",             // "ok" | "fail" | "timeout" | null(未检测)
    "text": "✓ Google 可达",     // 完整文案 (三态)
    "short": "✓ Google 可达",    // 顶栏短文案: ok / ✗ Google 不可达 / … Google 未确定 / ""
    "hint": "经代理访问 Google 正常 (HTTP 204)",
    "level": "ok"                // "ok" | "fail" | "warn" | "muted"  (前端配色用)
  },
  "system_proxy": {"on": false, "server": "127.0.0.1:7890"},
  "autostart": false,            // 开机自启 (读 app_launcher.status())
  "animation": true,             // 界面动效 (设置里可关; 影响二级菜单居中缩放弹出)
  "mode": {
    "id": "latency",             // "latency"(默认) | "access" | "download"
    "label": "延迟最低",
    "options": [{"id": "latency", "label": "延迟最低"},
                {"id": "access", "label": "访问最快"},
                {"id": "download", "label": "下载最快"}]
  },
  "test": {
    "running": false,            // 延迟测速进行中
    "auto": false,               // true = 启动自动测速 (此时点测速按钮 = 排队, 不是取消)
    "cancellable": false,        // 是否可以取消 (= running)
    "queued": false,             // 已经排队了一轮重测
    "progress": 0.0,             // 0–100
    "text": ""                   // 进度文字
  },
  "speed": {                     // 后台下载测速 (异步, 不阻塞连接/界面, 不改线路)
    "pending": false,            // 后台下载测速线程是否在跑
    "fastest": "节点2",           // 最近一轮最快的节点 (完成后才有)
    "fastest_mbps": 52.1,
    "progress": {                // 下载测速实时进度 (v2 新增; 无任务时为空对象)
      "bytes": 123456,           // 当前节点已下载字节; (-1,total,name)=第 i/total 个节点测完
      "max_bytes": 2097152,      // 本节点目标字节数 (算百分比用)
      "name": "节点2"            // 正在测的节点名
    }
  },
  "traffic": {"up": 10240, "down": 524288},   // v2 新增: 实时网速采样 bytes/s (轮询线程每 2s 采一次; 核心不在线时为 0)
  "fetch": {"running": false},   // 「拉取测速」的抓取阶段是否在跑
  "busy": {"count": 0, "active": false, "label": ""},   // label 如 "启动中…" / "测速中…" / "拉取节点中…"
  "launching": false,            // 「打开 Edge」是否正在启动 (防连点)
  "node_count": 3,               // 可用节点数 (= 线路列表长度上限, 见 nodes())
  "jobs": [                      // v3 新增: 后台任务注册表 (顶栏指示 + 「后台任务」面板)
    {"id": 7, "name": "测速", "desc": "backend-test", "state": "running",
     "progress": 45, "text": "测速中 12/80 任务", "kind": "test"}
  ]                              // state: running|stopping|done|error; kind=test 可经 job_stop 真停
}
```

### 3.1 Google 三态（重要，不允许把「没测出来」当「不可达」）

| verdict | 含义 | UI 应该显示 |
|---|---|---|
| `ok` | 经 7890 访问 Google 204 成功 | ✓ Google 可达（绿） |
| `fail` | **每次都明确失败**（HTTP 状态不对 / 连接被重置 / TLS 失败，重试 1 次后仍如此） | ✗ Google 不可达（红） |
| `timeout` | 探测超时 → **未确定**（不能当不可达、不能据此换线） | … Google 未确定（橘） |
| `null` | 未检测（核心没在跑 / 还没探过） | 不显示 |

后端额外保证：换线路 / 核心停止 / 测速进行中都不会让旧结论或中间态污染显示（探测带序号，
过期结果丢弃；测速期间不发探测）。

### 3.2 选线模式（默认「延迟最低」）

| id | 名称 | 口径（与列表排序、`pick_best` 共用 `proxy_test.result_rank_key`） |
|---|---|---|
| `latency` | 延迟最低（默认） | `min(delay_G, delay_H)` 最小 → 双站优先 → 有速度优先 |
| `access` | 访问最快 | 双站都可用的优先（能访问的站点最多）→ 再比延迟 |
| `download` | 下载最快 | 有速度数据的优先 → `mbps` 高 → 双站 → 延迟；**本轮还没有任何速度数据时退回按延迟选** |

- 测速完成时按 `mode.id` 选最优并挂载；**下载速度不参与 `latency` 选线**。
- 只有用户主动 `cmd_set_mode()`（或已是 `download` 模式时后台速度到手）才会因模式换线路。

### 3.3 线路列表 `backend.nodes(query="", limit=200) -> list[dict]`

```jsonc
[{"name": "节点1", "delay_ms": 300, "site": "谷歌+GitHub", "speed": "52.10 Mbps",
  "current": true}]        // current=True → 这是当前实际生效线路 (界面标 ★)
```
- 只含 `ok` 节点、按身份去重、**按当前选线模式排序**；`query` 为名字子串过滤；`limit` 默认 200。
- 行内 `delay_ms` = min(delay_G, delay_H)；`speed` 无数据时为 `"—"`。
- 扩展字段（列表逐行标注用）：`g_ok`（本轮 Google 可达与否，G 标红/绿）、`dead`（连续失败达阈值 → 停用，置灰「[停]」）、`flap`（近 5 轮绿↔红翻转≥3 次 → 抖动降权，橙色「[抖]」）。
- **封禁（删除语义）**：连续 2 次测速失败的节点自动写入 `ban_nodes.json`，所有来源统一从 `load_proxies()` / `nodes()` 中消失（不参与测速/选线/展示）；与"停用（排末尾、可复活）"分层，只有 `windoworld-cli node list|undo` 能查看和人工恢复。测通不撤销封禁；整轮全灭时不触发删除（防本机网络问题误杀）。

---

## 4. 命令（前端 → 后端）

所有命令**立即返回**（耗时活在 daemon 线程里），结果通过事件 + 之后的 `snapshot()` 体现。

| 命令 | 语义 | 备注 |
|---|---|---|
| `cmd_toggle_power()` | 主电源按钮：核心在跑→`cmd_stop()`；没跑→`cmd_start()` | 前端读 `core.running` 决定按钮文案 |
| `cmd_start()` | 启动/重载核心：`resolve_start_route` 选线 → `write_config/apply_config` → `mount_best` → 三态出网复核 | 忙时拒绝（log 提示） |
| `cmd_stop()` | 关闭系统代理 + 停核心 | |
| `cmd_global(on: bool)` | 开/关 Windows 系统(全局)代理；开启前若核心没跑会先 `cmd_start` 流程 | **是否确认由前端弹框** |
| `cmd_fetch_and_test()` | 「拉取测速」：`fetch_nodes.run_fetch` → 再 `cmd_test(remount=True, force=True)`；测速中再点 = `cmd_test_click()` 语义；抓取中再点忽略 | |
| `cmd_test_click()` | 测速按钮切换语义：没在测→`cmd_test(remount=True)`；在测→自动测速则排队，用户测速则取消 | 与 `cmd_fetch_and_test` 的「点测速中按钮」一致 |
| `cmd_retest_click()` | 「⟳ 重新测速」：`cmd_test(remount=True, force=True)`；在测时同 `cmd_test_click` | |
| `cmd_cancel_test()` | 取消当前测速（线路与结果保持原样） | |
| `cmd_test(remount=True, force=False, auto=False)` | 后台测速：延迟 → 按模式选最优 → 挂载 → 三态复核 → **后台**下载测速 | `auto=True` 启动自动测速（点它=排队） |
| `cmd_set_mode(mode)` | 切选线模式：立刻落盘 `set_select_mode` → `apply_select_mode` 重选并挂载；`download` 缺速度数据时后台补测后重选 | 非法 mode → `msg` + 不改 |
| `cmd_select_node(name)` | 手动选线路：`set_group BEST/PROXY` → state.route(manual)+route_* 实测字段 | 失败只 log，不改 state |
| `cmd_launch_browser(url=None)` | 打开系统浏览器（Edge/Chrome）走代理 = `smart_tools.launch_app`；核心没跑 → `msg`「请先点「开始加速」」 | 防连点：`launching` 期间重复调用忽略 |
| `cmd_apps() -> list[dict]` | 软件盒子列表（`smart_tools.load_apps`：默认 Edge/Chrome + 用户添加的） | 同步返回 |
| `cmd_add_app(name, exe) -> bool` | 添加程序到软件盒子（按文件名自动识别浏览器 → `smart_tools.add_app`） | exe 不存在 → `msg` + False |
| `cmd_remove_app(exe)` | 从软件盒子移除程序（默认浏览器下次会自动回来） | |
| `cmd_launch_app(exe)` | 从软件盒子走代理启动指定程序（与 `cmd_launch_browser` 同一套防连点/前置检查） | |
| `cmd_app_running(exe) -> bool` | 该软件是否在运行（tasklist 按映像名探测） | 同步返回，供「退出」入口显隐 |
| `cmd_close_app(exe)` | 结束该软件全部进程（taskkill 先正常关闭、超时强杀）= 软件盒「✕ 退出」 | 结束当前路由无关；不影响核心 |
| `cmd_update_status() -> dict` | 版本信息：`running`（运行版本）/`installed`（安装目录版本）/`needs_install`/`update_available`/`install_dir` | 设置弹窗版本行 |
| `cmd_install_update()` | 软件内更新：把当前运行的完整文件覆盖安装到 %LOCALAPPDATA%\Programs\windoworld（output/runtime 用户数据保留） | 源码运行 → `msg`「开发模式无需安装」 |
| `cmd_autostart(on)` | 开机自启 | `app_launcher.apply_actions(autostart=)` |
| `cmd_set_animation(on)` | 界面动效开关（默认开） | `save_state({"animation": ...})`，下次打开弹窗生效 |
| `cmd_make_shortcut()` | 创建桌面 + 开始菜单快捷方式 | |
| `cmd_add_custom_routes(text) -> (added, failed)` | 粘贴 URI/订阅 → `proxy_common.add_custom_routes` | 同步返回计数 |
| `startup()` | 启动自动化（数据过期抓取 → 自动测速 → 启动核心 → 定时任务） | 前端窗口显示后调一次（`auto=True`）；首次使用（无测速结果）忙碌文案为「首次初始化中…（抓取节点+全量测速, 最长约15分钟）」 |
| `refresh_google()` | 需要时发起一次 Google 三态探测（有 inflight 去重；线路变/核心停会作废旧结论） | 操作后 / 定时调 |
| `tick()` | 前端定时（约 8 秒）调用：内部就是 `refresh_google()` | |
| `kick_poll()` / `close()` | 唤醒轮询 / 关窗清理（取消测速与后台测速, 停轮询） | |

### 4.1 测速 / 取消 / 排队语义（与之前修过的规则一致）

- 用户测速进行中，再点测速按钮 → **取消**（`test.running=true, test.auto=false` → 按钮显示「✕ 取消测速」）。
- 启动自动测速（`test.auto=true`）期间，点测速按钮 → **不取消**，排队一轮重测（`test.queued`
  → 本轮 `finally` 里立刻接力发起）；按钮显示「⏳ 自动测速中…」。
- 取消后：线路与测速结果保持原样（后端 guarantee）。
- 一轮结束（`test.running=false`）后界面立刻可用，即使后台下载测速还在跑（`speed.pending=true`）。

### 4.2 异步下载测速（连接优先）

1. 延迟测速 → 按 `mode` 选最优 → **先挂载**（连接此时已可用）→ 三态出网复核 → 返回。
2. 随后才在**后台线程**测下载速度（`speed.pending=true`）：只写 `mbps/speed_*` 字段，
   **不碰** route / best / BEST / PROXY 组；每测一个节点前校验 `result_id`，旧轮次永不覆盖新轮次；
   新一轮测速会先叫停旧的；`speed_done` 事件带回 `{"ok","measured","fastest","fastest_mbps","stale","error","result_id"}`。
3. 前端收到 `speed_done`：刷新显示；`mode.id == "download"` 时后端会自动按速度重选并挂载（`status`/`nodes` 事件）。

---

## 5. 封装好的「忙碌 / 排队 / 取消 / 失败」状态对照（前端照此渲染）

| snapshot 片段 | 前端显示 |
|---|---|
| `test.running && !test.auto` | 状态胶囊「● 测速中 N%」/ 按钮「✕ 取消测速」可点 |
| `test.running && test.auto` | 状态胶囊「● 自动测速中…」/ 按钮「⏳ 自动测速中…」可点（=排队） |
| `test.queued` | 日志已有「本轮结束后会立即再测一轮」；按钮保持上面状态 |
| `fetch.running` | 按钮「⏳ 拉取中…」禁用；状态胶囊「● 拉取节点中…」 |
| `busy.active && !test.running` | 按钮禁用；状态胶囊「● {busy.label}」；主按钮文案「启动中…/停止中…/处理中…」 |
| `speed.pending` | 状态胶囊「● 下载测速中…」；日志「✓ 后台下载测速完成: 测了 N 个节点, 最快 …」 |
| `google.level` | ok→绿 / fail→红 / warn→橘 / muted→灰 |
| 失败/异常 | 后端 `log` 里以 `!!` 开头 + `msg` 事件（前端 toast）；不静默 |

---

## 6. 新前端对应关系（参考稿 → 实现）

| 参考稿元素（`前端参考.py` / `前段参考.html`） | 实现（`gui_coffee.py`） | 真实数据来源 |
|---|---|---|
| 顶栏 ⚙ 设置按钮 | `btn_settings` → `open_settings()` | — |
| 状态胶囊 ● 未加速/加速中 | `lbl_status`（也显示 测速中 N% / 自动测速中 / 启动中… / 下载测速中…） | `snapshot()["test"]/["busy"]/["speed"]/["core"]` |
| 中央电源按钮 + 呼吸光环 | `PowerButton`（只读 `core.running` + `busy`） | `cmd_toggle_power()` → `cmd_start/cmd_stop` |
| （新增）Google 三态小标签 | `lbl_google`（可达 / 不可达 / 未确定 / 空） | `snapshot()["google"]`（三态探测） |
| 🌐 全局: 开/关 | `btn_global`（确认框后 `cmd_global(on)`） | `snapshot()["system_proxy"]["on"]` |
| ↻ 拉取测速 / ⏳ 测速中 / ✕ 取消测速 / ⏳ 自动测速中… | `btn_refresh` | `cmd_fetch_and_test()` / `cmd_cancel_test()` |
| （新增）测速进度条 | `prog`（只在 `test.running` 时显示） | `snapshot()["test"]["progress"]` |
| 底部模式条「☕ 当前线路 … ms ›」 | `btn_mode`（`lbl_mode_name` + `lbl_mode_ping`） | `snapshot()["core"]["route"] / ["delay_ms"] / ["tags"]` |
| 线路弹窗（节点列表） | `NodesDialog` 列表（★ 当前，延迟色，速度） | `backend.nodes(query, limit)` |
| （新增）选线模式 3 选 1 | `NodesDialog.mode_buttons` | `snapshot()["mode"]["options"]`, `cmd_set_mode` |
| （新增）搜索 / ⟳ 重新测速 / ＋ 自定义线路 | `ent_search` / `btn_retest` / `btn_custom` | `nodes(query)`, `cmd_retest_click()`, `cmd_add_custom_routes` |
| 设置弹窗：开机自启开关 | `SettingsDialog.btn_autostart` | `cmd_autostart(on)`（真写计划任务） |
| （新增）设置弹窗：界面动效开关 | `SettingsDialog.btn_animation` | `cmd_set_animation(on)`（持久化 state.json） |
| 设置弹窗：创建桌面快捷方式 | `SettingsDialog.btn_shortcut` | `cmd_make_shortcut()` |
| （新增）打开 Edge（走代理） | `SettingsDialog.btn_edge` | `cmd_launch_browser()` |
| （新增）软件盒行 + 软件盒子弹窗 | `btn_apps` / `AppsDialog` | `cmd_apps` / `cmd_add_app` / `cmd_remove_app` / `cmd_launch_app` |
| （新增）软件盒行尾「✕ 退出」 | `AppsDialog._kill_rows`（程序运行中才显示，2s 轮询探活） | `cmd_app_running` / `cmd_close_app`（CLI 对称命令 `app close`） |
| 设置弹窗：运行日志 | `SettingsDialog.txt_log` | `log` 事件流（真实，无 mock） |
| （新增）退出程序 | `SettingsDialog.btn_quit` | `close()` → `backend.close()` |
| mini-toast | `lbl_toast`（`msg` 事件） | `msg` |
| 主题 `DEFAULT_THEME` | `gui_coffee.DEFAULT_THEME` + `apply_theme()` | 同参考稿色值 |

旧界面（`windoworld_gui.App`）保留为 `--classic`，仍用同一套 proxy_common/proxy_test 后端；
新前端默认启用。主题/版式后续要改，只动 `gui_coffee.py`（颜色集中在 `DEFAULT_THEME`）。

---

## 7. HTML 参考版对接（`docs/frontend-ref/coffee_contract.html`）

- 保留参考稿的视觉与结构，但 JS 不再有 `state` mock / `Math.random` / `setTimeout(900)`。
- 只认一个全局桥：

```js
window.WINDOWORLD_CONTRACT = {
  snapshot(): Snapshot,           // 同 §3
  nodes(query, limit): NodeRow[], // 同 §3.3
  command(name, payload): void,   // §4 的命令名 (去掉 cmd_ 前缀亦可), 如 command("set_mode", {mode:"download"})
  onEvent(cb): void               // cb({type:"log"|"status"|...同 §2, ...payload})
}
```
- 没有桥（纯浏览器打开）时页面只显示「未连接后端」，不显示任何假数据；
  将来接 QtWebEngine / WebView / 本地桥（`QWebChannel` 或 `window.chrome.webview.postMessage`）时，
  只需把 `WINDOWORLD_CONTRACT` 四个方法转发到 `gui_backend.Backend` 即可，页面无需再改。

---

## 8. CLI ↔ 界面控制面（有头模式双端一体）

桌面版运行时开启本机控制面（心跳/信箱均在 `runtime/`）：

- 标记/心跳 `runtime/gui_ctl.json`（`enabled` + `pid` + `heartbeat`，原子写、1s 刷新；桌面版退出时置 `enabled=false`）。
- 信箱 `runtime/ctl/inbox/*.json`（投递方原子写）→ 后端轮询线程分派到**既有 `cmd_*`** → 回执 `runtime/ctl/done/<同名>.json`（`{ok, msg, at}`，原子写）。
- CLI 侧：`windoworld-cli --gui <cmd>`（或 `WINDOWORLD_GUI=1`）。驱动类命令（start / stop / test / fetch / route use / app launch）走信箱，由运行中的桌面版执行；只读与本地产物类（status / route list / add / download / serve / install / autostart / shortcut / selfcheck）始终本地执行。桌面版不在跑时驱动类命令明确报错（不静默回退本地，避免两边同时操作核心）。
- 反向同步：`RESULT_FILE` 被外部改写（如 CLI 直接测速）时，后端轮询检测到指纹变化即作废旧节点缓存并刷新界面——前后端共用同一份数据，任一端的结果另一端立即可见。
- 设计约束：CLI 与 GUI **不各写各的盘**；一切状态变更经同一套 `cmd_*` 入口（选线、测速、抓取、启停），规则只有一处实现。
