# Local Second Brain

Local file indexing with BGE (on ONNX Runtime), SQLite and FAISS; a Chrome extension
whose website captures go to a local Python HTTP receiver when its URL is configured;
active-window and media tracking on macOS; experimental activity classification; and a
Tauri desktop app that runs the Python backend over stdin/stdout. The desktop UI is still
a simple status screen.

## Backend setup

Run from the project root with Python 3.10 or newer:

```bash
python3 -m venv backend/venv
source backend/venv/bin/activate
python -m pip install -r backend/requirements.txt
```

watchdog 6.0.0 has no Python 3.14 wheel. If `python3` is 3.14 (e.g. Homebrew on
macOS), create the environment with Python 3.12 instead:

```bash
uv venv --python 3.12 backend/.venv
source backend/.venv/bin/activate
uv pip install -r backend/requirements.txt
```

The desktop app uses `backend/.venv`, or `backend/venv` if there is no `.venv`.

The Linux activity collector (`backend/activity/desktop/main.py`) additionally uses
the system `pyatspi` package. To run it, install it and create the environment with
system package access:

```bash
sudo apt install python3-pyatspi
/usr/bin/python3 -m venv --system-site-packages backend/venv
source backend/venv/bin/activate
python -m pip install -r backend/requirements.txt
python -c "import pyatspi"
```

It is Linux-specific and needs an accessible desktop session to collect events.

The database diagram (`python -m backend.database.test.main`) is optional: it needs the
system Graphviz (`brew install graphviz`, or `sudo apt install graphviz libgraphviz-dev`)
and `pip install -r backend/requirements-diagrams.txt`.

Download the BGE model once (internet required, ~133 MB); the watcher also does
this on first start if the files are missing:

```bash
python -c "from backend.embedding.main import load_model; load_model()"
```

BGE runs on ONNX Runtime from the model's ONNX export at a pinned revision: the
same vectors as sentence-transformers, without PyTorch (PyTorch and faiss-cpu
each bundle OpenMP and crash together on macOS). An existing
`backend/models/bge-small-en-v1.5` folder and existing indexes keep working; only
`onnx/model.onnx` is added. The model then loads locally. RapidOCR's bundled models are loaded only when an
image or scanned PDF needs OCR. Model files, indexes, databases and watched user
files are ignored by Git; existing local files are kept.

## Index and search files

```bash
python -m backend.fileTrack.main
```

Put files in `backend/fileTrack/core/`, including subdirectories. Supported:
TXT, Markdown, PDF, DOCX, PNG, JPG/JPEG and WEBP. The watcher waits for writes to
settle, indexes existing/new/changed files, and handles deletions and moves.
Ctrl+C stops it. The database is `my_database.db` in the project root; both FAISS
indexes live in `backend/embedding/indexes/`.

In another terminal, activate the same environment and search:

```bash
python -m backend.embedding.search "Docker application dependencies" -k 5
python -m backend.embedding.search "Docker application dependencies" --mode files
python -m backend.embedding.search
```

Default search ranks chunks; `--mode files` ranks files and shows a supporting
passage. Results show PDF pages or document headings where available. Passages
are reread from the original files, so keep those files accessible. Changed or
missing sources are skipped rather than shown as current results.

The watcher adds location columns to older databases and requeues old chunks
that lack source offsets. There is no general settings-rebuild command.

## Track the active window (macOS)

```bash
python -m backend.activity.desktop.tracker
```

Prints one focus span per stretch of work in a window: app, window title, document
path, start, end and why it ended (switch, idle, lock, sleep…). Window titles need the
Accessibility permission for the terminal running Python (System Settings → Privacy &
Security → Accessibility); without it only app names are recorded. On Linux, the AT-SPI
collector (`python -m backend.activity.desktop.main`) records window events; focus spans
are macOS-only for now. See the
[activity tracking README](backend/activity/desktop/README.md).

## Desktop app and the stdin/stdout backend

The Tauri app in `desktop/` starts the Python backend as a child process and talks to
it with JSON lines over stdin/stdout. That one process runs search, the file watcher,
activity tracking and media tracking (what Spotify or Music plays, also in the
background), and records file events, focus spans and media spans in SQLite.

```bash
python -m backend.server.client     # try the backend without the app: status, search <text>, files, events, activity, media, now, quit
cd desktop && npm install && npm run tauri dev
```

Run either the backend (app or client) or `backend.fileTrack.main`, not both: one
watcher at a time. Protocol: [backend/server/README.md](backend/server/README.md);
app setup: [desktop/README.md](desktop/README.md).

## Chrome extension

The desktop app's backend runs the receiver, so opening the app is enough. To run the
receiver alone, without the app:

```bash
source backend/venv/bin/activate
python -m backend.server.http
```

The default address is `http://127.0.0.1:8000`; set `SECOND_BRAIN_PORT` (or the backend's
`--browser-port`) to change the port. `/health` reports readiness and `/events` accepts browser captures.
The receiver initializes/migrates the same `my_database.db` used by the watcher.

1. Open `chrome://extensions` and turn on **Developer mode**.
2. Click **Load unpacked** and select `browser_extension/`.
3. Open the extension options and set the event endpoint to
   **`http://127.0.0.1:8000/events`**. Save the settings.
4. Refresh the website tabs. Open **F12 → Console** to see captured records.

Captures enter a persistent queue and are posted immediately. They are removed
only after a matching server acknowledgement. Offline deliveries retry using
Chrome alarms. Leave the endpoint blank to pause delivery while keeping captures
queued. Items update by `itemId`; events append by capture `id`. Retrying the same
capture never adds a duplicate; older item snapshots do not overwrite newer ones.

After code changes, reload the extension and refresh its website tabs. See the
[extension README](browser_extension/README.md) for supported sites and details.

## Desktop app (Tauri)

The desktop bridge starts its own Python process and exchanges JSON lines over
stdin/stdout. From the project root:

```bash
cd desktop
npm ci
npm run tauri dev
```

Click **Get backend status** to exercise React → Rust → Python → React. Rust and
Tauri's native platform prerequisites must be installed. The interpreter defaults
to `backend/venv/bin/python`; set `SECOND_BRAIN_PYTHON` to override it.

The IPC entry point is `backend.server.desktop`. Browser HTTP delivery stays
on `backend.server.http`, and file watching stays on `backend.fileTrack.main`; run those
separately when collecting data. [Desktop setup and protocol](desktop/README.md).

## Local AI

`backend/AI/` exposes a lazy, process-wide model, Gemma 4 E2B (QAT, 4-bit), on the GPU when
llama.cpp has one (Metal on a Mac). Download it once using the HF CLI:

```bash
hf download unsloth/gemma-4-E2B-it-qat-GGUF gemma-4-E2B-it-qat-UD-Q4_K_XL.gguf --local-dir backend/models/gemma-4-e2b
hf download convaiinnovations/laya --include 'model.safetensors' 'config.json' 'rl_agent_config.json' 'encoder/*' 'tokenizer/*' 'README.md' --local-dir backend/models/laya
```

```python
from backend.AI import generate_response

answer = generate_response([
    {"role": "user", "content": "Explain cosine similarity briefly."}
])
print(answer)
```

Defaults: `n_ctx=4096`, `n_threads=4`, every layer on the GPU (`n_gpu_layers=-1`). Set
`SECOND_BRAIN_MODEL_PATH` before the first call to use another local GGUF;
`SECOND_BRAIN_N_CTX`, `SECOND_BRAIN_N_THREADS` and `SECOND_BRAIN_GPU_LAYERS` (`0` = CPU only)
override the other defaults. Why this model: `backend/AI/README.md`.
One model instance is reused per process, with serialized inference. Nothing is
downloaded automatically by this module. CPU wheels are available if a source
build is unsuitable:

```bash
python -m pip install 'llama-cpp-python>=0.3.36,<0.4' --extra-index-url https://abetlen.github.io/llama-cpp-python/whl/cpu
```

Laya is downloaded only; no router is implemented. Segments and contexts are built by
`backend/context` inside the recording backend (rules + embeddings, no LLM), and chat answers
from the files with RAG (`backend/AI/rag.py`).

## Schema and physical projects

Virtual grouping uses `VirtualFolder` / `VirtualFolderFile` (`virtualfolders` /
`virtualfolderfiles`). Existing folder tables are renamed without dropping rows.
`Project` represents a real directory and `File.project_id` preserves membership:

```python
from pathlib import Path
from backend.database.projects import register_project

project_id = register_project(Path("/absolute/path/to/project"))
```

Registration links existing file rows and future indexing/moves choose the most
specific registered ancestor directory. It does not add watcher roots or change
supported file formats. Segments and contexts are filled by `backend/context` (see
`backend/server/README.md`); the AT-SPI collector is not automatically persisted or routed.
See [the integration report](md_files/07_BROWSER_HTTP_DATABASE_AI.md).

## Tests

```bash
python -m unittest discover -s backend/tests -v
npm test --prefix browser_extension
cargo test --manifest-path desktop/src-tauri/Cargo.toml
```

Backend integration tests use the local BGE model and temporary databases/indexes.
[Implementation notes](md_files/04_PARSER_RETRIEVAL_MOVES.md) explain the integration
with Recep's code and the metadata-only retrieval design.

## Experimental activity classification

Collectors save observations in their own tables (`desktop_activities`, `file_events`,
`browser_captures`); run the single classifier worker separately:

```bash
backend/.venv/bin/python -m backend.activity.main
backend/.venv/bin/python -m backend.activity.main --test-file backend/activity/examples/classification.json
```

The experimental ModernBERT INT8 ONNX classifier uses context names/descriptions,
not the generative LLM. Weak/ambiguous activities remain unassigned, with the reason
(`below_threshold`, `ambiguous`, `no_candidates`). Test mode prints scores and evaluation
without writing user history. Setup, thresholds and future work:
[activity classification](md_files/09_ACTIVITY_CLASSIFICATION.md).

Note: the gemini roadmap name is now main_plan.md and the other md files that has been generated AI will remain in md_files folder.
