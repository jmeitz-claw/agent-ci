"""Regression tests for the 2026-12-29 robustness review (Lite edition)."""
import io
import json
import os
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout

from agent_ci_lite.cli import main as cli_main
from agent_ci_lite.runner import EXIT_ERROR, EXIT_FAIL, EXIT_PASS

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def run_cli(args):
    out, err = io.StringIO(), io.StringIO()
    with redirect_stdout(out), redirect_stderr(err):
        rc = cli_main(list(args))
    return rc, out.getvalue(), err.getvalue()


def run_module(args, cwd=None):
    env = dict(os.environ, PYTHONPATH=ROOT, PYTHONWARNINGS="error")
    p = subprocess.run([sys.executable, "-m", "agent_ci_lite.cli"] + list(args), cwd=cwd, env=env,
                       stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=60)
    return p.returncode, p.stdout.decode("utf-8", "replace"), p.stderr.decode("utf-8", "replace")


class ReviewFixes(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="agent-ci-lite-review-")
        rc, _, _ = run_cli(["demo", "--out-dir", self.tmp])
        self.assertEqual(rc, 0)

    def tearDown(self):
        for root, dirs, files in os.walk(self.tmp):
            for d in dirs:
                try:
                    os.chmod(os.path.join(root, d), 0o755)
                except OSError:
                    pass
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_exit_code_constants_are_pinned(self):
        self.assertEqual((EXIT_PASS, EXIT_FAIL, EXIT_ERROR), (0, 1, 2))

    def test_process_exit_codes_pass_fail_error(self):
        rc, _, _ = run_module(["check", "--config", "agent-ci-clean.json", "--quiet"], cwd=self.tmp)
        self.assertEqual(rc, 0)
        rc, _, _ = run_module(["check", "--config", "agent-ci-fail.json", "--quiet"], cwd=self.tmp)
        self.assertEqual(rc, 1)
        rc, _, err = run_module(["check", "--config", "missing.json", "--quiet"], cwd=self.tmp)
        self.assertEqual(rc, 2)
        self.assertNotIn("Traceback", err)

    def test_utf8_bom_config_is_accepted(self):
        src = os.path.join(self.tmp, "agent-ci-clean.json")
        dst = os.path.join(self.tmp, "bom.json")
        with open(dst, "wb") as fh:
            with open(src, "rb") as src_fh:
                fh.write(b"\xef\xbb\xbf" + src_fh.read())
        rc, _, err = run_module(["check", "--config", "bom.json", "--quiet"], cwd=self.tmp)
        self.assertEqual(rc, 0, err)

    def _assert_clean_error(self, args, cwd=None):
        rc, _, err = run_module(args, cwd=cwd or self.tmp)
        self.assertNotEqual(rc, 0, err)
        self.assertNotIn("Traceback", err)
        self.assertIn("agent-ci", err)

    def test_out_json_is_directory(self):
        self._assert_clean_error(["check", "--config", "agent-ci-clean.json", "--quiet", "--out-json", "fixtures"])

    def test_out_json_parent_is_file(self):
        self._assert_clean_error(["check", "--config", "agent-ci-clean.json", "--quiet",
                                  "--out-json", "agent-ci-clean.json/x.json"])

    def test_demo_out_dir_is_file(self):
        self._assert_clean_error(["demo", "--out-dir", "agent-ci-clean.json"])

    @unittest.skipIf(os.geteuid() == 0, "root ignores directory permissions")
    def test_read_only_dir_outputs_init_demo(self):
        ro = os.path.join(self.tmp, "ro")
        shutil.copytree(self.tmp, ro, ignore=shutil.ignore_patterns("ro"))
        os.chmod(ro, 0o555)
        try:
            self._assert_clean_error(["check", "--config", "agent-ci-clean.json", "--quiet", "--out-json", "r.json"], cwd=ro)
            self._assert_clean_error(["demo", "--out-dir", os.path.join(ro, "sub")], cwd=ro)
            rc, _, err = run_module(["init", "--force"], cwd=ro)
            self.assertNotEqual(rc, 0, err)
            self.assertNotIn("Traceback", err)
        finally:
            os.chmod(ro, 0o755)

    def test_outputs_keep_normal_permissions_and_no_temp_leftovers(self):
        rc, _, _ = run_module(["check", "--config", "agent-ci-clean.json", "--quiet", "--out-json", "rep.json"], cwd=self.tmp)
        self.assertEqual(rc, 0)
        cur = os.umask(0)
        os.umask(cur)
        mode = stat.S_IMODE(os.stat(os.path.join(self.tmp, "rep.json")).st_mode)
        self.assertEqual(mode, 0o666 & ~cur)
        self.assertFalse([f for f in os.listdir(self.tmp) if f.endswith(".tmp")])
        with open(os.path.join(self.tmp, "rep.json"), encoding="utf-8") as fh:
            json.load(fh)

    def test_lite_has_no_paid_only_modules(self):
        pkg = os.path.join(ROOT, "agent_ci_lite")
        names = set()
        for _, _, files in os.walk(pkg):
            names.update(files)
        for paid in ("sarif.py", "pr_comment.py", "mcp_server.py", "cli_paid.py"):
            self.assertNotIn(paid, names)


if __name__ == "__main__":
    unittest.main()
