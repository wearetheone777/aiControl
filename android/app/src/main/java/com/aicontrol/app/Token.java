package com.aicontrol.app;

import android.content.Context;
import android.content.SharedPreferences;
import android.util.Base64;

import java.security.SecureRandom;

/** 本地 API 的访问令牌：首次运行随机生成并持久化，随页面 URL 交给面板。 */
final class Token {
    private static final String PREFS = "aic";
    private static final String KEY = "api_token";

    private Token() {}

    static String get(Context context) {
        SharedPreferences prefs = context.getSharedPreferences(PREFS, Context.MODE_PRIVATE);
        String token = prefs.getString(KEY, "");
        if (!token.isEmpty()) {
            return token;
        }
        byte[] raw = new byte[24];
        new SecureRandom().nextBytes(raw);
        token = Base64.encodeToString(raw, Base64.URL_SAFE | Base64.NO_WRAP | Base64.NO_PADDING);
        prefs.edit().putString(KEY, token).apply();
        return token;
    }
}
