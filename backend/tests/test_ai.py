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

    def test_lazy_cpu_model_reused_and_messages_forwarded(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "test.gguf"
            path.touch()
            instance = MagicMock()
            instance.create_chat_completion.return_value = {"choices": [{"message": {"content": "Answer"}}]}
            with patch.dict(os.environ, {"SECOND_BRAIN_MODEL_PATH": str(path), "SECOND_BRAIN_GPU_LAYERS": "0"}), \
                    patch("llama_cpp.Llama", return_value=instance) as constructor:
                messages = [{"role": "user", "content": "Question"}]
                self.assertEqual(llm.generate_response(messages), "Answer")
                self.assertEqual(llm.generate_response(messages), "Answer")
                constructor.assert_called_once()
                kwargs = constructor.call_args.kwargs
                self.assertEqual(kwargs["n_gpu_layers"], 0)
                self.assertEqual(kwargs["n_ctx"], 8192)
                self.assertEqual(kwargs["n_threads"], 4)
                self.assertEqual(instance.create_chat_completion.call_args.kwargs["messages"], messages)

    def test_unload_frees_the_model_once(self) -> None:
        model = MagicMock()
        with patch.object(llm, "_model", model), patch.object(llm, "_device", "gpu-offload"):
            llm.unload()
            llm.unload()
            self.assertEqual(llm.inference_device(), "unloaded")
        model.close.assert_called_once_with()

    def test_automatic_gpu_offload_and_cpu_only_build(self):
        with patch.dict(os.environ, {"SECOND_BRAIN_GPU_LAYERS": "-1"}), \
                patch("llama_cpp.llama_supports_gpu_offload", return_value=True) as supports:
            self.assertEqual(llm.gpu_layers(), -1)
            del os.environ["SECOND_BRAIN_GPU_LAYERS"]
            self.assertEqual(llm.gpu_layers(), -1)
            os.environ["SECOND_BRAIN_GPU_LAYERS"] = "10"
            self.assertEqual(llm.gpu_layers(), 10)
            supports.return_value = False
            self.assertEqual(llm.gpu_layers(), 0)

    def test_failed_offload_load_retries_on_cpu(self):
        with tempfile.NamedTemporaryFile() as model, \
                patch.dict(os.environ, {"SECOND_BRAIN_MODEL_PATH": model.name}), \
                patch.object(llm, "gpu_layers", return_value=-1), \
                patch("llama_cpp.Llama", side_effect=[ValueError("Insufficient memory"), object()]) as load:
            self.assertEqual(llm.inference_device(), "unloaded")
            llm._get_model()
            self.assertEqual([c.kwargs["n_gpu_layers"] for c in load.call_args_list], [-1, 0])
            self.assertEqual(llm.inference_device(), "cpu")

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
