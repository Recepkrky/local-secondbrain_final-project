# Local Second Brain desktop bridge

Tauri 2 + React + TypeScript. The Rust bridge is ported from the `recep` branch and
adapted to Hakan's Python entry point, virtual environment, and database models.

```text
React button → invoke("backend_request") → Rust → Python stdin
React result ← Tauri command result      ← Rust ← Python stdout
```

## Run

Install the backend dependencies using the root README, plus Rust, Node.js and
Tauri's platform prerequisites. On Ubuntu, the native build uses GTK 3 and
WebKitGTK 4.1 development libraries.

```bash
cd desktop
npm ci
npm run tauri dev
```

Click **Get backend status**. The page shows counts returned from the actual
Python process. Errors are shown with their protocol error code. No separate IPC
server terminal is needed: Rust starts and stops it with the desktop app.

Defaults use `backend/venv/bin/python` (`Scripts/python.exe` on Windows). Overrides:

| Variable | Purpose |
| --- | --- |
| `SECOND_BRAIN_ROOT` | Repository root |
| `SECOND_BRAIN_PYTHON` | Python interpreter path |
| `SECOND_BRAIN_SERVER_ARGS` | Extra development CLI flags, e.g. `--database /tmp/test.db` |

The backend is `backend.server.desktop`. The existing browser HTTP receiver
remains `backend.server.http`; start it separately for extension capture. The file
watcher also remains separate. A packaged distribution still needs a Python
runtime/model installation strategy; this setup is for development.

## Adding button actions

`src/backend.ts` provides `status()`, `search()`, `listFiles()`, `recentActivity()`,
`recentBrowser()`, and generic `request<T>()`:

```ts
import { search } from "./backend";

const { results } = await search("Docker dependencies", 5);
```

Backend events can be received with `onBackendEvent()`. The `ready` notification
can arrive before a page listener, so use `status()` to query readiness.
Full protocol: [Python desktop server](../backend/server/README.md).

## Validation

```bash
npm run build
cargo test --manifest-path src-tauri/Cargo.toml --test backend --locked
```

Rust tests cover response correlation, structured errors, backend exit, timeout
recovery, and a real Hakan Python subprocess. Python tests include a real indexed
BGE/FAISS search through stdin/stdout and isolation of Python/native stderr logs.
