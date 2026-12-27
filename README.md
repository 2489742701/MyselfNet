# 免费节点自动抓取工具

自动从公开渠道抓取免费代理节点（机场分享），生成可直接导入客户端的订阅文件，并通过 GitHub Actions 全自动定时运行、自动提交更新。

## 数据源

| 源 | 地址 | 说明 |
|---|---|---|
| 1 | `q3dlaxpoaq.github.io/APIs/` | GitHub Pages 直连 API，含 V2rayN（cg0~4.txt）与 Clash（sc0~4.yaml）格式 |
| 2 | `freeclashnode.com` | 论坛每日节点帖，以文章 URL 中的**时间关键字**定位最新文章，再提取 `node.freeclashnode.com/uploads/` 下的订阅文件 |
| 3 | `github.com/Alvin9999-max/fanqiang/wiki` | GitHub wiki 节点页（v2ray / ss / Goflyway 免费账号），节点 URI 直接内嵌在页面正文；付费推广页（Just-My-Socks、V2free机场）不抓 |
| 4 | `mibei77.com` | 每日精选节点文章，节点在正文"二、免费节点数据"的 `aa.mibei77.com` 订阅文件中；以**文章标题日期**做时间校验 |

### 防错机制

- **时间校验**：文章日期从 URL 提取并严格解析，非法日期 / 未来日期 / 超过回溯期（默认 5 天）的一律丢弃，避免抓到错误时间的老帖。
- **广告过滤**：只接受 `/free-node/` 路径下带日期的文章；排除 `/go/` 推广跳转、`paid-subscribe` 机场推荐；订阅链接只信任 `node.freeclashnode.com/uploads/` 域名；"高速机场推荐"等推广段落天然不会被下载。
- **文件缺席处理**：站点每天发布的文件数量不同，返回"温馨提示"错误页的文件按当日不存在跳过，不影响整体运行。
- **wiki 页面解析**：先剥离 `<script>` 数据载荷（其中 URI 含 `\u0026` 转义，直接提取会得到截断的假节点），再反转义 HTML 实体（`&amp;` → `&`），保证 URI 参数完整；不走 `raw.githubusercontent.com`（国内被墙），直接解析 `github.com` 渲染页。
- **mibei77 时间校验**：文章为数字 ID 页，URL 不含日期，改为解析**标题中的日期**（"2026年12月17日免费精选节点…"），非法/未来/超龄文章直接丢弃；机场推广是 `/?golink=` 跳转与官网链接，不匹配 `aa.mibei77.com` 订阅域名，天然过滤。
- **编码修复**：强制 UTF-8 解码（GitHub Pages 会误报 ISO-8859-1，导致 Clash YAML 出现非法字符解析失败）。
- **去重**：按 `协议 + 服务器 + 端口 + 凭据` 四元组去重，同一机场多个账号（共用入口地址、不同 UUID）不会被误杀。

## 输出文件（`output/` 目录）

| 文件 | 用途 |
|---|---|
| `nodes.txt` | 全部节点链接明文（vmess/vless/trojan/ss/ssr/hysteria2/wireguard/anytls/tuic...） |
| `sub_base64.txt` | Base64 订阅，V2rayN / Shadowrocket / NekoBox 直接"从剪贴板导入订阅" |
| `clash.yaml` | 合并去重后的 Clash 完整配置（含 PROXY 手动选择组 + AUTO 自动测速组） |
| `singbox.json` | 合并去重后的 Sing-Box 配置 |
| `report.json` | 本次抓取统计（各源文件数、节点数、时间） |

## GitHub 自动化部署

1. 在 GitHub 新建一个仓库（建议 Private）。
2. 把本目录推送上去：

   ```bash
   git init
   git add -A
   git commit -m "init: 免费节点抓取工具"
   git branch -M main
   git remote add origin https://github.com/<你的用户名>/<仓库名>.git
   git push -u origin main
   ```

3. 无需配置任何 Secret——workflow 使用内置 `GITHUB_TOKEN`（已在 workflow 中声明 `contents: write` 权限）。
4. 之后每天北京时间 08:30 / 20:30 自动抓取，有更新就自动提交到仓库；也可以在 **Actions → Fetch Free Nodes → Run workflow** 手动触发。
5. 客户端订阅链接（把用户名/仓库名替换掉）：

   ```
   https://raw.githubusercontent.com/<用户名>/<仓库名>/main/output/sub_base64.txt
   ```

## 本地运行

```bash
pip install -r requirements.txt
python fetch_nodes.py                # 默认: 回溯 5 天, 最多抓 2 篇最新文章
python fetch_nodes.py --days 10 --max-articles 3 --outdir output
```

| 参数 | 默认 | 说明 |
|---|---|---|
| `--days` | 5 | 论坛文章回溯天数 |
| `--max-articles` | 2 | 最新 N 篇每日节点帖 |
| `--outdir` | output | 输出目录 |

## 电脑端代理管家（本地测速 + 最优线路 + 智能模式）

在节点抓取的基础上新增了一整套本机代理工具，**默认只开本机代理端口，不改系统代理**，避免全局代理把网络弄坏。

| 文件 | 作用 |
|---|---|
| `windoworld_gui.py` | **桌面图形界面（PySide6）**，当前主界面，打包为 `windoworld.exe` |
| `windoworld_cli.py` | 命令行版（`windoworld-cli`），与 GUI 共用同一套后端逻辑 |
| `proxy_gui.py` / `启动代理管家.bat` | 旧版 tkinter 界面（保留备用，与 GUI 行为已对齐） |
| `proxy_common.py` | 公共层：mihomo 核心管理、配置生成、系统代理备份/恢复、mihomo API、线路挂载 |
| `proxy_test.py` | 批量测 Google/GitHub 延迟 + 下载测速，选出最优线路并挂载 |
| `auto_tasks.py` | 全自动任务：定时抓取节点、定时测速并顶替线路 |
| `proxy_on.py` | 启动代理（默认只开 `127.0.0.1:7890`；`--system` 才开全局；`--off` 关全局） |
| `proxy_off.py` | 关系统代理 + 停核心 |
| `smart_tools.py` | 智能模式：应用启动器（只让该应用走代理）、代理下载器（断点续传+自动重试） |
| `uri_to_clash.py` | 把 `nodes.txt` 的 URI 转成 Clash 节点，补齐 clash.yaml 缺的 hysteria2/reality/xhttp/wireguard 等 |
| `selftest_mount.py` | 自检脚本：校验挂载语义、选线规则、状态迁移（45 项断言） |
| `core/mihomo.exe` | 代理核心（首次自动从镜像下载） |

### 线路「真源」规则（重要）

状态文件 `runtime/state.json` 里有两个**互不覆盖**的字段，这是整套逻辑的地基：

| 字段 | 含义 | 谁来写 |
|---|---|---|
| `best` / `best_*` | **最新一轮测速**选出的最优线路 | 只有测速结果能写 |
| `route` / `route_*` | **实际正在跑**的那条线路 | 手动选线 / 测速挂载 / 启动对齐 |

- **手动选线只写 `route`，绝不写 `best`**：手动选过之后，下一轮测速仍然能选出新的最优。
- **「重新测速」= 新的顶替旧的**：测完一律以结果文件里最新选出的最优重新挂载到 BEST/PROXY，不看上一轮挂的是哪条。
- **启动时对齐**：如果最新一轮结果还没挂载过，就用新结果顶替旧线路；已经挂载过则保留用户当前线路（核心与记录不一致时恢复用户线路，恢复失败才回落最新最优）。
- 手动选的线路会在状态里记 `manual: true`，自动挂载会把它清掉 —— 这样「用户手动选的」不会被自动流程悄悄冲掉。

### 界面按钮

- **▶ 启动代理**：启动核心并走最优线路，**只开本机端口 7890，不动系统代理**（浏览器/下载工具手动填 `127.0.0.1:7890` 即可）。
- **🌐 全局代理 开/关**：把 Windows 系统代理切到 `127.0.0.1:7890`。**开启前自动备份原设置**到 `runtime/system_proxy_backup.json`，关闭时原样还原（ProxyServer / ProxyOverride 恢复原值，ProxyEnable 置 0）。建议只在需要时短开。
- **⚡ 测速选最优**：后台并发测全部节点对 Google 204 的延迟，再对前几名做下载实测，按“速度优先、延迟次之”选出最优线路，写入 `runtime/best.json` 并把 mihomo 的 BEST/PROXY 组切过去。
- **■ 关闭代理**：关系统代理并停止核心。

### 智能模式

只让**智能模式里的应用/下载**走代理，系统其它流量保持直连：

- **外网应用（类似手机桌面）**：Edge / Chrome 卡片，点一下用独立配置目录 + `--proxy-server` 启动（不改系统代理）。可点「＋ 添加应用」选任意 exe。
- **地址栏**：输入网址，点「用浏览器打开」。
- **外网下载**：粘贴链接，经代理下载到 `下载/freevpn_downloads`，支持断点续传、自动重试（免费线路常中途断流）。
- **手动选线路**：搜索并切换节点，或点「＋ 添加自定义线路」粘贴自己的 vmess/vless/trojan/ss 链接或订阅地址（支持 base64 订阅），加入后以「自定义·」开头并排在最前。

### 命令行用法

```bash
python proxy_test.py                  # 全量测速 + 下载测速, 选出最优线路
python proxy_test.py --no-speed       # 只测延迟
python proxy_test.py --limit 300      # 只测前 300 个
python proxy_on.py                    # 只开本机代理端口 (推荐)
python proxy_on.py --system           # 同时开全局系统代理
python proxy_on.py --off              # 只关全局系统代理
python proxy_off.py                   # 关系统代理 + 停核心
python smart_tools.py --list          # 列出可用应用
python smart_tools.py --launch edge --url https://www.google.com
python smart_tools.py --download https://example.com/a.zip
python uri_to_clash.py --in output/nodes.txt --out runtime/uri_proxies.json
```

> 说明：当前免费节点对 Google 的可用率不高（实测约 1%~10%，随线路和时段波动），所以测速选优很有必要；`runtime/speedtest_results.json` 记录最新一轮测速结果，`runtime/state.json` 记录 `best`（最新最优）与 `route`（实际生效线路）。

### 命令行版（windoworld-cli）

```bash
windoworld-cli status                # 查看核心状态 / 当前线路 / 最新最优
windoworld-cli start                 # 启动核心并走最优线路
windoworld-cli start --system        # 同时开启系统全局代理
windoworld-cli test                  # 全量测速 + 挂载最优
windoworld-cli route list            # 列出可选线路
windoworld-cli route use <序号|名称> # 手动切线（只改 route，不污染 best）
windoworld-cli fetch                 # 抓取最新节点
windoworld-cli stop                  # 关系统代理 + 停核心
```

## 免责声明

所有节点均来自公开互联网分享，仅供学习测试与临时使用，请勿用于非法用途；免费节点不稳定且存在隐私风险，重要流量请使用付费服务。

## 项目主页 (GitHub Pages)

- 介绍页: https://windoworld.localhost.cc/ (自定义域名, 绑定 GitHub Pages)
- 获取页: https://windoworld.localhost.cc/download.html
- 备用地址: https://2489742701.github.io/MyselfNet/

自定义域名 windoworld.localhost.cc 由 localhost.cc 免费二级域名提供, DNS 为 CNAME -> 2489742701.github.io。


## 全自动任务 + 桌面打包

- `auto_tasks.py`: 启动时检查数据新鲜度（超过 12 小时自动抓取）；每天 08:00 自动抓取；每 6 小时自动测速选最优。配置在 `runtime/auto_tasks.json`。
- `windoworld_gui.spec`（桌面版，PySide6）+ `python -m PyInstaller --noconfirm --clean windoworld_gui.spec` → `dist/windoworld/windoworld.exe`（onedir 模式，比单文件稳定）。
- `windoworld_cli.spec` → `dist/windoworld-cli/windoworld-cli.exe`（命令行版，与 GUI 共用后端）。
- `windoworld.spec` 是旧 tkinter 界面的打包配置（保留备用）。
- `python selftest_mount.py` → 自检 45 项，验证挂载语义 / 选线规则 / 状态迁移，改完代码先跑它。
- `release/windoworld/` 是整理好的发布目录：exe + `output/`（节点数据）+ `core/mihomo.exe` + `runtime/`。桌面 `windoworld.bat` 直接启动它。
- 手动选线路列表按延迟升序，绿(≤1000ms)/黄(≤2500ms)/红(>2500ms)，连不上的节点不显示；测速判定失效的节点写入 `runtime/dead_nodes.json`，24 小时内自动剔除。
