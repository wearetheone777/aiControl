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
    Failed(String),
}

/// 解析协议行：AIC_READY / AIC_NOTIFY / AIC_ERROR；别的行（比如误打到 stdout 的日志）返回 None。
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

/// 收到后端的系统通知请求时回调 (title, body)
pub type NotifyHook = Box<dyn Fn(String, String) + Send + 'static>;

/// 启动后端并等待就绪协议。打包模式传 PyInstaller 目录里的 exe；
/// 开发模式传 venv python + desktop_main.py（extra 为脚本路径）。
/// on_notify：后端打印 AIC_NOTIFY 行时回调，用来弹系统通知（窗口收进托盘后也照常）。
pub fn spawn(
    exe: &Path,
    extra: Option<&Path>,
    args: &[String],
    on_notify: Option<NotifyHook>,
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
                // 就绪之后不退出：后端还会用这条管道送来系统通知（顺便把管道排空，后端不会写满卡住）
                Some(Line::Ready(port)) => {
                    let _ = tx.send(Ok(port));
                }
                Some(Line::Notify(info)) => {
                    if let Some(notify) = on_notify.as_ref() {
                        notify(info.title, info.body);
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
    }
}
