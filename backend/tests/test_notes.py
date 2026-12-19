import io
import json
import tempfile
from pathlib import Path

from backend.server.main import Output, Server
from backend.tests.test_runtime import DatabaseTest


class NoteTests(DatabaseTest):
    def setUp(self):
        super().setUp()
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.stream = io.StringIO()
        self.server = Server(Output(self.stream), self.sessions)
        self.addCleanup(self.server.close)
        self.folder = self.root / "core"
        self.server.notes_folder = self.folder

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

    def test_listing_does_not_create_the_folder_and_saving_watches_it_once(self):
        from unittest.mock import Mock
        self.assertEqual(self.call("list")["result"]["notes"], [])
        self.assertEqual(self.call("count")["result"]["count"], 0)
        self.assertFalse(self.folder.exists())
        other = self.root / "projects"
        other.mkdir()
        watcher = Mock(roots=[other], files=[])
        watcher._lock = __import__("threading").Lock()
        self.server.watcher = watcher
        self.call("save", title="First", format="md", body="hello")
        self.assertTrue((self.folder / "First.note.md").is_file())
        watcher.update_targets.assert_called_once_with([other, self.folder.resolve()], [])
        watcher.roots = [other, self.folder.resolve()]
        self.call("save", title="Second", format="md", body="again")
        self.assertEqual(watcher.update_targets.call_count, 1)  # already watched
        # A notes folder inside a watched folder is not added again.
        watcher.roots = [self.root]
        self.call("save", title="Third", format="md", body="inside")
        self.assertEqual(watcher.update_targets.call_count, 1)
