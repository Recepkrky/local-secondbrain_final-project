mod resident;
pub mod backend;

use std::sync::Arc;
use std::time::Duration;

use serde_json::{json, Value};
use tauri::{Emitter, Manager, RunEvent};

use backend::{Backend, BackendError};

#[cfg(target_os = "macos")]
fn run_native_picker(kind: &str) -> Result<Vec<String>, BackendError> {
    let script = match kind {
        "folder" => {
            r#"set picked to choose folder with prompt "Select folders for Core to watch" with multiple selections allowed
set out to ""
repeat with itemRef in picked
  set out to out & POSIX path of itemRef & linefeed
end repeat
return out"#
        }
        "file" => {
            r#"set picked to choose file with prompt "Select files for Core to watch" with multiple selections allowed
set out to ""
repeat with itemRef in picked
  set out to out & POSIX path of itemRef & linefeed
end repeat
return out"#
        }
        _ => return Err(BackendError::new("invalid_params", "kind must be \"folder\" or \"file\"")),
    };
    let output = std::process::Command::new("osascript")
        .args(["-e", script])
        .output()
        .map_err(|error| BackendError::new("picker_error", format!("could not open macOS picker: {error}")))?;
    if !output.status.success() {
        let stderr = String::from_utf8_lossy(&output.stderr);
        if stderr.contains("-128") || stderr.contains("User canceled") {
            return Ok(Vec::new());
        }
        return Err(BackendError::new("picker_error", stderr.trim().to_string()));
    }
    let stdout = String::from_utf8_lossy(&output.stdout);
    let paths = stdout
        .lines()
        .map(|line| {
            let clean = line.trim_end_matches('\r');
            if clean.len() > 1 {
                clean.trim_end_matches('/').to_string()
            } else {
                clean.to_string()
            }
        })
        .filter(|line| !line.is_empty())
        .collect();
    Ok(paths)
}

#[cfg(target_os = "linux")]
fn run_native_picker(kind: &str) -> Result<Vec<String>, BackendError> {
    let mut args = vec!["--file-selection", "--multiple", "--separator=\n"];
    match kind {
        "folder" => args.push("--directory"),
        "file" => {}
        _ => return Err(BackendError::new("invalid_params", "kind must be \"folder\" or \"file\"")),
    }
    let output = std::process::Command::new("zenity")
        .args(args)
        .output()
        .map_err(|error| BackendError::new("picker_error", format!("could not open file picker (zenity): {error}")))?;
    if !output.status.success() {
        if output.status.code() == Some(1) {
            return Ok(Vec::new());
        }
        let stderr = String::from_utf8_lossy(&output.stderr);
        return Err(BackendError::new("picker_error", stderr.trim().to_string()));
    }
    Ok(String::from_utf8_lossy(&output.stdout)
        .lines()
        .map(|line| line.trim_end_matches('\r').to_string())
        .filter(|line| !line.is_empty())
        .collect())
}

#[cfg(target_os = "windows")]
fn run_native_picker(kind: &str) -> Result<Vec<String>, BackendError> {
    let script = match kind {
        "folder" => {
            "Add-Type -AssemblyName System.Windows.Forms; \
             $d = New-Object System.Windows.Forms.FolderBrowserDialog; \
             if ($d.ShowDialog() -eq 'OK') { [Console]::Out.WriteLine($d.SelectedPath) }"
        }
        "file" => {
            "Add-Type -AssemblyName System.Windows.Forms; \
             $d = New-Object System.Windows.Forms.OpenFileDialog; \
             $d.Multiselect = $true; \
             if ($d.ShowDialog() -eq 'OK') { $d.FileNames | ForEach-Object { [Console]::Out.WriteLine($_) } }"
        }
        _ => return Err(BackendError::new("invalid_params", "kind must be \"folder\" or \"file\"")),
    };
    let output = std::process::Command::new("powershell")
        .args(["-NoProfile", "-STA", "-Command", script])
        .output()
        .map_err(|error| BackendError::new("picker_error", format!("could not open file picker: {error}")))?;
    if !output.status.success() {
        let stderr = String::from_utf8_lossy(&output.stderr);
        return Err(BackendError::new("picker_error", stderr.trim().to_string()));
    }
    Ok(String::from_utf8_lossy(&output.stdout)
        .lines()
        .map(|line| line.trim_end_matches('\r').to_string())
        .filter(|line| !line.is_empty())
        .collect())
}

#[cfg(not(any(target_os = "macos", target_os = "linux", target_os = "windows")))]
fn run_native_picker(_kind: &str) -> Result<Vec<String>, BackendError> {
    Err(BackendError::new("unavailable", "native file picker is not supported on this platform"))
}

/// Opens a native OS folder or file picker (multi-select) off the UI thread.
#[tauri::command]
async fn pick_paths(kind: String) -> Result<Vec<String>, BackendError> {
    tauri::async_runtime::spawn_blocking(move || run_native_picker(&kind))
        .await
        .map_err(|error| BackendError::new("internal_error", error.to_string()))?
}

// The first search may load BGE; keep blocking work off the UI thread.
const REQUEST_TIMEOUT: Duration = Duration::from_secs(120);
// Time for the backend to finish accepted requests and save the open focus span and
// pending file results when the app exits.
const SHUTDOWN_GRACE: Duration = Duration::from_secs(10);

/// The running backend, or why it could not be started.
struct BackendState(Result<Arc<Backend>, String>);

/// Sends one request to the Python backend, e.g. `invoke("backend_request", {method: "search",
/// params: {query: "docker"}})`, and returns its `result`; errors are `{code, message}`.
#[tauri::command]
async fn backend_request(
    state: tauri::State<'_, BackendState>,
    method: String,
    params: Option<Value>,
) -> Result<Value, BackendError> {
    let backend = state.0.clone().map_err(|message| BackendError::new("backend_unavailable", message))?;
    // Reasoning and manual review can span multiple generations on CPU.
    let timeout = match method.as_str() {
        "contexts.refresh" | "insights.refresh" | "ask" | "tools.run" => Duration::from_secs(1800),
        _ => REQUEST_TIMEOUT,
    };
    tauri::async_runtime::spawn_blocking(move || backend.request(&method, params.unwrap_or(json!({})), timeout))
        .await
        .map_err(|error| BackendError::new("internal_error", error.to_string()))?
}

#[cfg_attr(mobile, tauri::mobile_entry_point)]
pub fn run() {
    tauri::Builder::default()
        .plugin(tauri_plugin_opener::init())
        .on_window_event(|window, event| {
            if let tauri::WindowEvent::CloseRequested { api, .. } = event {
                if window.hide().is_ok() { api.prevent_close(); }
            }
        })
        .setup(|app| {
            resident::setup(app.handle())?;
            // Backend events reach the UI as one Tauri event, "backend-event", carrying the
            // whole message ({event, data}); Tauri event names cannot contain dots.
            let handle = app.handle().clone();
            let backend = Backend::spawn(backend::server_command(), move |message| {
                let _ = handle.emit("backend-event", message);
            })
            .map(Arc::new)
            .map_err(|error| format!("could not start the Python backend: {error}"));
            if let Err(error) = &backend {
                eprintln!("{error}");
            }
            app.manage(BackendState(backend));
            Ok(())
        })
        .invoke_handler(tauri::generate_handler![backend_request, pick_paths])
        .build(tauri::generate_context!())
        .expect("error while building tauri application")
        .run(|app, event| {
            // A click on the Dock icon brings back the window hidden by its close button.
            #[cfg(target_os = "macos")]
            if let RunEvent::Reopen { .. } = event {
                resident::show(app);
            }
            if let RunEvent::Exit = event {
                if let Ok(backend) = &app.state::<BackendState>().0 {
                    backend.shutdown(SHUTDOWN_GRACE);
                }
            }
        });
}
