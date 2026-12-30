import os, sys, tempfile, unittest
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from agent_ci_lite.cli import main
from common_checks import run


class TestAgentCIHardening(unittest.TestCase):
    def test_init_unwritable_parent_is_clean_error(self):
        code, out, err = run(main, ["init", "--dir", "/proc/nope/x"])
        self.assertEqual(code, 2)
        self.assertIn("cannot create", err)
        self.assertNotIn("Traceback", err)

    def test_bad_configs_are_clean_errors(self):
        with tempfile.TemporaryDirectory() as d:
            for name, data in (("empty.json", b""), ("bad.json", b"{oops"), ("bin.json", b"\xff\xfe{}")):
                p = os.path.join(d, name)
                with open(p, "wb") as fh:
                    fh.write(data)
                code, out, err = run(main, ["check", "--config", p])
                self.assertEqual(code, 2, name)
                self.assertNotIn("Traceback", err)
                self.assertIn("agent-ci", err)

    def test_normal_commands_do_not_nag(self):
        with tempfile.TemporaryDirectory() as d:
            code, out, err = run(main, ["demo", "--out-dir", d])
            self.assertEqual(code, 0)
            self.assertNotIn("gumroad", out + err)
