"""Downstream contracts and patterns use stable keys and frozen answers."""

import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from kernel.extraction import downstream  # noqa: E402


REQUIREMENTS = "Staff cancel orders."


def contract(holder="OrderService", method="cancel_order"):
    return {
        "holder": holder,
        "method": method,
        "effects": [{"target": "order.status", "op": "set",
                     "value": "cancelled"}],
        "decided_by": "user",
    }


class DownstreamTests(unittest.TestCase):
    def test_contract_keys_are_normalized_and_deduplicated(self):
        first = contract("OrderService", "cancel_order")
        second = contract("OrderService", "cancel_order")
        records = downstream.normalize_contracts([second, first])
        self.assertEqual(len(records), 1)
        self.assertEqual(downstream.contract_key(records[0]),
                         "orderservice.cancelorder")

    def test_pattern_key_uses_the_contract_source(self):
        key = downstream.pattern_key({
            "source": "contract:OrderService.cancel_order",
            "text": "cancel an order",
        })
        self.assertEqual(key, "contract:orderservice.cancelorder")

    def test_frozen_contract_is_reused_and_stale_answers_are_dropped(self):
        with tempfile.TemporaryDirectory() as directory:
            record = contract()
            decisions = downstream.freeze(
                directory, [], "method_contract",
                downstream.contract_key(record), record,
                requirements_text=REQUIREMENTS)
            loaded = downstream.load_decisions(directory, REQUIREMENTS)
            self.assertEqual(len(loaded), 1)
            applied = downstream.apply_contracts([record], loaded)
            self.assertEqual(applied, downstream.normalize_contracts([record]))
            stale = downstream.load_decisions(directory, "Other requirements.")
            self.assertEqual(stale, [])
            self.assertEqual(len(decisions), 1)

    def test_frozen_pattern_is_applied(self):
        with tempfile.TemporaryDirectory() as directory:
            key = "contract:orderservice.cancelorder"
            downstream.freeze(
                directory, [], "pattern_match", key,
                {"pattern_id": "STOCK_SUFFICIENCY_GUARD"},
                requirements_text=REQUIREMENTS)
            decisions = downstream.load_decisions(directory, REQUIREMENTS)
            result = downstream.apply_patterns([{
                "source": "contract:OrderService.cancel_order",
                "text": "cancel an order",
                "pattern_id": "NO_PATTERN_IN_DOMAIN",
            }], decisions)
        self.assertEqual(result[0]["pattern_id"], "STOCK_SUFFICIENCY_GUARD")
        self.assertEqual(result[0]["decision"], "decided")


if __name__ == "__main__":
    unittest.main()
