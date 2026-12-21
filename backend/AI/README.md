# Local inference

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

The default is `backend/models/gemma-4-e2b/gemma-4-E2B-it-qat-UD-Q4_K_XL.gguf`, every layer on
the GPU (Metal on a Mac; a llama.cpp build without a GPU runs on the CPU), 4096 context tokens
and 4 threads. The context window includes input, chat-template
tokens and generated tokens; overly long prompts must be shortened by the caller.
The model's embedded chat template is used. Response content may include reasoning
depending on the model/template; this module does not silently strip generated text.

Set these environment variables **before the first call**:

| Variable | Default |
| --- | --- |
| `SECOND_BRAIN_MODEL_PATH` | GGUF path above |
| `SECOND_BRAIN_N_CTX` | `4096` |
| `SECOND_BRAIN_N_THREADS` | `4` |
| `SECOND_BRAIN_GPU_LAYERS` | `-1` (all; `0` = CPU only; a failed GPU load falls back to the CPU) |

Download/reuse commands are in the root README. All model files are ignored by Git.
`backend/models/laya/` is reserved for the downloaded router model; its repository
is not imported or executed. Segments and contexts are built by rules and BGE embeddings in
`backend/context`; hourly, the local model checks the least certain context decisions
(`backend/context/review.py`). The retired ModernBERT evaluation worker has been removed.
`tools.py` handles bounded read-only tool calls and validates structured responses
(`generate_response(..., json_schema=...)` constrains the reply to that JSON shape).
`background.py` validates file links. Proactive assistance lives in `backend/insights/`.
See [scheduling and permissions](../server/README.md).

### Model choice (18 Dec 2026)

Measured on an 8 GB M2 with 13 English questions over the indexed test files, through
`rag.answer`, two rounds each. A right answer must match the file, e.g. photosynthesis has
*two* stages, also when the question suggests three:

| Model (GGUF) | File | Right | Median answer, CPU | Median answer, GPU |
| --- | --- | --- | --- | --- |
| Qwen3.5-2B Q5_K_M (before) | 1.44 GB | 9/13 | 6.5 s | 2.5 s |
| Qwen3.5-4B Q4_K_M | 2.74 GB | 12/13 | 14.5 s | 4.5 s |
| Gemma 4 E2B Q4_K_M | 3.11 GB | 12–13/13 | 3.2 s | 1.1 s |
| **Gemma 4 E2B QAT UD-Q4_K_XL** (default) | 2.62 GB | 13/13 | — | 1.0 s |

- The Qwen 2B misread passages ("three stages") and its borderline answers changed between
  CPU and GPU (7/13 on the GPU). Gemma answers are shorter, which is most of its speed.
- GPU numbers use Metal with flash attention; loading takes 1–5 s instead of 3–26 s.
- A model's own knowledge stops around 2024 (Gemma says January 2025): asked about events of
  2022–2025, the models got 3–4 of 9 right. Up-to-date facts have to come from the files.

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
- **Grounding check:** a small model sometimes answers from its own knowledge anyway, even with a
  made-up `[n]`. The answer is embedded with the search model and compared with the passages;
  below `GROUNDED_MIN` (0.6 cosine) it does not count as from the files. Answers that forgot to
  cite get their closest passage as the source.
- **Follow-up questions:** the app sends the earlier turns (`history`); the last 3 go to the
  model before the new question, and the previous question is searched together with the new
  one, so "how many goals does he have?" still knows who "he" is.
  - With earlier turns, the earlier Qwen3.5 2B model sometimes answered the previous question, or repeated its
    previous answer, instead of the new one, and the answer came out as "not found". For
    example, "Is Messi the best player?" asked after the offside rule failed in about 1 of 10
    answers, and every time after a Turkish question.
  - Three changes fix this:
    - A follow-up says to answer only the question below.
    - Answers from the files are not sampled (`ANSWER_TEMPERATURE` 0).
    - A failed follow-up whose best passage scores at least `STRONG_MATCH` (0.70) is asked once
      more without the conversation; questions the files did not answer scored at most 0.67.
  - After the fix: 8 of 8 conversations answered, and 20 of 20 sampled answers.
- **Known limit:** bge-small is an English model, so Turkish questions find their files less
  reliably (lower scores, sometimes a wrong passage). A multilingual embedding model would fix it.

## Generation model: built-in Gemma or a local Ollama model

Settings → Generation model picks the model every generation uses (chat, tools, reminders, For you,
context review). The default is the built-in Gemma 4 E2B (llama.cpp, `llm.py`). A model served by a
local Ollama (`ollama.py`, `http://127.0.0.1:11434` only, no proxy, no cloud models) can be chosen
instead; the built-in model is then unloaded to free its memory. Structured (JSON schema) replies
work with both. The choice is kept in `~/.config/core/settings.json` (`provider.py`). The memory
check of optional jobs (`budget()` in `server/jobs.py`) still estimates the built-in model.
