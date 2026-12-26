import os
import sys
from pathlib import Path
from threading import Lock
from typing import Any, Sequence


DEFAULT_MODEL_PATH: Path = (Path(__file__).resolve().parents[1] / "models" / "gemma-4-e2b"
                            / "gemma-4-E2B-it-qat-UD-Q4_K_XL.gguf")
_model: Any = None
_device: str = "unloaded"
_load_lock = Lock()
_inference_lock = Lock()


def context_tokens() -> int:
    default = 8192
    try:
        value = int(os.environ.get("SECOND_BRAIN_N_CTX", default))
        return value if value > 0 else default
    except ValueError:
        return default


def gpu_layers() -> int:
    """Layers to put on the GPU: SECOND_BRAIN_GPU_LAYERS (default -1, every layer; 0 forces the
    CPU), or 0 when this llama.cpp build cannot offload (a CPU-only wheel)."""
    import llama_cpp

    if not llama_cpp.llama_supports_gpu_offload():
        return 0
    try:
        return int(os.environ.get("SECOND_BRAIN_GPU_LAYERS", "-1"))
    except ValueError:
        return -1


def inference_device() -> str:
    """"unloaded" until the first answer, then "gpu-offload" or "cpu"."""
    return _device if _model is not None else "unloaded"


def _get_model() -> Any:
    global _model, _device
    with _load_lock:
        if _model is None:
            from llama_cpp import Llama

            path = Path(os.environ.get("SECOND_BRAIN_MODEL_PATH", str(DEFAULT_MODEL_PATH))).expanduser().resolve()
            if not path.is_file():
                raise FileNotFoundError(f"Download the GGUF first or set SECOND_BRAIN_MODEL_PATH: {path}")
            settings = dict(
                model_path=str(path), flash_attn=True,
                n_ctx=context_tokens(),
                n_threads=int(os.environ.get("SECOND_BRAIN_N_THREADS", "4")),
                n_threads_batch=int(os.environ.get("SECOND_BRAIN_N_THREADS", "4")),
                verbose=False,
            )
            # Every layer on the GPU by default (Metal on a Mac). A model larger than the GPU memory
            # needs SECOND_BRAIN_GPU_LAYERS, e.g. 24 for Qwen3.5-9B on 6 GB.
            # If the GPU cannot hold the model (memory, driver), the CPU takes it.
            layers = gpu_layers()
            try:
                model = Llama(n_gpu_layers=layers, **settings)
            except (ValueError, RuntimeError, OSError) as error:
                if not layers:
                    raise
                print(f"llm: could not load the model on the GPU ({error}); using the CPU", file=sys.stderr)
                model, layers = Llama(n_gpu_layers=0, **settings), 0
            _model, _device = model, ("gpu-offload" if layers else "cpu")
        return _model


def unload() -> None:
    """Free the model before the process exits. Left to the interpreter's shutdown, llama.cpp's
    Metal device finds memory still in use and aborts the process."""
    global _model, _device
    # An answer still being generated keeps the model; do not hold up the exit for it.
    if not _inference_lock.acquire(timeout=5):
        return
    try:
        with _load_lock:
            if _model is not None:
                _model.close()
            _model, _device = None, "unloaded"
    finally:
        _inference_lock.release()


def generate_response(messages: Sequence[dict[str, str]], *, max_tokens: int = 512,
                      temperature: float = 0.2, json_schema: dict | None = None, reasoning: int = 0) -> str:
    """`json_schema` constrains the reply to JSON of that shape (llama.cpp grammar)."""
    if not messages or any(message.get("role") not in {"system", "user", "assistant"}
                           or not isinstance(message.get("content"), str) for message in messages):
        raise ValueError("Provide non-empty messages with a role and text content")
    if max_tokens < 1:
        raise ValueError("max_tokens must be positive")
    # One model instance is shared per process; calls use it sequentially.
    with _inference_lock:
        # A local Ollama model chosen in Settings (AI/provider.py, AI/ollama.py; from Hakan's branch)
        # replaces the built-in one; the built-in model is unloaded to free its memory.
        from . import ollama, provider
        selection = provider.get()
        if selection["provider"] == "ollama":
            global _model
            with _load_lock:
                if _model is not None:
                    _model.close()
                    _model = None
            return ollama.generate(selection["model"], messages, max_tokens, temperature, json_schema, **({"reasoning": reasoning} if reasoning else {}))
        model = _get_model()
        if "qwen35" in str(getattr(model, "metadata", {}).get("general.architecture", "")):
            return _qwen(model, messages, max_tokens, temperature, json_schema, reasoning)
        result = model.create_chat_completion(
            messages=[dict(message) for message in messages],
            max_tokens=max_tokens, temperature=temperature,
            **({"response_format": {"type": "json_object", "schema": json_schema}} if json_schema else {}),
        )
    from backend import debug
    if debug.DEBUG:
        debug.trace("completion", usage=result.get("usage"), finish=result["choices"][0].get("finish_reason"),
                    output=result["choices"][0]["message"]["content"], device=inference_device())
    return result["choices"][0]["message"]["content"] or ""


def _qwen(model, messages, limit, temperature, schema, reasoning):
    """Qwen3.5 ChatML. Constrain only the final answer, reserving space for it first."""
    from backend import debug
    prefix = "".join(f"<|im_start|>{m['role']}\n{m['content'].replace('<|', '< |')}<|im_end|>\n"
                     for m in messages) + "<|im_start|>assistant\n<think>\n"
    tokens = model.tokenize(prefix.encode(), add_bos=False, special=True)
    suffix = model.tokenize(b"\n</think>\n\n", add_bos=False, special=True)
    room = model.n_ctx() - len(tokens) - len(suffix) - 8
    if room <= 0:
        raise ValueError("Prompt exceeds the Qwen context window")
    budget = min(reasoning, room - limit)
    if budget > 0:
        draft = model.create_completion(tokens, max_tokens=budget, temperature=0,
                                        stop=["</think>", "<|im_end|>"])
        tokens += model.tokenize(draft["choices"][0]["text"].encode(), add_bos=False)[:budget]
        debug.trace("reasoning", usage=draft["usage"], finish=draft["choices"][0]["finish_reason"])
    options = {}
    if schema:
        import json
        from llama_cpp import LlamaGrammar
        options["grammar"] = LlamaGrammar.from_json_schema(json.dumps(schema), verbose=False)
    result = model.create_completion(tokens + suffix, temperature=temperature, max_tokens=min(limit, room),
                                     stop=["<|im_end|>", "<|im_start|>"], **options)
    answer = result["choices"][0]
    debug.trace("completion", usage=result["usage"], finish=answer["finish_reason"],
                output=answer["text"], device=inference_device())
    return answer["text"].strip()
