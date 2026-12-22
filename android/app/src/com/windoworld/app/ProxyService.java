package com.windoworld.app;

import android.app.Notification;
import android.app.NotificationChannel;
import android.app.NotificationManager;
import android.app.PendingIntent;
import android.content.Context;
import android.content.Intent;
import android.net.VpnService;
import android.os.Build;
import android.os.ParcelFileDescriptor;

import java.io.File;
import java.net.HttpURLConnection;
import java.net.URL;
import java.util.ArrayList;
import java.util.List;

/**
 * VPN 服务: 建 TUN, 拉订阅, 启动 mihomo 核心并把 tun fd 交给它。
 *
 * 核心以内嵌 Windows 版同一套 mihomo, 读取生成的 config.yaml, 通过 -tunfd 接管流量。
 */
public class ProxyService extends VpnService implements Runnable {

    public static final String ACTION_START = "com.windoworld.app.START";
    public static final String ACTION_STOP = "com.windoworld.app.STOP";
    public static volatile boolean isRunning = false;

    private static final String CHANNEL = "windoworld";
    private static final int NOTIF_ID = 1001;
    private static final String SUB_URL =
            "https://windoworld.localhost.cc/sfa_subscription.json";

    private Thread worker;
    private ParcelFileDescriptor tun;
    private Process core;
    private volatile boolean stopping = false;

    @Override
    public int onStartCommand(Intent intent, int flags, int startId) {
        if (intent != null && ACTION_STOP.equals(intent.getAction())) {
            stopSelf();
            return START_NOT_STICKY;
        }
        startForeground(NOTIF_ID, buildNotification("正在启动…"));
        if (!isRunning) {
            worker = new Thread(this, "windoworld-core");
            worker.start();
        }
        return START_STICKY;
    }

    @Override
    public void run() {
        try {
            log("准备核心…");
            // Android 10+ 只允许执行 nativeLibraryDir 下的二进制;
            // APK 里打包了 lib/arm64-v8a/libmihomo.so, 系统会解压到 nativeLibraryDir。
            File exeReal = null;
            File nativeDir = new File(getApplicationInfo().nativeLibraryDir);
            File nl = new File(nativeDir, "libmihomo.so");
            if (nl.exists() && nl.length() > 1_000_000) {
                nl.setExecutable(true);
                exeReal = nl;
                log("使用 native 库: " + nl.getAbsolutePath());
            } else {
                // 旧系统兜底: 从 assets 释放到 filesDir
                exeReal = CoreInstaller.ensureCore(this);
                exeReal.setExecutable(true);
                log("使用 filesDir 核心 (旧系统)");
            }
            log("核心已就绪: " + exeReal.getAbsolutePath());

            log("拉取订阅…");
            String yaml = fetchConfig();
            if (yaml == null) {
                log("✗ 订阅拉取失败");
                stopSelf();
                return;
            }
            File cfg = new File(getFilesDir(), "config.yaml");
            try (java.io.FileOutputStream fos = new java.io.FileOutputStream(cfg)) {
                fos.write(yaml.getBytes("UTF-8"));
            }
            log("配置已写入 (" + yaml.length() + " 字符)");

            // 建 TUN (IPv4 简单配置, 与 Windows 版一致的最小可用集)
            Builder b = new Builder()
                    .setSession("windoworld")
                    .setMtu(1500)
                    .addAddress("172.19.0.1", 30)
                    .addRoute("0.0.0.0", 0)
                    .addDnsServer("1.1.1.1")
                    .addDnsServer("8.8.8.8");
            try {
                b.addDisallowedApplication(getPackageName());
            } catch (Exception ignored) {
            }
            tun = b.establish();
            if (tun == null) {
                log("✗ TUN 建立失败");
                stopSelf();
                return;
            }
            log("TUN 已建立 fd=" + tun.getFd());

            List<String> cmd = new ArrayList<>();
            cmd.add(exeReal.getAbsolutePath());
            cmd.add("-d");
            cmd.add(getFilesDir().getAbsolutePath());
            cmd.add("-f");
            cmd.add(cfg.getAbsolutePath());
            cmd.add("-tunfd");
            cmd.add(String.valueOf(tun.getFd()));
            cmd.add("-tunmtu");
            cmd.add("1500");

            log("启动核心…");
            ProcessBuilder pb = new ProcessBuilder(cmd);
            pb.redirectErrorStream(true);
            pb.environment().put("MIHOMO_HOME", getFilesDir().getAbsolutePath());
            pb.environment().put("LD_LIBRARY_PATH", nativeDir.getAbsolutePath());
            core = pb.start();
            isRunning = true;
            notifyUi();
            updateNotification("已连接");

            // 把核心输出转进日志
            try (java.io.BufferedReader r = new java.io.BufferedReader(
                    new java.io.InputStreamReader(core.getInputStream()))) {
                String line;
                while ((line = r.readLine()) != null) {
                    log(line);
                    if (stopping) break;
                }
            }
            core.waitFor();
            log("核心已退出 code=" + core.exitValue());
        } catch (Exception e) {
            log("✗ " + e.getClass().getSimpleName() + ": " + e.getMessage());
        } finally {
            cleanup();
        }
    }

    /** 拉订阅: 直连自建站; 失败则回退到镜像。 */
    private String fetchConfig() {
        String[] urls = {
                SUB_URL,
                "https://ghproxy.net/https://raw.githubusercontent.com/2489742701/MyselfNet/master/output/sfa_subscription.json",
        };
        for (String u : urls) {
            try {
                HttpURLConnection c = (HttpURLConnection) new URL(u).openConnection();
                c.setConnectTimeout(15000);
                c.setReadTimeout(30000);
                c.setRequestProperty("User-Agent", "windoworld-android");
                if (c.getResponseCode() != 200) continue;
                java.io.ByteArrayOutputStream bos = new java.io.ByteArrayOutputStream();
                try (java.io.InputStream in = c.getInputStream()) {
                    byte[] buf = new byte[1 << 16];
                    int n;
                    while ((n = in.read(buf)) > 0) bos.write(buf, 0, n);
                }
                String s = new String(bos.toByteArray(), "UTF-8");
                if (s.contains("outbounds")) return s;
            } catch (Exception e) {
                log("  订阅源失败: " + e.getClass().getSimpleName());
            }
        }
        return null;
    }

    private void cleanup() {
        isRunning = false;
        try {
            if (core != null) core.destroy();
        } catch (Exception ignored) {
        }
        try {
            if (tun != null) tun.close();
        } catch (Exception ignored) {
        }
        tun = null;
        core = null;
        notifyUi();
    }

    private void notifyUi() {
        if (MainActivity.instance != null) MainActivity.instance.refreshState();
    }

    public static void stop(Context ctx) {
        Intent i = new Intent(ctx, ProxyService.class);
        i.setAction(ACTION_STOP);
        ctx.startService(i);
    }

    @Override
    public void onDestroy() {
        stopping = true;
        cleanup();
        super.onDestroy();
    }

    private void log(String s) {
        android.util.Log.i("windoworld", s);
        if (MainActivity.instance != null) MainActivity.instance.appendLog(s);
    }

    private Notification buildNotification(String text) {
        NotificationManager nm = getSystemService(NotificationManager.class);
        if (Build.VERSION.SDK_INT >= 26) {
            NotificationChannel ch = new NotificationChannel(CHANNEL, "windoworld",
                    NotificationManager.IMPORTANCE_LOW);
            nm.createNotificationChannel(ch);
        }
        PendingIntent pi = PendingIntent.getActivity(this, 0,
                new Intent(this, MainActivity.class), PendingIntent.FLAG_IMMUTABLE);
        Notification.Builder b = (Build.VERSION.SDK_INT >= 26)
                ? new Notification.Builder(this, CHANNEL)
                : new Notification.Builder(this);
        return b.setContentTitle("windoworld")
                .setContentText(text)
                .setSmallIcon(android.R.drawable.ic_menu_compass)
                .setContentIntent(pi)
                .setOngoing(true)
                .build();
    }

    private void updateNotification(String text) {
        NotificationManager nm = getSystemService(NotificationManager.class);
        nm.notify(NOTIF_ID, buildNotification(text));
    }
}
