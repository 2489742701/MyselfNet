package com.windoworld.app;

import android.content.Context;
import java.io.File;
import java.io.FileOutputStream;
import java.io.InputStream;
import java.io.OutputStream;

/** 从 APK 的 assets 释放可执行核心到私有目录。 */
public final class CoreInstaller {

    /** 把 assets/mihomo 释放到 filesDir，返回可执行路径；已存在且大小一致则复用。 */
    public static File ensureCore(Context ctx) throws Exception {
        File out = new File(ctx.getFilesDir(), "mihomo");
        long assetSize = -1;
        try (InputStream probe = ctx.getAssets().open("mihomo")) {
            assetSize = probe.available();
        } catch (Exception ignored) {
        }
        if (out.exists() && out.length() > 1_000_000
                && (assetSize <= 0 || Math.abs(out.length() - assetSize) < 1024)) {
            out.setExecutable(true);
            return out;
        }
        File tmp = new File(ctx.getFilesDir(), "mihomo.tmp");
        try (InputStream in = ctx.getAssets().open("mihomo");
             OutputStream os = new FileOutputStream(tmp)) {
            byte[] buf = new byte[1 << 16];
            int n;
            while ((n = in.read(buf)) > 0) os.write(buf, 0, n);
        }
        if (out.exists() && !out.delete()) {
            // 覆盖失败就直接用 tmp
            tmp.setExecutable(true);
            return tmp;
        }
        if (!tmp.renameTo(out)) {
            tmp.setExecutable(true);
            return tmp;
        }
        out.setExecutable(true, false);
        return out;
    }

    private CoreInstaller() {}
}
