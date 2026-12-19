# Backend servers

| Entry point | What it is |
| --- | --- |
| `python -m backend.server.main` | **The desktop backend** (this document): stdin/stdout JSON lines; runs the watcher, activity and media tracking, and the browser extension's receiver |
| `python -m backend.server` (`http.py`) | The browser extension's HTTP receiver on `127.0.0.1:8000` (`SECOND_BRAIN_PORT`) alone, without the app; the desktop backend runs the same receiver itself |
| `python -m backend.server.desktop` | An earlier read-only stdin/stdout server (status, files, search, recent activity and browser items); the desktop app no longer starts it, and it is to be folded into `main.py` |

# stdin/stdout backend

The desktop app (`desktop/`, Tauri) starts the Python backend as a child process and
talks to it with **JSON lines**: one JSON object per line, UTF-8, on the process's
stdin (app → backend) and stdout (backend → app); the app uses no port. (The only port is
the browser extension's receiver, `127.0.0.1:8000`, which the same process runs.) When the
app closes the backend's stdin, the backend stops.

One process runs everything: requests, the file watcher (`backend/fileTrack`), activity
tracking and media tracking (`backend/activity/desktop`), and the browser extension's HTTP
receiver (`http.py`, on its own thread). Requests are read and answered
on their own threads; on macOS the main thread runs the run loop that receives what
Spotify and Music announce.

```bash
python -m backend.server.main                     # what the app starts (from the project root)
python -m backend.server.client                   # type requests by hand, see every message
python -m backend.server.client --no-tracking     # client options are passed to the server
```

Options: `--database PATH`, `--index-dir PATH`, `--watch FOLDER` (default
`backend/fileTrack/core/`), `--no-watch`, `--no-tracking` (no window or media tracking),
`--no-media` (windows only), `--no-browser` (no receiver for the browser extension),
`--browser-port PORT` (default `SECOND_BRAIN_PORT` or 8000). Run only one watcher at a
time: the server or `python -m backend.fileTrack.main`, not both.

Only one server per database records (watches files, tracks windows and media, receives the
browser extension's captures): the first one takes a lock, and a second one, say the terminal client next to the app, starts with recording
off (`status` shows `"state": "off"` and the reason) but still searches, answers and shows the
recorded history. Two recorders used to write every window span twice.

The recording server also groups the recorded activity into **segments** (one stretch of related
work inside a session) and **contexts** (a project or interest segments come back to), with
`backend/context` (design: `main_plan.md` section 6). It runs at start, every 5 minutes, and on
`contexts.refresh`; a run takes well under a second on a few days of history. Contexts it opens
are `provisional` until the user confirms them; the user's renames, merges, and moves are never
undone by later runs.

## Messages

| Kind | Direction | Shape |
| --- | --- | --- |
| request | app → backend | `{"id": 1, "method": "search", "params": {"query": "docker"}}` |
| response | backend → app | `{"id": 1, "result": {...}}` |
| error | backend → app | `{"id": 1, "error": {"code": "invalid_params", "message": "..."}}` |
| event | backend → app | `{"event": "file.event", "data": {...}}` (no `id`, nobody asked) |

- `id` is a number or a string chosen by the app; the response carries the same `id`.
  Responses can arrive **in a different order** than the requests (two requests run at
  once), so match them by `id`. `params` is an object and may be left out.
- stdout carries only these messages. Logs and errors go to stderr; any stray print is
  redirected to stderr too, so every stdout line is valid JSON.
- At most 16 requests wait or run at once; more are answered with `busy`.
- Times are ISO 8601 in the computer's local time **with its UTC offset**, e.g.
  `2026-10-28T18:12:01+03:00`. The offset keeps durations and comparisons right across
  daylight saving or time zone changes; parse them as dates, not as plain strings.
  (History saved before this change is in UTC, `+00:00`, and parses the same way.)

## Methods

| Method | Params | Result |
| --- | --- | --- |
| `status` | — | `files` (count per index status, e.g. `{"indexed": 16}`), `chunks`, `browserResources`, `watching`, `tracking`, `media`, `browser` (the extension's receiver: `state`, `port`), `contexts` (the segment builder: `state`, `lastRun`, `error`) |
| `search` | `query` (non-empty string), `k` (1–50, default 5) | `results`: files ranked by meaning, each with its best passage; `warnings` |
| `ask` | `query` (non-empty string), `k` (1–10, default 5), `files_only` (default `true`), `history` (earlier `{question, answer}` pairs of the conversation, default `[]`; the last 3 are used), `general` (default `false`; `true` skips the files and returns only the model's own answer, `basis: "general"`) | `answer`: written by the local LLM (Gemma 4 E2B, `backend/AI/llm.py`) from the best `k` passages, citing them as `[1]`; `sources`: the numbered passages (file, page or heading, score, text); `cited`: the numbers the answer uses; `basis`: `files`, `general` (the model's own knowledge, only with `files_only: false`, when the files do not cover the question) or `none` (not found). Takes about 1–3 s on a Mac GPU (Metal), a few seconds more on a CPU; `unavailable` if the GGUF model is not downloaded |
| `files.list` | `limit` (1–1000, default 100), `offset` (default 0), `status` (optional, e.g. `"indexed"`, `"failed"`) | `total` and `files`: every file the watcher knows, by path (ignoring case) |
| `files.recent` | `limit` (1–500, default 20) | latest file events, newest first |
| `files.ignore.get` | — | `folder`, `path` (`<folder>/.coreignore`), `exists`, `content`, `gitignore` (`path`, `exists`), `defaults`; `unavailable` when file watching is off |
| `files.ignore.set` | `content` (string; empty removes `.coreignore`) | same fields as `files.ignore.get`, plus `removed` (indexed files dropped immediately) and `queued` (newly un-ignored files queued for indexing) |
| `activity.recent` | `limit` (1–500, default 20) | latest focus spans, newest first |
| `media.recent` | `limit` (1–500, default 20) | latest media spans (what Spotify or Music played), newest first |
| `browser.recent` | `limit` (1–500, default 20) | latest pages and items captured by the browser extension, newest first (times in UTC with `Z`, as the extension sends them) |
| `media.now` | — | `playing`: what plays right now, one entry per player (title, artist, album, `started_at`, `seconds` so far), empty while paused; `media` |
| `tracking.pause` | — | `{"tracking": {...}, "media": {...}}`; pauses window and media tracking: open spans end with `pause`, nothing is recorded until resume |
| `tracking.resume` | — | `{"tracking": {...}, "media": {...}}`; a track still playing starts a new media span |
| `contexts.list` | — | `contexts` (not archived, most recent first): `id`, `name`, `nameSource` (`anchor` a project folder or repository, `title`, `model`, `user`), `status` (`provisional` or `active`), `segments`, `seconds`, `days`, `firstAt`, `lastAt`, `anchors` (e.g. `folder:core`), `inProgress`; `unassigned` (`segments`, `seconds`: segments of 2 min or more not in a context); `job` (as in `status`) |
| `contexts.segments` | `contextId`, or `unassigned: true`; `limit` (1–500, default 50) | `segments`, newest first: `id`, `contextId`, `title`, `status` (`active` while its session goes on, then `closed`), `startedAt`, `endedAt`, `seconds`, `anchor`, `assignment` (`method`: `rule`, `similarity`, `new`, `user`; `reason`), `items` (the most used windows, pages, and files: `text`, `label`, `seconds`), `music` |
| `contexts.rename` | `id`, `name` (1–120 characters) | `{id, name}`; the name is the user's from now on |
| `contexts.confirm` | `id` | `{id, status: "active"}` |
| `contexts.merge` | `id`, `into` | `{id, moved}`: the segments of `id` move to `into`, and `id` is removed |
| `segments.move` | `id`, `contextId` (a context, or `null` for a new context of its own) | `{id, contextId}` |
| `contexts.refresh` | — | builds segments now: `changed`, and if something changed `segments`, `open`, `assigned`, `unassigned`, `reconsidered`, `contextsOpened`, `contextsRemoved`, `noise`; `unavailable` where this backend does not record |
| `shutdown` | — | `{"stopped": true}`, sent after the last span and file results are saved; then the process exits |

`watching` is `{"state": "starting" | "running" | "failed" | "stopped" | "off", "folder": ...}`.
`tracking` is `{"state": "running" | "paused" | "unavailable" | "stopped" | "off", "warnings": [...]}`,
with a `reason` when it is unavailable (e.g. no Linux source yet). `media` has the same
states (without `warnings`).

A search result:

```json
{"file_id": 7, "path": "/Users/me/notes/offside.txt", "name": "offside.txt", "score": 0.8544,
 "chunk": {"id": 70, "index": 0, "page": null, "heading": null, "text": "The offside rule: ..."}}
```

`page` is set for PDFs, `heading` for Markdown/DOCX sections. The text is read from the
file again, so a file changed since indexing is skipped and named in `warnings`.

A file in `files.list` (`{"total": 12, "files": [...]}`; use `offset` for the next page):

```json
{"id": 6, "path": "/Users/me/notes/offside_rule.txt", "name": "offside_rule.txt", "status": "indexed",
 "chunks": 1, "error": null, "size": 812, "modified_at": "2026-10-28T13:05:41+03:00"}
```

`status` is the index status: `indexed`, `pending` (waiting or being processed) or
`failed` (`error` says why, e.g. an encrypted PDF). `size` and `modified_at` are read from
the disk and are `null` if the file is gone.

A focus span (`activity.recent`, `activity.span`):

```json
{"id": 12, "platform": "macos", "app_name": "Preview", "app_id": "com.apple.Preview",
 "window_title": "report.pdf – Page 3 of 12", "document_path": "/Users/me/report.pdf",
 "started_at": "2026-10-28T13:31:05+03:00", "ended_at": "2026-10-28T13:38:17+03:00",
 "duration_seconds": 432, "end_reason": "switch", "kind": "active", "file_id": 7}
```

`kind` is `active` (input at least every 5 minutes) or `idle`: no input for 5 minutes,
in the same window, so reading or away (the computer cannot tell). An idle span ends with
`resume` when input comes back; the next active span starts at that moment. Rules:
[backend/activity/desktop/README.md](../activity/desktop/README.md).

A file event (`files.recent`, `file.event`):

```json
{"id": 3, "occurred_at": "2026-10-28T16:17:17+03:00", "status": "moved",
 "path": "/Users/me/notes/new.md", "old_path": "/Users/me/notes/old.md", "file_id": 6, "error": null}
```

`status` is `indexed` (new or changed), `moved`, `deleted` or `failed`. Unchanged files
(checked at every start) and transient states are not stored.

A media span (`media.recent`, `media.span`): one stretch of a track playing, in the
background or not.

```json
{"id": 9, "platform": "macos", "app_name": "Spotify", "app_id": "com.spotify.client",
 "title": "Song", "artist": "Artist", "album": "Album", "track_id": "spotify:track:…",
 "started_at": "2026-10-29T16:20:05+03:00", "ended_at": "2026-10-29T16:23:41+03:00",
 "duration_seconds": 216, "end_reason": "track_change"}
```

`end_reason` is `track_change`, `pause`, `stop`, `quit`, `sleep` or `shutdown`. Rules:
[backend/activity/desktop/README.md](../activity/desktop/README.md).

Players only announce changes, so a track that was already playing when the backend
started is unknown (no span, empty `media.now`) until the player's next announcement.

## Events

| Event | When | Data |
| --- | --- | --- |
| `ready` | first message, the backend accepts requests | `protocol` (1), `pid`, `watching`, `tracking`, `media` |
| `file.event` | the watcher indexed, moved or deleted a file, or failed | the stored file event, plus `name` and `chunks` |
| `activity.span` | a focus span ended | the stored focus span |
| `media.playing` | a track starts playing (new track, play after pause, resume) | as in `media.now`; not stored, live display only |
| `media.span` | a media span ended | the stored media span |
| `browser.capture` | the browser extension sent a new or changed page or video | `resourceId`, `updated` (the item now holds this capture); read it with `browser.recent` |
| `contexts.updated` | a run changed segments or contexts, or the user edited one | the run's counts (as `contexts.refresh` returns), or `edit` (the edit's name); read the lists again |
| `fatal` | the backend could not start (e.g. the model is missing); the process exits with code 1 | `message` |

## Errors

| Code | Meaning |
| --- | --- |
| `parse_error` | the line is not JSON (`id` is `null`) |
| `invalid_request` | not an object, or `id`/`method` missing or of the wrong type |
| `invalid_params` | a parameter is missing or out of range |
| `unknown_method` | no such method |
| `unavailable` | the feature is off or not available here (e.g. tracking on Linux) |
| `busy` | too many requests waiting, or the backend is shutting down |
| `internal_error` | an unexpected failure; details are on stderr |

## Lifecycle

1. The app starts `python -m backend.server.main` in the project root, with stdin and
   stdout piped and stderr shown in its own log.
2. The backend loads the model, opens the database and sends `ready` (or `fatal`).
   The watcher's first scan runs in the background; requests are served meanwhile.
3. Requests and events flow until the app sends `shutdown` or closes stdin. SIGTERM
   stops it the same way. Either way the open focus span and pending file results are
   saved before the process exits.

## Stored history

The server records what it reports, in the same SQLite database as the index
(`my_database.db`, models in `backend/database/main.py`): file events in `file_events`,
focus spans in `desktop_activities` (`type` is `active` or `idle`), media spans in
`media_spans`. All writes go through `backend/activity/intake.py`, which stores times in UTC;
the protocol turns them back into local time. The segment builder fills `segments` and
`contexts` and links every row to its segment (`segment_id`, `context_id`, `assignment_*`); rows
that say nothing about the work (Core's own window, idle spans, switches under 5 s) are marked
with an `assignment_reason` starting `noise:` and are not read again. A focus span's `file_id` is the indexed file
its window showed; a document indexed only after it was opened is linked when it is indexed.
The stand-alone watcher (`python -m backend.fileTrack.main`) records file events the same
way; the stand-alone trackers (`activity.desktop.tracker`, `activity.desktop.media`) only print.
