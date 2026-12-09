"""Ambiguous, missing and contradictory clauses are user decisions."""

import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from kernel.extraction import spec_review  # noqa: E402


REQUIREMENTS = "Staff manage bookings."


def ambiguity_question():
    return spec_review.question(
        "Q1",
        "ambiguity",
        ["R2"],
        "Que signifie manage bookings ?",
        options=[
            {"id": "C1", "label": "manage(booking)",
             "source": "Staff manage bookings.",
             "impact": "BookingService"},
            {"id": "C2", "label": "create(booking) + cancel(booking)",
             "source": "Staff manage bookings.",
             "impact": "BookingService + BookingRepository"},
        ],
        evidence="Staff manage bookings.",
    )


class SpecificationReviewTests(unittest.TestCase):
    def test_an_ambiguity_question_needs_two_grounded_options(self):
        with self.assertRaises(ValueError):
            spec_review.question(
                "Q1", "ambiguity", ["R2"], "choose",
                options=[{"id": "C1", "label": "manage(booking)"}])

    def test_a_decision_is_stamped_and_applied_to_the_question(self):
        record = ambiguity_question()
        decision = spec_review.decision(
            record, "C2", rationale="The requirement is about the lifecycle.",
            requirements_text=REQUIREMENTS)
        applied = spec_review.apply_spec_decisions(
            [record], [decision], requirements_text=REQUIREMENTS)
        self.assertEqual(applied[0]["answer"], "C2")
        self.assertEqual(applied[0]["decision"]["rationale"],
                         "The requirement is about the lifecycle.")
        self.assertEqual(spec_review.open_questions(applied), [])

    def test_a_prompt_change_reopens_the_question(self):
        record = ambiguity_question()
        decision = spec_review.decision(
            record, "C1", requirements_text=REQUIREMENTS)
        applied = spec_review.apply_spec_decisions(
            [record], [decision], requirements_text="Staff manage guests.")
        self.assertIsNone(applied[0]["answer"])
        self.assertEqual(len(spec_review.open_questions(applied)), 1)

    def test_structural_questions_cover_only_provable_gaps(self):
        inventory = {
            "clauses": [
                {"id": "R1", "source": "Manage books.", "status": "complete",
                 "missing": []},
                {"id": "R2", "source": "Persist.", "status": "partial",
                 "missing": ["object"]},
                {"id": "R3", "source": "The system.", "status": "unresolved",
                 "missing": ["action", "object"]},
            ],
            "structural_only": True,
        }
        questions = spec_review.structural_questions(inventory)
        self.assertEqual([item["clause_ids"] for item in questions],
                         [["R2"], ["R3"]])
        self.assertEqual(questions[0]["kind"], "missing")
        self.assertIn("object", questions[0]["question"])

    def test_missing_and_contradiction_questions_are_first_class(self):
        missing = spec_review.missing_question(
            "Q2", {"id": "R3", "source": "Manage orders."},
            "Quelles opérations sur les orders ?")
        contradiction = spec_review.question(
            "Q3", "contradiction", ["R1", "R2"],
            "Le SKU doit-il être unique globalement ou par catégorie ?",
            options=[
                {"id": "K1", "label": "unique globally"},
                {"id": "K2", "label": "unique per category"},
            ])
        self.assertEqual(missing["kind"], "missing")
        self.assertEqual(contradiction["kind"], "contradiction")
        self.assertEqual(missing["options"], [])
        self.assertEqual(len(contradiction["options"]), 2)

    def test_an_invalid_ambiguity_choice_is_rejected(self):
        with self.assertRaises(ValueError):
            spec_review.decision(
                ambiguity_question(), "C9",
                requirements_text=REQUIREMENTS)

    def test_decisions_round_trip_beside_the_documents(self):
        record = ambiguity_question()
        decision = spec_review.decision(
            record, "C1", requirements_text=REQUIREMENTS)
        with tempfile.TemporaryDirectory() as directory:
            spec_review.save_spec_decisions(directory, [decision])
            loaded = spec_review.load_spec_decisions(directory)
        self.assertEqual(loaded, [decision])


if __name__ == "__main__":
    unittest.main()
