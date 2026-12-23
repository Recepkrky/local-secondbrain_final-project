import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from backend import debug
from backend.activity.browser.schema import BrowserCapture
from backend.evaluation import __main__ as cli, replay
from backend.evaluation.dataset import generate
from backend.evaluation.score import metrics, records


class ReplayTests(unittest.TestCase):
    def test_metrics_do_not_depend_on_ids_or_group_the_missing(self):
        rows = [(dict(segment=expected, action=str(i)), dict(segment=actual))
                for i, (expected, actual) in enumerate([("a", 9), ("a", 9), ("b", 9), ("b", None), ("c", None)])]
        result = metrics(rows, "segment")
        self.assertEqual((result["truePairs"], result["incorrectMergePairs"], result["incorrectSplitPairs"]),
                         (1, 2, 1))
        self.assertAlmostEqual(result["f1"], .4)

    def test_disabled(self):
        with patch.object(debug, "DEBUG", False), patch.object(debug.logger, "debug") as log:
            debug.trace("ignored")
            log.assert_not_called()
            with self.assertRaises(RuntimeError):
                generate(None)

    def test_replay_both(self):
        def answer(prompt, payload, schema, tokens, *, think):
            self.assertFalse(think)
            if "root" in schema.model_fields:
                if schema.__name__ == "Choice":
                    return schema.model_validate(dict(action="unassigned", reason="test"))
                return schema.model_validate(dict(action="keep"))
            fields = dict(separate=[], target=0, context=0, name="", action="unassigned", reason="test")
            if "separate" in schema.model_fields:
                fields["action"] = "keep"
            return schema(**{k: fields[k] for k,v in schema.model_fields.items() if v.is_required()})

        with tempfile.TemporaryDirectory() as folder, patch.object(cli, "ROOT", Path(folder)):
            data = Path(folder) / "data-en"
            with patch.object(debug, "DEBUG", True):
                generate(data)
            events = list(records(data / "events.jsonl"))
            self.assertGreater(len(events), 10000)
            self.assertEqual([e["at"] for e in events], sorted(e["at"] for e in events))
            for e in events:
                self.assertEqual(set(e), {"at", "key", "source", "payload"})
                if e["source"] == "browser":
                    BrowserCapture.model_validate(e["payload"])
            sample = events[:48]
            browser = next(e for e in sample if e["source"] == "browser")
            sample.append(dict(browser, key="retry", at=sample[-1]["at"]))
            # The CLI consumes separate inputs and labels, even in a reduced fixture.
            truth = {r["key"]: r for r in records(data / "truth.jsonl")}
            labels = [truth[e["key"]] for e in sample[:-1]] + [dict(truth[browser["key"]], key="retry", retry=True)]
            for name, rows in [("events", sample), ("truth", labels)]:
                (data / f"{name}.jsonl").write_text("".join(json.dumps(e) + "\n" for e in rows))
            (data / "manifest.json").write_text(json.dumps(dict(hashes={
                p.name: cli.digest(p) for p in data.glob("*.jsonl")})))
            fake = Path(folder) / "models"
            (fake / "onnx").mkdir(parents=True)
            for name in ("onnx/model.onnx", "tokenizer.json", "stub.gguf"):
                (fake / name).touch()
            runs = []
            with patch.object(replay, "MODEL_DIR", fake), patch.object(replay, "OnnxModel") as model, \
                    patch.dict("os.environ", SECOND_BRAIN_MODEL_PATH=str(fake / "stub.gguf")), \
                    patch.object(replay.tools, "structured", side_effect=answer), \
                    patch.object(replay, "budget", return_value={"optionalAllowed": True}):
                model.return_value.encode.side_effect = lambda texts: [[1., 0.] for _ in texts]
                for variant in ("hakan", "recep"):
                    with patch("sys.argv", ["evaluation", "run", variant]):
                        cli.main()
                    run = next(Path(folder).glob(variant + "-*"))
                    runs.append(run)
                    report = json.loads((run / "report.json").read_text())
                    self.assertGreaterEqual(report["events"]["duplicateDeliveries"], 1)
                    self.assertEqual(report["events"]["duplicateDeliveries"], report["retries"])
                    self.assertGreater(report["events"]["withKeywords"], 0)
                    self.assertGreater(report["events"]["review"], 0)
                    self.assertFalse(debug.DEBUG)
                original_store = replay.store
                def interrupt(sessions, event):
                    if event == sample[4]:
                        raise RuntimeError("interrupted test")
                    return original_store(sessions, event)
                with patch.object(replay,"store",side_effect=interrupt), patch(
                        "sys.argv", ["evaluation", "run", "hakan", "--days", "1"]):
                    with self.assertRaisesRegex(RuntimeError, "interrupted test"):
                        cli.main()
                partial = next(Path(folder).glob("hakan-1d-*"))
                report = json.loads((partial / "report.json").read_text())
                self.assertEqual(report["status"], "incomplete")
                self.assertEqual(report["processed"], 4)
                self.assertIn("segments", report)
                with self.assertRaises(ValueError):
                    cli.compare(partial,runs[1])
            self.assertIn("contexts", cli.compare(*runs))
