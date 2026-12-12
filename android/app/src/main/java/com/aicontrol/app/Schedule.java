package com.aicontrol.app;

import android.content.Context;

import androidx.work.Data;
import androidx.work.ExistingWorkPolicy;
import androidx.work.OneTimeWorkRequest;
import androidx.work.WorkManager;

import java.util.concurrent.TimeUnit;

/**
 * 后台作业：让系统在下一个调度时间点把进程叫醒补跑签到，哪怕前台服务已被杀、设备在休眠。
 *
 * 做成两槽交替的一次性作业链（A 执行完排 B，B 执行完排 A），而不是周期作业：
 * 周期作业的相位固定，用户改了 cron 时间它不会跟着走；作业链每次都按最新的"下一个时间点"排。
 * refresh 覆盖 A 槽并取消 B 槽，保证任何时刻只有一个待执行作业。
 */
final class Schedule {
    private static final long DAY_MS = 24L * 3600_000L;
    // 晚几分钟再跑：确保作业执行时调度时间点已经过去，补跑逻辑才会把它算作"错过"
    private static final long SLACK_MS = 5 * 60_000L;

    private Schedule() {}

    /** 服务启动、任务时间变更、开机时调用。 */
    static void refresh(Context context) {
        enqueue(context, "A", true);
    }

    /** 作业自己执行完之后调用：排到另一个槽位。 */
    static void chain(Context context, String slot) {
        enqueue(context, "A".equals(slot) ? "B" : "A", false);
    }

    private static void enqueue(Context context, String slot, boolean cancelOther) {
        long dueMs = PythonBridge.nextDue() * 1000L;
        long delayMs = dueMs > 0 ? dueMs - System.currentTimeMillis() + SLACK_MS : DAY_MS;
        delayMs = Math.max(delayMs, 60_000L);
        OneTimeWorkRequest request = new OneTimeWorkRequest.Builder(DailyWorker.class)
                .setInitialDelay(delayMs, TimeUnit.MILLISECONDS)
                .setInputData(new Data.Builder().putString(DailyWorker.SLOT, slot).build())
                .build();
        WorkManager wm = WorkManager.getInstance(context);
        wm.enqueueUniqueWork("aic-next-" + slot, ExistingWorkPolicy.REPLACE, request);
        if (cancelOther) {
            wm.cancelUniqueWork("aic-next-" + ("A".equals(slot) ? "B" : "A"));
        }
    }
}
