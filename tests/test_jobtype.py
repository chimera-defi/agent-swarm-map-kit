"""Prompt-shape rules for agents whose job type was not recorded."""
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import kinds  # noqa: E402


class PromptJobTest(unittest.TestCase):
    def test_review(self):
        self.assertEqual(kinds.prompt_job(
            "Review the diff in this repo. Read-only; do not edit. List findings by severity."), "review")

    def test_build(self):
        self.assertEqual(kinds.prompt_job(
            "Build worker: fix the parser bug in app.py and add a regression test."), "build")

    def test_scan(self):
        self.assertEqual(kinds.prompt_job(
            "Read-only audit of the cache layout; change nothing and write findings to report.md."), "scan")

    def test_plan(self):
        self.assertEqual(kinds.prompt_job(
            "Write a proposal only, no code and no file edits, for the next release."), "plan")

    def test_ambiguous_stays_unrecorded(self):
        self.assertEqual(kinds.prompt_job("Reply ok."), "")
        self.assertEqual(kinds.prompt_job("Continue on this branch and read your prior commit."), "")


if __name__ == "__main__":
    unittest.main()
