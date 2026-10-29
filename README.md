# Local Second Brain

Local file indexing with BGE, SQLite and FAISS, a Chrome extension for website
captures, active-window tracking on macOS, and a Tauri desktop app that runs the
Python backend over stdin/stdout. File retrieval works locally; browser captures
currently print to the website console and are not sent to the Python backend. The
desktop UI is still the Tauri template.

## Backend setup

Run from the project root with Python 3.10 or newer:

```bash
python3 -m venv backend/.venv
source backend/.venv/bin/activate
python -m pip install -r backend/requirements.txt
```

watchdog 6.0.0 has no Python 3.14 wheel. If `python3` is 3.14 (e.g. Homebrew on
macOS), create the environment with Python 3.12 instead:

```bash
uv venv --python 3.12 backend/.venv
source backend/.venv/bin/activate
uv pip install -r backend/requirements.txt
```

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
python -m backend.activity_access.main
```

Prints one focus span per stretch of work in a window: app, window title, document
path, start, end and why it ended (switch, idle, lock, sleep…). Window titles need the
Accessibility permission for the terminal running Python (System Settings → Privacy &
Security → Accessibility); without it only app names are recorded. Linux support
comes from `backend/activity_access/linux.py` (not written yet). See the
[activity tracking README](backend/activity_access/README.md).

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

1. Open `chrome://extensions` and turn on **Developer mode**.
2. Click **Load unpacked** and select `browser_extension/`.
3. Open the extension options to enable adapters and grant site access.
4. Refresh the website tabs. Open **F12 → Console** to see captured records.

After code changes, reload the extension and refresh its website tabs. See the
[extension README](browser_extension/README.md) for supported sites and details.

## Tests

```bash
python -m unittest discover -s backend/tests -v
npm test --prefix browser_extension
cargo test --manifest-path desktop/src-tauri/Cargo.toml
```

Backend integration tests use the local BGE model and temporary databases/indexes.
[Implementation notes](md_files/PARSER_RETRIEVAL_MOVES.md) explain the integration
with Recep's code and the metadata-only retrieval design.



Note: the gemini roadmap name is now main_plan.md and the other md files that has been generated AI will remain in md_files folder.
