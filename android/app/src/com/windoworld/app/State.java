package com.windoworld.app;

import android.content.Context;
import android.content.SharedPreferences;

/** 轻量状态存储 (等价 Windows 版的 runtime/state.json)。 */
public final class State {
    private static SharedPreferences sp(Context c) {
        return c.getSharedPreferences("windoworld", Context.MODE_PRIVATE);
    }

    public static String get(Context c, String key, String def) {
        return sp(c).getString(key, def);
    }

    public static void put(Context c, String key, String val) {
        sp(c).edit().putString(key, val).apply();
    }

    private State() {}
}
