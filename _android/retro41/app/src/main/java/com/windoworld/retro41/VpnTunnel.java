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

import org.json.JSONArray;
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
    /** 必须长期持有: ParcelFileDescriptor 被 GC 回收时会 close() 底层 fd,
     *  若只剩局部变量, 监听 socket 会在某次 GC 后静默失效(accept 永远 EBADF)。 */
    private ParcelFileDescriptor protectPfd;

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
            boolean force = intent != null && intent.getBooleanExtra("force", false);
            if (!force && alive && tun != null) {
                Log.i(TAG, "already running, skip");
                return START_STICKY;
            }
            if (alive || tun != null) {
                Log.i(TAG, "force restart: tearing down old tunnel first");
                stopAll();
            }
            // ABI 选择: 5.0+ 以 SUPPORTED_ABIS[0] 为准(arm64 真机), 4.x 退回 CPU_ABI。
            String primary = Build.CPU_ABI;
            if (Build.VERSION.SDK_INT >= 21 && Build.SUPPORTED_ABIS != null
                    && Build.SUPPORTED_ABIS.length > 0) {
                primary = Build.SUPPORTED_ABIS[0];
            }
            final String suffix;
            if (primary != null && primary.contains("arm64")) suffix = "_arm64";
            else if (primary != null && primary.contains("x86")) suffix = "_x86";
            else suffix = "_armv7";

            // force-stop 未必杀得掉 fork 出的旧内核进程 (实测两次残留, 占着 10808 让
            // 新一轮 FATAL)。同 uid 进程允许互杀, 这里先把 /proc 里 cmdline 带
            // files/singbox 的残留清掉, 保证入站端口可用。
            killStaleSingbox();
            killStaleTun2socks();

            File dir = getFilesDir();
            File sbox = new File(dir, "singbox");
            File t2s = new File(dir, "tun2socks");
            try {
                copyAsset("singbox" + suffix, sbox);
                copyAsset("tun2socks" + suffix, t2s);
            } catch (Exception e) {
                // 该 ABI 的资产未随包(如纯 64 位设备但没编 arm64) —— 明确留痕并放弃,
                // 避免执行空文件/残留文件。
                Log.e(TAG, "no assets for ABI " + primary + " (" + suffix + ")", e);
                stopAll();
                return START_NOT_STICKY;
            }
            chmod(sbox);
            chmod(t2s);

            // 节点池加载优先级: filesDir(用户替换) > assets/nodes.resolved.json
            // (GitHub Actions 干净网络多源解析产物, 见 .github/workflows/resolve-node-ips.yml)
            // > assets/nodes.json(随包基线)。
            JSONArray nodes;
            try {
                JSONObject root = null;
                File nodesFile = new File(dir, "nodes.json");
                if (nodesFile.exists()) {
                    try {
                        root = new JSONObject(readTextFile(nodesFile));
                    } catch (Exception ignored) {
                    }
                }
                if (root == null) {
                    try {
                        root = new JSONObject(readAsset("nodes.resolved.json"));
                    } catch (Exception e) {
                        root = new JSONObject(readAsset("nodes.json"));
                    }
                }
                nodes = root.getJSONArray("nodes");
            } catch (Exception e) {
                Log.e(TAG, "nodes unreadable, fallback to single node.json", e);
                JSONArray a = new JSONArray();
                a.put(new JSONObject(readAsset("node.json")));
                nodes = a;
            }
            String selected = readSelected(new File(dir, "selected.txt"));  // "auto" | "node-i"
            Log.i(TAG, "nodes=" + nodes.length() + " selected=" + selected);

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
            writeText(cfgFile, buildSbConfig(nodes, selected));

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
            // DNS: 5.1+ 的 VPN 语义会把 DNS 一并收进 tun (4.x 常绕开), qemu 的
            // 10.0.2.3 在 5.x 上因此无人应答 → 应用侧全 UnknownHost。改用公共 DNS,
            // 查询随全局路由经 tun2socks→sing-box 转发 (与浏览器等全局语义一致)。
            b.addDnsServer("223.5.5.5");       // 阿里公共 DNS; 真机亦可用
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
        // START_NOT_STICKY: 隧道生命周期完全由界面显式控制(连接/断开), 不做隐式自启,
        // 避免被杀后静默重连、与用户「已断开」的意图相悖。
        return START_NOT_STICKY;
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
            protectPfd = ParcelFileDescriptor.adoptFd(fd);
            try {
                protectServer = new LocalServerSocket(protectPfd.getFileDescriptor());
            } catch (Exception e) {
                Log.e(TAG, "protect server wrap failed", e);
                try { protectPfd.close(); } catch (Exception ignored) {}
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
     * 清掉残留的 tun2socks 子进程(force-stop/重装后 onDestroy 不执行会只增不减,
     * 实测积到 8+ 个)。全部是应用同 uid 进程(见 /proc/<pid>/status Uid), 无需 root。
     */
    private void killStaleTun2socks() {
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
                if (cmd.contains("files/tun2socks")) {
                    int pid = Integer.parseInt(name);
                    android.os.Process.killProcess(pid);
                    Log.i(TAG, "killed stale tun2socks pid=" + pid);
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
            for (int i = 0; i < 80 && !ok[0]; i++) {   // 93 节点池 + urltest 初始化较慢, 放宽到 ~20s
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

    /**
     * sing-box 配置: socks 入站(嗅探域名) + 节点池出站 + urltest 自动选路 +
     * DoH 解析。selected = "auto"(urltest 最快) 或 "node-i"(手动指定)。
     * 知识在数据: 节点清单来自 nodes.json, 代码只做通用字段拼接。
     */
    private String buildSbConfig(JSONArray nodes, String selected) throws Exception {
        StringBuilder sb = new StringBuilder();
        sb.append("{\n");
        sb.append("  \"log\": {\"level\": \"debug\", \"timestamp\": true},\n");
        // DNS 污染对策: 系统解析被投毒 → SOCKS 请求携带假 IP; sniff 从
        // TLS ClientHello/HTTP Host 嗅出真实域名覆盖目标, 再由 DoH 解析真 IP。
        sb.append("  \"inbounds\": [{\"type\":\"socks\",\"listen\":\"127.0.0.1\",\"listen_port\":10808,")
          .append("\"sniff\":true,\"sniff_override_destination\":true,\"sniff_timeout\":\"1500ms\"}],\n");
        sb.append("  \"outbounds\": [\n");
        java.util.List<String> tags = new java.util.ArrayList<>();
        for (int i = 0; i < nodes.length(); i++) {
            JSONObject n = nodes.getJSONObject(i);
            String tag = "node-" + i;
            tags.add(tag);
            if (i > 0) sb.append(",\n");
            sb.append("    {\"tag\":\"").append(tag).append("\",");
            // 防自环: 出站 fd 先经 protect_path 交给 App 调 VpnService.protect()。
            sb.append("\"protect_path\":\"")
              .append(new File(getFilesDir(), "protect.sock").getAbsolutePath()).append("\",");
            sb.append("\"domain_resolver\":{\"server\":\"rdns\"},");
            appendNodeFields(sb, n);
            sb.append("}");
        }
        // urltest 仅在「自动选路」模式下构建: 手动模式不引入后台全池探测负载,
        // 避免 urltest 周期性重探测挤占内核资源/带宽拖慢正常转发。
        boolean autoMode = "auto".equals(selected);
        if (autoMode) {
            // interval 取 1 分钟: 池内单节点会失效(实测整轮 2/9 的案例), 3 分钟太长,
            // 会让自动选路在坏节点上停留过久; 每分钟一次全池探测的带宽/CPU 开销可忽略。
            sb.append(",\n    {\"type\":\"urltest\",\"tag\":\"auto\",\"url\":\"https://www.gstatic.com/generate_204\",")
              .append("\"interval\":\"1m\",\"idle_timeout\":\"5m\",\"outbounds\":[");
            for (int i = 0; i < tags.size(); i++) {
                if (i > 0) sb.append(",");
                sb.append("\"").append(tags.get(i)).append("\"");
            }
            sb.append("]}");
        }
        // ---- 国内直连白名单(与电脑版一致的分流): 命中域名后缀 -> direct 物理网络 ----
        // direct 出站同样挂 protect_path, 否则其拨号会被全局 VPN 接管形成自环。
        JSONArray domains = readDirectDomains();
        if (domains.length() > 0) {
            sb.append(",{\"tag\":\"direct\",\"type\":\"direct\",\"protect_path\":\"")
              .append(new File(getFilesDir(), "protect.sock").getAbsolutePath()).append("\"}");
        }
        sb.append("\n  ],\n");
        // DoT 上游: IP 直指(免二次解析), 与数据面同出口, 受各节点 protect 保护。
        String fin = ("auto".equals(selected)) ? "auto" : selected;
        if (!fin.startsWith("node-") && !"auto".equals(fin)) fin = "auto";
        sb.append("  \"dns\": {\n");
        JSONObject dcfg = readDirectConfig();
        boolean hasHosts = false;
        if (dcfg != null) {
            try {
                JSONObject h = dcfg.getJSONObject("hosts");
                if (h.length() > 0) hasHosts = true;
            } catch (Exception ignored) {
            }
        }
        if (hasHosts) {
            // 关键域名钉国内 CDN IP: 这些域经境外 DoT 会解析到跨境边缘, direct 直连超时。
            sb.append("    \"servers\": [{\"type\":\"tls\",\"tag\":\"rdns\",")
              .append("\"server\":\"1.1.1.1\",\"detour\":\"").append(fin).append("\"},")
              .append("{\"type\":\"hosts\",\"tag\":\"cnhosts\",\"predefined\":{");
            JSONObject h = dcfg.getJSONObject("hosts");
            java.util.Iterator<String> it = h.keys();
            boolean firstEntry = true;
            while (it.hasNext()) {
                if (!firstEntry) sb.append(",");
                firstEntry = false;
                String dom = it.next();
                JSONArray ips = h.getJSONArray(dom);
                sb.append("\"").append(dom).append("\":[");
                for (int i = 0; i < ips.length(); i++) {
                    if (i > 0) sb.append(",");
                    sb.append("\"").append(ips.optString(i)).append("\"");
                }
                sb.append("]");
            }
            sb.append("}}],\n");
            sb.append("    \"rules\": [{\"domain_suffix\":[\"bing.com\",\"bing123.com\",\"msn.com\"],\"server\":\"cnhosts\"}],\n");
        } else {
            sb.append("    \"servers\": [{\"type\":\"tls\",\"tag\":\"rdns\",")
              .append("\"server\":\"1.1.1.1\",\"detour\":\"").append(fin).append("\"}],");
        }
        sb.append("    \"final\": \"rdns\"\n");
        sb.append("  },\n");
        // JB 上 ip rule 无 per-UID fwmark 规则, auto_detect_interface 必然失败;
        // 防自环完全交给 protect_path。final 决定默认出站(auto=自动选路 / node-i=手动),
        // rules 先判「国内域名 -> direct」, 其余落到 final。
        if (domains.length() > 0) {
            sb.append("  \"route\": {\"rules\":[{\"domain_suffix\":[");
            for (int i = 0; i < domains.length(); i++) {
                if (i > 0) sb.append(",");
                sb.append("\"").append(domains.optString(i)).append("\"");
            }
            sb.append("],\"outbound\":\"direct\"}");
            // IP 段直连: 不依赖 sniff/DNS, 保证 CDN 目标在域名嗅探失败时也走直连
            JSONArray cidrs = null;
            if (dcfg != null) {
                try {
                    cidrs = dcfg.getJSONArray("cidrs");
                } catch (Exception ignored) {
                }
            }
            if (cidrs != null && cidrs.length() > 0) {
                sb.append(",{\"ip_cidr\":[");
                for (int i = 0; i < cidrs.length(); i++) {
                    if (i > 0) sb.append(",");
                    sb.append("\"").append(cidrs.optString(i)).append("\"");
                }
                sb.append("],\"outbound\":\"direct\"}");
            }
            sb.append("],\"final\":\"").append(fin).append("\"}\n");
        } else {
            sb.append("  \"route\": {\"final\": \"").append(fin).append("\"}\n");
        }
        sb.append("}\n");
        return sb.toString();
    }

    /** 国内直连配置(域名后缀 + 关键域名钉 IP): filesDir 版优先, 否则 assets。 */
    private JSONObject readDirectConfig() {
        java.io.File f = new File(getFilesDir(), "direct_domains.json");
        try {
            if (f.exists()) return new JSONObject(readTextFile(f));
            return new JSONObject(readAsset("direct_domains.json"));
        } catch (Exception e) {
            Log.w(TAG, "direct_domains.json unreadable, whitelist disabled", e);
            return null;
        }
    }

    private JSONArray readDirectDomains() {
        JSONObject o = readDirectConfig();
        if (o == null) return new JSONArray();
        try {
            return o.getJSONArray("domains");
        } catch (Exception e) {
            return new JSONArray();
        }
    }

    /** 按类型把节点 JSON 拼成 sing-box 出站字段(通用 walker, 不按游戏域硬编码)。 */
    private void appendNodeFields(StringBuilder sb, JSONObject n) throws Exception {
        String type = n.optString("type", "");
        if ("socks5".equals(type)) type = "socks";   // sing-box 出站类型名为 socks
        sb.append("\"type\":\"").append(type).append("\",");
        sb.append("\"server\":\"").append(n.optString("server")).append("\",");
        sb.append("\"server_port\":").append(n.optInt("port")).append(",");
        if (n.has("uuid")) {
            sb.append("\"uuid\":\"").append(n.optString("uuid")).append("\",");
        }
        if (n.has("password") && !n.optString("password").isEmpty()) {
            sb.append("\"password\":\"").append(n.optString("password")).append("\",");
        }
        if (n.has("username") && !n.optString("username").isEmpty()) {
            sb.append("\"username\":\"").append(n.optString("username")).append("\",");
        }
        if ("socks".equals(type) || "socks5".equals(type)) {
            sb.append("\"version\":\"5\",");
        }
        if (n.has("tls") && n.optBoolean("tls", false)) {
            sb.append("\"tls\":{\"enabled\":true,\"server_name\":\"")
              .append(n.optString("sni", n.optString("server"))).append("\",\"insecure\":true}");
        } else {
            sb.setLength(sb.length() - 1);   // 去掉多余逗号
        }
    }

    /** filesDir 文本读取(节点池文件版优先)。 */
    private static String readTextFile(File f) throws Exception {
        try (java.io.FileInputStream in = new java.io.FileInputStream(f)) {
            byte[] buf = new byte[(int) f.length()];
            int n = in.read(buf);
            return new String(buf, 0, Math.max(n, 0), "UTF-8");
        }
    }

    /** 读取手动选择: "auto" 或 "node-i"; 缺失/非法一律 "auto"。 */
    private static String readSelected(File f) {
        try {
            String s = readTextFile(f).trim();
            return s.isEmpty() ? "auto" : s;
        } catch (Exception e) {
            return "auto";
        }
    }

    private void stopAll() {
        Log.i(TAG, "stopAll: begin (tun=" + (tun != null)
                + ", singbox=" + (singbox != null) + ")");
        VpnNative.stop();
        if (protectServer != null) {
            try {
                protectServer.close();
            } catch (Exception ignored) {
            }
            protectServer = null;
        }
        if (protectPfd != null) {
            try {
                protectPfd.close();
            } catch (Exception ignored) {
            }
            protectPfd = null;
        }
        if (singbox != null) {
            singbox.destroy();
            singbox = null;
        }
        try {
            if (tun != null) tun.close();
            Log.i(TAG, "stopAll: tun closed");
        } catch (Exception e) {
            Log.e(TAG, "stopAll: tun.close failed", e);
        }
        tun = null;
        Log.i(TAG, "stopAll: done");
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
