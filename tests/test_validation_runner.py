"""The validation runner's parsing and classification, pinned."""

import importlib.util
import json
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SPEC = importlib.util.spec_from_file_location(
    "esus_validation_runner", ROOT / "scripts" / "run_validation.py")
runner = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(runner)


DIRECT = """==== SUMMARY ====
review: none — the documents are unreviewed
blockers: 0, open tie(s): 0
GENERATABLE: YES (UNREVIEWED) — `generator.py` can run
"""

REVIEW = """==== SUMMARY ====
review: none — the documents are unreviewed
blockers: 1, open tie(s): 0
GENERATABLE: NO — `generator.py` will refuse this output
  - [open_human_review] 2 unanswered method contracts; run the attended review
"""

TIE = """==== SUMMARY ====
review: none — the documents are unreviewed
blockers: 0, open tie(s): 1
GENERATABLE: NO — `generator.py` will refuse this output
  - 1 tie(s) still need a human answer (`review_ties.py`)
"""

HARD = """==== SUMMARY ====
review: none — the documents are unreviewed
blockers: 1, open tie(s): 0
GENERATABLE: NO — `generator.py` will refuse this output
  - [missing_command] the requirements name `report` but no command implements it
"""


class SummaryTests(unittest.TestCase):
    def test_successful_summary_is_parsed(self):
        summary = runner.parse_summary(DIRECT)
        self.assertEqual((summary["generatable"], summary["blockers"],
                          summary["open_ties"]), (True, 0, 0))
        self.assertEqual(runner.classify(summary, 0, False), "successful")

    def test_reviewable_blocker_is_review(self):
        summary = runner.parse_summary(REVIEW)
        self.assertEqual(summary["rules"][0]["rule"], "open_human_review")
        self.assertEqual(runner.classify(summary, 0, False), "review")

    def test_open_ties_alone_are_review(self):
        summary = runner.parse_summary(TIE)
        self.assertEqual(runner.classify(summary, 0, False), "review")

    def test_hard_blocker_is_not_generatable(self):
        summary = runner.parse_summary(HARD)
        self.assertEqual(runner.classify(summary, 0, False), "not_generatable")

    def test_crash_or_timeout_is_not_generatable(self):
        self.assertEqual(runner.classify(None, 1, False), "not_generatable")
        self.assertEqual(runner.classify(None, 0, True), "not_generatable")


class ExtractionEnvironmentTests(unittest.TestCase):
    def test_mechanical_adapters_are_enabled(self):
        env = runner.extraction_env("http://x")
        self.assertEqual(env["LLAMA_SERVER_URL"], "http://x")
        for flag in ("ESUS_COMPONENTS_SPLIT", "ESUS_MECHANICAL_SCHEMA",
                     "ESUS_MECHANICAL_SERVICES", "ESUS_MECHANICAL_ADAPTERS"):
            self.assertEqual(env[flag], "1")


class PromptSelectionTests(unittest.TestCase):
    def test_several_roots_are_merged_and_deduplicated(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            validation = root / "validation"
            initial = root / "initial"
            validation.mkdir()
            initial.mkdir()
            (validation / "prompt_01.txt").write_text("one")
            (validation / "prompt_02.txt").write_text("two")
            (initial / "prompt_hello.txt").write_text("hello")
            (initial / "prompt_01.txt").write_text("duplicate")
            files = runner.selected_prompt_files([validation, initial])
            self.assertEqual([path.stem for path in files],
                             ["prompt_01", "prompt_02", "prompt_hello"])

    def test_missing_prompt_root_is_reported(self):
        with self.assertRaises(SystemExit):
            runner.selected_prompt_files([Path("/definitely/missing")])


class OutcomeTests(unittest.TestCase):
    def test_three_category_report_maps_not_generatable_to_failed(self):
        self.assertEqual(runner.outcome_for("successful"), "successful")
        self.assertEqual(runner.outcome_for("review"), "review")
        self.assertEqual(runner.outcome_for("not_generatable"), "failed")


class TokenTests(unittest.TestCase):
    def test_token_lines_sum_output_prompt_and_decode_time(self):
        text = (
            "[intentions] 100 tokens in 2.0s (50.0 tok/s, 20.0 decode, 300 prompt)\n"
            "[data_models] 50 tokens in 1.0s (50.0 tok/s, 10.0 decode, 200 prompt)\n"
        )
        parsed = runner.parse_tokens(text)
        self.assertEqual(parsed["calls"], 2)
        self.assertEqual(parsed["tokens_out"], 150)
        self.assertEqual(parsed["tokens_prompt"], 500)
        self.assertEqual(parsed["decode_seconds"], 10.0)


class ExtractionMetricsTests(unittest.TestCase):
    def test_kept_and_discarded_totals_are_loaded(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "extraction_metrics.json").write_text(json.dumps({
                "calls": [],
                "totals": {
                    "calls": 2,
                    "calls_kept": 1,
                    "tokens_out": 15,
                    "tokens_out_kept": 7,
                    "tokens_out_retry": 8,
                    "tokens_out_discarded": 8,
                },
            }))
            totals = runner.load_extraction_metrics(root)
            self.assertEqual(totals["tokens_out_kept"], 7)
            self.assertEqual(totals["tokens_out_discarded"], 8)

    def test_missing_sidecar_stays_unmeasured(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.assertIsNone(runner.load_extraction_metrics(Path(tmp)))


if __name__ == "__main__":
    unittest.main()
