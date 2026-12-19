# Desktop app (Tauri + React + TypeScript)

Rust starts `python -m backend.server.main` as a child process and talks to it with
JSON lines over stdin/stdout (protocol: [backend/server/README.md](../backend/server/README.md)).
Chat and Indexed files use the integrated Python backend. Activity → Contexts
retains review and edit controls. The model settings show CPU estimates, jobs,
cancellation and opt-in local recaps. Plugins/Tools displays example MCP cards only.
The Notes editor saves Markdown or plain text in the watched folder. Reminders still use local browser storage.
Backend artifacts, calendar scheduling, persisted conversations, token streaming,
Ollama and MCP execution remain future work. The word reveal animates a complete answer.


```
React (src/)  ──invoke("backend_request")──▶  Rust (src-tauri/src/backend.rs)  ──stdin──▶  Python
              ◀──"backend-event" events────                                  ◀─stdout──
```

The same backend also runs the browser extension's HTTP receiver on `127.0.0.1:8000`, so
opening the app is enough for captured pages and videos to arrive.

## Run

Needs Rust (rustup), Node.js, Tauri's platform prerequisites and the backend's environment
(see the root README). On Ubuntu, the native build uses the GTK 3 and WebKitGTK 4.1
development libraries.

```bash
cd desktop
npm ci
npm run tauri dev
```

Open Indexed files to inspect the watched directory and its ignore rules.
Python logs go to the launching terminal. Closing the app shuts down the backend.
Pending observations are recovered from SQLite. In-memory requests can be cancelled
during shutdown. Rust limits the graceful shutdown wait to 10 seconds.

Environment variables for development:

| Variable | Default |
| --- | --- |
| `SECOND_BRAIN_ROOT` | the repository root (two folders above `src-tauri`) |
| `SECOND_BRAIN_PYTHON` | `backend/.venv/bin/python`, else `backend/venv/bin/python` (`Scripts\python.exe` on Windows) |
| `SECOND_BRAIN_SERVER_ARGS` | extra server options, e.g. `--no-tracking` or `--database /tmp/test.db` |

A packaged build will need its own Python and models; that is not set up yet.

## Calling the backend from the UI

`src/backend.ts` wraps the calls with types: `status()`, `search()`, `listFiles()`,
`recentFiles()`, `recentActivity()`, `recentMedia()`, `nowPlaying()`, `recentBrowser()`,
`pauseTracking()`, `resumeTracking()`, the contexts view's `listContexts()`, `contextSegments()`,
`renameContext()`, `confirmContext()`, `mergeContexts()`, `moveSegment()`, `refreshContexts()`,
and the generic `request<T>()`.

```ts
import { onBackendEvent, search, status } from "./backend";

const current = await status();                 // call on start: "ready" may come before the page listens
const { results } = await search("docker", 5);  // files, each with its best passage
const stop = await onBackendEvent((message) => {
  if (message.event === "file.event") console.log(message.data.status, message.data.path);
  if (message.event === "activity.span") console.log(message.data.app_name, message.data.duration_seconds);
});
```

Every call rejects with `{code, message}`: the backend's error codes, or `timeout`,
`backend_exited` and `backend_unavailable` from the Rust side.

## Tests

```bash
npm run build
cargo test --manifest-path src-tauri/Cargo.toml --test backend --locked
```

The Rust tests cover response matching, errors, process exit, timeout recovery, a status
and shutdown run of the real backend, and a real index + search run (needs the local BGE
model).
