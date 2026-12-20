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
            self.assertEqual(settings.path().stat().st_mode & 0o777, 0o600)
            for bad in ({"filesOnly": "true"}, {"quietStart": "25:99"}, {"unknown": True}):
                with self.assertRaises(ValueError):
                    settings.update(bad)
            self.assertEqual(settings.preferences()["creativity"], "Precise")
