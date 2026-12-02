"""A body answer that collapses into a repetition is kept as a stub."""

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from generation.stubs.checks import _is_degenerate_answer  # noqa: E402


class DegenerateAnswerTests(unittest.TestCase):
    def test_a_single_character_loop_is_degenerate(self):
        self.assertTrue(_is_degenerate_answer("8" * 1024))

    def test_a_repeated_token_loop_is_degenerate(self):
        self.assertTrue(_is_degenerate_answer("value " * 200))

    def test_a_repeated_line_loop_is_degenerate(self):
        self.assertTrue(_is_degenerate_answer("print('x')\n" * 40))

    def test_normal_code_is_not_degenerate(self):
        body = (
            "orders = self._repos['OrderRepository'].read_all()\n"
            "counts = {'pending': 0, 'confirmed': 0, 'shipped': 0}\n"
            "for order in orders:\n"
            "    key = getattr(order, 'status', None)\n"
            "    if key in counts:\n"
            "        counts[key] += 1\n"
            "return counts\n"
        )
        self.assertFalse(_is_degenerate_answer(body))

    def test_a_short_answer_is_not_degenerate(self):
        self.assertFalse(_is_degenerate_answer("return 0"))
        self.assertFalse(_is_degenerate_answer(""))


if __name__ == "__main__":
    unittest.main()
