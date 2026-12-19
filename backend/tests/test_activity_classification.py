from datetime import datetime, timezone
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker
from backend.activity.model import Activity
from backend.activity.batch import Batch
from backend.activity.service import ClassificationService
from backend.activity.intake import insert_activity
from backend.database.main import Context, DesktopActivity, FileEvent, initialize_database


class Fake:
    def score(self, activities, contexts):
        return [[{'context_id': c['id'], 'name': c['name'], 'score': s}
                 for c, s in zip(contexts, [.9,.85])] for _ in activities]


class ClassificationTests(unittest.TestCase):
    def test_batch_snapshot_count_wait_and_source_payload(self):
        activity = Activity(source='desktop', event_type='text', payload={'content':'Python'})
        with patch('backend.activity.batch.monotonic', return_value=1):
            batch=Batch(2,5)
            batch.add(activity)
            self.assertFalse(batch.ready)
        activity.payload['content']='changed'
        with patch('backend.activity.batch.monotonic', return_value=7):
            self.assertTrue(batch.ready)
        snapshot=batch.drain()
        batch.add(Activity(source='browser',event_type='view'))
        self.assertEqual(snapshot[0].payload['content'],'Python')
        self.assertEqual(len(snapshot),1)
        self.assertFalse(batch.ready)

    def test_weak_ambiguous_empty_and_confident(self):
        contexts=[{'id':1,'name':'A'},{'id':2,'name':'B'}]
        activities=(Activity(source='file',event_type='modified'),)
        service=ClassificationService(Fake(),minimum=.7,gap=.15)
        ambiguous=service.classify(activities,contexts)[0]
        self.assertEqual((ambiguous.context_id,ambiguous.reason),(None,'ambiguous'))
        empty=service.classify(activities,[])[0]
        self.assertEqual((empty.context_id,empty.reason),(None,'no_candidates'))
        confident=service.classify(activities,contexts[:1])[0]
        self.assertEqual((confident.context_id,confident.reason,confident.source),(1,None,'file'))
        service.minimum=.95
        weak=service.classify(activities,contexts[:1])[0]
        self.assertEqual((weak.context_id,weak.reason),(None,'below_threshold'))

    def test_migration_candidates_distinct_and_persistence(self):
        with tempfile.TemporaryDirectory() as folder:
            engine=create_engine(f'sqlite:///{folder}/test.db')
            initialize_database(engine); initialize_database(engine)
            sessions=sessionmaker(bind=engine)
            with sessions.begin() as db:
                for i in range(7):
                    db.add(Context(name=str(i),description='description'))
                activity=Activity(source='desktop',event_type='window:activate',title='notes.md')
                insert_activity(db,activity)
            service=ClassificationService(Fake(),sessions)
            candidates=service.candidates()
            self.assertEqual(len(candidates),5)
            self.assertEqual(len({c['id'] for c in candidates}),5)
            service.persist(service.classify((activity,),candidates[:1]))
            with sessions() as db:
                row=db.scalar(select(DesktopActivity))
                self.assertEqual(row.context_id,candidates[0]['id'])
                self.assertEqual((row.assignment_status,row.assignment_method,row.assignment_revision),
                                 ('assigned','classifier',1))
            engine.dispose()

    def test_test_file_flushes_partial_batch_and_hides_expected_labels(self):
        import contextlib, io, json
        from backend.activity.main import test_file
        class Inspect:
            def score(self, activities, contexts):
                assert 'expected' not in activities[0].classification_text()
                return [[{'context_id':1,'name':'Work','score':.99}] for _ in activities]
        with tempfile.TemporaryDirectory() as folder:
            path=Path(folder)/'fixture.json'
            path.write_text(json.dumps({'contexts':[{'id':1,'name':'Work','description':'coding'}],
                'activities':[Activity(id='a',source='file',event_type='modified').record()],
                'expected_assignments':{'a':1}}))
            output=io.StringIO()
            with contextlib.redirect_stdout(output):
                test_file(path,ClassificationService(Inspect()),20,5)
            result=json.loads(output.getvalue().splitlines()[0])
            self.assertTrue(result['correct'])

    def test_actual_config_mapping_and_small_inference_batches(self):
        from backend.AI.classifier import ActivityClassifier, DEFAULT_PATH
        if not (DEFAULT_PATH/'onnx/model_int8.onnx').exists():
            self.skipTest('Download the experimental model first')
        classifier=ActivityClassifier(inference_batch_size=1)
        scores=classifier.score([Activity(source='browser',event_type='view',payload={'text':'Python programming'})],
            [{'id':1,'name':'Programming','description':'Learn Python'},{'id':2,'name':'Cooking','description':'Recipes'}])
        self.assertEqual(classifier.entailment,0)
        self.assertEqual(classifier.contradiction,1)
        self.assertEqual(len(scores[0]),2)
        self.assertGreater(scores[0][0]['score'],scores[0][1]['score'])
        instance=id(classifier._session)
        classifier.score([Activity(source='file',event_type='edit')],[{'id':1,'name':'Work'}])
        self.assertEqual(instance,id(classifier._session))

    def test_live_worker_accepts_new_activities_during_inference(self):
        from threading import Event
        from backend.activity.main import live
        started, release = Event(), Event()
        class Slow(Fake):
            def score(self, activities, contexts):
                started.set()
                assert release.wait(5)
                return super().score(activities,contexts)
        with tempfile.TemporaryDirectory() as folder:
            engine=create_engine(f'sqlite:///{folder}/live.db')
            initialize_database(engine)
            sessions=sessionmaker(bind=engine)
            with sessions.begin() as db:
                db.add(Context(name='Work'))
                insert_activity(db,Activity(source='file',event_type='modified',path='/notes.md'))
            polls=0
            def tick(seconds):
                nonlocal polls
                polls+=1
                if polls==1:
                    assert started.wait(5)
                    with sessions.begin() as db:
                        insert_activity(db,Activity(source='desktop',event_type='focus'))
                else:
                    release.set()
                    raise KeyboardInterrupt
            with patch('backend.activity.main.time.sleep',side_effect=tick):
                live(ClassificationService(Slow(),sessions),1,5)
            with sessions() as db:
                rows=list(db.scalars(select(FileEvent)))+list(db.scalars(select(DesktopActivity)))
                self.assertEqual(len(rows),2)
                self.assertTrue(all(row.assignment_status=='assigned' for row in rows))
            engine.dispose()
