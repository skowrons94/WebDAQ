"""
Run the server tests, the same way on Linux, macOS and Windows.

    python tests/run_tests.py            all tests
    python tests/run_tests.py stats      only modules whose name matches *stats*

Runs in TEST_FLAG mode (simulated boards and picoammeter) from a scratch
working directory with one simulated board, so a real set-up's conf/ and data/
are never touched. The accounts and the run database are scratch ones too
(tests/__init__.py).
"""
import json
import os
import shutil
import sys
import tempfile
import unittest

SERVER_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

# One simulated board, so the register and tuning routes have something to
# work on; its register file is rebuilt by the server at startup.
SETTINGS = {
    "running": False, "start_time": None, "run": 0, "save": False,
    "limit_size": False, "file_size_limit": 0,
    "boards": [{"id": 0, "dpp": "DPP-PSD", "link_type": "USB", "link_num": 0,
                "vme": "0", "name": "V1730", "chan": 16}],
}


def _annotate(result) -> None:
    """
    On GitHub Actions, say each failure where the run's summary shows it, so
    what failed can be read without opening the log. GitHub keeps ten
    annotations of each kind per step, so the kinds are used in turn.
    """
    if not os.environ.get("GITHUB_ACTIONS"):
        return
    problems = [("failed", t, text) for t, text in result.failures] + \
               [("error", t, text) for t, text in result.errors]
    kinds = ["error"] * 10 + ["warning"] * 10 + ["notice"] * 10
    for (what, test, text), kind in zip(problems, kinds):
        lines = [line for line in text.strip().splitlines() if line.strip()]
        # The end of the traceback: where it happened in our code, and why.
        message = "\n".join(lines[-8:])[:1500]
        encoded = message.replace("%", "%25").replace("\r", "%0D").replace("\n", "%0A")
        title = f"{what}: {test.id()}".replace(",", " ").replace("::", ":")[:200]
        print(f"::{kind} title={title}::{encoded}", flush=True)
    if len(problems) > len(kinds):
        print(f"::notice title=more failures::{len(problems) - len(kinds)} more, see the log", flush=True)


def main(argv) -> int:
    # A console that is not UTF-8 (Windows) must not stop the report of a
    # failure whose text it cannot show.
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(errors="backslashreplace")
        except (AttributeError, ValueError):
            pass

    pattern = f"test_*{argv[0]}*.py" if argv else "test_*.py"

    workdir = tempfile.mkdtemp(prefix="webdaq-tests.")
    try:
        for sub in ("conf", "calib", "data"):
            os.makedirs(os.path.join(workdir, sub))
        with open(os.path.join(workdir, "conf", "settings.json"), "w") as f:
            json.dump(SETTINGS, f, indent=4)

        os.environ["TEST_FLAG"] = "True"
        # The suite deliberately exercises failure paths: their warnings are
        # expected output, not results.
        os.environ.setdefault("PYTHONWARNINGS", "ignore")
        # Subprocesses the tests start (scripts/ensure_db.py, scripts/users.py)
        # find the server the same way this process does.
        os.environ["PYTHONPATH"] = os.pathsep.join(
            [SERVER_DIR] + [p for p in os.environ.get("PYTHONPATH", "").split(os.pathsep) if p])
        sys.path.insert(0, SERVER_DIR)
        os.chdir(workdir)

        print(f"Running the WebDAQ server tests (TEST_FLAG=True, workdir {workdir})\n", flush=True)
        suite = unittest.defaultTestLoader.discover(
            os.path.join(SERVER_DIR, "tests"), pattern=pattern, top_level_dir=SERVER_DIR)
        result = unittest.TextTestRunner(verbosity=2).run(suite)
        _annotate(result)
        print("\nAll tests passed." if result.wasSuccessful() else "\nTests FAILED.")
        return 0 if result.wasSuccessful() else 1
    finally:
        os.chdir(SERVER_DIR)
        shutil.rmtree(workdir, ignore_errors=True)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
