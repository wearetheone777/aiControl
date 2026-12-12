package com.aicontrol.app;

import java.io.File;
import java.io.IOException;
import java.io.InputStream;
import java.io.OutputStream;

import android.content.Context;
import android.content.res.AssetManager;

/**
 * 面板静态文件：打包在 assets/www 里，解压到应用数据目录后交给后端的 StaticFiles。
 * assets/www/.build 记录前端内容指纹，指纹没变就跳过解压。
 */
final class Www {
    private static final String ASSET_DIR = "www";
    private static final String STAMP = "build.txt";
    private static volatile String cachedDir;

    private Www() {}

    static String ensure(Context context) throws IOException {
        File target = new File(context.getFilesDir(), "www");
        String stamp = readAsset(context, STAMP);
        if (cachedDir != null && stamp.equals(readFile(new File(target, STAMP)))) {
            return cachedDir;
        }
        File staging = new File(context.getFilesDir(), "www.new");
        deleteRecursively(staging);
        staging.mkdirs();
        copyAssets(context.getAssets(), ASSET_DIR, staging);
        deleteRecursively(target);
        if (!staging.renameTo(target)) {
            throw new IOException("无法替换面板文件目录");
        }
        cachedDir = target.getAbsolutePath();
        return cachedDir;
    }

    private static void copyAssets(AssetManager assets, String path, File target) throws IOException {
        String[] names = assets.list(path);
        if (names == null) {
            return;
        }
        for (String name : names) {
            String child = path + "/" + name;
            File out = new File(target, name);
            String[] grandChildren = assets.list(child);
            if (grandChildren != null && grandChildren.length > 0) {
                out.mkdirs();
                copyAssets(assets, child, out);
            } else {
                try (InputStream in = assets.open(child); OutputStream os = new java.io.FileOutputStream(out)) {
                    byte[] buf = new byte[64 * 1024];
                    int n;
                    while ((n = in.read(buf)) > 0) {
                        os.write(buf, 0, n);
                    }
                }
            }
        }
    }

    private static String readAsset(Context context, String name) throws IOException {
        try (InputStream in = context.getAssets().open(ASSET_DIR + "/" + name)) {
            return new String(readAll(in), "UTF-8").trim();
        }
    }

    private static String readFile(File file) throws IOException {
        if (!file.isFile()) {
            return "";
        }
        try (InputStream in = new java.io.FileInputStream(file)) {
            return new String(readAll(in), "UTF-8").trim();
        }
    }

    private static byte[] readAll(InputStream in) throws IOException {
        java.io.ByteArrayOutputStream out = new java.io.ByteArrayOutputStream();
        byte[] buf = new byte[8192];
        int n;
        while ((n = in.read(buf)) > 0) {
            out.write(buf, 0, n);
        }
        return out.toByteArray();
    }

    private static void deleteRecursively(File file) {
        File[] children = file.listFiles();
        if (children != null) {
            for (File child : children) {
                deleteRecursively(child);
            }
        }
        file.delete();
    }
}
