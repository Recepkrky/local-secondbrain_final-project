# Core walkthrough and local testing

This describes the working tree on `hakan` on 19 December 2026, including local changes after `61083cd`. The code paths below take precedence over earlier design proposals.

## What changed overall

Core now runs the desktop workspace, capture receiver, indexer and local AI services together. You can ask about indexed files, check sources, review suggested file relationships, inspect activity and correct how Core organizes it. The browser extension and macOS collectors supply separate kinds of evidence. The integrated Linux tracker now uses X11 or AT-SPI.

Core keeps original observations in SQLite. Batches of up to 32 observations flush at capacity or after 20 seconds. Repeated delivery IDs are deduplicated, unchanged consecutive windows can share a record and identical descriptions reuse embeddings. Source references survive. Collector status messages and idle spans stay out of semantic matching. The [processing rules](../backend/server/README.md) describe the exact normalization.

In the tested scenario, 600 seconds coding Core, 15 watching a related FAISS tutorial and 40 returning to the code counted as 655 seconds in one segment. The one-second passport email kept its own segment. A segment can resume after an interruption. A context groups segments under a longer-term goal. These decisions are visible under Activity → Contexts.

## 1. How file linking works

Read [the indexer](../backend/fileTrack/pipeline.py), [validation](../backend/AI/background.py) and [the server](../backend/server/main.py).

1. BGE embeds each chunk. Core averages the vectors and normalizes the result to produce a file vector. After a successful index write it records a pending link request with the file ID and content hash. A newer version replaces the pending version.
2. The recording backend queues validation independently of either timer. It reconstructs the stored vector and asks the FAISS inner-product index for up to 12 nearest entries. For unit vectors this gives cosine similarity. The query file itself can occupy one slot.
3. Candidates must score **at least 0.60**. The code skips the source itself, stale index entries, explicit decisions and already-suggested identical versions. It scores chunks of each file against the other file's vector, re-reads the strongest passage on each side and supplies up to 640 characters per passage.
4. Up to three eligible pairs go into **one** structured request. The model selects the strongest useful connection or returns candidate 0. This bounds cost but leaves some qualifying pairs unreviewed. The threshold is a retrieval heuristic, not a probability or a guarantee of a relationship.
5. The response must satisfy the Pydantic schema. The backend checks the candidate number, explanation length and exact quoted substrings on both sides. It rechecks on-disk hashes, database versions and chunk ownership before saving. A stale proposal cannot replace a user decision.

An illustrative output for pair 1 is

```json
{
  "candidate": 1,
  "explanation": "The tutorial explains why Core normalizes vectors before searching with IndexFlatIP.",
  "source_quote": "Core normalizes vectors",
  "target_quote": "IndexFlatIP computes inner products"
}
```

The quotes must exist in the actual evidence. The stored link keeps the explanation, both file IDs, hashes, chunk IDs and decision. Indexed files → Related files can re-read passages for the original versions. Exact quotes establish that the passages exist. The explanation can still be mistaken. The current schema references files only. Browser links need typed endpoints and a capture version on the browser side.

## 2. What the LLM generates and where it goes

Chat returns text and numbered references. The optional two-hour job checks recent activity, skips weak or repeated evidence, and asks for a short draft with numbered citations. The backend checks citation indices and stores the draft and source references in SQLite `recaps`. It uses recent descriptions, so it cannot infer everything you did inside a document.

**Generated files → Save Markdown** now invokes `assistance.save` for a selected draft. With the default watcher, the file goes to `backend/fileTrack/core/generated/recap-<id>-<fingerprint>.md`. With `--watch` it goes under that root's `generated/` directory. The backend selects the filename, includes source activity references, and refuses to overwrite edits. The watcher indexes the result unless excluded. Draft approval prevents an unsupported suggestion from silently becoming a permanent document. There is no general-purpose agent writing arbitrary files.

## 3. Manual notes and generated files

In **Notes**, choose **New note**, enter a title and choose Markdown or plain text. Saving writes a UTF-8 file directly in the watched folder (normally backend/fileTrack/core/). The editor recognizes files named like Meeting.note.md or Meeting.note.txt. You can import older browser-stored notes as Markdown. Core clears the old copies only after the whole import succeeds.

**Generated files** is separate and shows the ten latest AI drafts with their sources and a save action. Indexed files shows the on-disk copies after indexing. Saving a draft does not move manual notes or create reminders.

## 4. Is classifier.py obsolete?

[ModernBERT](../backend/AI/classifier.py) is an experimental classifier still imported by the separate activity classification CLI, service and tests. The desktop does not use it to route observations. Deleting it alone would break those paths. Do not run the legacy live classifier alongside the integrated backend.

[The scorer](../backend/context/flow.py) compares up to five recent eligible segments using cached BGE vectors. The best representative gets weight `0.30 × exp(-gap_seconds / 300)` and the centroid gets the remaining weight. Shared resources add 0.02. A match needs a centroid of at least 0.70, a combined score of at least 0.79 and a lead of at least 0.055. Conflicting repository or folder evidence raises the required score to 0.96. Weak or ambiguous observations can start provisional segments. Similar timing alone adds no semantic evidence.

Hourly review checks changed evidence, requests a bounded structured LLM review of selected exceptions, validates changes, rebuilds affected representations and compares segment centroids to context prototypes. Explicit edits take precedence. A short activity can remain unassigned to a context. The 17 calibration decisions all passed locally, but several values for temporal weight tied. There is no independent accuracy estimate yet.

## 5. Why the macOS files exist

The desktop tracker loads `macos.py` on Darwin. Media announcements use `media_macos.py` there. Linux does not run those collectors. Shared files such as `tracker.py` and `spans.py` manage sampling, pause, idle and window changes across platform adapters.

## 6. Why Linux showed no activity

The default database inspected here had zero desktop activities, browser captures, file events and indexed files. It contained schedule deadlines, which show that the recorder initialized at some point. They do not prove it ran continuously.

The earlier tracker expected a Linux source that had never been implemented. The standalone AT-SPI script recorded point events, while Activity reads completed window spans.

[The Linux adapter](../backend/activity/desktop/linux.py) now provides active window metadata, idle and lock state to the same span builder as macOS. Restart the app normally, work in two different windows for several seconds each and return to Activity. Switching windows closes the previous span. Pause also closes it. No separate collector is needed. The isolated demo below deliberately disables tracking. Earlier uncaptured activity cannot be recovered.

## 7. Where execution starts

```text
npm run tauri dev
  desktop/src-tauri/src/main.rs → lib.rs → backend.rs
  python -m backend.server.main
    initialize SQLite and BGE, open FAISS, acquire recorder lock
    start watcher, supported collectors, browser receiver and batch worker
    read JSON-line requests from stdin and emit responses/events on stdout
  React App.tsx → backend.ts → Tauri backend_request → Python handler
  browser extension → POST http://127.0.0.1:8000/events → SQLite
```

The Python entry point is [backend/server/main.py](../backend/server/main.py). The module path tells Python which main file to execute. A root backend/main.py is unnecessary. The standalone HTTP receiver and standalone watcher are alternative launch modes. Avoid starting a second watcher on the same index.

## Try it locally

From the repository root run

```bash
cd desktop
npm run tauri dev
```

Use the native window. Vite alone has no Rust bridge. For an isolated backend test instead, start from the repository root with

```bash
demo=$(mktemp -d)
mkdir "$demo/core"
printf '%s\n' 'Core uses FAISS IndexFlatIP for normalized vectors. The test project codename is Orchard.' > "$demo/core/core.txt"
printf '%s\n' 'FAISS IndexFlatIP computes inner products. For normalized vectors this gives cosine similarity.' > "$demo/core/tutorial.txt"
echo "$demo"
cd desktop
SECOND_BRAIN_SERVER_ARGS="--database $demo/test.db --index-dir $demo/index --watch $demo/core --no-tracking --no-browser" npm run tauri dev
```

This isolates SQLite, indexed files and vectors. Frontend localStorage is shared. Keep the printed directory if you save anything important there.

- Check Indexed files for two indexed documents. Ask “What is the test project codename?” and check for Orchard and a numbered source. A link is optional because the validator can decline it.
- Open Activity → Contexts → Update now for explicit review. File events are instantaneous and can remain unassigned. To test the interrupted-work scenario without recording real activity, run `backend/.venv/bin/python -m unittest backend.tests.test_context` from the repository root.
- For browser testing use the normal launch, load `browser_extension/` as an unpacked extension, set the receiver to `http://127.0.0.1:8000/events` and refresh a supported tab. Check Activity and receiver status. An open desktop app alone does not supply browser evidence.
- In Settings → Model & memory enable Draft local recaps if desired. The hourly and two-hour deadlines persist across restart. Missed offline slots are skipped. User work runs first, followed by review, linking and assistance. A running model call finishes before the next one. Waiting two hours never guarantees a draft.

## GPU and practical limits

The current Linux project environment uses llama-cpp-python 0.3.38 built with Vulkan. It detected Intel graphics and the RTX 4050. The GGUF requests all supported layers automatically. Set `SECOND_BRAIN_GPU_LAYERS=0` before launch to force CPU. A fresh environment needs a GPU-enabled build again. See [upstream build instructions](https://github.com/abetlen/llama-cpp-python#installation).

After a chat response, refresh Settings → Model & memory. NVIDIA readings are device-wide. RAM and VRAM estimates can defer background work but cannot reserve memory or guarantee that an allocation succeeds. BGE and FAISS still run on CPU. GPU offload speeds generation without fixing missing activity sources, improving the quality of the evidence or enabling token streaming.
