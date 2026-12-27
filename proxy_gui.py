#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
免费节点代理管家 (桌面 GUI)
==========================
按钮:
  · 启动代理       —— 只开本机代理端口 127.0.0.1:7890, 不动系统代理 (默认, 最安全)
  · 全局代理 开/关 —— 修改 Windows 系统代理 (开启前自动备份原设置, 可一键恢复)
  · 测速选最优     —— 后台测试全部节点, 选出 Google 最快且能下载的线路
  · 关闭代理       —— 关系统代理 + 停核心

智能模式 (独立页面):
  · 外网应用/浏览器: 点卡片启动 Edge/Chrome 或自己添加的应用, 只有它走代理
  · 外网下载: 粘贴链接, 经代理下载到 Downloads/freevpn_downloads
  · 手动选线: 搜索节点并切换 (自己指定走哪条线路)

用法: python proxy_gui.py
"""

from __future__ import annotations

import json
import queue
import subprocess
import sys
import threading
import time
import tkinter as tk
from pathlib import Path
from tkinter import filedialog, messagebox, ttk

from proxy_common import (
    MIXED_PORT, ROOT, RUNTIME, RESULT_FILE, BEST_FILE, as_delay, core_running,
    get_system_proxy,
    load_proxies, load_state, log, set_group, set_system_proxy, start_core, stop_core,
    check_google_via_proxy, apply_config, write_config, api_get, add_custom_routes,
    proxy_identity, run_fetch, data_age_hours, save_state,
)
import smart_tools

try:
    sys.stdout.reconfigure(encoding="utf-8")
except Exception:
    pass

# ---------------------------------------------------------------- 主题
BG = "#12141a"
PANEL = "#1b1e26"
PANEL2 = "#232733"
FG = "#e8eaf0"
MUTED = "#8b93a7"
ACCENT = "#4f8cff"
GREEN = "#2ecc71"
RED = "#ff5c5c"
ORANGE = "#f5a623"
FONT = ("Microsoft YaHei UI", 10)
FONT_B = ("Microsoft YaHei UI", 10, "bold")
FONT_T = ("Microsoft YaHei UI", 13, "bold")
FONT_S = ("Microsoft YaHei UI", 9)
FONT_BIG = ("Microsoft YaHei UI", 24, "bold")

# 延迟分段阈值 (毫秒): ≤FAST_MS 绿色(优), ≤OK_MS 黄色(中), 超过 红色(慢)
FAST_MS = 1000
OK_MS = 2500


class App(tk.Tk):
    def __init__(self):
        super().__init__()
        self.title("windoworld 代理管家")
        self.geometry("980x700")
        self.minsize(900, 620)
        self.configure(bg=BG)
        self._q: queue.Queue = queue.Queue()
        self._busy = False
        self._procs: list[subprocess.Popen] = []
        self._selected_node = ""
        self._scheduler = None
        self._build()
        self.after(120, self._poll_queue)
        self.after(200, self.refresh_status)
        self.after(600, self._startup_auto)
        self.protocol("WM_DELETE_WINDOW", self.on_close)

    # ------------------------------------------------------------ 启动自动化
    def _startup_auto(self):
        """启动时全自动: 数据过期就抓取 → 自动启动核心走最优线路 → 定时任务。"""
        def work():
            try:
                from auto_tasks import AutoScheduler, ensure_fresh
                fetched = ensure_fresh()
                if fetched:
                    self._q.put(("log", "✓ 启动时已自动抓取最新节点"))
                    self._q.put(("nodes", None))
                    self._q.put(("status", None))
                # 自动启动核心 (只开本机端口, 不动系统代理)
                if not core_running():
                    proxies = load_proxies()
                    if proxies:
                        st = load_state()
                        names = [p["name"] for p in proxies]
                        best = st.get("best") if st.get("best") in names else names[0]
                        write_config(proxies, best)
                        if apply_config():
                            set_group("BEST", best)
                            set_group("PROXY", "BEST")
                            self._q.put(("log", f"✓ 已自动启动代理 127.0.0.1:{MIXED_PORT}  线路: {best}"))
                        else:
                            self._q.put(("log", "!! 自动启动核心失败"))
                self._scheduler = AutoScheduler(log_fn=lambda m: self._q.put(("log", m)))
                self._scheduler.start()
                self._q.put(("log", "自动任务已启动: 每天 08:00 抓取, 每 6 小时测速"))
                self._q.put(("status", None))
            except Exception as e:
                self._q.put(("log", f"自动任务启动失败: {type(e).__name__}: {e}"))
        threading.Thread(target=work, daemon=True, name="startup-auto").start()

    # ------------------------------------------------------------ 构建界面
    def _build(self):
        # 顶部标题栏
        top = tk.Frame(self, bg=BG)
        top.pack(fill="x", padx=18, pady=(14, 4))
        tk.Label(top, text="免费节点代理管家", font=FONT_T, bg=BG, fg=FG).pack(side="left")
        self.lbl_core = tk.Label(top, text="● 核心未启动", font=FONT_S, bg=BG, fg=MUTED)
        self.lbl_core.pack(side="right")

        # 状态卡
        card = tk.Frame(self, bg=PANEL, highlightthickness=0)
        card.pack(fill="x", padx=18, pady=8)
        inner = tk.Frame(card, bg=PANEL)
        inner.pack(fill="x", padx=16, pady=12)

        self.lbl_route = tk.Label(inner, text="当前线路: —", font=FONT_B, bg=PANEL, fg=FG,
                                  anchor="w", justify="left")
        self.lbl_route.grid(row=0, column=0, sticky="w")
        self.lbl_stats = tk.Label(inner, text="", font=FONT_S, bg=PANEL, fg=MUTED, anchor="w")
        self.lbl_stats.grid(row=1, column=0, sticky="w", pady=(4, 0))
        self.lbl_google = tk.Label(inner, text="", font=FONT_S, bg=PANEL, fg=MUTED, anchor="e")
        self.lbl_google.grid(row=0, column=1, rowspan=2, sticky="e")
        inner.grid_columnconfigure(0, weight=1)

        # 主按钮行
        btns = tk.Frame(self, bg=BG)
        btns.pack(fill="x", padx=18, pady=(2, 8))
        self.btn_start = self._btn(btns, "▶ 启动代理", self.on_start, ACCENT)
        self.btn_start.pack(side="left")
        self.btn_global = self._btn(btns, "🌐 全局代理: 关", self.on_toggle_global, PANEL2)
        self.btn_global.pack(side="left", padx=8)
        self.btn_test = self._btn(btns, "⚡ 测速选最优", self.on_test, PANEL2)
        self.btn_test.pack(side="left")
        self.btn_fetch = self._btn(btns, "⬇ 抓取节点", self.on_fetch, PANEL2)
        self.btn_fetch.pack(side="left", padx=8)
        self.btn_off = self._btn(btns, "■ 关闭代理", self.on_off, PANEL2)
        self.btn_off.pack(side="left", padx=8)

        # 测速进度条 (无阻塞后台运行)
        self.test_bar = ttk.Progressbar(self, mode="determinate", maximum=100)
        self.test_bar.pack(fill="x", padx=18, pady=(0, 2))
        self.lbl_test = tk.Label(self, text="", font=FONT_S, bg=BG, fg=MUTED, anchor="w")
        self.lbl_test.pack(fill="x", padx=18, pady=(0, 4))

        # 标签页
        style = ttk.Style(self)
        style.theme_use("clam")
        style.configure("TNotebook", background=BG, borderwidth=0, tabmargins=(0, 0, 0, 0))
        style.configure("TNotebook.Tab", background=PANEL, foreground=MUTED, padding=(18, 8),
                        font=FONT, borderwidth=0, focuscolor=PANEL)
        style.map("TNotebook.Tab",
                  background=[("selected", PANEL2), ("active", PANEL2)],
                  foreground=[("selected", FG), ("active", FG)],
                  lightcolor=[("selected", PANEL2)], darkcolor=[("selected", PANEL2)])
        style.configure("Horizontal.TProgressbar", troughcolor=PANEL2, background=ACCENT,
                        bordercolor=PANEL2, lightcolor=ACCENT, darkcolor=ACCENT,
                        thickness=8)
        self.nb = ttk.Notebook(self)
        self.nb.pack(fill="both", expand=True, padx=18, pady=(0, 10))
        self.tab_smart = tk.Frame(self.nb, bg=PANEL)
        self.tab_route = tk.Frame(self.nb, bg=PANEL)
        self.tab_log = tk.Frame(self.nb, bg=PANEL)
        self.nb.add(self.tab_smart, text="  智能模式  ")
        self.nb.add(self.tab_route, text="  手动选线路  ")
        self.nb.add(self.tab_log, text="  运行日志  ")
        self._build_smart()
        self._build_route()
        self._build_log()

        # 底部: 系统集成 (快捷方式 / 开机自启), 只在桌面端出现
        foot = tk.Frame(self, bg=BG)
        foot.pack(fill="x", padx=18, pady=(0, 10))
        self.var_autostart = tk.BooleanVar(value=False)
        self.chk_autostart = tk.Checkbutton(
            foot, text="开机自启", variable=self.var_autostart,
            command=self.on_toggle_autostart, font=FONT_S, bg=BG, fg=FG,
            selectcolor=PANEL2, activebackground=BG, activeforeground=FG,
            bd=0, highlightthickness=0, cursor="hand2")
        self.chk_autostart.pack(side="left")
        self._btn(foot, "🖥 桌面快捷方式", self.on_make_shortcut, PANEL2).pack(side="left", padx=10)
        self.lbl_app = tk.Label(foot, text="", font=FONT_S, bg=BG, fg=MUTED)
        self.lbl_app.pack(side="right")
        self._refresh_app_status()

    def _btn(self, parent, text, cmd, color, fg=FG):
        b = tk.Button(parent, text=text, command=cmd, bg=color, fg=fg, font=FONT_B,
                      relief="flat", bd=0, padx=16, pady=8, cursor="hand2",
                      activebackground=color, activeforeground=fg)
        return b

    # ------------------------------------------------------------ 智能模式
    def _build_smart(self):
        f = self.tab_smart
        tk.Label(f, text="智能模式 · 只有这里的应用和下载走代理，系统其它流量直连",
                 font=FONT_S, bg=PANEL, fg=MUTED).pack(anchor="w", padx=16, pady=(12, 2))

        # 地址栏
        bar = tk.Frame(f, bg=PANEL)
        bar.pack(fill="x", padx=16, pady=(6, 10))
        tk.Label(bar, text="🌐", font=("Segoe UI Emoji", 13), bg=PANEL, fg=FG).pack(side="left")
        self.ent_url = tk.Entry(bar, font=FONT, bg=PANEL2, fg=FG, insertbackground=FG,
                                relief="flat", bd=0)
        self.ent_url.insert(0, "https://www.google.com")
        self.ent_url.pack(side="left", fill="x", expand=True, padx=(8, 8), ipady=6)
        self.ent_url.bind("<Return>", lambda e: self.on_open_url())
        self._btn(bar, "用浏览器打开", self.on_open_url, ACCENT).pack(side="left")

        # 应用卡片区 (像手机桌面)
        tk.Label(f, text="外网应用（点一下，只让这个应用走代理；浏览器用你原来的配置，启动前会自动关闭已开的浏览器）",
                 font=FONT_S, bg=PANEL, fg=MUTED).pack(anchor="w", padx=16, pady=(4, 6))
        self.app_grid = tk.Frame(f, bg=PANEL)
        self.app_grid.pack(fill="x", padx=16)
        self._render_apps()

        # 下载区
        tk.Label(f, text="外网下载（经代理下载到 下载/freevpn_downloads）", font=FONT_B,
                 bg=PANEL, fg=FG).pack(anchor="w", padx=16, pady=(14, 4))
        dbar = tk.Frame(f, bg=PANEL)
        dbar.pack(fill="x", padx=16)
        self.ent_dl = tk.Entry(dbar, font=FONT, bg=PANEL2, fg=FG, insertbackground=FG,
                               relief="flat", bd=0)
        self.ent_dl.pack(side="left", fill="x", expand=True, padx=(0, 8), ipady=6)
        self._btn(dbar, "⬇ 下载", self.on_download, ACCENT).pack(side="left")
        self.dl_bar = ttk.Progressbar(f, mode="determinate", maximum=100)
        self.dl_bar.pack(fill="x", padx=16, pady=(8, 2))
        self.lbl_dl = tk.Label(f, text="", font=FONT_S, bg=PANEL, fg=MUTED)
        self.lbl_dl.pack(anchor="w", padx=16)

    def _render_apps(self):
        for w in self.app_grid.winfo_children():
            w.destroy()
        apps = smart_tools.load_apps()
        for i, app in enumerate(apps):
            card = tk.Frame(self.app_grid, bg=PANEL2, width=150, height=96)
            card.grid(row=i // 4, column=i % 4, padx=(0, 10), pady=(0, 10), sticky="w")
            card.grid_propagate(False)
            card.pack_propagate(False)
            icon = tk.Label(card, text="🌍" if app.get("browser") else "🧩",
                            font=("Segoe UI Emoji", 22), bg=PANEL2, fg=FG)
            icon.pack(pady=(10, 0))
            name = app.get("name", "?")
            short = name if len(name) <= 12 else name[:11] + "…"
            tk.Label(card, text=short, font=FONT_S, bg=PANEL2, fg=FG).pack(pady=(2, 0))
            for w in (card, icon):
                w.bind("<Button-1>", lambda e, a=app: self.on_launch_app(a))
                w.configure(cursor="hand2")
        # 添加应用按钮
        add = tk.Frame(self.app_grid, bg=PANEL, highlightbackground=MUTED, highlightthickness=1,
                       width=150, height=96)
        add.grid(row=len(apps) // 4, column=len(apps) % 4, padx=(0, 10), pady=(0, 10), sticky="w")
        add.grid_propagate(False)
        lab = tk.Label(add, text="＋\n添加应用", font=FONT_S, bg=PANEL, fg=MUTED)
        lab.pack(expand=True)
        for w in (add, lab):
            w.bind("<Button-1>", lambda e: self.on_add_app())
            w.configure(cursor="hand2")

    # ------------------------------------------------------------ 手动选线路
    def _build_route(self):
        f = self.tab_route
        top = tk.Frame(f, bg=PANEL)
        top.pack(fill="x", padx=16, pady=(12, 6))
        tk.Label(top, text="搜索节点:", font=FONT, bg=PANEL, fg=FG).pack(side="left")
        self.ent_search = tk.Entry(top, font=FONT, bg=PANEL2, fg=FG, insertbackground=FG,
                                   relief="flat", bd=0, width=24)
        self.ent_search.pack(side="left", padx=8, ipady=5)
        self.ent_search.bind("<KeyRelease>", lambda e: self._fill_nodes())
        self._btn(top, "⟳ 重新测速", self.on_test, PANEL2).pack(side="left", padx=(4, 8))
        tk.Label(top, text="当前:", font=FONT, bg=PANEL, fg=FG).pack(side="left", padx=(8, 4))
        self.lbl_sel = tk.Label(top, text="—", font=FONT_B, bg=PANEL, fg=ACCENT)
        self.lbl_sel.pack(side="left")

        # 颜色图例
        legend = tk.Frame(f, bg=PANEL)
        legend.pack(fill="x", padx=16, pady=(0, 4))
        tk.Label(legend, text="延迟:", font=FONT_S, bg=PANEL, fg=MUTED).pack(side="left")
        for txt, color in ((f"≤{FAST_MS}ms 优", GREEN), (f"≤{OK_MS}ms 中", ORANGE),
                           (f">{OK_MS}ms 慢", RED)):
            tk.Label(legend, text="●", font=FONT_S, bg=PANEL, fg=color).pack(side="left", padx=(8, 2))
            tk.Label(legend, text=txt, font=FONT_S, bg=PANEL, fg=MUTED).pack(side="left")
        tk.Label(legend, text="   （已按延迟从低到高排序；连不上的节点不显示）",
                 font=FONT_S, bg=PANEL, fg=MUTED).pack(side="left")

        body = tk.Frame(f, bg=PANEL)
        body.pack(fill="both", expand=True, padx=16, pady=(0, 6))
        style = ttk.Style(self)
        style.configure("Node.Treeview", background=PANEL2, fieldbackground=PANEL2,
                        foreground=FG, borderwidth=0, rowheight=24, font=FONT_S)
        style.configure("Node.Treeview.Heading", background=PANEL, foreground=MUTED,
                        borderwidth=0, font=FONT_S)
        style.map("Node.Treeview", background=[("selected", ACCENT)],
                  foreground=[("selected", "#ffffff")])
        sb = ttk.Scrollbar(body, orient="vertical")
        sb.pack(side="right", fill="y")
        self.tree = ttk.Treeview(body, columns=("delay", "site", "name"), show="headings",
                                 style="Node.Treeview", yscrollcommand=sb.set, selectmode="browse")
        self.tree.heading("delay", text="延迟")
        self.tree.heading("site", text="站点")
        self.tree.heading("name", text="节点")
        self.tree.column("delay", width=88, anchor="e", stretch=False)
        self.tree.column("site", width=76, anchor="center", stretch=False)
        self.tree.column("name", width=540, anchor="w")
        self.tree.tag_configure("fast", foreground=GREEN)
        self.tree.tag_configure("mid", foreground=ORANGE)
        self.tree.tag_configure("slow", foreground=RED)
        self.tree.pack(side="left", fill="both", expand=True)
        sb.config(command=self.tree.yview)
        self.tree.bind("<Double-Button-1>", lambda e: self.on_use_node())
        self.tree.bind("<Return>", lambda e: self.on_use_node())
        self._node_map: dict[str, str] = {}

        btns = tk.Frame(f, bg=PANEL)
        btns.pack(fill="x", padx=16, pady=(0, 12))
        self._btn(btns, "使用选中节点", self.on_use_node, ACCENT).pack(side="left")
        self._btn(btns, "＋ 添加自定义线路", self.on_add_route, PANEL2).pack(side="left", padx=8)
        self.lbl_count = tk.Label(btns, text="", font=FONT_S, bg=PANEL, fg=MUTED)
        self.lbl_count.pack(side="left", padx=8)

    def on_add_route(self):
        """粘贴自建线路 URI 或订阅链接, 加入后自动刷新列表。"""
        win = tk.Toplevel(self)
        win.title("添加自定义线路")
        win.configure(bg=PANEL)
        win.geometry("640x360")
        tk.Label(win, text="粘贴 vmess:// / vless:// / trojan:// / ss:// 等链接，\n或订阅地址（每行一个），支持 base64 订阅：",
                 font=FONT_S, bg=PANEL, fg=MUTED, justify="left").pack(anchor="w", padx=14, pady=(12, 6))
        txt = tk.Text(win, height=12, font=("Consolas", 9), bg=PANEL2, fg=FG, insertbackground=FG,
                      relief="flat", bd=0)
        txt.pack(fill="both", expand=True, padx=14)
        bar = tk.Frame(win, bg=PANEL)
        bar.pack(fill="x", padx=14, pady=10)
        lbl = tk.Label(bar, text="", font=FONT_S, bg=PANEL, fg=MUTED)
        lbl.pack(side="left")

        def do_add():
            text = txt.get("1.0", "end").strip()
            if not text:
                return
            lbl.config(text="解析中…", fg=MUTED)

            def work():
                try:
                    added, failed = add_custom_routes(text)
                    self._q.put(("log", f"自定义线路: 新增 {added} 个, 失败 {failed} 行"))
                    self._q.put(("apps", None))
                    self.after(0, lambda: lbl.config(text=f"新增 {added} 个，失败 {failed} 行",
                                                     fg=GREEN if added else RED))
                    self.after(0, self._fill_nodes)
                except Exception as e:
                    self.after(0, lambda: lbl.config(text=f"失败: {e}", fg=RED))
            threading.Thread(target=work, daemon=True).start()

        self._btn(bar, "加入线路", do_add, ACCENT).pack(side="right")
        tk.Label(bar, text="加入后会在「手动选线路」里以「自定义·」开头", font=FONT_S,
                 bg=PANEL, fg=MUTED).pack(side="right", padx=8)

    def _fill_nodes(self):
        """按延迟从低到高排序填入列表; 只显示能连通的节点, 并按延迟分段着色。

        匹配用节点身份 (协议+服务器+端口+凭据), 不用名称 —— 名称会随抓取批次变
        (例如 [uriN] 后缀), 按名称匹配会出现"测速有结果但列表空"的情况。
        """
        q = self.ent_search.get().strip().lower()
        rows: list[dict] = []
        try:
            data = json.loads(RESULT_FILE.read_text(encoding="utf-8"))
            rows = [r for r in data.get("results", []) if r.get("ok")]
        except Exception:
            rows = []

        try:
            local = load_proxies()
        except Exception:
            local = []
        idents = {proxy_identity(p): p for p in local}
        by_name = {p["name"]: p for p in local}

        def best_delay(r):
            ds = [as_delay(r.get("delay_G")), as_delay(r.get("delay_H"))]
            ds = [x for x in ds if x is not None]
            return min(ds) if ds else 10**9

        # 排序: 双站可用优先, 然后按最低延迟升序
        def sort_key(r):
            dg, dh = as_delay(r.get("delay_G")), as_delay(r.get("delay_H"))
            both = 1 if (dg is not None and dh is not None) else 0
            return (-both, best_delay(r))

        rows.sort(key=sort_key)

        self.tree.delete(*self.tree.get_children())
        self._node_map.clear()
        shown = 0
        seen_id: set[str] = set()
        for r in rows:
            # 先按身份匹配; 旧结果没有 id 时退回按名称匹配
            p = idents.get(r.get("id") or "")
            if p is None:
                p = by_name.get(r.get("name", ""))
            if p is None:
                continue                     # 本地已无该节点, 跳过
            name = p["name"]
            ident = proxy_identity(p)
            if ident in seen_id:
                continue
            seen_id.add(ident)
            if q and q not in name.lower():
                continue
            d = best_delay(r)
            if d >= 10**9:
                continue                     # 没有有效延迟 = 连不上, 不显示
            iid = f"n{shown}"
            tags = r.get("tags") or []
            site = "谷歌+GitHub" if len(tags) == 2 else ("谷歌" if "G" in tags else "GitHub")
            self.tree.insert("", "end", iid=iid, values=(f"{d} ms", site, name),
                             tags=(self._delay_tag(d),))
            self._node_map[iid] = name
            shown += 1
        self.lbl_count.config(text=f"共 {shown} 个可用节点（已按延迟排序）" if shown else "暂无可用节点，请先测速")

    @staticmethod
    def _delay_tag(ms: int) -> str:
        """延迟分段: 绿(优) / 黄(中) / 红(慢)。"""
        if ms <= FAST_MS:
            return "fast"
        if ms <= OK_MS:
            return "mid"
        return "slow"

    def on_use_node(self):
        sel = self.tree.selection()
        if not sel:
            return
        name = self._node_map.get(sel[0], "")
        if not name:
            return
        self._selected_node = name
        self.lbl_sel.config(text=name)

        def work():
            ok = set_group("BEST", name) and set_group("PROXY", "BEST")
            from proxy_common import save_state
            # 手动选线只改 route (实际生效的线路), **不动 best** ——
            # best 是"最新一轮测速选出的最优", 覆盖它会让下一轮测速选不出新最优。
            # 只写具体字段: 传整份快照会把读到的旧值一起写回, 覆盖别的进程
            # 刚写的字段 (比如测速刚写进去的 best_*)。
            save_state({"route": name, "manual": True,
                        "route_at": time.strftime("%Y-%m-%d %H:%M:%S")})
            self._q.put(("log", f"{'✓' if ok else '✗'} 切换线路: {name}"))
            self._q.put(("status", None))
        threading.Thread(target=work, daemon=True).start()

    # ------------------------------------------------------------ 日志页
    def _build_log(self):
        f = self.tab_log
        sb = tk.Scrollbar(f)
        sb.pack(side="right", fill="y")
        self.txt_log = tk.Text(f, font=("Consolas", 9), bg="#0d0f14", fg="#c8d0e0",
                               relief="flat", bd=0, state="disabled", wrap="word",
                               yscrollcommand=sb.set, insertbackground=FG)
        self.txt_log.pack(fill="both", expand=True, padx=(12, 0), pady=12)
        sb.config(command=self.txt_log.yview)

    def append_log(self, text: str):
        self.txt_log.configure(state="normal")
        self.txt_log.insert("end", text.rstrip() + "\n")
        self.txt_log.see("end")
        self.txt_log.configure(state="disabled")

    # ------------------------------------------------------------ 线程/队列
    def _poll_queue(self):
        try:
            while True:
                kind, payload = self._q.get_nowait()
                if kind == "log":
                    self.append_log(payload)
                elif kind == "status":
                    self.refresh_status()
                elif kind == "busy":
                    self._set_busy(payload)
                elif kind == "apps":
                    self._render_apps()
                elif kind == "nodes":
                    self._fill_nodes()
                elif kind == "dl":
                    done, total, speed = payload
                    if total:
                        self.dl_bar["value"] = done / total * 100
                        self.lbl_dl.config(text=f"{done / 1048576:.1f} / {total / 1048576:.1f} MB  "
                                                f"{speed / 1048576:.2f} MB/s")
                    else:
                        self.lbl_dl.config(text=f"{done / 1048576:.1f} MB  {speed / 1048576:.2f} MB/s")
                elif kind == "dl_done":
                    self.lbl_dl.config(text=payload)
                    self.dl_bar["value"] = 100
                elif kind == "testprog":
                    pct, txt = payload
                    self.test_bar["value"] = pct
                    self.lbl_test.config(text=txt)
                elif kind == "msg":
                    messagebox.showinfo("提示", payload)
                elif kind == "google":
                    self.lbl_google.config(
                        text=("✓ Google 可达" if payload else "✗ Google 不可达"),
                        fg=GREEN if payload else RED)
                elif kind == "appstatus":
                    self._refresh_app_status()
        except queue.Empty:
            pass
        self.after(120, self._poll_queue)

    def _set_busy(self, busy: bool):
        self._busy = busy
        state = "disabled" if busy else "normal"
        for b in (self.btn_start, self.btn_test, self.btn_off, self.btn_fetch):
            b.configure(state=state)
        # 测速运行中保持「关闭代理」可用作紧急停止, 并把测速按钮变成取消入口
        if busy and getattr(self, "_test_running", False):
            self.btn_off.configure(state="normal")
            self.btn_test.config(text="✕ 取消测速", command=self.on_cancel_test)
        elif not getattr(self, "_test_running", False):
            self.btn_test.config(text="⚡ 测速选最优", command=self.on_test)

    def refresh_status(self):
        running = core_running()
        self.lbl_core.config(text="● 核心运行中" if running else "● 核心未启动",
                             fg=GREEN if running else MUTED)
        st = load_state()
        sp = get_system_proxy()
        global_on = sp.get("enabled") and str(sp.get("server", "")).startswith("127.0.0.1")
        self.btn_global.config(text="🌐 全局代理: 开" if global_on else "🌐 全局代理: 关",
                               bg=ORANGE if global_on else PANEL2)
        best = st.get("best") or "—"
        tags = st.get("best_tags") or []
        tag_txt = f" [{'/'.join(tags)}]" if tags else ""
        self.lbl_route.config(text=f"当前线路: {best}{tag_txt}")
        parts = []
        dg = as_delay(st.get("best_delay_G"))
        dh = as_delay(st.get("best_delay_H"))
        if dg:
            parts.append(f"谷歌 {dg}ms")
        if dh:
            parts.append(f"GitHub {dh}ms")
        if st.get("best_mbps"):
            parts.append(f"{st['best_mbps']} Mbps")
        if st.get("tested_at"):
            parts.append(f"测于 {st['tested_at']}")
        if st.get("ok_g") is not None:
            parts.append(f"谷歌通 {st.get('ok_g', 0)}  GitHub通 {st.get('ok_h', 0)}  双通 {st.get('ok_both', 0)}/{st.get('total', '?')}")
        self.lbl_stats.config(text="  ·  ".join(parts) or "尚未测速")
        if running:
            def ping():
                ok = check_google_via_proxy(MIXED_PORT, timeout=6)
                self._q.put(("google", ok))
            threading.Thread(target=ping, daemon=True).start()
        else:
            self.lbl_google.config(text="", fg=MUTED)
    # 队列统一由 _poll_queue 处理

    # ------------------------------------------------------------ 系统集成
    def _refresh_app_status(self):
        """刷新底部状态: 运行方式 + 开机自启 + 快捷方式。"""
        try:
            import app_launcher
            st = app_launcher.status()
            self.var_autostart.set(bool(st["autostart"]))
            mode = "安装版" if st["mode"] == "exe" else "源码运行"
            has_sc = (app_launcher.desktop_dir() / f"{app_launcher.APP_NAME}.lnk").exists()
            self.lbl_app.config(
                text=f"{mode} · 桌面快捷方式{'已创建' if has_sc else '未创建'}")
        except Exception as e:
            self.lbl_app.config(text=f"系统集成不可用: {type(e).__name__}")

    def on_toggle_autostart(self):
        """勾选即写/删注册表 Run 项。"""
        want = bool(self.var_autostart.get())

        def work():
            try:
                import app_launcher
                info = app_launcher.apply_actions(autostart=want)
                if info.get("installed"):
                    self._q.put(("log", f"✓ 已安装到: {info['installed']}"))
                cmd = app_launcher.autostart_command()
                self._q.put(("log", f"✓ 开机自启已{'开启' if want else '关闭'}: {cmd}"))
            except Exception as e:
                self._q.put(("log", f"!! 设置开机自启失败: {type(e).__name__}: {e}"))
            finally:
                self._q.put(("appstatus", None))
        threading.Thread(target=work, daemon=True).start()

    def on_make_shortcut(self):
        """创建桌面 + 开始菜单快捷方式。"""
        def work():
            try:
                import app_launcher
                info = app_launcher.apply_actions(shortcut=True, start_menu=True)
                if info.get("installed"):
                    self._q.put(("log", f"✓ 已安装到: {info['installed']}"))
                desk = info["desktop"]
                self._q.put(("log", f"✓ 桌面快捷方式已创建: {desk}"))
                self._q.put(("msg", f"快捷方式已创建：\n{desk}\n\n可在桌面双击启动。"))
            except Exception as e:
                self._q.put(("log", f"!! 创建快捷方式失败: {type(e).__name__}: {e}"))
                self._q.put(("msg", f"创建快捷方式失败：{e}"))
            finally:
                self._q.put(("appstatus", None))
        threading.Thread(target=work, daemon=True).start()

    # ------------------------------------------------------------ 按钮动作
    def _run_bg(self, fn, *args):
        def wrap():
            try:
                fn(*args)
            except Exception as e:
                self._q.put(("log", f"!! {type(e).__name__}: {e}"))
            finally:
                self._q.put(("busy", False))
                self._q.put(("status", None))
        self._set_busy(True)
        threading.Thread(target=wrap, daemon=True).start()

    def on_start(self):
        def work():
            proxies = load_proxies()
            if not proxies:
                self._q.put(("msg", "没有可用节点，先运行 python fetch_nodes.py 抓取节点"))
                return
            names = [p["name"] for p in proxies]
            # 启动线路的选择顺序与新 GUI / CLI 一致 (同一个函数, 不各写一份):
            # 最新一轮测速结果未挂载 → 用它; 否则用户线路 → best → 第一个节点。
            from proxy_test import resolve_start_route
            best, pend_id = resolve_start_route(names)
            if not best:
                best = names[0]
            write_config(proxies, best)
            if not apply_config():
                self._q.put(("log", "!! 核心启动失败"))
                return
            # set_group 的返回值不能忽略 —— 核心拒绝时必须让用户知道
            if not set_group("BEST", best):
                self._q.put(("log", f"!! 核心拒绝了线路切换: {best}"))
            elif not set_group("PROXY", "BEST"):
                self._q.put(("log", "!! 核心拒绝了 PROXY → BEST 切换"))
            else:
                # 本轮测速结果在这一刻才真正生效 → 标记"已挂载"
                if pend_id:
                    try:
                        from proxy_test import read_latest_result
                        data, _b, rid = read_latest_result()
                        if rid and rid == pend_id:
                            from proxy_common import mark_mounted
                            mark_mounted(str(data.get("updated_at") or ""), best, rid)
                    except Exception:
                        pass
            # 双站点校验; 当前线路不通时自动换下一条可用线路
            from proxy_common import check_github_via_proxy
            ok_g = check_google_via_proxy(MIXED_PORT)
            ok_h = check_github_via_proxy(MIXED_PORT)
            if not (ok_g and ok_h):
                self._q.put(("log", f"当前线路 Google={'✓' if ok_g else '✗'} GitHub={'✓' if ok_h else '✗'}, 自动切换可用线路…"))
                okrows = []
                try:
                    data = json.loads(RESULT_FILE.read_text(encoding="utf-8"))
                    okrows = [r for r in data.get("results", []) if r.get("ok")]
                except Exception:
                    pass
                for r in okrows[:8]:
                    if r["name"] not in names:
                        continue
                    set_group("BEST", r["name"])
                    time.sleep(0.4)
                    ok_g = check_google_via_proxy(MIXED_PORT)
                    ok_h = check_github_via_proxy(MIXED_PORT)
                    if ok_g and ok_h:
                        best = r["name"]
                        # 这里选出的线路是"实际生效的线路" → 写 route,
                        # 不写 best (best 归测速结果管)。
                        save_state({"route": best, "manual": False,
                                    "route_tags": r.get("tags") or [],
                                    "route_at": time.strftime("%Y-%m-%d %H:%M:%S")})
                        break
            ok_g = check_google_via_proxy(MIXED_PORT)
            ok_h = check_github_via_proxy(MIXED_PORT)
            self._q.put(("log", f"✓ 代理已启动 127.0.0.1:{MIXED_PORT} (系统代理未改动)"))
            self._q.put(("log", f"  线路: {best}  Google={'✓' if ok_g else '✗'} GitHub={'✓' if ok_h else '✗'}"))
        self._run_bg(work)

    def on_toggle_global(self):
        sp = get_system_proxy()
        on = sp.get("enabled") and str(sp.get("server", "")).startswith("127.0.0.1")
        if not on:
            if not messagebox.askyesno(
                    "开启全局代理",
                    "将把 Windows 系统代理改为 127.0.0.1:7890。\n\n"
                    "原设置会自动备份，可随时点按钮关闭恢复。\n"
                    "如遇网络异常，点「全局代理」按钮即可关闭。"):
                return
            if not core_running():
                self._run_bg(self._start_then_global)
                return
            set_system_proxy(True)
        else:
            set_system_proxy(False)
        self.refresh_status()

    def _start_then_global(self):
        proxies = load_proxies()
        if not proxies:
            self._q.put(("msg", "没有可用节点"))
            return
        names = [p["name"] for p in proxies]
        from proxy_test import resolve_start_route
        best, pend_id = resolve_start_route(names)
        if not best:
            best = names[0]
        write_config(proxies, best)
        if not apply_config():
            return
        if not set_group("BEST", best):
            self._q.put(("log", f"!! 核心拒绝了线路切换: {best}"))
        elif not set_group("PROXY", "BEST"):
            self._q.put(("log", "!! 核心拒绝了 PROXY → BEST 切换"))
        else:
            if pend_id:
                try:
                    from proxy_test import read_latest_result
                    data, _b, rid = read_latest_result()
                    if rid and rid == pend_id:
                        from proxy_common import mark_mounted
                        mark_mounted(str(data.get("updated_at") or ""), best, rid)
                except Exception:
                    pass
        set_system_proxy(True)
        self._q.put(("log", "✓ 全局代理已开启 (原设置已备份)"))

    def on_test(self):
        """后台全量测速: 不阻塞界面, 可随时取消; 并发拉高提速。"""
        if getattr(self, "_test_running", False):
            return
        self._test_running = True
        self._test_cancel = threading.Event()

        def prog(done, total, alive):
            pct = done / max(total, 1) * 100
            self._q.put(("testprog", (pct, f"测速中 {done}/{total} 任务  已存活 {alive} 个节点")))

        def log_fn(msg):
            self._q.put(("log", msg))

        def work():
            try:
                from proxy_test import run_test
                res = run_test(limit=0, workers=64, timeout_ms=5000, top=10,
                               do_speed=True, alive_only=False,
                               progress=prog, cancel=self._test_cancel, log_fn=log_fn)
                if res["ok"]:
                    s = res["summary"]
                    self._q.put(("log", f"✓ 测速完成: 最优 {s.get('best', '')[:44]}  "
                                        f"谷歌通 {s['google_ok']}  GitHub通 {s['github_ok']}  双通 {s['both_ok']}"))
                else:
                    self._q.put(("log", f"测速结束: {res.get('error') or '完成'}"))
            except Exception as e:
                self._q.put(("log", f"!! 测速异常: {type(e).__name__}: {e}"))
            finally:
                self._test_running = False
                self._q.put(("testprog", (100 if not self._test_cancel.is_set() else 0,
                                          "测速完成" if not self._test_cancel.is_set() else "已取消")))
                self._q.put(("busy", False))
                self._q.put(("status", None))
                self._q.put(("apps", None))
        self._set_busy(True)
        self.btn_off.configure(state="normal")
        threading.Thread(target=work, daemon=True).start()

    def on_cancel_test(self):
        if getattr(self, "_test_cancel", None):
            self._test_cancel.set()
            self.lbl_test.config(text="正在取消…")

    def on_fetch(self):
        """后台抓取最新节点 (进程内调用 fetch_nodes, 打包后也可用), 完成后自动刷新列表。"""
        if getattr(self, "_fetch_running", False):
            return
        self._fetch_running = True

        def work():
            try:
                self._q.put(("log", "开始抓取节点…"))
                from fetch_nodes import run_fetch
                stats = run_fetch(days=5, max_articles=2, outdir="output")
                n = stats.get("_total_uris", 0)
                self._q.put(("log", f"抓取完成: {n} 个 URI / {stats.get('_clash_nodes', 0)} 个 Clash 节点"))
                self._q.put(("nodes", None))
            except Exception as e:
                self._q.put(("log", f"!! 抓取异常: {type(e).__name__}: {e}"))
            finally:
                self._fetch_running = False
                self._q.put(("busy", False))
                self._q.put(("status", None))
        self._set_busy(True)
        threading.Thread(target=work, daemon=True).start()

    def on_off(self):
        def work():
            set_system_proxy(False)
            stop_core()
            self._q.put(("log", "✓ 已关闭代理 (系统代理已恢复)"))
        self._run_bg(work)

    def on_open_url(self):
        url = self.ent_url.get().strip()
        if not url:
            return
        if not url.startswith(("http://", "https://")):
            url = "https://" + url
        apps = smart_tools.load_apps()
        app = next((a for a in apps if a.get("browser")), None)
        if not app:
            self._q.put(("msg", "未找到 Edge/Chrome"))
            return
        self._launch(app, url)

    def on_launch_app(self, app):
        self._launch(app, None)

    def _launch(self, app, url):
        if not core_running():
            self._q.put(("msg", "请先点「启动代理」，再启动应用"))
            return

        def work():
            try:
                smart_tools.launch_app(app, MIXED_PORT, url)
                mode = "独立配置" if app.get("isolated") else "系统原配置"
                self._q.put(("log", f"✓ 启动 {app['name']} ({mode}, 走代理)"))
            except Exception as e:
                self._q.put(("msg", str(e)))
        threading.Thread(target=work, daemon=True).start()

    def on_add_app(self):
        path = filedialog.askopenfilename(title="选择程序 (exe)", filetypes=[("程序", "*.exe"), ("所有文件", "*.*")])
        if not path:
            return
        name = Path(path).stem
        smart_tools.add_app(name, path)
        self._render_apps()
        self._q.put(("log", f"已添加应用: {name}"))

    def on_download(self):
        url = self.ent_dl.get().strip()
        if not url:
            return
        if not core_running():
            self._q.put(("msg", "请先点「启动代理」，再下载"))
            return

        def work():
            try:
                p = smart_tools.download_file(url, progress=lambda d, t, s: self._q.put(("dl", (d, t, s))))
                self._q.put(("dl_done", f"✓ 下载完成: {p}"))
                self._q.put(("log", f"✓ 下载完成: {p}"))
            except Exception as e:
                self._q.put(("log", f"下载失败: {e}"))
                self._q.put(("dl_done", "下载失败"))
        threading.Thread(target=work, daemon=True).start()

    def on_close(self):
        if self._scheduler:
            try:
                self._scheduler.stop()
            except Exception:
                pass
        for p in self._procs:
            try:
                p.kill()
            except Exception:
                pass
        self.destroy()


LAUNCHER_FLAGS = ("--install", "--shortcut", "--start-menu", "--autostart", "--status")


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    # 打包成 exe 后没有 python 解释器, 系统集成命令复用同一入口
    if any(a in LAUNCHER_FLAGS for a in argv):
        import app_launcher
        return app_launcher.main(argv)
    app = App()
    app.mainloop()
    return 0


if __name__ == "__main__":
    sys.exit(main())
