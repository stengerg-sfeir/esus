"""Kept/discarded extraction metrics are explicit and machine-readable."""

import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from kernel.extraction.runner import StepResult  # noqa: E402
from pipeline.extract_arch import write_extraction_metrics  # noqa: E402


def result(tokens, selected=False, truncated=False):
    item = StepResult("step", "{}", tokens, 1.0,
                      "length" if truncated else "stop", 3584)
    item.selected = selected
    return item


class ExtractionMetricsTests(unittest.TestCase):
    def test_the_sidecar_separates_kept_and_discarded_tokens(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = write_extraction_metrics(tmp, [
                result(7, selected=True),
                result(8, selected=False, truncated=True),
            ])
            self.assertEqual(path.name, "extraction_metrics.json")
            payload = json.loads(path.read_text(encoding="utf-8"))
            totals = payload["totals"]
            self.assertEqual(totals["calls"], 2)
            self.assertEqual(totals["calls_kept"], 1)
            self.assertEqual(totals["tokens_out"], 15)
            self.assertEqual(totals["tokens_out_kept"], 7)
            self.assertEqual(totals["tokens_out_retry"], 8)
            self.assertEqual(totals["tokens_out_discarded"], 8)
            self.assertTrue(payload["calls"][1]["truncated"])

    def test_a_fresh_result_is_not_selected(self):
        self.assertFalse(StepResult("step", "{}", 1, 0.1, "stop").selected)


if __name__ == "__main__":
    unittest.main()
