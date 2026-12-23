"""Local Ollama API adapter. No Ollama Python package is required."""
import httpx

from .llm import context_tokens

URL = "http://127.0.0.1:11434"


def call(path, payload=None):
    try:
        with httpx.Client(timeout=httpx.Timeout(120, connect=3), trust_env=False) as client:
            response = client.get(URL + path) if payload is None else client.post(URL + path, json=payload)
            response.raise_for_status()
            result = response.json()
            if not isinstance(result, dict):
                raise ValueError("Invalid Ollama response")
            if result.get("error"):
                raise ValueError(str(result["error"]))
            return result
    except httpx.HTTPError as exc:
        raise RuntimeError("Cannot reach local Ollama or the request failed. Start Ollama and check the selected model.") from exc


def get_models():
    models = call("/api/tags").get("models", [])
    found = []
    for item in models:
        name = item.get("name")
        if not isinstance(name, str) or not name:
            continue
        info = call("/api/show", {"model": name})
        capabilities = info.get("capabilities", [])
        local = not info.get("remote_host") and not name.endswith(":cloud")
        found.append(dict(name=name, size=item.get("size", 0),
                          usable=local and "completion" in capabilities,
                          reason="" if local and "completion" in capabilities else "Requires a local text-generation model"))
    return found


_CAPABILITIES: dict[str, list[str]] = {}


def capabilities(model):
    """What the model can do (cached per model name)."""
    if model not in _CAPABILITIES:
        _CAPABILITIES[model] = list(call("/api/show", {"model": model}).get("capabilities", []))
    return _CAPABILITIES[model]


def unload(model):
    """Free the model's memory now instead of after keep_alive (best effort: Ollama may be stopped).
    On an 8 GB Mac the built-in model fails to run (llama_decode -3) while Ollama still holds one."""
    try:
        call("/api/generate", {"model": model, "keep_alive": 0})
    except (RuntimeError, ValueError):
        pass


def generate(model, messages, max_tokens, temperature, schema=None, reasoning=0):
    payload = dict(model=model, messages=list(messages), stream=False,
                   options=dict(num_ctx=context_tokens(), num_predict=max_tokens, temperature=temperature),
                   keep_alive="5m")
    # Thinking models (e.g. qwen3) otherwise spend the whole token budget on hidden reasoning and
    # return an empty answer; Core's callers expect the answer directly, as from the built-in model.
    if "thinking" in capabilities(model):
        payload["think"] = bool(reasoning)
        payload["options"]["num_predict"] += reasoning
    if schema is not None:
        payload["format"] = schema
    result = call("/api/chat", payload)
    text = result.get("message", {}).get("content")
    if not isinstance(text, str):
        raise ValueError("Ollama returned no text")
    return text
