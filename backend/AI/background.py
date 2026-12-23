"""Index-triggered file-link validation."""
from pathlib import Path

from sqlalchemy import delete, select
import numpy as np

from backend.AI.tools import Strict, structured
from backend.database.main import Chunk, File, Link, LinkRequest, RuntimeState
from backend.fileTrack.pipeline import hash_file


LINK_THRESHOLD = .60
PAIRS_PER_JOB = 4  # Queue scheduling quantum, never a cap on saved relationships.


class Validation(Strict):
    related: bool


def validation_key(a, b):
    return "file-link-validation:" + ":".join(map(str, sorted((a, b))))



def edge(db, a, b):
    return db.get(Link, (a, b)) or db.get(Link, (b, a))


def protected(db, a, b):
    prior = edge(db, a, b)
    if prior and (prior.created_by == "User" or prior.decision == "rejected"):
        return True
    cached = db.get(RuntimeState, validation_key(a, b))
    return bool(cached and cached.value == {"versions": {str(i): db.get(File, i).hash for i in (a, b)},
                                             "related": False})


def passages(searcher, db, file_id, digest):
    """Reconstruct saved file vectors, then pick opposing files' closest supporting chunks."""
    store = searcher.embeddings
    store.reload()
    if not store.contains(file_id, digest) or not store.records[str(file_id)]["chunk_ids"]:
        return []
    vector = store.file_index.reconstruct(file_id)
    # Range search retains every file above the threshold, including large collections.
    _, scores, ids = store.file_index.range_search(
        vector[None, :], float(np.nextafter(np.float32(LINK_THRESHOLD), np.float32(-np.inf))))
    matches = sorted(zip(scores, ids), key=lambda item: (-float(item[0]), int(item[1])))
    pairs, cache = [], {}
    source = db.get(File, file_id)
    if not source or source.hash != digest or source.index_status != "indexed":
        return []
    for score, other in matches:
        other = int(other)
        if other == file_id or score < LINK_THRESHOLD:
            continue
        target = db.get(File, other)
        if not target or target.index_status != "indexed" or not store.contains(other, target.hash):
            continue
        prior = edge(db, file_id, other)
        if protected(db, file_id, other) or (prior and
                      {prior.source_id: prior.source_hash, prior.target_id: prior.target_hash}
                      == {file_id: digest, other: target.hash}):
            continue
        pair = []
        for file, against in [(source, store.file_index.reconstruct(other)), (target, vector)]:
            candidates = store.records[str(file.id)]["chunk_ids"]
            if not candidates:
                break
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

    return pairs


def link(job, sessions, searcher, file_id, digest, generate=structured):
    job.check("Retrieving related passages")
    with sessions() as db:
        pairs = passages(searcher, db, file_id, digest)
    saved = processed = 0
    stale = False
    for pair in pairs[:PAIRS_PER_JOB]:
        job.check(f"Validating file pair {processed + 1}")
        with sessions() as db:
            if any(db.get(File, side["id"]) is None for side in pair):
                stale = True
                break
            if protected(db, pair[0]["id"], pair[1]["id"]):
                processed += 1
                continue
        response = generate(
            "Decide whether these two file passages have a specific, useful topical or functional "
            "relationship. Shared generic words alone are insufficient. "
            "Return only an object with related set to true or false. "
            "Do not select between candidates, explain the answer, or produce quotes.",
            {"source": pair[0]["text"], "target": pair[1]["text"]}, Validation, tokens=32)
        job.check("Checking file versions")
        with sessions() as db:
            for side in pair:
                file = db.get(File, side["id"])
                if not file or hash_file(Path(file.path)) != side["digest"]:
                    stale = True
                    break
        if stale:
            break
        with sessions.begin() as db:
            db.connection().exec_driver_sql("BEGIN IMMEDIATE")
            for side in pair:
                file = db.get(File, side["id"])
                chunk = db.get(Chunk, side["chunk"])
                if (not file or file.hash != side["digest"] or file.index_status != "indexed"
                        or not chunk or chunk.file_id != file.id):
                    stale = True
                    break
            if stale:
                break
            a, b = pair
            prior = edge(db, a["id"], b["id"])
            # A user decision made during inference always wins.
            if not protected(db, a["id"], b["id"]):
                if response.related:
                    if prior and prior.source_id != a["id"]:
                        a, b = b, a
                    db.merge(Link(source_id=a["id"], target_id=b["id"], decision="accepted", created_by="AI",
                        explanation="Related content confirmed by the model.",
                        source_hash=a["digest"], target_hash=b["digest"],
                        source_chunk=a["chunk"], target_chunk=b["chunk"]))
                    saved += 1
                else:
                    if prior:
                        db.delete(prior)
                    db.merge(RuntimeState(key=validation_key(a["id"], b["id"]),
                        value={"versions": {str(a["id"]): a["digest"], str(b["id"]): b["digest"]},
                               "related": False}))
            processed += 1
        job.check()
    remaining = not stale and len(pairs) > processed
    if not remaining and not stale:
        with sessions.begin() as db:
            db.execute(delete(LinkRequest).where(LinkRequest.file_id == file_id, LinkRequest.digest == digest))
    return dict(saved=saved, processed=processed, remaining=remaining, stale=stale)
