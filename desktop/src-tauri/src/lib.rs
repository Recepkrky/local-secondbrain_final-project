pub mod backend;

use std::sync::Arc;
use std::time::Duration;

use serde_json::{json, Value};
use tauri::{Emitter, Manager, RunEvent};

use backend::{Backend, BackendError};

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
    tauri::async_runtime::spawn_blocking(move || backend.request(&method, params.unwrap_or(json!({})), REQUEST_TIMEOUT))
        .await
        .map_err(|error| BackendError::new("internal_error", error.to_string()))?
}

#[cfg_attr(mobile, tauri::mobile_entry_point)]
pub fn run() {
    tauri::Builder::default()
        .plugin(tauri_plugin_opener::init())
        .setup(|app| {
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
        .invoke_handler(tauri::generate_handler![backend_request])
        .build(tauri::generate_context!())
        .expect("error while building tauri application")
        .run(|app, event| {
            if let RunEvent::Exit = event {
                if let Ok(backend) = &app.state::<BackendState>().0 {
                    backend.shutdown(SHUTDOWN_GRACE);
                }
            }
        });
}
