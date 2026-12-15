## Context and Segment Assignment

A context represents long-running work, such as learning JavaScript, completing a semester project, or organizing an event.

A segment represents one continuous working episode within a context. It groups activities and provides a place for an episode summary, decisions, resources, and unfinished work.

Returning to an earlier context creates a new segment under that same context.

## Pipeline

1. Collect browser and desktop observations.
2. Deduplicate and coalesce repetitive events into meaningful activities.
3. Accumulate activities into a bounded processing batch.
4. Retrieve candidate existing contexts using known resource associations and semantic search.
5. Use Laya to choose a context for each activity, providing surrounding activities as evidence.
6. Resolve unmatched activities through the fallback process below.
7. Application code groups chronological context assignments into segments.

A batch is only a processing unit. It can contain several contexts and segments. A segment can continue across multiple batches.

## Laya's Decision

Each activity receives a choice from:
- Candidate existing contexts.
- No fitting context.
- Insufficient information.

Laya selects context labels; it does not generate segment IDs or new context descriptions.

Example:

A1: Opened JavaScript lesson → context_12
A2: Edited course notes → context_12
A3: Read closures example → context_12
A4: Sent event sponsorship email → context_27
A5: Returned to JavaScript lesson → context_12
A6: Edited course notes → context_12

Use captured content and resource identity to classify activities. Do not assume neighboring activities belong to the same context.

## Creating Segments

Application code processes resolved assignments in timestamp order:

- Same context as the open segment: append the activity.
- Different context: close the previous segment and open another.
- Return to an earlier context: open a new segment under that existing context.
- Meaningful idle gap: close the previous segment; start another when activity resumes.

The example produces:

Segment 1: A1–A3 → context_12
Segment 2: A4 → context_27
Segment 3: A5–A6 → context_12

A batch boundary does not close a segment. Application changes alone do not close it either: documentation and an editor can support the same context.

Pending assignments require provisional boundaries. Once resolved, rebuild the affected grouping instead of merging across unknown activities blindly.

## LLM Fallback

“No fitting context” and “insufficient information” are different.

### No fitting context

The activity's purpose is understandable, but none of the candidates fit.

1. Broaden the search for existing contexts.
2. If still unmatched, collect related unmatched activities into a batch.
3. Invoke the generative LLM with those activities and relevant existing contexts.
4. Ask it to reuse an existing context, propose a new context with a name and description, or leave activities unassigned.
5. Validate and save its proposal.

Do not invoke the LLM separately for every unmatched event. Do not create a new context for every rejected activity.

### Insufficient information

The captured evidence does not establish the activity's purpose.

Keep it pending until more evidence arrives. If no useful evidence arrives before its retention deadline, expire it according to policy rather than inventing a context.

## Summaries and Storage

Persist contexts, segments, and activity associations.

After a meaningful segment closes, a separate LLM job can produce a compact summary with source references, supported decisions, and unfinished work.

Maintain a compact working summary for each context so it can be resumed without loading its entire history.

Raw activities are temporary and expire under the retention policy. Closed segments can retain useful summaries. Inactive contexts become dormant or archived; inactivity alone does not prove completion.

Laya decisions and LLM proposals must be validated. Start with conservative assignment thresholds evaluated on our own examples; uncertain results remain pending.