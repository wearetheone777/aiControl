// Tauri 2 桌面壳：负责启动/回收 Python 后端、开窗口加载本地面板、关窗退出。
mod backend;

use std::path::PathBuf;
use std::sync::{Mutex, OnceLock};

use tauri::{Manager, RunEvent, WebviewUrl, WebviewWindowBuilder};
use tauri_plugin_notification::NotificationExt;

struct AppState {
    backend: Mutex<Option<backend::Backend>>,
}

fn data_dir(app: &tauri::AppHandle) -> PathBuf {
    // 应用数据目录（%APPDATA%\com.aicontrol.desktop\data），升级卸载不动数据
    app.path()
        .app_data_dir()
        .unwrap_or_else(|_| PathBuf::from(".").join("aicontrol-data"))
}

static APP_TOKEN: OnceLock<String> = OnceLock::new();

fn start_backend(app: &tauri::AppHandle) -> Result<(backend::Backend, u16), String> {
    let token = backend::gen_token();
    let _ = APP_TOKEN.set(token.clone());
    let notify: backend::NotifyHook = {
        let handle = app.clone();
        Box::new(move |title, body| show_notify(&handle, title, body))
    };
    let data = data_dir(app);
    std::fs::create_dir_all(&data).map_err(|e| format!("无法创建数据目录: {e}"))?;
    let args: Vec<String> = vec![
        "--port".into(),
        "0".into(), // 系统分配空闲端口，天然避开多实例/端口冲突
        "--token".into(),
        token.clone(),
        "--data-dir".into(),
        data.to_string_lossy().into_owned(),
        "--parent-pid".into(),
        std::process::id().to_string(),
    ];

    // 打包模式：资源目录里的 aicontrol-backend（PyInstaller 目录模式，exe 与依赖同目录）；
    // 开发模式：仓库 venv 直接跑源码，改后端即生效
    if let Ok(res) = app.path().resolve("resources/aicontrol-backend", tauri::path::BaseDirectory::Resource) {
        let exe = if res.is_dir() {
            res.join(if cfg!(windows) { "aicontrol-backend.exe" } else { "aicontrol-backend" })
        } else {
            res
        };
        if exe.exists() {
            return backend::spawn(&exe, None, &args, Some(notify));
        }
    }
    if let Some((python, main)) = backend::repo_dev_backend() {
        return backend::spawn(&python, Some(&main), &args, Some(notify));
    }
    Err("找不到后端程序（aicontrol-backend），请先运行 tools/build_desktop.py 同步".into())
}

fn app_token() -> String {
    APP_TOKEN.get().cloned().unwrap_or_default()
}

/// F74 桌面通知：后端在 stdout 打印 AIC_NOTIFY 时弹一条系统通知。
/// 走壳这一侧而不走页面：窗口收进托盘、页面没在前台时也照常弹。
fn show_notify(app: &tauri::AppHandle, title: String, body: String) {
    let shown = app.notification().builder().title(title).body(body).show();
    if let Err(e) = shown {
        eprintln!("系统通知没弹出来: {e}");
    }
}

fn show_window(app: &tauri::AppHandle, url: &str) -> Result<(), String> {
    let parsed: tauri::Url = url.parse().map_err(|e| format!("URL 无效: {e}"))?;
    if let Some(w) = app.get_webview_window("main") {
        let _ = w.navigate(parsed);
        w.set_focus().map_err(|e| e.to_string())?;
        return Ok(());
    }
    // 后端就绪后才走到这里，无需先隐藏再显示
    WebviewWindowBuilder::new(app, "main", WebviewUrl::External(parsed))
        .title("aiControl · AI 签到管理平台")
        .inner_size(1280.0, 800.0)
        .min_inner_size(480.0, 600.0)
        .center()
        .build()
        .map(|_| ())
        .map_err(|e| e.to_string())
}

fn error_page(message: &str) -> String {
    let safe = message.replace('&', "&amp;").replace('<', "&lt;").replace('>', "&gt;");
    format!(
        "<!DOCTYPE html><html lang=\"zh-CN\"><head><meta charset=\"utf-8\">\
         <meta name=\"viewport\" content=\"width=device-width,initial-scale=1\"><title>aiControl</title>\
         <style>body{{margin:0;min-height:100vh;display:grid;place-items:center;background:#f6f7f9;\
         font-family:-apple-system,\"Segoe UI\",\"PingFang SC\",\"Microsoft YaHei\",sans-serif;color:#5c6370}}\
         div{{text-align:center;max-width:520px;padding:0 24px}}b{{display:block;color:#16181d;font-size:18px;\
         margin-bottom:10px}}p{{font-size:13.5px;line-height:1.7;margin:0}}</style></head>\
         <body><div><b>服务启动失败</b><p>{safe}</p></div></body></html>"
    )
}

fn main() {
    let app = tauri::Builder::default()
        // 二次启动：聚焦已有窗口，不再拉第二个后端
        .plugin(tauri_plugin_single_instance::init(|app, _argv, _cwd| {
            if let Some(w) = app.get_webview_window("main") {
                let _ = w.unminimize();
                let _ = w.set_focus();
            }
        }))
        // F74：系统通知（由壳在收到后端的 AIC_NOTIFY 行时弹出）
        .plugin(tauri_plugin_notification::init())
        .manage(AppState {
            backend: Mutex::new(None),
        })
        .setup(|app| {
            let handle = app.handle().clone();
            // 后端启动放后台线程：冷启动可能十几秒，不能卡住窗口事件循环
            tauri::async_runtime::spawn(async move {
                match start_backend(&handle) {
                    Ok((srv, port)) => {
                        let state = handle.state::<AppState>();
                        *state.backend.lock().unwrap() = Some(srv);
                        let url = format!("http://127.0.0.1:{}/?token={}", port, app_token());
                        if let Err(e) = show_window(&handle, &url) {
                            eprintln!("创建窗口失败: {e}");
                        }
                    }
                    Err(e) => {
                        eprintln!("后端启动失败: {e}");
                        let page = format!("data:text/html;charset=utf-8,{}", urlencode(&error_page(&e)));
                        // 连错误窗口都建不起来就退出，不留无窗口的空壳进程
                        if show_window(&handle, &page).is_err() {
                            handle.exit(1);
                        }
                    }
                }
            });
            Ok(())
        })
        .build(tauri::generate_context!())
        .expect("构建 Tauri 应用失败");

    app.run(|app_handle, event| match event {
        RunEvent::ExitRequested { .. } => {
            // 最后一个窗口关闭 → 杀后端；Backend 的 Drop 是双保险。
            // 先 take 再 kill：让 MutexGuard 在语句结束时释放，避免借用活过 state
            let srv = app_handle.state::<AppState>().backend.lock().unwrap().take();
            if let Some(mut srv) = srv {
                srv.kill();
            }
        }
        _ => {}
    });
}

/// 极简 percent-encode，只用于 data: URL 承载错误页
fn urlencode(s: &str) -> String {
    let mut out = String::with_capacity(s.len());
    for b in s.as_bytes() {
        match b {
            b'A'..=b'Z' | b'a'..=b'z' | b'0'..=b'9' | b'-' | b'_' | b'.' | b'~' => out.push(*b as char),
            _ => out.push_str(&format!("%{b:02X}")),
        }
    }
    out
}
