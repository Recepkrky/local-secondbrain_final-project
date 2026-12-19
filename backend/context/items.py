"""Processing copies of source observations. Original titles and payloads remain in source tables."""
import json
from hashlib import sha256
from urllib.parse import urldefrag
import os
import re
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any

POINT_SECONDS = 0.0  # instantaneous evidence has no measured duration
NON_SEMANTIC = {"idle", "heartbeat", "collector.heartbeat", "collector.status", "collector.error", "status"}

BROWSERS = frozenset({"Google Chrome", "Safari", "Firefox", "Arc", "Brave Browser", "Microsoft Edge", "Chromium"})
TERMINALS = frozenset({"Terminal", "iTerm2", "Warp", "gnome-terminal", "Konsole", "kitty", "Alacritty"})
EDITORS = frozenset({"Antigravity IDE", "Code", "Cursor", "PyCharm", "IntelliJ IDEA", "Xcode", "code"})
GENERIC = frozenset({
    "", "youtube", "new tab", "yeni sekme", "uzantılar", "extensions", "whatsapp", "başlangıç sayfası",
    "start page", "zoom toplantısı", "zoom meeting", "gmail", "new session", "claude", "desktop",
})
SITE_TAILS = ("YouTube", "Gmail", "Claude", "Google Dokümanlar", "Google Docs", "GitHub", "LinkedIn")
NOTICE_TAILS = re.compile(r"\s+-\s+(Ses çalıyor|Audio playing|Kamera kullanımda|Camera in use)$")
BROWSER_TAIL = re.compile(r"\s+-\s+(Google Chrome|Safari|Firefox|Arc|Brave|Microsoft Edge|Chromium)$")
SPINNER = re.compile(r"^([✳✻✽✶✢◐◑◒◓])\s+")
DIMENSIONS = re.compile(r"^\d+×\d+$")
FILE_EXT = re.compile(r"\.[A-Za-z0-9]{1,5}$")
HOME = os.path.basename(os.path.expanduser("~"))

Ref = tuple[str, Any]  # (table, row id)


def clean(text: Any) -> str:
    text = str(text or "").replace("‎", "").replace("‪", "").replace("‬", "")
    return re.sub(r"\s+", " ", text).strip()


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
    identity: str = ""

    @property
    def seconds(self) -> float:
        if self.kind == "point":
            return POINT_SECONDS
        return max((self.end - self.start).total_seconds(), 0.0)

@dataclass
class Rows:
    desktop: list[dict[str, Any]] = field(default_factory=list)   # id, application, window_title, type, started_at, ended_at
    captures: list[dict[str, Any]] = field(default_factory=list)  # id, occurred_at, adapter, type, title, data
    files: list[dict[str, Any]] = field(default_factory=list)     # id, type, path, occurred_at


@dataclass
class Built:
    items: list[Item]
    noise: dict[Ref, str]


def browser_title(title: str) -> tuple[str, str]:
    title = BROWSER_TAIL.sub("", re.sub(r"^\(\d+\)\s*", "", clean(title)))
    while (stripped := NOTICE_TAILS.sub("", title)) != title:
        title = stripped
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
    rest = [part for part in parts[1:] if part]
    return (parts[0] if parts else ""), ", ".join(rest)


def describe_window(app: str, title: str) -> tuple[str, set[str], str]:
    """Description, resource references and label for a focused window."""
    title = clean(title)
    if app in TERMINALS:
        folder, rest = terminal_parts(title)
        anchors = {f"folder:{folder}"} if folder and folder != HOME else set()
        return (f"{folder}: {rest}" if rest else folder), anchors, "Terminal"
    if app in EDITORS:
        parts = [clean(part) for part in title.split(" — ")]
        if len(parts) == 2 and FILE_EXT.search(parts[0]):
            return f"{parts[1]}: {parts[0]}", {f"folder:{parts[1]}"}, app
        return title, set(), app
    if app in BROWSERS:
        page, site = browser_title(title)
        return page, set(), site or app
    page = re.sub(r"\s+[–-]\s+(Sayfa|Page)\s+\d+\s*/\s*\d+$", "", title)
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
    if adapter == "gmail":
        subject = clean(data.get("subject")) or title
        return subject, subject, anchors, "Gmail, sent" if kind == "email_send_clicked" else "Gmail"
    if adapter == "github":
        repository = clean(data.get("repository")) or title
        owner = clean(data.get("owner"))
        repo = f"{owner}/{repository}".strip("/")
        return repo, repository, {f"repo:{repo.lower()}"}, "GitHub"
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


def empty_desktop_focus(row: dict[str, Any]) -> bool:
    """Only drop the bare desktop surface. Unknown payload fields may carry content."""
    data = row.get("data") or {}
    return (
        row.get("type") == "active"
        and clean(row.get("application")).casefold() == "desktop"
        and clean(row.get("window_title")).casefold() in {"", "desktop"}
        and row.get("file_id") is None
        and data.get("kind") in (None, "focus_span")
        and clean(data.get("app_id")).casefold() in {"", "desktop"}
        and not data.get("document_path")
        and data.keys() <= {"kind", "app_id", "document_path", "end_reason"}
    )


def build_items(rows: Rows) -> Built:
    items, noise = [], {}

    def add(table, row, start, end, app, source, description, resource, payload=None):
        ref = (table, row["id"])
        kind = row.get("type", "")
        if kind in NON_SEMANTIC:
            noise[ref] = kind
            return
        text, resources, label = description
        if resource:
            resources.add(resource)
        weak = text.casefold() in GENERIC or text.casefold() in {app.casefold(), "untitled", HOME.casefold()}
        digest = sha256(json.dumps([source, kind, app, resource, text, payload], sort_keys=True,
                                  ensure_ascii=False).encode()).hexdigest()
        items.append(Item(utc(start), utc(end or start), "span" if end else "point", source, app,
                          text or label or kind, resources, [ref], label, weak, identity=digest))

    for row in rows.desktop:
        if empty_desktop_focus(row):
            noise[("desktop_activities", row["id"])] = "empty desktop focus"
            continue
        app = clean(row.get("application"))
        path = (row.get("data") or {}).get("document_path")
        add("desktop_activities", row, row["started_at"], row.get("ended_at"), app, "desktop",
            describe_window(app, row.get("window_title") or ""), f"path:{path}" if path else "")
    for row in rows.captures:
        original = row.get("data") or {}
        data = capture_payload(original)
        kind = original.get("type", row["type"])
        title = original.get("title", row.get("title", ""))
        text, _, resources, label = describe_capture(row["adapter"], kind, title, data)
        url = original.get("url") or row.get("url")
        if url:
            resources.add("url:" + urldefrag(url)[0])
        for field in ("repositoryId", "documentId", "videoId", "messageId"):
            if data.get(field):
                resources.add(f"{field}:{data[field]}")
        resource = original.get("itemId") or row.get("resource_id") or row["id"]
        add("browser_captures", row, row["occurred_at"], None, row["adapter"], "browser",
            (text, resources, label), f"browser:{resource}", data)
    for row in rows.files:
        path = row.get("path") or ""
        add("file_events", row, row["occurred_at"], None, "file", "file",
            (os.path.basename(path), set(), f"file {row['type']}"), f"path:{path}")
    # Prefer the browser payload only for an exact page-title match during
    # the captured focus span. Keep the duration and both source references.
    removed = set()
    for window in items:
        if window.source != "desktop" or window.app not in BROWSERS or window.weak:
            continue
        matches = [page for page in items if page.source == "browser"
                   and window.start <= page.start <= window.end
                   and clean(page.text).casefold() == clean(window.text).casefold()]
        if len(matches) == 1:
            page = matches[0]
            page.refs.extend(window.refs)
            page.start, page.end, page.kind = window.start, window.end, "span"
            page.anchors.update(window.anchors)
            removed.add(id(window))
    items = [item for item in items if id(item) not in removed]
    items.sort(key=lambda item: item.start)
    return Built(items, noise)
