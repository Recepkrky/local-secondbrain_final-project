"""Persistence, validation, feedback, settings, stats, and note saving for 'For you' insights.

All timestamps are stored in SQLite as UTC and formatted on the wire in local time with UTC offset.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone, tzinfo
from hashlib import sha256
import json
from pathlib import Path
import re
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session, sessionmaker

from backend.AI import tools
from backend.database.main import Context, Insight, RuntimeState, Summary
from backend.server.history import local_time
from backend.server import notes as note_store

SETTING_AUTO = "insights.auto"
SETTING_WEB = "insights.web"
MUTE_PREFIX = "insights.mute:"
FAILED_PREFIX = "insights.failed:"
PENDING_WEB_PREFIX = "insights.pending_web:"
LAST_CONTEXT_KEY = "insights.last_context_id"
LAST_DAILY_KEY = "insights.last_daily_date"

DEFAULT_MODEL_LABEL = "gemma-4-e2b"

VALID_STATUSES: tuple[str, ...] = ("new", "needs_approval", "seen", "saved", "dismissed")
VALID_FEEDBACK: tuple[str, ...] = ("useful", "not_useful", "not_now", "mute")


class InsightValidationError(ValueError):
    """Raised when an insights RPC receives invalid or missing parameters."""


def utc(value: datetime) -> datetime:
    return value.replace(tzinfo=timezone.utc) if value.tzinfo is None else value.astimezone(timezone.utc)


def local_tz(override: tzinfo | None = None) -> tzinfo:
    return override if override is not None else datetime.now().astimezone().tzinfo or timezone.utc


def wire_time(value: datetime | None, tz: tzinfo | None = None) -> str | None:
    if value is None:
        return None
    if tz is None:
        return local_time(value)
    return utc(value).astimezone(tz).isoformat(timespec="seconds")


def stable_hash(payload: Any) -> str:
    encoded = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False, default=str)
    return sha256(encoded.encode("utf-8")).hexdigest()


def _validate_id(value: Any, name: str = "id") -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        raise InsightValidationError(f"{name} must be a positive whole number")
    return value


def _validate_bool(value: Any, name: str) -> bool:
    if type(value) is not bool:
        raise InsightValidationError(f"{name} must be true or false")
    return value


def _setting_bool(db: Session, key: str, default: bool) -> bool:
    row = db.get(RuntimeState, key)
    if row is None or type(row.value) is not bool:
        return default
    return row.value


# --- Citation validation shared by memory.py and plan.py ---

# "[1]", "[1, 2]", and the "(source 1)" / "(sources 4, 5)" forms the model also writes.
INLINE_CITE_RE = re.compile(
    r"\s*(?:\[(?:\d+(?:\s*,\s*\d+)*)\]|\((?:sources?\s*\d+(?:\s*(?:,|and)\s*(?:sources?\s*)?\d+)*)\))",
    re.IGNORECASE,
)


def _strip_inline_citations(text: str) -> str:
    cleaned = INLINE_CITE_RE.sub("", text)
    # Commas left between removed citations ("extensions (source 2), (source 3).")
    cleaned = re.sub(r"(?:\s*,)+(?=\s*(?:[.;:!?]|$))", "", cleaned)
    cleaned = re.sub(r",(?:\s*,)+", ",", cleaned)
    # Collapse any double space left before punctuation.
    cleaned = re.sub(r"\s+([.,;:!?])", r"\1", cleaned)
    return " ".join(cleaned.split()).strip()


def validate_sentences(
    sentences: list[Any],
    source_count: int,
    *,
    max_sentences: int = 4,
    max_sentence_chars: int = 400,
) -> tuple[list[dict[str, Any]], dict[str, int]]:
    """Drop out-of-range source indices and drop any sentence left with no valid sources."""
    valid: list[dict[str, Any]] = []
    dropped_sources = 0
    dropped_sentences = 0

    for raw in sentences[:max_sentences]:
        if isinstance(raw, dict):
            raw_text = str(raw.get("text") or "").strip()[:max_sentence_chars]
            raw_sources = raw.get("sources") or []
        else:
            raw_text = str(getattr(raw, "text", "") or "").strip()[:max_sentence_chars]
            raw_sources = getattr(raw, "sources", []) or []

        text = _strip_inline_citations(raw_text)[:max_sentence_chars]
        if not text:
            dropped_sentences += 1
            continue

        clean_sources: list[int] = []
        seen: set[int] = set()
        for num in raw_sources:
            if isinstance(num, int) and not isinstance(num, bool) and 1 <= num <= source_count:
                if num not in seen:
                    seen.add(num)
                    clean_sources.append(num)
            else:
                dropped_sources += 1

        if not clean_sources:
            dropped_sentences += 1
            continue
        valid.append({"text": text, "sources": clean_sources})

    return valid, {
        "dropped_sources": dropped_sources,
        "dropped_sentences": dropped_sentences,
    }


def format_cited_text(sentences: list[dict[str, Any]], max_chars: int = 1200) -> str:
    parts: list[str] = []
    for entry in sentences:
        text = str(entry.get("text") or "").strip()
        nums = [n for n in (entry.get("sources") or []) if isinstance(n, int)]
        if not text:
            continue
        tags = "".join(f"[{n}]" for n in nums)
        parts.append(f"{text} {tags}".strip() if tags else text)
    return " ".join(parts).strip()[:max_chars]


# --- Settings ---

def get_settings(sessions: sessionmaker[Session]) -> dict[str, bool]:
    with sessions() as db:
        return {
            "auto": _setting_bool(db, SETTING_AUTO, True),
            "web": _setting_bool(db, SETTING_WEB, False),
        }


def set_settings(sessions: sessionmaker[Session], params: dict[str, Any]) -> dict[str, bool]:
    updates: dict[str, bool] = {}
    if "auto" in params:
        updates[SETTING_AUTO] = _validate_bool(params["auto"], "auto")
    if "web" in params:
        updates[SETTING_WEB] = _validate_bool(params["web"], "web")
    if not updates:
        raise InsightValidationError("Provide auto and/or web")
    with sessions.begin() as db:
        for key, value in updates.items():
            db.merge(RuntimeState(key=key, value=value))
    return get_settings(sessions)


# --- Mute, failures, pending web state ---

def mute_key(context_id: int | None, signal: str) -> str:
    cid = context_id if context_id is not None else 0
    return f"{MUTE_PREFIX}{cid}:{signal}"


def is_muted(db: Session, context_id: int | None, signal: str) -> bool:
    return db.get(RuntimeState, mute_key(context_id, signal)) is not None


def set_muted(db: Session, context_id: int | None, signal: str, stamp: datetime) -> None:
    db.merge(RuntimeState(
        key=mute_key(context_id, signal),
        value={
            "contextId": context_id,
            "signal": signal,
            "at": utc(stamp).isoformat(timespec="seconds"),
        },
    ))


def failed_key(dedupe_key: str) -> str:
    return f"{FAILED_PREFIX}{dedupe_key}"


def is_failed_same_input(db: Session, dedupe_key: str, input_hash: str) -> bool:
    row = db.get(RuntimeState, failed_key(dedupe_key))
    if row is None or not isinstance(row.value, dict):
        return False
    return row.value.get("inputHash") == input_hash


def record_failure(db: Session, dedupe_key: str, input_hash: str, error: str, stamp: datetime) -> None:
    db.merge(RuntimeState(
        key=failed_key(dedupe_key),
        value={
            "inputHash": input_hash,
            "error": str(error)[:240],
            "at": utc(stamp).isoformat(timespec="seconds"),
        },
    ))


def failed_recently(db: Session, dedupe_key: str, now: datetime, within: timedelta) -> bool:
    """A failed or skipped attempt for this key, whatever its input: the input of a live context
    changes every few minutes, so input-hash equality alone does not stop repeated attempts."""
    row = db.get(RuntimeState, failed_key(dedupe_key))
    if row is None or not isinstance(row.value, dict) or not row.value.get("at"):
        return False
    try:
        at = datetime.fromisoformat(str(row.value["at"]))
    except ValueError:
        return False
    return utc(now) - utc(at) < within


def attempts_since(db: Session, since: datetime) -> int:
    """Planner attempts since `since`: cards created plus failed or skipped attempts."""
    created = int(db.scalar(select(func.count()).select_from(Insight).where(Insight.created_at >= utc(since))) or 0)
    failed = 0
    for value in db.scalars(select(RuntimeState.value).where(RuntimeState.key.like(f"{FAILED_PREFIX}%"))):
        try:
            if isinstance(value, dict) and utc(datetime.fromisoformat(str(value.get("at")))) >= utc(since):
                failed += 1
        except (TypeError, ValueError):
            continue
    return created + failed


def clear_failure(db: Session, dedupe_key: str) -> None:
    row = db.get(RuntimeState, failed_key(dedupe_key))
    if row is not None:
        db.delete(row)


def pending_web_key(insight_id: int) -> str:
    return f"{PENDING_WEB_PREFIX}{insight_id}"


def save_pending_web(db: Session, insight_id: int, data: dict[str, Any]) -> None:
    db.merge(RuntimeState(key=pending_web_key(insight_id), value=data))


def load_pending_web(db: Session, insight_id: int) -> dict[str, Any] | None:
    row = db.get(RuntimeState, pending_web_key(insight_id))
    return dict(row.value) if row is not None and isinstance(row.value, dict) else None


def delete_pending_web(db: Session, insight_id: int) -> None:
    row = db.get(RuntimeState, pending_web_key(insight_id))
    if row is not None:
        db.delete(row)


def configured_web_provider() -> str | None:
    try:
        _, provider = tools.search_provider()
        return provider
    except ValueError:
        return None


# --- Serialization ---

def summary_dict(row: Summary, tz: tzinfo | None = None) -> dict[str, Any]:
    return {
        "id": row.id,
        "scope": row.scope,
        "refId": row.ref_id,
        "text": row.text,
        "sources": row.sources or [],
        "inputHash": row.input_hash,
        "model": row.model,
        "createdAt": wire_time(row.created_at, tz),
        "updatedAt": wire_time(row.updated_at, tz),
    }


def insight_dict(
    row: Insight,
    *,
    context_name: str | None = None,
    web_provider: str | None = None,
    tz: tzinfo | None = None,
) -> dict[str, Any]:
    return {
        "id": row.id,
        "contextId": row.context_id,
        "contextName": context_name,
        "signal": row.signal,
        "need": row.need,
        "why": row.why,
        "title": row.title,
        "body": row.body or [],
        "sources": row.sources or [],
        "webQuery": row.web_query,
        "webProvider": web_provider,
        "status": row.status,
        "feedback": row.feedback,
        "feedbackAt": wire_time(row.feedback_at, tz),
        "noteId": row.note_id,
        "dedupeKey": row.dedupe_key,
        "model": row.model,
        "createdAt": wire_time(row.created_at, tz),
        "updatedAt": wire_time(row.updated_at, tz),
    }


def _enrich_insight(db: Session, row: Insight, tz: tzinfo | None = None) -> dict[str, Any]:
    ctx_name: str | None = None
    if row.context_id is not None:
        ctx = db.get(Context, row.context_id)
        if ctx is not None:
            ctx_name = ctx.name
    provider: str | None = None
    if row.web_query:
        pending = load_pending_web(db, row.id)
        if pending and isinstance(pending.get("provider"), str):
            provider = pending["provider"]
        else:
            provider = configured_web_provider()
    return insight_dict(row, context_name=ctx_name, web_provider=provider, tz=tz)


# --- Queries & mutations ---

def list_insights(
    sessions: sessionmaker[Session],
    params: dict[str, Any],
    *,
    tz: tzinfo | None = None,
) -> dict[str, Any]:
    raw_status = params.get("status")
    statuses: list[str] | None = None
    if raw_status is not None:
        if isinstance(raw_status, str):
            if raw_status not in VALID_STATUSES:
                raise InsightValidationError(f"status must be one of {', '.join(VALID_STATUSES)}")
            statuses = [raw_status]
        elif isinstance(raw_status, list) and all(isinstance(s, str) and s in VALID_STATUSES for s in raw_status):
            statuses = list(dict.fromkeys(raw_status))
        else:
            raise InsightValidationError(f"status must be one of {', '.join(VALID_STATUSES)}")

    context_id = _validate_id(params["contextId"], "contextId") if params.get("contextId") is not None else None

    raw_limit = params.get("limit", 50)
    if isinstance(raw_limit, bool) or not isinstance(raw_limit, int) or not 1 <= raw_limit <= 200:
        raise InsightValidationError("limit must be an integer between 1 and 200")
    raw_offset = params.get("offset", 0)
    if isinstance(raw_offset, bool) or not isinstance(raw_offset, int) or raw_offset < 0:
        raise InsightValidationError("offset must be a non-negative integer")

    with sessions() as db:
        web_enabled = _setting_bool(db, SETTING_WEB, False)
        query = select(Insight)
        count_query = select(func.count()).select_from(Insight)

        if statuses is not None:
            effective = [s for s in statuses if web_enabled or s != "needs_approval"]
            if not effective:
                return {"insights": [], "total": 0}
            query = query.where(Insight.status.in_(effective))
            count_query = count_query.where(Insight.status.in_(effective))
        elif not web_enabled:
            query = query.where(Insight.status != "needs_approval")
            count_query = count_query.where(Insight.status != "needs_approval")

        if context_id is not None:
            query = query.where(Insight.context_id == context_id)
            count_query = count_query.where(Insight.context_id == context_id)

        total = int(db.scalar(count_query) or 0)
        rows = list(db.scalars(
            query.order_by(Insight.created_at.desc(), Insight.id.desc())
            .limit(raw_limit).offset(raw_offset)
        ))
        items = [_enrich_insight(db, row, tz=tz) for row in rows]
        return {"insights": items, "total": total}


def set_feedback(
    sessions: sessionmaker[Session],
    params: dict[str, Any],
    *,
    now: datetime | None = None,
    tz: tzinfo | None = None,
) -> dict[str, Any]:
    insight_id = _validate_id(params.get("id"))
    value = params.get("value")
    if not isinstance(value, str) or value not in VALID_FEEDBACK:
        raise InsightValidationError(f"value must be one of {', '.join(VALID_FEEDBACK)}")
    stamp = utc(now or datetime.now(timezone.utc))

    with sessions.begin() as db:
        row = db.get(Insight, insight_id)
        if row is None:
            raise InsightValidationError(f"Unknown insight {insight_id}")
        muted = False
        if value == "mute":
            set_muted(db, row.context_id, row.signal, stamp)
            row.status = "dismissed"
            row.updated_at = stamp
            delete_pending_web(db, row.id)
            muted = True
        else:
            row.feedback = value
            row.feedback_at = stamp
            row.updated_at = stamp
            if value in ("not_now", "not_useful"):
                row.status = "dismissed"
                delete_pending_web(db, row.id)
            elif row.status == "new":
                row.status = "seen"
        db.flush()
        return {"insight": _enrich_insight(db, row, tz=tz), "muted": muted}


def dismiss_insight(
    sessions: sessionmaker[Session],
    params: dict[str, Any],
    *,
    now: datetime | None = None,
    tz: tzinfo | None = None,
) -> dict[str, Any]:
    insight_id = _validate_id(params.get("id"))
    stamp = utc(now or datetime.now(timezone.utc))

    with sessions.begin() as db:
        row = db.get(Insight, insight_id)
        if row is None:
            raise InsightValidationError(f"Unknown insight {insight_id}")
        row.status = "dismissed"
        row.updated_at = stamp
        delete_pending_web(db, row.id)
        db.flush()
        return {"insight": _enrich_insight(db, row, tz=tz)}


def _safe_note_title(title: str, fallback_id: int) -> str:
    cleaned = re.sub(r'[/\\\x00-\x1f]', "-", title).strip()
    cleaned = re.sub(r"^[.#~]+", "", cleaned).strip()
    if not cleaned:
        cleaned = f"For you {fallback_id}"
    # Keep plenty of headroom under the 255-byte filename limit (accounting for .note.md + suffix).
    while len(cleaned.encode("utf-8")) > 200:
        cleaned = cleaned[:-1].rstrip()
    return cleaned or f"For you {fallback_id}"


def _format_insight_note_body(row: Insight, context_name: str | None) -> str:
    lines: list[str] = []
    meta_parts = [part for part in (context_name, row.why) if part]
    if meta_parts:
        lines.append("> " + " — ".join(meta_parts))
        lines.append("")

    for entry in row.body or []:
        if not isinstance(entry, dict):
            continue
        text = str(entry.get("text") or "").strip()
        nums = [n for n in (entry.get("sources") or []) if isinstance(n, int)]
        if not text:
            continue
        tags = "".join(f"[{n}]" for n in nums)
        lines.append(f"{text} {tags}".strip() if tags else text)
        lines.append("")

    sources = row.sources or []
    if sources:
        lines.append("## Sources")
        for idx, src in enumerate(sources, 1):
            if not isinstance(src, dict):
                continue
            num = src.get("number") if isinstance(src.get("number"), int) else idx
            label = str(src.get("title") or src.get("path") or src.get("url") or f"{src.get('table', 'source')} #{src.get('id', num)}")
            ref = src.get("url") or src.get("path")
            if ref and ref != label:
                lines.append(f"{num}. {label} ({ref})")
            else:
                lines.append(f"{num}. {label}")
    return "\n".join(lines).strip() + "\n"


def save_insight_as_note(
    sessions: sessionmaker[Session],
    notes_root: Path,
    params: dict[str, Any],
    *,
    now: datetime | None = None,
    tz: tzinfo | None = None,
) -> dict[str, Any]:
    insight_id = _validate_id(params.get("id"))
    stamp = utc(now or datetime.now(timezone.utc))

    with sessions() as db:
        row = db.get(Insight, insight_id)
        if row is None:
            raise InsightValidationError(f"Unknown insight {insight_id}")
        if row.status == "needs_approval":
            raise InsightValidationError("Approve web search before saving this card as a note")
        ctx_name = None
        if row.context_id is not None:
            ctx = db.get(Context, row.context_id)
            if ctx is not None:
                ctx_name = ctx.name
        base_title = _safe_note_title(row.title, row.id)
        body = _format_insight_note_body(row, ctx_name)
        existing_note_id = row.note_id

    # Save through backend/server/notes.py outside our transaction so its own session lock commits cleanly.
    saved_note: dict[str, Any] | None = None
    candidates = [base_title, f"{base_title} ({insight_id})", f"{base_title} ({insight_id}-{int(stamp.timestamp())})"]
    last_error: Exception | None = None
    for candidate_title in candidates:
        note_params: dict[str, Any] = {
            "title": candidate_title,
            "format": "md",
            "body": body,
            "category": "Research",
            "pinned": False,
            "takeaways": [],
        }
        if existing_note_id and f"{candidate_title}.note.md" == existing_note_id:
            existing_path = notes_root.resolve() / existing_note_id
            if existing_path.is_file():
                data, _ = note_store.read_file(existing_path)
                note_params["id"] = existing_note_id
                note_params["version"] = note_store.digest(data)
        try:
            saved_note = note_store.handle(notes_root, sessions, "save", note_params)
            break
        except ValueError as error:
            last_error = error
            if "already exists" in str(error).lower():
                continue
            raise InsightValidationError(str(error)) from error
        except OSError as error:
            raise InsightValidationError(str(error)) from error

    if saved_note is None:
        raise InsightValidationError(str(last_error or "Could not save note"))

    with sessions.begin() as db:
        row = db.get(Insight, insight_id)
        if row is None:
            raise InsightValidationError(f"Unknown insight {insight_id}")
        row.note_id = saved_note["id"]
        row.status = "saved"
        row.updated_at = stamp
        db.flush()
        return {"insight": _enrich_insight(db, row, tz=tz), "note": saved_note}


def get_stats(sessions: sessionmaker[Session]) -> dict[str, Any]:
    with sessions() as db:
        rows = list(db.scalars(select(Insight)))
        by_signal: dict[str, dict[str, int]] = {}
        by_feedback: dict[str, int] = {"useful": 0, "not_useful": 0, "not_now": 0, "none": 0}
        by_status: dict[str, int] = {status: 0 for status in VALID_STATUSES}

        for row in rows:
            sig = by_signal.setdefault(row.signal, {
                "total": 0, "useful": 0, "not_useful": 0, "not_now": 0,
                "saved": 0, "dismissed": 0, "needs_approval": 0,
            })
            sig["total"] += 1
            if row.feedback in ("useful", "not_useful", "not_now"):
                sig[row.feedback] += 1
                by_feedback[row.feedback] += 1
            else:
                by_feedback["none"] += 1
            if row.status in ("saved", "dismissed", "needs_approval"):
                sig[row.status] += 1
            by_status[row.status] = by_status.get(row.status, 0) + 1

        seg_summaries = int(db.scalar(
            select(func.count()).select_from(Summary).where(Summary.scope == "segment")
        ) or 0)
        ctx_summaries = int(db.scalar(
            select(func.count()).select_from(Summary).where(Summary.scope == "context")
        ) or 0)
        return {
            "total": len(rows),
            "bySignal": by_signal,
            "byFeedback": by_feedback,
            "byStatus": by_status,
            "summaries": {"segment": seg_summaries, "context": ctx_summaries},
        }


def feedback_examples(db: Session, limit: int = 3) -> dict[str, list[str]]:
    useful = [
        title for title in db.scalars(
            select(Insight.title)
            .where(Insight.feedback == "useful")
            .order_by(Insight.feedback_at.desc(), Insight.id.desc())
            .limit(limit)
        )
    ]
    not_useful = [
        title for title in db.scalars(
            select(Insight.title)
            .where(Insight.feedback == "not_useful")
            .order_by(Insight.feedback_at.desc(), Insight.id.desc())
            .limit(limit)
        )
    ]
    return {"useful": useful, "notUseful": not_useful}


def summary_map(sessions: sessionmaker[Session], scope: str, ref_ids: list[int]) -> dict[int, str]:
    """Helper for attaching memory summaries to context/segment listings."""
    if not ref_ids:
        return {}
    with sessions() as db:
        rows = db.execute(
            select(Summary.ref_id, Summary.text)
            .where(Summary.scope == scope, Summary.ref_id.in_(ref_ids))
        ).all()
        return {int(ref_id): text for ref_id, text in rows}
