import os
from pathlib import Path
import unittest

import numpy as np

from backend.AI import rag
from backend.embedding.search import SearchResult

MODEL = Path(__file__).resolve().parents[1] / "models/gemma-4-e2b/gemma-4-E2B-it-qat-UD-Q4_K_XL.gguf"


def hit(text: str, path: str = "/notes/offside.txt", page: int | None = None, heading: str | None = "Rules",
        score: float = 0.8) -> SearchResult:
    return SearchResult(score, 7, 70, 0, path, text, page, heading)


class RagTests(unittest.TestCase):
    def test_sources_are_numbered_with_their_place_and_the_question_comes_last(self) -> None:
        sources = [rag.source(1, hit("An attacker is offside when nearer the goal line.", page=3)),
                   rag.source(2, hit("Teams have eleven players.", "/notes/team.md", heading=None))]
        system, user = rag.build_messages("  When is a player offside? ", sources)
        self.assertEqual(system["role"], "system")
        self.assertIn("from the numbered sources", system["content"])
        self.assertIn("the single word NOT_FOUND", system["content"])
        self.assertEqual(user["content"], (
            "Sources:\n\n[1] offside.txt, page 3, Rules\nAn attacker is offside when nearer the goal line.\n\n"
            "[2] team.md\nTeams have eleven players.\n\nQuestion: When is a player offside?"))

    def test_long_passages_are_cut_at_a_word(self) -> None:
        item = rag.source(1, hit("word " * 1000))
        self.assertLessEqual(len(item["text"]), rag.MAX_PASSAGE_CHARS + 2)
        self.assertTrue(item["text"].endswith("word …"))

    def test_a_linked_passage_is_the_last_shorter_source_when_there_is_room(self) -> None:
        prompts: list[str] = []
        def generate(messages: list[dict[str, str]]) -> str:
            prompts.append(messages[-1]["content"])
            return "Vectors are stored in FAISS [6]."
        full = [hit("word " * 1000) for _ in range(5)]
        linked = lambda question, hits: hit("vector " * 1000, "/notes/faiss.md")
        result = rag.answer("Where are vectors stored?", lambda question, k: full, generate, linked=linked)
        self.assertEqual((len(result["sources"]), result["cited"]), (6, [6]))
        self.assertEqual(result["sources"][5]["name"], "faiss.md")
        self.assertLessEqual(len(result["sources"][5]["text"]), rag.MAX_LINKED_CHARS + 2)
        self.assertIn("[6] faiss.md", prompts[0])
        # A conversation that needs the room, no neighbour or no results: the search results only.
        turn = {"question": "Earlier?", "answer": "Yes."}
        self.assertEqual(len(rag.answer("And?", lambda question, k: full, lambda messages: "It is so [1].",
                                        history=[turn], linked=linked)["sources"]), 5)
        self.assertEqual(len(rag.answer("Where?", lambda question, k: full[:2], lambda messages: "Here [1].",
                                        linked=lambda question, hits: None)["sources"]), 2)
        self.assertEqual(rag.answer("Where?", lambda question, k: [], generate, linked=linked)["sources"], [])

    def test_no_passages_means_no_model_call(self) -> None:
        calls: list[object] = []
        result = rag.answer("Anything?", lambda question, k: [], lambda messages: calls.append(messages) or "")
        self.assertEqual(result, {"answer": rag.NO_MATCH_ANSWER, "sources": [], "cited": [], "basis": "none"})
        self.assertEqual(calls, [])

    def test_files_only_turns_not_found_into_the_no_match_answer(self) -> None:
        calls: list[object] = []
        result = rag.answer("Capital of Australia?", lambda question, k: [hit("Offside rules.")],
                            lambda messages: calls.append(messages) or "NOT_FOUND")
        self.assertEqual(result, {"answer": rag.NO_MATCH_ANSWER, "sources": [], "cited": [], "basis": "none"})
        self.assertEqual(len(calls), 1)

    def test_general_mode_answers_from_the_model_when_the_files_do_not(self) -> None:
        for files_reply in ("NOT_FOUND", "Canberra, I think.", ""):   # not found, uncited, empty
            calls: list[list[dict[str, str]]] = []
            def generate(messages: list[dict[str, str]]) -> str:
                calls.append(messages)
                return files_reply if len(calls) == 1 else "Canberra."
            result = rag.answer("Capital of Australia?", lambda question, k: [hit("Offside rules.")],
                                generate, files_only=False)
            self.assertEqual(result, {"answer": "Canberra.", "sources": [], "cited": [], "basis": "general"})
            self.assertEqual(calls[1][0]["content"], rag.GENERAL_PROMPT)
            self.assertEqual(calls[1][1], {"role": "user", "content": "Capital of Australia?"})

    def test_general_mode_keeps_a_cited_answer_from_the_files_and_skips_the_search_gap(self) -> None:
        calls: list[object] = []
        result = rag.answer("Offside?", lambda question, k: [hit("Offside rules.")],
                            lambda messages: calls.append(messages) or "Nearer the goal line [1].", files_only=False)
        self.assertEqual((result["basis"], result["cited"], len(calls)), ("files", [1], 1))
        empty = rag.answer("Hi?", lambda question, k: [], lambda messages: "Hello.", files_only=False)
        self.assertEqual((empty["answer"], empty["basis"]), ("Hello.", "general"))

    def test_a_follow_up_sees_the_earlier_turns_and_searches_with_the_last_question(self) -> None:
        history = [{"question": f"Q{n}?", "answer": f"A{n} [1]."} for n in range(1, 5)]
        history[-1] = {"question": "What about Ronaldo?", "answer": "He plays football [2]. " + "word " * 300}
        searched: list[str] = []
        calls: list[list[dict[str, str]]] = []
        def generate(messages: list[dict[str, str]]) -> str:
            calls.append(messages)
            return "NOT_FOUND" if len(calls) == 1 else "About 900."
        result = rag.answer("How many goals does he have?",
                            lambda question, k: searched.append(question) or [hit("Offside.", score=0.5)],
                            generate, files_only=False, history=history)
        self.assertEqual((result["answer"], result["basis"]), ("About 900.", "general"))
        self.assertEqual(searched, ["What about Ronaldo?\nHow many goals does he have?"])
        for messages in calls:   # files step and general step: the last 3 turns, then the question
            self.assertEqual([m["role"] for m in messages], ["system"] + ["user", "assistant"] * 3 + ["user"])
            self.assertEqual(messages[1], {"role": "user", "content": "Q2?"})
            self.assertEqual(messages[2], {"role": "assistant", "content": "A2 ."})
            self.assertTrue(messages[6]["content"].startswith("He plays football . word"))
            self.assertLessEqual(len(messages[6]["content"]), rag.MAX_HISTORY_ANSWER_CHARS + 2)
        self.assertTrue(calls[0][-1]["content"].endswith("Question: How many goals does he have?"))
        self.assertEqual(calls[1][-1], {"role": "user", "content": "How many goals does he have?"})

    def test_a_follow_up_that_repeats_an_earlier_answer_is_asked_again_alone(self) -> None:
        history = [{"question": "Ofsayt kuralı nedir?", "answer": "Topa ve sondan ikinci rakibe göre daha yakınsa [1]."}]
        passage = "Messi is the best player in the world."
        calls: list[list[dict[str, str]]] = []
        def generate(messages: list[dict[str, str]]) -> str:
            calls.append(messages)
            return "Topa ve sondan ikinci rakibe göre daha yakınsa [1]." if len(calls) == 1 else f"{passage} [1]"
        embed = lambda texts: np.asarray([[1.0, 0.0] if "Messi" in text else [0.0, 1.0] for text in texts])
        result = rag.answer("Is Messi the best player?", lambda question, k: [hit(passage, score=0.86)], generate,
                            embed=embed, history=history)
        self.assertEqual((result["basis"], result["cited"], len(calls)), ("files", [1], 2))
        self.assertEqual([m["role"] for m in calls[0]], ["system", "user", "assistant", "user"])
        self.assertIn(rag.FOLLOW_UP_NOTE, calls[0][-1]["content"])
        self.assertEqual([m["role"] for m in calls[1]], ["system", "user"])  # the second time without the conversation
        # a weak match is not asked twice: the files probably do not answer it
        calls.clear()
        weak = rag.answer("Capital of Australia?", lambda question, k: [hit("Offside rules.", score=0.45)],
                          lambda messages: calls.append(messages) or "NOT_FOUND", embed=embed, history=history)
        self.assertEqual((weak["basis"], len(calls)), ("none", 1))

    def test_general_answer_skips_the_files_and_keeps_the_conversation(self) -> None:
        calls: list[list[dict[str, str]]] = []
        result = rag.general_answer("Who wrote it?", lambda messages: calls.append(messages) or "<think>hm</think>Shakespeare.",
                                    [{"question": "What is Hamlet?", "answer": "A play [1]."}])
        self.assertEqual(result, {"answer": "Shakespeare.", "sources": [], "cited": [], "basis": "general"})
        self.assertEqual([m["role"] for m in calls[0]], ["system", "user", "assistant", "user"])
        self.assertEqual(calls[0][0]["content"], rag.GENERAL_PROMPT)
        self.assertEqual(rag.general_answer("Hi?", lambda messages: "")["basis"], "none")

    def test_answer_drops_thinking_and_keeps_only_real_citations(self) -> None:
        searched: list[tuple[str, int]] = []
        def search(question: str, k: int) -> list[SearchResult]:
            searched.append((question, k))
            return [hit("First."), hit("Second.", "/b.md")]
        result = rag.answer("Q?", search, lambda messages: "<think>planning…</think>\nIt is so [2][1], not [7].", k=3)
        self.assertEqual(searched, [("Q?", 3)])
        self.assertEqual(result["answer"], "It is so [2][1], not [7].")
        self.assertEqual((result["cited"], result["basis"]), ([1, 2], "files"))
        self.assertEqual([item["name"] for item in result["sources"]], ["offside.txt", "b.md"])
        self.assertEqual(rag.clean_answer("<think>never closed"), "")

    def test_an_answer_far_from_every_passage_is_not_from_the_files(self) -> None:
        # Fake embeddings: one axis per topic; the answer's topic decides its vector.
        def embed(texts: list[str]) -> np.ndarray:
            return np.array([[1.0, 0.0] if "offside" in t.lower() else [0.0, 1.0] for t in texts])
        passages = [hit("Offside: nearer the goal line."), hit("Offside needs two opponents.")]
        invented = rag.answer("Capital of Türkiye?", lambda question, k: passages,
                              lambda messages: "It is Ankara [2].", embed=embed)
        self.assertEqual((invented["basis"], invented["answer"]), ("none", rag.NO_MATCH_ANSWER))
        calls: list[object] = []
        uncited = rag.answer("Offside?", lambda question, k: passages,
                             lambda messages: calls.append(messages) or "Offside is about the goal line.",
                             files_only=False, embed=embed)
        self.assertEqual((uncited["basis"], uncited["cited"], len(calls)), ("files", [1], 1))
        general = rag.answer("Capital of Türkiye?", lambda question, k: passages,
                             lambda messages: "Ankara." if messages[0]["content"] == rag.GENERAL_PROMPT else "Ankara [2].",
                             files_only=False, embed=embed)
        self.assertEqual((general["answer"], general["basis"]), ("Ankara.", "general"))

    @unittest.skipUnless(MODEL.is_file() or os.environ.get("SECOND_BRAIN_MODEL_PATH"), "needs the local GGUF model")
    def test_real_model_answers_from_the_source_and_cites_it(self) -> None:
        from backend.AI import llm
        passage = ("The offside rule: a player is in an offside position when any part of the head, body or feet "
                   "is nearer to the opponents' goal line than both the ball and the second-last opponent.")
        result = rag.answer("When is a player in an offside position?", lambda question, k: [hit(passage)],
                            lambda messages: llm.generate_response(messages, max_tokens=200))
        self.assertIn(1, result["cited"])
        self.assertIn("second-last", result["answer"].lower().replace("second last", "second-last"))
        missing = rag.answer("What is the capital of Australia?", lambda question, k: [hit(passage)],
                             lambda messages: llm.generate_response(messages, max_tokens=200))
        self.assertEqual(missing["basis"], "none")


if __name__ == "__main__":
    unittest.main()
