package com.aicontrol.app;

import android.Manifest;
import android.app.Activity;
import android.content.Intent;
import android.content.pm.ApplicationInfo;
import android.content.pm.PackageManager;
import android.net.Uri;
import android.os.Build;
import android.os.Bundle;
import android.os.Handler;
import android.os.Looper;
import android.os.SystemClock;
import android.view.KeyEvent;
import android.webkit.WebResourceError;
import android.webkit.WebResourceRequest;
import android.webkit.WebSettings;
import android.webkit.WebView;
import android.webkit.WebViewClient;

/**
 * 界面 = 一个加载本地面板的 WebView。面板跑在应用进程内的 127.0.0.1 上，
 * 访问令牌随 URL 交给页面（页面存下后带在 API 请求头里），所以不往 WebView 里挂任何 JS 桥。
 */
public class MainActivity extends Activity {
    private static final String HOST = "127.0.0.1";
    private static final String RETRY_SCHEME = "aic";
    private static final int WAIT_STEPS = 300;  // 200ms × 300 = 最多等 60 秒

    private static final String PAGE_STYLE = "<style>"
            + "body{margin:0;min-height:100vh;display:grid;place-items:center;"
            + "font-family:-apple-system,\"PingFang SC\",\"Microsoft YaHei\",sans-serif;"
            + "background:#f6f7f9;color:#5c6370;-webkit-text-size-adjust:100%}"
            + "div{text-align:center;padding:0 32px}b{display:block;color:#16181d;font-size:17px;font-weight:600;margin-bottom:8px}"
            + "p{font-size:13px;line-height:1.6;margin:0}a{display:inline-block;margin-top:20px;padding:9px 18px;border-radius:10px;"
            + "background:#4f6bf5;color:#fff;font-size:14px;text-decoration:none}</style>";

    private final Handler main = new Handler(Looper.getMainLooper());
    private WebView web;
    private volatile boolean waiting;

    @Override
    protected void onCreate(Bundle state) {
        super.onCreate(state);
        requestNotificationPermission();
        try {
            ServerService.start(this);
        } catch (RuntimeException ignored) {
            // 系统拒绝启动前台服务（极少见）：后台作业链与下次打开 App 仍会拉起
        }
        boolean debuggable = (getApplicationInfo().flags & ApplicationInfo.FLAG_DEBUGGABLE) != 0;
        WebView.setWebContentsDebuggingEnabled(debuggable);

        web = new WebView(this);
        WebSettings s = web.getSettings();
        s.setJavaScriptEnabled(true);  // 面板全部由 JS 渲染
        s.setDomStorageEnabled(true);
        s.setAllowFileAccess(false);
        s.setAllowContentAccess(false);
        s.setTextZoom(100);  // 跟随系统超大字号会把布局撑破
        web.setOverScrollMode(WebView.OVER_SCROLL_NEVER);
        web.setBackgroundColor(0xFFF6F7F9);
        web.setWebViewClient(new WebViewClient() {
            @Override
            public boolean shouldOverrideUrlLoading(WebView view, WebResourceRequest request) {
                Uri uri = request.getUrl();
                if (isLocal(uri)) {
                    return false;
                }
                if (RETRY_SCHEME.equals(uri.getScheme())) {
                    load();
                    return true;
                }
                if ("http".equals(uri.getScheme()) || "https".equals(uri.getScheme())) {
                    try {
                        startActivity(new Intent(Intent.ACTION_VIEW, uri));  // 外部链接交给系统浏览器
                    } catch (RuntimeException ignored) {
                    }
                }
                return true;  // 其余（file://、content:// 等）一律拦截
            }

            @Override
            public void onReceivedError(WebView view, WebResourceRequest request, WebResourceError error) {
                if (request.isForMainFrame() && !waiting) {
                    main.postDelayed(MainActivity.this::load, 1500);  // 后端短暂不可用：回到等待流程
                }
            }
        });
        setContentView(web);
        load();
    }

    /** 先显示本地等待页，后台线程等后端就绪后再把面板地址交给 WebView。 */
    private void load() {
        waiting = true;
        web.loadDataWithBaseURL(null, page("正在启动签到服务", "首次启动需要几秒钟", false), "text/html", "utf-8", null);
        new Thread(() -> {
            int port = 0;
            for (int i = 0; i < WAIT_STEPS && !isFinishing(); i++) {
                port = PythonBridge.port();
                if (port > 0) {
                    break;
                }
                String error = PythonBridge.error();
                if (error != null) {
                    main.post(() -> showError(error));
                    return;
                }
                SystemClock.sleep(200);
            }
            final int ready = port;
            main.post(() -> {
                if (isFinishing()) {
                    return;
                }
                waiting = false;
                if (ready > 0) {
                    web.loadUrl("http://" + HOST + ":" + ready + "/?token=" + Token.get(MainActivity.this));
                } else {
                    showError("服务启动超时");
                }
            });
        }, "wait-for-server").start();
    }

    private void showError(String message) {
        waiting = false;
        if (isFinishing()) {
            return;
        }
        web.loadDataWithBaseURL(null, page("服务启动失败", message, true), "text/html", "utf-8", null);
    }

    private static String page(String title, String text, boolean retry) {
        return "<!DOCTYPE html><html lang=\"zh-CN\"><head><meta charset=\"utf-8\">"
                + "<meta name=\"viewport\" content=\"width=device-width,initial-scale=1\">" + PAGE_STYLE
                + "</head><body><div><b>" + escape(title) + "</b><p>" + escape(text) + "</p>"
                + (retry ? "<a href=\"" + RETRY_SCHEME + "://retry\">重新启动</a>" : "")
                + "</div></body></html>";
    }

    private static String escape(String s) {
        return s.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;").replace("\"", "&quot;");
    }

    private static boolean isLocal(Uri uri) {
        return HOST.equals(uri.getHost()) && "http".equals(uri.getScheme());
    }

    private void requestNotificationPermission() {
        if (Build.VERSION.SDK_INT >= 33
                && checkSelfPermission(Manifest.permission.POST_NOTIFICATIONS) != PackageManager.PERMISSION_GRANTED) {
            requestPermissions(new String[]{Manifest.permission.POST_NOTIFICATIONS}, 1);
        }
    }

    @Override
    public boolean onKeyDown(int keyCode, KeyEvent event) {
        if (keyCode == KeyEvent.KEYCODE_BACK) {
            // 有弹窗先关弹窗；否则回到桌面而不是退出——签到服务要一直在
            web.evaluateJavascript("window.AIC ? !!window.AIC.closeOverlay() : false",
                    closed -> {
                        if (!"true".equals(closed)) {
                            moveTaskToBack(true);
                        }
                    });
            return true;
        }
        return super.onKeyDown(keyCode, event);
    }

    @Override
    protected void onDestroy() {
        if (web != null) {
            web.destroy();
            web = null;
        }
        super.onDestroy();
    }
}
