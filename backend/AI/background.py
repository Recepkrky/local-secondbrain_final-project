"""Index-triggered link validation and scheduled, local-only recap drafts."""
from datetime import datetime, timedelta, timezone
from hashlib import sha256
from pathlib import Path

from pydantic import Field
from sqlalchemy import delete, func, select

from backend.AI.tools import Strict, structured
from backend.database.main import (BrowserCaptureRecord, Chunk, DesktopActivity, File, FileEvent, Link,
                                   LinkRequest, Recap, RuntimeState, Segment)
from backend.fileTrack.pipeline import hash_file


class Validation(Strict):
    candidate: int = Field(ge=0, le=3)
    explanation: str = Field(max_length=300)
    source_quote: str = Field(max_length=200)
    target_quote: str = Field(max_length=200)


def edge(db, a, b):
    return db.get(Link, (a, b)) or db.get(Link, (b, a))


def passages(searcher, db, file_id, digest):
    """Reconstruct saved file vectors, then pick opposing files' closest supporting chunks."""
    store = searcher.embeddings
    store.reload()
    if not store.contains(file_id, digest) or not store.records[str(file_id)]["chunk_ids"]:
        return []
    vector = store.file_index.reconstruct(file_id)
    scores, ids = store.file_index.search(vector[None, :], min(12, store.file_index.ntotal))
    pairs, cache = [], {}
    source = db.get(File, file_id)
    if not source or source.hash != digest or source.index_status != "indexed":
        return []
    for score, other in zip(scores[0], ids[0]):
        other = int(other)
        if other == file_id or score < .60:
            continue
        target = db.get(File, other)
        if not target or target.index_status != "indexed" or not store.contains(other, target.hash):
            continue
        prior = edge(db, file_id, other)
        if prior and (prior.decision != "suggested" or
                      {prior.source_id: prior.source_hash, prior.target_id: prior.target_hash}
                      == {file_id: digest, other: target.hash}):
            continue
        pair = []
        for file, against in [(source, store.file_index.reconstruct(other)), (target, vector)]:
            candidates = store.records[str(file.id)]["chunk_ids"]
            best = max(candidates, key=lambda cid: float(store.chunk_index.reconstruct(cid) @ against))
            chunk = db.get(Chunk, best)
            if not chunk or chunk.file_id != file.id:
                break
            text = searcher._read_chunk(file, chunk, cache)
            if not text:
                break
            pair.append(dict(id=file.id, digest=file.hash, chunk=best, text=text[:640]))
        if len(pair) == 2:
            pairs.append(pair)
            if len(pairs) == 3:
                break
    return pairs


def link(job, sessions, searcher, file_id, digest, generate=structured):
    job.check("Retrieving related passages")
    with sessions() as db:
        pairs = passages(searcher, db, file_id, digest)
    selected = None
    if pairs:
        job.check("Checking file relationship")
        response = generate(
            "Choose the strongest specific, useful relationship between two passages in a pair. "
            "Shared words alone are insufficient. Return candidate (1-based pair number or 0 for none), "
            "explanation (one sentence under 24 words describing what one passage adds to the other). "
            "Never claim a detail appears in both unless directly supported. "
            "Use source_quote and target_quote (exact 3-8 word excerpts), empty strings when none.",
            [[side["text"] for side in pair] for pair in pairs], Validation, tokens=144)
        if response.candidate:
            if response.candidate > len(pairs) or len(response.explanation) < 12:
                raise ValueError("Invalid link proposal")
            selected = pairs[response.candidate-1]
            for quote, side in zip([response.source_quote, response.target_quote], selected):
                if len(quote) < 5 or quote not in side["text"]:
                    raise ValueError("Missing supporting passage")
    job.check("Checking source versions")
    if selected:
        with sessions() as db:
            for side in selected:
                file = db.get(File, side["id"])
                if not file or hash_file(Path(file.path)) != side["digest"]:
                    return False
    job.check()
    with sessions.begin() as db:
        db.connection().exec_driver_sql("BEGIN IMMEDIATE")
        if selected:
            a, b = selected
            for side in selected:
                file = db.get(File, side["id"])
                chunk = db.get(Chunk, side["chunk"])
                if (not file or file.hash != side["digest"] or file.index_status != "indexed"
                        or not chunk or chunk.file_id != file.id):
                    return False
            prior = edge(db, a["id"], b["id"])
            if not prior or prior.decision == "suggested":
                if prior and prior.source_id != a["id"]:
                    a, b = b, a
                db.merge(Link(source_id=a["id"], target_id=b["id"], decision="suggested",
                              explanation=response.explanation, source_hash=a["digest"], target_hash=b["digest"],
                              source_chunk=a["chunk"], target_chunk=b["chunk"]))
        db.execute(delete(LinkRequest).where(LinkRequest.file_id == file_id, LinkRequest.digest == digest))
    return bool(selected)


class Draft(Strict):
    text: str = Field(max_length=640)
    citations: list[int] = Field(max_length=8)


def enabled(db):
    state = db.get(RuntimeState, "recaps")
    return bool(state and state.value)


def assist(job, sessions, now=None, generate=structured):
    job.check("Checking for new work")
    now = now or datetime.now(timezone.utc)
    with sessions() as db:
        if not enabled(db):
            return
        last = db.scalar(select(Recap).order_by(Recap.id.desc()).limit(1))
        since = max(now - timedelta(hours=2), last.created_at.replace(tzinfo=timezone.utc) if last else
                    now - timedelta(hours=2))
        # The segments worked on since then (backend/context), newest first: each one's title and
        # up to three of its recorded rows as provenance.
        recent = []
        for model, moment in ((DesktopActivity, func.coalesce(DesktopActivity.ended_at, DesktopActivity.started_at)),
                              (BrowserCaptureRecord, BrowserCaptureRecord.occurred_at),
                              (FileEvent, FileEvent.occurred_at)):
            recent += [(at, model.__tablename__, key, segment_id) for key, segment_id, at in db.execute(
                select(model.id, model.segment_id, moment)
                .where(model.segment_id.is_not(None), moment > since, moment <= now))]
        sources = {}
        for _, table, key, segment_id in sorted(recent, key=lambda entry: entry[0], reverse=True):
            if segment_id not in sources:
                segment = db.get(Segment, segment_id) if len(sources) < 8 else None
                if segment is None or not segment.title:
                    continue
                sources[segment_id] = dict(segment=segment_id, refs=[], text=segment.title[:200])
            if len(sources[segment_id]["refs"]) < 3:
                sources[segment_id]["refs"].append([table, key])
        if not sources:
            return
        fingerprint = sha256("\0".join(sorted(f"{s['segment']}:{s['text']}" for s in sources.values())).encode()).hexdigest()
        if db.scalar(select(Recap.id).where(Recap.fingerprint == fingerprint)):
            return
        previous = last.text if last else ""
    evidence = list(sources.values())
    job.check("Drafting local recap")
    response = generate("Suggest one useful next step or recap grounded in the activity titles. "
                        "Phrase it as a question about only the named topics. "
                        "Avoid assuming any other resources, code, environment, completion, commitments or deadlines. "
                        "Never repeat the previous draft. "
                        "Return text and citations (1-based activity numbers). If little value, return empty text and [].",
                        dict(previous=previous, activities=[dict(number=i, **r) for i, r in enumerate(evidence, 1)]), Draft)
    job.check()
    if not response.text or response.text == previous:
        return
    if not response.citations or any(not 1 <= i <= len(evidence) for i in response.citations):
        raise ValueError("Invalid recap citations")
    with sessions.begin() as db:
        db.connection().exec_driver_sql("BEGIN IMMEDIATE")
        if enabled(db) and not db.scalar(select(Recap.id).where(Recap.text == response.text)):
            db.add(Recap(text=response.text, fingerprint=fingerprint, created_at=now,
                         sources=[evidence[i-1] for i in dict.fromkeys(response.citations)]))
