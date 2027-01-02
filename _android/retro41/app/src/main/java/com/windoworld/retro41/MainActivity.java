package com.windoworld.retro41;

import android.app.Activity;
import android.content.Intent;
import android.graphics.Color;
import android.graphics.Typeface;
import android.net.VpnService;
import android.os.Bundle;
import android.widget.Button;
import android.widget.EditText;
import android.widget.LinearLayout;
import android.widget.ListView;
import android.widget.TextView;
import android.widget.Toast;

import org.json.JSONArray;
import org.json.JSONObject;

/**
 * Retro41 主控台（目标 Android 4.1 / 4.4）。
 *
 * 界面仿电脑版 windoworld：顶栏(版本+状态胶囊) / 模式分段(自动|手动) /
 * 节点卡片列表 / 主操作区(连接 VPN + 自动化测试)。
 * 运行形态自包含: tun2socks + sing-box + protect 全部由本 App 驱动,
 * 不需要电脑、不需要任何第三方代理软件。
 */
public class MainActivity extends Activity {

    private static final int REQ_VPN = 1;

    // ---- 调色板: 与电脑版「世界之窗」布偶猫/咖啡豆主题同源 (minSdk16 代码着色) ----
    private static final int C_BG = 0xFFF3ECE4;      // 奶油底
    private static final int C_CARD = 0xFFFFFBF7;     // 卡片
    private static final int C_TEXT = 0xFF4A3728;     // 主文字
    private static final int C_SUB = 0xFF8F7A68;      // 次文字
    private static final int C_ACCENT = 0xFF8B5E3C;   // 主色(咖啡)
    private static final int C_OK = 0xFF5B8C5A;       // 绿
    private static final int C_OFF = 0xFF9C8A76;      // 灰(未连接/次要, 与奶油底拉开对比)
    private static final int C_LINE = 0xFFE8DDD2;     // 分隔线
    private static final int C_WARN = 0xFFD98A4E;
    private static final int C_ERR = 0xFFC85A53;

    private NodeAdapter nodeAdapter;
    /** 手动测速结果: key=列表 position(节点+1), value=显示文本。 */
    private final java.util.HashMap<Integer, String> latencies = new java.util.HashMap<>();
    private TextView lastPill;
    private Button lastConnBtn;
    private Button lastAutoBtn;
    private Button lastManualBtn;
    /** 首屏「当前线路 · 延迟」信息行 (正式版界面)。 */
    private TextView lastBestLabel;
    /** 「手动选择」弹层: 搜索 + 节点卡 + 连接此节点。 */
    private android.app.Dialog manualPicker;
    /** 节点池缓存 (首屏信息行的参考延迟用)。 */
    private JSONArray poolNodes;

    /** 当前选择: "auto"(自动选路) 或 "node-i"(手动第 i 个节点)。 */
    private String selected = "auto";

    @Override
    protected void onCreate(Bundle savedInstanceState) {
        super.onCreate(savedInstanceState);
        setTitle("世界之窗 v" + appVersion());
        LinearLayout root = new LinearLayout(this);
        root.setOrientation(LinearLayout.VERTICAL);
        root.setBackgroundColor(C_BG);

        // ---------- 顶栏 (浅色, 去掉旧版深色条; 左侧布偶猫 logo 与电脑版同源) ----------
        LinearLayout bar = new LinearLayout(this);
        bar.setOrientation(LinearLayout.HORIZONTAL);
        bar.setBackgroundColor(C_BG);          // 与页面同底色, 不再是黑条
        bar.setPadding(dp(18), dp(10), dp(16), dp(4));
        android.widget.ImageView logo = new android.widget.ImageView(this);
        java.io.InputStream logoIn = null;
        try {
            logoIn = getAssets().open("cat.png");
            logo.setImageBitmap(android.graphics.BitmapFactory.decodeStream(logoIn));
        } catch (Exception ignored) {
        } finally {
            if (logoIn != null) {
                try { logoIn.close(); } catch (Exception ignored) { }
            }
        }
        int lg = dp(30);
        LinearLayout.LayoutParams llp = new LinearLayout.LayoutParams(lg, lg);
        llp.gravity = android.view.Gravity.CENTER_VERTICAL;
        llp.rightMargin = dp(10);
        bar.addView(logo, llp);
        final TextView pill = new TextView(this);
        pill.setText("未连接");
        pill.setTextSize(12);
        pill.setTextColor(Color.WHITE);
        pill.setPadding(dp(12), dp(5), dp(12), dp(5));
        pill.setBackgroundDrawable(pillBg(C_OFF));
        LinearLayout.LayoutParams plp = new LinearLayout.LayoutParams(
                LinearLayout.LayoutParams.WRAP_CONTENT,
                LinearLayout.LayoutParams.WRAP_CONTENT);
        plp.gravity = android.view.Gravity.CENTER_VERTICAL;
        bar.addView(pill, plp);
        TextView title = new TextView(this);
        title.setText("世界之窗 v" + appVersion());
        title.setTextSize(12);
        title.setTextColor(C_SUB);
        LinearLayout.LayoutParams tlp = new LinearLayout.LayoutParams(0,
                LinearLayout.LayoutParams.WRAP_CONTENT, 1f);
        tlp.gravity = android.view.Gravity.CENTER_VERTICAL;
        tlp.leftMargin = dp(8);
        bar.addView(title, tlp);
        root.addView(bar);

        // ---------- 当前线路 + 延迟 (正式版首屏信息区) ----------
        final TextView lblBest = new TextView(this);
        lblBest.setText("未连接 · 选择路线后点『连接 VPN』");
        lblBest.setTextSize(13);
        lblBest.setTextColor(C_TEXT);
        lblBest.setPadding(dp(20), dp(10), dp(20), dp(4));
        root.addView(lblBest);
        lastBestLabel = lblBest;

        // ---------- 模式分段(自动 / 手动) ----------
        LinearLayout seg = new LinearLayout(this);
        seg.setOrientation(LinearLayout.HORIZONTAL);
        seg.setPadding(dp(16), dp(12), dp(16), 0);
        final Button bAuto = segBtn("自动选路", true);
        final Button bManual = segBtn("手动选择", false);
        bAuto.setOnClickListener(v -> pickMode(true));
        bManual.setOnClickListener(v -> pickMode(false));
        seg.addView(bAuto);
        seg.addView(bManual);
        root.addView(seg);

        // ---------- 节点卡片列表 ----------
        final JSONArray nodesRef;
        try {
            JSONObject pool = loadPool();
            nodesRef = pool.getJSONArray("nodes");
        } catch (Exception e) {
            return;
        }
        // ---------- 手动选择弹层 (正式版: 搜索 + 节点卡 + 连接此节点) ----------
        poolNodes = nodesRef;
        nodeAdapter = new NodeAdapter(nodesRef);
        manualPicker = buildManualPicker(nodesRef);

        // ---------- 主操作区 ----------
        LinearLayout btns = new LinearLayout(this);
        btns.setOrientation(LinearLayout.HORIZONTAL);
        btns.setPadding(dp(16), dp(8), dp(16), dp(8));
        final Button btnConn = new Button(this);
        btnConn.setText("连接 VPN");
        btnConn.setTextColor(Color.WHITE);
        btnConn.setTypeface(Typeface.DEFAULT_BOLD);
        btnConn.setPadding(dp(14), dp(13), dp(14), dp(13));
        btnConn.setBackgroundDrawable(pillBg(C_ACCENT));
        btnConn.setOnClickListener(v -> startOrStop(btnConn));
        btns.addView(btnConn, new LinearLayout.LayoutParams(0,
                LinearLayout.LayoutParams.WRAP_CONTENT, 1f));
        root.addView(btns);

        // ---------- 工具行: 重新拉取(立即从电脑版发布渠道抓最新节点) / 重新测速 ----------
        LinearLayout tools = new LinearLayout(this);
        tools.setOrientation(LinearLayout.HORIZONTAL);
        tools.setPadding(dp(16), dp(2), dp(16), dp(4));
        Button btnFetch = new Button(this);
        btnFetch.setText("重新拉取");
        btnFetch.setTextSize(13);
        btnFetch.setTextColor(C_TEXT);
        btnFetch.setPadding(dp(10), dp(9), dp(10), dp(9));
        btnFetch.setBackgroundDrawable(outlineBg(C_LINE));
        btnFetch.setOnClickListener(v -> cmdFetchNodes());
        Button btnSpeed = new Button(this);
        btnSpeed.setText("重新测速");
        btnSpeed.setTextSize(13);
        btnSpeed.setTextColor(C_TEXT);
        btnSpeed.setPadding(dp(10), dp(9), dp(10), dp(9));
        btnSpeed.setBackgroundDrawable(outlineBg(C_LINE));
        btnSpeed.setOnClickListener(v -> speedTestAll(null, "开始全池测速…"));
        tools.addView(btnFetch, new LinearLayout.LayoutParams(0,
                LinearLayout.LayoutParams.WRAP_CONTENT, 1f));
        tools.addView(btnSpeed, new LinearLayout.LayoutParams(0,
                LinearLayout.LayoutParams.WRAP_CONTENT, 1f));
        root.addView(tools);

        // ---------- 调试区 (正式版默认收起; 点「调试信息」才展开) ----------
        final LinearLayout dbgBox = new LinearLayout(this);
        dbgBox.setOrientation(LinearLayout.VERTICAL);
        dbgBox.setVisibility(android.view.View.GONE);
        Button btnTest = new Button(this);
        btnTest.setText("自动化测试");
        btnTest.setTextColor(Color.WHITE);
        btnTest.setTypeface(Typeface.DEFAULT_BOLD);
        btnTest.setPadding(dp(14), dp(13), dp(14), dp(13));
        btnTest.setBackgroundDrawable(pillBg(C_TEXT));
        btnTest.setOnClickListener(v -> runAutoTest());
        dbgBox.addView(btnTest);
        final TextView tv = new TextView(this);
        tv.setId(R.id.tv_result);
        tv.setText("选择路线后点『连接 VPN』。默认『自动选路』。");
        tv.setTextSize(12);
        tv.setTextColor(C_SUB);
        android.widget.ScrollView scroll = new android.widget.ScrollView(this);
        scroll.addView(tv);
        dbgBox.addView(scroll, new LinearLayout.LayoutParams(
                LinearLayout.LayoutParams.MATCH_PARENT, dp(92)));
        final TextView dbgToggle = new TextView(this);
        dbgToggle.setText("调试信息 ▾");
        dbgToggle.setTextSize(11);
        dbgToggle.setTextColor(C_OFF);
        dbgToggle.setPadding(dp(20), dp(8), dp(20), dp(10));
        dbgToggle.setOnClickListener(v -> {
            boolean show = dbgBox.getVisibility() != android.view.View.VISIBLE;
            dbgBox.setVisibility(show ? android.view.View.VISIBLE : android.view.View.GONE);
            dbgToggle.setText(show ? "调试信息 ▴" : "调试信息 ▾");
        });
        root.addView(dbgToggle);
        root.addView(dbgBox);

        // ---------- 关于 · 开源信息 (正式版标准动作: 公示上游与许可证) ----------
        final TextView aboutToggle = new TextView(this);
        aboutToggle.setText("关于 · 开源信息");
        aboutToggle.setTextSize(11);
        aboutToggle.setTextColor(C_OFF);
        aboutToggle.setPadding(dp(20), dp(2), dp(20), dp(10));
        aboutToggle.setOnClickListener(v -> showOpenSource());
        root.addView(aboutToggle);

        setContentView(root);

        selected = readSelected();
        // 换过节点池后旧选择可能越界(会导致内核配置生成异常) — 校验后回退自动
        if (selected.startsWith("node-")) {
            try {
                int idx = Integer.parseInt(selected.substring(5));
                if (idx < 0 || idx >= nodesRef.length()) {
                    selected = "auto";
                    saveSelected(selected);
                }
            } catch (NumberFormatException e) {
                selected = "auto";
                saveSelected(selected);
            }
        }
        refreshModeButtons(bAuto, bManual);
        nodeAdapter.setSelected(selected);
        refreshPill(pill, btnConn);
        lastPill = pill;
        lastConnBtn = btnConn;
        lastAutoBtn = bAuto;
        lastManualBtn = bManual;
        // 「指令触发」入口: adb shell am broadcast -a com.windoworld.retro41.RUN_TEST
        if (getIntent() != null && getIntent().getBooleanExtra("autotest", false)) {
            runAutoTest();
        }
    }

    @Override
    protected void onResume() {
        super.onResume();
        // 注意: 这里不能 recreate() —— onResume→recreate→onResume 会无限循环,
        // 界面将永远停在初始帧。状态刷新交给「连接/断开/切换后主动 recreate」。
    }

    @Override
    protected void onNewIntent(Intent intent) {
        super.onNewIntent(intent);
        // 广播复用已存在实例时走这里(SINGLE_TOP+CLEAR_TOP)
        if (intent != null && intent.getBooleanExtra("autotest", false)) {
            setIntent(intent);
            runAutoTest();
        }
    }

    private void refreshPill(TextView pill, Button btn) {
        boolean running = tunnelRunning();
        String sel = "auto".equals(selected) ? "自动选路" : nodeNameOf(selected);
        pill.setText(running ? ("已连接 · " + sel) : "未连接");
        pill.setBackgroundDrawable(pillBg(running ? C_OK : C_OFF));
        btn.setText(running ? "断开 VPN" : "连接 VPN");
        btn.setBackgroundDrawable(pillBg(running ? C_OFF : C_ACCENT));

        // ---- 首屏信息行: 模式 + 当前线路 + 延迟 (手动优先展示实测, 其次参考 G 值) ----
        if (lastBestLabel != null) {
            String best;
            if (!running) {
                best = "未连接 · 选择路线后点『连接 VPN』";
            } else if ("auto".equals(selected)) {
                best = "自动选路 · 全池测速取最快的一跳";
            } else {
                best = "手动 · " + nodeNameOf(selected);
                try {
                    int idx = Integer.parseInt(selected.substring(5));
                    String measured = latencies.get(idx);
                    if (measured != null && !measured.isEmpty()) {
                        best += " · " + measured;
                    } else {
                        JSONObject o = poolNodes != null && idx >= 0 && idx < poolNodes.length()
                                ? poolNodes.optJSONObject(idx) : null;
                        if (o != null && o.has("delay_G") && !o.isNull("delay_G")) {
                            best += " · 参考延迟 " + o.optInt("delay_G") + "ms";
                        }
                    }
                } catch (Exception ignored) {
                }
            }
            lastBestLabel.setText(best);
        }
        if (running && "auto".equals(selected)) {
            // 自动模式下从内核日志取 urltest 实际命中的节点, 让「自动选了谁」可见
            final TextView p = pill;
            new Thread(() -> {
                String hit = null;
                try {
                    java.io.File f = new java.io.File(getFilesDir(), "sb.log");
                    if (f.exists()) {
                        long len = f.length();
                        int want = (int) Math.min(len, 8192);
                        byte[] buf = new byte[want];
                        try (java.io.RandomAccessFile raf = new java.io.RandomAccessFile(f, "r")) {
                            raf.seek(len - want);
                            raf.readFully(buf);
                        }
                        String tail = new String(buf, "UTF-8");
                        java.util.regex.Matcher m = java.util.regex.Pattern
                                .compile("\\[node-(\\d+)\\]").matcher(tail);
                        while (m.find()) {
                            hit = m.group(1);      // 取最后一个命中
                        }
                    }
                } catch (Exception ignored) {
                }
                final String show = (hit != null)
                        ? ("已连接 · " + nodeNameOf("node-" + hit))
                        : ("已连接 · " + sel);
                runOnUiThread(() -> {
                    if (!"auto".equals(selected) || !tunnelRunning()) return;
                    p.setText(show);
                });
            }, "pill-refresh").start();
        }
    }

    /** 当前手动选择对应的节点短名(超长截断); 自动模式返回 null。 */
    private String nodeNameOf(String sel) {
        if (!sel.startsWith("node-")) return null;
        try {
            JSONObject pool = loadPool();
            int i = Integer.parseInt(sel.substring("node-".length()));
            JSONArray a = pool.getJSONArray("nodes");
            String n = sanitize(a.getJSONObject(i).optString("name"));
            return n.length() > 14 ? n.substring(0, 14) + "…" : n;
        } catch (Exception e) {
            return sel;
        }
    }

    /** 「关于 · 开源信息」: 清单是软编码的 assets/open_source.json, 逐条公示上游/版本/许可/仓库。 */
    private void showOpenSource() {
        StringBuilder sb = new StringBuilder();
        try {
            JSONObject cfg = new JSONObject(readAssetText("open_source.json"));
            JSONObject app = cfg.optJSONObject("app");
            if (app != null) {
                sb.append(sanitize(app.optString("name"))).append('\n')
                        .append(sanitize(app.optString("description"))).append("\n\n");
            }
            sb.append(sanitize(cfg.optString("note"))).append("\n\n");
            JSONArray items = cfg.optJSONArray("items");
            if (items != null) {
                for (int i = 0; i < items.length(); i++) {
                    JSONObject o = items.getJSONObject(i);
                    sb.append("【").append(sanitize(o.optString("name"))).append("】 ")
                            .append(sanitize(o.optString("version"))).append('\n')
                            .append("许可: ").append(sanitize(o.optString("license"))).append('\n')
                            .append("仓库: ").append(sanitize(o.optString("url"))).append('\n');
                    String usage = sanitize(o.optString("usage"));
                    if (!usage.isEmpty()) {
                        sb.append("用途: ").append(usage).append('\n');
                    }
                    sb.append('\n');
                }
            }
        } catch (Exception e) {
            sb.append("读取开源清单失败: ").append(e.toString());
        }
        android.app.Dialog dlg = new android.app.Dialog(this);
        dlg.setTitle("开源信息");
        TextView tv = new TextView(this);
        tv.setText(sb.toString());
        tv.setTextSize(12);
        tv.setTextColor(C_TEXT);
        tv.setPadding(dp(16), dp(12), dp(16), dp(12));
        android.widget.ScrollView sv = new android.widget.ScrollView(this);
        sv.addView(tv);
        LinearLayout box = new LinearLayout(this);
        box.setOrientation(LinearLayout.VERTICAL);
        box.setBackgroundColor(C_BG);
        box.addView(sv, new LinearLayout.LayoutParams(
                LinearLayout.LayoutParams.MATCH_PARENT, 0, 1f));
        Button close = new Button(this);
        close.setText("关闭");
        close.setTextColor(C_TEXT);
        close.setBackgroundDrawable(outlineBg(C_LINE));
        close.setOnClickListener(v -> dlg.dismiss());
        box.addView(close);

        // ---- 检查更新: 读发布频道(release_channel.json), 展示最新 tag 与下载入口 ----
        final TextView updStatus = new TextView(this);
        updStatus.setTextSize(12);
        updStatus.setTextColor(C_SUB);
        updStatus.setPadding(dp(16), dp(10), dp(16), dp(4));
        box.addView(updStatus);
        Button btnUpd = new Button(this);
        btnUpd.setText("检查更新");
        btnUpd.setTextColor(Color.WHITE);
        btnUpd.setTypeface(Typeface.DEFAULT_BOLD);
        btnUpd.setBackgroundDrawable(pillBg(C_ACCENT));
        btnUpd.setOnClickListener(v -> checkUpdate(updStatus));
        LinearLayout row2 = new LinearLayout(this);
        row2.setOrientation(LinearLayout.HORIZONTAL);
        row2.setGravity(android.view.Gravity.CENTER);
        row2.addView(btnUpd);
        box.addView(row2);

        dlg.setContentView(box);
        dlg.show();
    }

    /** 拉取发布频道文件 (GitHub contents API, 公开只读), 告诉用户最新 tag 与下载页。 */
    private void checkUpdate(final TextView status) {
        status.setText("正在查询发布频道…");
        Thread worker = new Thread(() -> {
            final String[] urlRef = {null};   // lambda 里带出下载链接
            String msg;
            try {
                java.net.URL u = new java.net.URL(
                        "https://api.github.com/repos/2489742701/MyselfNet/contents/"
                                + "_android/retro41/app/src/main/assets/release_channel.json"
                                + "?ref=android-retro41");
                java.net.HttpURLConnection c =
                        (java.net.HttpURLConnection) u.openConnection();
                c.setRequestProperty("User-Agent", "worldwindow-android");
                c.setConnectTimeout(8000);
                c.setReadTimeout(8000);
                if (c.getResponseCode() != 200) {
                    throw new RuntimeException("HTTP " + c.getResponseCode());
                }
                java.io.InputStream in = c.getInputStream();
                java.io.ByteArrayOutputStream bos = new java.io.ByteArrayOutputStream();
                byte[] buf = new byte[8192];
                int n;
                while ((n = in.read(buf)) > 0) {
                    bos.write(buf, 0, n);
                }
                in.close();
                JSONObject o = new JSONObject(bos.toString("UTF-8"));
                String b64 = o.optString("content", "").replace("\n", "");
                String text = new String(
                        android.util.Base64.decode(b64, android.util.Base64.DEFAULT), "UTF-8");
                JSONObject ch = new JSONObject(text);
                String tag = sanitize(ch.optString("latest_tag"));
                urlRef[0] = sanitize(ch.optString("latest_url"));
                msg = "本机版本: v" + appVersion() + "\n发布频道最新: " + tag
                        + "\n(点这里前往下载)";
            } catch (Exception e) {
                msg = "查询失败: " + e.getClass().getSimpleName()
                        + (e.getMessage() == null ? "" : (" · " + e.getMessage()));
            }
            final String r = msg;
            runOnUiThread(() -> {
                status.setText(r);
                if (urlRef[0] != null) {
                    status.setOnClickListener(v1 -> {
                        try {
                            startActivity(new Intent(Intent.ACTION_VIEW,
                                    android.net.Uri.parse(urlRef[0])));
                        } catch (Exception ignored) {
                        }
                    });
                }
            });
        }, "check-update");
        // Android 的 DNS 解析没有可靠超时(旧系统尤甚), 这里给硬上限, 免得界面一直转
        new Thread(() -> {
            try {
                worker.join(20000);
                if (worker.isAlive()) {
                    runOnUiThread(() -> status.setText("查询超时(20s): 当前网络/DNS 受限, 请换网重试"));
                }
            } catch (InterruptedException ignored) {
            }
        }, "check-update-watchdog").start();
    }

    /** 构建「手动选择」弹层: 搜索框 + 节点卡(名称/地址/延迟) + 「连接此节点」。 */
    private android.app.Dialog buildManualPicker(JSONArray nodesRef) {
        final android.app.Dialog dlg = new android.app.Dialog(this);
        dlg.setTitle("手动选择节点");
        LinearLayout box = new LinearLayout(this);
        box.setOrientation(LinearLayout.VERTICAL);
        box.setBackgroundColor(C_BG);
        box.setPadding(dp(12), dp(8), dp(12), dp(12));

        // 搜索: 与旧内联列表同规则 (名称/地址/类型, 自动行常驻)
        final EditText search = new EditText(this);
        search.setHint("搜索节点…");
        search.setSingleLine(true);
        search.setTextSize(13);
        search.setTextColor(C_TEXT);
        search.setHintTextColor(C_OFF);
        search.setPadding(dp(12), dp(8), dp(12), dp(8));
        android.graphics.drawable.GradientDrawable sBg =
                new android.graphics.drawable.GradientDrawable();
        sBg.setShape(android.graphics.drawable.GradientDrawable.RECTANGLE);
        sBg.setCornerRadius(dp(8));
        sBg.setColor(C_CARD);
        sBg.setStroke(dp(1), C_LINE);
        search.setBackgroundDrawable(sBg);
        box.addView(search, new LinearLayout.LayoutParams(
                LinearLayout.LayoutParams.MATCH_PARENT,
                LinearLayout.LayoutParams.WRAP_CONTENT));

        final NodeAdapter adapter = new NodeAdapter(nodesRef);
        adapter.setSelected(selected);
        final ListView list = new ListView(this);
        list.setAdapter(adapter);
        list.setDivider(null);
        final TextView tvEmpty = new TextView(this);
        tvEmpty.setText("没有匹配的节点");
        tvEmpty.setTextSize(12);
        tvEmpty.setTextColor(C_OFF);
        tvEmpty.setGravity(android.view.Gravity.CENTER);
        tvEmpty.setPadding(dp(8), dp(10), dp(8), dp(10));
        tvEmpty.setVisibility(android.view.View.GONE);
        box.addView(tvEmpty, new LinearLayout.LayoutParams(
                LinearLayout.LayoutParams.MATCH_PARENT,
                LinearLayout.LayoutParams.WRAP_CONTENT));
        search.setImeOptions(android.view.inputmethod.EditorInfo.IME_ACTION_SEARCH);
        search.setOnEditorActionListener((v, actionId, event) -> {
            if (actionId == android.view.inputmethod.EditorInfo.IME_ACTION_SEARCH) {
                android.view.inputmethod.InputMethodManager imm =
                        (android.view.inputmethod.InputMethodManager)
                                getSystemService(INPUT_METHOD_SERVICE);
                if (imm != null) imm.hideSoftInputFromWindow(v.getWindowToken(), 0);
                return true;
            }
            return false;
        });
        search.addTextChangedListener(new android.text.TextWatcher() {
            @Override public void beforeTextChanged(CharSequence s, int a, int b, int c) { }

            @Override public void onTextChanged(CharSequence s, int a, int b, int c) {
                String q = s == null ? "" : s.toString().trim();
                adapter.setQuery(q);
                tvEmpty.setVisibility(q.isEmpty() || adapter.getCount() > 1
                        ? android.view.View.GONE : android.view.View.VISIBLE);
            }

            @Override public void afterTextChanged(android.text.Editable s) { }
        });

        // 点行=选中高亮(记录 pendingPosition); 由「连接此节点」统一执行切换
        final int[] pending = {-1};
        list.setOnItemClickListener((parent, view, position, id) -> {
            pending[0] = position;
            adapter.setSelected(position == 0 ? "auto"
                    : ("node-" + adapter.nodeIndexOf(position)));
        });
        box.addView(list, new LinearLayout.LayoutParams(
                LinearLayout.LayoutParams.MATCH_PARENT, 0, 1f));

        LinearLayout row = new LinearLayout(this);
        row.setOrientation(LinearLayout.HORIZONTAL);
        row.setPadding(dp(4), dp(10), dp(4), 0);
        // 弹层内也放一个「重新测速」: 与主界面同逻辑, 结果直接刷新本列表的延迟 chip
        Button btnSpeedIn = new Button(this);
        btnSpeedIn.setText("重新测速");
        btnSpeedIn.setTextColor(C_TEXT);
        btnSpeedIn.setPadding(dp(12), dp(10), dp(12), dp(10));
        btnSpeedIn.setBackgroundDrawable(outlineBg(C_LINE));
        btnSpeedIn.setOnClickListener(v -> speedTestAll(adapter, "开始全池测速…"));
        box.addView(btnSpeedIn);
        Button btnUse = new Button(this);
        btnUse.setText("连接此节点");
        btnUse.setTextColor(Color.WHITE);
        btnUse.setTypeface(Typeface.DEFAULT_BOLD);
        btnUse.setPadding(dp(14), dp(12), dp(14), dp(12));
        btnUse.setBackgroundDrawable(pillBg(C_ACCENT));
        btnUse.setOnClickListener(v -> {
            if (pending[0] < 0) {
                Toast.makeText(this, "请先点选一个节点", Toast.LENGTH_SHORT).show();
                return;
            }
            int pos = pending[0];
            dlg.dismiss();
            onPickNodeAt(pos == 0 ? -1 : adapter.nodeIndexOf(pos));   // 弹层适配器位置 -> 真实索引
        });
        Button btnCancel = new Button(this);
        btnCancel.setText("取消");
        btnCancel.setTextColor(C_SUB);
        btnCancel.setPadding(dp(14), dp(12), dp(14), dp(12));
        btnCancel.setBackgroundDrawable(outlineBg(C_LINE));
        btnCancel.setOnClickListener(v -> dlg.dismiss());
        row.addView(btnUse, new LinearLayout.LayoutParams(0,
                LinearLayout.LayoutParams.WRAP_CONTENT, 1f));
        row.addView(btnCancel, new LinearLayout.LayoutParams(0,
                LinearLayout.LayoutParams.WRAP_CONTENT, 1f));
        box.addView(row);
        dlg.setContentView(box);
        return dlg;
    }

    /** 顶栏分段切换: auto=直接切自动; manual=弹出「手动选择」弹层(确认前不改变现状)。 */
    private void pickMode(boolean auto) {
        if (!auto) {                       // 手动 = 弹层选择, 不在点击瞬间改线路
            if (manualPicker != null) manualPicker.show();
            return;
        }
        selected = "auto";
        saveSelected(selected);
        Toast.makeText(this, "模式: 自动选路", Toast.LENGTH_SHORT).show();
        if (tunnelRunning()) {   // 模式切换必须重建内核才生效
            stopService(new Intent(this, VpnTunnel.class));
            try {
                Thread.sleep(700);
            } catch (InterruptedException ignored) {
            }
            Intent svc = new Intent(this, VpnTunnel.class);
            svc.putExtra("force", true);
            startService(svc);
        }
        if (lastPill != null && lastConnBtn != null) {
            refreshPill(lastPill, lastConnBtn);
        }
        // 分段高亮与列表选中态必须同步刷新(否则点「手动选择」界面纹丝不动)
        if (lastAutoBtn != null && lastManualBtn != null) {
            refreshModeButtons(lastAutoBtn, lastManualBtn);
        }
        if (nodeAdapter != null) nodeAdapter.setSelected(selected);
    }

    private void refreshModeButtons(Button bAuto, Button bManual) {
        boolean auto = "auto".equals(selected);
        bAuto.setTextColor(auto ? Color.WHITE : C_ACCENT);
        bAuto.setBackgroundDrawable(auto ? pillBg(C_ACCENT) : outlineBg(C_ACCENT));
        bManual.setTextColor(!auto ? Color.WHITE : C_ACCENT);
        bManual.setBackgroundDrawable(!auto ? pillBg(C_ACCENT) : outlineBg(C_ACCENT));
    }

    /** 工具行「重新拉取」: 直接从电脑版发布渠道(仓库 docs/nodes.txt)抓最新节点清单,
     *  解析成 App 结构 -> 立即全池测速 -> 只把能连通的结果落盘(filesDir/nodes.json, 加载优先级最高)。 */
    private void cmdFetchNodes() {
        Toast.makeText(this, "正在拉取最新节点…", Toast.LENGTH_SHORT).show();
        new Thread(() -> {
            String text = null;
            String lastErr = "";
            // 通道① GitHub contents API(base64); ② 失败退到 raw 直连
            try {
                java.net.URL u = new java.net.URL(
                        "https://api.github.com/repos/2489742701/MyselfNet/contents/"
                                + "docs/nodes.txt?ref=master");
                java.net.HttpURLConnection c = (java.net.HttpURLConnection) u.openConnection();
                c.setRequestProperty("User-Agent", "worldwindow-android");
                c.setConnectTimeout(10000);
                c.setReadTimeout(20000);
                if (c.getResponseCode() == 200) {
                    java.io.InputStream in = c.getInputStream();
                    java.io.ByteArrayOutputStream bos = new java.io.ByteArrayOutputStream();
                    byte[] buf = new byte[16384];
                    int n;
                    while ((n = in.read(buf)) > 0) bos.write(buf, 0, n);
                    in.close();
                    JSONObject o = new JSONObject(bos.toString("UTF-8"));
                    text = new String(android.util.Base64.decode(
                            o.optString("content", "").replace("\n", ""),
                            android.util.Base64.DEFAULT), "UTF-8");
                } else {
                    lastErr = "HTTP " + c.getResponseCode();
                }
            } catch (Exception e) {
                lastErr = e.getClass().getSimpleName() + ":" + e.getMessage();
            }
            if (text == null || text.trim().isEmpty()) {
                try {
                    java.net.URL u = new java.net.URL(
                            "https://raw.githubusercontent.com/2489742701/MyselfNet/master/docs/nodes.txt");
                    java.net.HttpURLConnection c = (java.net.HttpURLConnection) u.openConnection();
                    c.setRequestProperty("User-Agent", "worldwindow-android");
                    c.setConnectTimeout(10000);
                    c.setReadTimeout(20000);
                    java.io.InputStream in = c.getInputStream();
                    java.io.ByteArrayOutputStream bos = new java.io.ByteArrayOutputStream();
                    byte[] buf = new byte[16384];
                    int n;
                    while ((n = in.read(buf)) > 0) bos.write(buf, 0, n);
                    in.close();
                    text = bos.toString("UTF-8");
                } catch (Exception e) {
                    lastErr += " | raw:" + e.getClass().getSimpleName();
                }
            }
            final String body = text;
            final String errShow = lastErr;
            if (body == null || body.trim().isEmpty()) {
                android.util.Log.w("retro41", "fetch nodes failed: " + errShow);
                runOnUiThread(() -> Toast.makeText(this,
                        "拉取失败: " + sanitize(errShow), Toast.LENGTH_LONG).show());
                return;
            }
            // ---- 解析分享链接(trojan/vless/socks5/http; vmess/ss 暂跳过并计数) ----
            JSONArray cand = new JSONArray();
            int skipped = 0;
            for (String ln : body.split("\n")) {
                ln = ln.trim();
                if (ln.isEmpty() || !ln.contains("://")) continue;
                try {
                    String scheme = ln.substring(0, ln.indexOf("://")).toLowerCase();
                    if (!scheme.matches("trojan|vless|socks5|socks|http|https|ss|vmess")) {
                        skipped++;
                        continue;
                    }
                    if (scheme.equals("vmess") || scheme.equals("ss")) { skipped++; continue; } // 编码复杂, 本期跳过
                    String rest = ln.substring(ln.indexOf("://") + 3);
                    String frag = "";
                    int hp = rest.indexOf('#');
                    if (hp >= 0) { frag = rest.substring(hp + 1); rest = rest.substring(0, hp); }
                    int at = rest.lastIndexOf('@');
                    if (at < 0) { skipped++; continue; }
                    String cred = rest.substring(0, at);
                    String hostPort = rest.substring(at + 1);
                    int qm = hostPort.indexOf('?');
                    if (qm >= 0) hostPort = hostPort.substring(0, qm);
                    int colon = hostPort.lastIndexOf(':');
                    if (colon < 0) { skipped++; continue; }
                    String host = hostPort.substring(0, colon);
                    int port = Integer.parseInt(hostPort.substring(colon + 1).replaceAll("[^0-9]", ""));
                    String name = frag.isEmpty() ? (host + ":" + port) : frag;
                    try { name = java.net.URLDecoder.decode(name, "UTF-8"); } catch (Exception ignored) { }
                    JSONObject o = new JSONObject();
                    o.put("name", name);
                    o.put("type", scheme.startsWith("socks") ? "socks" : scheme);
                    o.put("server", host);
                    o.put("port", port);
                    if (scheme.equals("trojan")) o.put("password", cred);
                    if (scheme.equals("vless")) o.put("uuid", cred);
                    if (scheme.equals("http") || scheme.equals("https")) {
                        o.put("username", cred);
                        o.put("tls", scheme.equals("https"));
                    }
                    cand.put(o);
                } catch (Exception e) {
                    skipped++;
                }
            }
            final int total = cand.length();
            final int skipShow = skipped;
            if (total == 0) {
                runOnUiThread(() -> Toast.makeText(this,
                        "未解析出可用节点(跳过 " + skipShow + " 条)", Toast.LENGTH_LONG).show());
                return;
            }
            runOnUiThread(() -> Toast.makeText(this,
                    "解析到 " + total + " 个节点, 正在测速…", Toast.LENGTH_SHORT).show());
            runSpeedTest(cand, null, "拉取完成", okCount -> {
                // 只把能连通的结果落盘
                JSONArray good = new JSONArray();
                for (int i = 0; i < total; i++) {
                    String m = latencies.get(i);
                    if (m != null && m.startsWith("G ")) {
                        JSONObject o = cand.optJSONObject(i);
                        if (o != null) good.put(o);
                    }
                }
                if (good.length() == 0) {
                    Toast.makeText(this, "拉取的节点无一连通, 未替换现有池",
                            Toast.LENGTH_LONG).show();
                    return;
                }
                try {
                    JSONObject pool = new JSONObject();
                    pool.put("version", "fetched");
                    pool.put("updated", new java.text.SimpleDateFormat("MM-dd HH:mm",
                            java.util.Locale.US).format(new java.util.Date()));
                    pool.put("note", "来自电脑版发布渠道 docs/nodes.txt, 经本机测速筛选");
                    pool.put("nodes", good);
                    java.io.FileWriter w = new java.io.FileWriter(
                            new java.io.File(getFilesDir(), "nodes.json"));
                    w.write(pool.toString());
                    w.close();
                    Toast.makeText(this, "已更新节点池: " + good.length() + "/" + total + " 个可用",
                            Toast.LENGTH_LONG).show();
                    recreate();
                } catch (Exception e) {
                    Toast.makeText(this, "写入失败: " + e.getMessage(),
                            Toast.LENGTH_LONG).show();
                }
            });
        }, "fetch-nodes").start();
    }

    private interface SpeedDone {
        void onDone(int okCount);
    }

    /** 全池延迟探测(TCP 连接耗时): 结果写外部 latencies(卡片 chip 直接可见), 可选回调。 */
    private void runSpeedTest(final JSONArray arr, final NodeAdapter ad,
                              final String doneMsg, final SpeedDone cb) {
        if (arr == null || arr.length() == 0) {
            Toast.makeText(this, "节点池为空", Toast.LENGTH_SHORT).show();
            return;
        }
        latencies.clear();
        final int n = Math.min(arr.length(), 96);
        new Thread(() -> {
            java.util.concurrent.CountDownLatch latch =
                    new java.util.concurrent.CountDownLatch(n);
            for (int i = 0; i < n; i++) {
                final int idx = i;
                new Thread(() -> {
                    try {
                        JSONObject o = arr.optJSONObject(idx);
                        String host = o == null ? "" : o.optString("server");
                        int port = o == null ? 443 : o.optInt("port", 443);
                        long t0 = android.os.SystemClock.elapsedRealtime();
                        boolean ok = false;
                        try {
                            java.net.Socket s = new java.net.Socket();
                            s.connect(new java.net.InetSocketAddress(host, port), 3500);
                            s.close();
                            ok = true;
                        } catch (Exception ignored) {
                        }
                        long ms = android.os.SystemClock.elapsedRealtime() - t0;
                        latencies.put(idx, ok ? ("G " + ms + "ms") : "不可达");
                    } catch (Exception e) {
                        latencies.put(idx, "?");
                    } finally {
                        latch.countDown();
                    }
                }, "st-" + idx).start();
            }
            int okCount = 0;
            try {
                latch.await(15, java.util.concurrent.TimeUnit.SECONDS);
            } catch (InterruptedException ignored) {
            }
            for (int i = 0; i < n; i++) {
                String m = latencies.get(i);
                if (m != null && m.startsWith("G ")) okCount++;
            }
            final int ok = okCount;
            runOnUiThread(() -> {
                if (ad != null) ad.notifyDataSetChanged();
                if (nodeAdapter != null) nodeAdapter.notifyDataSetChanged();
                if (doneMsg != null) {
                    Toast.makeText(this, doneMsg + "（" + ok + "/" + n + " 可达）",
                            Toast.LENGTH_SHORT).show();
                }
                if (cb != null) cb.onDone(ok);
            });
        }, "speed-all").start();
    }

    /** 主界面工具行「重新测速」: 对当前节点池跑一遍延迟, chip 立即刷新。 */
    private void speedTestAll(NodeAdapter ad, String msg) {
        Toast.makeText(this, msg, Toast.LENGTH_SHORT).show();
        runSpeedTest(poolNodes, ad, "测速完成", null);
    }
    private void onPickNode(int position) {
        onPickNodeAt(nodeAdapter.nodeIndexOf(position));
    }

    /** 核心切换逻辑: nodeIdx=-1 => 自动; >=0 => 该真实节点 (弹层与主列表共用)。 */
    private void onPickNodeAt(int nodeIdx) {
        selected = (nodeIdx < 0) ? "auto" : ("node-" + nodeIdx);
        saveSelected(selected);
        if (nodeAdapter != null) nodeAdapter.setSelected(selected);
        Toast.makeText(this, "已选择: " + selected, Toast.LENGTH_SHORT).show();
        if (tunnelRunning()) {
            stopService(new Intent(this, VpnTunnel.class));
            try {
                Thread.sleep(700);
            } catch (InterruptedException ignored) {
            }
            Intent svc = new Intent(this, VpnTunnel.class);
            svc.putExtra("force", true);
            startService(svc);
        }
        if (lastPill != null && lastConnBtn != null) {
            refreshPill(lastPill, lastConnBtn);
        }
        // 手动选中后实测该线路一次, 把耗时写回卡片 chip (key=节点索引, 过滤后不串位)
        if (!"auto".equals(selected)) {
            final int idxKey = nodeIdx;
            new Thread(() -> {
                try {
                    Thread.sleep(6000);                 // 等内核重建/就绪
                } catch (InterruptedException ignored) {
                }
                long t0 = android.os.SystemClock.elapsedRealtime();
                String r = probe("https://www.google.com/generate_204");
                long ms = android.os.SystemClock.elapsedRealtime() - t0;
                latencies.put(idxKey, r.startsWith("通过") ? ("实测 " + ms + "ms") : "实测失败");
                runOnUiThread(() -> nodeAdapter.notifyDataSetChanged());
            }, "node-speedtest").start();
        }
    }

    private void startOrStop(Button btn) {
        boolean running = tunnelRunning();
        android.util.Log.i("retro41", "startOrStop tapped: tunnelRunning=" + running);
        if (running) {
            // 关键: 光 stopService 不保险 —— VpnService 建立后会话由系统(BIND_VPN_SERVICE)绑定,
            // 服务不会立刻走 onDestroy, tun fd 不关 => 通知栏小钥匙/隧道都还在。
            // 所以先给服务发 stop 指令(onStartCommand 收到后立即 stopAll(): 关 tun/核心), 再 stopService。
            android.util.Log.i("retro41", "branch=disconnect, stop-extra + stopService");
            Intent stop = new Intent(this, VpnTunnel.class);
            stop.putExtra("stop", true);
            startService(stop);
            stopService(new Intent(this, VpnTunnel.class));
            Toast.makeText(this, "已断开", Toast.LENGTH_SHORT).show();
            recreate();
            return;
        }
        android.util.Log.i("retro41", "branch=connect, prepare");
        Intent prepare = VpnService.prepare(this);
        if (prepare != null) {
            startActivityForResult(prepare, REQ_VPN);
        } else {
            startTunnel();
        }
        lastBtn = btn;
    }

    /** 隧道是否在跑: 先看硬证据(tun0 是否真的存在), 再看服务表。
     *  旧实现只看 getRunningServices, 偶发与服务真实状态不一致(点击断开被误判成连接)。 */
    private boolean tunnelRunning() {
        try {
            java.util.Enumeration<java.net.NetworkInterface> ns =
                    java.net.NetworkInterface.getNetworkInterfaces();
            while (ns != null && ns.hasMoreElements()) {
                java.net.NetworkInterface n = ns.nextElement();
                if ("tun0".equals(n.getName())) return true;
            }
        } catch (Exception ignored) {
        }
        android.app.ActivityManager am =
                (android.app.ActivityManager) getSystemService(ACTIVITY_SERVICE);
        for (android.app.ActivityManager.RunningServiceInfo s :
                am.getRunningServices(Integer.MAX_VALUE)) {
            if (VpnTunnel.class.getName().equals(s.service.getClassName())) return true;
        }
        return false;
    }

    private Button lastBtn;

    @Override
    protected void onActivityResult(int requestCode, int resultCode, Intent data) {
        if (requestCode == REQ_VPN) {
            if (resultCode == RESULT_OK) {
                startTunnel();
            } else {
                Toast.makeText(this, "VPN 授权被拒绝", Toast.LENGTH_SHORT).show();
            }
        }
    }

    private void startTunnel() {
        android.util.Log.i("retro41", "tunnel start, app version=" + appVersion()
                + ", selected=" + selected);
        startService(new Intent(this, VpnTunnel.class));
        Toast.makeText(this, "隧道服务已启动 (v" + appVersion() + ")",
                Toast.LENGTH_SHORT).show();
        // 自动模式下等内核选路出结果后, 再刷一次胶囊(显示 urltest 命中的节点)
        new android.os.Handler().postDelayed(() -> {
            if (lastPill != null && lastConnBtn != null) {
                refreshPill(lastPill, lastConnBtn);
            }
        }, 6000);
        recreate();
    }

    private String readSelected() {
        try (java.io.FileInputStream in = openFileInput("selected.txt")) {
            byte[] buf = new byte[256];
            int n = in.read(buf);
            String s = new String(buf, 0, Math.max(n, 0), "UTF-8").trim();
            return s.isEmpty() ? "auto" : s;
        } catch (Exception e) {
            return "auto";
        }
    }

    private void saveSelected(String s) {
        try {
            java.io.FileOutputStream out = openFileOutput("selected.txt", MODE_PRIVATE);
            out.write(s.getBytes("UTF-8"));
            out.close();
        } catch (Exception e) {
            android.util.Log.e("retro41", "save selected failed", e);
        }
    }

    private JSONObject loadPool() throws Exception {
        JSONObject root = null;
        java.io.File f = new java.io.File(getFilesDir(), "nodes.json");
        if (f.exists()) {
            try (java.io.FileInputStream in = new java.io.FileInputStream(f)) {
                byte[] buf = new byte[(int) f.length()];
                int n = in.read(buf);
                root = new JSONObject(new String(buf, 0, Math.max(n, 0), "UTF-8"));
            } catch (Exception ignored) {
            }
        }
        if (root == null) {
            try {
                root = new JSONObject(readAssetText("nodes.resolved.json"));
            } catch (Exception e) {
                root = new JSONObject(readAssetText("nodes.json"));
            }
        }
        return root;
    }

    private String readAssetText(String name) throws Exception {
        try (java.io.InputStream in = getAssets().open(name)) {
            byte[] buf = new byte[in.available()];
            int n = in.read(buf);
            in.close();
            return new String(buf, 0, Math.max(n, 0), "UTF-8");
        }
    }

    // ================= 自动化测试 =================

    private void runAutoTest() {
        new Thread(() -> {
        CharSequence text;
        try {
                JSONObject report = new JSONObject();
                android.text.SpannableStringBuilder ui =
                        new android.text.SpannableStringBuilder();
                String[][] cases = {
                        {"example_http", "http://example.com/"},
                        {"google_204", "https://www.google.com/generate_204"},
                        {"baidu_cn", "https://www.baidu.com/"},
                        {"bing_cn", "https://cn.bing.com/"},
                        {"big_download", "https://speed.cloudflare.com/__down?bytes=100000"},
                        {"raw_ip_baidu", "http://103.235.47.188/"},
                        {"raw_ip_bing", "http://202.89.233.100/"},
                        {"tls_ip_baidu_nosni", "tlsip://103.235.47.188/"},
                        {"tls_ip_bing_nosni", "tlsip://202.89.233.100/"},
                };
                int pass = 0;
                for (String[] c : cases) {
                    long t0 = android.os.SystemClock.elapsedRealtime();
                    String r = probe(c[1]);
                    long ms = android.os.SystemClock.elapsedRealtime() - t0;
                    boolean ok = r.startsWith("通过");
                    if (ok) pass++;
                    report.put(c[0], r + " (" + ms + "ms)");
                    // 行级着色: 通过=绿 / 失败=红 / 信息=深灰(4.1 兼容 SpannableString)
                    int color = ok ? C_OK : (r.startsWith("失败") ? 0xFFD93025 : C_TEXT);
                    int start = ui.length();
                    ui.append(c[0]).append(": ").append(r).append('\n');
                    ui.setSpan(new android.text.style.ForegroundColorSpan(color),
                            start, ui.length(), android.text.Spanned.SPAN_EXCLUSIVE_EXCLUSIVE);
                }
                report.put("pass", pass);
                report.put("total", cases.length);
                report.put("version", appVersion());
                report.put("time", new java.text.SimpleDateFormat("MM-dd HH:mm:ss",
                        java.util.Locale.US).format(new java.util.Date()));
                try {
                    java.io.FileOutputStream out = openFileOutput("last_test.json", MODE_PRIVATE);
                    out.write(report.toString(1).getBytes("UTF-8"));
                    out.close();
                } catch (Exception ignored) {
                }
                text = "自动化 " + pass + "/" + cases.length + " · "
                        + new java.text.SimpleDateFormat("HH:mm:ss",
                                java.util.Locale.US).format(new java.util.Date())
                        + "\n" + ui;
            } catch (Exception e) {
                text = "自动化测试异常: " + e;
            }
            final CharSequence show = text;
            runOnUiThread(() -> {
                TextView tv = findViewById(R.id.tv_result);
                if (tv != null) tv.setText(show);
            });
        }, "auto-test").start();
    }

    private static String describe(int code) {
        if (code == 200) return "通过 · 页面正常取回 (HTTP 200)";
        if (code == 204) return "通过 · 连通性探测成功, 服务端按约定返回空内容 (HTTP 204)";
        if (code >= 200 && code < 300) return "通过 · 成功 (HTTP " + code + ")";
        if (code >= 300 && code < 400) return "通过 · 跳转跟随 (HTTP " + code + ")";
        if (code >= 400 && code < 500) return "未通过 · 对端拒绝 (HTTP " + code + ")";
        if (code >= 500) return "未通过 · 源站错误 (HTTP " + code + ")";
        return "未通过 · 未知状态 (HTTP " + code + ")";
    }

    /** 单站点探测。前缀: "socks://" 本机 SOCKS; "tlsip://" https://IP/(无SNI)。 */
    private static String probe(String urlStr) {
        try {
            if (urlStr.startsWith("tlsip://")) {
                String ip = urlStr.substring("tlsip://".length());
                java.net.URL u = new java.net.URL("https://" + ip + "/");
                javax.net.ssl.HttpsURLConnection c =
                        (javax.net.ssl.HttpsURLConnection) u.openConnection();
                c.setConnectTimeout(12000);
                c.setReadTimeout(12000);
                c.setSSLSocketFactory(tls12Factory());
                c.setHostnameVerifier((h, s) -> true);
                return describe(c.getResponseCode()) + " · TLS(无SNI)握手完成";
            }
            boolean viaSocks = urlStr.startsWith("socks://");
            java.net.URL url = new java.net.URL(viaSocks ? urlStr.substring(8) : urlStr);
            java.net.HttpURLConnection conn;
            if (viaSocks) {
                conn = (java.net.HttpURLConnection) url.openConnection(
                        new java.net.Proxy(java.net.Proxy.Type.SOCKS,
                                new java.net.InetSocketAddress("127.0.0.1", 10808)));
            } else {
                conn = (java.net.HttpURLConnection) url.openConnection();
            }
            conn.setConnectTimeout(12000);
            conn.setReadTimeout(12000);
            if ("https".equals(url.getProtocol())) {
                ((javax.net.ssl.HttpsURLConnection) conn).setSSLSocketFactory(tls12Factory());
            }
            int code = conn.getResponseCode();
            long bytesRead = 0;
            try (java.io.InputStream in = conn.getInputStream()) {
                byte[] b = new byte[8192];
                int n;
                while ((n = in.read(b)) > 0) {
                    bytesRead += n;
                    if (bytesRead > 3_000_000) break;
                }
            }
            return describe(code) + " · 收到 " + (bytesRead / 1024) + "KB";
        } catch (Exception e) {
            return "失败:" + e.getClass().getSimpleName();
        }
    }

    /** 强制 TLSv1.2 的 SSLSocketFactory(Android 4.1 默认不开)。 */
    private static javax.net.ssl.SSLSocketFactory tls12Factory() {
        final javax.net.ssl.SSLSocketFactory base =
                (javax.net.ssl.SSLSocketFactory) javax.net.ssl.SSLSocketFactory.getDefault();
        return new javax.net.ssl.SSLSocketFactory() {
            private java.net.Socket wrap(java.net.Socket s) {
                if (s instanceof javax.net.ssl.SSLSocket) {
                    ((javax.net.ssl.SSLSocket) s).setEnabledProtocols(new String[]{"TLSv1.2"});
                }
                return s;
            }

            public String[] getDefaultCipherSuites() { return base.getDefaultCipherSuites(); }
            public String[] getSupportedCipherSuites() { return base.getSupportedCipherSuites(); }

            public java.net.Socket createSocket(String host, int port) throws java.io.IOException {
                return wrap(base.createSocket(host, port));
            }
            public java.net.Socket createSocket(String host, int port,
                    java.net.InetAddress localHost, int localPort) throws java.io.IOException {
                return wrap(base.createSocket(host, port, localHost, localPort));
            }
            public java.net.Socket createSocket(java.net.InetAddress host, int port)
                    throws java.io.IOException {
                return wrap(base.createSocket(host, port));
            }
            public java.net.Socket createSocket(java.net.InetAddress address, int port,
                    java.net.InetAddress localAddress, int localPort) throws java.io.IOException {
                return wrap(base.createSocket(address, port, localAddress, localPort));
            }
            public java.net.Socket createSocket(java.net.Socket s, String host, int port,
                    boolean autoClose) throws java.io.IOException {
                return wrap(base.createSocket(s, host, port, autoClose));
            }
        };
    }

    /** 应用版本号(来自 PackageInfo.versionName; 读取失败给出显式占位)。 */
    private String appVersion() {
        try {
            return getPackageManager().getPackageInfo(getPackageName(), 0).versionName;
        } catch (Exception e) {
            return "unknown";
        }
    }

    // ---------------- 控件自绘 ----------------

    private int dp(int v) {
        return (int) (v * getResources().getDisplayMetrics().density + 0.5f);
    }

    private android.graphics.drawable.GradientDrawable pillBg(int color) {
        android.graphics.drawable.GradientDrawable g = new android.graphics.drawable.GradientDrawable();
        g.setShape(android.graphics.drawable.GradientDrawable.RECTANGLE);
        g.setCornerRadius(dp(8));
        g.setColor(color);
        return g;
    }

    private android.graphics.drawable.GradientDrawable outlineBg(int color) {
        android.graphics.drawable.GradientDrawable g = new android.graphics.drawable.GradientDrawable();
        g.setShape(android.graphics.drawable.GradientDrawable.RECTANGLE);
        g.setCornerRadius(dp(8));
        g.setColor(C_CARD);          // 不填色会默认纯黑实心(老坑), 必须显式白底
        g.setStroke(dp(1), color);
        return g;
    }

    private Button segBtn(String text, boolean sel) {
        Button b = new Button(this);
        b.setText(text);
        b.setTextSize(13);
        b.setAllCaps(false);
        b.setPadding(dp(14), dp(9), dp(14), dp(9));
        b.setTextColor(sel ? Color.WHITE : C_ACCENT);
        b.setBackgroundDrawable(sel ? pillBg(C_ACCENT) : outlineBg(C_ACCENT));
        LinearLayout.LayoutParams lp = new LinearLayout.LayoutParams(0,
                LinearLayout.LayoutParams.WRAP_CONTENT, 1f);
        lp.setMargins(dp(6), 0, dp(6), 0);
        b.setLayoutParams(lp);
        return b;
    }

    /** 节点列表适配器: 每行一张圆角卡(名称 + 类型/地址/参考延迟), 选中态描边强调色。 */
    private final class NodeAdapter extends android.widget.BaseAdapter {
        private final JSONArray arr;
        /** 过滤后的可见节点索引序列(不含自动行)。 */
        private final java.util.ArrayList<Integer> idx = new java.util.ArrayList<>();

        NodeAdapter(JSONArray a) {
            this.arr = a;
            resetIdx();
        }

        private void resetIdx() {
            idx.clear();
            for (int i = 0; i < arr.length(); i++) idx.add(i);
        }

        void setSelected(String sel) { this.cur = sel; notifyDataSetChanged(); }

        /** 搜索过滤: 空串=全量; 匹配名称/server/type/tags(大小写不敏感)。 */
        void setQuery(String q) {
            String k = q == null ? "" : q.trim().toLowerCase();
            idx.clear();
            if (k.isEmpty()) {
                resetIdx();
            } else {
                for (int i = 0; i < arr.length(); i++) {
                    try {
                        JSONObject o = arr.getJSONObject(i);
                        StringBuilder hay = new StringBuilder();
                        hay.append(o.optString("name")).append(' ')
                                .append(o.optString("server")).append(':')
                                .append(o.optString("port")).append(' ')
                                .append(o.optString("type")).append(' ');
                        if (o.optJSONArray("tags") != null) {
                            hay.append(o.optJSONArray("tags").toString());
                        }
                        if (hay.toString().toLowerCase().contains(k)) idx.add(i);
                    } catch (Exception ignored) {
                    }
                }
            }
            notifyDataSetChanged();
        }

        /** 节点索引 -> 列表位置(含自动行; 被过滤掉返回 -1)。 */
        int positionOf(int nodeIdx) {
            int at = idx.indexOf(Integer.valueOf(nodeIdx));
            return at < 0 ? -1 : at + 1;
        }

        /** 列表位置 -> 真实节点索引(过滤态与全量态通用, 供点击选路使用)。 */
        int nodeIndexOf(int position) {
            return idx.get(position - 1);
        }

        private String cur = "auto";

        @Override public int getCount() { return idx.size() + 1; }   // 第 0 行=自动行

        @Override public Object getItem(int p) { return null; }

        @Override public long getItemId(int p) { return p; }

        @Override
        public android.view.View getView(int p, android.view.View convert, android.view.ViewGroup parent) {
            LinearLayout card = new LinearLayout(parent.getContext());
            card.setOrientation(LinearLayout.HORIZONTAL);
            card.setGravity(android.view.Gravity.CENTER_VERTICAL);
            boolean isAuto = (p == 0);
            int nodeIdx = isAuto ? -1 : idx.get(p - 1);
            boolean chosen = isAuto ? "auto".equals(cur) : cur.equals("node-" + nodeIdx);
            TextView t1 = new TextView(parent.getContext());
            TextView t2 = new TextView(parent.getContext());
            String name, sub;
            if (isAuto) {
                name = "自动选路";
                sub = "sing-box urltest · 每 3 分钟全池探测取最快";
            } else {
                try {
                    JSONObject o = arr.getJSONObject(nodeIdx);
                    name = sanitize(o.optString("name"));
                    StringBuilder d = new StringBuilder();
                    d.append(o.optString("type")).append(' ').append(o.optString("server"))
                            .append(':').append(o.optInt("port"));
                    if (o.optJSONArray("tags") != null) {
                        d.append(" · ").append(o.optJSONArray("tags").toString());
                    }
                    sub = d.toString();
                } catch (Exception e) {
                    name = "#" + nodeIdx;
                    sub = "-";
                }
            }
            t1.setText((chosen ? "● " : "○ ") + name);
            t1.setTextSize(14);
            t1.setTextColor(chosen ? C_ACCENT : C_TEXT);
            t1.setTypeface(Typeface.DEFAULT_BOLD);
            t2.setText(sub);
            t2.setTextSize(11);
            t2.setTextColor(C_SUB);
            LinearLayout textCol = new LinearLayout(parent.getContext());
            textCol.setOrientation(LinearLayout.VERTICAL);
            textCol.addView(t1);
            textCol.addView(t2);
            card.addView(textCol, new LinearLayout.LayoutParams(0,
                    LinearLayout.LayoutParams.WRAP_CONTENT, 1f));
            // 右侧: 实测延迟(优先) / PC 参考延迟 / 选中标记 (key=节点索引)
            TextView chip = new TextView(parent.getContext());
            String chipText = "";
            if (!isAuto) {
                String measured = latencies.get(nodeIdx);
                if (measured != null) {
                    chipText = measured;
                } else {
                    try {
                        Object dg = arr.getJSONObject(nodeIdx).opt("delay_G");
                        if (dg != JSONObject.NULL && dg != null) {
                            chipText = "G " + arr.getJSONObject(nodeIdx).optInt("delay_G");
                        }
                    } catch (Exception ignored) {
                    }
                }
            }
            chip.setText(chosen ? ("当前" + (chipText.isEmpty() ? "" : " · " + chipText))
                    : (chipText.isEmpty() ? "" : chipText));
            chip.setTextSize(11);
            chip.setTextColor(chosen ? Color.WHITE : C_SUB);
            chip.setPadding(dp(8), dp(4), dp(8), dp(4));
            chip.setBackgroundDrawable(
                    chosen ? pillBg(C_ACCENT) : outlineBg(C_LINE));
            card.addView(chip);
            android.graphics.drawable.GradientDrawable bg =
                    new android.graphics.drawable.GradientDrawable();
            bg.setShape(android.graphics.drawable.GradientDrawable.RECTANGLE);
            bg.setCornerRadius(dp(10));
            bg.setColor(C_CARD);
            if (chosen) bg.setStroke(dp(2), C_ACCENT);
            card.setBackgroundDrawable(bg);
            // ListView 子项必须是 AbsListView.LayoutParams(否则 ClassCastException)
            int m = dp(8);
            android.widget.AbsListView.LayoutParams lp =
                    new android.widget.AbsListView.LayoutParams(
                            android.widget.AbsListView.LayoutParams.MATCH_PARENT,
                            android.widget.AbsListView.LayoutParams.WRAP_CONTENT);
            card.setPadding(m, m / 2, m, m / 2);
            card.setLayoutParams(lp);
            return card;
        }
    }

    /** 界面文本白名单化(emoji/代理对会撑爆 uiautomator 的 XML 序列化); 非白名单字符直接丢弃, 不留一连串问号。 */
    private static String sanitize(String s) {
        StringBuilder b = new StringBuilder();
        for (int i = 0; i < s.length(); i++) {
            char c = s.charAt(i);
            boolean ok = (c >= 0x20 && c <= 0x7E)
                    || (c >= 0x4E00 && c <= 0x9FFF)
                    || c == '·' || c == '—' || c == '–';
            if (ok) b.append(c);
        }
        return b.length() == 0 ? "?" : b.toString();
    }
}
