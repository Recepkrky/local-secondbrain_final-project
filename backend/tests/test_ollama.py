import json
import tempfile
import unittest
from unittest.mock import patch
from backend.AI import ollama, provider, llm

class OllamaTests(unittest.TestCase):
    def test_lists_only_local_completion_models_as_usable(self):
        with patch.object(ollama, "call", side_effect=[
            {"models": [{"name": "chat"}, {"name": "embedding"}, {"name": "remote:cloud"}]},
            {"capabilities": ["completion"]}, {"capabilities": ["embedding"]},
            {"capabilities": ["completion"], "remote_host": "https://example.com"}]):
            self.assertEqual([m["usable"] for m in ollama.get_models()], [True, False, False])

    def test_persists_selection_and_routes_schema(self):
        with tempfile.TemporaryDirectory() as folder, patch.dict("os.environ", {"XDG_CONFIG_HOME": folder}):
            self.assertEqual(provider.get()["provider"], "builtin")
            provider.save({"provider": "ollama", "model": "example"})
            ollama._CAPABILITIES.clear()
            with patch.object(ollama, "call", return_value={"message": {"content": '{"ok":true}'}}) as call:
                with patch.object(llm, "_model", None):
                    result = llm.generate_response([{"role": "user", "content": "test"}],
                        json_schema={"type": "object"})
                self.assertTrue(json.loads(result)["ok"])
                payload = call.call_args.args[1]
                self.assertEqual(payload["model"], "example")
                self.assertEqual(payload["format"], {"type": "object"})
                self.assertFalse(payload["stream"])
                self.assertEqual(payload["options"]["num_ctx"], 4096)

    def test_thinking_models_answer_without_thinking(self):
        ollama._CAPABILITIES.clear()
        replies = [{"capabilities": ["completion", "thinking"]}, {"message": {"content": "Ankara"}},
                   {"message": {"content": "again"}}]
        with patch.object(ollama, "call", side_effect=replies) as call:
            self.assertEqual(ollama.generate("qwen3:1.7b", [{"role": "user", "content": "x"}], 32, 0), "Ankara")
            self.assertIs(call.call_args.args[1]["think"], False)
            ollama.generate("qwen3:1.7b", [{"role": "user", "content": "y"}], 32, 0)
            self.assertEqual(call.call_count, 3)  # capabilities asked once

    def test_switching_back_unloads_the_ollama_model(self):
        import io
        from backend.server.main import Output, Server
        with tempfile.TemporaryDirectory() as folder, patch.dict("os.environ", {"XDG_CONFIG_HOME": folder}):
            provider.save({"provider": "ollama", "model": "qwen3:1.7b"})
            server = Server(Output(io.StringIO()), None, search_engine=None)
            self.addCleanup(server.close)
            with patch.object(ollama, "unload") as unload:
                self.assertEqual(server.select_model({"provider": "builtin"})["provider"], "builtin")
            unload.assert_called_once_with("qwen3:1.7b")

    def test_missing_message_is_an_error(self):
        with patch.object(ollama, "call", return_value={}):
            with self.assertRaises(ValueError):
                ollama.generate("example", [], 32, 0)
