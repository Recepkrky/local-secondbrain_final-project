# Activity tracking

Records which window is in front and for how long, as **focus spans**: uninterrupted
stretches in one window (same app, window title and document). File events tell what
changed on disk; focus spans tell what the user actually worked on or read.

```bash
python -m backend.activity.desktop.tracker                      # Ctrl+C stops it
python -m backend.activity.desktop.tracker --idle-seconds 20    # shorter idle limit (default 300) for trying it out
```

Each finished span is printed:

```python
{'type': 'focus_span', 'kind': 'active', 'platform': 'macos', 'app_name': 'Preview', 'app_id': 'com.apple.Preview',
 'window_title': 'report.pdf – Page 3 of 12', 'document_path': '/Users/me/Documents/report.pdf',
 'started_at': '2026-10-28T13:31:05+03:00', 'ended_at': '2026-10-28T13:38:17+03:00',
 'duration_seconds': 432, 'end_reason': 'switch'}
```

## Rules (`spans.py`, shared by every platform)

- The window in front is sampled once a second (`POLL_SECONDS`).
- Another app ends the span (`switch`); another title or document in the same app
  ends it too (`title_change`).
- Only standalone spinner symbols are ignored when titles are compared, because some apps animate
  them (the spinner in Claude Code's terminal title: ◐ ◑ ✳). The first title is kept.
  Other changes still count: a resized terminal (`189×14` → `189×45`) or a new unread
  count (`Inbox (6.163)` → `Inbox (6.164)`) starts a new span.
- A window of the same app with neither title nor document (a fullscreen video in
  Safari, a sheet, a popover) continues the span, which keeps its title; if the span
  started untitled, the first window with a title gives it one. On macOS the app's main
  window title is tried first when the focused window has none.
- Brief spans are kept by default.
- No keyboard, mouse or scroll input for 5 minutes (`IDLE_SECONDS` = 300) ends the
  span at the last input (`idle`), and an **idle span** (`kind: "idle"`) starts there for
  the same window. Without input the computer cannot tell reading from being away, so
  this time is kept, marked, rather than dropped or counted as work. The idle span ends
  when input resumes (`resume`) and a new active span starts at that moment, so the
  timeline has no gaps. Every other span is `kind: "active"`.
- A locked screen ends a span (`lock`); samples more than 15 seconds apart mean the
  computer slept, and the span ends at the last sample (`sleep`). Both apply to idle
  spans too.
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
| Idle time, last scroll / key press / click | `CGEventSourceSecondsSinceLastEventType` per event type | none |
| Window under the pointer | window list bounds + pointer position; title via `AXUIElementCopyElementAtPosition` | none (title: Accessibility) |
| Video or call keeps the display awake | `IOPMCopyAssertionsStatus` (`PreventUserIdleDisplaySleep`, as in `pmset -g assertions`) | none |
| Screen lock | `CGSessionCopyCurrentDictionary` | none |

Two cases differ from "the focused window, idle when nothing is typed":

- **Scrolling a background window.** macOS sends scrolling to the window under the
  pointer without focusing it, so you can read a PDF by scrolling while the terminal
  keeps the focus. When the latest input is a scroll (newer than any key press or
  click), the window under the pointer gets the attention, and keeps it while you read
  without input, until the next key press or click. Reading a background window without
  touching it at all cannot be detected.
- **Watching a video.** Video players, presentations and calls ask macOS to keep the
  display awake. While any app does, the user counts as active; after it stops, idle
  time counts from that moment. Music (Spotify, Music) does not keep the display awake
  and does not count. A tool that keeps the display awake on purpose (`caffeinate -d`,
  Amphetamine) also counts as activity.

Window titles need the Accessibility permission for the app that runs Python
(Terminal, iTerm or VS Code while developing): System Settings → Privacy & Security →
Accessibility, then restart tracking. At start macOS shows its permission dialog once
if it is missing. Without it only app names are recorded, and the Accessibility API is
not called (each call would bring the dialog back). Screen Recording is not used.

Measured on a MacBook Air M2: 0.25% of one CPU core and 61 MB RAM while tracking.

## Media (`media.py`, `media_macos.py`)

What Spotify or Music plays, also when their window is in the background, as **media
spans**: one per stretch of a track playing. They are context, separate from focus spans
("listening to X while working on report.pdf").

```bash
python -m backend.activity.desktop.media    # prints each announcement and each finished media span
```

- Both players post a system-wide notification on every play, pause and track change
  (`com.spotify.client.PlaybackStateChanged`, `com.apple.Music.playerInfo`) with the
  title, artist, album and state. Listening needs no permission and costs nothing while
  nothing changes. macOS delivers them only on the main thread's run loop, which is why
  the server reads stdin on a thread and pumps the run loop on the main thread.
- A new track ends the span (`track_change`); pause, stop and quitting the player end it
  (`pause`, `stop`, `quit`; a quit is noticed within a second). The same track announced
  again (seeking) continues it. Short plays are retained. Paused time is not counted.
- A sleep ends it at the last moment before (`sleep`); after waking, a track still
  announced as playing starts a new span, and the next announcement corrects it.
- When a track starts, the server also sends `media.playing` right away and `media.now`
  lists what plays; the span itself is stored when the track ends.
- Players only announce changes: a track already playing when tracking starts is unknown
  until the next play, pause or track change.
- Pausing tracking from the app pauses media too; announcements while paused are not
  recorded but remembered, so resuming picks up the track that is playing.
- Not covered: players in a browser (Spotify Web Player, YouTube Music: their tab title
  appears in focus spans) and other apps (VLC, podcasts). macOS's "Now Playing" interface
  that covers every app (MediaRemote) is private and closed to other apps in recent macOS.
- Linux: the same `MediaTracker` can be fed from MPRIS (D-Bus `PropertiesChanged`).

## Linux window tracking

The integrated recorder starts the tracker on Linux. GNOME on X11 uses the active
window ID, window class and title. Wayland and sessions without X11 support use
active AT-SPI top-level windows where applications expose them. Core checks the
screen lock before reading titles and needs a compatible screen saver service.
GNOME Mutter supplies idle seconds. Without it, unlocked time may include idle
time and the recorder reports a warning. No keystrokes, selections or text fields
are read. Very short switches between one-second samples may be missed.
A span appears in Activity when the window changes, tracking pauses or Core closes.

## Source interface

`tracker.py` imports `macos.py` on macOS and `linux.py` on Linux. A platform module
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
