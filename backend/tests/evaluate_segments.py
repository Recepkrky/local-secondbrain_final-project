"""Offline calibration smoke test. Run from the root with python -m backend.tests.evaluate_segments."""
import time
from itertools import product
from statistics import median

import numpy as np
import psutil

from backend.context.flow import Candidate, match, rank, unit
from backend.embedding.main import MODEL_DIR, load_model

CORE = "Core: FAISS vector search for local notes"
VIDEO = "FAISS tutorial: indexing and searching embeddings — Learn AI"
MAIL = "Confirm passport pickup tomorrow"
SHOP = "Shop: FAISS vector search for product recommendations"
RETURN = "Core: FAISS semantic retrieval for local notes"
GOALS = [[CORE], [CORE, VIDEO], [MAIL], [SHOP], ["Core: FAISS retrieval pipeline"]]
# Description, reference, ordered candidates, correct index (None = separate/ambiguous), gap, weak.
SCENARIOS = [
    (VIDEO, "video:1", [0], 0, 5, False),
    (MAIL, "", [1], None, 1, False),
    (RETURN, "folder:Core", [2, 1], 1, 8, False),
    (SHOP, "folder:Shop", [1], None, 2, False),
    ("Clinic: FAISS retrieval pipeline", "folder:Clinic", [4], None, 10, False),
    ("New Tab", "", [0, 3], None, 0, True),
    ("FAISS vector search", "", [0, 3], None, 5, False),
    ("FAISS vector index", "", [0, 3], None, 5, False),
    ("FAISS similarity search recommendations", "", [0, 3], None, 5, False),
    ("Shop: FAISS vector index", "", [0, 3], 3, 8, False),
    ("Core: main.py", "folder:Core", [1], None, 5, False),
    ("FAISS: similarity search tutorial", "video:2", [0], 0, 90, False),
    ("Travel: hotel confirmation", "", [2], None, 4, False),
    ("Shop: vector search for product recommendations", "folder:Shop", [3,1], 3, 35, False),
    ("Core: FAISS vector search for local notes", "folder:Core", [1, 3], 1, 400, False),
    ("FAISS tutorial: indexing and searching embeddings", "video:2", [1], 1, 60, False),
    ("FAISS tutorial: indexing and searching embeddings", "video:2", [1], 1, 850, False),
]


def evaluate():
    if not all((MODEL_DIR / name).is_file() for name in ("onnx/model.onnx", "tokenizer.json")):
        raise SystemExit("Needs existing local BGE")
    model = load_model()
    titles = sorted(set(sum(GOALS, []) + [s[0] for s in SCENARIOS]))
    start = time.perf_counter()
    vec = dict(zip(titles, model.encode(titles)))
    print("Descriptions", len(titles), "encode ms", round((time.perf_counter()-start)*1000,1),
          "RSS MiB", round(psutil.Process().memory_info().rss / 1024**2))
    cases = []
    for query, resource, ids, expected, gap, weak in SCENARIOS:
        candidates = []
        for key in ids:
            reps = np.asarray([vec[title] for title in GOALS[key]])
            refs = [set(["folder:Core"]), set(["folder:Core"]), set(), set(["folder:Shop"]), set(["folder:Core"])]
            candidates.append(Candidate(key, unit(reps.mean(axis=0)), reps, refs[key], gap))
        cases.append((vec[query], {resource}, candidates, weak, expected))
    timings, results = [], []
    for alpha,tau,threshold,margin in product([0,.3,.6], [60,300,900], [.75,.79,.82,.85], [.01,.055,.10]):
        errors, merges, splits = [], 0, 0
        for i,(v, refs, candidates, weak, expected) in enumerate(cases):
            start = time.perf_counter()
            board = rank(v, refs, candidates, alpha, tau)
            outcome = match(board, weak, threshold, margin)
            timings.append((time.perf_counter()-start)*1e6)
            if outcome != expected:
                errors.append(i)
                merges += outcome is not None
                splits += outcome is None
        results.append((len(errors), merges, splits, (alpha,tau,threshold,margin), errors))
    print("cases", len(cases), "median scoring us", round(median(timings),1))
    for params in [(.3,300,.79,.055), (.3,300,.75,.055), (.3,300,.82,.055), (.3,300,.85,.055),
                   (.3,300,.79,.01), (.3,300,.79,.1), (0,300,.79,.055), (.6,60,.79,.055), (.6,900,.79,.055)]:
        print(next(row for row in results if row[3]==params))
    print("best", min(results))

if __name__ == "__main__":
    evaluate()
