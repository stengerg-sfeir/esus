"""Canonical intentions are grounded records, not a second planner."""

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from kernel.extraction import (
    grammar_check,
    grammar_open,
    intentions,
    linguistics,
    prompts,
)


class CanonicalIntentionTests(unittest.TestCase):
    def test_exact_source_and_source_words_are_required(self):
        requirements = "Staff should manage rooms and prevent double booking."
        payload = {
            "canonical_intentions": [
                {"id": "I1", "raw_ids": ["A1"], "verb": "manage",
                 "object": "rooms", "qualifier": "",
                 "source": "Staff should manage rooms"},
                {"id": "I2", "raw_ids": ["A1"], "verb": "delete",
                 "object": "rooms", "qualifier": "",
                 "source": "Staff should manage rooms"},
                {"id": "I3", "raw_ids": ["A1"], "verb": "manage",
                 "object": "rooms", "qualifier": "",
                 "source": "Staff should manage rooms"},
            ],
        }
        records = intentions.apply_canonical_intentions(
            ["manage rooms"], payload, requirements)
        self.assertEqual(len(records), 1)
        self.assertEqual(records[0]["verb"], "manage")
        self.assertEqual(records[0]["object"], "room")
        self.assertEqual(records[0]["id"], "I1")

    def test_a_paraphrased_source_is_replaced_by_an_exact_prompt_span(self):
        records = intentions.apply_canonical_intentions(
            ["manage rooms"],
            {"canonical_intentions": [{
                "raw_ids": ["A1"], "verb": "manage", "object": "rooms",
                "source": "Staff should manage rooms"}]},
            "Staff manage rooms.")
        self.assertEqual(len(records), 1)
        self.assertEqual(records[0]["source"], "Staff manage rooms.")

    def test_an_unsupported_verb_is_dropped(self):
        records = intentions.apply_canonical_intentions(
            ["manage rooms"],
            {"canonical_intentions": [{
                "raw_ids": ["A1"], "verb": "delete", "object": "rooms",
                "source": "Staff manage rooms."}]},
            "Staff manage rooms.")
        self.assertEqual(records, [])

    def test_validation_reports_rejected_records(self):
        records, rejected = intentions.validate_canonical_intentions(
            ["manage rooms"],
            {"canonical_intentions": [{
                "raw_ids": ["A1"], "verb": "delete", "object": "rooms",
                "source": "Staff manage rooms."}]},
            "Staff manage rooms.")
        self.assertEqual(records, [])
        self.assertTrue(rejected)
        self.assertTrue(any("verb/object" in item["reason"] for item in rejected))

    def test_an_uncovered_raw_intention_is_reported(self):
        records, rejected = intentions.validate_canonical_intentions(
            ["manage rooms", "prevent overlap"],
            {"canonical_intentions": [{
                "raw_ids": ["A1"], "verb": "manage", "object": "rooms",
                "source": "Staff manage rooms."}]},
            "Staff manage rooms and prevent overlap.")
        self.assertEqual(len(records), 1)
        self.assertTrue(any(item.get("raw_id") == "A2" for item in rejected))

    def test_distinct_raw_intentions_must_not_share_a_record(self):
        records, rejected = intentions.validate_canonical_intentions(
            ["manage bookings", "manage guests", "manage hotel rooms"],
            {"canonical_intentions": [{
                "raw_ids": ["A1", "A2", "A3"], "verb": "manage",
                "object": "room",
                "source": "Staff manage hotel rooms."}]},
            "Staff manage bookings, guests and hotel rooms.")
        self.assertEqual(records, [])
        self.assertTrue(any(
            "merged distinct" in item["reason"] for item in rejected))

    def test_object_must_appear_in_the_raw_intention(self):
        records, rejected = intentions.validate_canonical_intentions(
            ["manage bookings", "manage guests"],
            {"canonical_intentions": [
                {"raw_ids": ["A1"], "verb": "manage", "object": "booking",
                 "source": "Staff manage bookings, guests and hotel rooms."},
                {"raw_ids": ["A2"], "verb": "manage", "object": "room",
                 "source": "Staff manage bookings, guests and hotel rooms."},
            ]},
            "Staff manage bookings, guests and hotel rooms.")
        self.assertEqual(len(records), 1)
        self.assertEqual(records[0]["raw_ids"], ["A1"])
        self.assertTrue(any(
            "not present in the raw" in item["reason"] for item in rejected))

    def test_verb_must_appear_in_the_raw_intention(self):
        records, rejected = intentions.validate_canonical_intentions(
            ["delete employees from the application"],
            {"canonical_intentions": [{
                "raw_ids": ["A1"], "verb": "create", "object": "application",
                "source": "Create a Python 3.12 employee management application.",
            }]},
            "Create a Python 3.12 employee management application.")
        self.assertEqual(records, [])
        self.assertTrue(any(
            "verb is not present in the raw intention" in item["reason"]
            for item in rejected))

    def test_exact_duplicate_raw_texts_may_share_a_record(self):
        records, rejected = intentions.validate_canonical_intentions(
            ["manage rooms", "manage rooms"],
            {"canonical_intentions": [{
                "raw_ids": ["A1", "A2"], "verb": "manage", "object": "rooms",
                "source": "Staff manage rooms."}]},
            "Staff manage rooms.")
        self.assertEqual(len(records), 1)
        self.assertEqual(records[0]["raw_ids"], ["A1", "A2"])
        self.assertFalse(any(item.get("raw_id") for item in rejected))

    def test_a_raw_intention_cannot_be_covered_twice(self):
        records, rejected = intentions.validate_canonical_intentions(
            ["manage rooms"],
            {"canonical_intentions": [
                {"raw_ids": ["A1"], "verb": "manage", "object": "rooms",
                 "source": "Staff manage rooms."},
                {"raw_ids": ["A1"], "verb": "manage", "object": "room",
                 "source": "Staff manage rooms."},
            ]},
            "Staff manage rooms.")
        self.assertEqual(len(records), 1)
        self.assertTrue(any(
            "already covered" in item["reason"] for item in rejected))

    def test_source_only_fallback_keeps_sparse_capabilities_grounded(self):
        requirements = (
            "Create a simple Python application for managing orders. It should "
            "support customers, products, stock, orders and reporting."
        )
        raw = "Manage customer records in the application."
        candidates = linguistics.candidates_for_intentions(
            requirements, [raw])
        record = intentions.grounded_fallback(
            "A1", raw, requirements, candidates)
        self.assertIsNotNone(record)
        self.assertEqual(record["verb"], "support")
        self.assertEqual(record["object"], "customer")
        self.assertIn("customers", record["source"])

    def test_source_only_fallback_does_not_use_context_clause(self):
        requirements = (
            "Create a Python 3.12 employee management application. "
            "Provide CRUD operations and allow users to list employees "
            "belonging to a department."
        )
        raw = "Delete employee records from the employee management application."
        candidates = linguistics.candidates_for_intentions(
            requirements, [raw])
        record = intentions.grounded_fallback(
            "A1", raw, requirements, candidates)
        self.assertIsNone(record)

    def test_repair_prompt_contains_feedback_and_previous_answer(self):
        prompt = prompts.canonical_intentions(
            "Staff manage rooms.",
            ["manage rooms"],
            feedback=[{"reason": "verb not in source", "verb": "delete",
                       "object": "rooms", "source": "Staff manage rooms."}],
            previous={"canonical_intentions": [{"verb": "delete"}]})
        self.assertIn("Previous invalid answer", prompt)
        self.assertIn("verb not in source", prompt)

    def test_canonical_grammar_and_prompt_are_wired(self):
        self.assertEqual(grammar_check.check(
            grammar_open.canonical_intentions()), [])
        prompt = prompts.canonical_intentions(
            "Staff should manage rooms.", ["manage rooms"])
        self.assertIn("source", prompt)
        self.assertIn("exact", prompt)
        self.assertIn("do not choose", prompt)


if __name__ == "__main__":
    unittest.main()
