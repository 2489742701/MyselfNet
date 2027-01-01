package com.windoworld.retro41;

import android.content.BroadcastReceiver;
import android.content.Context;
import android.content.Intent;

/**
 * 自动化测试的「指令入口」:
 *   adb shell am broadcast -a com.windoworld.retro41.RUN_TEST
 * 结果落在 files/last_test.json (run-as cat files/last_test.json 读取),
 * 同时拉起界面显示。与屏幕上的「自动化测试」按钮等价。
 */
public class AutoTestReceiver extends BroadcastReceiver {
    public static final String ACTION_RUN_TEST = "com.windoworld.retro41.RUN_TEST";

    @Override
    public void onReceive(Context context, Intent intent) {
        if (!ACTION_RUN_TEST.equals(intent.getAction())) return;
        Intent a = new Intent(context, MainActivity.class);
        a.addFlags(Intent.FLAG_ACTIVITY_NEW_TASK
                | Intent.FLAG_ACTIVITY_CLEAR_TOP
                | Intent.FLAG_ACTIVITY_SINGLE_TOP);
        a.putExtra("autotest", true);
        context.startActivity(a);
    }
}
