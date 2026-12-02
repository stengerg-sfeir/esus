"""Reviewed generated bodies are reused only for identical contracts."""

import json
import tempfile
import unittest
from pathlib import Path

from generation.stubs.fill import _spliced_candidate
from generation.stubs.reuse import load_method_repairs, reuse_reviewed_bodies


class ReviewedBodyReuseTests(unittest.TestCase):
    def previous(self):
        return {"repositories.py": (
            "class BookRepository:\n"
            "    def get_book(self, book_id: int) -> Book:\n"
            "        \"\"\"Fetch book [llm-written by qwen3; requirements_sha="
            + "a" * 64 + "; architecture_sha256=" + "b" * 64
            + "; review_sha256=" + "c" * 64 + "]\"\"\"\n"
            "        return self._store.get('Book', book_id)\n"
        )}

    def fresh(self, signature="def get_book(self, book_id: int) -> Book:",
              description="Fetch book"):
        return {"repositories.py": (
            "class BookRepository:\n"
            f"    {signature}\n"
            f"        \"\"\"{description} [stub]\"\"\"\n"
            "        raise NotImplementedError(\n"
            "            \"not implemented\")\n"
        )}

    def test_generated_body_tag_contains_all_provenance_hashes(self):
        candidate = _spliced_candidate(
            "class BookRepository:\n"
            "    def get_book(self, book_id: int) -> Book:\n"
            "        \"\"\"Fetch book [stub]\"\"\"\n"
            "        raise NotImplementedError()\n",
            2, 3, {"docstring": '        """Fetch book [stub]"""'},
            ["return self._store.get('Book', book_id)"], "qwen3",
            {"requirements_sha": "a" * 64, "architecture_sha256": "b" * 64,
             "review_sha256": "c" * 64},
        )
        self.assertIn("requirements_sha=" + "a" * 64, candidate)
        self.assertIn("architecture_sha256=" + "b" * 64, candidate)
        self.assertIn("review_sha256=" + "c" * 64, candidate)
        compile(candidate, "repositories.py", "exec")

    def test_reuses_when_signature_and_description_match(self):
        files = self.fresh()
        rows = reuse_reviewed_bodies(files, self.previous(), {
            "requirements_sha": "a" * 64,
            "architecture_sha256": "b" * 64,
            "review_sha256": "c" * 64,
        })
        self.assertTrue(any(status == "reused" for _, status, _ in rows))
        self.assertIn("return self._store.get", files["repositories.py"])

    def test_keeps_stub_when_signature_changes(self):
        files = self.fresh(signature="def get_book(self, book_id: str) -> Book:")
        rows = reuse_reviewed_bodies(files, self.previous(), {
            "requirements_sha": "a" * 64,
            "architecture_sha256": "b" * 64,
            "review_sha256": "c" * 64,
        })
        self.assertTrue(any(status == "kept" for _, status, _ in rows))
        self.assertIn("raise NotImplementedError", files["repositories.py"])

    def test_keeps_stub_when_provenance_changes(self):
        files = self.fresh()
        rows = reuse_reviewed_bodies(files, self.previous(), {
            "requirements_sha": "c" * 64,
            "architecture_sha256": "b" * 64,
            "review_sha256": "c" * 64,
        })
        self.assertTrue(any(status == "kept" for _, status, _ in rows))
        self.assertIn("raise NotImplementedError", files["repositories.py"])

    def test_keeps_stub_when_reviewed_contract_changes(self):
        files = self.fresh()
        rows = reuse_reviewed_bodies(files, self.previous(), {
            "requirements_sha": "a" * 64,
            "architecture_sha256": "b" * 64,
            "review_sha256": "d" * 64,
        })
        self.assertTrue(any(status == "kept" for _, status, _ in rows))
        self.assertIn("raise NotImplementedError", files["repositories.py"])

    def test_method_repairs_require_complete_current_provenance(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory, "method_repairs.json")
            record = {"holder": "BookRepository", "method": "get_book"}
            path.write_text(json.dumps({"repairs": [record]}), encoding="utf-8")
            self.assertEqual(load_method_repairs(directory, "a" * 64, "b" * 64), {})
            self.assertEqual(load_method_repairs(directory), {})
            path.write_text(json.dumps({
                "repairs": [record],
                "requirements_sha": "a" * 64,
                "architecture_sha256": "b" * 64,
            }), encoding="utf-8")
            self.assertEqual(
                load_method_repairs(directory, "a" * 64, "b" * 64),
                {("BookRepository", "get_book"): record},
            )

    def test_keeps_legacy_unstamped_body(self):
        previous = {"repositories.py": (
            "class BookRepository:\n"
            "    def get_book(self, book_id: int) -> Book:\n"
            "        \"\"\"Fetch book [llm-written by qwen3]\"\"\"\n"
            "        return self._store.get('Book', book_id)\n"
        )}
        files = self.fresh()
        rows = reuse_reviewed_bodies(files, previous, {
            "requirements_sha": "a" * 64,
            "architecture_sha256": "b" * 64,
            "review_sha256": "c" * 64,
        })
        self.assertTrue(any(status == "kept" for _, status, _ in rows))
        self.assertIn("raise NotImplementedError", files["repositories.py"])

    def test_keeps_stub_when_contract_description_changes(self):
        files = self.fresh(description="Fetch only active book")
        rows = reuse_reviewed_bodies(files, self.previous(), {
            "requirements_sha": "a" * 64,
            "architecture_sha256": "b" * 64,
            "review_sha256": "c" * 64,
        })
        self.assertTrue(any(status == "kept" for _, status, _ in rows))
        self.assertIn("raise NotImplementedError", files["repositories.py"])


if __name__ == "__main__":
    unittest.main()
