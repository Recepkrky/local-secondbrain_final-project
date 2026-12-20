"""Local Ollama API adapter. No Ollama Python package is required."""
import httpx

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


def generate(model, messages, max_tokens, temperature, schema=None):
    payload = dict(model=model, messages=list(messages), stream=False,
                   options=dict(num_ctx=4096, num_predict=max_tokens, temperature=temperature),
                   keep_alive="5m")
    if schema is not None:
        payload["format"] = schema
    result = call("/api/chat", payload)
    text = result.get("message", {}).get("content")
    if not isinstance(text, str):
        raise ValueError("Ollama returned no text")
    return text
