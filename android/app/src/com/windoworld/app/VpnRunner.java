package com.windoworld.app;

import android.content.Context;
import java.io.File;
import java.util.ArrayList;
import java.util.List;

/** 测速: 调核心 API 批量测延迟, 选出最优线路写回 state。 */
public final class VpnRunner {

    public static void test(Context ctx) {
        try {
            File dir = ctx.getFilesDir();
            MainActivity ma = MainActivity.instance;
            // 核心 API 默认 127.0.0.1:9090 (配置里已开 clash_api)
            String api = "http://127.0.0.1:9090";
            if (ma != null) ma.appendLog("读取节点列表…");
            String body = http(api + "/proxies");
            if (body == null) {
                if (ma != null) ma.appendLog("✗ 核心未运行, 无法测速");
                return;
            }
            // 极简解析: 取 "name" 字段
            List<String> names = parseNames(body);
            if (ma != null) ma.appendLog("共 " + names.size() + " 个节点, 开始测速…");
            String g = "https://www.google.com/generate_204";
            int best = Integer.MAX_VALUE;
            String bestName = null;
            int tested = 0;
            for (String n : names) {
                tested++;
                if (tested > 300) break;  // 手机端限流, 先测前 300
                String u = api + "/proxies/" + enc(n) + "/delay?timeout=3000&url=" + enc(g);
                String r = http(u);
                if (r == null) continue;
                int d = parseIntField(r, "delay");
                if (d > 0 && d < best) {
                    best = d;
                    bestName = n;
                    if (ma != null) ma.appendLog("  " + d + "ms  " + n);
                }
                if (tested % 25 == 0 && ma != null) ma.appendLog("  已测 " + tested);
            }
            if (bestName != null) {
                State.put(ctx, "best", bestName);
                if (ma != null) {
                    ma.appendLog("✓ 最优: " + bestName + " (" + best + "ms)");
                    ma.setRoute(bestName, best + "ms");
                }
            } else if (ma != null) {
                ma.appendLog("未测出可用节点");
            }
        } catch (Exception e) {
            if (MainActivity.instance != null)
                MainActivity.instance.appendLog("测速异常: " + e);
        }
    }

    private static List<String> parseNames(String json) {
        List<String> out = new ArrayList<>();
        int i = 0;
        while (true) {
            int k = json.indexOf("\"name\":\"", i);
            if (k < 0) break;
            int s = k + 8, e = json.indexOf('"', s);
            if (e < 0) break;
            String n = json.substring(s, e);
            if (!n.equals("PROXY") && !n.equals("AUTO") && !n.equals("DIRECT")
                    && !n.equals("REJECT") && !n.equals("GLOBAL")) {
                out.add(n);
            }
            i = e;
        }
        return out;
    }

    private static int parseIntField(String json, String f) {
        int k = json.indexOf("\"" + f + "\":");
        if (k < 0) return -1;
        int s = k + f.length() + 3;
        int e = s;
        while (e < json.length() && (Character.isDigit(json.charAt(e)) || json.charAt(e) == '-')) e++;
        try {
            return Integer.parseInt(json.substring(s, e));
        } catch (Exception ex) {
            return -1;
        }
    }

    private static String enc(String s) {
        try {
            return java.net.URLEncoder.encode(s, "UTF-8");
        } catch (Exception e) {
            return s;
        }
    }

    private static String http(String url) {
        try {
            java.net.HttpURLConnection c =
                    (java.net.HttpURLConnection) new java.net.URL(url).openConnection();
            c.setConnectTimeout(4000);
            c.setReadTimeout(6000);
            if (c.getResponseCode() != 200) return null;
            java.io.ByteArrayOutputStream b = new java.io.ByteArrayOutputStream();
            try (java.io.InputStream in = c.getInputStream()) {
                byte[] buf = new byte[8192];
                int n;
                while ((n = in.read(buf)) > 0) b.write(buf, 0, n);
            }
            return new String(b.toByteArray(), "UTF-8");
        } catch (Exception e) {
            return null;
        }
    }

    private VpnRunner() {}
}
