"""Score up to five candidates. These are cosine similarities, never probabilities."""
from dataclasses import dataclass
from datetime import timedelta
from math import exp

import numpy as np

SESSION_GAP = timedelta(minutes=15)
ALPHA, TAU = .30, 300
MIN_SCORE, MIN_LEAD = .79, .055
MIN_CENTROID = .70
CONTEXT_SCORE = .83


def unit(vector):
    vector = np.asarray(vector, dtype=np.float32)
    norm = np.linalg.norm(vector)
    if not np.isfinite(norm) or not norm:
        raise ValueError("Invalid activity embedding")
    return vector / norm


@dataclass
class Candidate:
    id: int
    centroid: np.ndarray
    representatives: np.ndarray
    resources: set[str]
    gap: float


def rank(vector, resources, candidates, alpha=ALPHA, tau=TAU):
    board = []
    for candidate in candidates[:5]:
        center = float(candidate.centroid @ vector)
        individual = float(np.max(candidate.representatives @ vector))
        weight = alpha * exp(-max(0, candidate.gap) / tau)
        score = (1 - weight) * center + weight * individual
        # References provide modest corroboration. Different repositories or folders
        # with highly similar technology titles warrant additional scrutiny.
        shared = bool(resources & candidate.resources)
        conflict = any(any(r.startswith(prefix) for r in resources)
                       and any(r.startswith(prefix) for r in candidate.resources)
                       and not any(r.startswith(prefix) for r in resources & candidate.resources)
                       for prefix in ("repo:", "folder:"))
        board.append(dict(segment=candidate.id, centroid=center, best=individual,
                          score=score + (.02 if shared else 0), conflict=conflict))
    return sorted(board, key=lambda row: -row["score"])


def match(board, weak=False, threshold=MIN_SCORE, margin=MIN_LEAD):
    if weak or not board:
        return None
    top = board[0]
    if (top["centroid"] < MIN_CENTROID or top["score"] < threshold
            or top["conflict"] and top["score"] < .96
            or len(board) > 1 and top["score"] - board[1]["score"] < margin):
        return None
    return top["segment"]
