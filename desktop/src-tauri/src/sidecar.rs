use serde::{Deserialize, Serialize};
use std::env;
use std::fs;
use std::io::{Read, Write};
use std::net::{SocketAddr, TcpListener, TcpStream};
use std::path::{Path, PathBuf};
use std::process::{Child, Command, Stdio};
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::{Arc, Mutex};
use std::thread;
use std::time::Duration;
use tauri::{AppHandle, Emitter, Manager};

#[cfg(unix)]
use std::os::unix::process::CommandExt;

#[cfg(target_os = "windows")]
use std::os::windows::process::CommandExt;

#[cfg(target_os = "windows")]
const CREATE_NO_WINDOW: u32 = 0x08000000;

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct SidecarConfig {
    pub host: String,
    pub port: u16,
    pub base_url: String,
    pub python_path: Option<String>,
    pub base_dir: String,
    pub status: String, // "starting" | "online" | "reconnecting" | "python_missing" | "error"
    pub error: Option<String>,
}

#[derive(Debug, Clone, Serialize, Deserialize, Default)]
struct LocalSidecarPrefs {
    python_path: Option<String>,
    preferred_port: Option<u16>,
}

pub struct SidecarState {
    pub inner: Arc<Mutex<SidecarInner>>,
    pub shutting_down: Arc<AtomicBool>,
}

pub struct SidecarInner {
    pub child: Option<Child>,
    pub config: SidecarConfig,
}

impl SidecarState {
    pub fn new(app: &AppHandle) -> Self {
        let base_dir = resolve_base_dir();
        let prefs = load_local_prefs(app);
        let python_path = find_conda_python(prefs.python_path.as_deref());
        let port = find_free_port(prefs.preferred_port.unwrap_or(8765));

        let status = if python_path.is_some() {
            "starting".to_string()
        } else {
            "python_missing".to_string()
        };

        let config = SidecarConfig {
            host: "127.0.0.1".to_string(),
            port,
            base_url: format!("http://127.0.0.1:{}", port),
            python_path,
            base_dir: base_dir.to_string_lossy().to_string(),
            status,
            error: None,
        };

        Self {
            inner: Arc::new(Mutex::new(SidecarInner {
                child: None,
                config,
            })),
            shutting_down: Arc::new(AtomicBool::new(false)),
        }
    }

    pub fn start_and_watch(&self, app: AppHandle) {
        #[cfg(target_os = "macos")]
        thread::spawn(|| {
            ensure_macos_lima_running();
        });

        self.spawn_sidecar(&app);

        let inner_ref = Arc::clone(&self.inner);
        let shut_ref = Arc::clone(&self.shutting_down);
        let app_handle = app.clone();

        thread::spawn(move || {
            let mut consecutive_failures: u32 = 0;
            loop {
                if shut_ref.load(Ordering::SeqCst) {
                    break;
                }
                thread::sleep(Duration::from_millis(3000));
                if shut_ref.load(Ordering::SeqCst) {
                    break;
                }

                let (port, exited, has_python, base_dir) = {
                    let mut guard = inner_ref.lock().unwrap();
                    let exited = match guard.child.as_mut() {
                        Some(ch) => match ch.try_wait() {
                            Ok(Some(_status)) => true,
                            Ok(None) => false,
                            Err(_) => true,
                        },
                        None => true,
                    };
                    (
                        guard.config.port,
                        exited,
                        guard.config.python_path.is_some(),
                        guard.config.base_dir.clone(),
                    )
                };

                if !has_python {
                    continue;
                }

                if exited {
                    consecutive_failures = consecutive_failures.saturating_add(1);
                    let last_err = read_last_log_line(&base_dir);
                    {
                        let mut guard = inner_ref.lock().unwrap();
                        guard.child = None;
                        guard.config.status = "reconnecting".to_string();
                        if let Some(line) = last_err {
                            guard.config.error = Some(line);
                        }
                    }
                    emit_status(&app_handle, &inner_ref);

                    // Exponential backoff (1.5s -> 3s -> 6s -> 12s -> 15s cap) to avoid crash loops
                    let backoff_ms =
                        (1500u64.saturating_mul(1u64 << consecutive_failures.saturating_sub(1).min(4)))
                            .min(15000);
                    let steps = (backoff_ms / 300).max(1);
                    for _ in 0..steps {
                        if shut_ref.load(Ordering::SeqCst) {
                            return;
                        }
                        thread::sleep(Duration::from_millis(300));
                    }
                    if !shut_ref.load(Ordering::SeqCst) {
                        spawn_into_inner(&inner_ref);
                        emit_status(&app_handle, &inner_ref);
                    }
                    continue;
                }

                let healthy = check_http_health("127.0.0.1", port);
                if healthy {
                    consecutive_failures = 0;
                }
                let changed = {
                    let mut guard = inner_ref.lock().unwrap();
                    let next = if healthy { "online" } else { "reconnecting" };
                    if guard.config.status != next {
                        guard.config.status = next.to_string();
                        if healthy {
                            guard.config.error = None;
                        }
                        true
                    } else {
                        false
                    }
                };
                if changed {
                    emit_status(&app_handle, &inner_ref);
                }
            }
        });
    }

    pub fn spawn_sidecar(&self, app: &AppHandle) {
        spawn_into_inner(&self.inner);
        emit_status(app, &self.inner);
    }

    pub fn stop_sidecar(&self) {
        let (port, child_opt) = {
            let mut guard = self.inner.lock().unwrap();
            let port = guard.config.port;
            let ch = guard.child.take();
            (port, ch)
        };

        // Try graceful HTTP shutdown first
        let _ = send_http_post("127.0.0.1", port, "/api/system/shutdown");

        if let Some(mut child) = child_opt {
            let pid = child.id();
            for _ in 0..15 {
                if let Ok(Some(_)) = child.try_wait() {
                    return;
                }
                thread::sleep(Duration::from_millis(200));
            }
            #[cfg(target_os = "windows")]
            {
                let _ = child.kill();
                let _ = Command::new("taskkill")
                    .args(["/PID", &pid.to_string(), "/T", "/F"])
                    .creation_flags(CREATE_NO_WINDOW)
                    .output();
            }
            #[cfg(unix)]
            {
                // Kill the sidecar process group to avoid orphaned uvicorn workers
                let pgid = format!("-{}", pid);
                let _ = Command::new("kill").args(["-TERM", &pgid]).output();
                let _ = child.kill();
            }
            let _ = child.wait();
        }
    }

    pub fn shutdown(&self) {
        if self.shutting_down.swap(true, Ordering::SeqCst) {
            return;
        }
        self.stop_sidecar();
        #[cfg(target_os = "macos")]
        stop_macos_lima_vm();
    }
}

#[cfg(target_os = "macos")]
fn ensure_macos_lima_running() {
    let (lima_home, _) = crate::host_tools::resolve_macos_lima_env();
    let Some(lh) = lima_home else {
        return;
    };
    let sock = PathBuf::from(&lh).join("redroid").join("sock").join("docker.sock");
    if sock.exists() {
        // Check if limactl reports Running; if socket exists and VM is running, skip start
        let mut chk = Command::new("limactl");
        chk.args(["list", "--format", "{{.Name}} {{.Status}}"]);
        crate::host_tools::apply_macos_path(&mut chk);
        if let Ok(out) = chk.output() {
            let txt = String::from_utf8_lossy(&out.stdout);
            if txt.lines().any(|l| l.trim() == "redroid Running") {
                return;
            }
        }
    }
    let mut start_cmd = Command::new("limactl");
    start_cmd.args(["start", "redroid"]);
    crate::host_tools::apply_macos_path(&mut start_cmd);
    let _ = start_cmd.output();
}

#[cfg(target_os = "macos")]
fn stop_macos_lima_vm() {
    let (lima_home, _) = crate::host_tools::resolve_macos_lima_env();
    if lima_home.is_none() {
        return;
    }
    let mut stop_cmd = Command::new("limactl");
    stop_cmd.args(["stop", "redroid"]);
    crate::host_tools::apply_macos_path(&mut stop_cmd);
    let _ = stop_cmd.output();
}

fn spawn_into_inner(inner: &Arc<Mutex<SidecarInner>>) {
    let mut guard = inner.lock().unwrap();
    if guard.child.is_some() {
        return;
    }

    let python = match &guard.config.python_path {
        Some(p) => p.clone(),
        None => {
            guard.config.status = "python_missing".to_string();
            return;
        }
    };

    // Pick a free port if current port is occupied by a stale process
    let port = find_free_port(guard.config.port);
    guard.config.port = port;
    guard.config.base_url = format!("http://127.0.0.1:{}", port);

    let (stdout_stdio, stderr_stdio) = open_sidecar_log_stdio(&guard.config.base_dir);

    let mut cmd = Command::new(&python);
    cmd.args([
        "-m",
        "uvicorn",
        "src.api.server:app",
        "--host",
        "127.0.0.1",
        "--port",
        &port.to_string(),
    ])
    .current_dir(&guard.config.base_dir)
    // Clear AppImage-injected Python env vars (PYTHONHOME/PYTHONPATH pointing to /tmp/.mount_*)
    .env_remove("PYTHONHOME")
    .env_remove("PYTHONPATH")
    .env("PYTHONUNBUFFERED", "1")
    .env("PYTHONIOENCODING", "utf-8")
    .stdout(stdout_stdio)
    .stderr(stderr_stdio);

    #[cfg(unix)]
    {
        cmd.process_group(0);
    }

    #[cfg(target_os = "macos")]
    {
        crate::host_tools::apply_macos_path(&mut cmd);
    }

    #[cfg(target_os = "windows")]
    {
        cmd.creation_flags(CREATE_NO_WINDOW);
    }

    match cmd.spawn() {
        Ok(child) => {
            guard.child = Some(child);
            guard.config.status = "starting".to_string();
            guard.config.error = None;
        }
        Err(e) => {
            guard.config.status = "error".to_string();
            guard.config.error = Some(format!("Failed to spawn Python sidecar: {}", e));
        }
    }
}

fn emit_status(app: &AppHandle, inner: &Arc<Mutex<SidecarInner>>) {
    let cfg = { inner.lock().unwrap().config.clone() };
    let _ = app.emit("sidecar-status", cfg);
}

pub fn resolve_base_dir() -> PathBuf {
    if let Ok(env_dir) = env::var("MY_MANAGER_BASE_DIR") {
        let p = PathBuf::from(env_dir);
        if p.join("main-cli.py").exists() {
            return p;
        }
    }

    let mut candidates: Vec<PathBuf> = Vec::new();
    // AppImage mounts SquashFS to /tmp/.mount_*, so current_exe() points to /tmp.
    // Check APPIMAGE (actual .AppImage path) and OWD (original working dir) first.
    if let Ok(appimage_path) = env::var("APPIMAGE") {
        let mut cur = PathBuf::from(appimage_path).parent().map(|p| p.to_path_buf());
        for _ in 0..4 {
            if let Some(dir) = cur {
                candidates.push(dir.clone());
                cur = dir.parent().map(|p| p.to_path_buf());
            }
        }
    }
    if let Ok(owd) = env::var("OWD") {
        candidates.push(PathBuf::from(owd));
    }
    if let Ok(cwd) = env::current_dir() {
        candidates.push(cwd.clone());
        if let Some(parent) = cwd.parent() {
            candidates.push(parent.to_path_buf());
        }
    }
    if let Ok(exe) = env::current_exe() {
        let mut cur = exe.parent().map(|p| p.to_path_buf());
        for _ in 0..6 {
            if let Some(dir) = cur {
                candidates.push(dir.clone());
                cur = dir.parent().map(|p| p.to_path_buf());
            }
        }
    }
    if let Ok(home) = env::var("HOME") {
        let h = PathBuf::from(home);
        candidates.push(h.join("Devs").join("my-manager.v2"));
        candidates.push(h.join("Dev").join("my-manager.v2"));
    }

    for cand in candidates {
        if cand.join("main-cli.py").exists() && cand.join("src").join("api").exists() {
            return cand;
        }
    }

    env::current_dir().unwrap_or_else(|_| PathBuf::from("."))
}

pub fn find_conda_python(saved_path: Option<&str>) -> Option<String> {
    if let Some(p) = saved_path {
        if Path::new(p).exists() {
            return Some(p.to_string());
        }
    }
    if let Ok(env_py) = env::var("MY_MANAGER_PYTHON") {
        if Path::new(&env_py).exists() {
            return Some(env_py);
        }
    }

    let is_windows = cfg!(target_os = "windows");
    let py_rel = if is_windows {
        "python.exe"
    } else {
        "bin/python"
    };

    if let Ok(prefix) = env::var("CONDA_PREFIX") {
        let cand = PathBuf::from(&prefix).join(py_rel);
        if cand.exists() {
            return Some(cand.to_string_lossy().to_string());
        }
    }

    let mut candidates: Vec<PathBuf> = Vec::new();

    #[cfg(target_os = "macos")]
    {
        if let Ok(home) = env::var("HOME") {
            let h = PathBuf::from(home);
            candidates.push(h.join("miniconda3/envs/my-manager.v2/bin/python"));
            candidates.push(h.join("anaconda3/envs/my-manager.v2/bin/python"));
            candidates.push(h.join("miniforge3/envs/my-manager.v2/bin/python"));
        }
        candidates.push(PathBuf::from(
            "/opt/homebrew/Caskroom/miniconda/base/envs/my-manager.v2/bin/python",
        ));
        if let Ok(entries) = fs::read_dir("/Volumes") {
            for entry in entries.flatten() {
                candidates.push(entry.path().join("miniconda3/envs/my-manager.v2/bin/python"));
                candidates.push(entry.path().join("anaconda3/envs/my-manager.v2/bin/python"));
            }
        }
    }

    #[cfg(target_os = "linux")]
    {
        if let Ok(home) = env::var("HOME") {
            let h = PathBuf::from(home);
            candidates.push(h.join("miniconda3/envs/my-manager.v2/bin/python"));
            candidates.push(h.join("anaconda3/envs/my-manager.v2/bin/python"));
            candidates.push(h.join("miniforge3/envs/my-manager.v2/bin/python"));
        }
        candidates.push(PathBuf::from("/opt/conda/envs/my-manager.v2/bin/python"));
    }

    #[cfg(target_os = "windows")]
    {
        if let Ok(profile) = env::var("USERPROFILE") {
            let p = PathBuf::from(profile);
            candidates.push(p.join(r"miniconda3\envs\my-manager.v2\python.exe"));
            candidates.push(p.join(r"anaconda3\envs\my-manager.v2\python.exe"));
        }
        if let Ok(local) = env::var("LOCALAPPDATA") {
            candidates.push(PathBuf::from(local).join(r"miniconda3\envs\my-manager.v2\python.exe"));
        }
        candidates.push(PathBuf::from(r"C:\ProgramData\miniconda3\envs\my-manager.v2\python.exe"));
        for drive in ["D", "E", "F"] {
            candidates.push(PathBuf::from(format!(
                r"{}:\miniconda3\envs\my-manager.v2\python.exe",
                drive
            )));
        }
    }

    for cand in candidates {
        if cand.exists() {
            return Some(cand.to_string_lossy().to_string());
        }
    }

    // Fallback: `conda info --json`
    let mut conda_cmd = Command::new("conda");
    conda_cmd.args(["info", "--json"]);
    #[cfg(target_os = "windows")]
    conda_cmd.creation_flags(CREATE_NO_WINDOW);

    if let Ok(out) = conda_cmd.output() {
        if out.status.success() {
            if let Ok(json_val) = serde_json::from_slice::<serde_json::Value>(&out.stdout) {
                if let Some(envs) = json_val.get("envs").and_then(|v| v.as_array()) {
                    for e in envs {
                        if let Some(s) = e.as_str() {
                            if s.ends_with("my-manager.v2") {
                                let cand = PathBuf::from(s).join(py_rel);
                                if cand.exists() {
                                    return Some(cand.to_string_lossy().to_string());
                                }
                            }
                        }
                    }
                }
            }
        }
    }

    None
}

fn find_free_port(preferred: u16) -> u16 {
    if TcpListener::bind(("127.0.0.1", preferred)).is_ok() {
        return preferred;
    }
    if let Ok(listener) = TcpListener::bind(("127.0.0.1", 0)) {
        if let Ok(addr) = listener.local_addr() {
            return addr.port();
        }
    }
    preferred
}

fn sidecar_log_path(base_dir: &str) -> PathBuf {
    Path::new(base_dir).join("logs").join("sidecar.log")
}

fn open_sidecar_log_stdio(base_dir: &str) -> (Stdio, Stdio) {
    let log_path = sidecar_log_path(base_dir);
    if let Some(parent) = log_path.parent() {
        let _ = fs::create_dir_all(parent);
    }
    if let Ok(file) = fs::OpenOptions::new().create(true).append(true).open(&log_path) {
        if let Ok(err_file) = file.try_clone() {
            return (Stdio::from(file), Stdio::from(err_file));
        }
    }
    (Stdio::null(), Stdio::null())
}

fn read_last_log_line(base_dir: &str) -> Option<String> {
    let raw = fs::read_to_string(sidecar_log_path(base_dir)).ok()?;
    raw.lines()
        .rev()
        .map(str::trim)
        .find(|line| !line.is_empty())
        .map(|s| s.chars().take(240).collect())
}

fn check_http_health(host: &str, port: u16) -> bool {
    let addr: SocketAddr = match format!("{}:{}", host, port).parse() {
        Ok(a) => a,
        Err(_) => return false,
    };
    let mut stream = match TcpStream::connect_timeout(&addr, Duration::from_millis(500)) {
        Ok(s) => s,
        Err(_) => return false,
    };
    let _ = stream.set_read_timeout(Some(Duration::from_millis(700)));
    let req = format!(
        "GET /api/ping HTTP/1.1\r\nHost: {}:{}\r\nConnection: close\r\n\r\n",
        host, port
    );
    if stream.write_all(req.as_bytes()).is_err() {
        return false;
    }
    let mut buf = [0u8; 256];
    match stream.read(&mut buf) {
        Ok(n) if n > 0 => {
            let head = String::from_utf8_lossy(&buf[..n]);
            head.contains("200 OK")
        }
        _ => false,
    }
}

fn send_http_post(host: &str, port: u16, path: &str) -> bool {
    let addr: SocketAddr = match format!("{}:{}", host, port).parse() {
        Ok(a) => a,
        Err(_) => return false,
    };
    let mut stream = match TcpStream::connect_timeout(&addr, Duration::from_millis(400)) {
        Ok(s) => s,
        Err(_) => return false,
    };
    let req = format!(
        "POST {} HTTP/1.1\r\nHost: {}:{}\r\nContent-Length: 0\r\nConnection: close\r\n\r\n",
        path, host, port
    );
    stream.write_all(req.as_bytes()).is_ok()
}

fn prefs_file_path(app: &AppHandle) -> Option<PathBuf> {
    app.path()
        .app_config_dir()
        .ok()
        .map(|d| d.join("sidecar_prefs.json"))
}

fn load_local_prefs(app: &AppHandle) -> LocalSidecarPrefs {
    let Some(path) = prefs_file_path(app) else {
        return LocalSidecarPrefs::default();
    };
    if let Ok(raw) = fs::read_to_string(path) {
        if let Ok(parsed) = serde_json::from_str::<LocalSidecarPrefs>(&raw) {
            return parsed;
        }
    }
    LocalSidecarPrefs::default()
}

fn save_local_prefs(app: &AppHandle, prefs: &LocalSidecarPrefs) {
    if let Some(path) = prefs_file_path(app) {
        if let Some(parent) = path.parent() {
            let _ = fs::create_dir_all(parent);
        }
        if let Ok(raw) = serde_json::to_string_pretty(prefs) {
            let _ = fs::write(path, raw);
        }
    }
}

#[tauri::command]
pub fn get_sidecar_config(state: tauri::State<'_, SidecarState>) -> SidecarConfig {
    state.inner.lock().unwrap().config.clone()
}

#[tauri::command]
pub fn set_python_path(
    app: AppHandle,
    state: tauri::State<'_, SidecarState>,
    path: String,
) -> Result<SidecarConfig, String> {
    if !Path::new(&path).exists() {
        return Err(format!("Python binary not found at: {}", path));
    }
    let mut prefs = load_local_prefs(&app);
    prefs.python_path = Some(path.clone());
    save_local_prefs(&app, &prefs);

    state.stop_sidecar();
    {
        let mut guard = state.inner.lock().unwrap();
        guard.config.python_path = Some(path);
        guard.config.status = "starting".to_string();
        guard.config.error = None;
    }
    state.spawn_sidecar(&app);
    Ok(state.inner.lock().unwrap().config.clone())
}

#[tauri::command]
pub fn restart_sidecar(app: AppHandle, state: tauri::State<'_, SidecarState>) -> SidecarConfig {
    state.stop_sidecar();
    state.spawn_sidecar(&app);
    state.inner.lock().unwrap().config.clone()
}
