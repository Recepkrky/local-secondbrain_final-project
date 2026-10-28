# Desktop app (Tauri + React + TypeScript)

The UI is still the create-tauri-app template. What is wired up is the connection to the
Python backend: Rust starts `python -m backend.server.main` as a child process and talks
to it with JSON lines over stdin/stdout (protocol: [backend/server/README.md](../backend/server/README.md)).

```
React (src/)  ──invoke("backend_request")──▶  Rust (src-tauri/src/backend.rs)  ──stdin──▶  Python
              ◀──"backend-event" events────                                  ◀─stdout──
```

## Run

Needs Rust (rustup), Node.js and the backend's environment (`backend/.venv`, see the
root README).

```bash
cd desktop
npm install
npm run tauri dev
```

The backend's log (stderr) appears in this terminal. Closing the window closes the
backend's stdin; it saves the open focus span and pending file results, and is killed if
it is still running after 10 seconds.

Environment variables for development:

| Variable | Default |
| --- | --- |
| `SECOND_BRAIN_ROOT` | the repository root (two folders above `src-tauri`) |
| `SECOND_BRAIN_PYTHON` | `backend/.venv/bin/python` (`Scripts\python.exe` on Windows) |
| `SECOND_BRAIN_SERVER_ARGS` | extra server options, e.g. `--no-tracking` |

A packaged build will need its own Python; that is not set up yet.

## Calling the backend from the UI

`src/backend.ts` wraps the calls with types:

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
cd desktop/src-tauri
cargo test    # response matching, process exit, and a real index + search run
```
