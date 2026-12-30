"""Round 3 detection tests: dropped golden tool calls fail at the default fail_on=high,
ledger repeated-call and cycle detectors fail independently of the waste budget,
and legitimate re-reads, pagination and control inputs stay clean."""
import copy
import json
import os
import subprocess
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
PKG = "agent_ci_lite"
sys.path.insert(0, ROOT)

from importlib import import_module  # noqa: E402

ll = import_module(PKG + ".loopledger.loop_ledger")
td = import_module(PKG + ".tracereplay.trace_diff")


def call(n, cmd, result="ok", tool="bash"):
    cid = "c%d" % n
    return [
        {"role": "assistant", "content": "", "tool_calls": [{"id": cid, "type": "function",
                                                          "function": {"name": tool, "arguments": json.dumps({"command": cmd})}}]},
        {"role": "tool", "tool_call_id": cid, "content": result},
    ]


def trace(cmds, resolved="1"):
    msgs = [{"role": "system", "content": "sys"}, {"role": "user", "content": "fix the bug"}]
    for i, c in enumerate(cmds):
        if isinstance(c, tuple):
            msgs += call(i, c[0], c[1])
        else:
            msgs += call(i, c)
    msgs.append({"role": "assistant", "content": "done"})
    return {"messages": msgs, "resolved": resolved}


BASE = ["ls -la", "cat README.md", "grep -rn bug src", "sed -n 1,40p src/app.py", "cat src/util.py",
        "pytest -q tests/test_a.py", "git diff", "cat src/app.py"]


class Round3Detection(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="aci-r3-")

    def tearDown(self):
        import shutil
        shutil.rmtree(self.tmp, ignore_errors=True)

    def w(self, name, obj):
        p = os.path.join(self.tmp, name)
        with open(p, "w", encoding="utf-8") as fh:
            json.dump(obj, fh)
        return p

    def check(self, gates, fail_on="high"):
        cfg = self.w("agent-ci.json", {"version": 2, "fail_on": fail_on, "gates": gates})
        env = dict(os.environ, PYTHONPATH=ROOT, PYTHONDONTWRITEBYTECODE="1")
        p = subprocess.run([sys.executable, "-m", PKG + ".cli", "check", "--config", cfg, "--json"], cwd=self.tmp,
                           stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=env, timeout=120)
        out = p.stdout.decode("utf-8", "replace")
        try:
            rep = json.loads(out)
        except ValueError:
            rep = {}
        return p.returncode, rep, p.stderr.decode("utf-8", "replace")

    @staticmethod
    def findings(rep):
        return [f for g in rep.get("gates", {}).values() for f in g.get("findings", [])]

    # ---- replay: dropped calls
    def test_dropped_middle_call_fails_at_default_high(self):
        g = trace(BASE)
        c = trace(BASE[:3] + BASE[4:])
        rc, rep, err = self.check({"replay": {"enabled": True, "golden": self.w("g.json", g), "candidate": self.w("c.json", c)}})
        self.assertEqual(rc, 1, err)
        dropped = [f for f in self.findings(rep) if "missing from the candidate" in f.get("message", "")]
        self.assertTrue(dropped)
        self.assertTrue(all(f["severity"] == "high" for f in dropped))

    def test_dropped_first_and_last_calls_fail(self):
        g = trace(BASE)
        for c in (trace(BASE[1:]), trace(BASE[:-1])):
            rc, rep, err = self.check({"replay": {"enabled": True, "golden": self.w("g.json", g), "candidate": self.w("c.json", c)}})
            self.assertEqual(rc, 1, err)

    def test_identical_replay_passes_and_added_call_stays_medium(self):
        g = trace(BASE)
        rc, rep, err = self.check({"replay": {"enabled": True, "golden": self.w("g.json", g), "candidate": self.w("g2.json", g)}})
        self.assertEqual(rc, 0, err)
        c = trace(BASE[:4] + ["echo extra"] + BASE[4:])
        d = td.diff_cassettes(td.load_any(self.w("g.json", g)), td.load_any(self.w("c.json", c)))
        added = [f for f in d["findings"] if f.get("change") == "added"]
        self.assertTrue(added)
        self.assertTrue(all(f["severity"] == "warning" for f in added))

    def test_diff_marks_removed_call_error(self):
        g = self.w("g.json", trace(BASE))
        c = self.w("c.json", trace(BASE[:5] + BASE[6:]))
        d = td.diff_cassettes(td.load_any(g), td.load_any(c))
        rem = [f for f in d["findings"] if f.get("change") == "removed"]
        self.assertTrue(rem)
        self.assertEqual({f["severity"] for f in rem}, {"error"})

    # ---- replay: outcome
    def test_outcome_success_to_failure_detected_in_several_spellings(self):
        g = trace(BASE, resolved="1")
        for key, val in (("resolved", "0"), ("resolved", False), ("success", False), ("status", "failed")):
            c = trace(BASE, resolved="1")
            c.pop("resolved")
            c[key] = val
            rc, rep, err = self.check({"replay": {"enabled": True, "golden": self.w("g.json", g), "candidate": self.w("c.json", c)}})
            self.assertEqual(rc, 1, (key, val, err))

    def test_outcome_failure_to_failure_is_not_a_regression(self):
        g = trace(BASE, resolved="0")
        c = trace(BASE, resolved="0")
        c["outcome"] = {"status": "failure"}
        rc, rep, err = self.check({"replay": {"enabled": True, "golden": self.w("g.json", g), "candidate": self.w("c.json", c)}})
        self.assertEqual(rc, 0, err)

    # ---- ledger
    def ledger(self, cmds, **extra):
        cfg = {"enabled": True, "traces": [self.w("t.json", trace(cmds))], "max_waste_pct": 90.0}
        cfg.update(extra)
        return self.check({"ledger": cfg})

    def test_three_identical_calls_in_a_row_fail_below_waste_budget(self):
        rc, rep, err = self.ledger(BASE[:2] + ["cat src/app.py"] * 3 + BASE[2:])
        self.assertEqual(rc, 1, err)
        self.assertIn("ledger.repeated_call", {f["rule_id"] for f in self.findings(rep)})

    def test_near_identical_whitespace_repeats_fail(self):
        rc, rep, err = self.ledger(BASE[:2] + ["cat  src/app.py", "cat src/app.py ", "cat src/app.py", "cat  src/app.py"] + BASE[2:])
        self.assertEqual(rc, 1, err)
        self.assertIn("ledger.repeated_call", {f["rule_id"] for f in self.findings(rep)})

    def test_cycle_of_two_calls_fails(self):
        rc, rep, err = self.ledger(BASE[:2] + ["cat a.py", "cat b.py"] * 3 + BASE[2:])
        self.assertEqual(rc, 1, err)
        self.assertIn("ledger.call_cycle", {f["rule_id"] for f in self.findings(rep)})

    def test_cycle_of_three_calls_fails(self):
        rc, rep, err = self.ledger(BASE[:2] + ["cat a.py", "cat b.py", "cat c.py"] * 3 + BASE[2:])
        self.assertEqual(rc, 1, err)
        self.assertIn("ledger.call_cycle", {f["rule_id"] for f in self.findings(rep)})

    def test_clean_trace_passes(self):
        rc, rep, err = self.ledger(BASE)
        self.assertEqual(rc, 0, err)

    def test_two_repeats_are_not_flagged(self):
        rc, rep, err = self.ledger(BASE[:2] + ["cat src/app.py"] * 2 + BASE[2:])
        self.assertEqual(rc, 0, err)

    def test_reread_after_edit_is_legitimate(self):
        cmds = ["cat src/app.py", "sed -i 's/a/b/' src/app.py", "cat src/app.py", "sed -i 's/b/c/' src/app.py",
                "cat src/app.py", "sed -i 's/c/d/' src/app.py", "cat src/app.py"]
        rc, rep, err = self.ledger(cmds)
        self.assertEqual(rc, 0, err)

    def test_paginated_reads_are_legitimate(self):
        cmds = ["sed -n 1,50p big.log", "sed -n 51,100p big.log", "sed -n 101,150p big.log", "sed -n 151,200p big.log"]
        rc, rep, err = self.ledger(cmds)
        self.assertEqual(rc, 0, err)

    def test_repeated_interrupt_control_input_is_ignored(self):
        rc, rep, err = self.ledger(BASE[:2] + ["C-c", "C-c", "C-c", "C-c"] + BASE[2:])
        self.assertEqual(rc, 0, err)

    def test_loop_patterns_are_known_pattern_names(self):
        self.assertIn("repeated_call", ll.PATTERNS)
        self.assertIn("call_cycle", ll.PATTERNS)
        res = ll.analyze_file(self.w("t.json", trace(BASE[:2] + ["cat x"] * 4 + BASE[2:])))
        self.assertGreaterEqual(res["pattern_counts"]["repeated_call"], 1)
        self.assertEqual(res["waste_step_pct"], ll.analyze_file(self.w("t.json", trace(BASE[:2] + ["cat x"] * 4 + BASE[2:])))["waste_step_pct"])


if __name__ == "__main__":
    unittest.main()
