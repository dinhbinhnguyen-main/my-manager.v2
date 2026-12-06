use serde::Serialize;
use std::fs;
use std::path::{Path, PathBuf};
use std::process::Command;

#[cfg(target_os = "windows")]
use std::os::windows::process::CommandExt;

#[cfg(target_os = "windows")]
const CREATE_NO_WINDOW: u32 = 0x08000000;

#[cfg(target_os = "macos")]
pub fn resolve_macos_lima_env() -> (Option<String>, Option<String>) {
    let mut lima_home = std::env::var("LIMA_HOME")
        .ok()
        .filter(|s| !s.trim().is_empty() && Path::new(s).exists());

    if lima_home.is_none() {
        let mut candidates: Vec<PathBuf> = Vec::new();
        if let Ok(entries) = fs::read_dir("/Volumes") {
            for entry in entries.flatten() {
                candidates.push(entry.path().join("lima-redroid"));
            }
        }
        if let Ok(home) = std::env::var("HOME") {
            let h = PathBuf::from(home);
            candidates.push(h.join(".lima"));
            candidates.push(h.join("lima-redroid"));
        }
        for cand in candidates {
            if cand.join("redroid").is_dir() {
                lima_home = Some(cand.to_string_lossy().to_string());
                break;
            }
        }
    }

    let mut docker_host = std::env::var("DOCKER_HOST")
        .ok()
        .filter(|s| !s.trim().is_empty());

    if docker_host.is_none() && !Path::new("/var/run/docker.sock").exists() {
        if let Some(ref lh) = lima_home {
            let sock = PathBuf::from(lh).join("redroid").join("sock").join("docker.sock");
            docker_host = Some(format!("unix://{}", sock.to_string_lossy()));
        } else if let Ok(home) = std::env::var("HOME") {
            let dd_sock = PathBuf::from(home).join(".docker/run/docker.sock");
            if dd_sock.exists() {
                docker_host = Some(format!("unix://{}", dd_sock.to_string_lossy()));
            }
        }
    }

    (lima_home, docker_host)
}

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

pub fn apply_macos_path(cmd: &mut Command) {
    #[cfg(target_os = "macos")]
    {
        let current_path = std::env::var("PATH").unwrap_or_default();
        let extra = "/opt/homebrew/bin:/opt/homebrew/sbin:/usr/local/bin:/Applications/Docker.app/Contents/Resources/bin";
        let merged = if current_path.is_empty() {
            extra.to_string()
        } else {
            format!("{}:{}", extra, current_path)
        };
        cmd.env("PATH", merged);

        let (lima_home, docker_host) = resolve_macos_lima_env();
        if let Some(lh) = lima_home {
            cmd.env("LIMA_HOME", lh);
        }
        if let Some(dh) = docker_host {
            cmd.env("DOCKER_HOST", dh);
        }
    }
    #[cfg(not(target_os = "macos"))]
    let _ = cmd;
}

fn run_version_cmd(bin: &str, args: &[&str]) -> ToolCheckResult {
    let mut cmd = Command::new(bin);
    cmd.args(args);
    apply_macos_path(&mut cmd);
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
    apply_macos_path(&mut docker_info);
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
