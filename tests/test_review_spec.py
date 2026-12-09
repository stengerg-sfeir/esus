"""The specification review asks only unanswered questions and records answers."""

import json
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from kernel.extraction import spec_review  # noqa: E402
from reviews import review_spec  # noqa: E402


REQUIREMENTS = "Staff manage bookings."


def project(directory):
    root = Path(directory)
    (root / "requirements.txt").write_text(REQUIREMENTS, encoding="utf-8")
    question = spec_review.question(
        "Q1", "ambiguity", ["R1"], "Manage bookings?",
        options=[
            {"id": "C1", "label": "manage(booking)",
             "source": "Staff manage bookings."},
            {"id": "C2", "label": "create(booking)",
             "source": "Staff manage bookings."},
        ])
    (root / "spec_questions.json").write_text(json.dumps({
        "spec_questions": [question]}), encoding="utf-8")
    (root / "specification_audit.json").write_text(json.dumps({
        "specification_audit": {"clauses": [{
            "id": "R1", "source": "Staff manage bookings.",
            "kind": "capability", "status": "complete"}]}}),
        encoding="utf-8")
    return root


class SpecificationReviewCliTests(unittest.TestCase):
    def test_collect_questions_returns_the_open_question(self):
        with tempfile.TemporaryDirectory() as directory:
            root = project(directory)
            questions = review_spec.collect_questions(root)
        self.assertEqual(len(questions), 1)
        self.assertEqual(questions[0]["key"], "ambiguity:R1")

    def test_answering_persists_a_decision_and_closes_the_question(self):
        with tempfile.TemporaryDirectory() as directory:
            root = project(directory)
            answers = iter(["2"])
            asked, answered = review_spec.run_review(
                root, input_fn=lambda _prompt: next(answers))
            self.assertEqual((asked, answered), (1, 1))
            self.assertEqual(review_spec.collect_questions(root), [])
            decisions = spec_review.load_spec_decisions(root)
        self.assertEqual(decisions[0]["chosen"], "C2")
        self.assertEqual(decisions[0]["question_key"], "ambiguity:R1")

    def test_skipping_leaves_the_question_open(self):
        with tempfile.TemporaryDirectory() as directory:
            root = project(directory)
            asked, answered = review_spec.run_review(
                root, input_fn=lambda _prompt: "skip")
            self.assertEqual((asked, answered), (1, 0))
            self.assertEqual(len(review_spec.collect_questions(root)), 1)


if __name__ == "__main__":
    unittest.main()
