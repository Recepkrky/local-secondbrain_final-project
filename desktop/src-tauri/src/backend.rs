//! The Python backend (backend/server) as a child process, spoken to with JSON lines
//! over its stdin and stdout. The protocol is in backend/server/README.md.

use std::collections::HashMap;
use std::ffi::OsString;
use std::io::{BufRead, BufReader, Write};
use std::path::{Path, PathBuf};
use std::process::{Child, ChildStdin, Command, Stdio};
use std::sync::atomic::{AtomicU64, Ordering};
use std::sync::mpsc::{self, RecvTimeoutError, Sender};
use std::sync::{Arc, Mutex, MutexGuard};
use std::thread;
use std::time::{Duration, Instant};

use serde::Serialize;
use serde_json::{json, Value};

/// The `error` of a response, or a failure on this side (`timeout`, `backend_exited`).
#[derive(Debug, Clone, PartialEq, Serialize)]
pub struct BackendError {
    pub code: String,
    pub message: String,
}

impl BackendError {
    pub fn new(code: &str, message: impl Into<String>) -> Self {
        BackendError { code: code.into(), message: message.into() }
    }

    fn exited() -> Self {
        BackendError::new("backend_exited", "the Python backend is not running")
    }

    fn from_json(error: &Value) -> Self {
        let text = |key: &str| error.get(key).and_then(Value::as_str).unwrap_or("").to_string();
        BackendError { code: text("code"), message: text("message") }
    }
}

type Reply = Result<Value, BackendError>;

#[derive(Default)]
struct Pending {
    senders: HashMap<u64, Sender<Reply>>,
    closed: bool, // the backend's stdout ended: nothing will be answered any more
}

pub struct Backend {
    stdin: Mutex<Option<ChildStdin>>,
    child: Mutex<Child>,
    pending: Arc<Mutex<Pending>>,
    next_id: AtomicU64,
}

fn lock<T>(mutex: &Mutex<T>) -> MutexGuard<'_, T> {
    mutex.lock().unwrap_or_else(|poisoned| poisoned.into_inner())
}

impl Backend {
    /// Starts the process; `on_event` gets every event message (`{"event": ..., "data": ...}`),
    /// and finally `{"event": "backend.exited"}` when the process ends.
    pub fn spawn(mut command: Command, on_event: impl Fn(Value) + Send + 'static) -> std::io::Result<Backend> {
        // stderr (the backend's log) goes to this app's own stderr.
        let mut child = command.stdin(Stdio::piped()).stdout(Stdio::piped()).stderr(Stdio::inherit()).spawn()?;
        let stdin = child.stdin.take();
        let stdout = child.stdout.take().expect("stdout is piped");
        let pending: Arc<Mutex<Pending>> = Arc::default();
        let waiting = Arc::clone(&pending);

        thread::Builder::new().name("backend-stdout".into()).spawn(move || {
            for line in BufReader::new(stdout).lines() {
                let Ok(line) = line else { break };
                let message: Value = match serde_json::from_str(&line) {
                    Ok(message) => message,
                    Err(_) => {
                        eprintln!("backend: not a protocol message: {line}");
                        continue;
                    }
                };
                if message.get("event").is_some() {
                    on_event(message);
                } else if let Some(id) = message.get("id").and_then(Value::as_u64) {
                    let reply = match message.get("error") {
                        Some(error) => Err(BackendError::from_json(error)),
                        None => Ok(message.get("result").cloned().unwrap_or(Value::Null)),
                    };
                    if let Some(sender) = lock(&waiting).senders.remove(&id) {
                        let _ = sender.send(reply);
                    }
                } else {
                    eprintln!("backend: unmatched message: {line}");
                }
            }
            let mut pending = lock(&waiting);
            pending.closed = true;
            for (_, sender) in pending.senders.drain() {
                let _ = sender.send(Err(BackendError::exited()));
            }
            drop(pending);
            on_event(json!({"event": "backend.exited", "data": {}}));
        })?;

        Ok(Backend { stdin: Mutex::new(stdin), child: Mutex::new(child), pending, next_id: AtomicU64::new(1) })
    }

    /// Sends one request and waits for its response. Blocks: call it off the UI thread.
    pub fn request(&self, method: &str, params: Value, timeout: Duration) -> Reply {
        let id = self.next_id.fetch_add(1, Ordering::Relaxed);
        let (sender, receiver) = mpsc::channel();
        {
            let mut pending = lock(&self.pending);
            if pending.closed {
                return Err(BackendError::exited());
            }
            pending.senders.insert(id, sender);
        }
        if let Err(error) = self.write(&json!({"id": id, "method": method, "params": params})) {
            lock(&self.pending).senders.remove(&id);
            return Err(error);
        }
        match receiver.recv_timeout(timeout) {
            Ok(reply) => reply,
            Err(RecvTimeoutError::Timeout) => {
                lock(&self.pending).senders.remove(&id);
                Err(BackendError::new("timeout", format!("no answer to {method} in {} s", timeout.as_secs())))
            }
            Err(RecvTimeoutError::Disconnected) => Err(BackendError::exited()),
        }
    }

    fn write(&self, message: &Value) -> Result<(), BackendError> {
        let mut stdin = lock(&self.stdin);
        let pipe = stdin.as_mut().ok_or_else(BackendError::exited)?;
        let line = format!("{message}\n");
        pipe.write_all(line.as_bytes()).and_then(|()| pipe.flush()).map_err(|_| BackendError::exited())
    }

    /// Closes the backend's stdin, which makes it finish accepted work, save its state and
    /// exit; kills it if it is still running after `grace`.
    pub fn shutdown(&self, grace: Duration) {
        lock(&self.stdin).take();
        let mut child = lock(&self.child);
        let deadline = Instant::now() + grace;
        while Instant::now() < deadline {
            match child.try_wait() {
                Ok(Some(_)) => return,
                Ok(None) => thread::sleep(Duration::from_millis(50)),
                Err(_) => break,
            }
        }
        eprintln!("backend: still running after {} s, killing it", grace.as_secs());
        let _ = child.kill();
        let _ = child.wait();
    }
}

/// The repository root: SECOND_BRAIN_ROOT, or two folders above desktop/src-tauri.
pub fn project_root() -> PathBuf {
    let root = std::env::var_os("SECOND_BRAIN_ROOT")
        .map(PathBuf::from)
        .unwrap_or_else(|| Path::new(env!("CARGO_MANIFEST_DIR")).join("..").join(".."));
    root.canonicalize().unwrap_or(root)
}

/// SECOND_BRAIN_PYTHON, or the project's virtual environment: backend/.venv, else backend/venv.
pub fn python_executable(root: &Path) -> PathBuf {
    if let Some(python) = std::env::var_os("SECOND_BRAIN_PYTHON") {
        return PathBuf::from(python);
    }
    let in_venv = |name: &str| {
        let venv = root.join("backend").join(name);
        if cfg!(windows) {
            venv.join("Scripts").join("python.exe")
        } else {
            venv.join("bin").join("python")
        }
    };
    let preferred = in_venv(".venv");
    if preferred.exists() {
        return preferred;
    }
    let other = in_venv("venv");
    if other.exists() {
        other
    } else {
        preferred
    }
}

/// `python -m backend.server.main` in the project root, plus any arguments in
/// SECOND_BRAIN_SERVER_ARGS (e.g. "--no-tracking"). For development; a packaged app
/// will need its own Python.
pub fn server_command() -> Command {
    let root = project_root();
    let mut command = Command::new(python_executable(&root));
    command.args(["-m", "backend.server.main"]).current_dir(&root);
    let extra: OsString = std::env::var_os("SECOND_BRAIN_SERVER_ARGS").unwrap_or_default();
    command.args(extra.to_string_lossy().split_whitespace());
    command
}
