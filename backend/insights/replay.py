"""Read-only evaluation CLI for the proactive 'For you' layer.

Usage:
    python -m backend.insights.replay --day YYYY-MM-DD --out /tmp/replay.csv [--fake]

Copies the SQLite database via a read-only connection into a temporary directory, walks the
day's segments in chronological order, fires triggers as the recording backend would have,
prints signals, planner JSON, executed actions, resulting cards, and validation drops, and
writes a CSV for manual labelling. Never writes the real database; never runs web search.
"""
from __future__ import annotations

import argparse
from collections import Counter
from contextlib import closing
import csv
from datetime import date, datetime, timedelta, timezone, tzinfo
import json
from pathlib import Path
import sqlite3
import tempfile
from typing import Any

from sqlalchemy import create_engine, delete, select
from sqlalchemy.orm import sessionmaker

from backend.AI import tools
from backend.database.main import (
    DATABASE_PATH,
    Context,
    Insight,
    Segment,
    Summary,
    initialize_database,
)
from backend.embedding.main import INDEX_DIR, EmbeddingStore
from backend.embedding.search import SearchEngine
from backend.insights import memory, plan, signals, store

CSV_COLUMNS: list[str] = [
    "time", "context", "signal", "need", "title", "body", "sources", "useful", "comment",
]


def _copy_database_readonly(source: Path, dest: Path) -> None:
    if not source.is_file():
        raise FileNotFoundError(f"Database not found: {source}")
    uri = f"file:{source.resolve().as_posix()}?mode=ro"
    with closing(sqlite3.connect(uri, uri=True)) as src_conn:
        with closing(sqlite3.connect(dest)) as dst_conn:
            src_conn.backup(dst_conn)


def fake_generate(prompt: str, payload: dict[str, Any], schema: Any, tokens: int = 256) -> Any:
    """Deterministic fake LLM for `--fake` dry runs and unit tests."""
    if schema is memory.SegmentSummaryOut:
        items = payload.get("items") or []
        if not items:
            return schema.model_validate({"sentences": []})
        first = items[0]
        return schema.model_validate({
            "sentences": [{
                "text": f"Worked on {first['title']} in {payload.get('contextName') or 'this session'}.",
                "sources": [first["number"]],
            }]
        })
    if schema is memory.ContextSummaryOut:
        segs = payload.get("segments") or []
        nums = [s["number"] for s in segs[:2]]
        return schema.model_validate({
            "sentences": [{
                "text": f"Ongoing work on {payload.get('contextName', 'context')} across {len(segs)} sessions.",
                "sources": nums or [1],
            }]
        })
    if schema is plan.PlannerOut:
        sigs = payload.get("signals") or []
        cands = payload.get("candidates") or []
        ctx_name = (payload.get("context") or {}).get("name") or "current work"
        sig_name = sigs[0]["signal"] if sigs else "manual"
        facts = sigs[0]["facts"] if sigs else f"Activity on {ctx_name}"
        actions: list[dict[str, Any]] = []
        if cands:
            actions.append({"tool": "read", "ref": cands[0]["ref"]})
        if sig_name in ("returned", "long_running"):
            actions.append({"tool": "timeline"})
        need_map = {
            "returned": f"Where-you-left-off recap for {ctx_name}",
            "long_running": f"Progress synthesis for {ctx_name}",
            "resurface": f"Resurface related material for {ctx_name}",
        }
        return schema.model_validate({
            "skip": False,
            "need": need_map.get(sig_name, f"Summary for {ctx_name}")[:200],
            "why": facts[:300],
            "actions": actions[:2],
        })
    if schema is plan.WriterOut:
        sources = payload.get("sources") or []
        if not sources:
            return schema.model_validate({"title": "Empty", "body": []})
        ctx = payload.get("contextName") or "your work"
        need = payload.get("need") or f"Update on {ctx}"
        s1 = sources[0]
        body = [{
            "text": f"{need}: see {s1['title']}.",
            "sources": [s1["number"]],
        }]
        if len(sources) > 1:
            s2 = sources[1]
            body.append({
                "text": f"Also linked to {s2['title']}.",
                "sources": [s2["number"]],
            })
        return schema.model_validate({
            "title": need[:120],
            "body": body,
        })
    raise ValueError(f"Unsupported schema in fake_generate: {schema}")


def _seed_prior_deterministic_summaries(
    sessions: sessionmaker,
    before_utc: datetime,
    context_ids: set[int],
) -> None:
    """Seed deterministic summaries for closed segments prior to the replayed day so the
    planner has memory context without burning dozens of LLM calls on historical days."""
    if not context_ids:
        return
    with sessions() as db:
        prior_segs = list(db.scalars(
            select(Segment)
            .where(
                Segment.context_id.in_(context_ids),
                Segment.status == "closed",
                Segment.started_at < before_utc,
            )
            .order_by(Segment.started_at.desc())
            .limit(40)
        ))
        to_insert: list[Summary] = []
        for seg in prior_segs:
            if db.scalar(select(Summary.id).where(Summary.scope == "segment", Summary.ref_id == seg.id)) is not None:
                continue
            ev = memory.gather_segment_evidence(db, seg)
            if not ev["sources"]:
                continue
            top3 = ev["sources"][:3]
            titles = "; ".join(f"{s['title']} [{s['number']}]" for s in top3)
            stamp = store.utc(seg.ended_at or seg.started_at)
            to_insert.append(Summary(
                scope="segment",
                ref_id=seg.id,
                text=f"Worked on {titles}."[:1200],
                sources=top3,
                input_hash=ev["inputHash"],
                model="deterministic",
                created_at=stamp,
                updated_at=stamp,
            ))
    if to_insert:
        with sessions.begin() as db:
            db.add_all(to_insert)


def run_replay(
    *,
    day: str,
    out_csv: Path,
    database_path: Path = DATABASE_PATH,
    index_dir: Path = INDEX_DIR,
    fake: bool = False,
    resurface_threshold: float = signals.RESURFACE_SIMILARITY_THRESHOLD,
    tz: tzinfo | None = None,
    verbose: bool = True,
) -> dict[str, Any]:
    """Run a read-only day replay and write the labelling CSV."""
    target_day = date.fromisoformat(day)
    local = store.local_tz(tz)
    day_start_utc = datetime(target_day.year, target_day.month, target_day.day, 0, 0, 0, tzinfo=local).astimezone(timezone.utc)
    day_end_utc = (datetime(target_day.year, target_day.month, target_day.day, 0, 0, 0, tzinfo=local) + timedelta(days=1)).astimezone(timezone.utc)

    generate = fake_generate if fake else tools.structured
    model_label = "fake" if fake else store.DEFAULT_MODEL_LABEL

    temp_dir = tempfile.TemporaryDirectory(prefix="core-replay-")
    try:
        copy_path = Path(temp_dir.name) / "replay.db"
        _copy_database_readonly(database_path, copy_path)
        engine = create_engine(f"sqlite:///{copy_path}")
        try:
            initialize_database(engine)
            sessions = sessionmaker(bind=engine)

            # Clear any existing insights from the temp copy so triggers fire fresh for this day.
            with sessions.begin() as db:
                db.execute(delete(Insight).where(Insight.created_at >= day_start_utc))

            # Optional local FAISS + BGE embeddings (read-only) for resurface and search_local.
            embeddings: EmbeddingStore | None = None
            search_engine: SearchEngine | None = None
            title_cache: signals.TitleEmbeddingCache | None = None
            if (index_dir / "current.json").is_file():
                try:
                    embeddings = EmbeddingStore(index_dir)
                    embeddings.load_indexes()
                    search_engine = SearchEngine(embeddings, sessions)
                    title_cache = signals.TitleEmbeddingCache(embeddings.model.encode)
                except Exception as exc:
                    if verbose:
                        print(f"[replay] embeddings unavailable ({exc}); continuing without FAISS")

            def search_fn(query: str, k: int) -> list[Any]:
                if search_engine is None:
                    return []
                return search_engine.search(query, k, "chunks")

            with sessions() as db:
                day_segments = list(db.scalars(
                    select(Segment)
                    .where(
                        Segment.context_id.is_not(None),
                        Segment.started_at >= day_start_utc,
                        Segment.started_at < day_end_utc,
                    )
                    .order_by(Segment.started_at.asc(), Segment.id.asc())
                ))
                prev_seg = db.scalar(
                    select(Segment)
                    .where(Segment.context_id.is_not(None), Segment.started_at < day_start_utc)
                    .order_by(Segment.started_at.desc())
                    .limit(1)
                )
                all_active_ctx_ids = {int(s.context_id) for s in day_segments if s.context_id is not None}

            _seed_prior_deterministic_summaries(sessions, day_start_utc, all_active_ctx_ids)

            last_context_id: int | None = int(prev_seg.context_id) if prev_seg and prev_seg.context_id else None
            first_activity_done = False

            signal_counts: Counter[str] = Counter()
            card_counts: Counter[str] = Counter()
            skipped_counts: Counter[str] = Counter()
            failed_counts: Counter[str] = Counter()
            csv_rows: list[dict[str, str]] = []
            cards: list[dict[str, Any]] = []

            if verbose:
                print(f"=== Replay {day} ({len(day_segments)} assigned segments, fake={fake}, "
                      f"resurface_threshold={resurface_threshold}) ===")

            for seg in day_segments:
                step_now = store.utc(seg.started_at)
                end_now = store.utc(seg.ended_at or seg.started_at)
                ctx_id = int(seg.context_id)  # type: ignore[arg-type]
                step_time_str = store.wire_time(step_now, local) or ""

                # Update segment summary if closed (uses real or fake model; <5m deterministic).
                if seg.status == "closed":
                    memory.summarize_segment(
                        sessions, seg.id, generate=generate, allow_optional=lambda: True,
                        search_engine=search_engine, now=end_now, model_name=model_label,
                    )
                    memory.summarize_context(
                        sessions, ctx_id, generate=generate, allow_optional=lambda: True,
                        now=end_now, model_name=model_label, tz=local,
                    )

                context_changed = last_context_id != ctx_id
                first_today = not first_activity_done

                with sessions() as db:
                    fired = signals.collect_signals(
                        db, ctx_id, now=step_now, tz=local, latest_segment=seg,
                        embeddings=embeddings, title_cache=title_cache,
                        resurface_threshold=resurface_threshold,
                    )
                    extra_long: list[dict[str, Any]] = []
                    if first_today:
                        other_ids = list(db.scalars(
                            select(Context.id).where(Context.status != "archived", Context.id != ctx_id)
                        ))
                        for other_id in other_ids:
                            lr = signals.detect_long_running(db, other_id, now=step_now, tz=local)
                            if lr is not None:
                                extra_long.append(lr)

                has_returned = any(s["signal"] == "returned" for s in fired)
                batches: list[tuple[dict[str, Any], list[dict[str, Any]]]] = []
                if (context_changed or has_returned or first_today) and fired:
                    batches.append((fired[0], fired))
                if first_today and extra_long:
                    extra_long.sort(key=lambda s: -s["strength"])
                    batches.append((extra_long[0], [extra_long[0]]))

                for primary, all_sigs in batches:
                    sig_name = primary["signal"]
                    signal_counts[sig_name] += 1
                    with sessions() as db:
                        limit_reason = plan._rate_limits_ok(db, primary["contextId"], sig_name, step_now)
                        dup = db.scalar(select(Insight.id).where(Insight.dedupe_key == primary["dedupeKey"])) is not None
                        dossier = plan.build_dossier(
                            db, primary["contextId"], primary, all_sigs,
                            now=step_now, web_allowed=False, tz=local,
                        )
                        prev_failed = store.is_failed_same_input(db, primary["dedupeKey"], dossier["inputHash"])

                    if limit_reason or dup or prev_failed:
                        reason = limit_reason or ("duplicate" if dup else "previously_failed")
                        skipped_counts[reason] += 1
                        if verbose:
                            print(f"\n[{step_time_str}] {primary['contextName']} | {sig_name} -> skipped ({reason})")
                        continue

                    if verbose:
                        print(f"\n[{step_time_str}] Context: {primary['contextName']} (id={primary['contextId']})")
                        print(f"  Signals: {json.dumps([{'signal': s['signal'], 'strength': s['strength'], 'facts': s['facts']} for s in all_sigs], ensure_ascii=False)}")

                    try:
                        raw_plan = generate(plan.PLANNER_PROMPT, dossier["payload"], plan.PlannerOut, tokens=240)
                        planned = raw_plan if isinstance(raw_plan, plan.PlannerOut) else plan.PlannerOut.model_validate(raw_plan)
                    except Exception as exc:
                        failed_counts["planner"] += 1
                        with sessions.begin() as db:
                            store.record_failure(db, primary["dedupeKey"], dossier["inputHash"], f"planner:{exc}", step_now)
                        if verbose:
                            print(f"  Planner FAILED: {exc}")
                        continue

                    if verbose:
                        print(f"  Planner JSON: {planned.model_dump_json()}")

                    if planned.skip or not planned.need.strip():
                        skipped_counts["planner_skipped"] += 1
                        with sessions.begin() as db:
                            store.record_failure(db, primary["dedupeKey"], dossier["inputHash"], "planner_skipped", step_now)
                        continue

                    with sessions() as db:
                        exec_res = plan.execute_actions(
                            db, planned.actions, context_id=primary["contextId"],
                            candidates=dossier["candidates"], now=step_now, web_allowed=False,
                            search_engine=search_engine, search_fn=search_fn, tz=local,
                        )
                    if verbose:
                        print(f"  Executed actions: {json.dumps(exec_res['executed'], ensure_ascii=False)}")

                    numbered_sources = plan._dedupe_and_number_sources(dossier["dossierSources"], exec_res["results"])
                    written = plan._run_writer(
                        need=planned.need,
                        why=planned.why,
                        context_name=dossier["contextName"],
                        signal_facts=primary.get("facts") or "",
                        numbered_sources=numbered_sources,
                        generate=generate,
                    )
                    if verbose:
                        print(f"  Validation drops: {json.dumps(written['drops'])}")

                    if not written["ok"]:
                        failed_counts["writer"] += 1
                        with sessions.begin() as db:
                            store.record_failure(db, primary["dedupeKey"], dossier["inputHash"], f"writer:{written['error']}", step_now)
                        if verbose:
                            print(f"  Writer FAILED: {written['error']}")
                        continue

                    why_line = (primary.get("facts") or planned.why or "")[:300]
                    with sessions.begin() as db:
                        row = Insight(
                            context_id=primary["contextId"],
                            signal=sig_name,
                            need=planned.need[:200],
                            why=why_line,
                            title=written["title"],
                            body=written["body"],
                            sources=written["sources"],
                            web_query=None,
                            status="new",
                            dedupe_key=primary["dedupeKey"],
                            input_hash=dossier["inputHash"],
                            model=model_label,
                            created_at=step_now,
                            updated_at=step_now,
                        )
                        db.add(row)
                        db.flush()

                    card_counts[sig_name] += 1
                    body_text = store.format_cited_text(written["body"], max_chars=2000)
                    sources_text = "; ".join(
                        f"[{s['number']}] {s['title']}" + (f" ({s.get('url') or s.get('path')})" if (s.get("url") or s.get("path")) else "")
                        for s in written["sources"]
                    )
                    card_info = {
                        "time": step_time_str,
                        "context": primary["contextName"],
                        "signal": sig_name,
                        "why": why_line,
                        "need": planned.need[:200],
                        "title": written["title"],
                        "body": body_text,
                        "sources": sources_text,
                        "drops": written["drops"],
                    }
                    cards.append(card_info)
                    csv_rows.append({
                        "time": step_time_str,
                        "context": primary["contextName"],
                        "signal": sig_name,
                        "need": planned.need[:200],
                        "title": written["title"],
                        "body": body_text,
                        "sources": sources_text,
                        "useful": "",
                        "comment": "",
                    })
                    if verbose:
                        print(f"  Card title: {written['title']}")
                        print(f"  Card why:   {why_line}")
                        print(f"  Card body:  {body_text}")
                        print(f"  Sources:    {sources_text}")

                last_context_id = ctx_id
                first_activity_done = True

            out_csv.parent.mkdir(parents=True, exist_ok=True)
            with out_csv.open("w", encoding="utf-8", newline="") as fh:
                writer = csv.DictWriter(fh, fieldnames=CSV_COLUMNS)
                writer.writeheader()
                writer.writerows(csv_rows)

            if verbose:
                print(f"\n=== Summary for {day} ===")
                print(f"Signals triggered: {dict(signal_counts)}")
                print(f"Cards produced:    {dict(card_counts)}")
                print(f"Skipped:           {dict(skipped_counts)}")
                print(f"Failed:            {dict(failed_counts)}")
                print(f"CSV written:       {out_csv} ({len(csv_rows)} rows)")

            return {
                "day": day,
                "segments": len(day_segments),
                "signals": dict(signal_counts),
                "cards": cards,
                "cardCounts": dict(card_counts),
                "skipped": dict(skipped_counts),
                "failed": dict(failed_counts),
                "csvPath": str(out_csv),
            }
        finally:
            engine.dispose()
    finally:
        temp_dir.cleanup()


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(
        description="Read-only replay evaluation CLI for the proactive 'For you' layer.",
    )
    parser.add_argument("--day", required=True, help="Local date to replay (YYYY-MM-DD)")
    parser.add_argument("--out", required=True, type=Path, help="Output CSV path for manual labelling")
    parser.add_argument("--fake", action="store_true", help="Use deterministic fake LLM instead of Gemma")
    parser.add_argument("--database", type=Path, default=DATABASE_PATH, help="Path to SQLite database (read-only)")
    parser.add_argument("--index-dir", type=Path, default=INDEX_DIR, help="Path to FAISS index directory (read-only)")
    parser.add_argument(
        "--resurface-threshold", type=float, default=signals.RESURFACE_SIMILARITY_THRESHOLD,
        help=f"Cosine similarity threshold for resurface signal (default {signals.RESURFACE_SIMILARITY_THRESHOLD})",
    )
    args = parser.parse_args(argv)
    run_replay(
        day=args.day,
        out_csv=args.out,
        database_path=args.database,
        index_dir=args.index_dir,
        fake=args.fake,
        resurface_threshold=args.resurface_threshold,
    )


if __name__ == "__main__":
    main()
