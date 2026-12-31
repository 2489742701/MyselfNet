package com.windoworld.retro41;

import android.app.Notification;
import android.app.PendingIntent;
import android.app.Service;
import android.content.Intent;
import android.net.LocalServerSocket;
import android.net.LocalSocket;
import android.net.LocalSocketAddress;
import android.net.VpnService;
import android.os.Build;
import android.os.ParcelFileDescriptor;
import android.util.Log;

import org.json.JSONObject;

import java.io.File;
import java.io.FileDescriptor;
import java.io.FileOutputStream;
import java.lang.reflect.Field;
import java.lang.reflect.Method;
import java.io.InputStream;
import java.io.OutputStream;

/**
 * 第一阶梯完整链路 (全部实测过的部件):
 *   本服务: VpnService 建 TUN → tun2socks 把全机 TCP 灌进本机 SOCKS(127.0.0.1:10808)
 *   内核:   sing-box 子进程 (socks 入站 + 直连节点的代理出站, route.auto_detect_interface
 *           让它的出站绑定物理网卡 —— 全局 VPN 下防自环的关键)。
 *
 *   编译产物: jniLibs/{x86,armeabi-v7a}/libtunnative.so (fork/exec 继承 TUN fd),
 *             assets/{singbox,tun2socks}_{x86,armv7} + node.json。
 */
public class VpnTunnel extends VpnService {

    private static final String TAG = "retro41";

    private ParcelFileDescriptor tun;
    private Process singbox;
    private LocalServerSocket protectServer;

    @Override
    public int onStartCommand(Intent intent, int flags, int startId) {
        boolean stopRequested = intent != null && intent.getBooleanExtra("stop", false);
        if (stopRequested) {
            stopAll();
            stopSelf();
            return START_NOT_STICKY;
        }
        try {
            // 幂等: 服务被重复 start (每次点击都会触发) 时, 已有实例在跑就不再起第二套,
            // 否则内核会因入站端口冲突 FATAL, 且两份 TUN 互相打架。
            boolean alive = false;
            if (singbox != null) {
                try {
                    singbox.exitValue();          // 已退出 -> 抛异常
                } catch (IllegalThreadStateException e) {
                    alive = true;                 // API16 没有 Process.isAlive()
                }
            }
            if (alive && tun != null) {
                Log.i(TAG, "already running, skip");
                return START_STICKY;
            }
            String abi = Build.CPU_ABI;   // SUPPORTED_ABIS 是 API 21+; 本 App 目标 API16
            boolean x86 = abi != null && abi.contains("x86");
            String suffix = x86 ? "_x86" : "_armv7";

            // force-stop 未必杀得掉 fork 出的旧内核进程 (实测两次残留, 占着 10808 让
            // 新一轮 FATAL)。同 uid 进程允许互杀, 这里先把 /proc 里 cmdline 带
            // files/singbox 的残留清掉, 保证入站端口可用。
            killStaleSingbox();

            File dir = getFilesDir();
            File sbox = new File(dir, "singbox");
            File t2s = new File(dir, "tun2socks");
            copyAsset("singbox" + suffix, sbox);
            copyAsset("tun2socks" + suffix, t2s);
            chmod(sbox);
            chmod(t2s);

            String nodeJson = readAsset("node.json");
            JSONObject node = new JSONObject(nodeJson);
            File cfgFile = new File(dir, "sb_config.json");
            // Android 4.x 原生的 VPN 自环防护 = VpnService.protect(int)。
            // sing-box 的 protect_path 机制: 内核每次拨号前把待连接 fd 用
            // SCM_RIGHTS 发到该 unix socket, App 侧 protect(fd) 后回一字节回执,
            // socket 即被绑到物理网络, 不再灌回 tun。JB 源码 VpnService.java 有
            // protect(int), API16 可用。
            startProtectServer(new File(dir, "protect.sock").getAbsolutePath());
            try {
                Thread.sleep(400);      // 等 protect server 完成 bind/listen
            } catch (InterruptedException ignored) {
            }
            writeText(cfgFile, buildSbConfig(node));

            // 1) 先起内核 (出站直连节点服务器, 不经 tun; 日志落盘便于诊断)
            ProcessBuilder pb = new ProcessBuilder(
                    sbox.getAbsolutePath(), "run", "-c", cfgFile.getAbsolutePath());
            pb.redirectErrorStream(true);
            File sbLog = new File(dir, "sb.log");
            // API16 没有 Redirect.appendTo(File)/redirectOutput(File); 用排水线程落盘,
            // 顺带避免内核输出把管道撑爆卡死。
            singbox = pb.start();
            final Process sp = singbox;
            final File logFile = sbLog;
            new Thread(() -> {
                try (InputStream in = sp.getInputStream();
                     FileOutputStream out = new FileOutputStream(logFile)) {
                    byte[] buf = new byte[4096];
                    int n;
                    while ((n = in.read(buf)) > 0) {
                        out.write(buf, 0, n);
                    }
                } catch (Exception ignored) {
                }
            }, "sb-drain").start();
            Log.i(TAG, "sing-box started");

            // 2) 等入站 SOCKS 端口真正可连再起 tun2socks —— 内核 bind 是异步的,
            // 抢跑会让 tun2socks 连不上直接退出 (且不会自愈重试)。
            if (!waitSocksReady()) {
                Log.e(TAG, "socks inbound not ready; abort tunnel");
                stopAll();
                return START_NOT_STICKY;
            }

            // 3) 建 TUN (全局路由)
            Builder b = new Builder();
            b.setSession("Retro41");
            b.addAddress("10.111.0.2", 24);
            b.addRoute("0.0.0.0", 0);
            b.addDnsServer("10.0.2.3");           // 模拟器环境 DNS; 真机由 DHCP 决定时可省
            tun = b.establish();
            if (tun == null) {
                Log.e(TAG, "establish() returned null (授权未通过?)");
                stopAll();
                return START_NOT_STICKY;
            }

            // 4) tun2socks: TUN fd → 本机 SOCKS → sing-box
            //
            // 这个 tun2socks (shadowsocks-android v2.10.8 的 BadVPN 分支) 在 __ANDROID__
            // 下不接受 --tunfd 直传, 而是 wait_for_fd(): bind 一个 Unix socket 到
            // --sock-path, listen 后 accept 连接并用 SCM_RIGHTS 从 JVM 收 tun fd。
            // 不传 --sock-path 时默认 "./sock_path", 相对 app 进程 cwd("/") → bind EACCES,
            // 正是日志里 "bind() failed: Permission denied" 的真因。
            //
            // 所以这里: (a) tun 保持不 detach, Java 端持有 ParcelFileDescriptor;
            // (b) 传 --sock-path 指向 filesDir (可写);
            // (c) 后台线程等 native bind/listen 就绪后 connect 该路径并随写发送 fd。
            final File sockFile = new File(dir, "tun2socks.sock");
            String args = "--sock-path " + sockFile.getAbsolutePath()
                    + " --netif-ipaddr 10.111.0.2 --netif-netmask 255.255.255.0"
                    + " --socks-server-addr 127.0.0.1:10808";
            int pid = VpnNative.start(t2s.getAbsolutePath(), -1, args,
                    new File(dir, "tun2socks.log").getAbsolutePath());
            Log.i(TAG, "tun2socks pid=" + pid);
            if (pid <= 0) {
                Log.e(TAG, "native tunnel start failed");
                stopAll();
                return START_NOT_STICKY;
            }
            deliverTunFdLater(sockFile, tun);

            Notification n = new Notification.Builder(this)
                    .setSmallIcon(android.R.drawable.ic_lock_lock)
                    .setContentTitle("Retro41 运行中")
                    .setContentText("全局隧道已建立 (TUN→SOCKS→节点)")
                    .setContentIntent(PendingIntent.getActivity(
                            this, 0, new Intent(this, MainActivity.class), 0))
                    .getNotification();
            startForeground(1001, n);
        } catch (Exception e) {
            Log.e(TAG, "start failed", e);
            stopAll();
        }
        return START_STICKY;
    }

    /**
     * 后台等 tun2socks 的 --sock-path 就绪, connect 并把 tun fd 用 SCM_RIGHTS 发给它。
     * (BadVPN Android 版 wait_for_fd() 收 fd 的唯一通道; 必须在子线程做, 且要容忍
     * native bind/listen 有几百毫秒延迟。)
     */
    private void deliverTunFdLater(final File sockFile, final ParcelFileDescriptor tun) {
        new Thread(() -> {
            for (int i = 0; i < 60; i++) {
                try {
                    LocalSocket ls = new LocalSocket();
                    ls.connect(new LocalSocketAddress(
                            sockFile.getAbsolutePath(), LocalSocketAddress.Namespace.FILESYSTEM));
                    ls.setFileDescriptorsForSend(new FileDescriptor[]{tun.getFileDescriptor()});
                    ls.getOutputStream().write(0);
                    ls.getOutputStream().flush();
                    ls.close();
                    Log.i(TAG, "tun fd delivered via " + sockFile);
                    return;
                } catch (Exception e) {
                    try {
                        Thread.sleep(100);
                    } catch (InterruptedException ignored) {
                    }
                }
            }
            Log.e(TAG, "failed to deliver tun fd");
        }, "fd-deliver").start();
    }

    /**
     * JB 原生防自环服务: sing-box 每次拨号前把待连接 fd 用 SCM_RIGHTS 发到该
     * unix socket (protect_path), 这里收下并调 VpnService.protect(fd) —— JB 的
     * VpnService 自带此方法, API16 可用 —— 再回写 1 字节回执。被 protect 的
     * socket 由系统绑到物理网络, 不再灌回 tun。
     */
    private void startProtectServer(String path) {
        new Thread(() -> {
            int fd = VpnNative.protectListen(path);
            if (fd < 0) {
                Log.e(TAG, "protect listen failed: " + path);
                return;
            }
            // adopt 后由 LocalServerSocket 包装, accept 返回的 LocalSocket 才能用
            // getAncillaryFileDescriptors() 收 sing-box 发来的 SCM_RIGHTS fd。
            ParcelFileDescriptor pfd = ParcelFileDescriptor.adoptFd(fd);
            try {
                protectServer = new LocalServerSocket(pfd.getFileDescriptor());
            } catch (Exception e) {
                Log.e(TAG, "protect server wrap failed", e);
                try { pfd.close(); } catch (Exception ignored) {}
                return;
            }
            Log.i(TAG, "protect server listening at " + path);
            while (true) {
                try {
                    LocalSocket ls = protectServer.accept();
                    InputStream in = ls.getInputStream();
                    in.read();                                    // 触发 ancillary 接收
                    FileDescriptor[] fds = ls.getAncillaryFileDescriptors();
                    if (fds != null) {
                        for (FileDescriptor f : fds) {
                            boolean ok = protectFd(f);
                            Log.i(TAG, "protected outbound fd, ok=" + ok);
                        }
                    }
                    ls.getOutputStream().write(0);               // 协议要求 1 字节回执
                    ls.getOutputStream().flush();
                    ls.close();
                } catch (Exception e) {
                    if (protectServer == null) {
                        break;
                    }
                    Log.w(TAG, "protect conn error: " + e);
                }
            }
        }, "protect-server").start();
    }

    /** 取 FileDescriptor 内部 int fd (不同版本方法名/字段名不同, 逐级反射兜底)。 */
    private boolean protectFd(FileDescriptor fd) {
        Integer v = null;
        try {
            Method m = FileDescriptor.class.getDeclaredMethod("getInt$");
            m.setAccessible(true);
            v = (Integer) m.invoke(fd);
        } catch (Throwable ignored) {
        }
        if (v == null) {
            for (String name : new String[]{"descriptor", "fd"}) {
                try {
                    Field f = FileDescriptor.class.getDeclaredField(name);
                    f.setAccessible(true);
                    v = f.getInt(fd);
                    break;
                } catch (Throwable ignored) {
                }
            }
        }
        if (v == null) {
            return false;
        }
        try {
            return protect(v);
        } catch (Throwable t) {
            Log.e(TAG, "protect(" + v + ") failed", t);
            return false;
        }
    }

    /** 杀掉 /proc 里 cmdline 含 files/singbox 的残留内核进程 (同 uid, killProcess 允许)。 */
    private void killStaleSingbox() {
        File[] kids = new File("/proc").listFiles();
        if (kids == null) return;
        for (File k : kids) {
            String name = k.getName();
            if (!name.matches("[0-9]+")) continue;
            try (java.io.FileInputStream in =
                         new java.io.FileInputStream(new File(k, "cmdline"))) {
                byte[] buf = new byte[512];
                int n = in.read(buf);
                if (n <= 0) continue;
                String cmd = new String(buf, 0, n, "UTF-8").replace('\0', ' ');
                if (cmd.contains("files/singbox")) {
                    int pid = Integer.parseInt(name);
                    android.os.Process.killProcess(pid);
                    Log.i(TAG, "killed stale singbox pid=" + pid);
                }
            } catch (Exception ignored) {
            }
        }
    }

    /**
     * 轮询本机 SOCKS 入站端口, 最多约 8 秒; 可连返回 true。
     * 注意必须在子线程做 connect —— 主线程网络操作会抛 NetworkOnMainThreadException,
     * 且本方法在 onStartCommand 里调用。
     */
    private boolean waitSocksReady() {
        final boolean[] ok = {false};
        Thread t = new Thread(() -> {
            for (int i = 0; i < 40 && !ok[0]; i++) {
                try (java.net.Socket s = new java.net.Socket()) {
                    s.connect(new java.net.InetSocketAddress("127.0.0.1", 10808), 200);
                    ok[0] = true;
                } catch (Exception e) {
                    try {
                        Thread.sleep(150);
                    } catch (InterruptedException ignored) {
                    }
                }
            }
        }, "socks-probe");
        t.start();
        try {
            t.join(8000);
        } catch (InterruptedException ignored) {
        }
        return ok[0];
    }

    /** sing-box 配置: socks 入站 + 节点出站(anytls) + 自动检测出口网卡防自环。 */
    private String buildSbConfig(JSONObject node) throws Exception {
        String type = node.optString("type", "anytls");
        StringBuilder sb = new StringBuilder();
        sb.append("{\n");
        sb.append("  \"log\": {\"level\": \"debug\", \"timestamp\": true},\n");
        // DNS 污染对策(全局根因): 系统解析被投毒 → SOCKS 请求携带假 IP;
        // sniff 从 TLS ClientHello/HTTP Host 里嗅出真实域名并覆盖目标地址,
        // 再由 domain_resolver(DoH) 经隧道内可信上游解析真 IP。
        sb.append("  \"inbounds\": [{\"type\":\"socks\",\"listen\":\"127.0.0.1\",\"listen_port\":10808,")
          .append("\"sniff\":true,\"sniff_override_destination\":true}],\n");
        sb.append("  \"outbounds\": [{\n");
        // 防自环: 出站 fd 先经 protect_path 交给 App 调 VpnService.protect()。
        sb.append("    \"tag\": \"proxy\",\n");
        sb.append("    \"protect_path\": \"")
          .append(new File(getFilesDir(), "protect.sock").getAbsolutePath()).append("\",\n");
        sb.append("    \"domain_resolver\": {\"server\": \"rdns\"},\n");
        sb.append("    \"type\": \"").append(type).append("\",\n");
        sb.append("    \"server\": \"").append(node.optString("server")).append("\",\n");
        sb.append("    \"server_port\": ").append(node.optInt("port")).append(",\n");
        if ("anytls".equals(type)) {
            sb.append("    \"password\": \"").append(node.optString("password")).append("\",\n");
        } else {
            sb.append("    \"uuid\": \"").append(node.optString("uuid")).append("\",\n");
        }
        sb.append("    \"tls\": {\"enabled\": true, \"server_name\": \"")
          .append(node.optString("sni", node.optString("server"))).append("\", \"insecure\": true}\n");
        sb.append("  }],\n");
        // DoH 上游: 用 IP 直指(避免二次解析), 经 proxy 出站(受 protect 保护)访问。
        sb.append("  \"dns\": {\n");
        sb.append("    \"servers\": [{\"type\":\"https\",\"tag\":\"rdns\",")
          .append("\"server\":\"8.8.8.8\",\"path\":\"/dns-query\",\"detour\":\"proxy\",")
          .append("\"tls\":{\"enabled\":true,\"server_name\":\"dns.google\"}}],\n");
        sb.append("    \"rules\": [], \"final\": \"rdns\"\n");
        sb.append("  },\n");
        // JB 上 ip rule 里没有 per-UID fwmark 规则, sing-tun 的 auto_detect_interface
        // 必然检测失败; 防自环完全交给上面的 protect_path。route 留空即可。
        sb.append("  \"route\": {}\n");
        sb.append("}\n");
        return sb.toString();
    }

    private void stopAll() {
        VpnNative.stop();
        if (protectServer != null) {
            try {
                protectServer.close();
            } catch (Exception ignored) {
            }
            protectServer = null;
        }
        if (singbox != null) {
            singbox.destroy();
            singbox = null;
        }
        try {
            if (tun != null) tun.close();
        } catch (Exception ignored) {
        }
        tun = null;
    }

    @Override
    public void onDestroy() {
        stopAll();
        super.onDestroy();
    }

    // ---------------- 资产释放与权限 ----------------

    private String readAsset(String name) throws Exception {
        try (InputStream in = getAssets().open(name)) {
            java.util.Scanner sc = new java.util.Scanner(in, "UTF-8").useDelimiter("\\A");
            return sc.hasNext() ? sc.next() : "";
        }
    }

    private void copyAsset(String name, File dst) throws Exception {
        if (dst.exists()) dst.delete();
        try (InputStream in = getAssets().open(name);
             OutputStream out = new FileOutputStream(dst)) {
            byte[] buf = new byte[8192];
            int n;
            while ((n = in.read(buf)) > 0) {
                out.write(buf, 0, n);
            }
        }
        dst.setReadable(true, false);
        dst.setWritable(true, false);
        chmod(dst);
    }

    private static void chmod(File f) {
        try {
            // 4.1 兼容: 用 Os.chmod (API 21+) 有风险, 退回 libcore 反射不划算 ——
            // Android 4.1 起 File.setExecutable 可用; exec 还需要可执行位, 用 os 命令兜底。
            if (!f.setExecutable(true, false)) {
                java.lang.Process p = Runtime.getRuntime()
                        .exec(new String[]{"chmod", "755", f.getAbsolutePath()});
                p.waitFor();
            }
        } catch (Exception ignored) {
        }
    }

    private static void writeText(File f, String text) throws Exception {
        try (FileOutputStream out = new FileOutputStream(f)) {
            out.write(text.getBytes("UTF-8"));
        }
    }
}
