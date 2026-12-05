use serde::Serialize;
use std::path::Path;
use std::process::Command;

#[cfg(target_os = "windows")]
use std::os::windows::process::CommandExt;

#[cfg(target_os = "windows")]
const CREATE_NO_WINDOW: u32 = 0x08000000;

#[derive(Debug, Clone, Serialize)]
pub struct ToolCheckResult {
    pub name: String,
    pub available: bool,
    pub version: Option<String>,
    pub detail: Option<String>,
}

#[derive(Debug, Clone, Serialize)]
pub struct HostEnvironmentReport {
    pub os: String,
    pub tools: Vec<ToolCheckResult>,
    pub docker_daemon_running: bool,
}

fn run_version_cmd(bin: &str, args: &[&str]) -> ToolCheckResult {
    let mut cmd = Command::new(bin);
    cmd.args(args);
    #[cfg(target_os = "windows")]
    cmd.creation_flags(CREATE_NO_WINDOW);

    match cmd.output() {
        Ok(out) => {
            let stdout = String::from_utf8_lossy(&out.stdout).trim().to_string();
            let stderr = String::from_utf8_lossy(&out.stderr).trim().to_string();
            let first_line = stdout
                .lines()
                .next()
                .or_else(|| stderr.lines().next())
                .map(|s| s.to_string());
            ToolCheckResult {
                name: bin.to_string(),
                available: out.status.success(),
                version: first_line,
                detail: if out.status.success() {
                    None
                } else {
                    Some(stderr)
                },
            }
        }
        Err(e) => ToolCheckResult {
            name: bin.to_string(),
            available: false,
            version: None,
            detail: Some(e.to_string()),
        },
    }
}

#[tauri::command]
pub fn check_host_environment() -> HostEnvironmentReport {
    let os = std::env::consts::OS.to_string();
    let mut tools = vec![
        run_version_cmd("docker", &["--version"]),
        run_version_cmd("adb", &["version"]),
        run_version_cmd("scrcpy", &["--version"]),
    ];

    if os == "macos" {
        tools.push(run_version_cmd("limactl", &["--version"]));
    } else if os == "windows" {
        tools.push(run_version_cmd("wsl", &["--status"]));
    }

    let mut docker_info = Command::new("docker");
    docker_info.arg("info");
    #[cfg(target_os = "windows")]
    docker_info.creation_flags(CREATE_NO_WINDOW);
    let docker_daemon_running = docker_info
        .output()
        .map(|o| o.status.success())
        .unwrap_or(false);

    HostEnvironmentReport {
        os,
        tools,
        docker_daemon_running,
    }
}

#[tauri::command]
pub fn open_in_file_manager(path: String) -> Result<(), String> {
    let target = Path::new(&path);
    if !target.exists() {
        return Err(format!("Path does not exist: {}", path));
    }

    #[cfg(target_os = "macos")]
    {
        Command::new("open")
            .arg(&path)
            .spawn()
            .map_err(|e| e.to_string())?;
    }

    #[cfg(target_os = "linux")]
    {
        Command::new("xdg-open")
            .arg(&path)
            .spawn()
            .map_err(|e| e.to_string())?;
    }

    #[cfg(target_os = "windows")]
    {
        Command::new("explorer.exe")
            .arg(&path)
            .spawn()
            .map_err(|e| e.to_string())?;
    }

    Ok(())
}
