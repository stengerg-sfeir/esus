"""Review-sidecar reuse is gated by the full extracted architecture."""

import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from kernel.extraction.decisions import requirements_sha  # noqa: E402
from scripts.plan_review_sidecars import signatures, valid_sidecar  # noqa: E402


class ArchitectureFingerprintTests(unittest.TestCase):
    def write_project(self, root, field_type):
        project = Path(root) / "prompt_01"
        project.mkdir()
        (project / "requirements.txt").write_text(
            "Manage books.\\n", encoding="utf-8")
        documents = {
            "intentions": [],
            "invariants": [],
            "data_models": [{
                "name": "Book",
                "fields": [
                    {"name": "id", "type": "int", "primary_key": True},
                    {"name": "available", "type": field_type},
                ],
            }],
            "components": {"facade": {"invocation": {"commands": []}}},
            "service_contracts": [{
                "service_name": "BookService",
                "methods": [{"name": "update", "params": [
                    {"name": "available", "type": field_type}]}],
            }],
            "interaction_adapters": [],
            "persistence_ports": {"repositories": [], "entity_mappings": []},
            "pattern_matches": [],
            "errors": [],
        }
        for name, body in documents.items():
            (project / f"{name}.json").write_text(
                json.dumps({name: body}), encoding="utf-8")
        return project

    def test_optional_documents_can_be_absent_in_a_complete_fingerprint(self):
        with tempfile.TemporaryDirectory() as directory:
            project = self.write_project(directory, "int")
            (project / "interaction_adapters.json").unlink()
            (project / "persistence_ports.json").unlink()
            signature = signatures(project)
            self.assertIsNotNone(signature["architecture_sha256"])

    def test_only_sidecars_with_matching_complete_provenance_are_reusable(self):
        with tempfile.TemporaryDirectory() as directory:
            project = self.write_project(directory, "int")
            signature = signatures(project)
            self.assertEqual(
                signature["requirements_sha256"],
                requirements_sha((project / "requirements.txt").read_text(
                    encoding="utf-8")),
            )
            sidecar = project / "method_repairs.json"
            sidecar.write_text(json.dumps({
                "repairs": [],
                "requirements_sha": signature["requirements_sha256"],
                "architecture_sha256": signature["architecture_sha256"],
            }), encoding="utf-8")
            self.assertTrue(valid_sidecar(sidecar, signature))
            sidecar.write_text(json.dumps({
                "repairs": [],
                "requirements_sha": signature["requirements_sha256"],
            }), encoding="utf-8")
            self.assertFalse(valid_sidecar(sidecar, signature))
            sidecar.write_text(json.dumps({
                "repairs": [],
                "requirements_sha": "stale",
                "architecture_sha256": signature["architecture_sha256"],
            }), encoding="utf-8")
            self.assertFalse(valid_sidecar(sidecar, signature))

    def test_field_type_change_changes_architecture_fingerprint(self):
        with tempfile.TemporaryDirectory() as directory:
            first = self.write_project(directory, "int")
            before = signatures(first)
            (first / "data_models.json").write_text(json.dumps({
                "data_models": [{
                    "name": "Book",
                    "fields": [
                        {"name": "id", "type": "int", "primary_key": True},
                        {"name": "available", "type": "bool"},
                    ],
                }],
            }), encoding="utf-8")
            after = signatures(first)
            self.assertEqual(before["models"], after["models"])
            self.assertEqual(before["services"], after["services"])
            self.assertNotEqual(
                before["architecture_sha256"], after["architecture_sha256"])


if __name__ == "__main__":
    unittest.main()
