import argparse
from datetime import timezone
import fcntl
import json
from pathlib import Path
from queue import Queue
from threading import Thread
import time
from uuid import uuid4

from sqlalchemy import select, update
from backend.database.main import Activity as Row, DATABASE_PATH, engine, initialize_database, session
from .batch import Batch
from .model import Activity
from .service import ClassificationService


def test_file(path: Path, service: ClassificationService, count: int, wait: float) -> None:
    fixture = json.loads(path.read_text())
    contexts = fixture['contexts']
    if len(contexts) > 5 or len({c['id'] for c in contexts}) != len(contexts):
        raise ValueError('Provide at most five distinct candidate contexts')
    expected = fixture.get('expected_assignments', {})
    batch = Batch(count, wait)
    correct = evaluated = 0
    def process(snapshot):
        nonlocal correct, evaluated
        for decision in service.classify(snapshot, contexts):
            result = {'activity_id': decision.activity_id, 'context_id': decision.context_id,
                      'status': 'assigned' if decision.context_id is not None else 'unassigned', 'scores': decision.scores}
            if decision.activity_id in expected:
                result['expected'] = expected[decision.activity_id]
                result['correct'] = decision.context_id == result['expected']
                correct += result['correct']; evaluated += 1
            print(json.dumps(result, ensure_ascii=False), flush=True)
    seen = set()
    for record in fixture['activities']:
        activity = Activity.from_record(record)
        if activity.id in seen:
            raise ValueError('Duplicate activity ID in test fixture')
        seen.add(activity.id)
        batch.add(activity)
        if batch.ready:
            process(batch.drain())
    remaining = batch.drain()
    if remaining:
        process(remaining)
    if evaluated:
        print(json.dumps({'correct': correct, 'evaluated': evaluated}))


def live(service: ClassificationService, count: int, wait: float) -> None:
    sessions = service.sessions
    binding = sessions.kw["bind"]
    database_path = Path(binding.url.database).resolve()
    initialize_database(binding)
    with (database_path.parent / '.activity-classifier.lock').open('w') as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as error:
            raise RuntimeError('Another classification worker is running') from error
        with sessions.begin() as db:
            db.execute(update(Row).where(Row.classification_status == 'queued').values(classification_status='pending'))
        queue = Queue(maxsize=8)
        def worker():
            while True:
                snapshot = queue.get()
                try:
                    if snapshot is None:
                        return
                    service.persist(service.classify(snapshot))
                except Exception as error:
                    with sessions.begin() as db:
                        db.execute(update(Row).where(Row.capture_id.in_([a.id for a in snapshot])).values(
                            classification_status='failed', classification_error=str(error)))
                    print(f'Classification failed: {error}', flush=True)
                finally:
                    queue.task_done()
        thread = Thread(target=worker, daemon=True)
        thread.start()
        batch = Batch(count, wait)
        try:
            while True:
                with sessions.begin() as db:
                    rows = list(db.scalars(select(Row).where(Row.classification_status == 'pending')
                        .order_by(Row.id).limit(count)))
                    observations = []
                    for row in rows:
                        if row.capture_id is None:
                            row.capture_id = str(uuid4())
                        record = row.data
                        if isinstance(record, dict) and all(k in record for k in ('id','source','event_type','timestamp','payload')):
                            activity = Activity.from_record(record)
                        else:
                            activity = Activity(id=row.capture_id, source=row.source or 'legacy', event_type=row.type,
                                timestamp=row.occurred_at.replace(tzinfo=timezone.utc), application=row.application,
                                title=row.name, payload=row.data)
                        observations.append(activity)
                        row.classification_status = 'queued'
                for activity in observations:
                    batch.add(activity)
                    if batch.ready:
                        queue.put(batch.drain())
                if batch.ready:
                    queue.put(batch.drain())
                time.sleep(.2)
        except KeyboardInterrupt:
            pass
        finally:
            remaining = batch.drain()
            if remaining:
                queue.put(remaining)
            queue.put(None)
            queue.join()
            thread.join()


def main() -> None:
    parser = argparse.ArgumentParser(description='Activity classification worker')
    parser.add_argument('--test-file', type=Path)
    parser.add_argument('--max-count', type=int, default=20)
    parser.add_argument('--max-wait', type=float, default=5)
    parser.add_argument('--minimum-score', type=float, default=.7)
    parser.add_argument('--minimum-gap', type=float, default=.15)
    parser.add_argument('--inference-batch-size', type=int, default=8)
    args = parser.parse_args()
    Batch(args.max_count, args.max_wait)
    from backend.AI.classifier import ActivityClassifier
    service = ClassificationService(ActivityClassifier(inference_batch_size=args.inference_batch_size),
                                    minimum=args.minimum_score, gap=args.minimum_gap)
    if args.test_file:
        test_file(args.test_file, service, args.max_count, args.max_wait)
    else:
        live(service, args.max_count, args.max_wait)


if __name__ == '__main__':
    main()
