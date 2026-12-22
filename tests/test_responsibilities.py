"""Responsibilities and service assignments cover their capabilities."""

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from kernel.extraction import pipeline, responsibilities, service_plan  # noqa: E402


class _Log:
    def __init__(self):
        self.lines = []

    def write(self, message):
        self.lines.append(message)

    def flush(self):
        pass


CAPABILITIES = [
    {"id": "C1", "capability": "manage bookings", "clause_ids": ["R1"]},
    {"id": "C2", "capability": "manage guests", "clause_ids": ["R2"]},
]


class ResponsibilityTests(unittest.TestCase):
    def test_every_capability_gets_a_responsibility(self):
        body, issues = responsibilities.normalize({
            "responsibilities": [
                {"id": "R9", "capability": "C2",
                 "responsibility": "maintain guest records.",
                 "kind": "business_capability", "evidence": ["R2"]},
                {"id": "R2", "capability": "C1",
                 "responsibility": "create and cancel bookings",
                 "kind": "business_capability", "evidence": ["R1"]},
            ]}, CAPABILITIES)
        self.assertEqual(issues, [])
        self.assertEqual(body["coverage"]["ratio"], 1.0)
        self.assertEqual([item["id"] for item in body["responsibilities"]],
                         ["R1", "R2"])
        self.assertEqual(body["responsibilities"][0]["evidence"], ["R1"])
        self.assertEqual(body["responsibilities"][1]["evidence"], ["R2"])
        self.assertEqual(
            [item["responsibility"] for item in body["responsibilities"]],
            ["create and cancel bookings", "maintain guest records"])

    def test_missing_and_unknown_capabilities_are_reported(self):
        body, issues = responsibilities.normalize({
            "responsibilities": [{
                "id": "R1", "capability": "C9",
                "responsibility": "invented",
                "kind": "business_capability",
                "evidence": ["R1"]}]},
            CAPABILITIES)
        self.assertEqual(body["responsibilities"], [])
        self.assertEqual(body["coverage"]["missing"], ["C1", "C2"])
        self.assertTrue(any("unknown capability" in issue for issue in issues))

    def test_missing_canonical_intention_is_reported(self):
        capabilities = [{
            "id": "C1", "capability": "manage bookings",
            "clause_ids": ["R1"],
        }]
        intentions = [{
            "clause_id": "R1", "kind": "capability",
            "verb": "cancel", "object": "booking", "qualifier": "",
            "source": "Staff can cancel bookings.",
        }]
        body, issues = responsibilities.normalize({
            "responsibilities": [{
                "id": "R1", "capability": "C1",
                "responsibility": "Manage bookings",
                "kind": "business_capability",
                "evidence": ["R1"],
            }]}, capabilities, intentions=intentions)
        self.assertEqual(body["coverage"]["ratio"], 1.0)
        self.assertTrue(any("misses canonical intention" in item
                            for item in issues))
        body, issues = responsibilities.normalize({
            "responsibilities": [{
                "id": "R1", "capability": "C1",
                "responsibility": "Staff can cancel bookings.",
                "kind": "business_capability",
                "evidence": ["R1"],
            }]}, capabilities, intentions=intentions)
        self.assertEqual(issues, [])

    def test_evidence_is_canonical_clause_id_list(self):
        capabilities = [{
            "id": "C1", "capability": "manage bookings",
            "clause_ids": ["R1", "R2", "R3"],
        }]
        body, issues = responsibilities.normalize({
            "responsibilities": [{
                "id": "R1", "capability": "C1",
                "responsibility": "manage bookings",
                "kind": "business_capability",
                "evidence": ["R3", "R1", "R3", "R9"],
            }]}, capabilities)
        self.assertEqual(
            body["responsibilities"][0]["evidence"], ["R1", "R3"])
        self.assertTrue(any("unknown clause ids" in issue for issue in issues))
        body, issues = responsibilities.normalize({
            "responsibilities": [{
                "id": "R1", "capability": "C1",
                "responsibility": "manage bookings",
                "kind": "business_capability",
                "evidence": "clause R1: manage bookings",
            }]}, capabilities)
        self.assertEqual(body["responsibilities"][0]["evidence"], [])
        self.assertTrue(any("must be a list" in issue for issue in issues))

    def test_evidence_may_cite_any_known_clause(self):
        capabilities = [{
            "id": "C1", "capability": "manage bookings",
            "clause_ids": ["R2", "R3"],
        }]
        intentions = [
            {"clause_id": "R2"}, {"clause_id": "R3"}, {"clause_id": "R4"},
        ]
        body, issues = responsibilities.normalize({
            "responsibilities": [{
                "id": "R1", "capability": "C1",
                "responsibility": "manage bookings",
                "kind": "business_capability",
                "evidence": ["R4"],
            }]}, capabilities, intentions=intentions)
        self.assertEqual(issues, [])
        self.assertEqual(body["responsibilities"][0]["evidence"], ["R4"])

    def test_empty_responsibilities_are_repaired_once(self):
        pipe = pipeline.Pipeline(llm=None, classifier=None, log=_Log())
        calls = []

        def fake_generate(key, prompt, grammar, **kwargs):
            calls.append((key, prompt, kwargs))
            if len(calls) == 1:
                return []
            return [{
                "id": "R1", "capability": "C1",
                "responsibility": "maintain bookings",
                "kind": "business_capability"}]

        pipe._generate = fake_generate
        body = pipe._responsibility_plan(
            CAPABILITIES, ["R1 [capability]: manage bookings"],
            ("booking add",), ["Booking"])
        self.assertEqual(len(calls), 2)
        self.assertEqual(body["coverage"]["ratio"], 0.5)
        self.assertIn("Previous invalid responsibilities", calls[1][1])
        self.assertFalse(calls[1][2]["store"])

    def test_partial_responsibilities_are_repaired(self):
        pipe = pipeline.Pipeline(llm=None, classifier=None, log=_Log())
        calls = []

        def fake_generate(key, prompt, grammar, **kwargs):
            calls.append((key, prompt, kwargs))
            if len(calls) == 1:
                return [{
                    "id": "R1", "capability": "C1",
                    "responsibility": "maintain bookings",
                    "kind": "business_capability",
                    "evidence": ["R1"]}]
            return [
                {"id": "R1", "capability": "C1",
                 "responsibility": "maintain bookings",
                 "kind": "business_capability",
                 "evidence": ["R1"]},
                {"id": "R2", "capability": "C2",
                 "responsibility": "maintain guest records",
                 "kind": "business_capability",
                 "evidence": ["R2"]},
            ]

        pipe._generate = fake_generate
        body = pipe._responsibility_plan(
            CAPABILITIES, ["R1 [capability]: manage bookings"],
            ("booking add",), ["Booking"])
        self.assertEqual(len(calls), 2)
        self.assertEqual(body["coverage"]["ratio"], 1.0)
        self.assertIn("capability C2 has no responsibility", calls[1][1])

    def test_mechanical_capability_is_assigned_when_model_returns_nothing(self):
        capabilities = [{"id": "C1", "capability": "manage bookings"}]
        decisions = service_plan.normalize_assignments(
            capabilities, {"services": [], "non_service_capabilities": []},
            mechanical_ids=["C1"])
        self.assertEqual(
            [item["capability"] for item in decisions["non_service_capabilities"]],
            ["C1"])
        self.assertEqual(decisions["non_service_capabilities"][0]["owner"],
                         "repository")
        self.assertEqual(
            service_plan.assignment_coverage(capabilities, decisions)["ratio"], 1.0)

    def test_mechanical_capability_contested_by_service_and_non_service_is_assigned(self):
        capabilities = [{"id": "C1", "capability": "manage bookings"}]
        payload = {
            "services": [{"service_name": "BookingService",
                          "root_entities": ["Booking"],
                          "rationale": "bookings",
                          "capabilities": ["C1"]}],
            "non_service_capabilities": [{
                "capability": "C1", "owner": "repository",
                "rationale": "mechanical"}],
        }
        decisions = service_plan.normalize_assignments(
            capabilities, payload, mechanical_ids=["C1"])
        self.assertEqual(decisions["services"], [])
        self.assertEqual(
            [item["capability"] for item in decisions["non_service_capabilities"]],
            ["C1"])
        self.assertEqual(
            service_plan.assignment_coverage(capabilities, decisions)["ratio"], 1.0)

    def test_human_service_owner_decision_replaces_competing_proposals(self):
        capabilities = [{"id": "C1", "capability": "order product lifecycle"}]
        payload = {
            "services": [
                {"service_name": "ProductService", "root_entities": ["Product"],
                 "rationale": "product", "capabilities": ["C1"]},
                {"service_name": "OrderProductService",
                 "root_entities": ["OrderProduct"], "rationale": "order product",
                 "capabilities": ["C1"]},
            ],
            "non_service_capabilities": [
                {"capability": "C1", "owner": "repository", "rationale": "crud"}],
        }
        owner = {
            "capability": "C1", "owner": "service",
            "service_name": "OrderProductService",
            "root_entities": ["Order", "Product"],
            "rationale": "human decision",
        }
        decisions = service_plan.normalize_assignments(
            capabilities, payload, owner_decisions=[owner])
        self.assertEqual(
            [(item["service_name"], item["capabilities"])
             for item in decisions["services"]],
            [("OrderProductService", ["C1"])])
        self.assertEqual(decisions["services"][0]["root_entities"],
                         ["Order", "Product"])
        self.assertEqual(decisions["non_service_capabilities"], [])
        self.assertEqual(
            service_plan.assignment_coverage(capabilities, decisions)["ratio"], 1.0)

    def test_conflicting_service_owners_remain_an_ambiguity(self):
        capabilities = [
            {"id": "C1", "capability": "one"},
            {"id": "C2", "capability": "two"},
        ]
        body = service_plan.normalize_assignments(capabilities, {
            "services": [
                {"service_name": "ZService", "capabilities": ["C1"]},
                {"service_name": "AService", "capabilities": ["C1", "C2"]},
            ],
            "non_service_capabilities": [
                {"capability": "C1", "owner": "repository"},
            ],
        })
        self.assertEqual(
            [service["service_name"] for service in body["services"]],
            ["ZService", "AService"])
        self.assertTrue(all(
            "C1" in service["capabilities"] for service in body["services"]))
        coverage = service_plan.assignment_coverage(capabilities, body)
        self.assertEqual(coverage["ratio"], 1.0)
        self.assertIn("C1", coverage["duplicates"])

    def test_service_assignment_coverage(self):
        capabilities = [
            {"id": "C1", "capability": "one"},
            {"id": "C2", "capability": "two"},
            {"id": "C3", "capability": "three"},
        ]
        coverage = service_plan.assignment_coverage(capabilities, {
            "services": [{
                "service_name": "OneService",
                "capabilities": ["C1", "C2"],
            }],
            "non_service_capabilities": [],
        })
        self.assertEqual(coverage["missing"], ["C3"])
        self.assertEqual(coverage["ratio"], 2 / 3)
        coverage = service_plan.assignment_coverage(capabilities, {
            "services": [{
                "service_name": "OneService",
                "capabilities": ["C1", "C1"],
            }],
            "non_service_capabilities": [{"capability": "C3"}],
        })
        self.assertEqual(coverage["duplicates"], ["C1"])
        self.assertEqual(coverage["missing"], ["C2"])


if __name__ == "__main__":
    unittest.main()
