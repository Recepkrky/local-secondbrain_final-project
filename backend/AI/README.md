# Local GGUF inference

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

The default is `backend/models/gemma-4-e2b/gemma-4-E2B-it-Q4_0.gguf`, with automatic GPU offload when supported,
4096 context tokens and 4 threads. The context window includes input, chat-template
tokens and generated tokens; overly long prompts must be shortened by the caller.
The model's embedded chat template is used. Response content may include reasoning
depending on the model/template; this module does not silently strip generated text.

Set these environment variables **before the first call**:

| Variable | Default |
| --- | --- |
| `SECOND_BRAIN_MODEL_PATH` | GGUF path above |
| `SECOND_BRAIN_GPU_LAYERS` | `-1` requests all layers, `0` forces CPU, positive values request partial offload |
| `SECOND_BRAIN_N_CTX` | `4096` |
| `SECOND_BRAIN_N_THREADS` | `4` |

Download/reuse commands are in the root README. All model files are ignored by Git.
`backend/models/laya/` is reserved for the downloaded router model; its repository
is not imported or executed. The recorder batches activity using cached BGE vectors.
Hourly review can ask the local model about uncertain assignments. It then classifies
changed segments using context centroids. ModernBERT stays in the evaluation path.
`tools.py` handles bounded read-only tool calls and validates structured responses.
`background.py` validates file links and drafts opt-in local recaps.
See [scheduling and permissions](../server/README.md).

## Answers from the user's files (RAG)

`rag.py` answers a question from the indexed files: the best passages from the semantic search
(`embedding/search.py`, chunk mode) become numbered sources, and `llm.py` writes an answer from
them, citing them as `[1]`. If no passage matches, the model is not called. The desktop
backend exposes it as the `ask` request (`backend/server/README.md`); in the terminal client:
`ask <question>`.

- **Files only** (default): when the passages do not answer the question, the model replies
  `NOT_FOUND` and the answer is "not found" (`basis: "none"`).
- **Files, then general knowledge** (`files_only: false`): the same first step; if the files do
  not answer, a second call answers from the model's own knowledge (`basis: "general"`), and the
  app marks it as not from the user's files.
- **Also from general knowledge** (`general: true`): no search, only the model's own answer;
  the app offers it under an answer from the files (or a "not found"), as a separate part.
- **Grounding check:** a 2B model sometimes answers from its own knowledge anyway, even with a
  made-up `[n]`. The answer is embedded with the search model and compared with the passages;
  below `GROUNDED_MIN` (0.6 cosine) it does not count as from the files. Answers that forgot to
  cite get their closest passage as the source.
- **Follow-up questions:** the app sends the earlier turns (`history`); the last 3 go to the
  model before the new question, and the previous question is searched together with the new
  one, so "how many goals does he have?" still knows who "he" is.
- **Known limit:** bge-small is an English model, so Turkish questions find their files less
  reliably (lower scores, sometimes a wrong passage). A multilingual embedding model would fix it.
