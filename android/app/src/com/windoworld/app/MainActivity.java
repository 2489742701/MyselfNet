package com.windoworld.app;

import android.app.Activity;
import android.content.Intent;
import android.net.VpnService;
import android.os.Bundle;
import android.os.Handler;
import android.os.Looper;
import android.widget.Button;
import android.widget.TextView;
import android.widget.Toast;
import android.graphics.Color;
import android.view.Gravity;
import android.view.View;
import android.widget.LinearLayout;
import android.widget.ScrollView;
import android.text.method.ScrollingMovementMethod;

/**
 * windoworld 安卓端主界面。
 *
 * 和 Windows 版一样的交互：一个按钮启动，自动拉订阅、启动核心、选最优线路。
 * 核心用内嵌的 mihomo (libs/libmihomo.so)，通过 VpnService 建立 TUN 后把 fd 传给核心。
 */
public class MainActivity extends Activity {

    public static MainActivity instance;
    private TextView tvStatus;
    private TextView tvRoute;
    private TextView tvLog;
    private Button btnToggle;
    private Button btnTest;
    private ScrollView logScroll;
    private final Handler ui = new Handler(Looper.getMainLooper());
    private boolean running = false;

    @Override
    protected void onCreate(Bundle savedInstanceState) {
        super.onCreate(savedInstanceState);
        instance = this;
        setContentView(buildUi());
        refreshState();
    }

    private View buildUi() {
        LinearLayout root = new LinearLayout(this);
        root.setOrientation(LinearLayout.VERTICAL);
        root.setBackgroundColor(Color.parseColor("#0f1116"));
        root.setPadding(dp(20), dp(24), dp(20), dp(12));

        TextView title = new TextView(this);
        title.setText("windoworld");
        title.setTextColor(Color.parseColor("#e8eaf0"));
        title.setTextSize(24);
        title.setTypeface(null, android.graphics.Typeface.BOLD);
        root.addView(title);

        tvStatus = new TextView(this);
        tvStatus.setText("● 未连接");
        tvStatus.setTextColor(Color.parseColor("#8b93a7"));
        tvStatus.setTextSize(13);
        tvStatus.setPadding(0, dp(6), 0, 0);
        root.addView(tvStatus);

        tvRoute = new TextView(this);
        tvRoute.setText("当前线路: —");
        tvRoute.setTextColor(Color.parseColor("#4f8cff"));
        tvRoute.setTextSize(14);
        tvRoute.setPadding(0, dp(14), 0, dp(4));
        root.addView(tvRoute);

        btnToggle = new Button(this);
        btnToggle.setText("启动代理");
        btnToggle.setTextSize(17);
        btnToggle.setAllCaps(false);
        btnToggle.setOnClickListener(new View.OnClickListener() {
            public void onClick(View v) { onToggle(); }
        });
        LinearLayout.LayoutParams lp = new LinearLayout.LayoutParams(
                LinearLayout.LayoutParams.MATCH_PARENT, dp(56));
        lp.topMargin = dp(16);
        root.addView(btnToggle, lp);

        btnTest = new Button(this);
        btnTest.setText("测速选最优");
        btnTest.setAllCaps(false);
        LinearLayout.LayoutParams lp2 = new LinearLayout.LayoutParams(
                LinearLayout.LayoutParams.MATCH_PARENT, dp(46));
        lp2.topMargin = dp(8);
        root.addView(btnTest, lp2);
        btnTest.setOnClickListener(new View.OnClickListener() {
            public void onClick(View v) {
                appendLog("开始测速…");
                new Thread(new Runnable() {
                    public void run() { VpnRunner.test(MainActivity.this); }
                }).start();
            }
        });

        TextView logTitle = new TextView(this);
        logTitle.setText("运行日志");
        logTitle.setTextColor(Color.parseColor("#8b93a7"));
        logTitle.setTextSize(12);
        logTitle.setPadding(0, dp(18), 0, dp(4));
        root.addView(logTitle);

        logScroll = new ScrollView(this);
        tvLog = new TextView(this);
        tvLog.setTextColor(Color.parseColor("#c8d0e0"));
        tvLog.setTextSize(11);
        tvLog.setTypeface(android.graphics.Typeface.MONOSPACE);
        tvLog.setMovementMethod(new ScrollingMovementMethod());
        logScroll.addView(tvLog);
        LinearLayout.LayoutParams lp3 = new LinearLayout.LayoutParams(
                LinearLayout.LayoutParams.MATCH_PARENT, 0, 1f);
        root.addView(logScroll, lp3);

        return root;
    }

    private int dp(int v) {
        return Math.round(getResources().getDisplayMetrics().density * v);
    }

    private void onToggle() {
        if (running) {
            ProxyService.stop(this);
        } else {
            Intent i = VpnService.prepare(this);
            if (i != null) {
                startActivityForResult(i, 1);
            } else {
                startService();
            }
        }
    }

    @Override
    protected void onActivityResult(int requestCode, int resultCode, Intent data) {
        super.onActivityResult(requestCode, resultCode, data);
        if (requestCode == 1) {
            if (resultCode == RESULT_OK) startService();
            else toast("需要授权 VPN 才能使用");
        }
    }

    private void startService() {
        appendLog("启动中…");
        Intent svc = new Intent(this, ProxyService.class);
        svc.setAction(ProxyService.ACTION_START);
        startForegroundService(svc);
    }

    public void refreshState() {
        running = ProxyService.isRunning;
        ui.post(new Runnable() { public void run() {
            if (running) {
                btnToggle.setText("停止代理");
                tvStatus.setText("● 已连接");
                tvStatus.setTextColor(Color.parseColor("#2ecc71"));
            } else {
                btnToggle.setText("启动代理");
                tvStatus.setText("● 未连接");
                tvStatus.setTextColor(Color.parseColor("#8b93a7"));
            }
            String best = State.get(MainActivity.this, "best", "");
            if (!best.isEmpty()) tvRoute.setText("当前线路: " + best);
        }});
    }

    public void appendLog(String msg) {
        ui.post(new Runnable() { public void run() {
            tvLog.append(msg + "\n");
            logScroll.post(new Runnable() { public void run() {
                logScroll.fullScroll(View.FOCUS_DOWN);
            }});
        }});
    }

    public void setRoute(String name, String detail) {
        ui.post(new Runnable() { public void run() {
            tvRoute.setText("当前线路: " + name + (detail.isEmpty() ? "" : "  (" + detail + ")"));
        }});
    }

    private void toast(String s) {
        ui.post(new Runnable() { public void run() {
            Toast.makeText(MainActivity.this, s, Toast.LENGTH_SHORT).show();
        }});
    }
}
