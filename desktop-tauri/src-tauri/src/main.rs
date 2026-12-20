// Tauri 2 桌面壳：负责启动/回收 Python 后端、开窗口加载本地面板；关窗收进托盘（Windows / macOS），
// 托盘「退出」才结束。Linux 没开托盘，关窗即退出。
mod backend;

#[cfg(not(target_os = "linux"))]
use std::sync::atomic::{AtomicBool, Ordering};
use std::path::PathBuf;
use std::sync::{Mutex, OnceLock};

use tauri::{Manager, RunEvent, WebviewUrl, WebviewWindowBuilder};
#[cfg(not(target_os = "linux"))]
use tauri::{
    menu::{Menu, MenuItem, PredefinedMenuItem, Submenu},
    tray::{MouseButton, MouseButtonState, TrayIconBuilder, TrayIconEvent},
    WindowEvent,
};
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
    let on_event: backend::HostHook = {
        let handle = app.clone();
        Box::new(move |event| match event {
            backend::HostEvent::Notify(title, body) => show_notify(&handle, title, body),
            // Linux 没有托盘，账号状态摘要没人看
            #[cfg(not(target_os = "linux"))]
            backend::HostEvent::Status(info) => show_tray_status(&handle, info),
            #[cfg(target_os = "linux")]
            backend::HostEvent::Status(_) => {}
        })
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
        // F106 开机自启：后端要写「壳 exe」的启动项（Windows 注册表 Run / Linux autostart / macOS LaunchAgent）
        "--shell-exe".into(),
        std::env::current_exe().map(|p| p.to_string_lossy().into_owned()).unwrap_or_default(),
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
            return backend::spawn(&exe, None, &args, Some(on_event));
        }
    }
    if let Some((python, main)) = backend::repo_dev_backend() {
        return backend::spawn(&python, Some(&main), &args, Some(on_event));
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

/// 显示并聚焦主窗口（托盘、二次启动共用）。后端还没就绪时窗口还没建，这时什么都不做，就绪后自然会弹出来。
fn show_main_window(app: &tauri::AppHandle) {
    if let Some(w) = app.get_webview_window("main") {
        let _ = w.unminimize();
        let _ = w.show();
        let _ = w.set_focus();
    }
}

/// F73 托盘菜单项的 id
#[cfg(not(target_os = "linux"))]
const TRAY_SHOW: &str = "show";
#[cfg(not(target_os = "linux"))]
const TRAY_CHECKIN: &str = "checkin";
#[cfg(not(target_os = "linux"))]
const TRAY_QUIT: &str = "quit";
/// 菜单顶部那一行账号状态（只读）和「各平台状态」子菜单
#[cfg(not(target_os = "linux"))]
const TRAY_HEAD: &str = "status";
#[cfg(not(target_os = "linux"))]
const TRAY_PLATFORMS: &str = "status-platforms";
/// 菜单顶部那一行在收到后端摘要之前的文字
#[cfg(not(target_os = "linux"))]
const TRAY_HEAD_WAITING: &str = "正在连接后端…";

/// F73 账号状态：菜单顶部那一行 + 「各平台状态」子菜单里的平台行。
/// 后端送来摘要之前子菜单里一条都没有，之后按平台增减：能对上的只改文字，多出来的摘掉，不够的补在末尾。
/// 菜单和菜单项都不重建（不调 set_menu）——托盘在 Windows 上是拿着菜单句柄弹出来的，整份重建会把
/// 正开着的右键菜单销毁掉。
#[cfg(not(target_os = "linux"))]
struct TrayStatus {
    head: MenuItem<tauri::Wry>,
    platforms: Submenu<tauri::Wry>,
    rows: Vec<MenuItem<tauri::Wry>>,
    attached: usize,
}

#[cfg(not(target_os = "linux"))]
static TRAY_STATUS: OnceLock<Mutex<TrayStatus>> = OnceLock::new();

/// 第一次把窗口收进托盘时提示一次「还在后台运行」，免得以为程序已经关了
#[cfg(not(target_os = "linux"))]
static TRAY_HINTED: AtomicBool = AtomicBool::new(false);

/// F73 托盘：菜单「账号状态一行 / 各平台状态 ▸ / 打开面板 / 立即签到 / 退出」，左键单击显示窗口。
/// 图标直接用应用图标，不另加资源。只在 Windows / macOS 上开（原因见 Cargo.toml）。
#[cfg(not(target_os = "linux"))]
fn build_tray(app: &tauri::AppHandle) -> tauri::Result<()> {
    // 账号状态是后端就绪之后才送来的（AIC_STATUS 行，见 backend.rs）
    let head = MenuItem::with_id(app, TRAY_HEAD, TRAY_HEAD_WAITING, false, None::<&str>)?;
    let platforms = Submenu::with_id(app, TRAY_PLATFORMS, "各平台状态", true)?;
    let show = MenuItem::with_id(app, TRAY_SHOW, "打开面板", true, None::<&str>)?;
    let checkin = MenuItem::with_id(app, TRAY_CHECKIN, "立即签到", true, None::<&str>)?;
    let quit = MenuItem::with_id(app, TRAY_QUIT, "退出", true, None::<&str>)?;
    let sep_top = PredefinedMenuItem::separator(app)?;
    let sep_bottom = PredefinedMenuItem::separator(app)?;
    let menu = Menu::with_items(app, &[&head, &platforms, &sep_top, &show, &checkin, &sep_bottom, &quit])?;
    let _ = TRAY_STATUS.set(Mutex::new(TrayStatus { head, platforms, rows: Vec::new(), attached: 0 }));
    let mut tray = TrayIconBuilder::with_id("main")
        .tooltip("aiControl")
        .menu(&menu)
        .show_menu_on_left_click(false)
        .on_menu_event(|app, event| match event.id().as_ref() {
            TRAY_SHOW => show_main_window(app),
            TRAY_CHECKIN => trigger_checkin(app),
            TRAY_QUIT => app.exit(0),
            _ => {}
        })
        .on_tray_icon_event(|tray, event| {
            if let TrayIconEvent::Click { button: MouseButton::Left, button_state: MouseButtonState::Up, .. } = event {
                show_main_window(tray.app_handle());
            }
        });
    if let Some(icon) = app.default_window_icon() {
        tray = tray.icon(icon.clone());
    }
    tray.build(app)?;
    Ok(())
}

/// F73 账号状态浮窗：后端送来新的摘要（在读后端 stdout 的线程上），改菜单顶部那一行、各平台的行和悬停提示。
/// 这些调用都会转到主线程去做，所以菜单开着的时候改文字是安全的。
#[cfg(not(target_os = "linux"))]
fn show_tray_status(app: &tauri::AppHandle, info: backend::StatusInfo) {
    let lines = info.platform_lines();
    if let Some(st) = TRAY_STATUS.get().and_then(|s| s.lock().ok()) {
        let mut st = st;
        // 行不够就建；多出来的从子菜单里摘掉但留着对象，平台以后恢复时再 append 回去
        while st.rows.len() < lines.len() {
            let index = st.rows.len();
            let text = lines[index].as_str();
            match MenuItem::with_id(app, format!("{TRAY_PLATFORMS}-{index}"), text, false, None::<&str>) {
                Ok(row) => st.rows.push(row),
                Err(e) => {
                    eprintln!("托盘的平台行没建出来: {e}");
                    break;
                }
            }
        }
        for (row, text) in st.rows.iter().zip(&lines) {
            if let Err(e) = row.set_text(text) {
                eprintln!("托盘的平台行没更新: {e}");
            }
        }
        while st.attached < lines.len() {
            let row = &st.rows[st.attached];
            if let Err(e) = st.platforms.append(row) {
                eprintln!("托盘的平台行没加进去: {e}");
                break;
            }
            st.attached += 1;
        }
        while st.attached > lines.len() {
            let index = st.attached - 1;
            if let Err(e) = st.platforms.remove(&st.rows[index]) {
                eprintln!("托盘的平台行没摘掉: {e}");
                break;
            }
            st.attached = index;
        }
        if let Err(e) = st.head.set_text(info.headline()) {
            eprintln!("托盘的账号状态没更新: {e}");
        }
    }
    if let Some(tray) = app.tray_by_id("main") {
        if let Err(e) = tray.set_tooltip(Some(info.tooltip())) {
            eprintln!("托盘的悬停提示没更新: {e}");
        }
    }
}

/// 后端没起来时菜单顶部那一行如实说明（错误页窗口关掉就退出了，但菜单别一直写「正在连接」）
#[cfg(not(target_os = "linux"))]
fn tray_head_unavailable() {
    if let Some(st) = TRAY_STATUS.get().and_then(|s| s.lock().ok()) {
        let _ = st.head.set_text("账号状态不可用（后端没起来）");
    }
}

/// 托盘「立即签到」：让面板自己点一下顶栏的「立即签到」，走和手点一样的进度弹窗。
/// 面板停在登录页（多用户模式未登录）时顶栏是藏着的，这时只把窗口叫到前面，不点。
#[cfg(not(target_os = "linux"))]
fn trigger_checkin(app: &tauri::AppHandle) {
    show_main_window(app);
    if let Some(w) = app.get_webview_window("main") {
        let js = "document.querySelector('.app') && !document.querySelector('.app').hidden \
                  ? document.getElementById('btn-checkin')?.click() : 0";
        if let Err(e) = w.eval(js) {
            eprintln!("托盘触发签到失败: {e}");
        }
    }
}

/// 后端是不是在跑。没在跑（启动失败时的错误页）时关窗照常退出，不把一个坏掉的壳留在托盘里。
#[cfg_attr(target_os = "linux", allow(dead_code))]     // Linux 没有托盘，关窗本来就退出
fn backend_running(app: &tauri::AppHandle) -> bool {
    app.state::<AppState>().backend.lock().map(|b| b.is_some()).unwrap_or(false)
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
        .plugin(tauri_plugin_single_instance::init(|app, _argv, _cwd| show_main_window(app)))
        // F74：系统通知（由壳在收到后端的 AIC_NOTIFY 行时弹出）
        .plugin(tauri_plugin_notification::init())
        .manage(AppState {
            backend: Mutex::new(None),
        })
        .setup(|app| {
            // F73：先建托盘；窗口要等后端就绪才出现
            #[cfg(not(target_os = "linux"))]
            build_tray(app.handle())?;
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
                        #[cfg(not(target_os = "linux"))]
                        tray_head_unavailable();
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
        #[cfg(not(target_os = "linux"))]
        RunEvent::WindowEvent { label, event: WindowEvent::CloseRequested { api, .. }, .. } if label == "main" => {
            if !backend_running(app_handle) {
                return;     // 后端没起来：窗口里是错误页，关掉就让它退出
            }
            // F73：关窗不退出，收进托盘——后台的定时签到照常跑；要停就用托盘菜单的「退出」
            api.prevent_close();
            if let Some(w) = app_handle.get_webview_window("main") {
                let _ = w.hide();
            }
            if !TRAY_HINTED.swap(true, Ordering::SeqCst) {
                show_notify(app_handle, "aiControl 还在后台运行".into(),
                            "关窗只是收进托盘，定时签到照常跑。右键托盘图标可以打开面板或退出。".into());
            }
        }
        RunEvent::ExitRequested { .. } => {
            // 托盘「退出」（Linux 上是关窗）→ 杀后端；Backend 的 Drop 是双保险。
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
