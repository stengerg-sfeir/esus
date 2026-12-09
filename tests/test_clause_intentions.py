"""Canonical records are anchored to deterministic R clauses, not raw A ids."""

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from kernel.extraction import (  # noqa: E402
    clause_intentions,
    grammar_check,
    grammar_open,
    prompts,
    specification,
)


def inventory():
    return {
        "clauses": [
            {"id": "R1", "source": "Staff manage bookings.",
             "kind": "capability", "status": "complete"},
            {"id": "R2", "source": "Staff can cancel bookings.",
             "kind": "capability", "status": "complete"},
            {"id": "R3", "source": "A booking must end after it starts.",
             "kind": "constraint", "status": "complete"},
            {"id": "R4", "source": "Build an application.",
             "kind": "context", "status": "complete"},
        ]
    }


REQUIREMENTS = (
    "Staff manage bookings. Staff can cancel bookings. "
    "A booking must end after it starts. Build an application."
)


class ClauseIntentionTests(unittest.TestCase):
    def test_every_actionable_clause_is_covered(self):
        payload = {"clause_intentions": [
            {"clause_id": "R1", "verb": "manage", "object": "bookings",
             "qualifier": "", "source": "Staff manage bookings."},
            {"clause_id": "R2", "verb": "cancel", "object": "bookings",
             "qualifier": "", "source": "Staff can cancel bookings."},
            {"clause_id": "R3", "verb": "end", "object": "booking",
             "qualifier": "after it starts",
             "source": "A booking must end after it starts."},
        ]}
        records, rejected = clause_intentions.validate_clause_intentions(
            inventory(), payload, REQUIREMENTS)
        self.assertEqual(rejected, [])
        self.assertEqual([item["clause_id"] for item in records],
                         ["R1", "R2", "R3"])
        self.assertEqual(
            clause_intentions.coverage(inventory(), records)["ratio"], 1.0)

    def test_a_record_cannot_cross_into_another_clause(self):
        payload = {"clause_intentions": [{
            "clause_id": "R1", "verb": "cancel", "object": "booking",
            "qualifier": "",
            "source": "Staff can cancel bookings.",
        }]}
        records, rejected = clause_intentions.validate_clause_intentions(
            inventory(), payload, REQUIREMENTS)
        self.assertEqual(records, [])
        self.assertTrue(any("not grounded" in item["reason"]
                            for item in rejected))

    def test_one_clause_may_need_several_records(self):
        payload = {"clause_intentions": [
            {"clause_id": "R1", "verb": "manage", "object": "booking",
             "qualifier": "", "source": "Staff manage bookings."},
            {"clause_id": "R1", "verb": "manage", "object": "staff",
             "qualifier": "", "source": "Staff manage bookings."},
        ]}
        records, _rejected = clause_intentions.validate_clause_intentions(
            inventory(), payload, REQUIREMENTS)
        self.assertEqual([item["clause_id"] for item in records], ["R1", "R1"])

    def test_context_clauses_are_not_targets(self):
        payload = {"clause_intentions": [{
            "clause_id": "R1", "verb": "manage", "object": "booking",
            "qualifier": "", "source": "Staff manage bookings."}]}
        records, rejected = clause_intentions.validate_clause_intentions(
            inventory(), payload, REQUIREMENTS)
        self.assertNotIn("R4", [item["clause_id"] for item in records])
        self.assertTrue(any(item.get("clause_id") == "R2"
                            and "not covered" in item["reason"]
                            for item in rejected))

    def test_grammar_and_prompt_are_wired(self):
        self.assertEqual(
            grammar_check.check(grammar_open.clause_intentions()), [])
        prompt = prompts.clause_intentions(
            inventory()["clauses"], "Staff manage bookings.")
        self.assertIn("clause_id", prompt)
        self.assertIn("Never merge", prompt)
        self.assertIn("R1", prompt)


if __name__ == "__main__":
    unittest.main()
