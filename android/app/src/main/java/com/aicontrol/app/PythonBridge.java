package com.aicontrol.app;

import android.content.Context;
import android.os.SystemClock;

import com.chaquo.python.PyObject;
import com.chaquo.python.Python;

import java.io.File;

/**
 * 原生壳与 APK 内 Python 入口（bootstrap.py）的唯一通话点。
 * Python 侧的启动是异步的：start 立即返回，之后用 port() / error() 轮询。
 */
final class PythonBridge {
    static final int DEFAULT_PORT = 8123;

    private static String localError;

    private PythonBridge() {}

    private static PyObject bootstrap() {
        return Python.getInstance().getModule("bootstrap");
    }

    private static PyObject status() {
        return bootstrap().callAttr("status");
    }

    static void start(Context context) {
        try {
            bootstrap().callAttr("start",
                    new File(context.getFilesDir(), "data").getAbsolutePath(),
                    Www.ensure(context),
                    java.util.TimeZone.getDefault().getID(),
                    DEFAULT_PORT,
                    Token.get(context));
        } catch (Exception e) {
            localError = "面板文件释放失败：" + e;
        }
    }

    static int port() {
        return status().get("port").toInt();
    }

    /** 服务起不来时的原因；正常返回 null。bootstrap.status() 保证 error 是字符串。 */
    static String error() {
        if (localError != null) {
            return localError;
        }
        String e = status().get("error").toString();
        return e.isEmpty() ? null : e;
    }

    /** 服务没在跑就拉起来并等到就绪（最多 60 秒）。后台作业用：那时前台服务可能从未启动过。 */
    static boolean ensureStarted(Context context) {
        start(context);
        for (int i = 0; i < 300; i++) {
            if (port() > 0) {
                return true;
            }
            if (error() != null) {
                return false;
            }
            SystemClock.sleep(200);
        }
        return false;
    }

    /** 最早的下一个任务调度时间（epoch 秒）；没有启用的任务返回 0。 */
    static long nextDue() {
        return (long) bootstrap().callAttr("next_due").toDouble();
    }

    static String runDue() {
        return bootstrap().callAttr("run_due").toString();
    }

    /** 应用内登录页（F100）：交回登录页当前地址和 Cookie 快照（JSON 数组）。回 {status, message}，没有凭据。 */
    static PyObject loginReport(String sessionId, String url, String cookies) {
        return bootstrap().callAttr("login_report", sessionId, url, cookies);
    }

    /** 用户在登录页上取消了。 */
    static void loginCancel(String sessionId) {
        bootstrap().callAttr("login_cancel", sessionId);
    }

    static void stop() {
        try {
            bootstrap().callAttr("stop");
        } catch (RuntimeException ignored) {
            // 解释器尚未启动过时没有可停的东西
        }
    }
}
