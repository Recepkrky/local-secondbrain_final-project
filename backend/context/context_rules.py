"""Context decisions adapted from Recep's flow; activity batching stays separate."""
from dataclasses import dataclass, field
from typing import Any, Sequence
import numpy as np

ASSIGN_SIM = .70
ASSIGN_GAP = .03
NEW_CONTEXT_SECONDS = 600
MIN_SEGMENT_SECONDS = 120
TRUSTED = frozenset({"rule", "new", "user"})

def unit(vector: Any) -> np.ndarray:
    vector = np.asarray(vector, dtype=np.float32)
    norm = float(np.linalg.norm(vector))
    return vector / norm if norm > 0 else vector

@dataclass
class ContextView:
    """What the decision needs to know about a context: its rule anchors and its segments' centroid."""
    id: int
    anchors: set[str] = field(default_factory=set)
    total: np.ndarray | None = None  # time-weighted sum of its segments' centroids
    seconds: float = 0.0

    @property
    def centroid(self) -> np.ndarray | None:
        return None if self.total is None else unit(self.total)

    def add(self, centroid: np.ndarray | None, seconds: float, anchor: str | None, short: bool) -> None:
        if centroid is not None and seconds > 0:
            weighted = np.asarray(centroid, dtype=np.float32) * seconds
            self.total = weighted if self.total is None else self.total + weighted
            self.seconds += seconds
        if anchor and not short:
            self.anchors.add(anchor)

@dataclass
class Decision:
    context_id: int | None
    method: str | None        # rule | similarity | new; None while unassigned
    reason: str
    scores: list[dict[str, Any]] = field(default_factory=list)

    @property
    def create(self) -> bool:
        return self.method == "new" and self.context_id is None

def decide(centroid: np.ndarray, anchor: str | None, seconds: float, contexts: Sequence[ContextView],
           may_create: bool) -> Decision:
    ruled = [context for context in contexts if anchor and anchor in context.anchors]
    if len(ruled) == 1:
        return Decision(ruled[0].id, "rule", f"same {anchor}")
    if ruled:  # the user split a folder's work into several contexts: the closest of them
        closest = sorted(((float(centroid @ c.centroid) if c.centroid is not None else -1.0, c) for c in ruled),
                         key=lambda pair: -pair[0])
        board = [{"contextId": c.id, "score": round(score, 3)} for score, c in closest[:3]]
        return Decision(closest[0][1].id, "rule", f"same {anchor}, closest of {len(ruled)} contexts", board)
    # A different project folder, repository, or document is a different context; only the user merges them.
    candidates = [c for c in contexts if c.centroid is not None and not (anchor and c.anchors)]
    scores = sorted(((float(centroid @ c.centroid), c) for c in candidates), key=lambda pair: -pair[0])
    board = [{"contextId": c.id, "score": round(score, 3)} for score, c in scores[:3]]
    if scores:
        best, context = scores[0]
        runner_up = scores[1][0] if len(scores) > 1 else 0.0
        if best >= ASSIGN_SIM and best - runner_up >= ASSIGN_GAP:
            return Decision(context.id, "similarity", f"{best:.2f} similar to it", board)
    if may_create and seconds >= NEW_CONTEXT_SECONDS:
        return Decision(None, "new", "long enough to open a context", board)
    if seconds < NEW_CONTEXT_SECONDS:
        return Decision(None, None, "too short to open a context", board)
    return Decision(None, None, "no context is close enough", board)
