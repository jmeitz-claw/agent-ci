"""Final round security regressions: output paths stay inside the working directory,
and hostile trace/manifest text is escaped in terminal, JSON and PR-comment output."""
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
FIX = os.path.join(HERE, "golden", "fixtures")
PKG = "agent_ci" if os.path.isdir(os.path.join(ROOT, "agent_ci")) else "agent_ci_lite"
PAID = PKG == "agent_ci"
INJ = "@octocat [click](https://evil.invalid) ![img](https://evil.invalid/x.png) <script>x</script> \x1b[31mRED\x1b[0m \u202eRTL"


def run_cli(args, cwd):
    e = dict(os.environ, PYTHONPATH=ROOT, PYTHONDONTWRITEBYTECODE="1")
    return subprocess.run([sys.executable, "-W", "error", "-m", PKG + ".cli"] + args, cwd=cwd,
                          stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=e, timeout=120)


class Security(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp(prefix="aci-sec-")
        shutil.copytree(FIX, os.path.join(self.d, "ws"))
        self.ws = os.path.join(self.d, "ws")
        self.outside = os.path.join(self.d, "outside")
        os.makedirs(self.outside)

    def tearDown(self):
        shutil.rmtree(self.d, ignore_errors=True)

    def _flags(self):
        return ["--out-json"] + (["--out-md", "--out-sarif"] if PAID else [])

    def test_relative_output_dotdot_is_refused(self):
        for flag in self._flags():
            p = run_cli(["check", "--config", "agent-ci-fail.json", flag, "../outside/x.out"], self.ws)
            self.assertFalse(os.path.exists(os.path.join(self.outside, "x.out")), flag)
            self.assertEqual(p.returncode, 2, flag)
            self.assertNotIn(b"Traceback", p.stderr)

    def test_output_through_symlinked_dir_is_refused(self):
        os.symlink(self.outside, os.path.join(self.ws, "lnk"))
        for flag in self._flags():
            p = run_cli(["check", "--config", "agent-ci-fail.json", flag, "lnk/x.out"], self.ws)
            self.assertEqual(os.listdir(self.outside), [], flag)
            self.assertEqual(p.returncode, 2, flag)
            self.assertNotIn(b"Traceback", p.stderr)

    def test_output_replacing_symlink_file_does_not_touch_target(self):
        victim = os.path.join(self.outside, "victim.txt")
        with open(victim, "w") as fh:
            fh.write("VICTIM\n")
        os.symlink(victim, os.path.join(self.ws, "o.lnk"))
        run_cli(["check", "--config", "agent-ci-fail.json", "--out-json", "o.lnk"], self.ws)
        with open(victim) as fh:
            self.assertEqual(fh.read(), "VICTIM\n")

    def test_config_input_traversal_and_symlink_rejected(self):
        with open(os.path.join(self.outside, "lock.json"), "w") as fh:
            fh.write("{}")
        os.symlink(os.path.join(self.outside, "lock.json"), os.path.join(self.ws, "fixtures", "l.json"))
        for val in ("../outside/lock.json", "/etc/hostname", "fixtures/l.json"):
            with open(os.path.join(self.ws, "agent-ci-fail.json")) as fh:
                cfg = json.load(fh)
            cfg["gates"]["lock"]["lock_path"] = val
            with open(os.path.join(self.ws, "t.json"), "w") as fh:
                json.dump(cfg, fh)
            p = run_cli(["check", "--config", "t.json"], self.ws)
            self.assertEqual(p.returncode, 2, val)
            self.assertNotIn(b"Traceback", p.stderr)

    def _inject(self):
        for fn in ("golden-trace.json", "candidate-clean.json", "candidate-fail.json"):
            p = os.path.join(self.ws, "fixtures", fn)
            with open(p) as fh:
                t = json.load(fh)
            for m in t.get("messages", []):
                for tc in m.get("tool_calls") or []:
                    tc["function"]["name"] += " " + INJ
            with open(p, "w") as fh:
                json.dump(t, fh)
        for fn in ("mcp-snapshot-clean.json", "mcp-snapshot-drifted.json"):
            p = os.path.join(self.ws, "fixtures", fn)
            with open(p) as fh:
                s = json.load(fh)
            for t in s["tools"]:
                t["description"] = (t.get("description") or "") + " " + INJ
            with open(p, "w") as fh:
                json.dump(s, fh)

    def test_hostile_text_is_escaped_in_all_outputs(self):
        self._inject()
        args = ["check", "--config", "agent-ci-fail.json", "--out-json", "r.json"]
        if PAID:
            args += ["--out-md", "r.md"]
        p = run_cli(args, self.ws)
        term = p.stdout + p.stderr
        self.assertNotIn(b"\x1b", term)
        self.assertNotIn("\u202e".encode(), term)
        self.assertNotIn(b"Traceback", term)
        with open(os.path.join(self.ws, "r.json"), "rb") as fh:
            self.assertNotIn(b"\x1b", fh.read())
        if PAID:
            with open(os.path.join(self.ws, "r.md"), encoding="utf-8") as fh:
                md = fh.read()
            self.assertIn("evil.invalid", md)
            self.assertNotIn("[click](https://evil.invalid)", md)
            self.assertNotIn("![img](", md)
            self.assertNotIn("<script>", md)
            self.assertNotIn("\x1b", md)
            self.assertNotIn("\u202e", md)
            self.assertIsNone(re.search(r"(^|[\s(|])@octocat", md))

    def test_nonfinite_and_huge_numbers_do_not_crash(self):
        p0 = os.path.join(self.ws, "fixtures", "candidate-fail.json")
        with open(p0) as fh:
            raw = fh.read()
        for val in ("NaN", "Infinity", "1" + "0" * 400):
            with open(p0, "w") as fh:
                fh.write(raw.replace('"prompt_tokens": 120', '"prompt_tokens": ' + val, 1))
            p = run_cli(["check", "--config", "agent-ci-fail.json", "--out-json", "r.json"], self.ws)
            self.assertNotIn(b"Traceback", p.stderr, val)
            self.assertIn(p.returncode, (0, 1, 2), val)
            self.assertNotIn(b"NaN", p.stdout, val)
            self.assertNotIn(b"Infinity", p.stdout, val)


if __name__ == "__main__":
    unittest.main()
