package com.aicontrol.app;

import android.app.Activity;
import android.content.Context;
import android.content.Intent;
import android.graphics.Bitmap;
import android.net.Uri;
import android.os.Bundle;
import android.os.Handler;
import android.os.HandlerThread;
import android.os.Looper;
import android.os.SystemClock;
import android.util.ArraySet;
import android.view.Gravity;
import android.view.KeyEvent;
import android.view.View;
import android.webkit.CookieManager;
import android.webkit.WebResourceError;
import android.webkit.WebResourceRequest;
import android.webkit.WebResourceResponse;
import android.webkit.WebSettings;
import android.webkit.WebView;
import android.webkit.WebViewClient;
import android.widget.LinearLayout;
import android.widget.ProgressBar;
import android.widget.TextView;

import com.chaquo.python.PyObject;

import org.json.JSONArray;
import org.json.JSONException;
import org.json.JSONObject;

import java.io.ByteArrayInputStream;
import java.nio.charset.StandardCharsets;
import java.util.Collections;
import java.util.Set;

/**
 * 应用内登录页（F100）：平台的登录页在 App 自己的 WebView 里打开，登录后把登录态交回后端。
 *
 * 桌面端的后端是自己拉起系统浏览器、靠本机回调端口 / 设备授权轮询 / 调试协议拿登录态；安卓上没有这一套，
 * 所以由这个页面顶替"浏览器 + 调试协议"的角色，后端那边的流程（app/logins/*）和落库逻辑一行不用改：
 *   1. 后端发起登录 → AppBridge.openLogin(会话号, 说明)：要打开的地址、要盯的回跳地址、要读 Cookie 的地址、时限；
 *   2. 页面每次加载完、之后每隔两秒：把当前地址和 Cookie 快照报回后端（bootstrap.login_report）。
 *      地址落到回跳地址上时这条链接本身就带着会话，报回去等于"粘贴回调链接"；Cookie 由后端判断登录态齐不齐；
 *   3. 后端有了结论（ok / failed）会反过来通知（AppBridge.loginDone）；这里报回时也会直接拿到结论。
 *
 * 约定：这个 WebView 不挂任何 JS 桥，只放行 http / https，不改 User-Agent，不替用户处理任何人机验证——
 * 登录、扫码、验证码都由用户在官方页面上自己完成，这里只负责把登录后的会话带回来。
 * 页面里不出现面板的访问令牌：登录页和面板（MainActivity）是两个互不相干的 WebView。
 */
public class LoginActivity extends Activity {
    static final String EXTRA_SESSION = "session";
    static final String EXTRA_DESCRIPTION = "description";

    private static final long TICK_MS = 2000;          // 多久看一次页面地址和 Cookie
    private static final long GRACE_MS = 15_000L;      // 后端自己的时限过去这么久还没结论：最后问一次
    private static final long CLOSE_OK_MS = 1200L, CLOSE_FAIL_MS = 3000L;
    private static final int COOKIE_LIMIT = 300;       // 一次快照最多带多少条，和后端 logins.host 对齐
    private static final String RETRY_SCHEME = "aic-login";
    private static final int INK = 0xFF16181D, MUTED = 0xFF5C6370, ACCENT = 0xFF4F6BF5, LINE = 0xFFE6E8EC;

    private static final String PAGE_STYLE = "<style>"
            + "body{margin:0;min-height:100vh;display:grid;place-items:center;"
            + "font-family:-apple-system,\"PingFang SC\",\"Microsoft YaHei\",sans-serif;"
            + "background:#f6f7f9;color:#5c6370;-webkit-text-size-adjust:100%}"
            + "div{text-align:center;padding:0 32px}b{display:block;color:#16181d;font-size:17px;font-weight:600;margin-bottom:8px}"
            + "p{font-size:13px;line-height:1.6;margin:0}small{display:block;margin-top:6px;font-size:11px;color:#9aa1ad}"
            + "a{display:inline-block;margin-top:20px;padding:9px 18px;border-radius:10px;background:#4f6bf5;color:#fff;"
            + "font-size:14px;text-decoration:none}a.ghost{background:#fff;color:#5c6370;border:1px solid #e6e8ec}</style>";

    private static LoginActivity current;      // 栈里最上面那一个：后端的通知按会话号交给它。只在主线程碰

    private final Handler main = new Handler(Looper.getMainLooper());
    private final Runnable check = this::check;
    private final Runnable close = this::finish;

    private WebView web;
    private TextView title, status;
    private ProgressBar progress;
    private HandlerThread worker;
    private Handler reporter;                   // 报回后端用的后台线程：不占主线程，也不和 WebView 抢

    private String sessionId = "";
    private String url = "";
    private volatile String callback = "";      // 回跳地址：页面一跳到它就算登录完成
    private String[] cookieUrls = new String[0];
    private long deadline;                      // uptimeMillis：过了它就按超时收尾
    private boolean dead;                       // onDestroy 之后：后台线程晚到的回调不能再碰界面
    private boolean finished;                   // 已有结论 / 已取消：不再报
    private boolean reporting;                  // 有一次报回还在路上
    private boolean arrived;                    // 已经跳到回跳地址了
    private String callbackLink = "";           // 拦下的那条回跳链接：跳到之后每次报回带的都是它

    /** 后端发起了一次登录：打开（或换到）这个会话的登录页。只在主线程调。 */
    static void open(Context context, String session, String description) {
        // 一律走 startActivity：登录页已经在最前面时（singleTop）由 onNewIntent 换到这个会话；还活着却被挡在
        // 面板后面时（CLEAR_TOP）被提到前面。只改 current 的内容不会把页面带到用户眼前
        try {
            context.startActivity(new Intent(context, LoginActivity.class)
                    .addFlags(Intent.FLAG_ACTIVITY_NEW_TASK | Intent.FLAG_ACTIVITY_CLEAR_TOP
                            | Intent.FLAG_ACTIVITY_SINGLE_TOP)
                    .putExtra(EXTRA_SESSION, session).putExtra(EXTRA_DESCRIPTION, description));
        } catch (RuntimeException ignored) {
            // 系统不让从后台开界面这类情况：后端那边到点会按超时收尾，面板上也能重开登录页
        }
    }

    /** 后端要让登录页访问一个地址（百度搭子要进一次 console 才种得下会话 Cookie）。 */
    static void navigate(String session, String target) {
        if (current != null && current.sessionId.equals(session)) {
            current.load(target);
        }
    }

    /** 后端有了结论：关掉登录页。 */
    static void done(String session, String state, String message) {
        if (current != null && current.sessionId.equals(session)) {
            current.finishWith(state, message);
        }
    }

    @Override
    protected void onCreate(Bundle state) {
        super.onCreate(state);
        build();
        worker = new HandlerThread("login-report");
        worker.start();
        reporter = new Handler(worker.getLooper());
        current = this;
        show(getIntent().getStringExtra(EXTRA_SESSION), getIntent().getStringExtra(EXTRA_DESCRIPTION));
    }

    @Override
    protected void onNewIntent(Intent intent) {
        super.onNewIntent(intent);
        setIntent(intent);
        show(intent.getStringExtra(EXTRA_SESSION), intent.getStringExtra(EXTRA_DESCRIPTION));
    }

    /** 换到（或第一次打开）一个会话的登录页。 */
    private void show(String session, String description) {
        main.removeCallbacks(close);
        main.removeCallbacks(check);
        finished = reporting = arrived = false;
        callbackLink = "";
        sessionId = session == null ? "" : session;
        try {
            JSONObject info = new JSONObject(description == null ? "" : description);
            url = info.optString("url");
            callback = info.optString("callback");
            JSONArray sites = info.optJSONArray("cookie_urls");
            cookieUrls = new String[sites == null ? 0 : sites.length()];
            for (int i = 0; i < cookieUrls.length; i++) {
                cookieUrls[i] = sites.optString(i);
            }
            deadline = SystemClock.uptimeMillis() + Math.max(info.optLong("expires_in", 300), 0) * 1000 + GRACE_MS;
            title.setText(info.optString("title"));
        } catch (JSONException e) {
            finish();               // 说明都读不出来：没法登录，回面板重新发起
            return;
        }
        if (sessionId.isEmpty() || url.isEmpty()) {
            finish();
            return;
        }
        status.setText(R.string.login_hint);
        status.setVisibility(View.VISIBLE);
        load(url);
        main.postDelayed(check, TICK_MS);     // 页面一直加载不完也要开始巡检：超时和"其实已经登录"都靠它发现
    }

    private void build() {
        LinearLayout column = new LinearLayout(this);
        column.setOrientation(LinearLayout.VERTICAL);

        LinearLayout bar = new LinearLayout(this);
        bar.setOrientation(LinearLayout.HORIZONTAL);
        bar.setGravity(Gravity.CENTER_VERTICAL);
        bar.setPadding(dp(14), dp(8), dp(6), dp(6));
        title = new TextView(this);
        title.setTextSize(16);
        title.setTextColor(INK);
        title.setMaxLines(1);
        bar.addView(title, new LinearLayout.LayoutParams(0, LinearLayout.LayoutParams.WRAP_CONTENT, 1));

        progress = new ProgressBar(this, null, android.R.attr.progressBarStyleHorizontal);
        progress.setIndeterminate(true);
        LinearLayout.LayoutParams spin = new LinearLayout.LayoutParams(dp(72), dp(4));
        spin.setMargins(dp(10), 0, dp(12), 0);
        bar.addView(progress, spin);

        TextView cancel = new TextView(this);
        cancel.setText(R.string.login_cancel);
        cancel.setTextSize(14);
        cancel.setTextColor(ACCENT);
        cancel.setPadding(dp(10), dp(6), dp(10), dp(6));
        cancel.setOnClickListener(view -> cancel());
        bar.addView(cancel, new LinearLayout.LayoutParams(LinearLayout.LayoutParams.WRAP_CONTENT,
                LinearLayout.LayoutParams.WRAP_CONTENT));

        status = new TextView(this);
        status.setTextSize(12);
        status.setTextColor(MUTED);
        status.setMaxLines(2);
        status.setPadding(dp(14), 0, dp(14), dp(8));
        status.setVisibility(View.GONE);

        web = new WebView(this);
        WebSettings s = web.getSettings();
        s.setJavaScriptEnabled(true);          // 登录页全是脚本渲染
        s.setDomStorageEnabled(true);          // 不少登录页把状态放在 localStorage / sessionStorage
        s.setAllowFileAccess(false);
        s.setAllowContentAccess(false);
        s.setTextZoom(100);
        web.setBackgroundColor(0xFFF6F7F9);
        // 默认不带第三方 Cookie（targetSdk 21 起如此）：登录页里的扫码 / 单点登录常要靠别的域种 Cookie
        CookieManager.getInstance().setAcceptThirdPartyCookies(web, true);
        web.setWebViewClient(new WebViewClient() {
            @Override
            public boolean shouldOverrideUrlLoading(WebView view, WebResourceRequest request) {
                Uri uri = request.getUrl();
                String target = uri.toString();
                if (finished) {
                    return false;              // 收尾阶段只剩本程序自己的结果页
                }
                String back = callback;
                if (!back.isEmpty() && target.startsWith(back)) {
                    arrived(target);            // 回跳：链接本身就是结果，不让它真的发出去
                    return true;
                }
                if (!request.isForMainFrame()) {
                    return false;              // 页内框架（单点登录、验证码组件）照常加载：只盯页面本身的跳转
                }
                if (RETRY_SCHEME.equals(uri.getScheme())) {
                    if ("retry".equals(uri.getHost())) {
                        load(url);
                    } else if ("cancel".equals(uri.getHost())) {
                        cancel();
                    }
                    return true;
                }
                // 页面本身只许留在网页上：各家的 App 唤起、intent:、下载这类跳转一律拦下，登录不能跳出这个页面。
                // about:blank / data: 放行：本程序换上的结果页就是这种地址
                return !webScheme(uri.getScheme());
            }

            @Override
            public WebResourceResponse shouldInterceptRequest(WebView view, WebResourceRequest request) {
                // 没走上面那条路的主文档请求（个别的跳转方式）：回跳同样不放过
                String back = callback;
                if (request.isForMainFrame() && !back.isEmpty() && request.getUrl().toString().startsWith(back)) {
                    String target = request.getUrl().toString();
                    main.post(() -> arrived(target));
                    return new WebResourceResponse("text/html", "utf-8", 200, "OK", Collections.emptyMap(),
                            new ByteArrayInputStream(local(getString(R.string.login_saving), "", null, false)
                                    .getBytes(StandardCharsets.UTF_8)));
                }
                return null;
            }

            @Override
            public void onPageStarted(WebView view, String target, Bitmap favicon) {
                progress.setVisibility(View.VISIBLE);
            }

            @Override
            public void onPageFinished(WebView view, String target) {
                progress.setVisibility(View.INVISIBLE);
                look();                            // 加载完先看一眼，不等下一个两秒
            }

            @Override
            public void onReceivedError(WebView view, WebResourceRequest request, WebResourceError error) {
                // 只管主文档打不开（断网、DNS、证书…）；登录流程里出现的 4xx 页面是给用户看的，照常显示
                if (!request.isForMainFrame() || done() || arrived) {
                    return;
                }
                progress.setVisibility(View.INVISIBLE);
                CharSequence why = error.getErrorCode() + " " + error.getDescription();
                web.loadDataWithBaseURL(null, local(getString(R.string.login_load_failed),
                        getString(R.string.login_load_failed_text), why, true), "text/html", "utf-8", null);
            }
        });

        View line = new View(this);
        line.setBackgroundColor(LINE);
        column.addView(bar, new LinearLayout.LayoutParams(LinearLayout.LayoutParams.MATCH_PARENT,
                LinearLayout.LayoutParams.WRAP_CONTENT));
        column.addView(status, new LinearLayout.LayoutParams(LinearLayout.LayoutParams.MATCH_PARENT,
                LinearLayout.LayoutParams.WRAP_CONTENT));
        column.addView(line, new LinearLayout.LayoutParams(LinearLayout.LayoutParams.MATCH_PARENT, 1));
        column.addView(web, new LinearLayout.LayoutParams(LinearLayout.LayoutParams.MATCH_PARENT, 0, 1));
        setContentView(column);
    }

    private void load(String target) {
        if (web != null && target.startsWith("http")) {
            progress.setVisibility(View.VISIBLE);
            web.loadUrl(target);
        }
    }

    /** 这个页面不用再管了：已经有结论 / 已取消，或者 Activity 已经收掉。 */
    private boolean done() {
        return dead || finished || isFinishing();
    }

    /** 页面本身的跳转里放行的协议：网页，以及本程序换上去的结果页（loadDataWithBaseURL 的地址）。 */
    private static boolean webScheme(String scheme) {
        return "http".equals(scheme) || "https".equals(scheme) || "about".equals(scheme) || "data".equals(scheme);
    }

    // ---------------------------------------------------------------- 看一眼页面、报回后端
    private void check() {
        if (done()) {
            return;
        }
        if (SystemClock.uptimeMillis() > deadline) {
            report(currentPage(), true);     // 后端的时限早过了还没结论：最后问一次，它会按超时收尾
            return;
        }
        look();
    }

    /** 把页面当前地址和 Cookie 快照报回去。定时看的那一眼和加载完的那一眼都走这里。 */
    private void look() {
        if (done() || reporting) {
            return;                 // 上一次还在路上：它回来时会再排下一拍
        }
        report(currentPage(), false);
    }

    /** 要报回后端的"页面当前地址"。拦到回跳之后报的是那条链接：页面并没有真的跳过去，WebView 里还停在平台页上。 */
    private String currentPage() {
        return arrived ? callbackLink : pageUrl();
    }

    private void report(String page, boolean last) {
        final String session = sessionId;
        reporting = true;
        reporter.post(() -> {
            String state = "", message = "";
            try {
                PyObject reply = PythonBridge.loginReport(session, page, cookies(page));
                state = reply.get("status").toString();
                message = reply.get("message").toString();
            } catch (RuntimeException e) {
                state = "error";     // 后端这一下没答上来（比如还没起来）：当没报过，下一拍再看
            }
            final String got = state, text = message;
            main.post(() -> reported(session, got, text, last));
        });
    }

    private void reported(String session, String state, String message, boolean last) {
        reporting = false;
        if (done() || !session.equals(sessionId)) {
            return;                  // 已经有结论、页面已收掉，或者中途换了会话
        }
        if ("ok".equals(state) || "failed".equals(state)) {
            finishWith(state, message);
        } else if (last) {
            finishWith("failed", getString(R.string.login_timeout));
        } else {
            main.removeCallbacks(check);
            main.postDelayed(check, TICK_MS);
        }
    }

    /** 页面跳到了回跳地址：链接里带着会话，原样交给后端（和桌面端"粘贴回调链接"同一条路）。 */
    private void arrived(String link) {
        if (done()) {
            return;
        }
        callbackLink = link;
        if (!arrived) {
            arrived = true;
            progress.setVisibility(View.INVISIBLE);
            web.stopLoading();
            web.loadDataWithBaseURL(null, local(getString(R.string.login_saving), "", null, false),
                    "text/html", "utf-8", null);     // 用本程序的页面替掉平台页：回跳链接不让 WebView 显示出来
        }
        report(link, false);                        // 报的是这条链接本身，不是 WebView 里现在停着的页面
    }

    private String pageUrl() {
        try {
            String page = web.getUrl();              // 只能在主线程调
            return page == null ? "" : page;
        } catch (RuntimeException e) {
            return "";
        }
    }

    /** CookieManager 只能按地址问"发给这个地址的有哪些 Cookie"：后端点名的地址和页面当前地址都问一遍。 */
    private String cookies(String page) {
        CookieManager jar = CookieManager.getInstance();
        JSONArray out = new JSONArray();
        Set<String> asked = new ArraySet<>();
        for (String site : cookieUrls) {
            collect(jar, site, out, asked);
        }
        collect(jar, page, out, asked);
        return out.toString();
    }

    private static void collect(CookieManager jar, String site, JSONArray out, Set<String> asked) {
        if (site == null || !site.startsWith("http") || !asked.add(site) || out.length() >= COOKIE_LIMIT) {
            return;
        }
        String header = jar.getCookie(site);
        if (header == null) {
            return;
        }
        for (String part : header.split(";")) {
            int eq = part.indexOf('=');
            if (eq <= 0) {
                continue;
            }
            try {
                out.put(new JSONObject().put("name", part.substring(0, eq).trim())
                        .put("value", part.substring(eq + 1).trim()).put("url", site));
            } catch (JSONException impossible) {
                // put 的是字符串，不会失败
            }
        }
    }

    // ---------------------------------------------------------------- 收尾
    private void finishWith(String state, String message) {
        if (done()) {
            return;                  // 只认第一个结论（报回的结果和后端的通知常常一前一后到）
        }
        finished = true;
        main.removeCallbacks(check);
        web.stopLoading();
        progress.setVisibility(View.INVISIBLE);
        status.setVisibility(View.VISIBLE);
        String reason = message == null ? "" : message;
        if ("ok".equals(state)) {
            status.setText(R.string.login_saving);
            web.loadDataWithBaseURL(null, local(getString(R.string.login_done), "", null, false),
                    "text/html", "utf-8", null);
            main.postDelayed(close, CLOSE_OK_MS);
        } else if ("cancelled".equals(state)) {
            finish();                // 取消不用停留
        } else {
            // 留在原页面上让用户看清平台页说了什么；原因同时会出现在面板的等待框里
            status.setText(getString(R.string.login_failed) + (reason.isEmpty() ? "" : "：" + reason));
            main.postDelayed(close, CLOSE_FAIL_MS);
        }
    }

    private void cancel() {
        if (done()) {
            return;                  // 已经有结论（多半是登录成功、正在收尾）：不把成功改成取消
        }
        finished = true;
        main.removeCallbacks(check);
        final String session = sessionId;
        reporter.post(() -> {
            try {
                PythonBridge.loginCancel(session);      // 后端把"已取消"留给面板读一次；登录恰好已成功则不动结论
            } catch (RuntimeException ignored) {
                // 后端没答上来也没关系：会话到点会按超时收尾
            }
        });
        finish();
    }

    private String local(String headline, String text, CharSequence detail, boolean retry) {
        return "<!DOCTYPE html><html lang=\"zh-CN\"><head><meta charset=\"utf-8\">"
                + "<meta name=\"viewport\" content=\"width=device-width,initial-scale=1\">" + PAGE_STYLE
                + "</head><body><div><b>" + escape(headline) + "</b>"
                + (text.isEmpty() ? "" : "<p>" + escape(text) + "</p>")
                + (detail == null || detail.length() == 0 ? "" : "<small>" + escape(detail.toString()) + "</small>")
                + (retry ? "<div><a href=\"" + RETRY_SCHEME + "://retry\">" + getString(R.string.login_retry)
                + "</a> <a class=\"ghost\" href=\"" + RETRY_SCHEME + "://cancel\">"
                + getString(R.string.login_cancel) + "</a></div>" : "")
                + "</div></body></html>";
    }

    private int dp(float value) {
        return Math.round(value * getResources().getDisplayMetrics().density);
    }

    private static String escape(String s) {
        return s.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;").replace("\"", "&quot;");
    }

    @Override
    public boolean onKeyDown(int keyCode, KeyEvent event) {
        if (keyCode == KeyEvent.KEYCODE_BACK) {
            cancel();                // 返回 = 不登了
            return true;
        }
        return super.onKeyDown(keyCode, event);
    }

    @Override
    protected void onDestroy() {
        // 不是取消、也没有结论就被收掉（面板被切回前台）：后端那边到点会按超时收尾，面板上也能重开登录页
        dead = true;                 // 报回线程晚到的那一下会再 post 回主线程：让它知道页面已经没了
        main.removeCallbacksAndMessages(null);
        if (worker != null) {
            worker.quitSafely();     // 排着的那次取消照常送出
        }
        if (web != null) {
            web.destroy();
            web = null;
        }
        if (current == this) {
            current = null;
        }
        super.onDestroy();
    }
}
