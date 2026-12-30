"""Final round: lock drift severities and check --strict.

Severity policy (documented in README):
  high   readOnlyHint / destructiveHint flip in either direction, breaking schema change,
         outputSchema removed
  medium added tool, description change (tool or parameter), outputSchema added
  --strict promotes added tool and description changes from medium to high.
"""
import copy
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
FIX = os.path.join(HERE, "golden", "fixtures")
sys.path.insert(0, ROOT)
PKG = "agent_ci" if os.path.isdir(os.path.join(ROOT, "agent_ci")) else "agent_ci_lite"
ml = __import__(PKG + ".mcplock.mcp_lock", fromlist=["x"])


def run_cli(args, cwd):
    e = dict(os.environ, PYTHONPATH=ROOT, PYTHONDONTWRITEBYTECODE="1")
    return subprocess.run([sys.executable, "-m", PKG + ".cli"] + args, cwd=cwd,
                          stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=e, timeout=120)


def kinds(diff):
    return {(c.get("kind"), c.get("severity")) for c in diff["changes"]}


class LockSeverities(unittest.TestCase):
    def setUp(self):
        self.lock = ml.load_json_file(os.path.join(FIX, "fixtures", "mcp-lock.json"))

    def mut(self, fn, tool="read_file"):
        new = copy.deepcopy(self.lock)
        fn(new["tools"][tool]["definition"])
        return new

    def test_identical_and_reordered_are_clean(self):
        self.assertEqual(ml.diff_locks(self.lock, copy.deepcopy(self.lock))["changes"], [])
        rev = copy.deepcopy(self.lock)
        rev["tools"] = dict(reversed(list(rev["tools"].items())))
        self.assertEqual(ml.diff_locks(self.lock, rev)["changes"], [])

    def test_readonly_flip_either_direction_is_critical(self):
        up = self.mut(lambda d: d["annotations"].__setitem__("readOnlyHint", False))
        self.assertIn(("safety_hint_flipped", "CRITICAL"), kinds(ml.diff_locks(self.lock, up)) | kinds(ml.diff_locks(up, self.lock)))
        back = kinds(ml.diff_locks(up, self.lock))
        self.assertTrue(any(s == "CRITICAL" for k, s in back), back)

    def test_destructive_flip_is_critical(self):
        up = self.mut(lambda d: d["annotations"].__setitem__("destructiveHint", True))
        for a, b in ((self.lock, up), (up, self.lock)):
            ks = kinds(ml.diff_locks(a, b))
            self.assertTrue(any(s == "CRITICAL" for k, s in ks), ks)

    def test_output_schema_removed_is_breaking(self):
        with_os = self.mut(lambda d: d.__setitem__("outputSchema", {"type": "object", "properties": {"text": {"type": "string"}}}))
        ks = kinds(ml.diff_locks(with_os, self.lock))
        self.assertIn(("output_schema_removed", "BREAKING"), ks)
        ks = kinds(ml.diff_locks(self.lock, with_os))
        self.assertIn(("output_schema_added", "WARNING"), ks)

    def test_output_schema_type_change_is_breaking(self):
        a = self.mut(lambda d: d.__setitem__("outputSchema", {"type": "object"}))
        b = self.mut(lambda d: d.__setitem__("outputSchema", {"type": "array"}))
        ks = kinds(ml.diff_locks(a, b))
        self.assertTrue(any(s in ("BREAKING", "CRITICAL") for k, s in ks), ks)

    def test_added_tool_and_description_change_are_warnings(self):
        new = copy.deepcopy(self.lock)
        t = copy.deepcopy(new["tools"]["read_file"])
        t["definition"]["name"] = "extra_tool"
        new["tools"]["extra_tool"] = t
        self.assertIn(("tool_added", "WARNING"), kinds(ml.diff_locks(self.lock, new)))
        d = self.mut(lambda d: d.__setitem__("description", "Returns the text stored at the requested path."))
        ks = kinds(ml.diff_locks(self.lock, d))
        self.assertTrue(any(k and "description" in k and s == "WARNING" for k, s in ks), ks)
        gone = self.mut(lambda d: d.pop("description"))
        ks = kinds(ml.diff_locks(self.lock, gone))
        self.assertTrue(any(k and "description" in k and s == "WARNING" for k, s in ks), ks)


class StrictFlag(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp(prefix="aci-strict-")
        shutil.copytree(FIX, os.path.join(self.d, "w"))
        self.w = os.path.join(self.d, "w")

    def tearDown(self):
        shutil.rmtree(self.d, ignore_errors=True)

    def _drift_description(self):
        p = os.path.join(self.w, "fixtures", "mcp-snapshot-clean.json")
        with open(p) as fh:
            snap = json.load(fh)
        tools = snap["tools"] if isinstance(snap, dict) and "tools" in snap else snap
        t = tools[0] if isinstance(tools, list) else list(tools.values())[0]
        t["description"] = (t.get("description") or "") + " The response is returned as JSON."
        with open(p, "w") as fh:
            json.dump(snap, fh)

    def test_clean_passes_with_and_without_strict(self):
        for extra in ([], ["--strict"]):
            p = run_cli(["check", "--config", "agent-ci-clean.json", "--quiet"] + extra, self.w)
            self.assertEqual(p.returncode, 0, p.stderr.decode())

    def test_description_drift_medium_by_default_high_with_strict(self):
        self._drift_description()
        p = run_cli(["check", "--config", "agent-ci-clean.json", "--quiet"], self.w)
        self.assertEqual(p.returncode, 0, p.stdout.decode() + p.stderr.decode())
        p = run_cli(["check", "--config", "agent-ci-clean.json", "--quiet", "--strict"], self.w)
        self.assertEqual(p.returncode, 1, p.stdout.decode() + p.stderr.decode())

    def test_strict_in_help(self):
        p = run_cli(["check", "--help"], self.w)
        self.assertIn(b"--strict", p.stdout)


if __name__ == "__main__":
    unittest.main()
