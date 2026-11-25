# Backend servers

- `http.py`: browser HTTP ingestion. Run `python -m backend.server.http`.
- `desktop.py`: Tauri stdin/stdout IPC. Run `python -m backend.server.desktop`.
- `__main__.py`: preserves `python -m backend.server` as an HTTP launch alias.

## Desktop stdin/stdout protocol

Adapted from Recep's Rust/Python JSON-lines implementation for the `hakan` branch.
The desktop starts `python -m backend.server.desktop`. Browser HTTP ingestion
continues separately through `python -m backend.server.http`; it runs independently of desktop IPC.

Each line is one UTF-8 JSON message:

```json
{"id":1,"method":"status","params":{}}
{"id":1,"result":{"files":{},"chunks":0,"browserResources":0,"activities":0}}
```

Python emits `{"event":"ready","data":{"protocol":1,"pid":123}}` on startup.
Errors have `{"id":1,"error":{"code":"invalid_params","message":"..."}}`.
Rust forwards notifications through Tauri's `backend-event` event. Request IDs
match replies even when concurrent requests finish in a different order.

| Method | Parameters | Result |
| --- | --- | --- |
| `status` | None | File counts by indexing status, chunk/browser/activity counts |
| `files.list` | `limit` (1–1000), `offset`, optional `status` | `total`, `files` including `project_id` |
| `search` | Non-empty `query`, `k` (1–50) | Ranked files with supporting chunks and warnings |
| `activity.recent` | `limit` (1–500) | Existing Hakan `Activity` rows |
| `browser.recent` | `limit` (1–500) | Existing `BrowserResource` rows, including payloads |
| `shutdown` | None | Finishes accepted work, replies, and exits |

CLI options: `--database PATH`, `--index-dir PATH`. Defaults match the HTTP server
and watcher. Search uses Hakan's existing `SearchEngine` and loads BGE lazily. With
no saved index it returns an empty result plus a warning. It does not invoke Qwen.

Two worker threads handle at most 16 accepted requests. Excess requests receive
`busy`. Stdout is reserved for protocol messages, including when native libraries
print; logs go to stderr. Closing stdin finishes outstanding requests and exits.
Rust times out requests after 120 seconds and gives Python 10 seconds to stop when
the app closes, then kills it if necessary. Timing out a request does not cancel
its Python work; the late reply is discarded.

The desktop server reads existing indexed data. Continue running the file watcher
and browser HTTP receiver as separate processes when collection is needed. This
port does not introduce Recep's macOS trackers, media tables, or focus-span schema.
