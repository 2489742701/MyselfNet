package com.windoworld.retro41;

import android.app.Activity;
import android.content.Intent;
import android.net.VpnService;
import android.os.Bundle;
import android.widget.Button;
import android.widget.Toast;

import org.json.JSONObject;

/** M1 摸底: 验证 Android 4.1 上 VpnService 授权与 TUN 建立是否可用。 */
public class MainActivity extends Activity {

    private static final int REQ_VPN = 1;

    /** 当前选择(与 VpnTunnel 共用同一份 filesDir/selected.txt)。 */
    private String selected = "auto";

    @Override
    protected void onCreate(Bundle savedInstanceState) {
        super.onCreate(savedInstanceState);
        // 标题栏(顶栏)同样带版本号, 与界面内大标题一致, 单一来源=versionName
        setTitle("Retro41 v" + appVersion());
        android.widget.LinearLayout root = new android.widget.LinearLayout(this);
        root.setOrientation(android.widget.LinearLayout.VERTICAL);

        // 版本号放在最显眼位置: 顶部大字号标题, 从包信息读取(与 versionName 单一来源)
        android.widget.TextView title = new android.widget.TextView(this);
        title.setText("Retro41 v" + appVersion());
        title.setTextSize(20);
        title.setTypeface(title.getTypeface(), android.graphics.Typeface.BOLD);
        title.setPadding(24, 32, 24, 8);
        root.addView(title);
        android.widget.TextView sub = new android.widget.TextView(this);
        sub.setText("节点池与自动选路 (目标 Android 4.1 / 4.4)");
        sub.setPadding(24, 0, 24, 12);
        root.addView(sub);

        // 节点列表: 第一项为「自动选路线」(urltest), 其后为池内节点
        final java.util.List<java.util.HashMap<String, String>> rows = new java.util.ArrayList<>();
        final android.widget.ListView list = new android.widget.ListView(this);
        list.setAdapter(new android.widget.SimpleAdapter(
                this, rows, android.R.layout.simple_list_item_2,
                new String[]{"title", "desc"}, new int[]{android.R.id.text1, android.R.id.text2}));
        list.setOnItemClickListener((parent, view, position, id) -> onPick(position));
        try {
            selected = readSelected();
            for (String s : buildNodeSummaries()) {
                java.util.HashMap<String, String> m = new java.util.HashMap<>();
                int bar = s.indexOf('|');
                m.put("title", s.substring(0, bar));
                m.put("desc", s.substring(bar + 1));
                rows.add(m);
            }
        } catch (Exception e) {
            android.util.Log.e("retro41", "load nodes failed", e);
        }
        root.addView(list, new android.widget.LinearLayout.LayoutParams(
                android.view.ViewGroup.LayoutParams.MATCH_PARENT, 0, 1f));

        Button btn = new Button(this);
        btn.setText("连接 VPN");
        btn.setOnClickListener(v -> {
            Intent prepare = VpnService.prepare(MainActivity.this);
            if (prepare != null) {
                // 系统会弹出「网络连接请求」(钥匙图标) —— 这是第一阶梯成立的前提
                startActivityForResult(prepare, REQ_VPN);
            } else {
                startTunnel();
            }
        });
        Button test = new Button(this);
        test.setText("测试经代理出网");
        test.setOnClickListener(v -> testViaProxy());
        Button auto = new Button(this);
        auto.setText("自动化测试");
        auto.setOnClickListener(v -> runAutoTest());
        android.widget.LinearLayout btns = new android.widget.LinearLayout(this);
        btns.setOrientation(android.widget.LinearLayout.HORIZONTAL);
        btns.addView(btn);
        btns.addView(test);
        btns.addView(auto);
        root.addView(btns);
        android.widget.TextView tv = new android.widget.TextView(this);
        tv.setId(R.id.tv_result);
        tv.setPadding(12, 24, 12, 12);
        root.addView(tv);
        highlightSelected(list, rows);
        setContentView(root);
        // 「指令触发」入口: adb shell am broadcast -a com.windoworld.retro41.RUN_TEST
        if (getIntent() != null && getIntent().getBooleanExtra("autotest", false)) {
            runAutoTest();
        }
    }

    @Override
    protected void onNewIntent(Intent intent) {
        super.onNewIntent(intent);
        // 广播复用已存在的 Activity 实例时走这里(FLAG_SINGLE_TOP)
        if (intent != null && intent.getBooleanExtra("autotest", false)) {
            setIntent(intent);
            runAutoTest();
        }
    }

    /** 状态码翻译成人话(界面/报告不直接甩数字)。 */
    private static String describe(int code) {
        if (code == 200) return "通过 · 页面正常取回 (HTTP 200)";
        if (code == 204) return "通过 · 连通性探测成功, 服务端按约定返回空内容 (HTTP 204)";
        if (code >= 200 && code < 300) return "通过 · 成功 (HTTP " + code + ")";
        if (code >= 300 && code < 400) return "通过 · 跳转跟随 (HTTP " + code + ")";
        if (code >= 400 && code < 500) return "未通过 · 对端拒绝 (HTTP " + code + ")";
        if (code >= 500) return "未通过 · 源站错误 (HTTP " + code + ")";
        return "未通过 · 未知状态 (HTTP " + code + ")";
    }

    /** 单站点探测。urlStr 前缀 "socks://" 时改经本机 SOCKS; "tlsip://" 走 https://IP/(不发SNI+放宽校验)。 */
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
                c.setHostnameVerifier((h, s) -> true);   // 仅测试: 任何 HTTP 应答都算 TLS 握手完成
                int code = c.getResponseCode();
                return describe(code) + " · TLS(无SNI)握手完成";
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
                ((javax.net.ssl.HttpsURLConnection) conn)
                        .setSSLSocketFactory(tls12Factory());
            }
            int code = conn.getResponseCode();
            // 真实读取响应体并计量: 大响应/分片问题只能靠"把数据拉回来"暴露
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

    /** 自动化测试: 多站点端到端; 结果同时落 files/last_test.json 供指令读取。 */
    private void runAutoTest() {
        new Thread(() -> {
            String text;
            try {
                JSONObject report = new JSONObject();
                StringBuilder ui = new StringBuilder();
                String[][] cases = {
                        {"example_http", "http://example.com/"},
                        {"google_204", "https://www.google.com/generate_204"},
                        // 白名单验证: 国内站应直连(不经节点)
                        {"baidu_cn", "https://www.baidu.com/"},
                        {"bing_cn", "https://cn.bing.com/"},
                        // 对照: 国际版 bing, 区分「CN 站点特有」还是「路径对所有 bing 域生效」
                        {"bing_intl", "https://www.bing.com/"},
                        // 对照: 大响应下载(100KB), 判定「分片/大包受损」假设
                        {"big_download", "https://speed.cloudflare.com/__down?bytes=100000"},
                        // 对照: 同一路径(direct+protect)对不同 CDN IP 的可达性
                        {"raw_ip_baidu", "http://103.235.47.188/"},
                        {"raw_ip_bing", "http://202.89.233.100/"},
                        // SNI 判别: 直连 IP 的 443(不发 SNI, 放宽域名校验), 任何 HTTP 应答即 TLS 握手完成
                        {"tls_ip_baidu_nosni", "tlsip://103.235.47.188/"},
                        {"tls_ip_bing_nosni", "tlsip://202.89.233.100/"},
                };
                int pass = 0;
                for (String[] c : cases) {
                    long t0 = android.os.SystemClock.elapsedRealtime();
                    String r = probe(c[1]);
                    long ms = android.os.SystemClock.elapsedRealtime() - t0;
                    if (r.startsWith("通过")) pass++;
                    report.put(c[0], r + " (" + ms + "ms)");
                    ui.append(c[0]).append(": ").append(r).append(" (").append(ms).append("ms)\n");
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
                text = "自动化 " + pass + "/" + cases.length + "\n" + ui;
            } catch (Exception e) {
                text = "自动化测试异常: " + e;
            }
            final String show = text;
            runOnUiThread(() -> {
                android.widget.TextView tv = findViewById(R.id.tv_result);
                if (tv != null) tv.setText(show);
            });
        }, "auto-test").start();
    }

    /** 高亮当前选择行(0=自动)。 */
    private void highlightSelected(android.widget.ListView list,
                                   java.util.List<java.util.HashMap<String, String>> rows) {
        int idx = 0;
        if (!"auto".equals(selected)) {
            try {
                idx = Integer.parseInt(selected.substring("node-".length())) + 1;
            } catch (NumberFormatException ignored) {
            }
        }
        if (idx >= 0 && idx < list.getChildCount()) {
            list.getChildAt(idx).setBackgroundColor(0xFFDDDDFF);
        }
    }

    /** 选中节点: 写 selected.txt; 隧道在跑则重启服务使新配置生效。 */
    private void onPick(int position) {
        selected = (position == 0) ? "auto" : ("node-" + (position - 1));
        try {
            java.io.FileOutputStream out =
                    openFileOutput("selected.txt", MODE_PRIVATE);
            out.write(selected.getBytes("UTF-8"));
            out.close();
        } catch (Exception e) {
            android.util.Log.e("retro41", "save selected failed", e);
        }
        Toast.makeText(this, "已选择: " + selected, Toast.LENGTH_SHORT).show();
        if (tunnelRunning()) {
            // 切换必须强制重建内核: stopService 是异步的, 紧随其后的 startService
            // 可能被 VpnTunnel 的幂等判断当成重复请求跳过(实测切换不生效)。
            stopService(new Intent(this, VpnTunnel.class));
            try {
                Thread.sleep(700);
            } catch (InterruptedException ignored) {
            }
            Intent svc = new Intent(this, VpnTunnel.class);
            svc.putExtra("force", true);
            startService(svc);
        }
        recreate();
    }

    private boolean tunnelRunning() {
        android.app.ActivityManager am =
                (android.app.ActivityManager) getSystemService(ACTIVITY_SERVICE);
        for (android.app.ActivityManager.RunningServiceInfo s :
                am.getRunningServices(Integer.MAX_VALUE)) {
            if (VpnTunnel.class.getName().equals(s.service.getClassName())) return true;
        }
        return false;
    }

    /** 读选择; 读节点池摘要(名字|描述)。 */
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

    private java.util.List<String> buildNodeSummaries() throws Exception {
        java.util.List<String> out = new java.util.ArrayList<>();
        out.add("自动选路线|sing-box urltest · 每 3 分钟全池探测取最快");
        java.io.File f = new java.io.File(getFilesDir(), "nodes.json");
        JSONObject root;
        try (java.io.FileInputStream in = new java.io.FileInputStream(f)) {
            byte[] buf = new byte[(int) f.length()];
            int n = in.read(buf);
            root = new JSONObject(new String(buf, 0, Math.max(n, 0), "UTF-8"));
        } catch (Exception e) {
            java.io.InputStream in = getAssets().open("nodes.json");
            byte[] buf = new byte[in.available()];
            int n = in.read(buf);
            in.close();
            root = new JSONObject(new String(buf, 0, Math.max(n, 0), "UTF-8"));
        }
        org.json.JSONArray nodes = root.getJSONArray("nodes");
        for (int i = 0; i < nodes.length(); i++) {
            JSONObject o = nodes.getJSONObject(i);
            StringBuilder d = new StringBuilder();
            d.append(o.optString("type")).append(' ');
            d.append(o.optString("server")).append(':').append(o.optInt("port"));
            if (o.has("delay_G") && o.opt("delay_G") != JSONObject.NULL) {
                d.append(" · G ").append(o.optInt("delay_G")).append("ms");
            }
            String tags = o.optJSONArray("tags") != null ? o.optJSONArray("tags").toString() : "";
            if (!tags.isEmpty()) d.append(" · ").append(tags);
            out.add(sanitize(o.optString("name")) + "|" + d);
        }
        return out;
    }

    /**
     * 界面文本白名单化: 只留 ASCII 可打印 + 中日韩汉字 + 常用符号。
     * (节点名常带 emoji/代理对, 会撑爆 uiautomator 的 XML 序列化导致取证 dump 崩溃)
     */
    private static String sanitize(String s) {
        StringBuilder b = new StringBuilder();
        for (int i = 0; i < s.length(); i++) {
            char c = s.charAt(i);
            boolean ok = (c >= 0x20 && c <= 0x7E)
                    || (c >= 0x4E00 && c <= 0x9FFF)
                    || c == '·' || c == '—' || c == '–';
            b.append(ok ? c : '?');
        }
        return b.toString();
    }

    /** 应用版本号(来自 PackageInfo.versionName; 读取失败时给出显式占位, 不静默)。 */
    private String appVersion() {
        try {
            return getPackageManager().getPackageInfo(getPackageName(), 0).versionName;
        } catch (Exception e) {
            return "unknown";
        }
    }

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
        android.util.Log.i("retro41", "tunnel start, app version=" + appVersion());
        startService(new Intent(this, VpnTunnel.class));
        Toast.makeText(this, "隧道服务已启动 (Retro41 v" + appVersion() + ")",
                Toast.LENGTH_SHORT).show();
    }

    /** 端到端自检: 直连 example.com / google, 全局 VPN 下 App 自身流量也走
     *  tun→tun2socks→sing-box→节点; 能拿到 200/204 即证明整条独立链路可用。
     *  实验项: Android 4.1 默认只用 TLSv1.0, Google/Bing 等已拒收老握手 ——
     *  这里强制 TLSv1.2 再试, 用来判定「站点被关闭」是否由客户端 TLS 版本引起。 */
    private void testViaProxy() {
        new Thread(() -> {
            String result;
            try {
                java.net.URL url = new java.net.URL("https://www.google.com/generate_204");
                java.net.HttpURLConnection conn =
                        (java.net.HttpURLConnection) url.openConnection();
                conn.setConnectTimeout(15000);
                conn.setReadTimeout(15000);
                if ("https".equals(url.getProtocol())) {
                    ((javax.net.ssl.HttpsURLConnection) conn)
                            .setSSLSocketFactory(tls12Factory());
                }
                int code = conn.getResponseCode();
                result = "HTTP " + code + " (TLS1.2 强制)";
            } catch (Exception e) {
                result = "失败: " + e.getClass().getSimpleName() + ": " + e.getMessage();
            }
            final String text = result;
            runOnUiThread(() -> {
                android.widget.TextView tv = findViewById(R.id.tv_result);
                if (tv != null) tv.setText(text);
                Toast.makeText(this, text, Toast.LENGTH_LONG).show();
            });
        }, "proxy-test").start();
    }

    /** 包装默认 SSLSocketFactory, 建连后强制启用 TLSv1.2 (Android 4.1 默认不开)。 */
    private static javax.net.ssl.SSLSocketFactory tls12Factory() {
        final javax.net.ssl.SSLSocketFactory base =
                (javax.net.ssl.SSLSocketFactory) javax.net.ssl.SSLSocketFactory.getDefault();
        return new javax.net.ssl.SSLSocketFactory() {
            private java.net.Socket wrap(java.net.Socket s) {
                if (s instanceof javax.net.ssl.SSLSocket) {
                    ((javax.net.ssl.SSLSocket) s)
                            .setEnabledProtocols(new String[]{"TLSv1.2"});
                }
                return s;
            }

            @Override public String[] getDefaultCipherSuites() { return base.getDefaultCipherSuites(); }
            @Override public String[] getSupportedCipherSuites() { return base.getSupportedCipherSuites(); }

            @Override public java.net.Socket createSocket(String host, int port) throws java.io.IOException {
                return wrap(base.createSocket(host, port));
            }
            @Override public java.net.Socket createSocket(String host, int port,
                    java.net.InetAddress localHost, int localPort) throws java.io.IOException {
                return wrap(base.createSocket(host, port, localHost, localPort));
            }
            @Override public java.net.Socket createSocket(java.net.InetAddress host, int port)
                    throws java.io.IOException {
                return wrap(base.createSocket(host, port));
            }
            @Override public java.net.Socket createSocket(java.net.InetAddress address, int port,
                    java.net.InetAddress localAddress, int localPort) throws java.io.IOException {
                return wrap(base.createSocket(address, port, localAddress, localPort));
            }
            @Override public java.net.Socket createSocket(java.net.Socket s, String host, int port,
                    boolean autoClose) throws java.io.IOException {
                return wrap(base.createSocket(s, host, port, autoClose));
            }
        };
    }
}
