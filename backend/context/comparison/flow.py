# Comparison file — Recep baseline at 1ccd7bf. Run against a separate test database only.
"""Stages 2-4: sessions, threads inside a session (segments), and the context decision.

Thresholds come from the read-only prototype on real data (main_plan.md section 6). bge-small-en
scores same-topic title pairs around 0.59 and cross-topic pairs around 0.48, so the rules (anchors,
continuity, the weak-item rule) carry as much weight as the embeddings.
"""
from collections.abc import Hashable, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any

import numpy as np

from .items import Item

# No activity this long closes a session. Work that comes back sooner, after a break away from the
# computer, continues the same session, so the same project stays one segment (45 min: 16 -> 11
# kisisel-bellek segments on the real data, scenario scores unchanged).
SESSION_GAP = timedelta(minutes=45)
THREAD_SIM = 0.60                    # average-linkage threshold for threads inside a session
# A group seen for less than this joins another only when clearly similar: bge-small-en rates short
# titles in the same language alike whatever they mean ("TU München bilgisayar mühendisliği master"
# vs "kisisel-bellek" 0.61; "Vodafone: Kişiler" vs "kisisel-bellek: python …" 0.66).
SHORT_SECONDS = 60
SHORT_SIM = 0.70
CONTINUITY_BONUS = 0.10              # pages of the same site used back to back
CONTINUITY_SECONDS = 180
WEAK_JOIN_SECONDS = 600              # an item without a topic joins what was busiest this close to it
MIN_SEGMENT_SECONDS = 120            # shorter threads may join a context but never open one
NEW_CONTEXT_SECONDS = 600            # a segment, or a group of unassigned ones, needs this to open a context
ASSIGN_SIM = 0.70                    # segment centroid vs context centroid
ASSIGN_GAP = 0.03                    # the best context must lead the runner-up by this much
PRIMARY_SHARE = 0.4                  # an anchor rules a segment that spends this share of its time on it
# Only these decisions shape a context (its centroid and anchors): a segment that joined by
# similarity is shown in the context but does not pull it towards itself, so one wrong join
# does not make the next ones easier.
TRUSTED = frozenset({"rule", "new", "user"})
REVIEWER = "local model"  # `by` of the local model's entries in Segment.decisions


def verdict(decisions: Any) -> str | None:
    """The local model's last verdict on a segment: 'belongs', 'none', 'unclear' or None."""
    found = [entry.get("verdict") for entry in decisions or [] if isinstance(entry, dict) and entry.get("by") == REVIEWER]
    return found[-1] if found else None


def trusted(method: str | None, decisions: Any) -> bool:
    # Not the local model's verdicts either: measured on real data it confirmed some wrong joins too.
    return method in TRUSTED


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


def _near(group: list[Item], item: Item, window: float) -> float:
    """Seconds of `group` within `window` seconds of `item`."""
    low, high = item.start.timestamp() - window, item.end.timestamp() + window
    total = 0.0
    for other in group:
        if other.kind == "point":
            total += other.seconds if low <= other.start.timestamp() <= high else 0.0
        else:
            total += max(0.0, min(other.end.timestamp(), high) - max(other.start.timestamp(), low))
    return total


def cluster(items: list[Item]) -> list[list[Item]]:
    texts: dict[str, list[Item]] = {}
    for item in items:
        texts.setdefault(item.text, []).append(item)
    keys = list(texts)
    vectors = np.asarray([texts[key][0].vec for key in keys], dtype=np.float32)
    similarity = vectors @ vectors.T
    linked = np.zeros(similarity.shape, dtype=bool)
    for i in range(len(keys)):
        for j in range(i + 1, len(keys)):
            if any(a.web and b.web and a.label == b.label and min(
                    abs(a.start.timestamp() - b.end.timestamp()), abs(b.start.timestamp() - a.end.timestamp()),
                    abs(a.start.timestamp() - b.start.timestamp())) <= CONTINUITY_SECONDS
                   for a in texts[keys[i]] for b in texts[keys[j]]):
                similarity[i, j] += CONTINUITY_BONUS
                similarity[j, i] += CONTINUITY_BONUS
                linked[i, j] = linked[j, i] = True
    seconds = [sum(item.seconds for item in texts[key]) for key in keys]
    groups = average_linkage(similarity, THREAD_SIM, seconds, SHORT_SIM, linked)
    # one project folder, repository, document, or playlist stays in one thread within a session
    anchors = lambda group: set().union(*(item.anchors for index in group for item in texts[keys[index]]))
    merged = True
    while merged:
        merged = False
        for i in range(len(groups)):
            for j in range(i + 1, len(groups)):
                if anchors(groups[i]) & anchors(groups[j]):
                    groups[i] += groups.pop(j)
                    merged = True
                    break
            if merged:
                break
    return [[item for index in group for item in texts[keys[index]]] for group in groups]


def threads(items: list[Item]) -> list[list[Item]]:
    """Group a session's items by topic; interleaving (A-B-A) is allowed."""
    groups = cluster([item for item in items if not item.weak]) if any(not item.weak for item in items) else []
    # A shell in the home folder serves the project worked on in this session; failing that, whatever
    # was busiest around it.
    projects = [group for group in groups if any(a.startswith("folder:") for item in group for a in item.anchors)]
    main = max(projects, key=lambda group: sum(item.seconds for item in group), default=None)
    lonely: list[Item] = []
    for item in (item for item in items if item.weak):
        busiest = max(groups, key=lambda group: _near(group, item, WEAK_JOIN_SECONDS), default=None)
        if main is not None:
            main.append(item)
        elif busiest is not None and _near(busiest, item, WEAK_JOIN_SECONDS) > 0:
            busiest.append(item)
        else:
            lonely.append(item)
    return groups + (cluster(lonely) if lonely else [])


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
