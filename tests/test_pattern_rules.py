"""The semantic rules live in a catalog, not in domain branches."""

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from kernel import pattern_rules  # noqa: E402


class PatternRulesTests(unittest.TestCase):
    def test_the_catalog_loads_and_has_unique_ids(self):
        catalog = pattern_rules.load()
        self.assertTrue(catalog)
        for pattern_id, entry in catalog.items():
            self.assertEqual(entry["pattern_id"], pattern_id)
            self.assertIn(entry["layer"], ("contract", "extraction"))
            self.assertIsInstance(entry["data"], dict)

    def test_stock_flow_declares_both_directions_and_field_tokens(self):
        spec = pattern_rules.stock_flow()
        self.assertIn("increment", spec["directions"])
        self.assertIn("decrement", spec["directions"])
        self.assertIn("stock", spec["field_tokens"])
        self.assertEqual(spec["amount_param"], "quantity")

    def test_state_transition_synthesis_is_data(self):
        verbs = pattern_rules.state_transition_synthesis()["verbs"]
        self.assertEqual(verbs["return"][0], "returned")
        self.assertIsNone(verbs["return"][1])

    def test_extraction_tables_are_catalogued(self):
        actions = pattern_rules.prose_state_actions()
        self.assertIn("confirm", actions["actions"])
        self.assertIn("cancel", actions["always_without_adapter"])
        self.assertIn("borrow", pattern_rules.state_action_verbs())

    def test_command_families_and_capabilities_are_catalogued(self):
        self.assertEqual(pattern_rules.command_families()["borrow"], "create")
        self.assertEqual(pattern_rules.command_families()["restock"], "update")
        self.assertIn("search", pattern_rules.capability_actions()["stems"])
        self.assertIn("find",
                      pattern_rules.capability_actions()["evidence"]["search"])

    def test_command_stems_and_slot_preferences_are_catalogued(self):
        from kernel.consistency import checks_surface
        self.assertIn("loan", pattern_rules.command_verb_stems()["borrow"])
        self.assertEqual(checks_surface.COMMAND_VERB_STEMS["borrow"],
                         pattern_rules.command_verb_stems()["borrow"])
        self.assertIn("quantity",
                      pattern_rules.slot_preferences()["comparison_field"])

    def test_contract_repair_words_are_catalogued(self):
        words = pattern_rules.contract_repair_words()
        self.assertIn("active", words["returned_source_values"])
        self.assertIn("order", words["parent_binding_tokens"])

    def test_state_evidence_is_catalogued(self):
        spec = pattern_rules.state_evidence()
        self.assertIn("starts?", spec["pattern"])
        self.assertIn("states", spec["ignored_words"])

    def test_interval_overlap_declares_its_field_vocabulary(self):
        spec = pattern_rules.interval_overlap()
        self.assertIn("start", spec["start_tokens"])
        self.assertIn("end", spec["end_tokens"])
        self.assertIn("trigger", spec)


if __name__ == "__main__":
    unittest.main()
