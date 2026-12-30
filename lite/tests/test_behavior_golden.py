"""Characterization tests: behavior snapshots across check rules, config, lockfile,
trace ingest, replay, loop ledger, exit codes, SARIF and PR comments."""
import json
import os
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)


class BehaviorGolden(unittest.TestCase):
    def test_behavior_matches_golden_snapshot(self):
        import golden_compute
        with open(os.path.join(HERE, "golden", "behavior_golden.json"), encoding="utf-8") as fh:
            golden = json.load(fh)
        computed = golden_compute.COMPUTED
        missing = sorted(set(golden) - set(computed))
        changed = sorted(k for k in golden if k in computed and computed[k] != golden[k])
        self.assertEqual(missing, [], "cases missing: %s" % missing[:10])
        self.assertEqual(changed, [], "%d behavior case(s) changed: %s" % (len(changed), changed[:15]))


if __name__ == "__main__":
    unittest.main()
