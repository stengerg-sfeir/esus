"""Canonical intentions are grounded records, not a second planner."""

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from kernel.extraction import grammar_check, grammar_open, intentions, prompts


class CanonicalIntentionTests(unittest.TestCase):
    def test_exact_source_and_source_words_are_required(self):
        requirements = "Staff should manage rooms and prevent double booking."
        payload = {
            "canonical_intentions": [
                {"id": "I1", "verb": "manage", "object": "rooms",
                 "qualifier": "", "source": "Staff should manage rooms"},
                {"id": "I2", "verb": "delete", "object": "rooms",
                 "qualifier": "", "source": "Staff should manage rooms"},
                {"id": "I3", "verb": "manage", "object": "rooms",
                 "qualifier": "", "source": "Staff should manage rooms"},
            ],
        }
        records = intentions.apply_canonical_intentions(
            ["manage rooms"], payload, requirements)
        self.assertEqual(len(records), 1)
        self.assertEqual(records[0]["verb"], "manage")
        self.assertEqual(records[0]["object"], "rooms")
        self.assertEqual(records[0]["id"], "I1")

    def test_a_paraphrased_source_is_replaced_by_an_exact_prompt_span(self):
        records = intentions.apply_canonical_intentions(
            ["manage rooms"],
            {"canonical_intentions": [{
                "verb": "manage", "object": "rooms",
                "source": "Staff should manage rooms"}]},
            "Staff manage rooms.")
        self.assertEqual(len(records), 1)
        self.assertEqual(records[0]["source"], "Staff manage rooms.")

    def test_an_unsupported_verb_is_dropped(self):
        records = intentions.apply_canonical_intentions(
            ["manage rooms"],
            {"canonical_intentions": [{
                "verb": "delete", "object": "rooms",
                "source": "Staff manage rooms."}]},
            "Staff manage rooms.")
        self.assertEqual(records, [])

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
