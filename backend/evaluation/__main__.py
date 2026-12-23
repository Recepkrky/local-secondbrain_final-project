"""Run from the repository root with backend/.venv/bin/python -m backend.evaluation."""
import argparse
from datetime import datetime, timezone
import json
import logging
from pathlib import Path
import resource
import sys

from backend import debug
from .dataset import digest, generate
from .score import records, score

ROOT = Path(__file__).resolve().parents[2] / "evaluation"


def compare(left, right):
    a, b = [json.loads((folder / "report.json").read_text()) for folder in (left, right)]
    if any(r.get("status", "complete") != "complete" for r in (a,b)):
        raise ValueError("Only complete runs can be compared")
    if (a["variant"], b["variant"]) != ("hakan", "recep"):
        raise ValueError("Supply the hakan run directory first, then recep")
    for key in ("hashes", "days", "embedding", "gguf", "modelBytes", "contextTokens"):
        if a[key] != b[key]:
            raise ValueError(f"Incompatible runs: {key}")
    return {key: {r["variant"]: r[key] for r in (a, b)} for key in (
        "segments", "contexts", "scenarios", "wallSeconds", "cpuSeconds", "peakRssMiB", "tokens",
        "pairedDifferentSegments", "remainingReviewCandidates", "events")}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("generate")
    commands.add_parser("tune").set_defaults(days=30, variant="tune")
    run = commands.add_parser("run")
    run.add_argument("--reasoning", action=argparse.BooleanOptionalAction, default=False, help="Use task-specific reasoning budgets (default off)")
    run.add_argument("variant", choices=["hakan", "recep"])
    run.add_argument("--days", type=int, default=30, choices=range(1, 31))
    comparison = commands.add_parser("compare")
    comparison.add_argument("hakan", type=Path)
    comparison.add_argument("recep", type=Path)
    args = parser.parse_args()
    previous = debug.DEBUG
    debug.DEBUG = True
    try:
        execute(args)
    finally:
        debug.DEBUG = previous


def execute(args):
    data = ROOT / "data-en"
    if args.command == "generate":
        print(generate(data))
        return
    if args.command == "compare":
        result = compare(args.hakan, args.recep)
        dest = args.recep / "comparison.json"
        dest.write_text(json.dumps(result, indent=2))
        print(dest)
        return

    from .replay import run as replay
    manifest = json.loads((data / "manifest.json").read_text())
    for name in ("events.jsonl", "truth.jsonl"):
        if digest(data / name) != manifest["hashes"][name]:
            raise ValueError(f"Fixture changed: {name}")
    events = list(records(data / "events.jsonl"))
    cutoff = events[0]["at"] // 86400 * 86400 + args.days * 86400
    events = [e for e in events if e["at"] < cutoff]
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S.%fZ")
    folder = ROOT / f"{args.variant}-{args.days}d-{stamp}"
    folder.mkdir(parents=True)
    print(f"Saving to {folder}", flush=True)
    if args.command == "tune":
        from .tune import run
        return run(events, data, folder, manifest["hashes"])
    handler = logging.FileHandler(folder / "trace.jsonl", encoding="utf8")
    debug.logger.setLevel(logging.DEBUG)
    debug.logger.addHandler(handler)
    from dataclasses import asdict
    from backend.context.flow import DEFAULT_MATCHING
    from backend.AI.llm import gpu_layers
    metadata = dict(variant=args.variant, days=args.days, hashes=manifest["hashes"], reasoning=args.reasoning,
                    requestedLayers=gpu_layers(), total=len(events),
                    matching=asdict(DEFAULT_MATCHING) if args.variant == "hakan" else None)
    try:
        debug.trace("start", **metadata)
        report = replay(events, args.variant, folder, think=args.reasoning)
        report.update(**metadata, processed=len(events), status="complete",
                      peakRssMiB=resource.getrusage(resource.RUSAGE_SELF).ru_maxrss /
                      (1024**2 if sys.platform == "darwin" else 1024))
        report.update(score(data / "truth.jsonl", folder))
        report["skippedPeriods"] = report["events"].get("skipped_period", 0)
        print("Skipped periods:", report["skippedPeriods"])
        (folder / "report.json").write_text(json.dumps(report, indent=2))
        print(folder / "report.json")
        print("Model errors:", report["events"].get("model_error", 0),
              "Review failures:", report["events"].get("review_error", 0),
              "Remaining review candidates:", report["remainingReviewCandidates"])
    except BaseException as exc:
        debug.trace("interrupted", error=repr(exc))
        partial = dict(**metadata, status="incomplete", error=repr(exc),
                       processed=sum(e["event"] == "receipt" for e in records(folder / "trace.jsonl")))
        try:
            if (folder / "assignments.jsonl").exists():
                partial.update(score(data / "truth.jsonl", folder))
        except Exception as scoring_error:
            partial["scoringError"] = repr(scoring_error)
        (folder / "report.json").write_text(json.dumps(partial, indent=2))
        raise
    finally:
        debug.logger.removeHandler(handler)
        handler.close()


if __name__ == "__main__":
    main()
