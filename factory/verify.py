"""Fixed unittest runner used in a fresh process for each candidate."""

import io
import json
import os
import sys
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path


class RecordedResult(unittest.TextTestResult):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.passed = []

    def addSuccess(self, test):
        super().addSuccess(test)
        self.passed.append(test.id())


def restrict_side_effects(root):
    process_and_network = ("socket.", "subprocess.", "ctypes.", "os.exec", "os.spawn", "os.posix_spawn")
    external_code = {"os.system", "os.startfile", "os.startfile/2", "os.fork", "sqlite3.load_extension"}
    single_path_write = {"os.mkdir", "os.remove", "os.rmdir", "os.chmod", "os.utime", "os.truncate"}
    write_flags = os.O_WRONLY | os.O_RDWR | os.O_CREAT | os.O_TRUNC | os.O_APPEND

    def limit_write(value):
        if not isinstance(value, int) and not Path(os.fsdecode(value)).resolve().is_relative_to(root):
            raise PermissionError("Verification writes must stay inside the draft directory.")

    def audit(event, args):
        if event.startswith(process_and_network) or event in external_code:
            raise PermissionError(f"Verification only permits local in-process tests ({event}).")
        if event == "open" and args[2] & write_flags:
            limit_write(args[0])
        if event in single_path_write:
            limit_write(args[0])
        if event == "os.rename":
            limit_write(args[0])
            limit_write(args[1])
        if event in {"os.symlink", "os.link"}:
            raise PermissionError("Verification does not create filesystem links.")
        if event == "sqlite3.connect" and args[0] != ":memory:":
            if os.fsdecode(args[0]).startswith("file:"):
                raise PermissionError("Use a draft-local SQLite path without a URI.")
            limit_write(args[0])

    return audit


def main():
    root = Path(sys.argv[1]).resolve()
    sys.path.insert(0, str(root))
    sys.addaudithook(restrict_side_effects(root))
    log = io.StringIO()
    with redirect_stdout(log), redirect_stderr(log):
        if (root / "tests").is_dir():
            suite = unittest.defaultTestLoader.discover(str(root / "tests"), top_level_dir=str(root))
        else:
            suite = unittest.TestSuite()
        result = unittest.TextTestRunner(stream=log, verbosity=2, resultclass=RecordedResult).run(suite)
    passed = bool(result.passed) and result.wasSuccessful() and not result.skipped
    print(json.dumps({
        "passed": passed,
        "tests_run": result.testsRun,
        "passed_tests": result.passed,
        "failures": len(result.failures),
        "errors": len(result.errors),
        "skipped": len(result.skipped),
        "output": log.getvalue()[-12_000:].replace(str(root), "."),
    }))
    return int(not passed)


if __name__ == "__main__":
    raise SystemExit(main())
