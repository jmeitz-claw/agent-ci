"""Round 1 targeted behavior snapshot: a broad probe battery (config validation, loop
ledger detectors, trace parsers, MCP lock diff/scan, replay, CLI subcommands and
history files) recorded from the reviewed build. Any change in observable behavior
fails with the names of the probe cases that changed."""
import json
import os
import subprocess
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)


class ProbeBehavior(unittest.TestCase):
    def test_probe_battery_matches_snapshot(self):
        env = dict(os.environ, PROBE_FIX=os.path.join(HERE, "golden", "fixtures"),
                   PYTHONDONTWRITEBYTECODE="1", PYTHONPATH=ROOT)
        p = subprocess.run([sys.executable, os.path.join(HERE, "probe_behavior.py"), ROOT],
                           cwd=ROOT, env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=240)
        self.assertEqual(p.returncode, 0, p.stderr.decode("utf-8", "replace")[-2000:])
        computed = json.loads(p.stdout.decode("utf-8"))
        with open(os.path.join(HERE, "golden", "probe_behavior.json"), encoding="utf-8") as fh:
            golden = json.load(fh)
        missing = sorted(set(golden) - set(computed))
        changed = sorted(k for k in golden if k in computed and computed[k] != golden[k])
        self.assertEqual(missing, [], "probe cases missing: %s" % missing[:10])
        self.assertEqual(changed, [], "%d probe case(s) changed: %s" % (len(changed), changed[:15]))


if __name__ == "__main__":
    unittest.main()
