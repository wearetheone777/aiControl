package com.aicontrol.app;

import android.content.BroadcastReceiver;
import android.content.Context;
import android.content.Intent;

/** 开机和应用升级完成后：把前台服务和后台作业链重新拉起来（闹钟类机制重启后都会丢）。 */
public class BootReceiver extends BroadcastReceiver {
    @Override
    public void onReceive(Context context, Intent intent) {
        String action = intent.getAction();
        if (Intent.ACTION_BOOT_COMPLETED.equals(action) || Intent.ACTION_MY_PACKAGE_REPLACED.equals(action)) {
            try {
                ServerService.start(context);
            } catch (RuntimeException ignored) {
                // 个别 ROM 不允许开机启动前台服务：留给后台作业链和用户下次打开 App
            }
            Schedule.refresh(context);
        }
    }
}
