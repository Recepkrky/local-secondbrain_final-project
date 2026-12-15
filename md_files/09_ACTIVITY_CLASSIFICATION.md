# Experimental activity classification

The first classifier is `MoritzLaurer/ModernBERT-base-zeroshot-v2.0`, using only
`onnx/model_int8.onnx`, tokenizer JSON files and model configuration under
`backend/models/modernbert-zeroshot`. No alternate weights or generative LLM are
used. Replace `ActivityClassifier.score()` behind the classification service to
experiment with another model later.

Download the exact files again if needed:

```bash
hf download MoritzLaurer/ModernBERT-base-zeroshot-v2.0 onnx/model_int8.onnx tokenizer.json tokenizer_config.json special_tokens_map.json config.json --local-dir backend/models/modernbert-zeroshot
```

## Data flow

`backend/activity/model.py` defines a shared Activity: unique capture ID,
timezone-aware timestamp, source, event type, application/title/URL/path and a
source-specific payload. `classification_text()` formats observed information;
it excludes the capture ID, timestamp and expected labels. Payloads retain the
original collector records. Browser delivery stores an Activity in the same
transaction as its receipt, so retries do not create another activity. AT-SPI
publishes its existing observations. The file handler publishes notifications
after processing without changing indexing, embedding, or retry decisions.
Activity notification failure does not invalidate file indexing.

The existing ORM Activity row now includes capture_id, source, nullable context_id,
classification status, scores and error. Migration adds columns without deleting
history. Legacy records receive capture IDs when collected by the worker.

Collectors and the worker are separate processes sharing SQLite. Start the worker:

```bash
backend/venv/bin/python -m backend.activity.main --max-count 20 --max-wait 5 \
  --minimum-score .7 --minimum-gap .15 --inference-batch-size 8
```

Start browser HTTP ingestion, the desktop collector and the file watcher using
their existing commands. The worker does not start these collectors itself.
Only one live classification worker is allowed per project database, enforced by
an OS file lock. Incoming observations are durably saved even while inference runs.

The intake loop rotates `Batch` into detached tuples when its count or elapsed
waiting limit is reached, then continues collecting into a fresh Batch. A bounded
handoff queue feeds one worker thread. When full, backlog remains in SQLite;
accepted observations are not dropped. The worker blocks when no batch is ready
and does not run inference on idle loops. Shutdown flushes the partial batch and
drains accepted work. Queued records are reset to pending on restart. Failures
are retained with an error and status `failed`, not silently assigned a context.

## Candidates and decisions

The service selects five distinct contexts by the latest assigned Activity time.
Already-used contexts come first; newest Context.updated_at values fill unused
slots when fewer than five have usage history. IDs, context names and descriptions
are passed to the model, never segment names. No automatic context creation,
segment changes, Laya routing or LLM fallback is performed.

For each activity/context pair, the ONNX wrapper tokenizes a text pair:

- Premise: formatted observed activity information.
- Hypothesis: `This user activity belongs to NAME: DESCRIPTION.`

This is NLI input, not a generative prompt. The actual config maps entailment to
label 0 and not_entailment to label 1. The wrapper reads that mapping and computes
an independent softmax entailment score per pair, not a softmax across contexts.
Inference uses CPUExecutionProvider, four ORT threads, small pair batches and a
1024-token budget. Activity text is truncated before the hypothesis. Configure
`SECOND_BRAIN_CLASSIFIER_PATH` to select the local model directory. A lazy model
instance is reused across batches; empty candidate lists never load/run it.

Every activity gets its own score list and decision. The strongest score must
meet minimum-score and exceed the runner-up by minimum-gap. With one candidate,
only the score condition applies. Empty, weak or ambiguous results have
`context_id = NULL`. There is no real context called Uncategorized.

**The .7 score and .15 gap defaults are provisional experimental thresholds.**
NLI scores are not calibrated probabilities of user intent. Evaluate them on a
representative set before selecting production thresholds.

## Isolated test mode

```bash
backend/venv/bin/python -m backend.activity.main \
  --test-file backend/activity/examples/classification.json --max-count 1
```

The example contains `activities`, up to five distinct `contexts` (id, name,
description), and optional `expected_assignments` mapping capture IDs to context
IDs or null. Test mode uses the same Activity formatter, Batch and classification
service but supplies fixture candidates, never queries or writes real history,
and never starts collectors. Remaining partial batches flush at EOF. Expected
assignments are consulted only after classification for evaluation; they are not
model inputs. Each result prints candidate scores, selected context/unassigned,
and expected/correct when present.

An initial real CPU run scored the Python example 0.865 for Learn Python and
assigned it correctly. The sponsorship example scored 0.531 for Event planning
and remained unassigned at .7 despite expected context 2: 1/2 expected matches.
This deliberately records the conservative threshold's miss rather than tuning
thresholds to make the demonstration pass. It is not a quality benchmark.

## Validation

53 backend tests pass, including real ONNX scoring/model reuse, batching time/count
limits, ambiguity handling, isolated fixture evaluation, new arrivals during blocked
inference, and existing browser/file-indexing regressions. AT-SPI payload and timestamp
preservation was also checked with a mocked publisher, without recording live activity.

## Future Work

| Topic | Planned behavior |
|---|---|
| Queue | User chat, background classification, and future LLM jobs will share computing resources. Introduce a job queue that prioritizes user chat and controls concurrency and background processing budgets. Priority does not automatically interrupt a running job. |
| Segments | A context represents a long-running goal; a segment represents an episode of working toward it. A brief interruption should suspend the segment rather than immediately close it. Returning can resume it. Unrelated intervening activities must not become part of its content. Batch boundaries must not determine segment boundaries. |
| Uncategorized activities | Activities with context_id = NULL will be reconsidered when additional evidence becomes available. Related activities may later be assigned to an existing context or justify creating a new one. Define retention and cleanup rules. |
| Data optimization | Reduce unnecessary fields and duplicates, coalesce noisy events, and resolve browser–AT-SPI overlap while preserving brief but meaningful task changes. |
