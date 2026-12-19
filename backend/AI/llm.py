import os
from pathlib import Path
from threading import Lock
from typing import Any, Sequence


DEFAULT_MODEL_PATH: Path = (Path(__file__).resolve().parents[1] / "models" / "qwen3.5-2b"
                            / "Qwen3.5-2B-Q5_K_M.gguf")
_model: Any = None
_load_lock = Lock()
_inference_lock = Lock()


def _get_model() -> Any:
    global _model
    with _load_lock:
        if _model is None:
            from llama_cpp import Llama

            path = Path(os.environ.get("SECOND_BRAIN_MODEL_PATH", str(DEFAULT_MODEL_PATH))).expanduser().resolve()
            if not path.is_file():
                raise FileNotFoundError(f"Download the GGUF first or set SECOND_BRAIN_MODEL_PATH: {path}")
            _model = Llama(
                model_path=str(path), n_gpu_layers=0,
                n_ctx=int(os.environ.get("SECOND_BRAIN_N_CTX", "4096")),
                n_threads=int(os.environ.get("SECOND_BRAIN_N_THREADS", "4")),
                n_threads_batch=int(os.environ.get("SECOND_BRAIN_N_THREADS", "4")),
                verbose=False,
            )
        return _model


def generate_response(messages: Sequence[dict[str, str]], *, max_tokens: int = 512,
                      temperature: float = 0.2, json_schema: dict | None = None) -> str:
    if not messages or any(message.get("role") not in {"system", "user", "assistant"}
                           or not isinstance(message.get("content"), str) for message in messages):
        raise ValueError("Provide non-empty messages with a role and text content")
    if max_tokens < 1:
        raise ValueError("max_tokens must be positive")
    model = _get_model()
    # One model instance is shared per process; calls use it sequentially.
    with _inference_lock:
        result = model.create_chat_completion(
            messages=[dict(message) for message in messages],
            max_tokens=max_tokens, temperature=temperature,
            **({"response_format": {"type": "json_object", "schema": json_schema}} if json_schema else {}),
        )
    return result["choices"][0]["message"]["content"] or ""
