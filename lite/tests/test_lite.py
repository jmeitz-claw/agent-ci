import json, os, shutil, sys, tempfile, unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from agent_ci_lite.cli import main
from common_checks import LiteChecks, PaidSymbolChecks, run


class TestAgentCILite(PaidSymbolChecks, LiteChecks, unittest.TestCase):
    main = staticmethod(main)
    gum = "https://meitzcraft7.gumroad.com/l/fbftpk"
    paid = [["mcp"], ["lock", "demo"], ["replay", "demo"], ["ledger", "demo"], ["check", "--out-sarif", "x"],
            ["check", "--out-md", "x"], ["check", "--write-step-summary"]]
    package = "agent_ci_lite"
    allowed_modules = {"__init__.py", "__main__.py", "cli.py", "demo.py", "config.py", "runner.py",
                       "mcplock/__init__.py", "mcplock/mcp_lock.py", "mcplock/description_guard.py",
                       "tracereplay/__init__.py", "tracereplay/trace_ingest.py", "tracereplay/replay_engine.py",
                       "tracereplay/trace_diff.py",
                       "loopledger/__init__.py", "loopledger/loop_ledger.py", "loopledger/trace_parsers.py"}

    def test_demo(self):
        with tempfile.TemporaryDirectory() as d:
            code, out, err = run(main, ["demo", "--out-dir", d])
            self.assertEqual(code, 0, out + err)
            self.assertIn("PASSED", out)
            self.assertFalse([f for f in os.listdir(d) if f.endswith(".sarif") or f.endswith(".md")])

    def test_init_and_check(self):
        with tempfile.TemporaryDirectory() as d:
            demo_dir = os.path.join(d, "demo")
            code, out, err = run(main, ["demo", "--out-dir", demo_dir])
            self.assertEqual(code, 0, out + err)
            proj = os.path.join(d, "proj")
            code, out, err = run(main, ["init", "--dir", proj])
            self.assertEqual(code, 0, out + err)
            self.assertTrue(os.path.isfile(os.path.join(proj, "agent-ci.json")))
            self.assertFalse(os.path.exists(os.path.join(proj, ".github")))
            for cfg, expect in (("agent-ci-clean.json", 0), ("agent-ci-fail.json", 1)):
                code, out, err = run(main, ["check", "--config", os.path.join(demo_dir, cfg)])
                self.assertEqual(code, expect, out + err)
                self.assertIn("lock", out)
                code, out, err = run(main, ["check", "--config", os.path.join(demo_dir, cfg), "--json"])
                self.assertEqual(code, expect)
                json.loads(out)
            report = os.path.join(d, "report.json")
            code, out, err = run(main, ["check", "--config", os.path.join(demo_dir, "agent-ci-fail.json"),
                                        "--out-json", report, "--quiet"])
            self.assertEqual(code, 1)
            self.assertEqual(out, "")
            with open(report) as fh:
                self.assertEqual(json.load(fh)["status"], "fail")
