package com.aicontrol.app;

import android.app.Notification;
import android.app.NotificationManager;
import android.app.PendingIntent;
import android.content.Intent;
import android.os.Handler;
import android.os.Looper;
import android.os.SystemClock;

/**
 * 给 Python 调用的原生能力（后端入口：app/services/device.py）。
 * 方法必须 public static，参数只能是 Chaquopy 能转换的类型（String / int / boolean）。
 */
public class AppBridge {
    private static App app;

    static void init(App application) {
        app = application;
    }

    /** 系统通知：积分过期预警等。未授权通知权限时系统自动丢弃，不会报错。 */
    public static void pushNotify(String title, String text) {
        if (app == null) {
            return;
        }
        PendingIntent open = PendingIntent.getActivity(app, 0, new Intent(app, MainActivity.class),
                PendingIntent.FLAG_IMMUTABLE);
        Notification n = new Notification.Builder(app, ServerService.CHANNEL_ALERT)
                .setSmallIcon(R.drawable.ic_notification)
                .setContentTitle(title)
                .setContentText(text)
                .setStyle(new Notification.BigTextStyle().bigText(text))
                .setAutoCancel(true)
                .setContentIntent(open)
                .build();
        int id = 1000 + (int) (SystemClock.elapsedRealtime() % 100000);
        app.getSystemService(NotificationManager.class).notify(id, n);
    }

    /** 任务调度时间变了。切到主线程再排，避免在 Python 的调用栈里回头再调 Python。 */
    public static void rescheduleWork() {
        if (app != null) {
            new Handler(Looper.getMainLooper()).post(() -> Schedule.refresh(app));
        }
    }
}
