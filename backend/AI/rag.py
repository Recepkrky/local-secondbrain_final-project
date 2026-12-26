"""Answers a question from the user's indexed files: retrieval, then the local LLM (RAG).

The best-matching passages become numbered sources; the model answers from them only and
cites them as [1], [2]. The answer comes back with the sources, so the interface can show
and open them. Nothing leaves the computer.

Two modes: files only (the default) answers from the files or says nothing was found. With
files_only=False, a question the files do not answer gets a second, general-knowledge answer
from the same local model, marked with basis "general" so the interface can say it is not
from the user's files. The files are always searched first: asked to choose, a small model
answered questions about the files from its own knowledge.

Follow-up questions ("how many goals does he have?") need the conversation: the last few
question/answer pairs go to the model before the new question, and the previous question
joins the search text, so "he" can still find the passages about the earlier subject.
"""

import re
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any

# A passage is at most one chunk (about 500 tokens); five of them, the instructions and a
# 2048-token answer normally fit the default 8192-token context.
MAX_PASSAGE_CHARS: int = 1600
# One more, shorter passage from a file linked to those of the search results. It is left out
# when a longer conversation needs the room.
MAX_LINKED_CHARS: int = 600
MAX_PROMPT_CHARS: int = 5 * (MAX_PASSAGE_CHARS + 2) + MAX_LINKED_CHARS  # + 2: the " …" of a cut passage
MAX_ANSWER_TOKENS: int = 2048

# The files-only prompt asks for this exact reply when the sources lack the answer.
NOT_FOUND: str = "NOT_FOUND"
SYSTEM_PROMPT: str = (
    "You are Core, the user's local second brain. Answer the question from the numbered sources, "
    "which are passages from the user's own files. Write the answer in full sentences, in the same "
    "language as the question, and put the number of each source you use in square brackets right "
    "after the fact it supports, like [1] or [2][3]. If none of the sources answers the question, "
    f"reply with the single word {NOT_FOUND} instead of guessing."
)
GENERAL_PROMPT: str = (
    "You are Core, a helpful local assistant. Answer this question from your general knowledge, "
    "not from the user's files. Be concise and honest about uncertainty, and answer "
    "in the language of the question."
)
NO_MATCH_ANSWER: str = "I could not find anything about this in your indexed files."
# Answers from the files are not sampled: with a little randomness (0.2) the earlier Qwen3.5 2B model
# sometimes answered the previous question of the conversation instead and replied NOT_FOUND
# ("Is Messi the best player?" after "What is the offside rule?": 1 in 10).
ANSWER_TEMPERATURE: float = 0.0
# A follow-up that fails although the best passage matches this well is asked once more without
# the conversation: the earlier Qwen3.5 2B model sometimes repeated its earlier answer. Questions
# answered by the test files scored 0.63-0.86, questions they do not answer 0.42-0.67.
STRONG_MATCH: float = 0.70
# Said before a follow-up question, so the model answers it and not an earlier one.
FOLLOW_UP_NOTE: str = ('Answer only the question below. The earlier messages are there only to explain '
                       'words such as "he" or "it" in it.')
# Earlier turns sent with a question: enough for "he"/"it" to make sense, small enough to
# leave room for the sources. An earlier answer is cut to this many characters.
MAX_HISTORY_TURNS: int = 3
MAX_HISTORY_ANSWER_CHARS: int = 600
# Cosine similarity (bge) between an answer and its closest passage. Measured on the real index:
# answers from the files 0.63-0.98 (Turkish answers to English files are the low end); an
# invented "the capital of Türkiye is Ankara [3]" next to unrelated passages 0.48.
GROUNDED_MIN: float = 0.6

# Reasoning models may think aloud first; only the answer after it is shown.
THINKING: re.Pattern[str] = re.compile(r"<think>.*?(?:</think>|$)", re.S)
CITATION: re.Pattern[str] = re.compile(r"\[(\d+)\]")


def source(number: int, hit: Any, limit: int = MAX_PASSAGE_CHARS) -> dict[str, Any]:
    text: str = " ".join(hit.text.split())
    if len(text) > limit:
        text = text[:limit].rsplit(" ", 1)[0] + " …"
    return {
        "number": number, "file_id": hit.file_id, "chunk_id": hit.chunk_id, "path": hit.path,
        "name": Path(hit.path).name, "page": hit.page, "heading": hit.heading,
        "score": round(float(hit.score), 4), "text": text,
    }


Turn = dict[str, str]  # {"question": ..., "answer": ...} from earlier in the conversation


def history_messages(history: Sequence[Turn]) -> list[dict[str, str]]:
    """Earlier turns as user/assistant messages, without their citations (their sources are gone)."""
    messages: list[dict[str, str]] = []
    for turn in list(history)[-MAX_HISTORY_TURNS:]:
        reply: str = " ".join(CITATION.sub("", turn["answer"]).split())
        if len(reply) > MAX_HISTORY_ANSWER_CHARS:
            reply = reply[:MAX_HISTORY_ANSWER_CHARS].rsplit(" ", 1)[0] + " …"
        messages += [{"role": "user", "content": turn["question"].strip()},
                     {"role": "assistant", "content": reply}]
    return messages


def search_text(question: str, history: Sequence[Turn]) -> str:
    """The text to search with: a follow-up alone ("and in 2020?") rarely finds anything."""
    return f"{history[-1]['question'].strip()}\n{question.strip()}" if history else question


def build_messages(question: str, sources: Sequence[dict[str, Any]],
                   history: Sequence[Turn] = ()) -> list[dict[str, str]]:
    blocks: list[str] = []
    for item in sources:
        place: str = ", ".join(part for part in (
            item["name"], f"page {item['page']}" if item.get("page") else None, item.get("heading"),
        ) if part)
        blocks.append(f"[{item['number']}] {place}\n{item['text']}")
    note: str = f"{FOLLOW_UP_NOTE}\n" if history else ""
    user: str = "Sources:\n\n" + "\n\n".join(blocks) + f"\n\n{note}Question: {question.strip()}"
    return ([{"role": "system", "content": SYSTEM_PROMPT}] + history_messages(history)
            + [{"role": "user", "content": user}])


def clean_answer(text: str) -> str:
    return THINKING.sub("", text).strip()


def closeness(text: str, sources: Sequence[dict[str, Any]],
              embed: Callable[[list[str]], Any]) -> list[float]:
    """Similarity of the answer (citations removed) to each passage; `embed` returns normalized vectors."""
    vectors = embed([CITATION.sub("", text)] + [item["text"] for item in sources])
    return [float(vectors[0] @ vector) for vector in vectors[1:]]


def answer(question: str, search: Callable[[str, int], Sequence[Any]],
           generate: Callable[[list[dict[str, str]]], str], k: int = 5,
           files_only: bool = True, embed: Callable[[list[str]], Any] | None = None,
           history: Sequence[Turn] = (),
           linked: Callable[[str, Sequence[Any]], Any | None] | None = None) -> dict[str, Any]:
    """`search(question, k)` returns passages (embedding/search.py, mode "chunks");
    `generate(messages)` runs the model (AI/llm.py); `embed(texts)` (optional) checks that
    the answer comes from the passages; `history` holds the earlier turns of the conversation;
    `linked(question, hits)` (optional) returns one passage from a file linked to the hits' files.

    `basis` says what the answer rests on: "files" (the sources), "general" (the model's own
    knowledge; only when files_only is False) or "none" (nothing found)."""
    wanted: str = search_text(question, history)
    hits: list[Any] = list(search(wanted, k))
    sources: list[dict[str, Any]] = [source(number, hit) for number, hit in enumerate(hits, 1)]
    used: int = sum(len(item["text"]) for item in sources) + sum(len(m["content"]) for m in history_messages(history))
    if linked is not None and sources and used + MAX_LINKED_CHARS <= MAX_PROMPT_CHARS:
        neighbour: Any | None = linked(wanted, hits)
        if neighbour is not None:
            sources.append(source(len(sources) + 1, neighbour, MAX_LINKED_CHARS))
    attempts: list[Sequence[Turn]] = [history]
    # The best match, not the first source: the hybrid search ranks by fused order, not by score.
    if sources and history and max(source["score"] for source in sources) >= STRONG_MATCH:
        attempts.append(())
    for turns in attempts if sources else []:
        text: str = clean_answer(generate(build_messages(question, sources, turns)))
        cited: list[int] = sorted({int(n) for n in CITATION.findall(text) if 1 <= int(n) <= len(sources)})
        found: bool = bool(text) and NOT_FOUND not in text
        if found and embed is not None:
            similarity: list[float] = closeness(text, sources, embed)
            found = max(similarity) >= GROUNDED_MIN
            if found and not cited:
                cited = [similarity.index(max(similarity)) + 1]
        if found and (cited or files_only):
            return {"answer": text, "sources": sources, "cited": cited, "basis": "files"}
    if files_only:
        return {"answer": NO_MATCH_ANSWER, "sources": [], "cited": [], "basis": "none"}
    return general_answer(question, generate, history)


# Requests recognised without the model: a list of the files, and a question that rules them out.
INVENTORY = re.compile(
    r"^(?:please )?(?:list|show(?: me)?|what are|which)(?: all)?(?: of)?(?: my| the)?"
    r"(?: indexed)? files(?: do i have| are indexed| have i indexed)?[?.! ]*$", re.I)
NO_SEARCH = re.compile(r"\b(?:do not|don't|never) (?:use|search|read|check|access) (?:my |the )?(?:files|notes|documents)\b|\bwithout (?:using |searching |reading )?my files\b", re.I)


def general_answer(question: str, generate: Callable[[list[dict[str, str]]], str],
                   history: Sequence[Turn] = ()) -> dict[str, Any]:
    """The model's own answer, without the files."""
    text: str = clean_answer(generate([{"role": "system", "content": GENERAL_PROMPT}]
                                      + history_messages(history)
                                      + [{"role": "user", "content": question.strip()}]))
    return {"answer": text or NO_MATCH_ANSWER, "sources": [], "cited": [], "basis": "general" if text else "none"}
