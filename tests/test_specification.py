"""The deterministic clause inventory is stable, exact and representative."""

import json
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from kernel.extraction import (  # noqa: E402
    grammar_check,
    grammar_open,
    prompts,
    specification,
)

CASES = ROOT / "tests" / "fixtures" / "specification_cases.json"


class SpecificationInventoryTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.cases = json.loads(CASES.read_text(encoding="utf-8"))

    def test_the_case_matrix_covers_the_three_review_families(self):
        self.assertEqual(
            set(self.cases),
            {"under_specified", "ambiguous", "contradictory"})
        for category, paths in self.cases.items():
            self.assertGreaterEqual(len(paths), 3, category)
            for relative in paths:
                self.assertTrue((ROOT / relative).is_file(), relative)
        # Contradictions deliberately include an OOD prompt as well as
        # in-distribution validation prompts.
        self.assertTrue(any("zeroshot" in path
                            for path in self.cases["contradictory"]))
        self.assertTrue(any("validation" in path
                            for path in self.cases["contradictory"]))

    def test_inventory_is_deterministic_and_exact(self):
        for category, paths in self.cases.items():
            for relative in paths:
                text = (ROOT / relative).read_text(encoding="utf-8")
                first = specification.audit(text)
                second = specification.audit(text)
                self.assertEqual(first, second, f"{category}: {relative}")
                self.assertTrue(first["structural_only"])
                self.assertEqual(first["coverage"]["ratio"], 1.0)
                ids = [clause["id"] for clause in first["clauses"]]
                self.assertEqual(ids, [f"R{i}" for i in range(1, len(ids) + 1)])
                for clause in first["clauses"]:
                    self.assertTrue(clause["source"])
                    self.assertIn(clause["source"], text)
                    self.assertIn(clause["status"],
                                  {"complete", "partial", "unresolved"})

    def test_contradictory_prompt_54_is_split_on_its_contrast(self):
        text = (ROOT / "prompts/validation/prompt_54.txt").read_text(
            encoding="utf-8")
        clauses = specification.audit(text)["clauses"]
        sources = [clause["source"] for clause in clauses]
        self.assertTrue(any("must always end after it starts" in source
                            for source in sources))
        self.assertTrue(any("must also support appointments" in source
                            for source in sources))

    def test_comma_separated_independent_clauses_are_split(self):
        text = (ROOT / "prompts/validation/prompt_56.txt").read_text(
            encoding="utf-8")
        sources = [clause["source"]
                   for clause in specification.audit(text)["clauses"]]
        self.assertIn("orders contain products", sources)
        self.assertIn("products have stock quantities", sources)
        self.assertIn("orders can be cancelled", sources)
        self.assertIn("cancelling an order must restore its product quantities",
                      sources)

    def test_coordinated_passive_actions_keep_their_shared_object(self):
        text = (ROOT / "prompts/validation/prompt_56.txt").read_text(
            encoding="utf-8")
        sources = [clause["source"]
                   for clause in specification.audit(text)["clauses"]]
        self.assertIn("products can be searched and filtered", sources)

    def test_a_prohibition_is_separated_from_the_capability_it_limits(self):
        text = (ROOT / "prompts/validation/prompt_45.txt").read_text(
            encoding="utf-8")
        clauses = specification.audit(text)["clauses"]
        self.assertTrue(any(
            clause["kind"] == "capability"
            and "manage rooms, guests and bookings" in clause["source"]
            for clause in clauses))
        self.assertTrue(any(
            clause["kind"] == "constraint"
            and "should not accidentally book" in clause["source"]
            for clause in clauses))

    def test_quality_words_do_not_erase_business_verbs(self):
        for text in (
                "Administrators can maintain inventory records.",
                "Users can clear the cache."):
            clauses = specification.audit(text)["clauses"]
            self.assertEqual(clauses[0]["kind"], "capability")

    def test_a_clause_with_a_new_explicit_subject_does_not_inherit_objects(self):
        clauses = specification.audit(
            "Members can borrow books, and librarians can delete.")["clauses"]
        self.assertEqual(len(clauses), 2)
        self.assertNotIn("books", clauses[1]["objects"])
        self.assertNotIn("book", clauses[1]["objects"])
        self.assertEqual(clauses[1]["status"], "complete")

    def test_subordinate_verbs_are_not_top_level_clause_actions(self):
        actions = specification.clause_actions(
            "An appointment must always end after it starts")
        self.assertIn("end", actions)
        self.assertNotIn("start", actions)

    def test_a_shared_subject_continuation_inherits_its_object(self):
        text = (ROOT / "prompts/validation/prompt_32.txt").read_text(
            encoding="utf-8")
        clauses = specification.audit(text)["clauses"]
        continuation = next(
            clause for clause in clauses
            if "become" in clause["source"] and "confirmed" in clause["source"])
        self.assertEqual(continuation["status"], "complete")
        self.assertIn("order", continuation["objects"])

    def test_bootstrap_and_quality_clauses_are_not_capabilities(self):
        text = (ROOT / "prompts/validation/prompt_41.txt").read_text(
            encoding="utf-8")
        clauses = specification.audit(text)["clauses"]
        self.assertTrue(any(clause["kind"] == "context"
                            for clause in clauses))
        text = (ROOT / "prompts/validation/prompt_59.txt").read_text(
            encoding="utf-8")
        clauses = specification.audit(text)["clauses"]
        self.assertTrue(any(clause["kind"] == "quality"
                            for clause in clauses))

    def test_noun_lists_are_not_split_into_fake_clauses(self):
        text = (ROOT / "prompts/validation/prompt_51.txt").read_text(
            encoding="utf-8")
        clauses = specification.audit(text)["clauses"]
        self.assertFalse(any(clause["source"] == "SKU."
                             for clause in clauses))
        self.assertTrue(any("unique SKU" in clause["source"]
                            for clause in clauses))

    def test_compound_crud_object_stays_one_phrase(self):
        audit = specification.audit("Provide CRUD operations")
        self.assertEqual(len(audit["clauses"]), 1)
        clause = audit["clauses"][0]
        self.assertEqual(clause["actions"], ["provide"])
        self.assertEqual(clause["objects"], ["crud operation"])
        self.assertNotIn("crud", clause["objects"])
        self.assertNotIn("operation", clause["objects"])

    def test_context_creation_with_modifiers_is_still_context(self):
        audit = specification.audit(
            "Create a Python 3.12 employee management application.")
        self.assertEqual(audit["clauses"][0]["kind"], "context")

    def test_the_question_prompt_is_grounded_in_clause_ids(self):
        text = (ROOT / "prompts/validation/prompt_54.txt").read_text(
            encoding="utf-8")
        clauses = specification.audit(text)["clauses"]
        prompt = prompts.specification_questions(clauses, text)
        self.assertIn("R1", prompt)
        self.assertIn("contradiction", prompt)
        self.assertIn("do not decide which one wins", prompt)
        self.assertIn("exact span", prompt)
        self.assertEqual(
            grammar_check.check(grammar_open.specification_questions()), [])

    def test_a_structurally_complete_vague_clause_stays_honest(self):
        # prompt_41 is under-specified semantically.  The structural inventory
        # must not pretend it has detected that: it only fixes the clause and
        # leaves semantic sufficiency to the review layer.
        text = (ROOT / "prompts/validation/prompt_41.txt").read_text(
            encoding="utf-8")
        audit = specification.audit(text)
        self.assertTrue(audit["structural_only"])
        self.assertTrue(any("manage books and members" in clause["source"]
                            for clause in audit["clauses"]))


if __name__ == "__main__":
    unittest.main()
