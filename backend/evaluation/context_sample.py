"""Small offline context check with the real built-in model and a temporary database."""
from collections import defaultdict, Counter
from datetime import datetime, timezone, timedelta
from itertools import islice
from pathlib import Path
from time import perf_counter
from unittest.mock import patch

from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker

from backend.AI import provider, tools, llm
from backend.context import pipeline, review, queries
from backend.context.job import ContextJob
from backend.database.main import initialize_database, Segment, Context
from backend.embedding.main import OnnxModel, MODEL_NAME
from backend.server.jobs import Job
from .replay import store, SOURCES
from .score import records, metrics


def composition(db, actions):
    rows = {(source.__tablename__, key): seg for source in SOURCES
            for key, seg in db.execute(select(source.id, source.segment_id))}
    groups = defaultdict(Counter)
    for sources in actions.values():
        label = sources[0][0]
        if label['segment'] is None:
            continue
        segment = next((rows[r] for _,r in sorted(sources, key=lambda r: r[1][0] != 'browser_captures')
                        if rows[r] is not None), None)
        groups[segment][label['goal'] or 'one-off'] += 1
    print('Segment composition', dict(groups))


def run(preview=False, seeded=False):
    data = Path(__file__).resolve().parents[2] / 'evaluation/data-en'
    events = list(islice(records(data / 'events.jsonl'), 64))
    truth = {r['key']: r for r in islice(records(data / 'truth.jsonl'), len(events))}
    engine = create_engine("sqlite://")
    initialize_database(engine)
    sessions = sessionmaker(bind=engine)
    actions = defaultdict(list)
    for event in events:
        table, key, duplicate = store(sessions, event)
        label = truth[event['key']]
        if not duplicate and not label.get('retry'):
            actions[label['action']].append((label, (table, key)))
    now = datetime.fromtimestamp(events[-1]['at'], timezone.utc) + timedelta(hours=1)
    encode = ContextJob(None, OnnxModel().encode, MODEL_NAME).encode
    pipeline.run(sessions, encode, MODEL_NAME, now=now)
    with sessions() as db:
        initial = list(db.scalars(select(Segment)))
        composition(db, actions)
        print(len(initial), 'segments:', [(s.id, s.title[:50]) for s in initial])
    if preview:
        engine.dispose()
        return
    if seeded:
        queries.save_goal(sessions, None, "Core", "Build a local second-brain app with document indexing, semantic search and retrieval. Improve search performance.")
        queries.save_goal(sessions, None, "ML course", "Complete the machine learning coursework in ml-lab, evaluate dense retrieval and write lab reports.")

    def generate(prompt, payload, schema, tokens):
        start = perf_counter()
        result = tools.structured(prompt, payload, schema, tokens)
        print(round(perf_counter()-start, 1), schema.__name__, payload.get("title", "")[:55], result.model_dump())
        return result
    start = perf_counter()
    with patch.object(provider, 'get', return_value={'provider': 'builtin', 'model': ''}):
        for _ in range((len(initial)+review.PER_RUN-1)//review.PER_RUN):
            print(review.run(sessions, MODEL_NAME, Job('review', 1, None, 0), generate, now, encode=encode))
    print('Review seconds', round(perf_counter()-start, 1), llm.inference_device())
    with sessions() as db:
        final = {(source.__tablename__, key): (seg, ctx) for source in SOURCES
                 for key, seg, ctx in db.execute(select(source.id, source.segment_id, source.context_id))}
        composition(db, actions)
        print('Contexts', {c.id:c.name for c in db.scalars(select(Context))})
        print('Pending', len(list(db.scalars(review._pending(MODEL_NAME)))))
    scored = []
    for rows in actions.values():
        rows.sort(key=lambda r: r[1][0] != 'browser_captures')
        label = rows[0][0]
        if label['segment'] is None:
            continue
        goal = next((final[r][1] for _,r in rows if final[r][1] is not None), None)
        scored.append((label, {'goal':goal}))
    print(Counter((l['goal'],p['goal']) for l,p in scored))
    print(metrics(scored, 'goal'))
    engine.dispose()


if __name__ == '__main__':
    import argparse
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--seeded", action="store_true", help="Predefine Core and ML course as user goals")
    run(seeded=parser.parse_args().seeded)
