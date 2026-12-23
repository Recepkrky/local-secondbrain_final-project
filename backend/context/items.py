"""Stage 1: recorded rows -> clean items.

An item is one focused window, one browser capture, or one file event, with the text that gets
embedded (content only, no template words), the rule anchors it carries (project folder, repository,
document, playlist), and the rows it came from. Rows that say nothing about the work are returned
separately as noise, with the reason, so they are not looked at again.
"""
import os
import re
from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any

POINT_SECONDS = 30.0      # weight of a point event (capture, file event) in a segment

CORE_APPS = frozenset({"desktop", "Core", "core"})
NOISE_APPS = frozenset({
    "loginwindow", "Finder", "Denetim Merkezi", "Control Center", "MenuBarAgent", "Etkinlik Monitörü",
    "Activity Monitor", "App Store", "System Settings", "Sistem Ayarları", "Ekran Resmi", "Screenshot",
    "Spotify", "Music", "Müzik",  # player windows; what played comes from media_spans
})
BROWSERS = frozenset({"Google Chrome", "Safari", "Firefox", "Arc", "Brave Browser", "Microsoft Edge", "Chromium"})
TERMINALS = frozenset({"Terminal", "iTerm2", "Warp", "gnome-terminal", "Konsole", "kitty", "Alacritty"})
EDITORS = frozenset({"Antigravity IDE", "Code", "Cursor", "PyCharm", "IntelliJ IDEA", "Xcode", "code"})
GENERIC = frozenset({
    "", "youtube", "new tab", "yeni sekme", "uzantılar", "extensions", "whatsapp", "başlangıç sayfası",
    "start page", "zoom toplantısı", "zoom meeting", "gmail", "new session", "claude", "desktop",
})
SITE_TAILS = ("YouTube", "Gmail", "Claude", "Google Dokümanlar", "Google Docs", "GitHub", "LinkedIn")
NOTICE_TAILS = re.compile(r"\s+-\s+(Ses çalıyor|Audio playing|Yüksek bel.*|High memory.*|Kamera.*|Camera.*)$")
BROWSER_TAIL = re.compile(r"\s+-\s+(Google Chrome|Safari|Firefox|Arc|Brave|Microsoft Edge|Chromium)(\s+-\s+.*)?$")
SPINNER = re.compile(r"[✳✻✽✶✢◐◑◒◓⠀-⣿]\s*")
DIMENSIONS = re.compile(r"^\d+×\d+$")
EMAIL = re.compile(r"\s*-?\s*[\w.+-]+@[\w-]+\.[\w.]+")
FILE_EXT = re.compile(r"\.[A-Za-z0-9]{1,5}$")
HOME = os.path.basename(os.path.expanduser("~"))

Ref = tuple[str, Any]  # (table, row id)


def clean(text: Any) -> str:
    text = str(text or "").replace("‎", "").replace("‪", "").replace("‬", "")
    return re.sub(r"\s+", " ", text).strip()


def page_key(text: str) -> str:
    return re.sub(r"\W+", " ", text.lower()).strip()


def utc(value: datetime) -> datetime:
    return value.replace(tzinfo=timezone.utc) if value.tzinfo is None else value.astimezone(timezone.utc)


@dataclass
class Item:
    start: datetime
    end: datetime
    kind: str                       # span | point
    source: str                     # desktop | browser | file
    app: str
    text: str                       # what gets embedded
    anchors: set[str] = field(default_factory=set)
    refs: list[Ref] = field(default_factory=list)
    label: str = ""                 # for display: site, app, or action
    weak: bool = False              # says nothing about the topic (a shell in the home folder)
    vec: Any = None
    content: dict[str, Any] = field(default_factory=dict, repr=False)
    identity: str = ""
    body_vec: Any = field(default=None, repr=False)

    @property
    def seconds(self) -> float:
        if self.kind == "point":
            return POINT_SECONDS
        return max((self.end - self.start).total_seconds(), 0.0)

    @property
    def web(self) -> bool:
        return self.app in BROWSERS or self.source == "browser"


@dataclass
class Rows:
    """Rows to turn into items. `enrich` holds captures outside the batch that may name a page a
    batch window shows (they add the channel or repository, but are not items themselves)."""
    desktop: list[dict[str, Any]] = field(default_factory=list)   # id, application, window_title, type, started_at, ended_at
    captures: list[dict[str, Any]] = field(default_factory=list)  # id, occurred_at, adapter, type, title, data
    files: list[dict[str, Any]] = field(default_factory=list)     # id, type, path, occurred_at
    enrich: list[dict[str, Any]] = field(default_factory=list)


@dataclass
class Built:
    items: list[Item]
    times: list[tuple[datetime, datetime]]  # when anything was recorded, noise included: it keeps a session open
    noise: dict[Ref, str]


def browser_title(title: str) -> tuple[str, str]:
    title = BROWSER_TAIL.sub("", re.sub(r"^\(\d+\)\s*", "", clean(title)))
    while (stripped := NOTICE_TAILS.sub("", title)) != title:
        title = stripped
    title = EMAIL.sub("", title)
    for site in SITE_TAILS:
        for separator in (" - ", " | "):
            if title.endswith(f"{separator}{site}"):
                return clean(title[: -len(site) - len(separator)]), site
    return title, ""


def terminal_parts(title: str) -> tuple[str, str]:
    """(folder, what runs) of a terminal title such as "core — ✳ fix tests — claude — 120×40"."""
    parts = [clean(SPINNER.sub("", part)) for part in clean(title).split(" — ")]
    if parts and DIMENSIONS.match(parts[-1]):
        parts.pop()
    rest = [part for part in parts[1:] if part and part not in ("-zsh", "zsh", "bash")]
    rest = [re.sub(r"^(caffeinate|python3?|node)\s*◂\s*", "", part).replace(" ▸ git", "") for part in rest]
    return (parts[0] if parts else ""), ", ".join(rest)


def generic_terminal_titles(titles: Iterable[str]) -> frozenset[str]:
    """What runs in a terminal is not a topic when it shows up under several folders (an agent's
    default session name, for example)."""
    folders: dict[str, set[str]] = {}
    for title in titles:
        folder, rest = terminal_parts(title)
        if rest:
            folders.setdefault(rest, set()).add(folder)
    return frozenset(rest for rest, seen in folders.items() if len(seen) >= 2)


def describe_window(app: str, title: str, generic: frozenset[str] = frozenset()) -> tuple[str, set[str], str] | None:
    """Text, rule anchors, and display label of a window; None when it says nothing about the work."""
    title = clean(title)
    if title.casefold() == "select file" and app in {"xdg-desktop-portal-gnome", "Desktop"}:
        return None
    if app in TERMINALS:
        folder, rest = terminal_parts(title)
        if rest in generic:
            rest = ""
        anchors = {f"folder:{folder}"} if folder and folder != HOME else set()
        return (f"{folder}: {rest}" if rest else folder), anchors, "Terminal"
    if app in EDITORS:
        parts = [clean(part) for part in re.split(r" [—-] ", re.sub(r" - Visual Studio Code$", "", title))]
        files = [part for part in parts if FILE_EXT.search(part)]
        folders = [part for part in parts if part not in files and part]
        folder = folders[-1] if folders else ""
        if not folder and not files:
            return None
        return (f"{folder}: {files[0]}" if files and folder else folder or files[0]), \
            ({f"folder:{folder}"} if folder else set()), app
    if app in BROWSERS:
        page, site = browser_title(title)
        if page.lower() in GENERIC or page.lower().startswith(("gelen kutusu", "inbox")):
            return None
        return page, set(), site or app
    page = re.sub(r"\s+[–-]\s+(Sayfa|Page)\s+\d+\s*/\s*\d+$", "", title)
    if page.lower() in GENERIC or page.lower() == app.lower():
        return None
    return page, ({f"doc:{page}"} if FILE_EXT.search(page) else set()), app


def describe_capture(adapter: str, kind: str, title: str, data: dict[str, Any]) -> tuple[str, str, set[str], str]:
    """(text, page title shared with the browser window, anchors, label) of a browser capture."""
    title = clean(title)
    anchors: set[str] = set()
    if adapter == "youtube":
        page = clean(data.get("videoTitle")) or title
        channel = clean(data.get("channelName"))
        playlist = clean(data.get("playlistName"))
        label = {"video_watched": "YouTube", "watch_later_saved": "YouTube, saved to Watch later",
                 "watch_later_removed": "YouTube, removed from Watch later",
                 "playlist_saved": f"YouTube, saved to playlist {playlist}",
                 "playlist_removed": f"YouTube, removed from playlist {playlist}"}.get(kind, "YouTube")
        if playlist and kind.startswith("playlist"):
            anchors.add(f"playlist:{playlist}")
        return (f"{page} — {channel}" if channel else page), page, anchors, label
    if adapter in ("gmail", "outlook"):
        # Outlook's page title is always "Mail - <name> - Outlook": the subject is the item.
        site = "Gmail" if adapter == "gmail" else "Outlook"
        subject = clean(data.get("subject")) or clean(EMAIL.sub("", title))
        return subject, subject, anchors, f"{site}, sent" if kind == "email_send_clicked" else site
    if adapter == "github":
        repository = clean(data.get("repository")) or title
        owner = clean(data.get("owner"))
        return f"{owner}/{repository}".strip("/"), repository, {f"repo:{repository.lower()}"}, "GitHub"
    if adapter in ("arxiv", "medium", "google_docs"):
        page = clean(data.get("title")) or title
        if adapter == "google_docs":
            anchors.add(f"doc:{page}")
        return page, page, anchors, {"arxiv": "arXiv", "medium": "Medium", "google_docs": "Google Docs"}[adapter]
    return title, title, anchors, adapter


def capture_payload(data: Any) -> dict[str, Any]:
    """The adapter's fields inside a stored capture (the whole extension payload)."""
    if not isinstance(data, dict):
        return {}
    inner = data.get("data")
    return inner if isinstance(inner, dict) else data


def build_items(rows: Rows, generic: frozenset[str] = frozenset()) -> Built:
    items: list[Item] = []
    times: list[tuple[datetime, datetime]] = []
    noise: dict[Ref, str] = {}

    for row in rows.desktop:
        ref: Ref = ("desktop_activities", row["id"])
        start = utc(row["started_at"])
        end = utc(row["ended_at"]) if row.get("ended_at") else start
        if row.get("type") == "idle":
            noise[ref] = "idle"
            continue
        times.append((start, end))  # every active row keeps a session open, even Core's own window
        app = clean(row.get("application"))
        app = {"firefox_firefox": "Firefox", "Google-chrome": "Google Chrome", "code_code": "Code",
               "com.mitchellh.ghostty": "Terminal"}.get(app, app)
        point = row.get("ended_at") is None
        if app in CORE_APPS:
            noise[ref] = "Core's own window"
        elif app in NOISE_APPS:
            noise[ref] = "system or player window"
        elif (described := describe_window(app, row.get("window_title") or "", generic)) is None:
            noise[ref] = "title says nothing about the work"
        else:
            text, anchors, label = described
            weak = app in TERMINALS and (text == HOME or text.startswith(f"{HOME}:"))
            items.append(Item(start, end, "point" if point else "span", "desktop", app, text, anchors, [ref], label, weak))
            items[-1].content = row.get("data") or {}

    # Repeated page titles can belong to distinct messages or documents.
    rich: dict[str, list[Item]] = {}
    batch: list[tuple[Item, str]] = []
    for row, in_batch in [*((row, False) for row in rows.enrich), *((row, True) for row in rows.captures)]:
        data = capture_payload(row.get("data"))
        text, page, anchors, label = describe_capture(row["adapter"], row["type"], row.get("title") or "", data)
        moment = utc(row["occurred_at"])
        capture = Item(moment, moment, "point", "browser", row["adapter"], text, anchors,
                       [("browser_captures", row["id"])], label)
        capture.content = data
        if page:
            rich.setdefault(page_key(page), []).append(capture)
        if in_batch:
            batch.append((capture, page_key(page) if page else ""))
    windows = [item for item in items if item.app in BROWSERS]
    original = {id(w): page_key(w.text) for w in windows}
    for window in windows:
        matches = [c for c in rich.get(original[id(window)], []) if window.start <= c.start <= window.end]
        if matches:
            found = min(matches, key=lambda c: c.start)
            window.text, window.label = found.text, found.label
            window.anchors |= found.anchors
            window.content = found.content
    for capture, key in batch:
        times.append((capture.start, capture.end))
        shown = [w for w in windows if key and original[id(w)] == key
                 and w.start <= capture.start <= w.end]
        if shown:
            nearest = min(shown, key=lambda w: capture.start - w.start)
            if len(nearest.refs) > 1 and nearest.content != capture.content:
                # Preserve distinct same-title captures inside a single focus span.
                items.append(capture)
                continue
            nearest.text, nearest.content = capture.text, capture.content
            nearest.label = capture.label
            nearest.anchors |= capture.anchors
            nearest.refs.extend(capture.refs)
        else:
            items.append(capture)

    # File events (indexed, moved, deleted: what the watcher did) are not the user's activity: they
    # neither form segments nor keep a session open. Marked as noise, so each is read only once.
    for row in rows.files:
        noise[("file_events", row["id"])] = "file event"

    items.sort(key=lambda item: item.start)
    times.sort()
    return Built(items, times, noise)
