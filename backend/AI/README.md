# Local CPU inference

```python
from backend.AI import generate_response

text = generate_response([
    {"role": "system", "content": "Answer briefly."},
    {"role": "user", "content": "What is a vector index?"},
], max_tokens=256)
```

`generate_response()` returns message content as a string. Loading happens on the
first call, once per Python process. Calls share the instance under an inference
lock. Pass conversation history explicitly; conversations are not stored here.

The default is `backend/models/qwen3.5-2b/Qwen3.5-2B-Q5_K_M.gguf`, CPU only,
4096 context tokens and 4 threads. The context window includes input, chat-template
tokens and generated tokens; overly long prompts must be shortened by the caller.
The model's embedded chat template is used. Response content may include reasoning
depending on the model/template; this module does not silently strip generated text.

Set these environment variables **before the first call**:

| Variable | Default |
| --- | --- |
| `SECOND_BRAIN_MODEL_PATH` | GGUF path above |
| `SECOND_BRAIN_N_CTX` | `4096` |
| `SECOND_BRAIN_N_THREADS` | `4` |

Download/reuse commands are in the root README. All model files are ignored by Git.
`backend/models/laya/` is reserved for the downloaded router model; its repository
is not imported or executed. Context/segment routing and RAG orchestration are
outside this implementation.
