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

    def test_delete_search_list_and_update_choose_the_action_sentence(self):
        requirements = (
            "Create a Python 3.12 library management application. The "
            "application manages books with title, author, ISBN and "
            "publication year. Users can create, list, update, search and "
            "delete books. The ISBN must be unique. Persist the data in SQLite."
        )
        raws = [
            "Delete a book from the library.",
            "List all books in the library.",
            "Search for books by title, author, ISBN, or publication year.",
            "Update book details such as title, author, ISBN, or year.",
        ]
        candidates = linguistics.candidates_for_intentions(
            requirements, raws)
        for candidate, action in zip(
                candidates, ["delete", "list", "search", "update"]):
            self.assertIn(action, candidate["source"])
            self.assertIn(action, candidate["verbs"])

    def test_a_combined_span_supplies_action_and_attributes(self):
        requirements = (
            "The application manages books with title, author, ISBN and "
            "publication year. Users can create, list, update, search and "
            "delete books."
        )
        candidate = linguistics.candidates_for_intentions(
            requirements,
            ["Search for books by title, author, ISBN, or publication year."],
        )[0]
        self.assertTrue(any(
            "search" in source and "title" in source
            for source in candidate["sources"]))
        block = linguistics.candidate_block([candidate])
        self.assertIn("Source span (preferred)", block)
        self.assertIn("Source span (additional)", block)

    def test_a_constraint_offers_its_modal_and_qualifier(self):
        candidate = linguistics.candidates_for_intentions(
            "The ISBN must be unique.",
            ["Ensure that ISBN values are unique."],
        )[0]
        self.assertIn("must", candidate["verbs"])
        self.assertIn("isbn", candidate["objects"])
        self.assertIn("unique", candidate["qualifiers"])

    def test_nominal_morphology_does_not_turn_taxes_into_taxis(self):
        if linguistics._wordnet() is None:
            self.skipTest("WordNet data is not installed")
        self.assertEqual(linguistics.canonical_phrase("taxes"), "tax")
        self.assertEqual(linguistics.canonical_phrase("taxis"), "taxi")
        self.assertEqual(linguistics.canonical_phrase("rooms"), "room")

    def test_compound_object_is_one_canonical_phrase(self):
        self.assertEqual(
            linguistics.object_phrases("Provide CRUD operations"),
            ["crud operation"])
        parsed = linguistics.parse_requirements("Provide CRUD operations")[0]
        self.assertEqual(parsed["objects"], ["crud operation"])
        self.assertNotIn("crud", parsed["objects"])
        self.assertNotIn("operation", parsed["objects"])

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
