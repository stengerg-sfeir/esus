"""Chat mode: one entry point, probe, ask what needs a human, re-probe.

`--chat` refuses piped requirements (questions arrive over stdin — a pipe
would EOF every answer into a silent skip), resolves requirements from file
or terminal, runs each review only when its questions exist, and reports
structural blockers without asking: no typed answer fixes those.
"""

import io
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import pipeline.extract_arch as extract_arch  # noqa: E402


class ResolveRequirementsTests(unittest.TestCase):
    def args(self, **overrides):
        values = {"requirements": None}
        values.update(overrides)
        return type("Args", (), values)()

    def test_stdin_requirements_are_read(self):
        with mock.patch.object(sys.stdin, "read", return_value="  words  "):
            self.assertEqual(
                extract_arch.resolve_requirements(self.args()), "words")

    def test_empty_stdin_is_an_error_not_an_empty_run(self):
        with mock.patch.object(sys.stdin, "read", return_value="   "):
            with io.StringIO() as buffer, redirect_stdout(buffer):
                self.assertIsNone(extract_arch.resolve_requirements(self.args()))

    def test_a_requirements_file_is_read(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "prompt.txt"
            path.write_text("  words  ", encoding="utf-8")
            self.assertEqual(
                extract_arch.resolve_requirements(self.args(requirements=str(path))),
                "words")

    def test_a_missing_requirements_file_is_an_error(self):
        with io.StringIO() as buffer, redirect_stdout(buffer):
            self.assertIsNone(
                extract_arch.resolve_requirements(self.args(requirements="/nope.txt")))


class ChatModeDefaultTests(unittest.TestCase):
    """The terminal decides whether asking is possible; an explicit flag wins."""

    @staticmethod
    def args(chat=None):
        return type("Args", (), {"chat": chat})()

    @staticmethod
    def stdin(tty):
        return type("Stdin", (), {"isatty": lambda self: tty})()

    def test_a_terminal_defaults_to_chat(self):
        chat, interactive = extract_arch.resolve_chat_mode(
            self.args(), self.stdin(True))
        self.assertTrue(chat)
        self.assertTrue(interactive)

    def test_a_pipe_defaults_to_no_chat(self):
        chat, interactive = extract_arch.resolve_chat_mode(
            self.args(), self.stdin(False))
        self.assertFalse(chat)
        self.assertFalse(interactive)

    def test_explicit_chat_wins_on_a_pipe(self):
        chat, _interactive = extract_arch.resolve_chat_mode(
            self.args(True), self.stdin(False))
        self.assertTrue(chat)

    def test_explicit_no_chat_wins_on_a_terminal(self):
        chat, _interactive = extract_arch.resolve_chat_mode(
            self.args(False), self.stdin(True))
        self.assertFalse(chat)

    def test_an_internal_resume_round_never_chats(self):
        args = type("Args", (), {"chat": None, "resume_round": True})()
        chat, interactive = extract_arch.resolve_chat_mode(
            args, self.stdin(True))
        self.assertFalse(chat)
        self.assertTrue(interactive)

    def test_parser_defaults_to_none_and_accepts_both_flags(self):
        base = ["--model", "m.gguf", "--output", "out/x"]
        parser = extract_arch.build_parser()
        self.assertIsNone(parser.parse_args(base).chat)
        self.assertTrue(parser.parse_args(base + ["--chat"]).chat)
        self.assertFalse(parser.parse_args(base + ["--no-chat"]).chat)

    def test_non_tty_warning_names_the_unreviewed_reviews(self):
        text = extract_arch.unreviewed_warning(False, None)
        self.assertIn("no human review", text)
        self.assertIn("method contracts", text)
        self.assertIn("inferred uniqueness", text)
        self.assertIn("may be incomplete or wrong", text)

    def test_explicit_chat_on_a_pipe_warns_about_eof(self):
        self.assertIn("EOF", extract_arch.noninteractive_chat_warning())


class ChatFlowTests(unittest.TestCase):
    def flow(self, directory, ties=0, pairs=(), blockers=(), tie_run=None,
             alias_run=None, contracts=(), contract_run=None,
             duplicates=(), routes=(), slots=(), slot_run=None,
             surface_run=None, uniques=(), unique_run=None):
        from kernel.consistency.report import Finding

        lines = []
        with mock.patch("pipeline.probe_readiness.check_prompt") as checked, \
             mock.patch("pipeline.probe_readiness.open_questions") as opened, \
             mock.patch("reviews.review_aliases.collect_questions") as collected, \
             mock.patch("reviews.review_contracts.collect_contracts") as contract_collected, \
             mock.patch("reviews.review_slots.collect_slots") as slot_collected, \
             mock.patch("reviews.review_surface.collect_duplicates") as duplicate_collected, \
             mock.patch("reviews.review_surface.collect_routes") as route_collected, \
             mock.patch("reviews.review_uniqueness.collect_questions") as unique_collected:
            checked.return_value = (
                [Finding("warning", "uncovered_field", b) for b in blockers], [], None)
            opened.return_value = ties
            collected.return_value = (list(pairs), {})
            contract_collected.return_value = (list(contracts), {})
            slot_collected.return_value = (list(slots), {})
            duplicate_collected.return_value = (list(duplicates), {})
            route_collected.return_value = (list(routes), {})
            unique_collected.return_value = (list(uniques), {})
            remaining = extract_arch.chat_flow(
                directory, out_fn=lines.append,
                tie_runner=tie_run, alias_runner=alias_run,
                slot_runner=slot_run, surface_runner=surface_run,
                contract_runner=contract_run, unique_runner=unique_run)
        return remaining, lines

    def test_a_clean_output_asks_nothing(self):
        with tempfile.TemporaryDirectory() as directory:
            remaining, lines = self.flow(directory)
            self.assertEqual(remaining, [])
            self.assertTrue(any("0 blocker(s) remain" in line for line in lines))

    def test_ties_run_only_the_tie_review(self):
        asked = []

        def tie_runner(path):
            asked.append(("ties", path))
            return 1, 1

        with tempfile.TemporaryDirectory() as directory:
            remaining, _ = self.flow(directory, ties=2, tie_run=tie_runner,
                                     alias_run=lambda p: asked.append(("aliases", p)) or (0, 0))
            self.assertEqual(asked, [("ties", directory)])
            self.assertEqual(remaining, [])

    def test_pairs_run_only_the_alias_review(self):
        asked = []

        def run_aliases(path):
            asked.append(("aliases", path))
            return 1, 1

        with tempfile.TemporaryDirectory() as directory:
            remaining, _ = self.flow(
                directory,
                pairs=[{"action": "a", "field": "f", "suggestions": []}],
                tie_run=lambda p: asked.append(("ties", p)) or (0, 0),
                alias_run=run_aliases)
            self.assertEqual(asked, [("aliases", directory)])
            self.assertEqual(remaining, [])

    def test_a_stranded_flag_runs_the_surface_review(self):
        asked = []

        def run_surface(path):
            asked.append(("surface", path))
            return 1, 1

        with tempfile.TemporaryDirectory() as directory:
            remaining, lines = self.flow(
                directory,
                routes=[{"command": "member", "subcommand": "list",
                         "flag": "active_only"}],
                surface_run=run_surface)
            self.assertEqual(asked, [("surface", directory)])
            self.assertEqual(remaining, [])
            self.assertTrue(any("surface node/flag(s) need a human" in line
                                for line in lines))

    def test_slots_run_before_surface_routes(self):
        """A stub method becomes a route candidate only after its slot
        answer; asking the surface review first offers a false drop-only."""
        asked = []

        def run_slots(path):
            asked.append("slots")
            return 1, 1

        def run_surface(path):
            asked.append("surface")
            return 1, 1

        with tempfile.TemporaryDirectory() as directory:
            remaining, _ = self.flow(
                directory,
                slots=[{"holder": "MemberRepository",
                        "method": "find_active_members"}],
                routes=[{"command": "member", "subcommand": "list",
                         "flag": "active_only"}],
                slot_run=run_slots, surface_run=run_surface)
            self.assertEqual(asked, ["slots", "surface"])
            self.assertEqual(remaining, [])

    def test_contract_questions_run_the_contract_review(self):
        asked = []

        def run_contracts(path):
            asked.append(("contracts", path))
            return 1, 1

        with tempfile.TemporaryDirectory() as directory:
            remaining, lines = self.flow(
                directory, contracts=[{"holder": "S", "method": "m"}],
                contract_run=run_contracts)
            self.assertEqual(asked, [("contracts", directory)])
            self.assertEqual(remaining, [])
            self.assertTrue(any("method contract(s) need a human" in line
                                for line in lines))

    def test_uniqueness_questions_run_the_uniqueness_review(self):
        asked = []

        def run_uniqueness(path):
            asked.append(("uniqueness", path))
            return 1, 1

        with tempfile.TemporaryDirectory() as directory:
            remaining, lines = self.flow(
                directory,
                uniques=[{"kind": "inferred_unique", "fields": [
                    {"entity": "Contact", "field": "email"}]}],
                unique_run=run_uniqueness)
            self.assertEqual(asked, [("uniqueness", directory)])
            self.assertEqual(remaining, [])
            self.assertTrue(any("uniqueness question(s) need a human" in line
                                for line in lines))

    def test_structural_blockers_are_reported_never_asked(self):
        asked = []
        with tempfile.TemporaryDirectory() as directory:
            remaining, lines = self.flow(
                directory, blockers=["surface omits it"],
                tie_run=lambda p: asked.append(1) or (0, 0),
                alias_run=lambda p: asked.append(1) or (0, 0))
            self.assertEqual(asked, [])
            self.assertEqual(len(remaining), 1)
            self.assertTrue(any("surface omits it" in line for line in lines))


if __name__ == "__main__":
    unittest.main()
