"""Capabilities are normalized against actionable R clauses."""

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from kernel.extraction import capabilities, grammar_check, grammar_open, prompts  # noqa: E402


def inventory():
    return {"clauses": [
        {"id": "R1", "source": "Staff manage bookings.",
         "kind": "capability", "status": "complete"},
        {"id": "R2", "source": "The ISBN must be unique.",
         "kind": "constraint", "status": "complete"},
        {"id": "R3", "source": "Keep the application easy to maintain.",
         "kind": "quality", "status": "complete"},
        {"id": "R4", "source": "Persist bookings in SQLite.",
         "kind": "capability", "status": "complete"},
    ]}


class CapabilityPlanTests(unittest.TestCase):
    def test_every_actionable_clause_is_covered_exactly_once(self):
        body = {
            "capabilities": [{
                "id": "C9", "clause_ids": ["R1"],
                "capability": "manage bookings", "evidence": "R1"}],
            "technical_concerns": [{
                "id": "T4", "clause_ids": ["R4"],
                "concern": "persist bookings", "kind": "persistence",
                "evidence": "R4", "handled_by": "repository"}],
            "excluded_clauses": [{
                "clause_ids": ["R2"], "owner": "repository",
                "reason": "database uniqueness constraint"}],
        }
        normalized, issues = capabilities.normalize(body, inventory())
        self.assertEqual(issues, [])
        self.assertEqual(normalized["coverage"]["ratio"], 1.0)
        self.assertEqual(normalized["capabilities"][0]["id"], "C1")
        self.assertEqual(
            normalized["technical_concerns"][0]["id"], "T1")

    def test_unknown_or_missing_clause_ids_are_rejected(self):
        body = {
            "capabilities": [{
                "id": "C1", "clause_ids": ["R99"],
                "capability": "invented", "evidence": ""}],
            "technical_concerns": [],
            "excluded_clauses": [],
        }
        normalized, issues = capabilities.normalize(body, inventory())
        self.assertEqual(normalized["capabilities"], [])
        self.assertTrue(any("unknown clause_ids" in issue for issue in issues))
        self.assertEqual(normalized["coverage"]["missing"], ["R1", "R2", "R4"])

    def test_duplicate_clause_coverage_is_reported(self):
        body = {
            "capabilities": [
                {"id": "C1", "clause_ids": ["R1"],
                 "capability": "manage bookings", "evidence": "R1"},
                {"id": "C2", "clause_ids": ["R1"],
                 "capability": "cancel bookings", "evidence": "R1"},
            ],
            "technical_concerns": [],
            "excluded_clauses": [],
        }
        normalized, issues = capabilities.normalize(body, inventory())
        self.assertEqual(len(normalized["capabilities"]), 1)
        self.assertTrue(any("already covered" in issue for issue in issues))
        self.assertEqual(normalized["coverage"]["missing"], ["R2", "R4"])

    def test_capabilities_are_grouped_by_shared_objects(self):
        local = {"clauses": [
            {"id": "R1", "source": "Manage books.",
             "kind": "capability", "status": "complete"},
            {"id": "R2", "source": "Search books.",
             "kind": "capability", "status": "complete"},
            {"id": "R3", "source": "Manage orders.",
             "kind": "capability", "status": "complete"},
        ]}
        body = {"capabilities": [
            {"id": "C1", "clause_ids": ["R1"],
             "capability": "manage books", "evidence": ""},
            {"id": "C2", "clause_ids": ["R2"],
             "capability": "search books", "evidence": ""},
            {"id": "C3", "clause_ids": ["R3"],
             "capability": "manage orders", "evidence": ""},
        ]}
        normalized, issues = capabilities.normalize(body, local)
        self.assertEqual(issues, [])
        self.assertEqual(
            [item["clause_ids"] for item in normalized["capabilities"]],
            [["R1", "R2"], ["R3"]])

    def test_persistence_is_moved_to_a_technical_concern(self):
        local = {"clauses": [
            {"id": "R1", "source": "Manage customers.",
             "kind": "capability", "status": "complete"},
            {"id": "R2", "source": "Use SQLite persistence.",
             "kind": "capability", "status": "complete",
             "objects": ["persistence"]},
        ]}
        body = {"capabilities": [
            {"id": "C1", "clause_ids": ["R1"],
             "capability": "manage customers", "evidence": ""},
            {"id": "C2", "clause_ids": ["R2"],
             "capability": "persist customers", "evidence": ""},
        ]}
        normalized, _issues = capabilities.normalize(body, local)
        self.assertEqual(
            [item["clause_ids"] for item in normalized["capabilities"]],
            [["R1"]])
        self.assertEqual(
            normalized["technical_concerns"][0]["clause_ids"], ["R2"])
        self.assertEqual(
            normalized["technical_concerns"][0]["kind"], "persistence")

    def test_business_transaction_and_conditional_clauses_are_not_auto_technical(self):
        local = {"clauses": [
            {"id": "R1", "source": "Create an order with lines.",
             "sentence": "Create an order with lines.",
             "kind": "capability", "status": "complete",
             "objects": ["order"]},
            {"id": "R2", "source": "The update must fail as a single transaction.",
             "sentence": "The update must fail as a single transaction.",
             "kind": "capability", "status": "complete",
             "objects": ["transaction"]},
            {"id": "R3", "source": "If any line is invalid, no order remains.",
             "sentence": "If any line is invalid, no order remains.",
             "kind": "capability", "status": "complete",
             "objects": ["order"]},
        ]}
        body = {"capabilities": [
            {"id": "C1", "clause_ids": ["R1", "R2", "R3"],
             "capability": "order creation", "evidence": ""}],
            "technical_concerns": [], "excluded_clauses": []}
        normalized, _issues = capabilities.normalize(body, local)
        self.assertEqual(
            sorted(value for item in normalized["capabilities"]
                   for value in item["clause_ids"]),
            ["R1", "R2", "R3"])
        self.assertEqual(normalized["technical_concerns"], [])

    def test_capability_clauses_filed_as_technical_return_to_capabilities(self):
        local = {"clauses": [
            {"id": "R1", "source": "Creating an order creates its lines atomically.",
             "sentence": "Creating an order creates its lines atomically.",
             "kind": "capability", "status": "complete",
             "objects": ["order", "line"]},
            {"id": "R2", "source": "If a line is invalid no order remains.",
             "sentence": "If a line is invalid no order remains.",
             "kind": "capability", "status": "complete",
             "objects": ["order", "line"]},
            {"id": "R3", "source": "Weight must be positive.",
             "sentence": "Weight must be positive.",
             "kind": "capability", "status": "complete",
             "objects": ["weight"]},
        ]}
        body = {
            "capabilities": [{
                "id": "C1", "clause_ids": ["R1"],
                "capability": "order creation", "evidence": ""}],
            "technical_concerns": [{
                "id": "T1", "clause_ids": ["R2"],
                "concern": "invalid line", "kind": "validation",
                "evidence": "", "handled_by": "business logic layer"},
                {"id": "T2", "clause_ids": ["R3"],
                 "concern": "weight validation", "kind": "validation",
                 "evidence": "", "handled_by": "input validation layer"}],
            "excluded_clauses": [],
        }
        normalized, issues = capabilities.normalize(body, local)
        self.assertFalse(any("not covered" in issue for issue in issues))
        self.assertEqual(
            [item["clause_ids"] for item in normalized["capabilities"]],
            [["R1", "R2"], ["R3"]])
        self.assertEqual(normalized["technical_concerns"], [])

    def test_grouped_technical_concerns_split_per_clause(self):
        local = {"clauses": [
            {"id": "R1", "source": "Manage bookings.",
             "kind": "capability", "status": "complete"},
            {"id": "R2", "source": "The room must exist.",
             "kind": "constraint", "status": "complete"},
            {"id": "R3", "source": "The guest must exist.",
             "kind": "constraint", "status": "complete"},
        ]}
        body = {
            "capabilities": [{"id": "C1", "clause_ids": ["R1"],
                              "capability": "manage bookings",
                              "evidence": ""}],
            "technical_concerns": [{
                "id": "T1", "clause_ids": ["R2", "R3"],
                "concern": "references", "kind": "validation",
                "evidence": "", "handled_by": "policy"}],
            "excluded_clauses": [],
        }
        normalized, issues = capabilities.normalize(body, local)
        self.assertEqual(issues, [])
        self.assertEqual(
            [item["clause_ids"] for item in normalized["technical_concerns"]],
            [["R2"], ["R3"]])
        self.assertEqual(
            [item["concern"] for item in normalized["technical_concerns"]],
            ["The room must exist.", "The guest must exist."])

    def test_a_continuation_excluded_by_the_model_returns_to_its_capability(self):
        sentence = ("An order starts pending and can become confirmed, "
                    "shipped or cancelled.")
        local = {"clauses": [
            {"id": "R2", "source": "An order starts pending",
             "sentence": sentence, "kind": "capability", "status": "complete",
             "objects": ["order", "state"]},
            {"id": "R3", "source": "can become confirmed, shipped or cancelled",
             "sentence": sentence, "kind": "capability", "status": "complete",
             "objects": ["order", "state"]},
        ]}
        body = {
            "capabilities": [{
                "id": "C1", "clause_ids": ["R2"],
                "capability": "order lifecycle", "evidence": ""}],
            "excluded_clauses": [{
                "clause_ids": ["R3"], "owner": "technical",
                "reason": "state transition"}],
            "technical_concerns": [],
        }
        normalized, _issues = capabilities.normalize(body, local)
        self.assertEqual(
            [item["clause_ids"] for item in normalized["capabilities"]],
            [["R2", "R3"]])
        self.assertEqual(normalized["excluded_clauses"], [])

    def test_a_sentence_continuation_joins_the_previous_capability(self):
        local = {"clauses": [
            {"id": "R4", "source": "Deleting a project is a soft delete: "
             "the project remains in the database",
             "sentence": "Deleting a project is a soft delete: the project "
             "remains in the database but is no longer returned by listing.",
             "kind": "capability", "status": "complete"},
            {"id": "R5", "source": "is no longer returned by listing.",
             "sentence": "Deleting a project is a soft delete: the project "
             "remains in the database but is no longer returned by listing.",
             "kind": "capability", "status": "complete"},
        ]}
        body = {"capabilities": [
            {"id": "C1", "clause_ids": ["R4"],
             "capability": "soft delete", "evidence": ""},
            {"id": "C2", "clause_ids": ["R5"],
             "capability": "listing", "evidence": ""},
        ]}
        normalized, _issues = capabilities.normalize(body, local)
        self.assertEqual(
            [item["clause_ids"] for item in normalized["capabilities"]],
            [["R4", "R5"]])

    def test_a_capability_spanning_two_components_is_split(self):
        local = {"clauses": [
            {"id": "R1", "source": "Manage books.",
             "kind": "capability", "status": "complete"},
            {"id": "R2", "source": "Manage orders.",
             "kind": "capability", "status": "complete"},
        ]}
        body = {"capabilities": [{
            "id": "C1", "clause_ids": ["R1", "R2"],
            "capability": "manage resources", "evidence": ""}]}
        normalized, issues = capabilities.normalize(body, local)
        self.assertEqual(issues, [])
        self.assertEqual(
            [item["clause_ids"] for item in normalized["capabilities"]],
            [["R1"], ["R2"]])

    def test_constraints_are_technical_not_capabilities_or_exclusions(self):
        body = {
            "capabilities": [{
                "id": "C1", "clause_ids": ["R1"],
                "capability": "manage bookings", "evidence": ""}],
            "technical_concerns": [],
            "excluded_clauses": [{
                "clause_ids": ["R2"], "owner": "technical",
                "reason": "rule"}],
        }
        normalized, issues = capabilities.normalize(body, inventory())
        self.assertEqual(
            [item["clause_ids"] for item in normalized["excluded_clauses"]],
            [["R3"]])
        self.assertTrue(any(item["clause_ids"] == ["R2"]
                            for item in normalized["technical_concerns"]))
        self.assertEqual(normalized["technical_concerns"][0]["kind"],
                         "validation")
        self.assertEqual(normalized["coverage"]["missing"], ["R4"])

        body["capabilities"][0]["clause_ids"] = ["R1", "R2"]
        normalized, issues = capabilities.normalize(body, inventory())
        self.assertEqual(
            [item["clause_ids"] for item in normalized["capabilities"]],
            [["R1"]])
        self.assertEqual(
            [item["clause_ids"] for item in normalized["technical_concerns"]],
            [["R2"]])
        self.assertFalse(any("invalid kind" in issue for issue in issues))
        self.assertEqual(normalized["coverage"]["missing"], ["R4"])

    def test_mixed_capability_and_constraints_are_split_not_lost(self):
        body = {
            "capabilities": [{
                "id": "C1", "clause_ids": ["R1", "R2"],
                "capability": "manage bookings", "evidence": ""}],
            "technical_concerns": [],
            "excluded_clauses": [],
        }
        normalized, issues = capabilities.normalize(body, inventory())
        self.assertFalse(any("invalid kind" in issue for issue in issues))
        self.assertFalse(any("empty text" in issue for issue in issues))
        self.assertEqual(
            [item["clause_ids"] for item in normalized["capabilities"]],
            [["R1"]])
        self.assertEqual(
            [item["clause_ids"] for item in normalized["technical_concerns"]],
            [["R2"]])
        self.assertEqual(normalized["coverage"]["missing"], ["R4"])

    def test_a_crud_capability_becomes_a_repository_exclusion(self):
        local = {"clauses": [
            {"id": "R1", "source": "Manage products.",
             "kind": "capability", "status": "complete"},
            {"id": "R2", "source": "Provide CRUD operations.",
             "kind": "capability", "status": "complete"},
        ]}
        body = {
            "capabilities": [{
                "id": "C1", "clause_ids": ["R1"],
                "capability": "manage products", "evidence": ""}],
            "technical_concerns": [{
                "id": "T1", "clause_ids": ["R2"],
                "concern": "CRUD", "kind": "persistence",
                "evidence": "", "handled_by": "repository"}],
            "excluded_clauses": [],
        }
        # The clause text alone is not enough; the deterministic inventory
        # object marks it as CRUD, including when the object is a phrase.
        local["clauses"][1]["objects"] = ["crud operation"]
        normalized, _issues = capabilities.normalize(body, local)
        self.assertEqual(
            normalized["technical_concerns"], [])
        self.assertEqual(
            normalized["excluded_clauses"][0]["clause_ids"], ["R2"])
        self.assertEqual(
            normalized["excluded_clauses"][0]["owner"], "repository")

    def test_technical_labels_and_context_exclusions_are_source_derived(self):
        local = {"clauses": [
            {"id": "R1", "source": "Create an application.",
             "kind": "context", "status": "complete"},
            {"id": "R2", "source": "The ISBN must be unique.",
             "kind": "constraint", "status": "complete"},
        ]}
        body = {
            "capabilities": [],
            "technical_concerns": [{
                "id": "T1", "clause_ids": ["R2"],
                "concern": "model wording", "kind": "validation",
                "evidence": "", "handled_by": "policy"}],
            "excluded_clauses": [{
                "clause_ids": ["R1"], "owner": "technical",
                "reason": "context"}],
        }
        normalized, _issues = capabilities.normalize(body, local)
        self.assertEqual(
            normalized["technical_concerns"][0]["concern"],
            "The ISBN must be unique.")
        self.assertEqual(
            normalized["excluded_clauses"][0]["owner"], "none")

    def test_complete_missing_places_omitted_actionable_clauses(self):
        body = {
            "capabilities": [{
                "id": "C1", "clause_ids": ["R1"],
                "capability": "manage bookings", "evidence": "R1"}],
            "technical_concerns": [],
            "excluded_clauses": [],
        }
        normalized, issues = capabilities.normalize(
            body, inventory(), complete_missing=True)
        self.assertEqual(issues, [])
        self.assertEqual(normalized["coverage"]["ratio"], 1.0)
        self.assertEqual(
            sorted(value for item in normalized["capabilities"]
                   for value in item["clause_ids"]),
            ["R1", "R4"])
        self.assertEqual(
            [item["clause_ids"] for item in normalized["technical_concerns"]],
            [["R2"]])

    def test_prompt_and_grammar_require_clause_ids(self):
        prompt = prompts.capability_plan(
            ["R1: manage booking"], ["book"], ["Booking"])
        self.assertIn("clause_ids", prompt)
        self.assertIn("exactly once", prompt)
        self.assertIn("excluded_clauses", prompt)
        self.assertEqual(grammar_check.check(grammar_open.capability_plan()), [])
        grammar = grammar_open.capability_plan()
        self.assertIn("clause_ids", grammar)
        self.assertIn("excluded-clause", grammar)


if __name__ == "__main__":
    unittest.main()
