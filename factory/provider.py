"""Codex CLI adapter. Agent messages are proposals and never shell commands."""

import json
import os
import shutil
import subprocess
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path


def object_schema(**properties):
    return {
        "type": "object",
        "properties": properties,
        "required": list(properties),
        "additionalProperties": False,
    }


STRING = {"type": "string"}
STRINGS = {"type": "array", "items": STRING}
SCHEMA = object_schema(
    status={"type": "string", "enum": ["implemented", "already_satisfied", "blocked"]},
    summary=STRING,
    assumptions=STRINGS,
    remaining=STRINGS,
    acceptance={
        "type": "array",
        "items": object_schema(criterion=STRING, tests=STRINGS),
    },
    changes={
        "type": "array",
        "items": object_schema(path=STRING, content={"type": ["string", "null"]}),
    },
)
INSTRUCTIONS = Path(__file__).with_name("agent.md")
TOKEN_FIELDS = (
    "input_tokens",
    "cached_input_tokens",
    "cache_write_input_tokens",
    "output_tokens",
    "reasoning_output_tokens",
)


@dataclass
class AgentResult:
    proposal: dict | None
    elapsed_seconds: float
    usage: dict | None
    error: str | None = None
    retryable: bool = False


def child_environment(*additional):
    names = {
        "PATH", "PATHEXT", "SYSTEMROOT", "WINDIR", "COMSPEC",
        "LANG", "LC_ALL", "TERM",
        *additional,
    }
    return {name: value for name, value in os.environ.items() if name.upper() in names}


def find_executable(name):
    executable = shutil.which(name)
    if not executable:
        raise ValueError(f"{name} was not found on PATH. Install Codex CLI and sign in with codex login.")
    if os.name == "nt" and Path(executable).suffix.lower() in {".cmd", ".bat"}:
        # The official npm wrapper delegates to Node and the Codex JS entry point.
        entry_point = Path(executable).parent / "node_modules/@openai/codex/bin/codex.js"
        node = shutil.which("node")
        if node and entry_point.is_file():
            return [node, str(entry_point)]
        raise ValueError("Use the official Codex npm installation or put the native executable on PATH.")
    return [executable]


def stream_usage(output):
    usage = None
    for line in output.splitlines():
        try:
            event = json.loads(line)
        except (ValueError, UnicodeError):
            continue
        if not isinstance(event, dict) or event.get("type") != "turn.completed":
            continue
        fields = event.get("usage", {})
        if not isinstance(fields, dict):
            continue
        counts = {
            name: fields[name]
            for name in TOKEN_FIELDS
            if type(fields.get(name)) is int and fields[name] >= 0
        }
        if counts:
            usage = usage or {}
            for name, count in counts.items():
                usage[name] = usage.get(name, 0) + count
    return usage


def ask_codex(ticket, snapshot, feedback, *, model, timeout, directory):
    started = time.monotonic()
    try:
        command = find_executable("codex")
    except ValueError as error:
        return AgentResult(None, 0, None, str(error))
    data = {"ticket": ticket, "files": snapshot, "verification_feedback": feedback}
    prompt = INSTRUCTIONS.read_text(encoding="utf-8") + "\nInput JSON\n" + json.dumps(data)
    env = child_environment(
        "HOME", "USERPROFILE", "HOMEDRIVE", "HOMEPATH", "APPDATA", "LOCALAPPDATA",
        "XDG_CONFIG_HOME", "XDG_DATA_HOME", "TMP", "TEMP", "TMPDIR",
        "CODEX_HOME", "CODEX_API_KEY", "OPENAI_API_KEY",
    )
    with tempfile.TemporaryDirectory(prefix="agent-", dir=directory) as agent_directory:
        agent_directory = Path(agent_directory)
        schema = agent_directory / "schema.json"
        answer = agent_directory / "proposal.json"
        schema.write_text(json.dumps(SCHEMA), encoding="utf-8")
        command += [
            "-a", "never", "exec", "--ignore-user-config", "--ephemeral",
            "--skip-git-repo-check", "--sandbox", "read-only", "--json",
            "--output-schema", str(schema), "--output-last-message", str(answer),
        ]
        if model:
            command += ["--model", model]
        try:
            result = subprocess.run(
                [*command, "-"], input=prompt.encode(), cwd=agent_directory,
                stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=timeout, env=env,
            )
        except subprocess.TimeoutExpired as error:
            return AgentResult(
                None, time.monotonic() - started, stream_usage(error.stdout or b""),
                f"Codex exceeded the {timeout}-second time limit.", retryable=True,
            )
        except OSError as error:
            return AgentResult(None, time.monotonic() - started, None, f"Cannot start Codex: {error.strerror}")

        usage = stream_usage(result.stdout)
        elapsed = time.monotonic() - started
        if result.returncode:
            diagnostic = (result.stderr + result.stdout).lower()
            transient = (
                b"timed out", b"connection reset", b"stream disconnected",
                b"service unavailable", b"502 bad gateway", b"503 service unavailable",
            )
            return AgentResult(
                None, elapsed, usage,
                f"Codex exited with code {result.returncode}. Check codex login status, model access, and connectivity.",
                retryable=any(marker in diagnostic for marker in transient),
            )
        try:
            proposal = json.loads(answer.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return AgentResult(
                None, elapsed, usage, "Codex did not return a readable structured proposal.", retryable=True,
            )
        if not isinstance(proposal, dict):
            return AgentResult(None, elapsed, usage, "Codex returned an invalid proposal.", retryable=True)
        return AgentResult(proposal, elapsed, usage)
