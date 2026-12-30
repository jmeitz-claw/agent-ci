"""Final round scale/config regressions: lock gate config_path (fleet configs) works,
and ledger analysis stays correct on traces with mutations between repeated calls."""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
PKG = "agent_ci" if os.path.isdir(os.path.join(ROOT, "agent_ci")) else "agent_ci_lite"


def write(path, text):
    with open(path, "w") as fh:
        fh.write(text)


def call(cid, tool, args, result):
    return [{"role": "assistant", "content": "", "tool_calls": [{"id": cid, "type": "function",
             "function": {"name": tool, "arguments": json.dumps(args)}}]},
            {"role": "tool", "tool_call_id": cid, "content": result}]


def run_cli(args, cwd):
    e = dict(os.environ, PYTHONPATH=ROOT, PYTHONDONTWRITEBYTECODE="1")
    return subprocess.run([sys.executable, "-W", "error", "-m", PKG + ".cli"] + args, cwd=cwd,
                          stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=e, timeout=120)


def manifest(n, flip=None):
    tools = []
    for i in range(n):
        tools.append({"name": "tool_%03d" % i, "description": "Read item %d." % i,
                      "inputSchema": {"type": "object", "properties": {"id": {"type": "string"}}},
                      "annotations": {"readOnlyHint": i != flip, "destructiveHint": False}})
    return {"tools": tools}


class ConfigPathFleet(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp(prefix="aci-fleet-")

    def tearDown(self):
        shutil.rmtree(self.d, ignore_errors=True)

    def _setup(self, drift=False, n_servers=3):
        servers = {}
        for s in range(n_servers):
            name = "srv%d" % s
            write(os.path.join(self.d, name + ".json"), json.dumps(manifest(4)))
            servers[name] = {"snapshot": name + ".json"}
        write(os.path.join(self.d, "fleet.config.json"), json.dumps({"mcpServers": servers}))
        code = ("import json,sys; sys.path.insert(0, %r); from agent_ci_lite.mcplock import mcp_lock as ml; "
                "specs = ml.load_server_config('fleet.config.json'); "
                "locks = {n: ml.capture_config_server(n, s, False, 15.0)[0] for n, s in specs.items()}; "
                "json.dump(ml.build_fleet_lock(locks), open('fleet.lock.json', 'w'))") % ROOT
        p = subprocess.run([sys.executable, "-W", "error", "-c", code], cwd=self.d,
                           stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=120)
        self.assertEqual(p.returncode, 0, p.stderr.decode())
        if drift:
            write(os.path.join(self.d, "srv1.json"), json.dumps(manifest(4, flip=1)))
        write(os.path.join(self.d, "agent-ci.json"), json.dumps({"version": 2, "fail_on": "high", "gates": {"lock": {
            "enabled": True, "lock_path": "fleet.lock.json", "config_path": "fleet.config.json"}}}))

    def test_config_path_clean_fleet_passes(self):
        self._setup()
        p = run_cli(["check", "--config", "agent-ci.json", "--json"], self.d)
        self.assertEqual(p.returncode, 0, p.stdout.decode() + p.stderr.decode())
        rep = json.loads(p.stdout)
        self.assertEqual(rep["gates"]["lock"]["status"], "pass", rep["gates"]["lock"])
        self.assertNotIn(b"Traceback", p.stderr)

    def test_config_path_detects_fleet_drift(self):
        self._setup(drift=True)
        p = run_cli(["check", "--config", "agent-ci.json", "--json"], self.d)
        self.assertEqual(p.returncode, 1, p.stdout.decode() + p.stderr.decode())
        rep = json.loads(p.stdout)
        self.assertGreaterEqual(rep["counts"]["high"], 1)


def _trace(calls):
    lines = []
    for i, c in enumerate(calls):
        lines.extend(call("c%d" % i, *c))
    return "".join(json.dumps(x) + "\n" for x in lines)


class LedgerMutationPrefix(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp(prefix="aci-pref-")

    def tearDown(self):
        shutil.rmtree(self.d, ignore_errors=True)

    def _analyze(self, lines):
        path = os.path.join(self.d, "t.jsonl")
        write(path, _trace(lines))
        write(os.path.join(self.d, "c.json"), json.dumps({"version": 2, "fail_on": "low", "gates": {
            "ledger": {"enabled": True, "traces": ["t.jsonl"]}}}))
        p = run_cli(["check", "--config", "c.json", "--json"], self.d)
        self.assertIn(p.returncode, (0, 1), p.stdout.decode() + p.stderr.decode())
        return json.loads(p.stdout)["gates"]["ledger"]

    @staticmethod
    def _patterns(rep):
        return sorted(str(f.get("pattern") or f.get("rule_id") or "") for f in rep.get("findings", []))

    def test_repeats_without_mutation_flagged(self):
        lines = [("read_file", {"path": "a.py"}, "same") for _ in range(4)]
        self.assertIn("ledger.step_repetition", self._patterns(self._analyze(lines)))

    def test_repeats_separated_by_edit_not_flagged(self):
        lines = []
        for i in range(4):
            lines.append(("read_file", {"path": "a.py"}, "same"))
            lines.append(("edit_file", {"path": "a.py", "content": "v%d" % i}, "ok"))
        self.assertNotIn("ledger.step_repetition", self._patterns(self._analyze(lines)))

    def test_long_gap_between_repeats(self):
        # many unrelated steps between identical reads, no mutation: still a repetition
        lines = []
        for i in range(3):
            lines.append(("read_file", {"path": "a.py"}, "same"))
            for j in range(20):
                lines.append(("read_file", {"path": "o%d_%d.py" % (i, j)}, "x"))
        self.assertIn("ledger.step_repetition", self._patterns(self._analyze(lines)))


if __name__ == "__main__":
    unittest.main()
