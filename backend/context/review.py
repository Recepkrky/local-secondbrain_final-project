"""Hourly/manual review. Only closed, unassigned segments enter the two stages.
Inference always runs outside the writer lock. Invalid corrections leave the original segment eligible for goal assignment.
"""
from collections import defaultdict
from datetime import datetime, timezone, timedelta
from typing import Literal

from pydantic import Field, RootModel
from sqlalchemy import delete, func, select, update

from backend import debug
from backend.AI import tools
from backend.AI.tools import Strict
from backend.database.main import Context, MediaSpanRecord, Segment, Summary
from .flow import ContextView, Draft, MIN_SEGMENT_SECONDS, TRUSTED, decide, groups_to_open, projects
from .items import utc
from .pipeline import TABLES, WRITE_LOCK, _assign_rows, _link_media, from_blob, to_blob
from .queries import _source_items

PER_RUN = 6
MAX_TITLES = 12
REVIEWER = "goal-review-v1"
CHECK = """Review one immediate task. Choose one JSON action. Keep when unsure.
{"action":"keep"} preserves the segment. A tutorial can support coding across apps.
{"action":"split","activities":[2]} separates ONE unrelated interruption.
{"action":"move","activities":[2],"target":7} moves it to an offered neighbor.
{"action":"merge","target":7} joins the whole segment to that neighbor.
Use actual neighbor IDs and activity numbers. Select a proper subset for split or move.
Inspect project_conflicts and resources. Split distinct objectives even when filenames or
technologies match. Different folders can serve one goal. Merge across projects only with
direct evidence of the same task. Never merge on shared technology alone."""
PROMPT = """Identify the ongoing project or responsibility advanced by this segment.
A context is a goal spanning weeks or months. You may be seeing only its first session.
Read all activity titles, keywords, resources and related work together. Decide what the
user is accomplishing. Use exactly one JSON action:
{"action":"existing","context":7,"reason":"The fix advances the offered budgeting app project"}
{"action":"new","name":"Develop budgeting app","reason":"Implementing and testing expense imports in the app","continuation":"The import feature is part of ongoing app development"}
{"action":"unassigned","reason":"One-off train notice"}
Reuse an offered id when the objective matches. Compare descriptions and examples.
If no offered goal matches, create a specific goal when the work shows a continuing
objective. Coding several components in a workspace, developing and testing a feature,
course assignments or preparing an exchange application qualify even on the first visit.
Name the project and objective using observed details. Explain the evidence briefly.
Avoid duplicates. Similar tools, a shared resource and similarity scores alone do not prove
a match. Leave unrelated errands, blank windows and isolated lookups unassigned.
Only attach a tutorial or email when its details support a specific goal. Never infer
work from a context description alone. Do not invent future plans."""


class Keep(Strict):
    action: Literal["keep"]


class Split(Strict):
    action: Literal["split"]
    activities: list[int] = Field(min_length=1)


class Merge(Strict):
    action: Literal["merge"]
    target: int = Field(gt=0)


class Move(Strict):
    action: Literal["move"]
    activities: list[int] = Field(min_length=1)
    target: int = Field(gt=0)


class Correction(RootModel[Keep | Split | Move | Merge]):
    pass


class SingleCorrection(RootModel[Keep | Merge]):
    pass


class Unassigned(Strict):
    action: Literal["unassigned"]
    reason: str = Field(min_length=1, max_length=240)


class Existing(Strict):
    action: Literal["existing"]
    context: int = Field(gt=0)
    reason: str = Field(min_length=1, max_length=240)


class NewGoal(Strict):
    action: Literal["new"]
    name: str = Field(min_length=1, max_length=100)
    reason: str = Field(min_length=1, max_length=240)
    continuation: str = Field(min_length=1, max_length=240)


class Choice(RootModel[Unassigned | Existing | NewGoal]):
    pass


def _pending(model):
    return select(Segment).where(
        Segment.status == "closed", Segment.context_id.is_(None), Segment.assignment_method.is_(None),
        Segment.centroid.is_not(None), Segment.embedding_model == model,
        func.coalesce(func.json_extract(Segment.decisions, "$[#-1].by"), "") != REVIEWER)


def _snapshot(segment):
    return (segment.id, segment.assigned_at, segment.centroid, segment.decisions)


def _current(db, model, before):
    row = db.scalar(_pending(model).where(Segment.id == before[0]))
    return row if row and _snapshot(row) == before else None


def _compact(text):
    title, _, terms = text.partition("\nKeywords: ")
    return title[:96] + (" | " + terms[:80] if terms else "")


def _correct(sessions, segment, model, job, generate, encode, now, peers):
    """Split by item, never by individual collector row. A window and capture stay together."""
    with sessions() as db:
        items, owners = _source_items(db, [segment.id])
    texts = list(dict.fromkeys(i.text for i in items))
    neighbors = {s.id: s for s in peers if s.id != segment.id and
                 max(s.started_at, segment.started_at) - min(s.ended_at, segment.ended_at) < timedelta(minutes=45)
                 and float(from_blob(segment.centroid) @ from_blob(s.centroid)) >= .45}
    if not texts or (len(texts) < 2 and not neighbors):
        return [segment.id]
    if {ref for item in items for ref in item.refs} != set(owners):
        raise ValueError("Activity references could not be reconstructed safely")
    vectors = dict(zip(texts, encode(texts), strict=True))
    center = from_blob(segment.centroid)
    ranked = sorted(texts, key=lambda text: float(vectors[text] @ center))
    # Inspect the weakest matches plus the most representative title. Skip near duplicates.
    resources = defaultdict(set)
    for item in items:
        resources[item.text].update(item.anchors)
    names = sorted(projects(set().union(*resources.values())))
    conflicts = names if len(names) > 1 else []
    if not conflicts and not neighbors and float(vectors[ranked[0]] @ center) >= .92 and len({i.app for i in items}) == 1:
        return [segment.id]
    offered = [ranked[-1], *ranked[:-1][:MAX_TITLES - 1]]
    job.check("Checking for misplaced activities")
    single = len(offered) == 1
    instruction = ("Return only {\"action\":\"keep\"} or {\"action\":\"merge\",\"target\":7}. "
                   "Use an offered neighbor id only for the same immediate task. Keep if unsure."
                   if single else CHECK)
    answer = generate(instruction, {"project_conflicts": conflicts[:MAX_TITLES],
                              "neighbors": [dict(id=s.id, title=_compact(s.title or ""), resource=(s.anchor or "")[:100])
                                            for s in neighbors.values()],
                              "activities": [{"number": i, "title": t.partition("\nKeywords: ")[0][:96],
                                              "keywords": t.partition("\nKeywords: ")[2][:80],
                                              "resources": [r[:100] for r in sorted(resources[t])[:4]]}
                      for i, t in enumerate(offered, 1)]}, SingleCorrection if single else Correction, tokens=96).root
    job.check()
    action = answer.action
    if action == "keep":
        return [segment.id]
    target = neighbors.get(answer.target) if action in ("move", "merge") else None
    if action in ("move", "merge") and not target:
        raise ValueError("Invalid target")
    if action == "merge":
        if len(texts) != len(offered):
            raise ValueError("Cannot merge unseen activities")
        separate = set(texts)
    else:
        indices = set(answer.activities)
        if len(indices) != len(answer.activities) or not indices <= set(range(1, len(offered)+1)) or len(indices) >= len(offered):
            raise ValueError("Invalid activity selection")
        separate = {offered[i-1] for i in indices}
    affected = [segment] + ([target] if target else [])
    if target:
        with sessions() as db:
            extra, refs = _source_items(db, [target.id])
        if not extra or {r for item in extra for r in item.refs} != set(refs):
            raise ValueError("Incomplete target")
        owners.update(refs)
        missing = list({i.text for i in extra} - vectors.keys())
        if missing:
            vectors.update(zip(missing, encode(missing), strict=True))
    else:
        extra = []
    for item in items + extra:
        item.vec = vectors[item.text]
    left = [i for i in items if i.text not in separate]
    right = sorted(extra + [i for i in items if i.text in separate], key=lambda i: i.start)
    drafts = ([Draft(left)] if left else []) + [Draft(right)]
    with WRITE_LOCK, sessions.begin() as db:
        current = [_current(db, model, _snapshot(s)) for s in affected]
        if not all(current):
            return []
        ids = [s.id for s in affected]
        for table, source in TABLES.items():
            actual = dict(db.execute(select(source.id, source.segment_id).where(source.segment_id.in_(ids))).all())
            if actual != {key: owner for (name, key), owner in owners.items() if name == table}:
                return []
        other = current[1] if target else Segment(status="closed", embedding_model=model, decisions=[])
        db.add(other)
        rows = ([current[0]] if left else []) + [other]
        for row, draft in zip(rows, drafts):
            row.started_at, row.ended_at = draft.start, draft.end
            row.title, row.anchor = draft.title[:300], draft.anchor
            row.centroid, row.active_seconds = to_blob(draft.centroid), draft.seconds
            row.summary, row.assigned_at = None, now
            row.assignment_scores = []
            row.assignment_reason = f"Activity {action}, awaiting goal review"
            row.decisions = [*(row.decisions or []), dict(by="activity-review", operation=action, source=segment.id)]
        db.flush()
        db.execute(delete(Summary).where(Summary.scope == "segment", Summary.ref_id.in_(ids)))
        db.execute(update(MediaSpanRecord).where(MediaSpanRecord.segment_id.in_(ids)).values(segment_id=None))
        for row, draft in zip(rows, drafts):
            targets = [(source, source.id.in_([key for name, key in draft.refs if table == name]))
                       for table, source in TABLES.items()]
            _assign_rows(db, targets, row.id, None, None, row.assignment_reason, now, model)
        if not left:
            db.delete(current[0])
        result = [row.id for row in rows]
        _link_media(db, drafts, result)
        return result


def _candidates(db, model):
    contexts = {c.id: c for c in db.scalars(select(Context).where(Context.status != "archived"))}
    views = {key: ContextView(key) for key in contexts}
    examples = defaultdict(list)
    for key, blob, seconds, anchor, title, method in db.execute(
            select(Segment.context_id, Segment.centroid, Segment.active_seconds, Segment.anchor,
                   Segment.title, Segment.assignment_method).where(
                Segment.context_id.is_not(None), Segment.status == "closed", Segment.embedding_model == model
            ).order_by(Segment.started_at.desc())):
        if key not in views:
            continue
        if method in TRUSTED:
            views[key].add(from_blob(blob), seconds, anchor, seconds < MIN_SEGMENT_SECONDS)
        if title and len(examples[key]) < 3:
            examples[key].append(_compact(title))
    return contexts, views, examples


def _question(db, segment, contexts, views, examples, peers, declared):
    vec = from_blob(segment.centroid)
    hint = decide(vec, segment.anchor, segment.active_seconds, list(views.values()), True)
    scores = {k: round(float(vec @ v.centroid), 3) for k, v in views.items() if v.centroid is not None}
    ranked = sorted(views, key=lambda k: max(scores.get(k, -1),
                    float(vec @ declared[k]) if k in declared else -1), reverse=True)
    keys = list(dict.fromkeys(([hint.context_id] if hint.context_id else []) + ranked))[:5]
    offered = [dict(id=k, name=contexts[k].name[:100], goal=(contexts[k].description or "")[:500],
                    examples=examples[k], cosine=scores.get(k), shared_resource=segment.anchor in views[k].anchors)
               for k in keys]
    items, _ = _source_items(db, [segment.id])
    titles = list(dict.fromkeys(_compact(item.text) for item in items))[:6]
    return dict(title=_compact(segment.title or ""), activities=titles,
                resources=sorted({r[:100] for item in items for r in item.anchors})[:6], minutes=round(segment.active_seconds/60, 1),
                resource=(segment.anchor or "")[:100], contexts=offered,
                heuristic=dict(method=hint.method, context=hint.context_id, related_work=peers))


def _apply(sessions, segment, model, choice, payload, contexts, views, examples, now):
    offered = {c["id"]: c["cosine"] for c in payload["contexts"]}
    key = choice.context if choice.action == "existing" else -1 if choice.action == "new" else 0
    name = " ".join(choice.name.split()) if key == -1 else ""
    if (choice.action == "existing" and key not in offered) or (key == -1 and not name):
        raise ValueError("Invalid goal choice")
    with WRITE_LOCK, sessions.begin() as db:
        row = _current(db, model, _snapshot(segment))
        if not row:
            return None
        if key == -1:
            duplicate = any(" ".join(existing.split()).casefold() == name.casefold() for existing in db.scalars(
                select(Context.name).where(Context.status != "archived")))
            if duplicate or choice.continuation.casefold() in {"none", "unknown", "n/a", choice.reason.casefold()}:
                # A name collision does not authorize attaching work to a user's goal.
                key = 0
                choice = Unassigned(action="unassigned", reason="Duplicate goal or insufficient evidence of ongoing work")
        if key == -1:
            goal = Context(name=name, name_source="model", status="provisional", description=f"{choice.reason} {choice.continuation}",
                           created_at=now, updated_at=now)
            db.add(goal)
            db.flush()
            key, method = goal.id, "new"
        elif key:
            goal = db.get(Context, key)
            if not goal or goal.status == "archived" or goal.updated_at != contexts[key].updated_at:
                return None
            method = "model"
        else:
            key, method = None, None
        row.context_id, row.assignment_method = key, method
        row.assignment_reason, row.assigned_at = choice.reason, now
        row.assignment_scores = [dict(contextId=k, score=s) for k, s in offered.items() if s is not None]
        row.decisions = [*row.decisions, dict(by=REVIEWER, context=key, reason=choice.reason,
                         verdict="belongs" if key else "none", at=now.isoformat())]
        _assign_rows(db, [(source, source.segment_id == row.id) for source in TABLES.values()],
                     row.id, key, method, choice.reason, now, model)
    if method == "new":
        with sessions() as db:
            contexts[key] = db.get(Context, key)
        views[key] = ContextView(key)
        views[key].add(from_blob(segment.centroid), segment.active_seconds, segment.anchor,
                       segment.active_seconds < MIN_SEGMENT_SECONDS)
    if key:
        examples[key] = [_compact(segment.title or ""), *examples[key][:2]]
    return "created" if method == "new" else "assigned" if key else "unassigned"


def _retry(sessions, segment, model, now):
    with WRITE_LOCK, sessions.begin() as db:
        row = _current(db, model, _snapshot(segment))
        if row:
            row.assigned_at = now
            repeated = bool(row.decisions and row.decisions[-1].get("by") == "failed-review")
            row.decisions = [*row.decisions, dict(by=REVIEWER if repeated else "failed-review", verdict="invalid")]
            row.assignment_reason = "Review failed twice. Left unassigned." if repeated else "Review incomplete. Waiting for another attempt."


def run(sessions, model_name, job, generate=None, now=None, *, defer_latest=False, encode):
    generate = generate or tools.structured
    now = utc(now or datetime.now(timezone.utc))
    job.check("Selecting finished work")
    with sessions() as db:
        query = _pending(model_name)
        if defer_latest:
            latest = db.scalar(select(Segment.id).order_by(Segment.ended_at.desc(), Segment.id.desc()).limit(1))
            query = query.where(Segment.id != latest)
        # Reserve one slot for the backlog even during a busy day.
        selected = list(db.scalars(query.order_by(Segment.ended_at.desc(), Segment.id.desc()).limit(PER_RUN - 1)))
        oldest = db.scalar(query.where(Segment.id.not_in([s.id for s in selected]))
                          .order_by(Segment.assigned_at, Segment.id).limit(1))
        if oldest:
            selected.append(oldest)
    counts = dict(correctionFailures=0, corrected=0, assigned=0, created=0, unassigned=0, failed=0)
    ready = []
    available = {s.id: s for s in selected}
    # Check larger groups first so misplaced items can move to a singleton neighbor.
    sizes = dict.fromkeys(available, 0)
    if available:
        with sessions() as db:
            for source in TABLES.values():
                for key, count in db.execute(select(source.segment_id, func.count()).where(
                        source.segment_id.in_(available)).group_by(source.segment_id)):
                    sizes[key] += count
    for segment in sorted(selected, key=lambda s: (-sizes[s.id], s.started_at)):
        if not available.pop(segment.id, None):
            continue
        job.check("Checking segment membership")
        try:
            ids = _correct(sessions, segment, model_name, job, generate, encode, now, available.values())
            for key in ids:
                available.pop(key, None)
            if debug.DEBUG:
                debug.trace("membership", segment=segment.id, resulting=ids)
        except (ValueError, RuntimeError) as exc:
            debug.trace("review_error", stage="membership", segment=segment.id, error=repr(exc))
            # No membership write was committed. Recheck eligibility below so
            # concurrent user edits win, without spending the goal retry budget.
            job.check()
            counts["correctionFailures"] += 1
            ready.append(segment.id)
            continue
        counts["corrected"] += int(bool(ids) and ids != [segment.id])
        ready.extend(ids)
    if not ready:
        return dict(changed=False, **counts)
    with sessions() as db:
        segments = list(db.scalars(_pending(model_name).where(Segment.id.in_(ready)).order_by(Segment.started_at)))
        contexts, views, examples = _candidates(db, model_name)
    declarations = {k: f"{c.name} {c.description}" for k,c in contexts.items() if c.name_source == "user" or c.description}
    declared = dict(zip(declarations, encode(list(declarations.values())))) if declarations and segments else {}
    pool = [(s.id, from_blob(s.centroid), s.anchor, s.active_seconds) for s in segments
            if s.active_seconds >= MIN_SEGMENT_SECONDS]
    peers = {key: [_compact(s.title or "") for s in segments if s.id != key and s.id in group][:3]
             for group in groups_to_open(pool) for key in group}
    for segment in segments:
        job.check("Deciding long-term goal")
        with sessions() as db:
            payload = _question(db, segment, contexts, views, examples, peers.get(segment.id, []), declared)
        try:
            choice = generate(PROMPT, payload, Choice, tokens=256).root
            job.check()
            outcome = _apply(sessions, segment, model_name, choice, payload, contexts, views, examples, now)
            if outcome:
                counts[outcome] += 1
            if debug.DEBUG:
                debug.trace("goal", segment=segment.id, outcome=outcome)
        except (ValueError, RuntimeError) as exc:
            debug.trace("review_error", stage="goal", segment=segment.id, error=repr(exc))
            _retry(sessions, segment, model_name, now)
            counts["failed"] += 1
    return dict(changed=any(counts[k] for k in counts if k not in ("failed", "correctionFailures")), **counts)
