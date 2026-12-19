import io
import json
from unittest.mock import Mock

from backend.server.main import Output, Server
from backend.tests.test_context import DatabaseTest


class NoteTests(DatabaseTest):
    def setUp(self):
        super().setUp()
        self.stream = io.StringIO()
        self.server = Server(Output(self.stream), self.sessions)
        self.addCleanup(self.server.close)
        self.folder = self.root / "core"
        self.server.watcher = Mock(folder=self.folder)

    def call(self, method, **params):
        self.server.handle_line(json.dumps(dict(id=1, method="notes." + method, params=params))).result(5)
        return json.loads(self.stream.getvalue().splitlines()[-1])

    def test_round_trip_rename_pin_and_delete(self):
        text = "# Résumé\n\n    print(1)  \n\n"
        note = self.call("save", title="Core", format="md", body=text)["result"]
        original = self.folder / "Core.note.md"
        self.assertEqual(original.read_bytes(), text.encode())
        self.assertEqual(self.call("list")["result"]["notes"], [note])
        note.update(format="txt", title="New", pinned=True, category="Research", takeaways=["Keep this"])
        changed = self.call("save", **note)["result"]
        self.assertFalse(original.exists())
        path = self.folder / "New.note.txt"
        self.assertEqual(path.read_text(), text + "\n\nKey takeaways\n- Keep this")
        self.assertEqual(changed["body"], text)
        self.assertEqual(changed["takeaways"], ["Keep this"])
        self.assertEqual(self.call("list")["result"]["notes"], [changed])
        self.assertEqual(self.call("count")["result"]["count"], 1)
        self.assertTrue(self.call("delete", **changed)["result"]["deleted"])
        self.assertFalse(path.exists())

    def test_protect_unrelated_files_conflicts_symlinks_and_external_changes(self):
        self.folder.mkdir()
        other = self.folder / "original.txt"
        other.write_text("protected")
        (self.folder / "alias.note.txt").symlink_to(other)
        self.assertFalse(self.call("list")["result"]["notes"])
        for title in ("../escape", "/absolute", "alias", ".hidden"):
            self.assertIn("error", self.call("save", title=title, format="txt", body="bad"))
        self.assertIn("error", self.call("delete", id="original.txt"))
        self.assertEqual(other.read_text(), "protected")
        args = dict(title="Test", format="txt", body="hello")
        note = self.call("save", **args)["result"]
        self.assertIn("error", self.call("save", **args))
        path = self.folder / note["id"]
        path.write_text("external edit")
        self.assertIn("error", self.call("save", **note))
        self.assertIn("error", self.call("delete", **note))
        self.assertEqual(path.read_text(), "external edit")
