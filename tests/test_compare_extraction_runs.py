"""The extraction comparison separates structure from prose and metadata."""

import io
import json
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))

import compare_extraction_runs  # noqa: E402


class CompareRunsTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.root = Path(self.directory.name)
        self.left = self.root / "left"
        self.right = self.root / "right"

    def write(self, run, project, name, body):
        path = run / project
        path.mkdir(parents=True, exist_ok=True)
        (path / f"{name}.json").write_text(
            json.dumps({name: body}), encoding="utf-8")

    def report(self):
        output = self.root / "report.json"
        with redirect_stdout(io.StringIO()):
            code = compare_extraction_runs.main(
                [str(self.left), str(self.right), "--json", str(output)])
        self.assertEqual(code, 0)
        return json.loads(output.read_text(encoding="utf-8"))

    def test_an_identical_project_is_exact(self):
        for run in (self.left, self.right):
            self.write(run, "prompt_same", "data_models", [
                {"name": "Book", "fields": [{"name": "id", "type": "int"}]}])
        report = self.report()
        self.assertEqual(report["counts"], {"exact": 1})

    def test_a_description_change_is_prose_only(self):
        for run, description in ((self.left, "A book"),
                                 (self.right, "A stored book")):
            self.write(run, "prompt_prose", "data_models", [
                {"name": "Book", "description": description,
                 "fields": [{"name": "id", "type": "int"}]}])
        report = self.report()
        self.assertEqual(report["counts"], {"prose-only": 1})

    def test_a_field_type_change_is_structural(self):
        for run, type_name in ((self.left, "int"), (self.right, "str")):
            self.write(run, "prompt_structure", "data_models", [
                {"name": "Book", "fields": [
                    {"name": "id", "type": type_name}]}])
        report = self.report()
        self.assertEqual(report["counts"], {"structure": 1})

    def test_review_flags_are_metadata_not_structure(self):
        for run, flag in ((self.left, False), (self.right, True)):
            self.write(run, "prompt_meta", "data_models", [
                {"name": "Book", "fields": [{"name": "id", "type": "int"}]}])
            self.write(run, "prompt_meta", "components", {
                "review_required": flag,
                "facade": {"type": "cli", "technology": "argparse",
                           "invocation": {"commands": []}}})
        report = self.report()
        self.assertEqual(report["counts"], {"metadata-only": 1})

    def test_a_document_present_in_one_run_is_missing(self):
        self.write(self.left, "prompt_missing", "data_models", [
            {"name": "Book", "fields": [{"name": "id", "type": "int"}]}])
        self.write(self.right, "prompt_missing", "data_models", [
            {"name": "Book", "fields": [{"name": "id", "type": "int"}]}])
        self.write(self.right, "prompt_missing", "errors", [])
        report = self.report()
        self.assertEqual(report["counts"], {"missing": 1})


if __name__ == "__main__":
    unittest.main()
