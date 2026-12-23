import io
import json
from unittest.mock import patch

from backend.database.main import Conversation, Message, initialize_database
from backend.server import chats
from backend.server.main import Server, Output
from backend.tests.test_runtime import DatabaseTest
from backend.tests.test_server import FakeSearch


class ChatTests(DatabaseTest):
    def start(self, chat=None, text="Question"):
        return chats.begin(self.sessions, {"id":chat, "query":text})

    def test_paging_and_rename(self):
        first = self.start()
        for _ in range(30):
            self.start(first["id"])
        other = self.start()
        initialize_database(self.engine)
        chats.rename(self.sessions, dict(id=first["id"], title="My chat"))
        self.assertIn(dict(id=first["id"], title="My chat"), chats.listing(self.sessions))
        page = chats.page(self.sessions, first)
        self.assertTrue(page["more"])
        self.assertEqual(len(page["turns"]), 30)
        earlier = chats.page(self.sessions, dict(first, before=page["turns"][0]["id"]))
        self.assertEqual([t["id"] for t in earlier["turns"]], [first["messageId"]])
        self.assertEqual(len(chats.page(self.sessions, other)["turns"]), 1)

    @patch("backend.server.chats.count_tokens", side_effect=len)
    @patch("backend.AI.llm.generate_response", return_value="An answer [1]")
    def test_saved_ask(self, generate, count):
        output = io.StringIO()
        server = Server(Output(output), self.sessions, FakeSearch())
        self.addCleanup(server.close)
        def call(method, **params):
            server.handle_line(json.dumps(dict(id=1, method=method, params=params))).result(timeout=5)
            return json.loads(output.getvalue().splitlines()[-1])["result"]
        first = call("chats.begin", query="What is offside?")
        reply = call("ask", query="What is offside?", messageId=first["messageId"])
        self.assertEqual(reply["basis"], "files")
        # Historical secondary replies remain visible after removing the extra button.
        chats.save(self.sessions, first["messageId"], dict(answer="Additional reply", basis="general", sources=[], cited=[]), general=True)
        second = call("chats.begin", id=first["id"], query="Explain more")
        call("ask", messageId=second["messageId"], query="Explain more")
        self.assertIn("What is offside?", str(generate.call_args.args))
        turns = call("chats.page", id=first["id"])["turns"]
        self.assertEqual(turns[0]["answer"], reply)
        self.assertEqual(turns[0]["general"]["answer"]["basis"], "general")

    @patch("backend.server.chats.count_tokens", side_effect=len)
    @patch("backend.AI.llm.context_tokens", return_value=3200)
    def test_rolling_memory_and_failed_compaction(self, window, count):
        first = self.start()
        current = first
        events = []
        prompt = [dict(role="system", content="Rules"), dict(role="user", content="Now")]
        def fill(current):
            for _ in range(6):
                chats.save(self.sessions, current["messageId"], dict(answer="a"*210, basis="general", sources=[], cited=[]))
                current = self.start(first["id"], "Now")
            return chats.Memory(self.sessions, current["messageId"], events.append), current
        memory, current = fill(current)
        with patch("backend.AI.llm.generate_response", return_value='{"memory":"secret checkpoint"}'):
            result = memory.prompt(prompt)
        self.assertIn("secret checkpoint", str(result))
        self.assertIn("a"*210, str(result))
        self.assertEqual(events, [True, False])
        self.assertNotIn("secret checkpoint", str(chats.page(self.sessions, first)))
        previous = memory.cursor
        memory, current = fill(current)
        with patch("backend.AI.llm.generate_response", return_value="bad"), self.assertRaises(ValueError):
            memory.prompt(prompt)
        self.assertEqual(self.rows(Conversation)[0].summarized_until_message_id, previous)
        with patch("backend.AI.llm.generate_response", return_value='{"memory":"updated"}') as generate:
            memory.prompt(prompt)
        self.assertIn("secret checkpoint", str(generate.call_args.args))
        self.assertGreater(memory.cursor, previous)
        self.assertEqual(len(self.rows(Message)), 25)
