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

    def test_every_top_level_action_in_a_clause_must_be_covered(self):
        source = "Products can be searched and filtered."
        local = {"clauses": [{
            "id": "R1", "source": source,
            "kind": "capability", "status": "complete"}]}
        partial = {"clause_intentions": [{
            "clause_id": "R1", "verb": "search", "object": "product",
            "qualifier": "", "source": source}]}
        records, rejected = clause_intentions.validate_clause_intentions(
            local, partial, source)
        self.assertTrue(any("filter" in item["reason"]
                            for item in rejected))
        self.assertEqual(
            clause_intentions.coverage(local, records)["actions_missing"], 1)
        complete = {"clause_intentions": [
            {"clause_id": "R1", "verb": "search", "object": "product",
             "qualifier": "", "source": source},
            {"clause_id": "R1", "verb": "filter", "object": "product",
             "qualifier": "", "source": source},
        ]}
        records, rejected = clause_intentions.validate_clause_intentions(
            local, complete, source)
        self.assertEqual(rejected, [])
        self.assertEqual(
            clause_intentions.coverage(local, records)["action_ratio"], 1.0)

    def test_a_subordinate_verb_is_not_a_separate_action(self):
        source = "A booking must end after it starts."
        local = {"clauses": [{
            "id": "R1", "source": source,
            "kind": "constraint", "status": "complete"}]}
        payload = {"clause_intentions": [{
            "clause_id": "R1", "verb": "end", "object": "booking",
            "qualifier": "after it starts", "source": source}]}
        records, rejected = clause_intentions.validate_clause_intentions(
            local, payload, source)
        self.assertEqual(rejected, [])
        self.assertEqual(
            clause_intentions.coverage(local, records)["actions_missing"], 0)

    def test_qualifier_is_derived_from_the_source_not_the_model(self):
        source = "Each post belongs to one author."
        local = {"clauses": [{
            "id": "R1", "source": source,
            "kind": "capability", "status": "complete"}]}
        payload = {"clause_intentions": [
            {"clause_id": "R1", "verb": "belong", "object": "post",
             "qualifier": "one", "source": source},
            {"clause_id": "R1", "verb": "belong", "object": "post",
             "qualifier": "to one author", "source": source},
        ]}
        records, rejected = clause_intentions.validate_clause_intentions(
            local, payload, source)
        self.assertEqual(rejected, [])
        self.assertEqual(len(records), 1)
        self.assertEqual(records[0]["qualifier"], "to one author")

    def test_repair_duplicates_are_removed(self):
        records = clause_intentions.canonicalize_records(inventory(), [
            {"clause_id": "R1", "verb": "search", "object": "booking",
             "qualifier": "", "source": "Staff manage bookings."},
            {"clause_id": "R1", "verb": "search", "object": "booking",
             "qualifier": "", "source": "Staff manage bookings."},
        ])
        self.assertEqual(len(records), 1)

    def test_split_compound_object_is_canonicalized_and_deduplicated(self):
        source = "Provide CRUD operations"
        local = {"clauses": [{
            "id": "R1", "source": source,
            "kind": "capability", "status": "complete"}]}
        payload = {"clause_intentions": [
            {"clause_id": "R1", "verb": "provide", "object": "crud",
             "qualifier": "", "source": source},
            {"clause_id": "R1", "verb": "provide", "object": "operation",
             "qualifier": "", "source": source},
        ]}
        records, rejected = clause_intentions.validate_clause_intentions(
            local, payload, source)
        self.assertEqual(rejected, [])
        self.assertEqual(len(records), 1)
        self.assertEqual(records[0]["verb"], "provide")
        self.assertEqual(records[0]["object"], "crud operation")

    def test_an_object_clause_is_rejected(self):
        source = "allow users to list employees belonging to a department."
        local = {"clauses": [{
            "id": "R1", "source": source,
            "kind": "capability", "status": "complete"}]}
        payload = {"clause_intentions": [{
            "clause_id": "R1", "verb": "allow",
            "object": "user to list employee belong to a department",
            "qualifier": "", "source": source}]}
        records, rejected = clause_intentions.validate_clause_intentions(
            local, payload, source)
        self.assertEqual(records, [])
        self.assertTrue(any("not one noun phrase" in item["reason"]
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
