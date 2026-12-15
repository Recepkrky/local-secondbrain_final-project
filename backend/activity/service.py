from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any

from sqlalchemy import func, select, union_all
from backend.database.main import BrowserCaptureRecord, Context, DesktopActivity, FileEvent, session
from .model import Activity

# Observation tables the classifier assigns to contexts, by Activity.source.
# Media spans are not classified: they join the segment that is open while they play.
SOURCES: dict[str, Any] = {"desktop": DesktopActivity, "file": FileEvent, "browser": BrowserCaptureRecord}


def key_column(table: Any) -> Any:
    """The column that holds Activity.id: the capture ID (a browser capture's own ID)."""
    return table.id if table is BrowserCaptureRecord else table.capture_id


def time_column(table: Any) -> Any:
    return table.started_at if table is DesktopActivity else table.occurred_at


def as_utc(value: datetime) -> datetime:
    return value.replace(tzinfo=timezone.utc) if value.tzinfo is None else value


def to_activity(source: str, row: Any) -> Activity:
    """The classifier's view of a stored observation."""
    data: dict[str, Any] = row.data if isinstance(row.data, dict) else {}
    if all(key in data for key in ("id", "source", "event_type", "timestamp", "payload")):
        return Activity.from_record(data)  # stored by publish() from a collector's Activity
    if source == "desktop":
        return Activity(id=row.capture_id, source="desktop", event_type=row.type,
                        timestamp=as_utc(row.started_at), application=row.application,
                        title=row.window_title, path=data.get("document_path"), payload=data)
    if source == "file":
        return Activity(id=row.capture_id, source="file", event_type=row.type,
                        timestamp=as_utc(row.occurred_at), path=row.path, payload=data)
    return Activity(id=row.id, source="browser", event_type=str(data.get("type") or "capture"),
                    timestamp=as_utc(row.occurred_at), title=data.get("title"), url=data.get("url"),
                    payload=data)


@dataclass(frozen=True)
class Decision:
    activity_id: str
    context_id: int | None
    scores: list[dict[str, Any]]
    # Why nothing was assigned: no_candidates, below_threshold or ambiguous; None if assigned.
    reason: str | None = None
    source: str = "desktop"


class ClassificationService:
    def __init__(self, classifier=None, sessions=session, minimum: float = .7, gap: float = .15):
        if not 0 <= minimum <= 1 or not 0 <= gap <= 1:
            raise ValueError('Thresholds must be between zero and one')
        self.classifier, self.sessions = classifier, sessions
        self.minimum, self.gap = minimum, gap

    def candidates(self) -> list[dict[str, Any]]:
        with self.sessions() as db:
            uses = union_all(*(select(table.context_id.label('context_id'), time_column(table).label('at'))
                               .where(table.context_id.is_not(None)) for table in SOURCES.values())).subquery()
            last_use = select(uses.c.context_id, func.max(uses.c.at).label('used')).group_by(uses.c.context_id).subquery()
            rows = db.scalars(select(Context).outerjoin(last_use, Context.id == last_use.c.context_id)
                .order_by(last_use.c.used.is_not(None).desc(), last_use.c.used.desc(),
                          Context.updated_at.desc(), Context.id.desc()).limit(5))
            return [{'id': c.id, 'name': c.name, 'description': c.description or ''} for c in rows]

    def classify(self, activities: tuple[Activity, ...], candidates=None) -> list[Decision]:
        candidates = self.candidates() if candidates is None else candidates
        if not candidates:
            return [Decision(a.id, None, [], 'no_candidates', a.source) for a in activities]
        if self.classifier is None:
            from backend.AI.classifier import classifier
            self.classifier = classifier
        scores = self.classifier.score(list(activities), candidates)
        decisions = []
        for activity, options in zip(activities, scores):
            ranked = sorted(options, key=lambda c: c['score'], reverse=True)
            winner = ranked[0] if ranked else None
            if winner is None:
                reason = 'no_candidates'
            elif winner['score'] < self.minimum:
                reason = 'below_threshold'
            elif len(ranked) > 1 and winner['score'] - ranked[1]['score'] < self.gap:
                reason = 'ambiguous'
            else:
                reason = None
            decisions.append(Decision(activity.id, winner['context_id'] if reason is None else None,
                                      options, reason, activity.source))
        return decisions

    def persist(self, decisions: list[Decision]) -> None:
        now = datetime.now(timezone.utc)
        with self.sessions.begin() as db:
            for decision in decisions:
                table = SOURCES[decision.source]
                row = db.scalar(select(table).where(key_column(table) == decision.activity_id))
                if row is None or row.assignment_method == 'user':
                    continue  # gone, or decided by the user: never overwritten automatically
                if row.context_id != decision.context_id:
                    row.segment_id = None  # a segment belongs to one context; segments are rebuilt
                row.context_id = decision.context_id
                row.assignment_status = 'assigned' if decision.context_id is not None else 'unassigned'
                row.assignment_reason = decision.reason
                row.assignment_scores = decision.scores
                row.assignment_method = 'classifier'
                row.assigned_at = now
                row.assignment_error = None
                row.assignment_revision = (row.assignment_revision or 0) + 1
