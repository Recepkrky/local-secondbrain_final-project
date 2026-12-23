"""Separate BGE inputs for activity matching and offline comparisons."""
import numpy as np

from .keywords import content_text


def excerpt(item):
    # Never open arbitrary paths. Use only information already in the event.
    text = " ".join(content_text(item.content).split())[:1200]
    if len(set(text.casefold().split())) < 6:
        return ""
    return text


def embed_items(items, encode):
    if not items:
        return 0
    bodies = [excerpt(i) for i in items]
    inputs = sorted({i.text for i in items})
    inputs += sorted(set(bodies) - set(inputs) - {""})
    vectors = dict(zip(inputs, np.asarray(encode(inputs), dtype=np.float32), strict=True))
    for item, body in zip(items, bodies):
        item.vec = vectors[item.text]
        item.body_vec = vectors[body] if body else None
    return len(inputs)
