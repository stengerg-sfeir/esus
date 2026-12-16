"""Responsibilities and service assignments cover their capabilities."""

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from kernel.extraction import responsibilities, service_plan  # noqa: E402


CAPABILITIES = [
    {"id": "C1", "capability": "manage bookings"},
    {"id": "C2", "capability": "manage guests"},
]


class ResponsibilityTests(unittest.TestCase):
    def test_every_capability_gets_a_responsibility(self):
        body, issues = responsibilities.normalize({
            "responsibilities": [
                {"id": "R9", "capability": "C2",
                 "responsibility": "maintain guest records",
                 "kind": "business_capability"},
                {"id": "R2", "capability": "C1",
                 "responsibility": "create and cancel bookings",
                 "kind": "business_capability"},
            ]}, CAPABILITIES)
        self.assertEqual(issues, [])
        self.assertEqual(body["coverage"]["ratio"], 1.0)
        self.assertEqual([item["id"] for item in body["responsibilities"]],
                         ["R1", "R2"])

    def test_missing_and_unknown_capabilities_are_reported(self):
        body, issues = responsibilities.normalize({
            "responsibilities": [{
                "id": "R1", "capability": "C9",
                "responsibility": "invented",
                "kind": "business_capability"}]},
            CAPABILITIES)
        self.assertEqual(body["responsibilities"], [])
        self.assertEqual(body["coverage"]["missing"], ["C1", "C2"])
        self.assertTrue(any("unknown capability" in issue for issue in issues))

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
