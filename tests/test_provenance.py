"""Provenance stamps fail closed when architecture changes or is incomplete."""

import json
import tempfile
import unittest
from pathlib import Path

from kernel.extraction.provenance import (
    current_provenance, provenance_matches, stamp_payload,
)


class ProvenanceTests(unittest.TestCase):
    def make_project(self, root):
        root = Path(root)
        (root / "requirements.txt").write_text("Manage books.\\n", encoding="utf-8")
        documents = {
            "intentions": [],
            "invariants": [],
            "data_models": [{"name": "Book", "fields": [
                {"name": "id", "type": "int", "primary_key": True},
                {"name": "available", "type": "bool"},
            ]}],
            "components": {},
            "service_contracts": [],
            "interaction_adapters": [],
            "persistence_ports": {"repositories": []},
            "pattern_matches": [],
            "errors": [],
        }
        for name, value in documents.items():
            (root / f"{name}.json").write_text(
                json.dumps({name: value}), encoding="utf-8")
        return root

    def test_architecture_change_invalidates_same_requirements(self):
        with tempfile.TemporaryDirectory() as directory:
            root = self.make_project(directory)
            payload = stamp_payload(root, {"decisions": []})
            self.assertTrue(provenance_matches(payload, current_provenance(root)))
            models_path = root / "data_models.json"
            models = json.loads(models_path.read_text(encoding="utf-8"))
            models["data_models"][0]["fields"][1]["type"] = "str"
            models_path.write_text(json.dumps(models), encoding="utf-8")
            self.assertFalse(provenance_matches(payload, current_provenance(root)))

    def test_legitimately_absent_optional_documents_still_have_provenance(self):
        with tempfile.TemporaryDirectory() as directory:
            root = self.make_project(directory)
            (root / "interaction_adapters.json").unlink()
            (root / "persistence_ports.json").unlink()
            current = current_provenance(root)
            self.assertTrue(current["requirements_sha"])
            self.assertTrue(current["architecture_sha256"])
            payload = stamp_payload(root, {"decisions": []})
            self.assertTrue(provenance_matches(payload, current))

    def test_missing_architecture_document_fails_closed(self):
        with tempfile.TemporaryDirectory() as directory:
            root = self.make_project(directory)
            (root / "errors.json").unlink()
            self.assertIsNone(current_provenance(root)["architecture_sha256"])
            self.assertFalse(provenance_matches(
                {"requirements_sha": "x", "architecture_sha256": "y"},
                current_provenance(root)))


if __name__ == "__main__":
    unittest.main()
