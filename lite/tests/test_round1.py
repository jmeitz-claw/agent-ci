"""Round 1 regression tests for Lite: explain."""
import io
import json
import os
import shutil
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout

from agent_ci_lite.cli import main as cli_main


def run_cli(args):
    out, err = io.StringIO(), io.StringIO()
    with redirect_stdout(out), redirect_stderr(err):
        rc = cli_main(list(args))
    return rc, out.getvalue(), err.getvalue()


class ExplainLite(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="agent-ci-lite-r1-")
        self.cwd = os.getcwd()
        rc, _, _ = run_cli(["demo", "--out-dir", os.path.join(self.tmp, "demo")])
        self.assertEqual(rc, 0)
        os.chdir(self.tmp)

    def tearDown(self):
        os.chdir(self.cwd)
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_explain_fail_and_clean(self):
        rc, _, _ = run_cli(["check", "--config", "demo/agent-ci-fail.json", "--quiet", "--out-json", "fail.json"])
        self.assertEqual(rc, 1)
        rc, out, err = run_cli(["explain", "fail.json"])
        self.assertEqual(rc, 1, err)
        self.assertEqual(sorted(json.loads(out)["failed_gates"]), ["ledger", "lock", "replay"])
        rc, _, _ = run_cli(["check", "--config", "demo/agent-ci-clean.json", "--quiet", "--out-json", "clean.json"])
        self.assertEqual(rc, 0)
        rc, out, _ = run_cli(["explain", "clean.json"])
        self.assertEqual(rc, 0)
        self.assertEqual(json.loads(out)["failed_gates"], [])

    def test_explain_bad_inputs(self):
        with open("bad.json", "w") as fh:
            fh.write("{nope")
        for name in ("missing.json", "bad.json"):
            rc, _, err = run_cli(["explain", name])
            self.assertEqual(rc, 2, name)
            self.assertNotIn("Traceback", err)


if __name__ == "__main__":
    unittest.main()
