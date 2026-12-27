import os
import tempfile
import unittest

import config


class ConfigTest(unittest.TestCase):
    def test_absent_file_gives_defaults(self):
        with tempfile.TemporaryDirectory() as d:
            cfg = config.load(os.path.join(d, "missing.toml"))
        self.assertEqual(cfg["sources"]["claude_projects"], "~/.claude/projects")
        self.assertEqual(cfg["sources"]["bus_db"], "")
        self.assertEqual(len(cfg["teams"]), 3)

    def test_file_overrides_and_merges_nested_tables(self):
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, "swarmmap.toml")
            with open(p, "w", encoding="utf-8") as fh:
                fh.write('[sources]\nbus_db = "/x/bus.sqlite"\n[parties]\nyou = "Me"\n')
            cfg = config.load(p)
        self.assertEqual(cfg["sources"]["bus_db"], "/x/bus.sqlite")
        self.assertEqual(cfg["sources"]["claude_projects"], "~/.claude/projects")
        self.assertEqual(cfg["parties"], {"you": "Me"})

    def test_example_parses(self):
        cfg = config.load(os.path.join(os.path.dirname(os.path.abspath(config.__file__)), "swarmmap.example.toml"))
        self.assertEqual(cfg["teams"][0]["key"], "example-web")

    def test_expand_uses_home(self):
        self.assertTrue(config.expand("~/x").startswith(os.path.expanduser("~")))
        self.assertEqual(config.expand(""), "")


if __name__ == "__main__":
    unittest.main()
