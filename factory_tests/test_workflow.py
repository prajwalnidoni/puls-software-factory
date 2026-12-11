"""Regression checks for rejecting unsafe proposals and failed candidates."""

import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from factory.__main__ import check_acceptance, process, verify_candidate
from factory.provider import AgentResult, stream_usage
from factory.workspace import candidate_from, ensure_clean, git, materialize, test_supersessions


PASSING_TEST = """import unittest

class Ticket(unittest.TestCase):
    def test_behavior(self):
        print("local check")
        self.assertEqual(2 + 2, 4)
"""
TEST_PATH = "tests/test_ticket.py"
EXISTING_TEST_PATH = "tests/test_existing.py"
APPLICATION_PATH = "platform_app/value.py"
EXISTING_TEST = """import unittest
from platform_app.value import amount

class Existing(unittest.TestCase):
    def test_behavior(self):
        self.assertEqual(amount(), 4)
"""


def proposal(*changes):
    return {
        "status": "implemented",
        "summary": "A local ticket result.",
        "remaining": [],
        "assumptions": [],
        "acceptance": [{"tests": ["test_behavior"], "criterion": "Check the requested behavior."}],
        "changes": [{"path": path, "content": text} for path, text in changes],
    }


class ProposalTests(unittest.TestCase):
    def test_factory_and_parent_paths_cannot_be_changed(self):
        for path in ("factory/agent.md", "platform_app/../README.md", "tests/aux.py"):
            with self.subTest(path=path), self.assertRaises(ValueError):
                candidate_from({}, proposal((path, "changed")))

    def test_implementation_requires_executable_test_file(self):
        with self.assertRaisesRegex(ValueError, "executable ticket test"):
            candidate_from({}, proposal(("platform_app/data.py", "data = 1\n")))

    def test_committed_tests_and_fixtures_cannot_be_silently_replaced(self):
        base = {EXISTING_TEST_PATH: EXISTING_TEST, "tests/fixture.json": "{}"}
        for path, content in ((EXISTING_TEST_PATH, None), (EXISTING_TEST_PATH, PASSING_TEST), ("tests/fixture.json", "[]")):
            with self.subTest(path=path, content=content):
                with self.assertRaisesRegex(ValueError, "committed test files are protected"):
                    candidate_from(base, proposal((path, content), (TEST_PATH, PASSING_TEST)))

    def test_supersession_must_name_a_committed_test_module(self):
        base = {EXISTING_TEST_PATH: EXISTING_TEST, "tests/fixture.json": "{}"}
        for path in ("tests/fixture.json", "tests/test_missing.py"):
            with self.subTest(path=path), self.assertRaisesRegex(ValueError, "existing test module"):
                test_supersessions(f"Supersedes test file: {path}", base)

    def test_named_acceptance_test_must_pass(self):
        with self.assertRaisesRegex(ValueError, "could not be found"):
            check_acceptance(proposal(), {"passed_tests": ["tests.test_ticket.Ticket.test_other"]})

    def test_one_criterion_can_reference_multiple_tests(self):
        checks = {"acceptance": [{"criterion": "Valid and invalid input", "tests": ["test_good", "test_bad"]}]}
        evidence = {"passed_tests": ["tests.test_ticket.Ticket.test_good", "tests.test_ticket.Ticket.test_bad"]}
        check_acceptance(checks, evidence, [TEST_PATH])
        with self.assertRaisesRegex(ValueError, "test_bad"):
            check_acceptance(checks, {"passed_tests": evidence["passed_tests"][:1]}, [TEST_PATH])

    def test_implementation_must_map_a_check_to_a_changed_test_module(self):
        evidence = {"passed_tests": ["tests.test_ticket.Ticket.test_behavior"]}
        with self.assertRaisesRegex(ValueError, "changed test file"):
            check_acceptance(proposal(), evidence, ["tests/test_unrelated.py"])
        check_acceptance(proposal(), evidence, [TEST_PATH])

    def test_usage_uses_completion_events(self):
        events = (
            b'invalid\n{"type":"turn.started"}\n'
            b'{"type":"turn.completed","usage":{"input_tokens":100,"cached_input_tokens":20,"output_tokens":3}}\n'
        )
        self.assertEqual(stream_usage(events), {"input_tokens": 100, "cached_input_tokens": 20, "output_tokens": 3})
        self.assertIsNone(stream_usage(b'{"type":"turn.failed"}'))


class VerificationTests(unittest.TestCase):
    def test_printing_inside_test_keeps_structured_evidence(self):
        evidence = verify_candidate({"tests/__init__.py": "", TEST_PATH: PASSING_TEST}, 15, None)
        self.assertTrue(evidence["passed"], evidence)
        self.assertEqual(evidence["passed_tests"], ["tests.test_ticket.Ticket.test_behavior"])
        self.assertIn("local check", evidence["output"])

    def test_network_and_external_writes_are_rejected(self):
        with tempfile.TemporaryDirectory() as temp:
            outside = Path(temp) / "should-not-exist.txt"
            for setup, body, expected in (
                ("import socket", "socket.socket()", "only permits local in-process tests"),
                ("", f"open({str(outside)!r}, 'w')", "writes must stay inside the draft"),
            ):
                with self.subTest(body=body):
                    code = setup + "\n" + PASSING_TEST.replace("print(\"local check\")", body)
                    result = verify_candidate({"tests/__init__.py": "", TEST_PATH: code}, 15, None)
                    self.assertFalse(result["passed"])
                    self.assertIn(expected, result["output"])
                    self.assertFalse(outside.exists())

    def test_empty_suite_cannot_pass(self):
        result = verify_candidate({"tests/__init__.py": ""}, 15, None)
        self.assertFalse(result["passed"])
        self.assertEqual(result["tests_run"], 0)


class GitWorkflowTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.directory = Path(temp.name)
        self.root = self.directory / "checkout"
        self.root.mkdir()
        git(self.root, "init", "-q")
        materialize(self.root, {"tests/__init__.py": ""})
        git(self.root, "add", "--all")
        git(
            self.root, "-c", "user.name=Factory Test", "-c", "user.email=test@example.invalid",
            "-c", "commit.gpgSign=false", "commit", "-m", "Test scaffold",
        )
        self.head = git(self.root, "rev-parse", "HEAD").decode().strip()

    def add_existing_behavior(self):
        materialize(self.root, {
            "platform_app/__init__.py": "",
            APPLICATION_PATH: "def amount():\n    return 4\n",
            EXISTING_TEST_PATH: EXISTING_TEST,
        })
        git(self.root, "add", "--all")
        git(
            self.root, "-c", "user.name=Factory Test", "-c", "user.email=test@example.invalid",
            "-c", "commit.gpgSign=false", "commit", "-m", "Record initial amount and test",
        )
        return git(self.root, "rev-parse", "HEAD")

    def test_regression_failure_blocks_otherwise_passing_new_tests(self):
        head = self.add_existing_behavior()
        weakness = EXISTING_TEST.replace("amount(), 4", "amount(), 5")
        draft = proposal((APPLICATION_PATH, "def amount():\n    return 5\n"), (TEST_PATH, weakness))
        args = SimpleNamespace(model=None, agent_timeout=15, test_timeout=15, attempts=1)
        report = {"run_id": "old-behavior-regression", "attempts": []}
        with patch("factory.__main__.ask_codex", return_value=AgentResult(draft, 0, None)):
            with self.assertRaisesRegex(ValueError, "committed regression tests failed"):
                process(self.root, "Add a check without changing existing behavior.", report, args, self.directory)
        evidence = report["attempts"][0]["regression"]
        self.assertEqual(evidence["tests_run"], 1)
        self.assertEqual(evidence["failures"], 1)
        self.assertEqual(git(self.root, "rev-parse", "HEAD"), head)
        self.assertEqual(git(self.root, "status", "--porcelain"), b"")

    def test_explicit_replacement_keeps_other_regression_checks(self):
        self.add_existing_behavior()
        materialize(self.root, {TEST_PATH: PASSING_TEST.replace("test_behavior", "test_unrelated")})
        git(self.root, "add", "--all")
        git(
            self.root, "-c", "user.name=Factory Test", "-c", "user.email=test@example.invalid",
            "-c", "commit.gpgSign=false", "commit", "-m", "Add unrelated regression check",
        )
        replacement = EXISTING_TEST.replace("amount(), 4", "amount(), 5")
        draft = proposal((APPLICATION_PATH, "def amount():\n    return 5\n"), (EXISTING_TEST_PATH, replacement))
        args = SimpleNamespace(model=None, agent_timeout=15, test_timeout=15, attempts=1)
        ticket = f"Change the amount to 5.\nSupersedes test file: {EXISTING_TEST_PATH}"
        report = {"run_id": "explicit-replacement", "attempts": []}
        with patch("factory.__main__.ask_codex", return_value=AgentResult(draft, 0, None)):
            process(self.root, ticket, report, args, self.directory)
        evidence = report["attempts"][0]
        self.assertEqual(report["status"], "passed")
        self.assertEqual(evidence["superseded_test_files"], [EXISTING_TEST_PATH])
        self.assertEqual(evidence["regression"]["passed_tests"], ["tests.test_ticket.Ticket.test_unrelated"])
        self.assertEqual(evidence["verification"]["tests_run"], 2)

    def test_second_attempt_promotes_only_the_passing_candidate(self):
        fail = proposal((TEST_PATH, PASSING_TEST.replace("2 + 2, 4", "2 + 2, 5")))
        succeed = proposal((TEST_PATH, PASSING_TEST))
        args = SimpleNamespace(model=None, agent_timeout=15, test_timeout=15, attempts=2)
        report = {"run_id": "repair-regression", "attempts": []}
        with patch("factory.__main__.ask_codex", side_effect=[
            AgentResult(fail, 0, None), AgentResult(succeed, 0, None),
        ]) as agent:
            process(self.root, "A local test ticket", report, args, self.directory)
        self.assertEqual(report["status"], "passed")
        self.assertFalse(report["attempts"][0]["verification"]["passed"])
        self.assertTrue(report["attempts"][1]["verification"]["passed"])
        self.assertEqual(agent.call_args_list[0].args[1], agent.call_args_list[1].args[1])
        self.assertIn("AssertionError", agent.call_args_list[1].args[2])
        self.assertEqual(git(self.root, "rev-parse", "HEAD^").decode().strip(), self.head)
        self.assertEqual((self.root / TEST_PATH).read_text(encoding="utf-8"), PASSING_TEST)

    def test_blocked_ticket_leaves_checkout_ready_for_the_next_ticket(self):
        blocked = {
            **proposal(),
            "status": "blocked",
            "summary": "The product list is missing.",
            "remaining": ["Supply a synthetic product list."],
            "acceptance": [],
        }
        args = SimpleNamespace(model=None, agent_timeout=15, test_timeout=15, attempts=2)
        blocked_report = {"run_id": "blocked-regression", "status": "blocked", "attempts": []}
        passing_report = {"run_id": "after-blocked-regression", "attempts": []}
        ticket_path = "New ticket.txt"
        (self.root / ticket_path).write_text("A local test ticket", encoding="utf-8")
        with patch("factory.__main__.ask_codex", side_effect=[
            AgentResult(blocked, 0, None),
            AgentResult(proposal((TEST_PATH, PASSING_TEST)), 0, None),
        ]):
            process(self.root, "Missing data", blocked_report, args, self.directory, untracked_ticket=ticket_path)
            self.assertEqual(ensure_clean(self.root, untracked_ticket=ticket_path), self.head)
            process(self.root, "A local test ticket", passing_report, args, self.directory, untracked_ticket=ticket_path)
        self.assertEqual(blocked_report["summary"], blocked["summary"])
        self.assertEqual(blocked_report["status"], "blocked")
        self.assertEqual(passing_report["status"], "passed")
        self.assertEqual(git(self.root, "status", "--porcelain", "-z"), b"?? New ticket.txt\0")

    def test_unrelated_untracked_file_still_blocks_a_ticket_run(self):
        (self.root / "ticket.txt").write_text("Ticket", encoding="utf-8")
        (self.root / "scratch.txt").write_text("Unrelated", encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "current changes"):
            ensure_clean(self.root, untracked_ticket="ticket.txt")
        self.assertEqual(ensure_clean(self.root, ignore_untracked=True), self.head)

    def test_transient_codex_failure_can_recover_on_the_next_attempt(self):
        args = SimpleNamespace(model=None, agent_timeout=15, test_timeout=15, attempts=2)
        report = {"run_id": "temporary-provider-failure", "attempts": []}
        with patch("factory.__main__.time.sleep"), patch("factory.__main__.ask_codex", side_effect=[
            AgentResult(None, 0, None, "Temporary connectivity failure", retryable=True),
            AgentResult(proposal((TEST_PATH, PASSING_TEST)), 0, None),
        ]):
            process(self.root, "A local test ticket", report, args, self.directory)
        self.assertEqual(report["status"], "passed")
        self.assertIn("Temporary connectivity failure", report["attempts"][0]["error"])
        self.assertTrue(report["attempts"][1]["verification"]["passed"])

    def test_failed_candidate_leaves_checkout_unchanged(self):
        fail = proposal((TEST_PATH, PASSING_TEST.replace("2 + 2, 4", "2 + 2, 5")))
        args = SimpleNamespace(model=None, agent_timeout=15, test_timeout=15, attempts=1)
        report = {"run_id": "failed-regression", "attempts": []}
        with patch("factory.__main__.ask_codex", return_value=AgentResult(fail, 0, None)):
            with self.assertRaisesRegex(ValueError, "No candidate met the verification gate"):
                process(self.root, "A local test ticket", report, args, self.directory)
        self.assertEqual(git(self.root, "rev-parse", "HEAD").decode().strip(), self.head)
        self.assertEqual(git(self.root, "status", "--porcelain"), b"")
        self.assertFalse((self.root / TEST_PATH).exists())
