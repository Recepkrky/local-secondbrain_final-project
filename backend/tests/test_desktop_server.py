from datetime import datetime, timezone
import io
import json
from pathlib import Path
import subprocess
import sys
import tempfile
from threading import Event
import unittest

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from backend.database.main import BrowserResource, DesktopActivity, File, initialize_database
from backend.server.desktop import Output, Server


class DesktopServerTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.database = self.root / 'test.db'
        self.engine = create_engine(f'sqlite:///{self.database}')
        initialize_database(self.engine)
        self.sessions = sessionmaker(bind=self.engine)
        self.output = io.StringIO()
        self.server = Server(Output(self.output), self.sessions, self.root / 'indexes')

    def tearDown(self) -> None:
        self.server.close()
        self.engine.dispose()
        self.temp.cleanup()

    def request(self, method: str, params: dict | None = None, request_id: int | str = 1) -> dict:
        future = self.server.handle_line(json.dumps({'id': request_id, 'method': method, 'params': params or {}}))
        if future:
            future.result(timeout=10)
        return json.loads(self.output.getvalue().splitlines()[-1])

    def test_status_files_and_existing_activity_schema(self) -> None:
        with self.sessions.begin() as database:
            database.add(File(path='/notes/café.md', hash='hash', index_status='indexed'))
            database.add(DesktopActivity(started_at=datetime.now(timezone.utc), type='window:activate',
                                         application='Code', data={'text': 'Example'}))
            database.add(BrowserResource(identity_key='item:example', event_id='capture-id', item_id='a'*64,
                                         main_type='item', adapter='medium', type='article_viewed',
                                         occurred_at=datetime(2026, 11, 2, 10, tzinfo=timezone.utc),
                                         url='https://medium.com/example', title='Example', data={'content': 'Article'}))
        state = self.request('status', request_id='status-1')
        self.assertEqual(state['id'], 'status-1')
        self.assertEqual(state['result']['files'], {'indexed': 1})
        self.assertEqual(state['result']['activities'], 1)
        self.assertEqual(state['result']['browserResources'], 1)
        files = self.request('files.list')['result']
        self.assertEqual(files['files'][0]['name'], 'café.md')
        self.assertIsNone(files['files'][0]['project_id'])
        self.assertEqual(self.request('activity.recent')['result'][0]['data'], {'text': 'Example'})
        browser = self.request('browser.recent')['result'][0]
        self.assertEqual(browser['occurredAt'], '2026-11-02T10:00:00.000Z')
        self.assertEqual(browser['data'], {'content': 'Article'})
        self.assertEqual(self.request('search', {'query': 'Docker'})['result']['results'], [])

    def test_bad_json_invalid_parameters_and_unknown_methods(self) -> None:
        self.server.handle_line('not json')
        self.assertEqual(json.loads(self.output.getvalue().splitlines()[-1])['error']['code'], 'parse_error')
        for request in [{'id': True, 'method': 'status'}, {'id': 1, 'method': 3},
                        {'id': 1, 'method': 'status', 'params': []}]:
            self.server.handle_line(json.dumps(request))
            self.assertIn('error', json.loads(self.output.getvalue().splitlines()[-1]))
        for method, params in [('search', {}), ('files.list', {'limit': True}),
                               ('files.list', {'offset': -1}), ('browser.recent', {'limit': 501})]:
            self.assertEqual(self.request(method, params)['error']['code'], 'invalid_params')
        self.assertEqual(self.request('does.not.exist')['error']['code'], 'unknown_method')

    def test_bounded_requests_are_released_and_shutdown_finishes_accepted_work(self) -> None:
        gate = Event()
        def wait(params):
            if not gate.wait(5):
                raise RuntimeError('test gate timed out')
            return {'done': True}
        self.server.handlers['wait'] = wait
        try:
            futures = [self.server.handle_line(json.dumps({'id': n, 'method': 'wait'})) for n in range(16)]
            self.assertEqual(self.request('status')['error']['code'], 'busy')
        finally:
            gate.set()
        for future in futures:
            future.result(timeout=10)
        self.assertIn('result', self.request('status'))
        self.assertTrue(self.request('shutdown')['result']['stopped'])
        self.assertTrue(self.server.stopped)

    def test_real_process_json_lines_and_eof_shutdown(self) -> None:
        requests = [{'id': 1, 'method': 'status'}, {'id': 'files', 'method': 'files.list'},
                    {'id': 3, 'method': 'unknown'}]
        result = subprocess.run([
            sys.executable, '-m', 'backend.server.desktop', '--database', str(self.database),
            '--index-dir', str(self.root / 'indexes'),
        ], input='\n'.join(map(json.dumps, requests))+'\n', text=True, capture_output=True, timeout=20)
        self.assertEqual(result.returncode, 0, result.stderr)
        messages = [json.loads(line) for line in result.stdout.splitlines()]
        self.assertEqual(messages[0]['event'], 'ready')
        responses = {message['id']: message for message in messages if 'id' in message}
        self.assertEqual(responses[1]['result']['chunks'], 0)
        self.assertEqual(responses['files']['result']['total'], 0)
        self.assertEqual(responses[3]['error']['code'], 'unknown_method')

    def test_native_and_python_logs_do_not_pollute_protocol_stdout(self) -> None:
        code = '''import os
from backend.server.desktop import Output, protocol_stream
output = Output(protocol_stream())
print('python log')
os.write(1,b'native log\\n')
output.result(7,{'ok':True})
'''
        result = subprocess.run([sys.executable, '-c', code], text=True, capture_output=True, timeout=10)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout), {'id': 7, 'result': {'ok': True}})
        self.assertIn('python log', result.stderr)
        self.assertIn('native log', result.stderr)

    def test_real_indexed_search_over_stdio(self) -> None:
        from backend.embedding.main import EmbeddingStore
        from backend.fileTrack.pipeline import FilePipeline

        source = self.root / 'containers.md'
        source.write_text('# Containers\nDocker containers package applications and their dependencies.')
        pipeline = FilePipeline(EmbeddingStore(self.root / 'indexes'), self.sessions, stable_seconds=0)
        indexed = pipeline.process(source)
        self.assertEqual(indexed['status'], 'indexed', indexed)
        result = subprocess.run([
            sys.executable, '-m', 'backend.server.desktop', '--database', str(self.database),
            '--index-dir', str(self.root / 'indexes'),
        ], input=json.dumps({'id': 42, 'method': 'search', 'params': {'query': 'Docker dependencies', 'k': 1}})+'\n',
            text=True, capture_output=True, timeout=60)
        self.assertEqual(result.returncode, 0, result.stderr)
        responses = [json.loads(line) for line in result.stdout.splitlines()]
        response = next(row for row in responses if row.get('id') == 42)
        self.assertNotIn('error', response, result.stderr)
        self.assertEqual(response['result']['results'][0]['file_id'], indexed['file_id'])
        self.assertIn('Docker', response['result']['results'][0]['chunk']['text'])


if __name__ == '__main__':
    unittest.main()
