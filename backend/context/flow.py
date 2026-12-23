"""Sessions, threads inside a session (segments), and advisory goal recommendations.

Thresholds come from the read-only prototype on real data (main_plan.md section 6). bge-small-en
scores same-topic title pairs around 0.59 and cross-topic pairs around 0.48, so the rules (anchors,
continuity, the weak-item rule) carry as much weight as the embeddings.
"""
from collections.abc import Hashable, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from math import exp
from typing import Any

import numpy as np

from .items import Item

# No activity this long closes a session. Work that comes back sooner, after a break away from the
# computer, continues the same session, so related work can resume a segment (45 min: 16 -> 11
# kisisel-bellek segments on the real data, scenario scores unchanged).
SESSION_GAP = timedelta(minutes=45)

@dataclass(frozen=True)
class Matching:
    minimum: float = .60
    threshold: float = .65
    margin: float = .03
    tau: int = 600
    bonus: float = 0.
    hybrid: bool = True
    body_weight: float = .85
    conflict_penalty: float = .15


DEFAULT_MATCHING = Matching()
SHORT_SECONDS = 60
MIN_SEGMENT_SECONDS = 120            # minimum for the group creation heuristic
NEW_CONTEXT_SECONDS = 600            # a segment, or a group of unassigned ones, triggers a creation suggestion
ASSIGN_SIM = 0.70                    # segment centroid vs context centroid
ASSIGN_GAP = 0.03                    # the best context must lead the runner-up by this much
PRIMARY_SHARE = 0.4                  # an anchor rules a segment that spends this share of its time on it
# Only these decisions shape a context (its centroid and anchors): a segment that joined by
# similarity is shown in the context but does not pull it towards itself, so one wrong join
# does not make the next ones easier.
TRUSTED = frozenset({"rule", "new", "user"})


def unit(vector: Any) -> np.ndarray:
    vector = np.asarray(vector, dtype=np.float32)
    norm = float(np.linalg.norm(vector))
    return vector / norm if norm > 0 else vector


# ---- stage 2: sessions ---------------------------------------------------------------------------

def sessions_of(times: Sequence[tuple[datetime, datetime]], gap: timedelta = SESSION_GAP) -> list[tuple[datetime, datetime]]:
    sessions: list[list[datetime]] = []
    for start, end in sorted(times):
        if sessions and start - sessions[-1][1] < gap:
            sessions[-1][1] = max(sessions[-1][1], end)
        else:
            sessions.append([start, end])
    return [(start, end) for start, end in sessions]


# ---- stage 3: threads inside a session -----------------------------------------------------------

def average_linkage(similarity: np.ndarray, threshold: float, seconds: Sequence[float] | None = None,
                    short_threshold: float | None = None, linked: np.ndarray | None = None) -> list[list[int]]:
    """Merge the most similar pair of groups while it reaches its threshold. With `seconds` (time per
    row), a pair where either group is shorter than SHORT_SECONDS needs `short_threshold`, unless
    `linked` (pages of one site used back to back) ties the two groups."""
    groups = [[index] for index in range(len(similarity))]
    length = (lambda group: sum(seconds[index] for index in group)) if seconds is not None else None
    while len(groups) > 1:
        best, pair = -1.0, None
        for i in range(len(groups)):
            for j in range(i + 1, len(groups)):
                score = float(similarity[np.ix_(groups[i], groups[j])].mean())
                needed = threshold
                if length is not None and short_threshold is not None and \
                        min(length(groups[i]), length(groups[j])) < SHORT_SECONDS and \
                        not (linked is not None and linked[np.ix_(groups[i], groups[j])].any()):
                    needed = short_threshold
                if score >= needed and score > best:
                    best, pair = score, (i, j)
        if pair is None:
            break
        i, j = pair
        groups[i] += groups.pop(j)
    return groups


def projects(anchors):
    """Compare workspace hints without treating shell prefixes as project names."""
    names = set()
    for anchor in anchors:
        kind, _, path = anchor.partition(":")
        if kind in {"repo", "folder"}:
            name = path.rstrip("/").rsplit("/", 1)[-1].strip().casefold()
            if name and name not in {"~", ".", ".."}:
                names.add(name)
    return names


def threads(items: list[Item], config: Matching = DEFAULT_MATCHING) -> list[list[Item]]:
    """Most recent three plus two older semantic neighbors, with exact resource recovery."""
    groups = []
    body_sums = {}
    for item in sorted(items, key=lambda x: x.start):
        # The list is kept in most-recent-first order. Only rank older threads by
        # centroid when needed. Resource identity alone cannot pass the semantic floor.
        centers = [float(center @ item.vec) for _, _, center, _, _ in groups]
        candidates = list(range(min(5, len(groups))))
        if config.hybrid:
            candidates = candidates[:3] + sorted(range(3, len(groups)), key=centers.__getitem__, reverse=True)[:2]
            exact = next((i for i, (_, _, _, examples, anchors) in enumerate(groups)
                          if item.anchors & anchors and item.text in examples and not item.weak), None)
            if exact is not None and exact not in candidates:
                candidates[-1] = exact
        scores = []
        current = projects(item.anchors)
        for index in candidates:
            group, total, _, examples, anchors = groups[index]
            gap = max(0, (item.start - group[-1].end).total_seconds())
            weight = .35 * exp(-gap / config.tau)
            top = sorted((float(item.vec @ v) for v in examples.values()), reverse=True)[:3]
            score = (1-weight)*centers[index] + weight*sum(top)/len(top) + config.bonus*bool(anchors & item.anchors)
            # Only compare captured content when it exists on both sides.
            # Keep the original centroid eligibility check and fallback score.
            body_sum = body_sums.get(id(group))
            if item.body_vec is not None and body_sum is not None:
                similarity = float(item.body_vec @ unit(body_sum))
                score += config.body_weight * (similarity - score)
            known = projects(anchors)
            if current and known and current.isdisjoint(known):
                score -= config.conflict_penalty
            scores.append((score, index))
        scores.sort(reverse=True)
        if scores and centers[scores[0][1]] >= config.minimum and scores[0][0] >= config.threshold and (
                len(scores) == 1 or scores[0][0] - scores[1][0] >= config.margin):
            group, total, _, examples, anchors = groups.pop(scores[0][1])
        else:
            group, total, examples, anchors = [], np.zeros_like(item.vec), {}, set()
        if item.body_vec is not None:
            body_sums[id(group)] = body_sums.get(id(group), 0) + item.body_vec
        group.append(item)
        examples[item.text] = item.vec
        total += item.vec * max(item.seconds, 1)
        groups.insert(0, (group, total, unit(total), examples, anchors | item.anchors))
    return [entry[0] for entry in groups]


@dataclass
class Draft:
    """A segment computed in this run, before it is stored."""
    items: list[Item]
    closed: bool = True

    def __post_init__(self) -> None:
        topical = [item for item in self.items if not item.weak] or self.items
        weights = [max(item.seconds, 1.0) for item in topical]
        self.centroid: np.ndarray = unit(np.average([item.vec for item in topical], axis=0, weights=weights))
        self.seconds: float = sum(item.seconds for item in self.items)
        self.start: datetime = min(item.start for item in self.items)
        self.end: datetime = max(item.end for item in self.items)
        per_anchor: dict[str, float] = {}
        per_text: dict[str, float] = {}
        for item in topical:
            for anchor in item.anchors:
                per_anchor[anchor] = per_anchor.get(anchor, 0.0) + item.seconds
            per_text[item.text] = per_text.get(item.text, 0.0) + item.seconds
        anchor, spent = max(per_anchor.items(), key=lambda pair: pair[1], default=(None, 0.0))
        self.anchor: str | None = anchor if spent >= PRIMARY_SHARE * sum(item.seconds for item in topical) else None
        self.title: str = max(per_text.items(), key=lambda pair: pair[1])[0]

    @property
    def short(self) -> bool:
        return self.seconds < MIN_SEGMENT_SECONDS

    @property
    def refs(self) -> list[tuple[str, Any]]:
        return [ref for item in self.items for ref in item.refs]


# ---- stage 4: contexts ---------------------------------------------------------------------------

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
    # Resource differences do not exclude candidates. The model can override any proposal.
    candidates = [c for c in contexts if c.centroid is not None]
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


def groups_to_open(pool: Sequence[tuple[Hashable, np.ndarray, str | None, float]]) -> list[list[Hashable]]:
    """Unassigned segments (key, centroid, anchor, seconds) that open a context together: the same
    anchor, or similar to each other, with enough time between them."""
    by_anchor: dict[str, list[int]] = {}
    rest: list[int] = []
    for index, (_, _, anchor, _) in enumerate(pool):
        (by_anchor.setdefault(anchor, []) if anchor else rest).append(index)
    groups = list(by_anchor.values())
    if rest:
        vectors = np.asarray([pool[index][1] for index in rest], dtype=np.float32)
        groups += [[rest[i] for i in group] for group in average_linkage(vectors @ vectors.T, ASSIGN_SIM)]
    return [[pool[index][0] for index in group] for group in groups
            if len(group) >= 2 and sum(pool[index][3] for index in group) >= NEW_CONTEXT_SECONDS]
