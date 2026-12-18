use std::io::BufRead;
use std::path::{Path, PathBuf};
use std::process::{Child, Command, Stdio};
use std::sync::mpsc;
use std::thread;
use std::time::Duration;

use serde::Deserialize;

pub struct Backend {
    child: Child,
}

#[derive(Deserialize)]
struct ReadyInfo {
    port: u16,
    #[allow(dead_code)]
    pid: u32,
}

/// AIC_NOTIFY 行的内容：后端要弹的系统通知
#[derive(Deserialize, Debug, PartialEq)]
struct NotifyInfo {
    title: String,
    #[serde(default)]
    body: String,
}

/// 后端 stdout 的一行
#[derive(Debug, PartialEq)]
enum Line {
    Ready(u16),
    Notify(NotifyInfo),
    Status(StatusInfo),
    Failed(String),
}

/// AIC_STATUS 行里的一个平台：今天签成了几个 / 启用的有几个
#[derive(Deserialize, Debug, Default, PartialEq)]
pub struct PlatformInfo {
    #[serde(default)]
    pub name: String,
    #[serde(default)]
    pub signed: u64,
    #[serde(default)]
    pub active: u64,
}

/// AIC_STATUS 行的内容：账号状态摘要（数字口径和总览页一致）+ 各平台一行，托盘菜单顶部显示
#[derive(Deserialize, Debug, Default, PartialEq)]
pub struct StatusInfo {
    #[serde(default)]
    pub total: u64,
    #[serde(default)]
    pub active: u64,
    #[serde(default)]
    pub signed: u64,
    #[serde(default)]
    pub failed: u64,
    #[serde(default)]
    pub platforms: Vec<PlatformInfo>,
}

impl StatusInfo {
    /// 托盘菜单顶部那一行：今日已签 x / y（今天签成的 / 启用的账号），有失败的带在后面
    pub fn headline(&self) -> String {
        if self.total == 0 {
            return "还没有账号".into();
        }
        if self.active == 0 {
            return "没有启用的账号".into();
        }
        let mut text = format!("今日已签 {} / {}", self.signed, self.active);
        if self.failed > 0 {
            text.push_str(&format!("，失败 {}", self.failed));
        }
        text
    }

    /// 托盘图标的悬停提示。Windows 上限 128 个字符，所以只放一行结论（有停用的账号时带上总数）
    pub fn tooltip(&self) -> String {
        let head = self.headline();
        if self.total > 0 && self.total != self.active {
            format!("aiControl · {head}（共 {} 个账号）", self.total)
        } else {
            format!("aiControl · {head}")
        }
    }

    /// 「各平台状态」子菜单里的行，平台名对齐；一个启用的账号都没有时给一行说明
    pub fn platform_lines(&self) -> Vec<String> {
        if self.platforms.is_empty() {
            return vec!["（没有启用的账号）".into()];
        }
        let width = self.platforms.iter().map(|p| display_width(&p.name)).max().unwrap_or(0);
        self.platforms
            .iter()
            .map(|p| {
                let mut line = p.name.clone();
                for _ in display_width(&p.name)..width {
                    line.push(' ');
                }
                format!("{line}  {} / {}", p.signed, p.active)
            })
            .collect()
    }
}

/// 一个名字在菜单里大概占几格：汉字这类宽字符按 2 格算（只用来对齐，不必和字体量出来的完全一样）
fn display_width(text: &str) -> usize {
    text.chars().map(|c| if c.is_ascii() { 1 } else { 2 }).sum()
}

/// 解析协议行：AIC_READY / AIC_NOTIFY / AIC_STATUS / AIC_ERROR；别的行（比如误打到 stdout 的日志）返回 None。
fn parse_line(line: &str) -> Option<Line> {
    if let Some(json) = line.strip_prefix(READY_PREFIX) {
        return Some(match serde_json::from_str::<ReadyInfo>(json) {
            Ok(info) => Line::Ready(info.port),
            Err(e) => Line::Failed(format!("就绪协议解析失败: {e}")),
        });
    }
    if let Some(json) = line.strip_prefix(NOTIFY_PREFIX) {
        return serde_json::from_str::<NotifyInfo>(json).ok().map(Line::Notify);
    }
    if let Some(json) = line.strip_prefix(STATUS_PREFIX) {
        return serde_json::from_str::<StatusInfo>(json).ok().map(Line::Status);
    }
    if let Some(json) = line.strip_prefix(ERROR_PREFIX) {
        return Some(Line::Failed(
            serde_json::from_str::<serde_json::Value>(json)
                .ok()
                .and_then(|v| v["message"].as_str().map(String::from))
                .unwrap_or_else(|| json.to_string()),
        ));
    }
    None
}

const READY_PREFIX: &str = "AIC_READY ";
const ERROR_PREFIX: &str = "AIC_ERROR ";
/// F74：后端发系统通知——就绪之后仍用 stdout 打一行 AIC_NOTIFY {"title": "...", "body": "..."}
const NOTIFY_PREFIX: &str = "AIC_NOTIFY ";
/// F73：后端发账号状态摘要——打一行 AIC_STATUS {"total": .., "active": .., "signed": .., "failed": ..}
const STATUS_PREFIX: &str = "AIC_STATUS ";

/// 后端通过 stdout 交给壳的事件
#[derive(Debug, PartialEq)]
pub enum HostEvent {
    /// 弹一条系统通知 (title, body)
    Notify(String, String),
    /// 更新托盘菜单里的账号状态
    Status(StatusInfo),
}

/// 读到一条后端事件时回调（在读后端 stdout 的线程上）
pub type HostHook = Box<dyn Fn(HostEvent) + Send + 'static>;

/// 启动后端并等待就绪协议。打包模式传 PyInstaller 目录里的 exe；
/// 开发模式传 venv python + desktop_main.py（extra 为脚本路径）。
/// on_event：后端打印 AIC_NOTIFY / AIC_STATUS 行时回调（窗口收进托盘后也照常）。
pub fn spawn(
    exe: &Path,
    extra: Option<&Path>,
    args: &[String],
    on_event: Option<HostHook>,
) -> Result<(Backend, u16), String> {
    if !exe.exists() {
        return Err(format!("后端程序不存在: {}", exe.display()));
    }
    let mut cmd = Command::new(exe);
    if let Some(script) = extra {
        cmd.arg(script);
    }
    cmd.args(args);
    #[cfg(windows)]
    {
        // CREATE_NO_WINDOW：console=True 打包的后端进程不弹黑框
        use std::os::windows::process::CommandExt;
        cmd.creation_flags(0x0800_0000);
    }
    let mut child = cmd
        .stdin(Stdio::null())
        .stdout(Stdio::piped())
        .stderr(Stdio::piped())
        .spawn()
        .map_err(|e| format!("启动后端失败: {e}"))?;

    let stdout = child.stdout.take().ok_or("无法读取后端输出")?;
    let stderr = child.stderr.take().ok_or("无法读取后端日志")?;
    // stderr 转储到壳的日志（dev 时显示在终端；打包后由系统丢弃/记录）
    thread::spawn(move || {
        for line in std::io::BufReader::new(stderr).lines().map_while(Result::ok) {
            eprintln!("[backend] {line}");
        }
    });

    let (tx, rx) = mpsc::channel::<Result<u16, String>>();
    thread::spawn(move || {
        for line in std::io::BufReader::new(stdout).lines() {
            let Ok(line) = line else { break };
            match parse_line(&line) {
                // 就绪之后不退出：后端还会用这条管道送来系统通知和状态摘要（顺便把管道排空，后端不会写满卡住）
                Some(Line::Ready(port)) => {
                    let _ = tx.send(Ok(port));
                }
                Some(Line::Notify(info)) => {
                    if let Some(hook) = on_event.as_ref() {
                        hook(HostEvent::Notify(info.title, info.body));
                    }
                }
                Some(Line::Status(info)) => {
                    if let Some(hook) = on_event.as_ref() {
                        hook(HostEvent::Status(info));
                    }
                }
                Some(Line::Failed(msg)) => {
                    let _ = tx.send(Err(msg));
                    return;
                }
                None => {}
            }
        }
        let _ = tx.send(Err("后端进程意外退出".into()));
    });

    match rx.recv_timeout(Duration::from_secs(60)) {
        Ok(Ok(port)) => Ok((Backend { child }, port)),
        Ok(Err(msg)) => Err(msg),
        Err(_) => Err("后端 60 秒未就绪".into()),
    }
}

impl Backend {
    pub fn kill(&mut self) {
        // Child::kill 会终止并回收进程（start_kill 是 nightly API，不能用）
        let _ = self.child.kill();
    }
}

impl Drop for Backend {
    fn drop(&mut self) {
        // 兜底：任何路径下壳退出都不留孤儿后端进程
        self.kill();
    }
}

/// 生成 API 访问令牌（面板随 URL 拿到，其他本机进程无从得知）
pub fn gen_token() -> String {
    let mut buf = [0u8; 24];
    if getrandom::fill(&mut buf).is_err() {
        let t = std::time::SystemTime::now()
            .duration_since(std::time::UNIX_EPOCH)
            .map(|d| d.as_nanos())
            .unwrap_or(0);
        for (i, b) in buf.iter_mut().enumerate() {
            *b = ((t >> (i % 64)) as u8) ^ (std::process::id() as u8);
        }
    }
    buf.iter().map(|b| format!("{b:02x}")).collect()
}

pub fn repo_dev_backend() -> Option<(PathBuf, PathBuf)> {
    // 开发模式：直接用仓库里的 venv 跑 desktop_main.py，改后端代码即生效
    let manifest = PathBuf::from(env!("CARGO_MANIFEST_DIR"));
    let backend = manifest.parent()?.parent()?.join("backend");
    let python = backend.join(if cfg!(windows) { ".venv/Scripts/python.exe" } else { ".venv/bin/python" });
    let main = backend.join("desktop_main.py");
    (python.exists() && main.exists()).then(|| (python, main))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn protocol_lines_are_recognised() {
        assert_eq!(parse_line(r#"AIC_READY {"port": 8123, "pid": 42}"#), Some(Line::Ready(8123)));
        // 后端只发 ASCII：中文与换行都在 JSON 转义里
        let notify = parse_line(r#"AIC_NOTIFY {"title": "\u7b7e\u5230\u6ca1\u6210\u529f", "body": "a\nb"}"#);
        assert_eq!(notify, Some(Line::Notify(NotifyInfo { title: "签到没成功".into(), body: "a\nb".into() })));
        // body 可以省略
        assert_eq!(parse_line(r#"AIC_NOTIFY {"title": "t"}"#),
                   Some(Line::Notify(NotifyInfo { title: "t".into(), body: String::new() })));
        assert_eq!(parse_line(r#"AIC_ERROR {"message": "boom"}"#), Some(Line::Failed("boom".into())));
        assert_eq!(parse_line("AIC_ERROR not json"), Some(Line::Failed("not json".into())));
        assert_eq!(parse_line("AIC_READY not json").is_some(), true);        // 解析不了按失败处理
        assert_eq!(parse_line("[backend] uvicorn running"), None);
        assert_eq!(parse_line(r#"AIC_NOTIFY {"body": "no title"}"#), None); // 缺标题的通知丢弃，不当成错误
        // 账号状态摘要：缺的字段按 0 算；不是对象就丢弃
        let status = parse_line(r#"AIC_STATUS {"total": 5, "active": 3, "signed": 2, "failed": 1}"#);
        assert_eq!(status, Some(Line::Status(StatusInfo { total: 5, active: 3, signed: 2, failed: 1, ..Default::default() })));
        assert_eq!(parse_line(r#"AIC_STATUS {"active": 2}"#),
                   Some(Line::Status(StatusInfo { active: 2, ..Default::default() })));
        assert_eq!(parse_line(r#"AIC_STATUS "oops""#), None);
        let with_platforms = parse_line(
            r#"AIC_STATUS {"active": 3, "signed": 2, "platforms": [{"name": "Trae", "signed": 1, "active": 2},
                {"name": "\u8c46\u5305", "signed": 1, "active": 1}]}"#);
        let info = match with_platforms {
            Some(Line::Status(info)) => info,
            other => panic!("应解析出状态摘要，得到 {other:?}"),
        };
        assert_eq!(info.platforms[1], PlatformInfo { name: "豆包".into(), signed: 1, active: 1 });
    }

    #[test]
    fn tray_status_text() {
        let info = |total, active, signed, failed| StatusInfo { total, active, signed, failed, ..Default::default() };
        assert_eq!(info(0, 0, 0, 0).headline(), "还没有账号");
        assert_eq!(info(2, 0, 0, 0).headline(), "没有启用的账号");
        assert_eq!(info(5, 3, 2, 0).headline(), "今日已签 2 / 3");
        assert_eq!(info(5, 3, 2, 1).headline(), "今日已签 2 / 3，失败 1");   // 没失败就不提
        assert_eq!(info(3, 3, 2, 0).tooltip(), "aiControl · 今日已签 2 / 3");     // 都启用：不带总数
        assert_eq!(info(5, 3, 2, 1).tooltip().chars().count() < 128, true);    // Windows 悬停提示的上限
        // 有停用的账号（总数 ≠ 启用数）时提示里带总数
        assert_eq!(info(5, 3, 2, 1).tooltip(), "aiControl · 今日已签 2 / 3，失败 1（共 5 个账号）");
        assert_eq!(info(3, 3, 2, 1).tooltip(), "aiControl · 今日已签 2 / 3，失败 1");
        // 各平台一行：平台名按显示宽度对齐（汉字算 2 格），数字用后端给的「已签 / 启用」
        let mut s = info(5, 3, 2, 1);
        s.platforms = vec![
            PlatformInfo { name: "Trae".into(), signed: 1, active: 2 },
            PlatformInfo { name: "豆包".into(), signed: 1, active: 1 },
            PlatformInfo { name: "MiniMax Code".into(), signed: 0, active: 0 },
        ];
        let pad = " ".repeat(8);                      // 对齐到最长的那行（MiniMax Code，12 格）
        assert_eq!(s.platform_lines(), vec![format!("Trae{pad}  1 / 2"), format!("豆包{pad}  1 / 1"),
                                            "MiniMax Code  0 / 0".to_string()]);
        assert_eq!(info(5, 0, 0, 0).platform_lines(), vec!["（没有启用的账号）"]);
    }
}
