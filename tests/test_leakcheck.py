import io
import os
import shutil
import sys
import tempfile
import unittest
from contextlib import redirect_stdout

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
import leakcheck  # noqa: E402

PLANTED = {
    "home-path": "/home/" + "someone/notes.txt",
    "0x-address": "0x" + "ab" * 20,
    "key-shape": "sk-" + "A1b2C3d4E5f6G7h8",
    "email": "planted" + "@" + "example.test",
    "ipv4": "10." + "20.30.40",
    "money": "$" + "1234.50",
    "name": "hidden-" + "paper-1221",
}


class LeakCheckTest(unittest.TestCase):
    def run_check(self, text):
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "sample.js")
            with open(path, "w", encoding="utf-8") as fh:
                fh.write(text)
            out = io.StringIO()
            with redirect_stdout(out):
                code = leakcheck.main([path])
        return code, out.getvalue()

    def test_each_planted_leak_fails_and_is_not_echoed(self):
        for rule, text in PLANTED.items():
            code, out = self.run_check("prefix " + text + " suffix\n")
            self.assertEqual(code, 1, rule)
            self.assertIn(rule, out)
            self.assertNotIn(text, out, rule)

    def test_research_names_are_fine(self):
        code, out = self.run_check("research-1-1221 research-42\n")
        self.assertEqual(code, 0, out)
        self.assertEqual(out, "")

    def test_machine_and_address_rules(self):
        from unittest import mock

        with mock.patch.object(leakcheck.socket, "gethostname", return_value="zq-box"), \
                mock.patch.object(leakcheck.getpass, "getuser", return_value="zq-person"):
            self.assertIn("hostname", leakcheck.check_text("zq-box"))
            self.assertIn("username", leakcheck.check_text("zq-person"))
            self.assertIn("username", leakcheck.check_text('window.FLOW = {"label":"zq-person"};'))
        self.assertIn("0x-address", leakcheck.check_text("0x6D2B79F5ab"))
        self.assertIn("key-shape", leakcheck.check_text('"password":"secret123456"'))
        self.assertIn("key-shape", leakcheck.check_text('"client_secret":"secret123456"'))

    def test_a_shape_split_over_lines_still_fails(self):
        code, out = self.run_check("first\ntotal $\n2500\n")
        self.assertEqual(code, 1, out)
        self.assertIn(":2: money", out)

    def test_replay_output_is_covered(self):
        """A private name and a path planted in a built replay.js both fail."""
        fixture = ('window.REPLAY = {"as_of":"2015-12-26T02:17:42Z","days":["2015-09-28"],'
                   '"teams":["hidden-paper-1221"],"kinds":[],"groups":[],"kind_days":[[]],'
                   '"links":[],"usage":[[0,"/home/planted/private/telemetry.db",1,2,3]]};\n')
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "replay.js")
            with open(path, "w", encoding="utf-8") as fh:
                fh.write(fixture)
            rules = {rule for _line, rule in leakcheck.check_replay(path)}
        self.assertIn("name", rules)
        self.assertIn("home-path", rules)

    def test_missing_path_fails(self):
        self.assertEqual(leakcheck.main(["missing-file.js"]), 1)


if __name__ == "__main__":
    unittest.main()


def test_page_words_still_flag_data(monkeypatch):
    monkeypatch.setattr(leakcheck.getpass, "getuser", lambda: "max")
    monkeypatch.setattr(leakcheck.socket, "gethostname", lambda: "agents")
    assert leakcheck.find("by max\nby agents") == [(1, "username"), (2, "hostname")]
    assert leakcheck.check_text('window.FLOW = {"label":"max"};') == ["username"]


def test_pgp_key_blocks_and_escaped_slash_paths_are_caught():
    assert leakcheck.check_text("-----BEGIN PGP PRIVATE KEY BLOCK-----") == ["private-key"]
    assert leakcheck.check_text('{"cwd":"\\/home\\/alice\\/proj"}') == ["home-path"]


def test_only_the_whole_shipped_line_is_exempt(monkeypatch):
    monkeypatch.setattr(leakcheck.getpass, "getuser", lambda: "max")
    line = next(s for s in leakcheck.shipped_text().splitlines() if "max-width" in s)
    assert leakcheck.find(f"  {line}  \n{line} by max") == [(2, "username")]


def test_hex_braced_escapes_and_symlinked_folders_are_caught(tmp_path):
    assert leakcheck.check_text("alice\\x40corp.example") == ["email"]
    assert leakcheck.check_text("hid\\u{64}en") == ["name"]
    secret = tmp_path / "secret"
    secret.mkdir()
    (secret / "leak.txt").write_text("alice@corp.example\n")
    public = tmp_path / "public" / "data"
    public.mkdir(parents=True)
    (public / "link").symlink_to(secret)
    out = io.StringIO()
    with redirect_stdout(out):
        code = leakcheck.main([str(tmp_path / "public")])
    assert code == 1 and "link/leak.txt:1: email" in out.getvalue()
