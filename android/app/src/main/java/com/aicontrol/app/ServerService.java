package com.aicontrol.app;

import android.app.Notification;
import android.app.NotificationChannel;
import android.app.NotificationManager;
import android.app.PendingIntent;
import android.app.Service;
import android.content.Context;
import android.content.Intent;
import android.content.pm.ServiceInfo;
import android.os.Build;
import android.os.IBinder;

/**
 * 前台服务：只要它在，Python 后端（面板 + 定时签到）就在跑，用户划掉界面也不受影响。
 * 系统尽量不杀前台服务；真被杀了，由 WorkManager 作业和下次打开 App 时的补跑兜底。
 */
public class ServerService extends Service {
    static final String CHANNEL_SERVICE = "service";
    static final String CHANNEL_ALERT = "alert";
    private static final int SERVICE_NOTIFY_ID = 1;

    static void start(Context context) {
        context.startForegroundService(new Intent(context, ServerService.class));
    }

    /** 通知渠道与界面无关，进程一起来就建好，保证后台作业发的预警通知有处可去。 */
    static void createChannels(Context context) {
        NotificationManager nm = context.getSystemService(NotificationManager.class);
        NotificationChannel service = new NotificationChannel(CHANNEL_SERVICE,
                context.getString(R.string.channel_service), NotificationManager.IMPORTANCE_LOW);
        service.setShowBadge(false);
        NotificationChannel alert = new NotificationChannel(CHANNEL_ALERT,
                context.getString(R.string.channel_alert), NotificationManager.IMPORTANCE_DEFAULT);
        nm.createNotificationChannel(service);
        nm.createNotificationChannel(alert);
    }

    @Override
    public void onCreate() {
        super.onCreate();
        Notification ongoing = new Notification.Builder(this, CHANNEL_SERVICE)
                .setSmallIcon(R.drawable.ic_notification)
                .setContentTitle(getString(R.string.service_title))
                .setContentText(getString(R.string.service_text))
                .setOngoing(true)
                .setForegroundServiceBehavior(Notification.FOREGROUND_SERVICE_IMMEDIATE)
                .setContentIntent(PendingIntent.getActivity(this, 0, new Intent(this, MainActivity.class),
                        PendingIntent.FLAG_IMMUTABLE))
                .build();
        if (Build.VERSION.SDK_INT >= 34) {
            startForeground(SERVICE_NOTIFY_ID, ongoing, ServiceInfo.FOREGROUND_SERVICE_TYPE_SPECIAL_USE);
        } else {
            startForeground(SERVICE_NOTIFY_ID, ongoing);
        }
        PythonBridge.start(this);
        Schedule.refresh(this);
    }

    @Override
    public int onStartCommand(Intent intent, int flags, int startId) {
        return START_STICKY;
    }

    @Override
    public void onDestroy() {
        PythonBridge.stop();
        super.onDestroy();
    }

    @Override
    public IBinder onBind(Intent intent) {
        return null;
    }
}
