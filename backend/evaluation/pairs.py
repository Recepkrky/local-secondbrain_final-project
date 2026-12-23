"""Small semantic matching check. Uses fictional inputs and local BGE only."""
import argparse
from pathlib import Path
from itertools import takewhile
from datetime import datetime, timedelta, timezone
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from backend.context.flow import Matching, threads
from backend.context.items import Item, Rows
from backend.context.keywords import enrich
from backend.database.main import RuntimeState
from backend.embedding.main import MODEL_DIR, MODEL_NAME, OnnxModel

# Expectations are scoped to this fictional user's tasks.
CASES = [
    (True, "code + video", "core: retrieval.py", "faiss.IndexFlatIP(dim) search normalized vectors by cosine similarity", "Nearest neighbors — Open Seminar", "Using FAISS for fast cosine similarity search on normalized vectors"),
    (False, "same stack", "core: retrieval.py", "FAISS search over personal notes. Fix slow startup and cache the index.", "ml-lab: retrieval.py", "FAISS coursework: compare recall against BM25 for the lab report."),
    (True, "PDF + email", "Agreement.pdf", "Host university requires exchange course approval for ECTS credit transfer.", "Signature needed", "Please sign the learning agreement for the exchange semester and confirm ECTS credits."),
    (False, "two emails", "Confirmation", "Train departure moved to platform eight tomorrow.", "Confirmation", "An interview for the summer engineering internship is confirmed for Monday."),
    (True, "lab + paper", "rover: pose_graph.cpp", "Detect SLAM loop closures in camera images to correct drift", "Visual localization", "Reduce trajectory drift through loop closure in visual SLAM"),
    (False, "two projects", "rover: train.py", "Train transformer policy on gripper trajectories using camera frames", "ml-lab: train.py", "Train a neural network on medical scans and report accuracy for the assignment"),
    (True, "writing", "Chapter 4.md", "Ada finds the letter from her father at the train station", "Workshop feedback", "Reveal the father's letter before Ada leaves the station in chapter four"),
    (False, "appointments", "Meeting notes", "Interview availability and references for engineering internship", "Meeting notes", "Map the host university courses to the credit requirements of the exchange program"),
    (True, "title only return", "core: search.py", "", "core: search.py", ""),
    (False, "short errand", "core: search.py", "", "Pickup code", "Collect the parcel at the branch with photo ID"),
    (True, "article + browser", "Cold starts", "Speed up extension startup by caching the search index locally", "Search latency", "Caching the local index fixes slow search after startup"),
    (False, "generic documents", "Notes", "Projected rent and grocery budget for April", "Notes", "Grandfather's birth certificate lists a village near the coast"),
    (True, "unindexed notes", "draft.txt", "Student residence in Porto needs a deposit and signed lease", "Room confirmed", "Pay the deposit for your room in the Porto student residence"),
    (False, "similar filename", "report.pdf", "Analyze lidar sensor calibration on the rover", "report.pdf", "Card statement with duplicate subscription fees"),
    (True, "one missing body", "core: FAISS search.py", "", "FAISS search tutorial", "Building a vector search engine with FAISS"),
    (False, "two lookups", "Basketball score", "", "Metro line map", ""),
]


def examples():
    engine = create_engine("sqlite://")
    RuntimeState.__table__.create(engine)
    now = datetime(2026, 1, 1, tzinfo=timezone.utc)
    items = []
    for _, _, a, first, b, second in CASES:
        for title, body, source, key in [(a, first, "desktop", "accessible_text"), (b, second, "browser", "body")]:
            items.append(Item(now, now + timedelta(seconds=30), "span", source, source, title,
                              content={key:body}))
            now += timedelta(minutes=1)
    with Session(engine) as db:
        enrich(db, items, Rows())
    engine.dispose()
    return items


def daily_samples():
    from .tune import action_refs, evaluate, prepare, records
    data = Path(__file__).resolve().parents[2] / "evaluation/data-en"
    stream = iter(records(data / "events.jsonl"))
    first = next(stream)
    day = first["at"] // 86400
    events = [first, *takewhile(lambda e: e["at"] // 86400 < day + 3, stream)]
    windows, _ = prepare(events)
    truth, actions = action_refs(events, data)
    lookup = {e["key"]: e["at"] // 86400 for e in events}
    for offset in range(3):
        sample = [items for d, items in windows if d == day + offset]
        labels = [(truth[k], refs) for k, refs in actions.items() if lookup[k] == day + offset]
        for config in (Matching(body_weight=0, conflict_penalty=0), Matching(conflict_penalty=0), Matching()):
            scores = evaluate(config, sample, labels)
            print("Day", offset+1, "body weight", config.body_weight, "penalty", config.conflict_penalty,
                  *(f"{k}={scores[k]:.1%}" for k in ("precision", "recall", "f1")))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--samples", action="store_true", help="Also score three synthetic days separately")
    args = parser.parse_args()
    for name in ("tokenizer.json", "onnx/model.onnx"):
        if not (MODEL_DIR / name).exists():
            raise FileNotFoundError(name)
    model = OnnxModel()
    items = examples()
    from backend.context.representations import embed_items
    from backend.context.job import ContextJob
    cached = ContextJob(None, model.encode, MODEL_NAME)
    embed_items(items, cached.encode)
    for weight in (0, Matching().body_weight, 1):
        errors = []
        for n, (expected, label, *_) in enumerate(CASES):
            if (len(threads(items[2*n:2*n+2], Matching(body_weight=weight))) == 1) != expected:
                errors.append(label)
        print(weight, len(CASES)-len(errors), "correct. Errors", errors)
    if args.samples:
        daily_samples()
