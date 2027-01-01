package com.windoworld.retro41;

import android.app.Activity;
import android.content.Intent;
import android.net.VpnService;
import android.os.Bundle;
import android.widget.Button;
import android.widget.Toast;

/** M1 摸底: 验证 Android 4.1 上 VpnService 授权与 TUN 建立是否可用。 */
public class MainActivity extends Activity {

    private static final int REQ_VPN = 1;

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
        title.setPadding(24, 32, 24, 16);
        root.addView(title);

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
        root.addView(btn);
        root.addView(test);
        android.widget.TextView tv = new android.widget.TextView(this);
        tv.setId(R.id.tv_result);
        tv.setPadding(12, 24, 12, 12);
        root.addView(tv);
        setContentView(root);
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
