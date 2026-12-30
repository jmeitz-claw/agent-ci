"""Round 2 regression tests for Lite: filesystem faults during writes, output-write
errors, and compatibility of 2.0.0-era demo configs and lockfiles.
Lite has no engine subcommands, history files or MCP servers, so the paid tests for
those are replaced by Lite equivalents (atomic writes in cli, demo and mcplock)."""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
FIX = os.path.join(HERE, "golden", "fixtures")
sys.path.insert(0, ROOT)


def run_cli(args, cwd, env=None):
    e = dict(os.environ, PYTHONPATH=ROOT, PYTHONDONTWRITEBYTECODE="1")
    if env:
        e.update(env)
    return subprocess.run([sys.executable, "-m", "agent_ci_lite.cli"] + args, cwd=cwd,
                          stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=e, timeout=120)


class FaultWrites(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp(prefix="acil-r2-fault-")
        shutil.copytree(FIX, os.path.join(self.d, "demo"))
        self.w = os.path.join(self.d, "demo")
        os.makedirs(os.path.join(self.w, "out"))

    def tearDown(self):
        shutil.rmtree(self.d, ignore_errors=True)

    def _keeps_previous(self, call, target):
        path = os.path.join(self.w, target)
        with open(path, "w") as fh:
            fh.write("PREVIOUS\n")
        with mock.patch("os.replace", side_effect=OSError(28, "No space left on device")):
            with self.assertRaises(OSError):
                call(path)
        with open(path) as fh:
            self.assertEqual(fh.read(), "PREVIOUS\n")
        self.assertEqual([x for x in os.listdir(os.path.dirname(path)) if x.endswith(".tmp")], [])

    def test_cli_report_write_is_atomic(self):
        from agent_ci_lite import cli
        self._keeps_previous(lambda p: cli._write_json(p, {"a": 1}), "out/report.json")
        self._keeps_previous(lambda p: cli._atomic_write_text(p, "hello"), "out/report.md")

    def test_demo_write_is_atomic(self):
        from agent_ci_lite import demo
        self._keeps_previous(lambda p: demo._write_json(p, {"a": 1}), "out/demo.json")
        self._keeps_previous(lambda p: demo._write_text(p, "hello"), "out/demo.md")

    def test_lock_write_cleans_temp_file(self):
        from agent_ci_lite.mcplock import mcp_lock
        self._keeps_previous(lambda p: mcp_lock.write_json_file(p, {"a": 1}), "out/lock.json")

    def test_cassette_write_is_atomic(self):
        from agent_ci_lite.tracereplay import trace_ingest as ti
        c = ti.ingest(os.path.join(self.w, "fixtures", "golden-trace.json"))
        self._keeps_previous(lambda p: ti.write_cassette(c, p), "out/cass.json")

    def test_check_output_failure_exits_2_with_clean_message(self):
        shim = os.path.join(self.d, "shim")
        os.makedirs(shim)
        with open(os.path.join(shim, "sitecustomize.py"), "w") as fh:
            fh.write("import os, errno\n"
                     "_real = os.open\n"
                     "def _open(path, flags, *a, **k):\n"
                     "    if 'report.json' in os.fspath(path) and flags & os.O_CREAT:\n"
                     "        raise OSError(errno.ENOSPC, 'No space left on device')\n"
                     "    return _real(path, flags, *a, **k)\n"
                     "os.open = _open\n")
        p = run_cli(["check", "--config", "agent-ci-clean.json", "--out-json", "report.json"], self.w,
                    {"PYTHONPATH": shim + os.pathsep + ROOT})
        self.assertEqual(p.returncode, 2, p.stderr.decode())
        self.assertIn(b"cannot write output", p.stderr)
        self.assertNotIn(b"Traceback", p.stderr)
        self.assertFalse(os.path.exists(os.path.join(self.w, "report.json")))
        self.assertEqual([x for x in os.listdir(self.w) if x.endswith(".tmp")], [])

    def test_out_json_onto_directory_is_clean_error(self):
        p = run_cli(["check", "--config", "agent-ci-clean.json", "--out-json", "out"], self.w)
        self.assertNotEqual(p.returncode, 0)
        self.assertNotIn(b"Traceback", p.stderr)

    def test_read_only_dir_demo_and_init_clean_errors(self):
        ro = os.path.join(self.d, "ro")
        os.makedirs(ro)
        os.chmod(ro, 0o555)
        try:
            if os.access(ro, os.W_OK):
                self.skipTest("running as root")
            for args in (["demo", "--out-dir", os.path.join(ro, "d")], ["init", "--dir", ro]):
                p = run_cli(args, self.d)
                self.assertNotIn(b"Traceback", p.stderr, args)
                self.assertNotEqual(p.returncode, 0)
        finally:
            os.chmod(ro, 0o755)


class UpgradeFrom200(unittest.TestCase):
    def test_demo_configs_still_behave(self):
        p = run_cli(["check", "--config", "agent-ci-clean.json", "--quiet"], FIX)
        self.assertEqual(p.returncode, 0, p.stderr.decode())
        p = run_cli(["check", "--config", "agent-ci-fail.json", "--quiet"], FIX)
        self.assertEqual(p.returncode, 1, p.stderr.decode())

    def test_lockfile_and_traces_load(self):
        from agent_ci_lite.mcplock import mcp_lock
        from agent_ci_lite.tracereplay import trace_diff
        lock = mcp_lock.load_json_file(os.path.join(FIX, "fixtures", "mcp-lock.json"))
        self.assertTrue(mcp_lock.is_lock(lock) or isinstance(lock, dict))
        c = trace_diff.load_any(os.path.join(FIX, "fixtures", "golden-trace.json"))
        self.assertIsInstance(c, dict)
        d = trace_diff.diff_cassettes(c, c)
        self.assertEqual([f for f in d["findings"] if f["severity"] == "error"], [])

    def test_bom_config_is_accepted_or_rejected_cleanly(self):
        d = tempfile.mkdtemp(prefix="acil-r2-bom-")
        try:
            shutil.copytree(FIX, os.path.join(d, "demo"))
            cfg = os.path.join(d, "demo", "agent-ci-clean.json")
            with open(cfg, "rb") as fh:
                raw = fh.read()
            with open(cfg, "wb") as fh:
                fh.write(b"\xef\xbb\xbf" + raw)
            p = run_cli(["check", "--config", "agent-ci-clean.json", "--quiet"], os.path.join(d, "demo"))
            self.assertNotIn(b"Traceback", p.stderr)
            self.assertIn(p.returncode, (0, 2))
        finally:
            shutil.rmtree(d, ignore_errors=True)


if __name__ == "__main__":
    unittest.main()
