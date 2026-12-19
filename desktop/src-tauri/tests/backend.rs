//! Tests for the stdin/stdout bridge. They need the project's Python (backend/.venv or
//! backend/venv, or SECOND_BRAIN_PYTHON); the indexing test also needs the local BGE model.

use std::path::PathBuf;
use std::process::Command;
use std::sync::mpsc;
use std::sync::Arc;
use std::thread;
use std::time::Duration;

use desktop_lib::backend::{project_root, python_executable, server_command, Backend, BackendError};
use serde_json::{json, Value};

// Reads two requests, answers them in reverse order (one with an error), prints a line
// that is not JSON, then reads a third request and exits without answering it.
const FAKE_SERVER: &str = r#"
import json, sys
first, second = json.loads(sys.stdin.readline()), json.loads(sys.stdin.readline())
print(json.dumps({"event": "ready", "data": {"protocol": 1}}), flush=True)
print("not json", flush=True)
for request in (second, first):
    if request["method"] == "fails":
        print(json.dumps({"id": request["id"], "error": {"code": "invalid_params", "message": "nope"}}), flush=True)
    else:
        print(json.dumps({"id": request["id"], "result": {"echo": request["params"]}}), flush=True)
sys.stdin.readline()
"#;

fn python() -> Option<PathBuf> {
    let python = python_executable(&project_root());
    if python.exists() || std::env::var_os("SECOND_BRAIN_PYTHON").is_some() {
        Some(python)
    } else {
        eprintln!("skipped: no Python at {} (set SECOND_BRAIN_PYTHON)", python.display());
        None
    }
}

fn wait_for_event(events: &mpsc::Receiver<Value>, name: &str) -> Value {
    loop {
        let message = events.recv_timeout(Duration::from_secs(90)).expect("event");
        if message["event"] == name {
            return message;
        }
    }
}

#[test]
fn matches_responses_by_id_and_fails_requests_when_the_process_exits() {
    let Some(python) = python() else { return };
    let mut command = Command::new(python);
    command.args(["-c", FAKE_SERVER]);
    let (sender, events) = mpsc::channel();
    let backend = Arc::new(Backend::spawn(command, move |message| {
        let _ = sender.send(message);
    })
    .expect("spawn"));

    let ok = {
        let backend = Arc::clone(&backend);
        thread::spawn(move || backend.request("works", json!({"n": 1}), Duration::from_secs(20)))
    };
    let failing = {
        let backend = Arc::clone(&backend);
        thread::spawn(move || backend.request("fails", json!({}), Duration::from_secs(20)))
    };

    assert_eq!(ok.join().unwrap(), Ok(json!({"echo": {"n": 1}})));
    assert_eq!(failing.join().unwrap(), Err(BackendError::new("invalid_params", "nope")));
    assert_eq!(wait_for_event(&events, "ready")["data"]["protocol"], 1);

    // The fake reads this one and exits without answering.
    let unanswered = backend.request("status", json!({}), Duration::from_secs(20));
    assert_eq!(unanswered.unwrap_err().code, "backend_exited");
    wait_for_event(&events, "backend.exited");
    assert_eq!(backend.request("status", json!({}), Duration::from_secs(1)).unwrap_err().code, "backend_exited");
}

#[test]
fn indexes_and_searches_with_the_real_backend() {
    if python().is_none() {
        return;
    }
    let model = project_root().join("backend/models/bge-small-en-v1.5/onnx/model.onnx");
    if !model.exists() {
        eprintln!("skipped: no BGE model at {}", model.display());
        return;
    }
    // Not under a hidden folder: the watcher skips those.
    let root = std::env::temp_dir().join(format!("desktop-backend-test-{}", std::process::id()));
    let watch = root.join("watch");
    std::fs::create_dir_all(&watch).unwrap();
    let root = root.canonicalize().unwrap();
    std::fs::write(
        watch.join("offside.txt"),
        "The offside rule: an attacker is offside when nearer to the goal line than both the ball \
         and the second-last defender.\n",
    )
    .unwrap();

    let mut command = server_command();
    command.args(["--database", root.join("test.db").to_str().unwrap()]);
    command.args(["--index-dir", root.join("indexes").to_str().unwrap()]);
    command.args(["--watch", root.join("watch").to_str().unwrap(), "--no-tracking", "--no-browser"]);
    let (sender, events) = mpsc::channel();
    let backend = Backend::spawn(command, move |message| {
        let _ = sender.send(message);
    })
    .expect("spawn");

    wait_for_event(&events, "ready");
    let indexed = wait_for_event(&events, "file.event");
    assert_eq!(indexed["data"]["status"], "indexed");

    let found = backend
        .request("search", json!({"query": "when is a player offside", "k": 3}), Duration::from_secs(60))
        .expect("search");
    assert_eq!(found["results"][0]["name"], "offside.txt");
    let invalid = backend.request("search", json!({}), Duration::from_secs(10)).unwrap_err();
    assert_eq!(invalid.code, "invalid_params");

    backend.shutdown(Duration::from_secs(15));
    wait_for_event(&events, "backend.exited");
    assert_eq!(backend.request("status", json!({}), Duration::from_secs(1)).unwrap_err().code, "backend_exited");
    let _ = std::fs::remove_dir_all(&root);
}

#[test]
fn real_backend_reports_status_and_shuts_down() {
    if python().is_none() {
        panic!("Set SECOND_BRAIN_PYTHON to the backend interpreter");
    }
    let root = std::env::temp_dir().join(format!("desktop-status-test-{}", std::process::id()));
    std::fs::create_dir_all(&root).unwrap();
    let mut command = server_command();
    command.args(["--database", root.join("test.db").to_str().unwrap()]);
    command.args(["--index-dir", root.join("indexes").to_str().unwrap()]);
    // No watching, window tracking or media tracking while testing.
    command.args(["--no-watch", "--no-tracking", "--no-media", "--no-browser"]);
    let (sender, events) = mpsc::channel();
    let backend = Backend::spawn(command, move |message| { let _ = sender.send(message); }).expect("spawn");
    wait_for_event(&events, "ready");
    let status = backend.request("status", json!({}), Duration::from_secs(10)).unwrap();
    assert_eq!(status["chunks"], 0);
    assert_eq!(status["browserResources"], 0);
    let files = backend.request("files.list", json!({}), Duration::from_secs(10)).unwrap();
    assert_eq!(files["total"], 0);
    let error = backend.request("search", json!({}), Duration::from_secs(10)).unwrap_err();
    assert_eq!(error.code, "invalid_params");
    backend.shutdown(Duration::from_secs(10));
    wait_for_event(&events, "backend.exited");
    let _ = std::fs::remove_dir_all(root);
}

#[test]
fn request_timeout_does_not_break_the_next_request() {
    let python = python().expect("project Python");
    let mut command = Command::new(python);
    command.args(["-u", "-c", "import sys,json,time\na=json.loads(sys.stdin.readline()); time.sleep(.2); print(json.dumps({'id':a['id'],'result':{}}),flush=True)\nb=json.loads(sys.stdin.readline()); print(json.dumps({'id':b['id'],'result':{'ok':True}}),flush=True)\nsys.stdin.read()"]);
    let backend = Backend::spawn(command, |_| {}).expect("spawn");
    assert_eq!(backend.request("slow", json!({}), Duration::from_millis(10)).unwrap_err().code, "timeout");
    assert_eq!(backend.request("next", json!({}), Duration::from_secs(5)).unwrap()["ok"], true);
    backend.shutdown(Duration::from_secs(5));
}
