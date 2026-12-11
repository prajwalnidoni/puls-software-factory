"""Snapshot, validate and commit platform changes through Git."""

import os
import re
import subprocess
import tempfile
from pathlib import Path, PureWindowsPath


ROOTS = ("platform_app", "tests")
EXTENSIONS = {".py", ".json", ".csv", ".txt", ".md", ".sql", ".html", ".css", ".js"}
FILE_LIMIT = 30_000
SNAPSHOT_LIMIT = 150_000
MAX_CHANGES = 30
SEGMENT = re.compile(r"[a-z0-9][a-z0-9_-]*", re.ASCII | re.IGNORECASE)
FILE = re.compile(r"(?:__init__|[a-z0-9][a-z0-9_-]*)\.[a-z]+", re.ASCII | re.IGNORECASE)


def git(directory, *args, data=None):
    try:
        result = subprocess.run(
            [
                "git", "-c", "core.autocrlf=false", "-c", f"core.hooksPath={os.devnull}",
                "-C", str(directory), *args,
            ],
            input=data, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=45,
        )
    except (OSError, subprocess.TimeoutExpired) as error:
        raise ValueError(f"Could not run git {args[0]}: {error}") from error
    if result.returncode:
        detail = result.stderr.decode("utf-8", errors="replace").strip()
        raise ValueError(f"git {args[0]} failed: {detail or 'see Git setup and repository permissions'}")
    return result.stdout


def project_root():
    root = Path(os.fsdecode(git(Path.cwd(), "rev-parse", "--show-toplevel").strip()))
    if not (root / "factory" / "agent.md").is_file():
        raise ValueError("Run this command from the factory repository.")
    return root


def validate_path(path):
    if not isinstance(path, str) or len(path) > 180:
        raise ValueError("Changes must use a valid platform-relative path.")
    parts = path.split("/")
    if (
        len(parts) < 2 or parts[0] not in ROOTS
        or not all(SEGMENT.fullmatch(part) for part in parts[1:-1])
        or not FILE.fullmatch(parts[-1]) or Path(parts[-1]).suffix not in EXTENSIONS
        or any(PureWindowsPath(part).is_reserved() for part in parts)
    ):
        raise ValueError(f"Path is outside the supported source and test layout: {path!r}")


def ensure_clean(root, *, untracked_ticket=None, ignore_untracked=False):
    untracked_mode = "no" if ignore_untracked else "all"
    status = git(root, "status", "--porcelain=v1", "-z", f"--untracked-files={untracked_mode}")
    allowed = b"?? " + untracked_ticket.encode("utf-8") if untracked_ticket else None
    if any(entry and entry != allowed for entry in status.split(b"\0")):
        raise ValueError("Commit or separately set aside current changes before running a ticket.")
    return git(root, "rev-parse", "HEAD").decode().strip()


def snapshot(root):
    tracked = git(root, "ls-files", "-z", "--", *ROOTS)
    contents = {}
    for raw in tracked.rstrip(b"\0").split(b"\0") if tracked else ():
        path = raw.decode("utf-8")
        validate_path(path)
        source = root / path
        for part in (source, *source.parents):
            if part == root:
                break
            if part.is_symlink() or part.is_junction():
                raise ValueError(f"Linked platform files or directories are unsupported: {path}")
        if not source.is_file() or source.stat().st_size > FILE_LIMIT:
            raise ValueError(f"Unsupported tracked platform file: {path}")
        contents[path] = source.read_bytes().decode("utf-8")
    check_size(contents)
    return contents


def check_size(contents):
    sizes = [len(content.encode("utf-8")) for content in contents.values()]
    if any(size > FILE_LIMIT for size in sizes) or sum(sizes) > SNAPSHOT_LIMIT:
        raise ValueError("Platform snapshot exceeds the size limit. Reduce the scope or split the platform.")
    if len({path.casefold() for path in contents}) != len(contents):
        raise ValueError("The proposal has filenames that collide on case-insensitive systems.")


def is_test_module(path):
    return path.startswith("tests/") and Path(path).name.startswith("test_") and path.endswith(".py")


def test_supersessions(ticket, base):
    declared = set()
    for line in ticket.splitlines():
        label, separator, path = line.partition(":")
        if separator and label.strip().casefold() == "supersedes test file":
            path = path.strip()
            if path not in base or not is_test_module(path):
                raise ValueError(f"Supersedes test file must name an existing test module: {path!r}")
            declared.add(path)
    return declared


def candidate_from(base, proposal, *, superseded_tests=frozenset()):
    status = proposal.get("status")
    if status not in ("implemented", "already_satisfied", "blocked"):
        raise ValueError("Agent did not provide a recognized result status.")
    if not isinstance(proposal.get("summary"), str) or not proposal["summary"].strip():
        raise ValueError("Agent did not explain its result.")
    changes = proposal.get("changes")
    if not isinstance(changes, list) or len(changes) > MAX_CHANGES:
        raise ValueError(f"Proposal must contain at most {MAX_CHANGES} changes.")
    if status != "implemented" and changes:
        raise ValueError("A blocked or already satisfied ticket cannot change files.")

    candidate = base.copy()
    seen = set()
    for change in changes:
        if not isinstance(change, dict) or set(change) != {"path", "content"}:
            raise ValueError("Each change needs a path and the complete file content or null.")
        path, content = change["path"], change["content"]
        validate_path(path)
        if path.casefold() in seen:
            raise ValueError(f"Repeated proposal path: {path}")
        seen.add(path.casefold())
        if content is None:
            if path not in candidate:
                raise ValueError(f"Cannot remove a missing file: {path}")
            del candidate[path]
        elif isinstance(content, str) and "\0" not in content:
            candidate[path] = content.replace("\r\n", "\n").replace("\r", "\n")
        else:
            raise ValueError(f"Expected plain-text content for {path}.")
    check_size(candidate)

    touched = sorted(path for path in base.keys() | candidate.keys() if base.get(path) != candidate.get(path))
    protected = [
        path for path in touched if path.startswith("tests/") and path in base and path not in superseded_tests
    ]
    if protected:
        paths = ", ".join(protected)
        raise ValueError(f"Previously committed test files are protected: {paths}. Add tests in a new file.")
    if status == "implemented" and not any(is_test_module(path) and path in candidate for path in touched):
        raise ValueError("An implementation must add or replace at least one executable ticket test.")
    return candidate, touched


def materialize(directory, contents):
    for path, content in contents.items():
        target = directory / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(content.encode("utf-8"))


def promote(root, base_head, base, candidate, touched, run_id, *, untracked_ticket=None):
    with tempfile.TemporaryDirectory(prefix="patch-") as directory:
        directory = Path(directory)
        git(directory, "init", "-q")
        materialize(directory, base)
        git(directory, "add", "--all")
        baseline = git(directory, "write-tree").decode().strip()
        for path in set(base) - set(candidate):
            (directory / path).unlink()
        materialize(directory, {path: candidate[path] for path in touched if path in candidate})
        git(directory, "add", "--all")
        patch = git(directory, "diff", "--cached", "--binary", "--no-renames", baseline, "--")
        if not patch:
            raise ValueError("Git found no changes in the implementation.")
        if ensure_clean(root, untracked_ticket=untracked_ticket) != base_head:
            raise ValueError("Repository HEAD changed during the run. Retry against the new baseline.")
        git(root, "apply", "--index", "--whitespace=nowarn", "-", data=patch)
        try:
            git(
                root, "-c", "user.name=Software Factory",
                "-c", "user.email=factory@example.invalid",
                "-c", "commit.gpgSign=false", "commit", "-m", f"Process ticket {run_id}",
            )
        except ValueError:
            git(root, "apply", "--index", "--reverse", "--whitespace=nowarn", "-", data=patch)
            raise
    return git(root, "rev-parse", "HEAD").decode().strip()
