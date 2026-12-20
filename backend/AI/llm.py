import os
import sys
from pathlib import Path
from threading import Lock
from typing import Any, Sequence


DEFAULT_MODEL_PATH: Path = (Path(__file__).resolve().parents[1] / "models" / "gemma-4-e2b"
                            / "gemma-4-E2B-it-Q4_0.gguf")
_model: Any = None
_load_lock = Lock()
_inference_lock = Lock()


def gpu_layers() -> int:
    layers = int(os.getenv("SECOND_BRAIN_GPU_LAYERS", "-1"))
    if layers < -1:
        raise ValueError("Use -1 for all layers, 0 for CPU or a positive layer count")
    if layers:
        from llama_cpp import llama_supports_gpu_offload
        if llama_supports_gpu_offload():
            return layers
    return 0


def inference_device() -> str:
    if _model is None:
        return "unloaded"
    params = getattr(_model, "model_params", None)
    return "gpu-offload" if getattr(params, "n_gpu_layers", 0) else "cpu"


def _get_model() -> Any:
    global _model
    with _load_lock:
        if _model is None:
            from llama_cpp import Llama

            path = Path(os.environ.get("SECOND_BRAIN_MODEL_PATH", str(DEFAULT_MODEL_PATH))).expanduser().resolve()
            if not path.is_file():
                raise FileNotFoundError(f"Download the GGUF first or set SECOND_BRAIN_MODEL_PATH: {path}")
            layers = gpu_layers()
            options = dict(
                model_path=str(path),
                n_ctx=int(os.environ.get("SECOND_BRAIN_N_CTX", "4096")),
                n_threads=int(os.environ.get("SECOND_BRAIN_N_THREADS", "4")),
                n_threads_batch=int(os.environ.get("SECOND_BRAIN_N_THREADS", "4")),
                verbose=False,
            )
            try:
                _model = Llama(n_gpu_layers=layers, **options)
            except (ValueError, RuntimeError, MemoryError) as exc:
                if not layers:
                    raise
                print(f"GPU load failed ({exc}). Retrying on CPU.", file=sys.stderr)
                _model = Llama(n_gpu_layers=0, **options)
            print(f"Core LLM loaded ({inference_device()})", file=sys.stderr)
        return _model


def generate_response(messages: Sequence[dict[str, str]], *, max_tokens: int = 512,
                      temperature: float = 0.2, json_schema: dict | None = None) -> str:
    if not messages or any(message.get("role") not in {"system", "user", "assistant"}
                           or not isinstance(message.get("content"), str) for message in messages):
        raise ValueError("Provide non-empty messages with a role and text content")
    if max_tokens < 1:
        raise ValueError("max_tokens must be positive")
    # One model instance is shared per process; calls use it sequentially.
    with _inference_lock:
        from . import provider, ollama
        selection = provider.get()
        if selection["provider"] == "ollama":
            global _model
            with _load_lock:
                if _model is not None:
                    _model.close()
                    _model = None
            return ollama.generate(selection["model"], messages, max_tokens, temperature, json_schema)
        model = _get_model()
        result = model.create_chat_completion(
            messages=[dict(message) for message in messages],
            max_tokens=max_tokens, temperature=temperature,
            **({"response_format": {"type": "json_object", "schema": json_schema}} if json_schema else {}),
        )
    return result["choices"][0]["message"]["content"] or ""
