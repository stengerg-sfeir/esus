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

    def test_the_question_key_ignores_model_wording_and_numbering(self):
        first = spec_review.question(
            "Q1", "ambiguity", ["R2"], "manage bookings?",
            options=[{"id": "C1", "label": "one"},
                     {"id": "C2", "label": "two"}])
        second = spec_review.question(
            "Q9", "ambiguity", ["R2"], "another wording?",
            options=[{"id": "C1", "label": "one"},
                     {"id": "C2", "label": "two"}])
        self.assertEqual(first["key"], second["key"])
        decision = spec_review.decision(
            first, "C1", requirements_text=REQUIREMENTS)
        applied = spec_review.apply_spec_decisions(
            [second], [decision], requirements_text=REQUIREMENTS)
        self.assertEqual(applied[0]["answer"], "C1")

    def test_validator_rejects_unknown_clause_and_ungrounded_option(self):
        inventory = {"clauses": [{
            "id": "R1", "source": "Staff manage bookings.",
            "kind": "capability", "status": "complete"}]}
        payload = {"review_questions": [
            {"id": "Q1", "kind": "ambiguity", "clause_ids": ["R9"],
             "question": "bad clause",
             "options": [{"id": "C1", "label": "a"},
                         {"id": "C2", "label": "b"}]},
            {"id": "Q2", "kind": "ambiguity", "clause_ids": ["R1"],
             "question": "bad source",
             "options": [
                 {"id": "C1", "label": "a", "source": "invented"},
                 {"id": "C2", "label": "b",
                  "source": "Staff manage bookings."}]},
        ]}
        questions, rejected = spec_review.validate_questions(
            payload, inventory, "Staff manage bookings.")
        self.assertEqual(questions, [])
        reasons = " ".join(item.get("reason", "") for item in rejected)
        self.assertIn("unknown clause", reasons)
        self.assertIn("exact requirements span", reasons)
        self.assertIn("two distinct grounded options", reasons)

    def test_a_rule_limiting_a_capability_is_not_a_contradiction(self):
        inventory = {"clauses": [
            {"id": "R1", "source": "Staff manage bookings.",
             "kind": "capability", "status": "complete"},
            {"id": "R2", "source": "Staff must not book a room twice.",
             "kind": "constraint", "status": "complete"},
        ]}
        payload = {"spec_questions": [{
            "id": "Q1", "kind": "contradiction",
            "clause_ids": ["R1", "R2"],
            "question": "Is managing bookings incompatible with the rule?"}]}
        questions, rejected = spec_review.validate_questions(
            payload, inventory,
            "Staff manage bookings. Staff must not book a room twice.")
        self.assertEqual(questions, [])
        self.assertTrue(any("rule limiting a capability" in item["reason"]
                            for item in rejected))

    def test_context_and_quality_clauses_do_not_trigger_design_questions(self):
        inventory = {"clauses": [
            {"id": "R1", "source": "Create an application for managing books.",
             "kind": "context", "status": "complete"},
            {"id": "R2", "source": "Keep the application easy to maintain.",
             "kind": "quality", "status": "complete"},
        ]}
        payload = {"spec_questions": [{
            "id": "Q1", "kind": "missing", "clause_ids": ["R1"],
            "question": "which fields?"}]}
        questions, rejected = spec_review.validate_questions(
            payload, inventory, "Create an application for managing books. "
            "Keep the application easy to maintain.")
        self.assertEqual(questions, [])
        self.assertTrue(any("context or quality" in item["reason"]
                            for item in rejected))

    def test_validator_accepts_the_three_kinds_and_stabilises_ids(self):
        inventory = {"clauses": [
            {"id": "R1", "source": "Staff manage bookings.",
             "kind": "capability", "status": "complete"},
            {"id": "R2", "source": "A booking must end after it starts.",
             "kind": "capability", "status": "complete"},
            {"id": "R3", "source": "A booking may start and end together.",
             "kind": "capability", "status": "complete"},
        ]}
        payload = {"review_questions": [
            {"id": "Q9", "kind": "ambiguity", "clause_ids": ["R1"],
             "question": "manage booking?",
             "options": [{"id": "C1", "label": "manage",
                          "source": "Staff manage bookings."},
                         {"id": "C2", "label": "create/cancel",
                          "source": "Staff manage bookings."}]},
            {"id": "Q3", "kind": "contradiction",
             "clause_ids": ["R2", "R3"],
             "question": "end rule conflicts",
             "evidence": "R2 vs R3"},
            {"id": "Q4", "kind": "missing", "clause_ids": ["R1"],
             "question": "which lifecycle?"},
        ]}
        questions, rejected = spec_review.validate_questions(
            payload, inventory,
            "Staff manage bookings. A booking must end after it starts. "
            "A booking may start and end together.")
        self.assertEqual(len(questions), 3)
        self.assertEqual([item["id"] for item in questions],
                         ["Q1", "Q2", "Q3"])
        self.assertEqual(
            [item["kind"] for item in questions],
            ["ambiguity", "missing", "contradiction"])
        self.assertEqual(rejected, [])


if __name__ == "__main__":
    unittest.main()
