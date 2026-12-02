"""A body that uses a class from a standard module gets its import."""

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from generation.stubs.parser import _add_imports  # noqa: E402


class BodyImportTests(unittest.TestCase):
    def test_decimal_gets_the_class_import(self):
        text, added = _add_imports(
            "import json\n\nclass S:\n    pass\n",
            "return Decimal('1.00')",
        )
        self.assertIn("from decimal import Decimal", text)
        self.assertIn("decimal.Decimal", added)

    def test_an_existing_decimal_import_is_not_duplicated(self):
        text, added = _add_imports(
            "from decimal import Decimal\n\nclass S:\n    pass\n",
            "return Decimal('1.00')",
        )
        self.assertEqual(text.count("from decimal import Decimal"), 1)
        self.assertNotIn("decimal.Decimal", added)

    def test_module_imports_still_work(self):
        text, added = _add_imports(
            "import json\n\nclass S:\n    pass\n",
            "return json.dumps({})",
        )
        self.assertIn("import json", text)
        self.assertNotIn("import json\nimport json", text)
        self.assertNotIn("json", added)


if __name__ == "__main__":
    unittest.main()
