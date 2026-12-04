"""Deterministic slot answers follow the method's own words."""

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from scripts.answer_reviews import _evidence_choice


class EvidenceChoiceTests(unittest.TestCase):
    def test_a_stock_level_read_sums_the_stock_field(self):
        self.assertEqual(
            _evidence_choice(
                ["price", "stock_quantity"],
                "get_product_stock_level Returns the current stock quantity "
                "of a product by its product ID."),
            "stock_quantity",
        )

    def test_a_price_aggregate_selects_price(self):
        self.assertEqual(
            _evidence_choice(
                ["stock_quantity", "price"],
                "total_product_price Returns the total price of products."),
            "price",
        )

    def test_an_ambiguous_method_stays_open(self):
        self.assertIsNone(
            _evidence_choice(
                ["price", "stock_quantity"],
                "summarize_products Returns a product summary."))


if __name__ == "__main__":
    unittest.main()
