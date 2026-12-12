package com.aicontrol.app;

import android.app.Application;

import com.chaquo.python.Python;
import com.chaquo.python.android.AndroidPlatform;

/**
 * 进程入口。任何组件用到 Python 之前解释器必须已启动：开机自启时前台服务先于界面创建，
 * 后台作业被系统拉起时甚至没有界面。
 */
public class App extends Application {
    @Override
    public void onCreate() {
        super.onCreate();
        if (!Python.isStarted()) {
            Python.start(new AndroidPlatform(this));
        }
        AppBridge.init(this);
        ServerService.createChannels(this);
    }
}
