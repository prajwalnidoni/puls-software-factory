"""Command line interface and ticket run lifecycle."""

import argparse
import hashlib
import json
import os
import re
import sys
import tempfile
import time
import uuid
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from subprocess import PIPE, TimeoutExpired, run

from .provider import TOKEN_FIELDS, ask_codex, child_environment
from .workspace import (
    candidate_from, ensure_clean, is_test_module, materialize, project_root, promote, snapshot, test_supersessions,
)


VERIFY_SCRIPT = Path(__file__).with_name("verify.py")
MAX_TICKET_BYTES = 24_000


@contextmanager
def exclusive_run(state):
    state.mkdir(exist_ok=True)
    with (state / "run.lock").open("a+b") as lock:
        try:
            if os.name == "nt":
                import msvcrt

                msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl

                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as error:
            raise ValueError("Another ticket is running in this repository.") from error
        yield


def verify_candidate(files, timeout, directory):
    started = time.monotonic()
    with tempfile.TemporaryDirectory(prefix="verify-", dir=directory) as draft:
        draft = Path(draft)
        materialize(draft, files)
        temp = draft / "temp"
        temp.mkdir()
        env = child_environment()
        env.update(TEMP=str(temp), TMP=str(temp), TMPDIR=str(temp), HOME=str(temp), USERPROFILE=str(temp))
        try:
            result = run(
                [sys.executable, "-I", "-B", str(VERIFY_SCRIPT), str(draft)],
                cwd=draft, env=env, stdout=PIPE, stderr=PIPE, timeout=timeout,
            )
            evidence = json.loads(result.stdout.decode("utf-8"))
            evidence["exit_code"] = result.returncode
            evidence["passed"] = evidence["passed"] is True and result.returncode == 0
        except TimeoutExpired:
            evidence = {"passed": False, "output": f"Tests timed out after {timeout} seconds."}
        except (ValueError, TypeError, KeyError):
            detail = result.stderr.decode("utf-8", errors="replace").replace(str(draft), ".").strip()
            evidence = {"passed": False, "output": detail[-4000:] or "Verifier did not return results."}
        except OSError as error:
            evidence = {"passed": False, "output": f"Verifier could not start: {error.strerror}"}
    evidence["elapsed_seconds"] = round(time.monotonic() - started, 3)
    return evidence


def verify_regression(base, candidate, replaced, timeout, directory):
    original = {path: content for path, content in base.items() if path.startswith("tests/") and path not in replaced}
    if not any(is_test_module(path) for path in original):
        return None
    original.update({path: content for path, content in candidate.items() if path.startswith("platform_app/")})
    return verify_candidate(original, timeout, directory)


def check_acceptance(proposal, evidence, touched=()):
    checks = proposal.get("acceptance")
    if not isinstance(checks, list) or not checks:
        raise ValueError("No ticket acceptance criteria were mapped to tests.")
    matched = []
    for check in checks:
        criterion = check.get("criterion") if isinstance(check, dict) else None
        if not isinstance(criterion, str) or not criterion.strip():
            raise ValueError("Each acceptance criterion needs a description.")
        tests = check.get("tests", [check.get("test")])
        if not isinstance(tests, list) or not tests or any(
            not isinstance(test, str) or not test.strip() for test in tests
        ):
            raise ValueError("Each acceptance criterion needs an array of test names, one per entry.")
        for test in tests:
            test = test.strip()
            names = [name for name in evidence["passed_tests"] if name == test or name.endswith("." + test)]
            if not names:
                raise ValueError(f"Acceptance test did not pass or could not be found: {test}")
            if len(names) > 1:
                raise ValueError(f"Acceptance test name is ambiguous. Use its full test ID: {test}")
            matched.extend(names)
    if touched:
        updated_modules = tuple(
            path.removesuffix(".py").replace("/", ".") + "."
            for path in touched if is_test_module(path)
        )
        if not any(name.startswith(updated_modules) for name in matched):
            raise ValueError("Map at least one acceptance criterion to a passing test in a changed test file.")


def report_proposal(report, proposal):
    report["agent_summary"] = proposal["summary"]
    for field in ("assumptions", "remaining"):
        values = proposal.get(field)
        if not isinstance(values, list) or not all(isinstance(value, str) for value in values):
            raise ValueError(f"Agent must return a list of strings for {field}.")
        report[field] = values
    report["acceptance"] = proposal.get("acceptance", [])


def process(root, ticket, report, args, directory, *, untracked_ticket=None):
    head = ensure_clean(root, untracked_ticket=untracked_ticket)
    report["base_commit"] = head
    base = snapshot(root)
    superseded = test_supersessions(ticket, base)
    feedback = None
    for number in range(1, args.attempts + 1):
        print(f"Codex attempt {number}/{args.attempts}", flush=True)
        agent = ask_codex(ticket, base, feedback, model=args.model, timeout=args.agent_timeout, directory=directory)
        attempt = {
            "number": number, "agent_seconds": round(agent.elapsed_seconds, 3), "usage": agent.usage,
        }
        report["attempts"].append(attempt)
        if agent.error:
            attempt["error"] = agent.error
            if agent.retryable and number < args.attempts:
                print(f"Retrying Codex. {agent.error}", flush=True)
                time.sleep(1)
                continue
            raise ValueError(agent.error)

        proposal = agent.proposal
        try:
            candidate, touched = candidate_from(base, proposal, superseded_tests=superseded)
            if untracked_ticket and any(path.casefold() == untracked_ticket.casefold() for path in touched):
                raise ValueError("The proposal would overwrite the ticket file. Keep it outside platform_app and tests.")
            report_proposal(report, proposal)
            status = proposal["status"]
            if status == "blocked":
                if not report["remaining"]:
                    raise ValueError("A blocked result must explain what is needed to proceed.")
                report["summary"] = proposal["summary"]
                return

            regression = None
            if touched:
                replaced = superseded.intersection(touched)
                if replaced:
                    attempt["superseded_test_files"] = sorted(replaced)
                regression = verify_regression(base, candidate, replaced, args.test_timeout, directory)
                if regression is not None:
                    attempt["regression"] = regression
                    if not regression["passed"]:
                        raise ValueError("Previously committed regression tests failed:\n" + regression["output"])

            evidence = verify_candidate(candidate, args.test_timeout, directory)
            attempt["verification"] = evidence
            if not evidence["passed"]:
                raise ValueError("Independent verification failed:\n" + evidence["output"])
            if regression is not None:
                missing = set(regression["passed_tests"]) - set(evidence["passed_tests"])
                if missing:
                    raise ValueError("Committed tests did not run in the proposed suite: " + ", ".join(sorted(missing)))
            check_acceptance(proposal, evidence, touched)
        except ValueError as error:
            feedback = str(error)
            attempt["error"] = feedback
            continue

        if touched:
            report["commit"] = promote(
                root, head, base, candidate, touched, report["run_id"], untracked_ticket=untracked_ticket,
            )
        report["changed_files"] = touched
        report["status"] = "passed" if touched else "already_satisfied"
        tests_run = evidence["tests_run"]
        if touched:
            report["summary"] = f"{tests_run} tests passed. Committed {len(touched)} changed files."
        else:
            report["summary"] = f"{tests_run} tests passed. The existing files satisfy the mapped criteria."
        return

    raise ValueError(f"No candidate met the verification gate after {args.attempts} attempts. {feedback}")


def read_ticket(path):
    if path == "-":
        contents = sys.stdin.buffer.read(MAX_TICKET_BYTES + 1)
    else:
        with open(path, "rb") as ticket:
            contents = ticket.read(MAX_TICKET_BYTES + 1)
    if len(contents) > MAX_TICKET_BYTES:
        raise ValueError(f"Ticket exceeds the {MAX_TICKET_BYTES}-byte limit. Split it into smaller tickets.")
    ticket = contents.decode("utf-8-sig").strip()
    if not ticket:
        raise ValueError("Provide a non-empty plain-text ticket.")
    return ticket


def sum_usage(attempts):
    totals = {}
    for attempt in attempts:
        usage = attempt.get("usage") or {}
        for name in TOKEN_FIELDS:
            if name in usage:
                totals[name] = totals.get(name, 0) + usage[name]
    return totals or None


def run_ticket(root, args):
    started = time.monotonic()
    now = datetime.now(timezone.utc)
    path_label = Path(args.ticket).name if args.ticket != "-" else "stdin"
    slug = re.sub(r"[^a-z0-9]+", "-", Path(path_label).stem.lower()).strip("-")[:40] or "ticket"
    run_id = f"{now:%Y%m%dT%H%M%SZ}-{slug}-{uuid.uuid4().hex[:6]}"
    state = root / ".factory"
    report = {
        "schema_version": 1,
        "run_id": run_id,
        "ticket": path_label,
        "started_at_utc": now.isoformat(),
        "provider": "codex-cli",
        "model_requested": args.model,
        "status": "blocked",
        "summary": "",
        "agent_summary": None,
        "assumptions": [],
        "remaining": [],
        "acceptance": [],
        "base_commit": None,
        "commit": None,
        "changed_files": [],
        "attempts": [],
    }
    with exclusive_run(state):
        try:
            ticket = read_ticket(args.ticket)
            report["ticket_sha256"] = hashlib.sha256(ticket.encode()).hexdigest()
            untracked_ticket = None
            if args.ticket != "-":
                ticket_path = Path(args.ticket).resolve()
                if ticket_path.is_relative_to(root):
                    untracked_ticket = ticket_path.relative_to(root).as_posix()
            with tempfile.TemporaryDirectory(prefix="factory-") as directory:
                process(root, ticket, report, args, directory, untracked_ticket=untracked_ticket)
        except (OSError, ValueError) as error:
            report["summary"] = str(error)
            report["remaining"].append("Resolve the reported blocker before retrying this ticket.")

        report["elapsed_seconds"] = round(time.monotonic() - started, 3)
        report["usage"] = sum_usage(report["attempts"])
        report["usage_complete"] = bool(report["attempts"]) and all(
            attempt.get("usage") is not None and "input_tokens" in attempt["usage"]
            and "output_tokens" in attempt["usage"] for attempt in report["attempts"]
        )
        runs = state / "runs"
        runs.mkdir(exist_ok=True)
        destination = runs / f"{run_id}.json"
        pending = destination.with_suffix(".tmp")
        pending.write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        pending.replace(destination)
    print(f"{report['status'].upper()} {report['summary']}")
    print(f"Report {destination.relative_to(root)}")
    if report["commit"]:
        print(f"Commit {report['commit']}")
    return 0 if report["status"] in {"passed", "already_satisfied"} else 2


def bounded(low, high):
    def convert(raw):
        value = int(raw)
        if not low <= value <= high:
            raise argparse.ArgumentTypeError(f"expected an integer from {low} to {high}")
        return value

    return convert


def main():
    parser = argparse.ArgumentParser(description="Turn a plain-text ticket into a tested local change.")
    commands = parser.add_subparsers(dest="command", required=True)
    run_parser = commands.add_parser("run", help="process one ticket against the current commit")
    run_parser.add_argument("ticket", help="UTF-8 plain-text file, or - for stdin")
    run_parser.add_argument("--model", help="Codex model to request; by default use the CLI's default")
    run_parser.add_argument("--attempts", type=bounded(1, 4), default=3)
    run_parser.add_argument("--agent-timeout", type=bounded(5, 1800), default=300)
    run_parser.add_argument("--test-timeout", type=bounded(1, 600), default=45)
    verify_parser = commands.add_parser("verify", help="re-run committed platform tests without Codex")
    verify_parser.add_argument("--test-timeout", type=bounded(1, 600), default=45)
    args = parser.parse_args()
    try:
        root = project_root()
        if args.command == "run":
            return run_ticket(root, args)
        ensure_clean(root, ignore_untracked=True)
        evidence = verify_candidate(snapshot(root), args.test_timeout, None)
        print(evidence["output"].rstrip())
        return 0 if evidence["passed"] else 1
    except (OSError, ValueError) as error:
        print(f"Factory could not start: {error}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
