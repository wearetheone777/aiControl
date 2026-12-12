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

const READY_PREFIX: &str = "AIC_READY ";
const ERROR_PREFIX: &str = "AIC_ERROR ";

/// 启动后端并等待就绪协议。打包模式传 PyInstaller 目录里的 exe；
/// 开发模式传 venv python + desktop_main.py（extra 为脚本路径）。
pub fn spawn(exe: &Path, extra: Option<&Path>, args: &[String]) -> Result<(Backend, u16), String> {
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
            if let Some(json) = line.strip_prefix(READY_PREFIX) {
                let result = serde_json::from_str::<ReadyInfo>(json)
                    .map(|r| r.port)
                    .map_err(|e| format!("就绪协议解析失败: {e}"));
                let _ = tx.send(result);
                return;
            }
            if let Some(json) = line.strip_prefix(ERROR_PREFIX) {
                let msg = serde_json::from_str::<serde_json::Value>(json)
                    .ok()
                    .and_then(|v| v["message"].as_str().map(String::from))
                    .unwrap_or_else(|| json.to_string());
                let _ = tx.send(Err(msg));
                return;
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
