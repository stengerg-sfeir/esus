"""Cross-platform parity is conservative: one success is not parity."""

import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from kernel.consistency import parity  # noqa: E402


def project(root, status, capability="manage books", rules=()):
    path = Path(root)
    path.mkdir(parents=True, exist_ok=True)
    (path / "metrics.json").write_text(json.dumps({
        "classification": status,
        "summary": {"rules": [{"rule": rule} for rule in rules]},
    }), encoding="utf-8")
    (path / "clause_intentions.json").write_text(json.dumps({
        "clause_intentions": [{
            "clause_id": "R1", "verb": "manage", "object": "book",
            "qualifier": ""}]}), encoding="utf-8")
    (path / "capability_plan.json").write_text(json.dumps({
        "capability_plan": {
            "capabilities": [{
                "clause_ids": ["R1"], "capability": capability}],
            "technical_concerns": [],
            "excluded_clauses": [],
        }}), encoding="utf-8")
    (path / "responsibilities.json").write_text(json.dumps({
        "responsibilities": {"coverage": {"ratio": 1.0}}}),
        encoding="utf-8")
    (path / "capability_services.json").write_text(json.dumps({
        "capability_services": {"coverage": {"ratio": 1.0}}}),
        encoding="utf-8")


class ParityTests(unittest.TestCase):
    def test_same_spec_and_success_is_parity_success(self):
        with tempfile.TemporaryDirectory() as directory:
            mac, pod = Path(directory) / "mac", Path(directory) / "pod"
            project(mac, "successful")
            project(pod, "successful")
            result = parity.compare_prompt(mac, pod)
        self.assertEqual(result["verdict"], "parity_success")

    def test_success_on_one_side_is_a_mismatch(self):
        with tempfile.TemporaryDirectory() as directory:
            mac, pod = Path(directory) / "mac", Path(directory) / "pod"
            project(mac, "successful")
            project(pod, "review", rules=["open_human_review"])
            result = parity.compare_prompt(mac, pod)
        self.assertEqual(result["verdict"], "parity_mismatch")
        self.assertIn("verdict differs", result["reason"])

    def test_same_review_with_same_blockers_is_parity_review(self):
        with tempfile.TemporaryDirectory() as directory:
            mac, pod = Path(directory) / "mac", Path(directory) / "pod"
            project(mac, "review", rules=["open_human_review"])
            project(pod, "review", rules=["open_human_review"])
            result = parity.compare_prompt(mac, pod)
        self.assertEqual(result["verdict"], "parity_review")

    def test_different_spec_is_a_mismatch_even_if_both_pass(self):
        with tempfile.TemporaryDirectory() as directory:
            mac, pod = Path(directory) / "mac", Path(directory) / "pod"
            project(mac, "successful", capability="manage books")
            project(pod, "successful", capability="manage members")
            result = parity.compare_prompt(mac, pod)
        self.assertEqual(result["verdict"], "parity_mismatch")
        self.assertIn("artifacts differ", result["reason"])


if __name__ == "__main__":
    unittest.main()
