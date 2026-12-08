"""Deterministic spaCy candidates used to constrain intention normalization."""

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from kernel.extraction import linguistics


class LinguisticCandidateTests(unittest.TestCase):
    def test_prompt_45_offers_book_and_manage_but_not_prevent(self):
        requirements = (
            "Build a simple booking system for a small hotel. Staff should "
            "be able to manage rooms, guests and bookings and should not "
            "accidentally book the same room twice for the same period."
        )
        candidates = linguistics.candidates_for_intentions(
            requirements,
            ["Prevent accidental booking of the same room during the same time period."],
        )
        self.assertEqual(len(candidates), 1)
        self.assertIn("book", candidates[0]["verbs"])
        self.assertIn("manage", candidates[0]["verbs"])
        self.assertNotIn("prevent", candidates[0]["verbs"])
        self.assertIn("room", candidates[0]["objects"])

    def test_candidate_block_is_readable_by_the_normalizer(self):
        block = linguistics.candidate_block([{
            "raw": "manage rooms",
            "source": "Staff manage rooms.",
            "verbs": ["manage"],
            "objects": ["rooms"],
        }])
        self.assertIn("manage", block)
        self.assertIn("rooms", block)
        self.assertIn("Source span", block)


if __name__ == "__main__":
    unittest.main()
