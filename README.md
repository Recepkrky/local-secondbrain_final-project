# Local Second Brain

Local file indexing with BGE, SQLite and FAISS, plus a Chrome extension for website
captures. File retrieval works locally; browser captures print to the website
console and are delivered to a local Python HTTP server when its URL is configured.

## Backend setup

Run from the project root with Python 3.10 or newer:

```bash
python3 -m venv backend/venv
source backend/venv/bin/activate
python -m pip install -r backend/requirements.txt
```

The requirements include indexing, parsing/OCR, tests, and database diagram tools.
Diagram rendering also needs the system Graphviz executable. On Ubuntu/Debian:

```bash
sudo apt install graphviz
```

The Linux activity tracker (`backend/activity/desktop/main.py`) additionally uses
the system `pyatspi` package. If you want to run that tracker in your new virtual
environment, install it and create the environment with system package access:

```bash
sudo apt install python3-pyatspi
/usr/bin/python3 -m venv --system-site-packages backend/venv
source backend/venv/bin/activate
python -m pip install -r backend/requirements.txt
python -c "import pyatspi"
```

Use the system-Python environment above instead of the isolated environment in
the first example when activity tracking is needed. It is Linux-specific and
requires an accessible desktop session to collect events.

Download the BGE model once (internet required):

```bash
python -c "from sentence_transformers import SentenceTransformer; SentenceTransformer('BAAI/bge-small-en-v1.5', device='cpu').save('backend/models/bge-small-en-v1.5')"
```

The model then loads locally. RapidOCR's bundled models are loaded only when an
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

## Chrome extension

Start the receiver in a separate terminal:

```bash
source backend/venv/bin/activate
python -m backend.server.http
```

The default address is `http://127.0.0.1:8000`; set `SECOND_BRAIN_PORT` to change
the port. `/health` reports readiness and `/events` accepts browser captures.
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

`backend/AI/` exposes a lazy, process-wide CPU model. Download it once using the HF CLI:

```bash
hf download unsloth/Qwen3.5-2B-GGUF Qwen3.5-2B-Q5_K_M.gguf --local-dir backend/models/qwen3.5-2b
hf download convaiinnovations/laya --include 'model.safetensors' 'config.json' 'rl_agent_config.json' 'encoder/*' 'tokenizer/*' 'README.md' --local-dir backend/models/laya
```

```python
from backend.AI import generate_response

answer = generate_response([
    {"role": "user", "content": "Explain cosine similarity briefly."}
])
print(answer)
```

Defaults: `n_ctx=4096`, `n_threads=4`, `n_gpu_layers=0`. Set
`SECOND_BRAIN_MODEL_PATH` before the first call to use another local GGUF;
`SECOND_BRAIN_N_CTX` and `SECOND_BRAIN_N_THREADS` override the other defaults.
One model instance is reused per process, with serialized inference. Nothing is
downloaded automatically by this module. CPU wheels are available if a source
build is unsuitable:

```bash
python -m pip install 'llama-cpp-python>=0.3.36,<0.4' --extra-index-url https://abetlen.github.io/llama-cpp-python/whl/cpu
```

Laya is downloaded only; no router, context assignment, or segmentation jobs are
implemented. RAG is not wired into the application.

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
supported file formats. `Context`, `Segment`, and `Activity` are storage models
only at this stage; the AT-SPI collector is not automatically persisted or routed.
See [the integration report](md_files/07_BROWSER_HTTP_DATABASE_AI.md).

## Tests

```bash
python -m unittest discover -s backend/tests -v
npm test --prefix browser_extension
```

Backend integration tests use the local BGE model and temporary databases/indexes.
[Implementation notes](md_files/04_PARSER_RETRIEVAL_MOVES.md) explain the integration
with Recep's code and the metadata-only retrieval design.

## Experimental activity classification

Collectors save shared observations; run the single classifier worker separately:

```bash
backend/venv/bin/python -m backend.activity.main
backend/venv/bin/python -m backend.activity.main --test-file backend/activity/examples/classification.json
```

The experimental ModernBERT INT8 ONNX classifier uses context names/descriptions,
not the generative LLM. Weak/ambiguous activities remain unassigned. Test mode
prints scores and evaluation without writing user history. Setup, thresholds and
future work: [activity classification](md_files/09_ACTIVITY_CLASSIFICATION.md).
