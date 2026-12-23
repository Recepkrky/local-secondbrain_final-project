"""Evaluate group membership independently of the arbitrary database IDs."""
from collections import Counter, defaultdict
import json

from backend.debug import require_debug


def records(path):
    with path.open() as stream:
        for line in stream:
            yield json.loads(line)


def pairs(counts):
    return sum(n * (n - 1) // 2 for n in counts.values())


def metrics(actions, field):
    # One-off goals and missing predictions are independent singletons. Missing work
    # therefore hurts recall without producing a huge fictional 'unassigned' cluster.
    expected, actual, joint = Counter(), Counter(), Counter()
    assigned = 0
    for label, prediction in actions:
        if label["segment"] is None:
            continue
        truth = label["goal" if field == "goal" else "segment"] or ("single", label["action"])
        pred = prediction[field]
        assigned += pred is not None
        if pred is None:
            pred = ("missing", label["action"])
        expected[truth] += 1
        actual[pred] += 1
        joint[truth, pred] += 1
    tp, positives, targets = pairs(joint), pairs(actual), pairs(expected)
    best, fragments = Counter(), Counter()
    for (truth, pred), n in joint.items():
        if isinstance(pred, int):
            best[pred] = max(best[pred], n)
            fragments[truth] += 1
    return dict(actions=sum(actual.values()), assigned=assigned, truePairs=tp,
                incorrectMergePairs=positives - tp, incorrectSplitPairs=targets - tp,
                precision=tp / positives if positives else None, recall=tp / targets if targets else None,
                f1=2 * tp / (positives + targets) if positives + targets else None,
                assignedPurity=sum(best.values()) / assigned if assigned else None,
                fragments={str(k): fragments[k] for k in expected if not isinstance(k, tuple)})


def score(truth_file, folder):
    require_debug()
    truth = {r["key"]: r for r in records(truth_file)}
    grouped = defaultdict(list)
    retries = 0
    for row in records(folder / "assignments.jsonl"):
        label = truth[row["key"]]
        if label.get("retry"):
            retries += 1
        else:
            grouped[label["action"]].append(row)
    actions, scenarios = [], defaultdict(Counter)
    paired = conflicting = both = 0
    with (folder / "actions.jsonl").open("w") as stream:
        for rows in grouped.values():
            # Prefer the extension for ties, but count a surviving desktop copy if it alone was kept.
            rows.sort(key=lambda r: r["ref"][0] != "browser_captures")
            label = truth[rows[0]["key"]]
            pred = {field: next((r[field] for r in rows if r[field] is not None), None)
                    for field in ("before", "segment", "goal")}
            if len(rows) > 1:
                paired += 1
                both += all(r["segment"] is not None for r in rows)
                conflicting += len({r["segment"] for r in rows if r["segment"] is not None}) > 1
            counts = scenarios[label["scenario"]]
            counts["total"] += 1
            counts["segmented"] += pred["segment"] is not None
            counts["inContext"] += pred["goal"] is not None
            actions.append((label, pred))
            print(json.dumps(dict(expected=label, predicted=pred, sources=rows), ensure_ascii=False), file=stream)
    # Within each intended thread, test returns and tutorials against its most common work segment.
    work = defaultdict(Counter)
    for label, pred in actions:
        if label["scenario"] == "work" and pred["segment"] is not None:
            work[label["segment"]][pred["segment"]] += 1
    for label, pred in actions:
        if label["scenario"] in ("resume", "tutorial"):
            reference = work[label["segment"]].most_common(1)
            if reference:
                counts = scenarios[label["scenario"]]
                counts["withReference"] += 1
                counts["sameAsMainWork"] += pred["segment"] == reference[0][0]
    counts, tokens, durations, reviews = Counter(), Counter(), Counter(), Counter()
    for entry in records(folder / "trace.jsonl"):
        event = entry["event"]
        counts[event] += 1
        if event in ("completion", "reasoning"):
            tokens.update(entry["usage"] or {})
            counts["truncated"] += event == "completion" and entry["finish"] == "length"
        if event == "flush":
            counts["flush_" + entry["reason"]] += 1
        if event == "receipt":
            counts["duplicateDeliveries"] += entry["duplicate"]
        if event == "item":
            counts["withKeywords"] += "\nKeywords:" in entry["text"]
            counts["combinedItems"] += len(entry["refs"]) > 1
        if event == "review":
            reviews.update({k: v for k, v in entry["result"].items() if type(v) is int})
        if event == "request":
            counts[entry["schema"]] += 1
        if event in ("embed", "batch", "review", "validated", "model_error"):
            durations[event] += entry["seconds"]
    return dict(before=metrics(actions, "before"), segments=metrics(actions, "segment"),
                contexts=metrics(actions, "goal"), scenarios=scenarios, retries=retries,
                paired=paired, bothSegmented=both, pairedDifferentSegments=conflicting,
                events=counts, tokens=tokens, secondsByStage=durations, reviewOutcomes=reviews)
