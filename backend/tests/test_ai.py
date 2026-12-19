import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import MagicMock, patch

from backend.AI import llm


class AITests(unittest.TestCase):
    def setUp(self) -> None:
        llm._model = None  # another test (test_rag's real model) may have loaded one in this process

    def tearDown(self) -> None:
        llm._model = None

    def test_lazy_gpu_model_reused_and_messages_forwarded(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "test.gguf"
            path.touch()
            instance = MagicMock()
            instance.create_chat_completion.return_value = {"choices": [{"message": {"content": "Answer"}}]}
            with patch.dict(os.environ, {"SECOND_BRAIN_MODEL_PATH": str(path)}), \
                    patch("llama_cpp.Llama", return_value=instance) as constructor:
                messages = [{"role": "user", "content": "Question"}]
                self.assertEqual(llm.generate_response(messages), "Answer")
                self.assertEqual(llm.generate_response(messages), "Answer")
                constructor.assert_called_once()
                kwargs = constructor.call_args.kwargs
                self.assertEqual(kwargs["n_gpu_layers"], -1)
                self.assertTrue(kwargs["flash_attn"])
                self.assertEqual(kwargs["n_ctx"], 4096)
                self.assertEqual(kwargs["n_threads"], 4)
                self.assertEqual(instance.create_chat_completion.call_args.kwargs["messages"], messages)

    def test_gpu_layers_can_be_turned_off(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "test.gguf"
            path.touch()
            with patch.dict(os.environ, {"SECOND_BRAIN_MODEL_PATH": str(path), "SECOND_BRAIN_GPU_LAYERS": "0"}), \
                    patch("llama_cpp.Llama", return_value=MagicMock()) as constructor:
                llm._get_model()
                self.assertEqual(constructor.call_args.kwargs["n_gpu_layers"], 0)

    def test_missing_model_and_invalid_messages_fail_without_download(self) -> None:
        with self.assertRaises(ValueError):
            llm.generate_response([])
        with self.assertRaises(ValueError):
            llm.generate_response([{"role": "unknown", "content": "text"}])
        with patch.dict(os.environ, {"SECOND_BRAIN_MODEL_PATH": "/tmp/secondbrain-nonexistent-model.gguf"}):
            with self.assertRaises(FileNotFoundError):
                llm.generate_response([{"role": "user", "content": "Hello"}])


if __name__ == "__main__":
    unittest.main()
