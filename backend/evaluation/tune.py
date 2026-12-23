"""Offline segmentation experiments. No generative model or live database."""
from collections import defaultdict
from dataclasses import asdict
from datetime import datetime
from itertools import product
import json
from time import perf_counter

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from backend import debug
from backend.context.flow import Matching, sessions_of, threads
from backend.context.items import Rows, build_items
from backend.context.keywords import enrich
from backend.database.main import initialize_database
from backend.embedding.main import OnnxModel, MODEL_NAME, MODEL_DIR
from .score import metrics, records


def prepare(events):
    """Replay observations in daily snapshots. Reuse the runtime cleaner, keyword cache and BGE."""
    days = defaultdict(Rows)
    for event in events:
        data = event["payload"]
        rows = days[event["at"] // 86400]
        if event["source"] == "desktop":
            rows.desktop.append(dict(id=event["key"], application=data["app_name"], type=data["kind"],
                window_title=data["window_title"], started_at=datetime.fromisoformat(data["started_at"]),
                ended_at=datetime.fromisoformat(data["ended_at"])))
        else:
            rows.captures.append(dict(id=data["id"], type=data["type"], adapter=data["adapter"],
                title=data["title"], data=data, occurred_at=datetime.fromisoformat(data["occurredAt"].replace("Z","+00:00"))))
    engine = create_engine("sqlite://")
    initialize_database(engine)
    sessions = sessionmaker(bind=engine)
    windows = []
    seen = set()
    for day, rows in sorted(days.items()):
        unique = []
        for row in rows.captures:
            if row["id"] not in seen:
                unique.append(row)
                seen.add(row["id"])
        rows.captures = unique
        built = build_items(rows)
        with sessions.begin() as db:
            enrich(db, built.items, rows)
        for start, end in sessions_of(built.times):
            windows.append((day, [i for i in built.items if start <= i.start <= end]))
    engine.dispose()
    if not all((MODEL_DIR / path).is_file() for path in ("tokenizer.json", "onnx/model.onnx")):
        raise FileNotFoundError("Local BGE files required")
    from backend.context.representations import embed_items
    count = embed_items([i for _, items in windows for i in items], OnnxModel().encode)
    return windows, count


def evaluate(config, windows, actions):
    predicted = {}
    count = 0
    for items in windows:
        for group in threads(items, config):
            count += 1
            for item in group:
                for ref in item.refs:
                    predicted[ref] = count
    scored = [(label, {"segment":next((predicted[r] for r in refs if r in predicted), None)})
              for label,refs in actions]
    result = metrics(scored, "segment")
    result.pop("fragments")
    return dict(config=asdict(config), groups=count, **result)


def action_refs(events, data):
    truth = {r["key"]:r for r in records(data / "truth.jsonl")}
    actions = defaultdict(list)
    for event in events:
        label = truth[event["key"]]
        if label.get("retry"):
            continue
        refs = actions[label["action"]]
        if event["source"] == "browser":
            refs.insert(0, ("browser_captures", event["payload"]["id"]))
        else:
            refs.append(("desktop_activities", event["key"]))
    return truth, actions


def run(events, data, folder, hashes):
    debug.require_debug()
    start = perf_counter()
    windows, cached = prepare(events)
    truth, actions = action_refs(events, data)
    split = min(day for day,_ in windows) + 20
    lookup = {e["key"]:e["at"]//86400 for e in events}
    def subset(train):
        return ([items for day,items in windows if (day < split) == train],
                [(truth[k], refs) for k,refs in actions.items() if (lookup[k] < split) == train])
    train = subset(True)
    baseline = Matching(.70, .79, .055, 600, .02, False, body_weight=0, conflict_penalty=0)
    grid = product((.60,.70), (.65,.70,.79), (.03,.055), (180,600), (0,.02), (True,False))
    results = []
    for values in grid:
        if values[0] <= values[1]:
            results.append(evaluate(Matching(*values), *train))
    results.sort(key=lambda row: row["f1"], reverse=True)
    winner = Matching(**results[0]["config"])
    test = subset(False)
    report = dict(hashes=hashes, embedding=MODEL_NAME, uniqueTexts=cached, trainDays=20, testDays=10,
                  train=results, heldOut=dict(previous=evaluate(baseline,*test), selected=evaluate(winner,*test)),
                  seconds=perf_counter()-start)
    (folder / "tuning.json").write_text(json.dumps(report, indent=2))
    print(report["heldOut"], flush=True)
