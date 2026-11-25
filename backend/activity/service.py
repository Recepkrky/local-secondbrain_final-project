from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any
from sqlalchemy import func, select
from backend.database.main import Activity as Row, Context, session
from .model import Activity


@dataclass(frozen=True)
class Decision:
    activity_id: str
    context_id: int | None
    scores: list[dict[str, Any]]


class ClassificationService:
    def __init__(self, classifier=None, sessions=session, minimum: float = .7, gap: float = .15):
        if not 0 <= minimum <= 1 or not 0 <= gap <= 1:
            raise ValueError('Thresholds must be between zero and one')
        self.classifier, self.sessions = classifier, sessions
        self.minimum, self.gap = minimum, gap

    def candidates(self) -> list[dict[str, Any]]:
        with self.sessions() as db:
            last_use = select(Row.context_id, func.max(Row.occurred_at).label('used')).where(
                Row.context_id.is_not(None)).group_by(Row.context_id).subquery()
            rows = db.scalars(select(Context).outerjoin(last_use, Context.id == last_use.c.context_id)
                .order_by(last_use.c.used.is_not(None).desc(), last_use.c.used.desc(),
                          Context.updated_at.desc(), Context.id.desc()).limit(5))
            return [{'id': c.id, 'name': c.name, 'description': c.description or ''} for c in rows]

    def classify(self, activities: tuple[Activity, ...], candidates=None) -> list[Decision]:
        candidates = self.candidates() if candidates is None else candidates
        if not candidates:
            return [Decision(a.id, None, []) for a in activities]
        if self.classifier is None:
            from backend.AI.classifier import classifier
            self.classifier = classifier
        scores = self.classifier.score(list(activities), candidates)
        decisions = []
        for activity, options in zip(activities, scores):
            ranked = sorted(options, key=lambda c: c['score'], reverse=True)
            winner = ranked[0] if ranked else None
            accepted = winner and winner['score'] >= self.minimum and (
                len(ranked) == 1 or winner['score'] - ranked[1]['score'] >= self.gap)
            decisions.append(Decision(activity.id, winner['context_id'] if accepted else None, options))
        return decisions

    def persist(self, decisions: list[Decision]) -> None:
        with self.sessions.begin() as db:
            for decision in decisions:
                row = db.scalar(select(Row).where(Row.capture_id == decision.activity_id))
                row.context_id = decision.context_id
                row.classification_scores = decision.scores
                row.classification_status = 'classified'
                row.classification_error = None
