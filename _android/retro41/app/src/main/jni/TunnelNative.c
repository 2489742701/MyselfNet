/*
 * Retro41 JNI: 把 VpnService 拿到的 TUN fd 传给子进程 (tun2socks --tunfd N)。
 *
 * 实现思路: fork 后由子进程 exec, fd 表默认继承 (Android 上 Java 层 fd 不带
 * CLOEXEC), 因此把 fd 数字作为参数交给 tun2socks 即可 —— 与 v2rayNG 早期
 * 版本的做法一致, 无需额外 dup。
 */
#include <android/log.h>
#include <errno.h>
#include <fcntl.h>
#include <jni.h>
#include <signal.h>
#include <stdlib.h>
#include <string.h>
#include <sys/types.h>
#include <sys/socket.h>
#include <sys/un.h>
#include <sys/wait.h>
#include <unistd.h>

#define LOG_TAG "retro41"
#define LOGE(...) __android_log_print(ANDROID_LOG_ERROR, LOG_TAG, __VA_ARGS__)
#define LOGI(...) __android_log_print(ANDROID_LOG_INFO, LOG_TAG, __VA_ARGS__)

static pid_t g_pid = -1;

/*
 * 启动隧道: exePath + "--tunfd=<fd>" + 其余参数; logPath 用于接收子进程输出
 * (默认子进程 stdio 无处可去, 出问题时无从定位)。成功返回 pid (>0), -1 失败。
 */
JNIEXPORT jint JNICALL
Java_com_windoworld_retro41_VpnNative_start(JNIEnv *env, jclass clazz,
                                            jstring exe_path, jint fd,
                                            jstring args, jstring log_path) {
    const char *exe = (*env)->GetStringUTFChars(env, exe_path, NULL);
    const char *extra = (*env)->GetStringUTFChars(env, args, NULL);
    const char *logp = log_path ? (*env)->GetStringUTFChars(env, log_path, NULL) : NULL;

    size_t cap = strlen(exe) + strlen(extra) + 64;
    char *cmdline = malloc(cap);
    snprintf(cmdline, cap, "%s %s", exe, extra); /* argv[0]=程序名, 其后为参数 */

    /* 解析为 argv (参数可含空格值, 简化按空白切) */
    char *argv[16];
    int argc = 0;
    char *save = NULL;
    for (char *tok = strtok_r(cmdline, " \t", &save);
         tok && argc < 15; tok = strtok_r(NULL, " \t", &save)) {
        argv[argc++] = tok;
    }
    argv[argc] = NULL;

    pid_t pid = fork();
    if (pid == 0) {
        /* 子进程: 清 CLOEXEC 防御性保 fd, 输出重定向到日志文件, 再 exec */
        if (fd >= 0) {
            int fl = fcntl(fd, F_GETFD);
            if (fl >= 0) {
                fcntl(fd, F_SETFD, fl & ~FD_CLOEXEC);
            }
        }
        if (logp) {
            int lf = open(logp, O_WRONLY | O_CREAT | O_APPEND, 0666);
            if (lf >= 0) {
                dup2(lf, 1);
                dup2(lf, 2);
                close(lf);
            }
        }
        execv(exe, argv);
        LOGE("execv failed: %s (%d)", exe, errno);
        _exit(127);
    } else if (pid > 0) {
        LOGI("tunnel started pid=%d fd=%d", pid, fd);
        g_pid = pid;
    } else {
        LOGE("fork failed: %d", errno);
    }
    (*env)->ReleaseStringUTFChars(env, exe_path, exe);
    (*env)->ReleaseStringUTFChars(env, args, extra);
    if (logp) (*env)->ReleaseStringUTFChars(env, log_path, logp);
    free(cmdline);
    return (jint) pid;
}

JNIEXPORT void JNICALL
Java_com_windoworld_retro41_VpnNative_stop(JNIEnv *env, jclass clazz) {
    if (g_pid > 0) {
        kill(g_pid, SIGTERM);
        LOGI("sent SIGTERM to %d", g_pid);
        g_pid = -1;
    }
}

/*
 * 建一个文件系统命名空间的 AF_UNIX 监听 socket (sing-box 的 protect_path:
 * 它 connect 时用 sun_path 文件路径, 而 LocalServerSocket(String) 只能建
 * abstract 命名空间, 对不上)。这里 bind+listen 后把 fd 交给 Java 侧
 * ParcelFileDescriptor.adopt + LocalServerSocket(FileDescriptor) 包装。
 * 返回监听 fd (>=0), 失败 -1。
 */
JNIEXPORT jint JNICALL
Java_com_windoworld_retro41_VpnNative_protectListen(JNIEnv *env, jclass clazz,
                                                    jstring path) {
    const char *p = (*env)->GetStringUTFChars(env, path, NULL);
    int fd = socket(AF_UNIX, SOCK_STREAM, 0);
    if (fd < 0) {
        LOGE("protect socket() failed: %d", errno);
        (*env)->ReleaseStringUTFChars(env, path, p);
        return -1;
    }
    struct sockaddr_un addr;
    memset(&addr, 0, sizeof(addr));
    addr.sun_family = AF_UNIX;
    strncpy(addr.sun_path, p, sizeof(addr.sun_path) - 1);
    unlink(p);
    mode_t old = umask(0);
    int rc = bind(fd, (struct sockaddr *)&addr, sizeof(addr));
    umask(old);
    if (rc < 0) {
        LOGE("protect bind(%s) failed: %d", p, errno);
        close(fd);
        (*env)->ReleaseStringUTFChars(env, path, p);
        return -1;
    }
    chmod(p, 0666);
    if (listen(fd, 8) < 0) {
        LOGE("protect listen failed: %d", errno);
        close(fd);
        unlink(p);
        (*env)->ReleaseStringUTFChars(env, path, p);
        return -1;
    }
    LOGI("protect server listening at %s (fd=%d)", p, fd);
    (*env)->ReleaseStringUTFChars(env, path, p);
    return fd;
}
