"""State actions get the not-found errors their entity keys require."""

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from kernel.extraction import repairs  # noqa: E402


def service(method, params, raises=()):
    return [{
        "service_name": "BorrowingService",
        "methods": [{
            "name": method,
            "params": [{"name": name, "type": "int"} for name in params],
            "raises": list(raises),
        }],
    }]


MODELS = [{"name": "Book"}, {"name": "Member"}]


class StateActionErrorTests(unittest.TestCase):
    def test_a_state_action_adds_both_entity_errors(self):
        errors, services = repairs.repair_state_action_not_found(
            [], service("borrow_book", ("book_id", "member_id")), MODELS)
        names = {item["name"] for item in errors}
        self.assertEqual(names, {"BookNotFoundError", "MemberNotFoundError"})
        raises = set(services[0]["methods"][0]["raises"])
        self.assertEqual(raises, {"BookNotFoundError", "MemberNotFoundError"})

    def test_an_existing_exception_naming_is_reused(self):
        errors = [{"name": "BookNotFoundException", "base": "LookupError"}]
        errors, services = repairs.repair_state_action_not_found(
            errors, service("borrow_book", ("book_id",)), MODELS)
        self.assertEqual([item["name"] for item in errors],
                         ["BookNotFoundException"])
        self.assertIn("BookNotFoundException",
                      services[0]["methods"][0]["raises"])

    def test_a_non_state_method_is_left_alone(self):
        errors, services = repairs.repair_state_action_not_found(
            [], service("read_all", ("book_id",)), MODELS)
        self.assertEqual(errors, [])
        self.assertEqual(services[0]["methods"][0]["raises"], [])

    def test_a_missing_raise_is_not_duplicated(self):
        errors = [{"name": "BookNotFoundError", "base": "LookupError"}]
        errors, services = repairs.repair_state_action_not_found(
            errors, service("borrow_book", ("book_id",),
                            ("BookNotFoundError",)), MODELS)
        self.assertEqual(
            services[0]["methods"][0]["raises"].count("BookNotFoundError"), 1)


if __name__ == "__main__":
    unittest.main()
