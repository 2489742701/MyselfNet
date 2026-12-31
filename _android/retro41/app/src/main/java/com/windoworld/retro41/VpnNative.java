package com.windoworld.retro41;

/** JNI 桥: 启动/停止 tun2socks (TUN fd 经 fork/exec 继承传给子进程)。 */
public final class VpnNative {

    static {
        System.loadLibrary("tunnative");
    }

    /** 启动隧道进程; 返回 pid (>0) 或 -1。args 形如 "--tunfd=7 --netif-ipaddr ..."。 */
    public static native int start(String exePath, int fd, String args, String logPath);

    /** 结束隧道进程。 */
    public static native void stop();

    /**
     * 建文件系统命名空间的 AF_UNIX 监听 socket (protect_path), 返回监听 fd (>=0)
     * 或 -1。sing-box 拨号前会把 fd 发到这个 socket, 由 App 调 VpnService.protect()。
     */
    public static native int protectListen(String path);

    private VpnNative() {}
}
