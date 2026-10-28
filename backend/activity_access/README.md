# Activity tracking

Records which window is in front and for how long, as **focus spans**: uninterrupted
stretches in one window (same app, window title and document). File events tell what
changed on disk; focus spans tell what the user actually worked on or read.

```bash
python -m backend.activity_access.main                      # Ctrl+C stops it
python -m backend.activity_access.main --idle-seconds 20    # shorter idle limit for trying it out
```

Each finished span is printed:

```python
{'type': 'focus_span', 'platform': 'macos', 'app_name': 'Preview', 'app_id': 'com.apple.Preview',
 'window_title': 'report.pdf – Page 3 of 12', 'document_path': '/Users/me/Documents/report.pdf',
 'started_at': '2026-10-28T10:31:05+00:00', 'ended_at': '2026-10-28T10:38:17+00:00',
 'duration_seconds': 432, 'end_reason': 'switch'}
```

## Rules (`spans.py`, shared by every platform)

- The window in front is sampled once a second (`POLL_SECONDS`).
- Another app ends the span (`switch`); another title or document in the same app
  ends it too (`title_change`). A title that changes within the first 3 seconds is
  still settling (a page loading) and replaces the title instead.
- Symbol characters are ignored when titles are compared, because some apps animate
  them (the spinner in Claude Code's terminal title: ◐ ◑ ✳). The first title is kept.
  Other changes still count: a resized terminal (`189×14` → `189×45`) or a new unread
  count (`Inbox (6.163)` → `Inbox (6.164)`) starts a new span.
- Spans shorter than 3 seconds (`MIN_SPAN_SECONDS`) are dropped: alt-tab, passing through.
- No keyboard or mouse input for 120 seconds (`IDLE_SECONDS`) ends the span at the last
  input (`idle`). A locked screen ends it (`lock`); samples more than 15 seconds apart
  mean the computer slept, and the span ends at the last sample (`sleep`).
- macOS locks the screen a few seconds before it sleeps (closing the lid, Apple menu →
  Sleep). A span ended by a lock is held for up to 20 seconds (`LOCK_SLEEP_SECONDS`):
  if the computer sleeps in that time it ends with `sleep`, otherwise it is printed as
  `lock` after 20 seconds or as soon as the screen is unlocked.
- Apps in `EXCLUDED_APPS` (password managers, Keychain Access, the login window) are
  never recorded. Entries match the app id or the app name, ignoring case.
- Ctrl+C or SIGTERM reports the span still open (`shutdown`). Pausing from the app
  (`tracking.pause`, see `backend/server`) ends it with `pause` and stops reading.

## macOS (`macos.py`)

Needs the pyobjc packages in `backend/requirements.txt` (installed only on macOS).

| Data | Source | Permission |
| --- | --- | --- |
| App in front, bundle id | Accessibility (`AXFocusedApplication`), else the window list | none |
| Window title, document path | Accessibility (`AXTitle`, `AXDocument` of the focused window) | Accessibility |
| Idle time | `CGEventSourceSecondsSinceLastEventType` | none |
| Screen lock | `CGSessionCopyCurrentDictionary` | none |

Window titles need the Accessibility permission for the app that runs Python
(Terminal, iTerm or VS Code while developing): System Settings → Privacy & Security →
Accessibility, then restart tracking. At start macOS shows its permission dialog once
if it is missing. Without it only app names are recorded, and the Accessibility API is
not called (each call would bring the dialog back). Screen Recording is not used.

Measured on a MacBook Air M2: 0.25% of one CPU core and 61 MB RAM while tracking.

## Adding a platform (Linux)

`main.py` imports `macos.py` on macOS and `linux.py` on Linux. A platform module
provides:

| Name | Returns |
| --- | --- |
| `PLATFORM` | `"linux"` |
| `get_focus()` | `Focus(app_name, app_id, pid, window_title, document_path)` for the window in front, or `None` |
| `idle_seconds()` | seconds since the last keyboard or mouse input |
| `is_locked()` | `True` while the screen is locked |
| `warnings()` | problems to print once at start, e.g. the accessibility bus is off |

Unknown fields stay `None`. Merging, idle/lock/sleep handling and the exclusion list
come from `spans.py`, so Linux prints the same spans. Tests:
`python -m unittest backend.tests.test_activity -v` (the macOS tests are skipped elsewhere).
