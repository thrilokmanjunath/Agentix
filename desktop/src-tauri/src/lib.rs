use std::collections::VecDeque;
use std::fs;
use std::path::PathBuf;
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::{Arc, Mutex};
use std::time::Duration;
use rand::{distributions::Alphanumeric, Rng};
use serde::{Deserialize, Serialize};
use tauri::{Emitter, Manager, RunEvent, State};
use tauri_plugin_shell::process::{CommandChild, CommandEvent};
use tauri_plugin_shell::ShellExt;

#[derive(Default, Serialize, Deserialize, Clone, Debug)]
pub struct DesktopInfo {
    pub port: u16,
    pub token: String,
    pub data_dir: String,
    pub pid: u32,
    pub is_ready: bool,
    pub status: String,
    pub restart_count: u32,
    pub last_error: Option<String>,
    pub platform: String,
    pub version: String,
}

#[derive(Clone)]
pub struct AppState {
    pub info: Arc<Mutex<DesktopInfo>>,
    pub child: Arc<Mutex<Option<CommandChild>>>,
    pub shutting_down: Arc<AtomicBool>,
    pub logs: Arc<Mutex<VecDeque<String>>>,
}

fn generate_random_hex_or_token(len: usize) -> String {
    rand::thread_rng()
        .sample_iter(&Alphanumeric)
        .take(len)
        .map(char::from)
        .collect()
}

fn resolve_app_data_dir(app: &tauri::AppHandle) -> PathBuf {
    if let Ok(dir) = app.path().app_data_dir() {
        let _ = fs::create_dir_all(&dir);
        return dir;
    }
    #[cfg(target_os = "macos")]
    {
        if let Ok(home) = std::env::var("HOME") {
            let p = PathBuf::from(home).join("Library/Application Support/Agentix");
            let _ = fs::create_dir_all(&p);
            return p;
        }
    }
    #[cfg(target_os = "windows")]
    {
        if let Ok(appdata) = std::env::var("APPDATA") {
            let p = PathBuf::from(appdata).join("Agentix");
            let _ = fs::create_dir_all(&p);
            return p;
        }
    }
    PathBuf::from(".agentix-data")
}

fn ensure_jwt_secret(data_dir: &PathBuf) -> String {
    let config_dir = data_dir.join("config");
    let _ = fs::create_dir_all(&config_dir);
    let secret_path = config_dir.join(".jwt_secret");

    if let Ok(existing) = fs::read_to_string(&secret_path) {
        let trimmed = existing.trim().to_string();
        if trimmed.len() >= 32 {
            return trimmed;
        }
    }

    let fresh = generate_random_hex_or_token(64);
    let _ = fs::write(&secret_path, &fresh);
    #[cfg(unix)]
    {
        use std::os::unix::fs::PermissionsExt;
        let _ = fs::set_permissions(&secret_path, fs::Permissions::from_mode(0o600));
    }
    fresh
}

fn sanitize_log_line(raw: &str) -> String {
    let trimmed = raw.trim();
    if trimmed.contains("TOKEN=") || trimmed.contains("--token") {
        let mut parts: Vec<String> = Vec::new();
        let mut mask_next = false;
        for part in trimmed.split_whitespace() {
            if mask_next {
                parts.push("[REDACTED]".to_string());
                mask_next = false;
            } else if part == "--token" {
                parts.push(part.to_string());
                mask_next = true;
            } else if part.starts_with("TOKEN=") {
                parts.push("TOKEN=[REDACTED]".to_string());
            } else {
                parts.push(part.to_string());
            }
        }
        return parts.join(" ");
    }
    trimmed.to_string()
}

fn push_log(logs: &Arc<Mutex<VecDeque<String>>>, line: String) {
    if line.is_empty() {
        return;
    }
    if let Ok(mut guard) = logs.lock() {
        if guard.len() >= 500 {
            guard.pop_front();
        }
        guard.push_back(line);
    }
}

fn spawn_sidecar(app_handle: &tauri::AppHandle, state: &AppState) -> Result<(), String> {
    let data_dir = resolve_app_data_dir(app_handle);
    let data_dir_str = data_dir.to_string_lossy().to_string();
    let jwt_secret = ensure_jwt_secret(&data_dir);

    let session_token = {
        let mut info = state.info.lock().map_err(|e| e.to_string())?;
        info.is_ready = false;
        info.port = 0;
        info.pid = 0;
        info.status = "starting".to_string();
        info.data_dir = data_dir_str.clone();
        info.token.clone()
    };

    let cmd = app_handle
        .shell()
        .sidecar("agentix-backend")
        .map_err(|e| format!("Sidecar lookup failed: {}", e))?
        .args([
            "--port",
            "0",
            "--token",
            &session_token,
            "--data-dir",
            &data_dir_str,
        ])
        .env("JWT_SECRET_KEY", jwt_secret)
        .env("ENVIRONMENT", "production")
        .env("AGENTIX_DESKTOP_MODE", "true")
        .env("AGENTIX_DATA_DIR", &data_dir_str)
        .env("PYTHONUNBUFFERED", "1");

    let (mut rx, child) = cmd
        .spawn()
        .map_err(|e| format!("Failed to spawn sidecar: {}", e))?;

    if let Ok(mut child_guard) = state.child.lock() {
        *child_guard = Some(child);
    }

    let app_inner = app_handle.clone();
    let state_inner = state.clone();

    tauri::async_runtime::spawn(async move {
        while let Some(event) = rx.recv().await {
            match event {
                CommandEvent::Stdout(bytes) => {
                    let raw_line = String::from_utf8_lossy(&bytes).to_string();
                    let safe_line = sanitize_log_line(&raw_line);
                    println!("[SIDECAR] {}", safe_line);
                    push_log(&state_inner.logs, safe_line.clone());

                    if raw_line.contains("[AGENTIX_BACKEND_READY]") {
                        let mut port = 0u16;
                        let mut parsed_dir = String::new();
                        let mut pid = 0u32;

                        for part in raw_line.split_whitespace() {
                            if let Some(v) = part.strip_prefix("PORT=") {
                                port = v.parse().unwrap_or(0);
                            } else if let Some(v) = part.strip_prefix("DATA_DIR=") {
                                parsed_dir = v.to_string();
                            } else if let Some(v) = part.strip_prefix("PID=") {
                                pid = v.parse().unwrap_or(0);
                            }
                        }

                        if port > 0 {
                            if let Ok(mut lock) = state_inner.info.lock() {
                                lock.port = port;
                                if !parsed_dir.is_empty() {
                                    lock.data_dir = parsed_dir;
                                }
                                lock.pid = pid;
                                lock.is_ready = true;
                                lock.status = "running".to_string();
                                lock.last_error = None;
                            }
                            let _ = app_inner.emit("backend-ready", port);
                            let _ = app_inner.emit("backend-status", "running");
                        }
                    }
                }
                CommandEvent::Stderr(bytes) => {
                    let line = sanitize_log_line(&String::from_utf8_lossy(&bytes));
                    if !line.is_empty() {
                        eprintln!("[SIDECAR STDERR] {}", line);
                        push_log(&state_inner.logs, format!("[ERR] {}", line));
                    }
                }
                CommandEvent::Terminated(payload) => {
                    if let Ok(mut child_guard) = state_inner.child.lock() {
                        *child_guard = None;
                    }
                    let intentional = state_inner.shutting_down.load(Ordering::SeqCst);
                    if intentional {
                        if let Ok(mut lock) = state_inner.info.lock() {
                            lock.is_ready = false;
                            lock.status = "stopped".to_string();
                        }
                        break;
                    }

                    let code_desc = payload
                        .code
                        .map(|c| format!("exit code {}", c))
                        .unwrap_or_else(|| "signal termination".to_string());
                    push_log(&state_inner.logs, format!("[SUPERVISOR] Sidecar exited unexpectedly ({})", code_desc));

                    let next_attempt = {
                        if let Ok(mut lock) = state_inner.info.lock() {
                            lock.is_ready = false;
                            lock.pid = 0;
                            lock.restart_count += 1;
                            lock.last_error = Some(format!("Backend exited unexpectedly ({})", code_desc));
                            lock.status = if lock.restart_count <= 3 {
                                "restarting".to_string()
                            } else {
                                "error".to_string()
                            };
                            lock.restart_count
                        } else {
                            99
                        }
                    };

                    let _ = app_inner.emit("backend-crashed", &code_desc);

                    if next_attempt <= 3 {
                        let _ = app_inner.emit("backend-status", "restarting");
                        tokio::time::sleep(Duration::from_secs(next_attempt as u64)).await;
                        if !state_inner.shutting_down.load(Ordering::SeqCst) {
                            if let Err(err) = spawn_sidecar(&app_inner, &state_inner) {
                                push_log(&state_inner.logs, format!("[SUPERVISOR] Auto-restart failed: {}", err));
                                if let Ok(mut lock) = state_inner.info.lock() {
                                    lock.status = "error".to_string();
                                    lock.last_error = Some(err);
                                }
                                let _ = app_inner.emit("backend-status", "error");
                            }
                        }
                    } else {
                        let _ = app_inner.emit("backend-status", "error");
                    }
                    break;
                }
                _ => {}
            }
        }
    });

    Ok(())
}

#[cfg(unix)]
fn collect_unix_descendants(root_pid: u32) -> Vec<u32> {
    let mut visited = Vec::new();
    let mut queue = vec![root_pid];
    while let Some(parent) = queue.pop() {
        if let Ok(out) = std::process::Command::new("pgrep")
            .args(["-P", &parent.to_string()])
            .output()
        {
            for line in String::from_utf8_lossy(&out.stdout).lines() {
                if let Ok(child_pid) = line.trim().parse::<u32>() {
                    if !visited.contains(&child_pid) {
                        visited.push(child_pid);
                        queue.push(child_pid);
                    }
                }
            }
        }
    }
    visited
}

fn terminate_sidecar_tree(state: &AppState, pid: u32, token: &str) {
    #[cfg(unix)]
    let descendants = if pid > 0 {
        // Snapshot the full descendant tree BEFORE killing the parent bootloader,
        // otherwise children/grandchildren reparent to PID 1 and escape pkill -P.
        collect_unix_descendants(pid)
    } else {
        Vec::new()
    };

    #[cfg(unix)]
    {
        for child_pid in descendants.iter().rev() {
            let _ = std::process::Command::new("kill")
                .args(["-TERM", &child_pid.to_string()])
                .output();
        }
        if pid > 0 {
            let _ = std::process::Command::new("kill")
                .args(["-TERM", &pid.to_string()])
                .output();
        }
        std::thread::sleep(Duration::from_millis(250));
    }

    if let Ok(mut guard) = state.child.lock() {
        if let Some(child) = guard.take() {
            let _ = child.kill();
        }
    }

    #[cfg(target_os = "windows")]
    if pid > 0 {
        let _ = std::process::Command::new("taskkill")
            .args(["/PID", &pid.to_string(), "/T", "/F"])
            .output();
    }

    #[cfg(unix)]
    {
        for child_pid in descendants.iter().rev() {
            let _ = std::process::Command::new("kill")
                .args(["-KILL", &child_pid.to_string()])
                .output();
        }
        if pid > 0 {
            let _ = std::process::Command::new("kill")
                .args(["-KILL", &pid.to_string()])
                .output();
        }
        if !token.is_empty() && token.chars().all(|c| c.is_ascii_alphanumeric()) {
            let pattern = format!("--token {}", token);
            let _ = std::process::Command::new("pkill")
                .args(["-KILL", "-f", &pattern])
                .output();
        }
    }
}

fn shutdown_sidecar_blocking(state: &AppState) {
    if state.shutting_down.swap(true, Ordering::SeqCst) {
        return;
    }

    let (port, token, pid) = {
        if let Ok(info) = state.info.lock() {
            (info.port, info.token.clone(), info.pid)
        } else {
            (0, String::new(), 0)
        }
    };

    if port > 0 && !token.is_empty() {
        let _ = tauri::async_runtime::block_on(async {
            let client = reqwest::Client::builder()
                .timeout(Duration::from_millis(1500))
                .build();
            if let Ok(c) = client {
                let _ = c
                    .post(format!("http://127.0.0.1:{}/api/v1/system/shutdown", port))
                    .header("X-Agentix-Token", token.clone())
                    .send()
                    .await;
            }
        });
        std::thread::sleep(Duration::from_millis(350));
    }

    terminate_sidecar_tree(state, pid, &token);

    if let Ok(mut lock) = state.info.lock() {
        lock.is_ready = false;
        lock.status = "stopped".to_string();
    }
}

#[tauri::command]
fn get_desktop_info(state: State<'_, AppState>) -> Result<DesktopInfo, String> {
    let info = state.info.lock().map_err(|e| e.to_string())?;
    Ok(info.clone())
}

#[tauri::command]
async fn check_backend_health(state: State<'_, AppState>) -> Result<bool, String> {
    let port = {
        let info = state.info.lock().map_err(|e| e.to_string())?;
        info.port
    };
    if port == 0 {
        return Ok(false);
    }
    let client = reqwest::Client::builder()
        .timeout(Duration::from_secs(2))
        .build()
        .map_err(|e| e.to_string())?;
    match client.get(format!("http://127.0.0.1:{}/health", port)).send().await {
        Ok(res) => Ok(res.status().is_success()),
        Err(_) => Ok(false),
    }
}

#[tauri::command]
fn get_sidecar_logs(state: State<'_, AppState>) -> Result<Vec<String>, String> {
    let guard = state.logs.lock().map_err(|e| e.to_string())?;
    Ok(guard.iter().cloned().collect())
}

#[tauri::command]
fn restart_backend(app: tauri::AppHandle, state: State<'_, AppState>) -> Result<DesktopInfo, String> {
    state.shutting_down.store(true, Ordering::SeqCst);
    let (pid, token) = {
        if let Ok(info) = state.info.lock() {
            (info.pid, info.token.clone())
        } else {
            (0, String::new())
        }
    };
    terminate_sidecar_tree(state.inner(), pid, &token);
    std::thread::sleep(Duration::from_millis(250));
    state.shutting_down.store(false, Ordering::SeqCst);
    if let Ok(mut lock) = state.info.lock() {
        lock.restart_count = 0;
        lock.last_error = None;
    }
    spawn_sidecar(&app, state.inner())?;
    let info = state.info.lock().map_err(|e| e.to_string())?;
    Ok(info.clone())
}

#[tauri::command]
fn open_data_folder(state: State<'_, AppState>) -> Result<(), String> {
    let data_dir = {
        let info = state.info.lock().map_err(|e| e.to_string())?;
        info.data_dir.clone()
    };
    if !data_dir.is_empty() {
        let path = PathBuf::from(&data_dir);
        if path.exists() {
            #[cfg(target_os = "macos")]
            {
                let _ = std::process::Command::new("open").arg(&path).spawn();
            }
            #[cfg(target_os = "windows")]
            {
                let _ = std::process::Command::new("explorer").arg(&path).spawn();
            }
            #[cfg(target_os = "linux")]
            {
                let _ = std::process::Command::new("xdg-open").arg(&path).spawn();
            }
        }
    }
    Ok(())
}

#[tauri::command]
async fn trigger_shutdown(state: State<'_, AppState>) -> Result<(), String> {
    let (port, token) = {
        let info = state.info.lock().map_err(|e| e.to_string())?;
        (info.port, info.token.clone())
    };
    if port > 0 && !token.is_empty() {
        let client = reqwest::Client::new();
        let _ = client
            .post(format!("http://127.0.0.1:{}/api/v1/system/shutdown", port))
            .header("X-Agentix-Token", token)
            .timeout(Duration::from_secs(2))
            .send()
            .await;
    }
    Ok(())
}

pub fn run() {
    let initial_info = DesktopInfo {
        port: 0,
        token: generate_random_hex_or_token(48),
        data_dir: String::new(),
        pid: 0,
        is_ready: false,
        status: "starting".to_string(),
        restart_count: 0,
        last_error: None,
        platform: std::env::consts::OS.to_string(),
        version: env!("CARGO_PKG_VERSION").to_string(),
    };

    let app_state = AppState {
        info: Arc::new(Mutex::new(initial_info)),
        child: Arc::new(Mutex::new(None)),
        shutting_down: Arc::new(AtomicBool::new(false)),
        logs: Arc::new(Mutex::new(VecDeque::with_capacity(500))),
    };

    let setup_state = app_state.clone();

    let app = tauri::Builder::default()
        .plugin(tauri_plugin_shell::init())
        .plugin(tauri_plugin_process::init())
        .plugin(tauri_plugin_dialog::init())
        .plugin(tauri_plugin_fs::init())
        .manage(app_state.clone())
        .invoke_handler(tauri::generate_handler![
            get_desktop_info,
            check_backend_health,
            get_sidecar_logs,
            restart_backend,
            open_data_folder,
            trigger_shutdown
        ])
        .setup(move |app| {
            let handle = app.handle().clone();
            if let Err(err) = spawn_sidecar(&handle, &setup_state) {
                eprintln!("[AGENTIX DESKTOP] {}", err);
                push_log(&setup_state.logs, err.clone());
                if let Ok(mut lock) = setup_state.info.lock() {
                    lock.status = "error".to_string();
                    lock.last_error = Some(err);
                }
            }
            Ok(())
        })
        .on_window_event(|window, event| {
            if let tauri::WindowEvent::CloseRequested { .. } = event {
                let state = window.state::<AppState>();
                shutdown_sidecar_blocking(state.inner());
            }
        })
        .build(tauri::generate_context!())
        .expect("error while building Agentix desktop application");

    let exit_state = app_state.clone();
    app.run(move |_app_handle, event| {
        if matches!(event, RunEvent::ExitRequested { .. } | RunEvent::Exit) {
            shutdown_sidecar_blocking(&exit_state);
        }
    });
}
