import os
import tempfile
import unittest
from unittest.mock import patch
from backend.server import settings

class SettingsTests(unittest.TestCase):
    def test_persistence_permissions_and_validation(self):
        with tempfile.TemporaryDirectory() as root, patch.dict(os.environ, {"XDG_CONFIG_HOME": root}):
            self.assertEqual(settings.preferences()["creativity"], "Balanced")
            settings.update({"creativity": "Precise", "workspaceName": "Core"})
            self.assertEqual(settings.preferences()["workspaceName"], "Core")
            settings.update({"graphNodeSize": 4, "graphGravity": 12})
            self.assertEqual(settings.preferences()["graphNodeSize"], 4)
            self.assertEqual(settings.preferences()["graphGravity"], 12)
            self.assertEqual(settings.path().stat().st_mode & 0o777, 0o600)
            for bad in ({"filesOnly": "true"}, {"quietStart": "25:99"}, {"unknown": True}, {"graphGravity": 0}, {"graphGravity": 21}, {"graphNodeSize": 9}, {"graphNodeSize": True}):
                with self.assertRaises(ValueError):
                    settings.update(bad)
            self.assertEqual(settings.preferences()["creativity"], "Precise")
