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
        android.widget.LinearLayout root = new android.widget.LinearLayout(this);
        root.setOrientation(android.widget.LinearLayout.VERTICAL);
        root.addView(btn);
        root.addView(test);
        android.widget.TextView tv = new android.widget.TextView(this);
        tv.setId(R.id.tv_result);
        tv.setPadding(12, 24, 12, 12);
        root.addView(tv);
        setContentView(root);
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
        startService(new Intent(this, VpnTunnel.class));
        Toast.makeText(this, "隧道服务已启动", Toast.LENGTH_SHORT).show();
    }

    /** 端到端自检: 不设任何代理直连 example.com —— 全局 VPN 下 App 自身流量也走
     *  tun→tun2socks→sing-box→节点, 能拿到 200 即证明整条独立链路可用。 */
    private void testViaProxy() {
        new Thread(() -> {
            String result;
            try {
                java.net.URL url = new java.net.URL("http://example.com/");
                // 端到端自检: 不设任何代理, 全局 VPN 下 App 自身流量走
                // tun->tun2socks->sing-box->节点; 拿到 200 即证明整条独立链路可用。
                java.net.HttpURLConnection conn =
                        (java.net.HttpURLConnection) url.openConnection();
                conn.setConnectTimeout(15000);
                conn.setReadTimeout(15000);
                int code = conn.getResponseCode();
                java.io.InputStream in = conn.getInputStream();
                byte[] buf = new byte[64];
                int n = in.read(buf);
                in.close();
                result = "HTTP " + code + " | 首段: "
                        + new String(buf, 0, Math.max(n, 0)).replace("\n", " ").trim();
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
}
