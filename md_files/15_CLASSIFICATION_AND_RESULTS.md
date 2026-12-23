
**22 December 2026 · hakan working tree**
This describes the code after the correction schema and fallback changes. The latest saved Qwen run predates those changes. Its results cannot tell us how well the current context classifier works.

## What worked best?

| Question | Best evidence so far |
|---|---|
| Which approach grouped activities best? | Tuned hybrid BGE matching. **63.43% segment F1** in a complete English one-day replay after review. It also reached **62.15%** without an LLM on ten held-out synthetic days. |
| Which approach grouped long-running goals best? | Earlier Hakan with Gemma reached **62.12% context F1** on the mixed-language day. It produced only one context and absorbed unrelated work. This score overstates how useful the result was. |
| Which complete run was fastest? | The preserved Recep baseline with Gemma, **54 seconds**. Its context F1 was **36.51%**. |
| Is reasoning worth the cost? | Unproven. The most recent reasoning run took almost 19 minutes to process 129 of 390 deliveries. It stopped before completing a day. |
| Did we measure file linking? | We tested the mechanics and inspected examples. We have no labeled end-to-end file-link accuracy benchmark. |

**My recommendation** is to retain hybrid matching as the segmentation baseline. We have no convincing winner for contexts. Compare the current code with reasoning off and on, changing only that switch. Judge the quality of the named goals as well as the pairwise scores.

## 1. What the system is trying to learn

An **observation** is a collector record, such as a focused window or a browser event. An **activity** in the classifier is a cleaned item that can represent several records. A **segment** groups actions serving one immediate task during a work session. A **context** represents a goal that can continue for weeks or months across sessions.

Imagine this intended result. The timings are illustrative.

| Time | Observation | Intended segment | Intended context |
|---|---|---|---|
| 09:00 | Edit retrieval.py in Core | Improve retrieval | Develop Core |
| 09:10 | Watch a FAISS tutorial about vector search | Improve retrieval | Develop Core |
| 09:15 | Send a brief prescription pickup email | Personal errand | Unassigned |
| 09:16 | Return to retrieval.py | Resume improve retrieval | Develop Core |
| 14:00 | Implement browser capture retries | Fix capture delivery | Develop Core |
| 16:00 | Complete a FAISS course assignment | Retrieval lab | ML course |

The email must survive. Its time belongs to the errand. The course and Core may use identical technology while serving different goals. This example is a target. The latest complete run still failed to join the nine Core tutorials to the main coding segment.

## 2. Current processing flow

~~~text
Desktop focus spans                  Browser extension deliveries
        |                                        |
        +---------- SQLite source records -------+
                            |
             32 arrivals or 20 seconds
                            |
        Clean, match paired records, extract terms
                            |
              BGE vectors for distinct texts
                            |
          Rebuild open sessions in time order
                            |
        Score candidates and save segment membership
                            |
             Session closes after a 45 min gap
                            |
            Hourly review or manual Classify
                            |
          Check selected activities with the LLM
           /                                   \
     valid correction                  keep or invalid correction
           |                                     |
      updated groups                        original group
           +-----------------+-------------------+
                             |
         Retrieve context candidates and ask the LLM
                             |
           existing goal / new goal / unassigned
~~~

### Capture, batches and session boundaries

- The recorder writes source rows before triggering the background worker. An identical browser delivery ID is acknowledged once. Reusing the ID with different content is a conflict.
- The worker runs when 32 rows accumulate or 20 seconds pass from the first pending arrival. It resets the pending counter before processing, so arrivals can trigger the next run. It reads from SQLite and revisits active groups. There is no immutable 32-row segment boundary.
- With no arrivals, a five-minute maintenance pass checks whether sessions have closed. It does not run automatic goal classification.
- A gap of **45 minutes or more** from the running session end starts a new session. A still-focused window can keep the session open. Active spans can affect session timing even if later excluded as noise. A segment can resume within the session. Work after a long break can share the same context through a new segment.
- Hourly review runs through the shared inference queue. Manual classification also excludes the newest segment. Explicit user requests have higher priority, but a running background job is not preempted. An automatic job blocked by memory pressure skips its slot. Two-hour proactive assistance is separate.

### What reaches BGE

| Source | Main description | Possible additional content |
|---|---|---|
| Editor or terminal | Recognized folder, filename, command or cleaned title | Accessible text when present in the stored payload |
| YouTube | Video title and channel | Description or transcript if captured |
| Gmail or Outlook | Subject | Email body |
| GitHub | Owner and repository | Description |
| Article, paper or Google document | Title | Content, abstract or text |

Core does not routinely append a source label such as “Google” to the vector input. Some app or site text may remain in titles. The standard desktop focus-span path often has only metadata. The system cannot extract keywords from content it never received.

Idle rows, Core's own window, recognized system/player windows, empty or generic titles and specific file-picker noise are excluded from semantic grouping. Watcher file events are excluded here. Short duration alone no longer removes a meaningful action. The cleaner recognizes Linux names such as firefox_firefox and Google-chrome. A matching browser capture enriches the window, preferring a window covering the event and otherwise the nearest matching start within an hour. Both source references can survive in one item. This is title/time matching and can still misidentify repeated pages.

### Keyword score and embeddings

[Keyword extraction](../backend/context/keywords.py) uses a bounded approximation of TF-IDF. It case-folds text, extracts word-like tokens, removes stopwords and retains at most 256 frequent terms per document. Input is capped at 24,000 characters. Let f be a term's frequency in the document, N the running document count and df its running document frequency.

~~~text
TF        = 1 + ln(f)
IDF       = 1 + ln((1 + N) / (1 + df))
termScore = TF × IDF
~~~

The extra 1 keeps common terms from receiving zero weight. The top 16 terms are appended to the description. Identical content can reuse a SHA-256 keyed cache of 512 entries. The vocabulary is bounded at 12,000 terms and counts decay when N reaches 4,096. Eviction and decay make this different from exact corpus-wide TF-IDF.

BGE-small-en-v1.5 embeds **one combined string** per distinct description. The runtime caches up to 4,096 descriptions. There are no separate title and content vectors or 35/65 weighting in this implementation.

~~~text
unit(v) = v / ||v||                  for nonzero v
cos(x,y) = (x · y) / (||x|| ||y||)
         = x · y                     when both vectors have unit length
~~~

Cosine is a similarity score. A score of 0.80 does not mean an 80% chance of a common goal.

## 3. How segmentation changed

### Early Hakan implementation

At Git commit 4c28e74 the matcher considered up to five recent candidates, used a 15-minute closure rule and compared an incoming vector x with a segment centroid and the single best representative. With gap in seconds:

~~~text
w = 0.30 × exp(−max(0, gap) / 300)
score = (1 − w) × centroidCosine + w × bestRepresentativeCosine
        + 0.02 × sharedResource
~~~

The winner needed centroid similarity ≥ 0.70, score ≥ 0.79 and a lead ≥ 0.055 when there was a runner-up. A conflicting repository or folder raised the effective score requirement to 0.96. Weak items could not match. This historical formula is separate from the version used in the first saved Gemma comparison.

### Recep baseline and the first Hakan versus Recep replay

The preserved [comparison implementation](../backend/context/comparison/flow.py) uses average-linkage clustering within each 45-minute-gap session. Both first-day Gemma runs started with identical segment membership for all 308 logical actions.

1. Group occurrences with identical embedding text. Compute pairwise cosine between distinct descriptions.
2. Add 0.10 if two web descriptions have matching labels and qualifying timestamps within 180 seconds.
3. Start each distinct description in its own group. For groups A and B compute the mean over all cross-group pairs.

~~~text
pair(i,j) = cos(xᵢ,xⱼ) + 0.10 × webContinuity(i,j)
similarity(A,B) = sum of pair(i,j) for i in A, j in B / (|A| × |B|)
~~~

4. Merge the highest eligible pair and repeat. The normal threshold is 0.60. If either group has under 60 seconds, require 0.70 unless web continuity links the groups.
5. Weak shell items favor the busiest project group, otherwise nearby work within ten minutes. Unmatched weak items are clustered separately. This baseline also filters desktop spans shorter than five seconds.

This approach can gather related work across interruptions. It can also merge unrelated activities with similar browser formatting. One historical segment mixed 22 Core actions with 18 novel-writing actions.

### First Qwen candidate matcher

The next version processed activities chronologically, comparing the five most recent segments. It used the top-three formula below with a 0.70 centroid floor, 0.79 score threshold, 0.055 margin, 600-second decay and a 0.02 resource bonus. The first 97 actions produced 40 segments. Three separate segments had the title “core: retrieval.py”. An earlier segment could fall outside the recent five, and similar competing fragments could repeatedly fail the margin check.

### Current hybrid matcher

[Current matching code](../backend/context/flow.py) rebuilds the session in occurrence order. Each incoming item has a vector x, a time interval and optional resource references called anchors.

**Candidate selection.** Take the three most recently used groups. Among the remaining groups, take the two highest centroid similarities. For a non-weak item, an older group sharing an anchor and identical text can replace the last candidate. This still requires the scoring checks. Up to five groups receive full scores, although finding the older neighbors requires scanning the session centroids.

**Representations.** An unpaired point event gets a synthetic weight of 30 seconds. A desktop span uses elapsed time. For item i let dᵢ = max(secondsᵢ, 1). The live centroid uses all items. The persisted draft excludes weak items when stronger items exist.

~~~text
c = unit(Σ dᵢ × xᵢ)
C = cos(x,c)
R = mean of the highest min(3, number of distinct descriptions)
    cosine scores between x and the group's description vectors
gap = max(0, incoming start − last group item's end), in seconds
w = 0.35 × exp(−gap / 600)
S = (1 − w) × C + w × R + bonus × sharedAnchor
~~~

The selected bonus is **0**. Anchors still influence candidate retrieval and context hints. The temporal term affects the balance between C and R. It never adds points merely because two actions happened close together. At zero gap the representative weight is 35%. After ten minutes it is about 12.9%. With fewer than three descriptions a single match still has more influence.

**Decision.** Rank by S. Accept the best candidate only if all applicable tests pass.

| Test | Current value |
|---|---:|
| Winner's centroid similarity C | ≥ 0.60 |
| Winner's score S | ≥ 0.65 |
| Winner's S minus second-best S, when present | ≥ 0.03 |

Otherwise start a new group, including when there are no candidates. The code does not leave the action in a separate ambiguity queue. A later review may repair the split.

**Worked example.** A tutorial arrives two minutes after coding. Suppose C = 0.68 and its three best matches are 0.82, 0.76 and 0.70. Then R = 0.76, w ≈ 0.287 and S ≈ 0.703. A runner-up at 0.66 leaves a 0.043 lead, so the tutorial joins. A runner-up at 0.69 leaves only 0.013, so it starts a new segment. These are illustrative numbers.

The stored title is the description with the most accumulated topical seconds. The leading anchor is stored only if it accounts for at least 40% of topical time. Stored active seconds sum item durations rather than the wall-clock span from first to last event. Point weights and overlap mean this is an estimate.

## 4. How context assignment changed

### Recep's rule-first approach

The [preserved pipeline](../backend/context/comparison/pipeline.py) makes decisions using resource rules and embeddings. In our replay harness classification runs hourly or manually. The LLM reviews a subset afterward.

For context G, use trusted closed segments from rule-based, new-context or explicit user assignments. Similarity-only assignments do not pull the centroid toward themselves. Let tₛ be a segment's active seconds and cₛ its unit centroid.

~~~text
contextVector(G) = unit(Σ tₛ × cₛ)
contextSimilarity(s,G) = cₛ · contextVector(G)
~~~

1. Segments of at least 120 seconds can contribute anchors. A unique matching anchor wins. If multiple contexts share it, choose the nearest centroid among them.
2. Without an anchor match, the baseline excludes incompatible anchored candidates. A similarity match needs at least 0.70 and a lead of at least 0.03. A missing runner-up counts as zero.
3. An eligible unmatched segment with at least 600 seconds can open a provisional context. Shorter unmatched segments of at least 120 seconds each can open one jointly if at least two share an anchor or cluster at 0.70 without anchors, and their combined time reaches 600 seconds.
4. The [baseline reviewer](../backend/context/comparison/review.py) considers up to six previously unchecked closed segments of at least 30 seconds, largest first. It checks similarity assignments below 0.85 or unassigned segments with a best score of at least 0.50. It offers up to three contexts. A move must agree with the highest embedding score. The model can confirm, remove or leave a decision unclear. It does not repair activity membership.

The historical “Metro line map” context demonstrates the risk of letting elapsed time alone establish a long-term goal.

### Hakan's two-stage approach today

[Review code](../backend/context/review.py) selects up to six eligible closed, unassigned segments for the active embedding model. Five slots favor recent endings and one favors the oldest pending work. Already reviewed and explicitly assigned segments are protected. Correction examines larger groups first. It does not submit the entire history.

#### Stage A — Are the right activities together?

- Reconstruct paired source rows as one item. Use distinct descriptions and cached vectors. Rank descriptions by cosine to the segment centroid. The prompt offers the most representative and up to 11 weakest others, with compact titles and keywords.
- Neighbor candidates come from the remaining selected segments. They must overlap or be separated by less than 45 minutes and have centroid cosine ≥ 0.45.
- Skip a single description with no neighbors. Also skip a single-app group without neighbors if even its weakest match is ≥ 0.92.
- A single description with neighbors permits only keep or merge. For other groups, the latest schema allows these four shapes.

~~~json
[
  {"action":"keep"},
  {"action":"split","activities":[2]},
  {"action":"move","activities":[2],"target":7},
  {"action":"merge","target":7}
]
~~~

The array illustrates alternatives. Each request returns exactly one object. Activity numbers refer to offered descriptions, so repeated occurrences of a selected description move together. A split or move must identify a nonempty proper subset without duplicates. Targets must have been offered. A whole-group merge is blocked if descriptions were omitted.

Core checks that the segment versions and source ownership still match before writing. It rebuilds affected centroids, titles, anchors, durations and source memberships, invalidates affected summaries and updates media associations.

**The important change since the last test:** previously a bad correction used the same retry budget as a failed goal decision. Two failures could permanently exclude that segment from goal classification. Now an invalid correction or handled inference error leaves the membership intact and forwards the original eligible segment to Stage B immediately. Cancellation and concurrent user edits remain protected. This does not retroactively requeue every old terminal failure. A fresh replay starts with a new database.

#### Stage B — Which long-running goal does the segment advance?

The rule engine still proposes a candidate using the trusted centroid, anchor and thresholds described above. Different resources no longer exclude contexts. Duration can suggest a new goal, but it cannot create one by itself. Eligible groups of related pending segments can supply up to three peer examples.

For a context with a user-chosen name or a description, Core also embeds the name and description. It ranks candidates using the stronger available signal:

~~~text
observed = round(cₛ · contextVector(G), 3)
declared = cₛ · BGE(context name + description)
rank = max(observed, declared)      missing values use −1
~~~

A rule suggestion is placed first if available, followed by the highest-ranked distinct candidates, up to five total. The LLM sees up to six activity descriptions, duration, resource, heuristic hints, context names, descriptions, observed cosine, shared-resource flags and up to three example titles per context. It does not receive every underlying document.

| Model decision | Consequence |
|---|---|
| Existing | Assign only to an offered, still-current context. |
| New | Require a name, evidence in the reason and a separate explanation of continuing work. Create a provisional context. |
| Unassigned | Preserve the segment without a goal. This is a valid decision. |

The new prompt distinguishes continuing work from isolated lookups. The code declines duplicate active names and simple invalid continuation explanations. It cannot prove a generated explanation is true. Invalid goal decisions still get one retry, then remain unassigned. A valid unassigned verdict is not automatically reconsidered every hour. Users can create, describe, rename and move work into contexts. Deleting a context keeps its activities and segments.

**Inference settings.** The built-in Qwen3.5-9B Q4_K_M uses an 8,192-token context and requests 24 GPU layers by default. The rest still execute on CPU. Hourly and manual reviews allow up to 512 reasoning tokens for corrections and 1,024 for goal choices, with separate final-answer limits of 96 and 256 tokens. Available prompt space can reduce reasoning. The latest replay command defaults to reasoning on. The queue does not preempt a running review when chat arrives.

## 5. Performance and interpretation

### What the metrics measure

[Scoring code](../backend/evaluation/score.py) groups paired window and browser observations into logical actions, preferring a surviving browser assignment. It excludes retry deliveries, labeled noise and ambiguous actions from pairwise scoring. Expected one-off goals and missing predictions are separate singletons. All meaningful occurrences still count. Segment labels distinguish sessions. Context labels can span sessions.

For every pair of actions, TP means together correctly, FP means incorrectly merged and FN means incorrectly separated. For a group with n actions there are n × (n − 1) / 2 pairs.

~~~text
precision = TP / (TP + FP)
recall    = TP / (TP + FN)
F1        = 2 × TP / (2 × TP + FP + FN)
purity    = sum of each assigned group's largest true-label count / assigned actions
~~~

Large groups contribute many more pairs. A high F1 can coexist with poor coverage of smaller goals. Purity excludes unassigned actions. Neither measure evaluates whether a context name is useful. A segment F1 of 63% does not mean 63% of individual actions were correctly classified.

### Complete one-day replays

Each run received 390 deliveries representing 308 logical actions, including 273 scored actions. The two Gemma runs used the same mixed-language fixture. The Qwen run used the English translation and changed segmentation, review and model settings together.

| Run | Segment F1 before → after | Context precision | Context recall | Context F1 | LLM calls | Elapsed |
|---|---:|---:|---:|---:|---:|---:|
| [Recep baseline, Gemma](../evaluation/recep-1d-20261221T192907.823171Z/report.json) | 50.02 → 50.02% | 26.90% | 56.83% | 36.51% | 9 | 54 s |
| [Hakan, Gemma](../evaluation/hakan-1d-20261221T192208.951346Z/report.json) | 50.02 → 49.97% | 52.65% | 75.74% | **62.12%** | 62 | 89 s |
| [Hakan, tuned Qwen, reasoning off](../evaluation/hakan-1d-20261221T215614.221844Z/report.json) | 62.96 → **63.43%** | 23.08% | 0.035% | 0.070% | 52 | 191 s |

**What each result hides**

- Recep created two contexts. One grouped Core with Erasmus and internship work. The other grouped transit, weather and other unrelated actions. It was efficient but merged many unrelated goals.
- Hakan with Gemma created only “Core project development”. It captured 111 of 114 Core actions but also all 20 novel-writing actions and 18 of 19 ML course actions. The dominant Core group drove the high pairwise score. The 32 review failures were repeated attempts on just two segments.
- Tuned Qwen without reasoning produced 26 segments. Precision rose from 69.98% to 71.10% after correction, recall from 57.21% to 57.25%. Incorrect merge pairs fell from 1,293 to 1,226 and split pairs from 2,254 to 2,252. Review took about 181 of 191 seconds for only 0.47 percentage points of segment F1 improvement. That time includes context decisions too.
- Qwen created six contexts, including weather, pasta and an untitled window. Only 13 of 273 scored actions received a context. Of the 228 actions with a named long-running goal, only three Erasmus actions reached one. Eleven twice-failed segments contained 236 scored actions. The old correction gate blocked most meaningful work. Of 23 review errors, 17 were contradictory keep outputs, two were invalid selections or targets, and four were duplicate names. This is why the context score collapsed.

### Did Core handle interruptions?

| Scenario | Hakan Gemma | Tuned Qwen off |
|---|---:|---:|
| Meaningful actions segmented | 264/273 | 273/273 |
| Brief emails preserved | 18/18 | 18/18 |
| Returned to primary work segment | 54/73 | 64/73 |
| Tutorials joined primary work | 0/18 | 5/18 |
| Labeled noise excluded | 15/21 | 21/21 |
| Paired observations in conflicting segments | 15/78 | 0/78 |

The primary work segment is the most common predicted group among work actions for that task. All five successful tutorial joins in the complete Qwen run were Erasmus examples. Grouping coding with related technical research remains open.

### Segmentation-only experiment

[The tuning run](../evaluation/tune-30d-20261221T214712.681804Z/tuning.json) tested 80 valid configurations using cached embeddings for 133 distinct descriptions. The first 20 days selected the best training F1. The last ten days were held out. Both configurations below used those same 2,649 scored actions.

| Setting | Groups | Precision | Recall | F1 | Wrong merge pairs | Wrong split pairs |
|---|---:|---:|---:|---:|---:|---:|
| Recent five, strict thresholds | 1,225 | 86.83% | 10.27% | 18.37% | 771 | 44,393 |
| Hybrid, tuned thresholds | 284 | 64.58% | 59.90% | **62.15%** | 16,255 | 19,838 |

The sweep varied the centroid floor, total threshold, lead, time decay, anchor bonus and candidate strategy. It used daily snapshots, no LLM and no live batch timing. The held-out days reuse task templates. The result supports less fragmentation on this fixture, with a real cost in wrong merges. It does not establish accuracy on unseen real users.

### Interrupted Qwen runs

- [First English pilot](../evaluation/hakan-1d-20261221T211930.468124Z/trace.jsonl) stopped at 129/390 deliveries after about 6 minutes 15 seconds. Only 17 MiB of GPU memory remained. The old replay aborted after waiting for headroom. It produced no final report. The complete 24-layer run later measured 1,266 MiB free after loading and skipped zero periods.
- [Latest reasoning pilot](../evaluation/hakan-1d-20261221T221330.097606Z/report.json) was stopped manually after about 18 minutes 58 seconds at 129/390 deliveries. Its partial segment F1 was 57.23% and context F1 51.66%. All 19 completed generations exhausted their reasoning budgets. Nine corrections kept their segments. Two valid-looking assignments failed the 240-character reason limit. One useful goal, “Search retrieval system development”, was created, though it mixed course and project work. This run used an intermediate prompt and schema. The latest implementation still enforces a 240-character reason limit.

Neither interrupted run belongs in the full-day ranking. Do not attribute all differences to reasoning, the model or GPU offloading alone. The replay serializes simulated time between operations. It does not measure interactive chat latency under contention.

## 6. Did we benchmark file linking?

**No labeled file-link quality score is available from these evaluations.** The activity replay never runs the indexing-to-link pipeline. Its segment precision and context F1 say nothing about file links. Earlier manual examples were useful diagnostics. I reran the seven [file-linking tests](../backend/tests/test_file_linking.py) and all passed. They use controlled vectors and simulated decisions, including a case where all 14 candidates are linked across queue jobs.

[File embedding](../backend/embedding/main.py) and [validation](../backend/AI/background.py) follow a separate path after indexing or a content change.

~~~text
fileVector(A) = unit(mean of A's chunk vectors)
candidate(A,B) if A ≠ B and fileVector(A) · fileVector(B) ≥ 0.60
passage(A | B) = argmax over chunks i of A of chunkVector(i) · fileVector(B)
~~~

FAISS retrieves qualifying files. Core chooses one supporting chunk per side against the other file's vector and sends up to 640 characters of each to the LLM. Each pair receives an independent boolean decision. Four validations per queue job is a scheduling limit, not a limit on saved links. Core checks versions, respects user-owned links and blocked pairs, and caches negative decisions for those versions. A pair missed by retrieval never reaches the validator.

A useful benchmark would label related and unrelated pairs before running retrieval, including hard negatives using the same technology and positives with different vocabulary. Measure candidate recall, validator accuracy on candidates, final link precision/recall/F1, inference count and elapsed time. Include evidence outside the first 640 characters. Separating these stages tells us whether to change retrieval or validation.

## 7. Reproduce the next comparison

From the repository root, run each command separately. Each creates its own timestamped folder. These local evaluation artifacts are ignored by Git, so report links require the original workspace.

~~~bash
backend/.venv/bin/python -m backend.evaluation run hakan --days 1 --no-reasoning
backend/.venv/bin/python -m backend.evaluation run hakan --days 1 --reasoning
~~~

Compare complete runs with identical fixture hashes, model, requested layers and matching parameters. Check the number of completed goal decisions, correction fallbacks, review failures, skipped periods, remaining candidates, named goals, tutorial joins and runtime. The CLI compare command is for Hakan versus Recep. For this two-Hakan experiment, inspect the two report files directly. Run the automatic segmentation sweep separately with:

~~~bash
backend/.venv/bin/python -m backend.evaluation tune
~~~

Implementation references include [batch scheduling](../backend/context/job.py), [input construction](../backend/context/items.py), [segment persistence](../backend/context/pipeline.py), [priority queue](../backend/server/jobs.py), [replay](../backend/evaluation/replay.py) and [parameter sweep](../backend/evaluation/tune.py).
