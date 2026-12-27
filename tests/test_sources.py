"""Fixture tests for the small readers: queue log, job types, repositories, REPL scripts, surfaces and tokens."""
import json
import os
import sqlite3
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import extract  # noqa: E402
import jobtype  # noqa: E402
import queuelog  # noqa: E402
import repl  # noqa: E402
import surfaces  # noqa: E402
import tokens  # noqa: E402
from repos import NONE, UNKNOWN, Repos  # noqa: E402

NOW = extract.parse_iso("2015-12-24T12:00Z")
DAY = 86400


def write(path, text):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "wb") as fh:
        fh.write(text if isinstance(text, bytes) else text.encode())


class TempDir(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = tmp.name

    def path(self, *parts):
        return os.path.join(self.dir, *parts)


class QueueLogTest(TempDir):
    def test_days_are_counted_back_from_the_first_dated_line(self):
        write(self.path("STATUS.tsv"), "\n".join((
            "23:50Z\tfree\ta\tok", "00:10Z\tfree\tb\tok\tmodel=x/y-1", "00:05Z\tfree\tc\tok",  # five minutes out of order
            "09:00Z\tfree\td\tstart", "2015-12-18T00:01Z\tfree\te\tok", "12:00Z\tfree\tf\tok", "noise")))
        self.assertEqual([(r[0], r[2], r[4]) for r in queuelog.read_status(self.dir)], [
            ("2015-12-16T23:50Z", "a", ""), ("2015-12-17T00:10Z", "b", "x/y-1"), ("2015-12-17T00:05Z", "c", ""),
            ("2015-12-17T09:00Z", "d", ""), ("2015-12-18T00:01Z", "e", "")])
        write(self.path("STATUS.tsv"), "23:50Z\tfree\ta\tok")  # no date anywhere: nothing can be dated
        self.assertEqual(queuelog.read_status(self.dir), [])

    def test_retries_belong_to_their_job(self):
        self.assertEqual([queuelog.base_job(j) for j in ("a-cont", "a-retry2-cont", "a-continued")], ["a", "a", "a-continued"])

    def test_a_build_the_queue_took_for_a_review_is_judged_by_its_commits(self):
        write(self.path("done", "fix-a.md"), "cwd: /x\n\nReview finding 3 said the clock drifts. Fix it.\n")
        write(self.path("STATUS.tsv"), "\n".join("%s\tfree\t%s\tok\t%s" % row for row in (
            ("2015-12-23T02:00Z", "fix-a", "commits=2 sha=abc"), ("04:00Z", "fix-a-retry", "commits=0"), ("05:00Z", "rv-b", "commits=1"),
            ("06:00Z", "split-c", "no-change"))) + "\n06:00Z\tfree\tsplit-c\tsplit-done\tqueued c-s1 c-s2\n")
        conn = sqlite3.connect(self.path("telemetry.db"))
        cols = "id,job,brief_id,lane,model_key,repo,brief_type,caller,session_ids,started,ended,dur_s,fail_cause,base_sha,head_sha,ok,success"
        conn.execute("create table jobs (%s)" % cols)
        conn.executemany("insert into jobs (id,job,lane,brief_type,started,ended,ok,success) values (?,?,'free','review',?,?,1,0)", [
            ("1", "fix-a", "2015-12-23T01:00Z", "2015-12-23T02:00Z"), ("2", "fix-a-retry", "2015-12-23T03:00Z", "2015-12-23T04:00Z"),
            ("3", "rv-b", "2015-12-23T04:30Z", "2015-12-23T05:00Z"), ("4", "split-c", "2015-12-23T05:30Z", "2015-12-23T06:00Z"),
            ("5", "late", "2015-12-24T11:00Z", "2015-12-24T13:00Z")])
        conn.commit()
        conn.close()
        tries = extract.read_attempts(self.dir, queuelog.scan_briefs(self.dir), NOW)
        self.assertEqual([(r["base"], r["type"], r["usable"]) for r in tries],
                         [("fix-a", "build", True), ("fix-a", "build", False), ("rv-b", "review", False), ("split-c", "plan", True)])
        self.assertEqual(extract.read_attempts(self.path("none"), {}, NOW), [])


class JobTypeTest(unittest.TestCase):
    def test_the_names_the_queue_gives_its_own_jobs(self):
        for job, kind in (("rv7-fix-clock", "review"), ("RVB-1224-a", "review"), ("rb2-fix-clock", "land"), ("land-fix-clock", "land"),
                          ("draft-next", "plan"), ("fix-land-timer", ""), ("review-page", "")):
            self.assertEqual(jobtype.named(job), kind, job)

    def test_how_a_brief_opens(self):
        for text, kind in (
                ("cwd: /x\nlane: any\n\n# Task\nFix the clock.", "build"), ("Review the diff on lane/fix-clock.", "review"),
                ("Goal: a quick adversarial review of the parser", "review"), ("Review finding 3 said the clock drifts. Fix it.", "build"),
                ("Rebase lane/fix-clock onto main.", "land"), ("This branch no longer merges. Sort it out.", "land"),
                ("Plan only: how should the clock move", "plan"), ("Read-only task. List every caller.", "scan"),
                ("Count the callers. Write your findings to OUT.md.", "scan"), ("Fix the clock. If it runs, say so and change nothing.", "build"),
                ("Do these 2 briefs in order.\n## 1. rb-x\nRebase lane/x onto main.\n## 2. y\nFix y.", "land"), ("cwd: /x\n", "")):
            self.assertEqual(jobtype.asked(text), kind, text)


    def test_a_batch_goes_by_its_first_part_not_a_later_one(self):
        text = ("Do these 2 briefs in order. Each section is independent.\n\n"
                "## 1. build-x\nFix the clock.\n\n## 2. scan-y\nRead-only task: list every caller.\n")
        self.assertEqual(jobtype.asked(text), "build")
        text = text.replace("## 2. scan-y", "## Part 2").replace("Read-only task: list every caller.", "Rebase lane/x onto main.")
        self.assertEqual(jobtype.asked(text), "build")


class ReposTest(TempDir):
    def git(self, repo, *args):
        return subprocess.run(["git", "-C", self.path(repo), "-c", "user.name=x", "-c", "user.email=x@example.test", *args],
                              check=True, capture_output=True, text=True).stdout.strip()

    def test_names_come_from_git_and_nothing_is_guessed(self):
        app, main = self.path("workspace/app"), self.path("workspace/main")
        job = self.path("swarm/work/job-2")
        nested = os.path.join(job, "example")
        for repo in (app, main, job, nested):
            os.makedirs(repo)
            self.git(repo, "init", "-q", "-b", "main")
            self.git(repo, "commit", "-q", "--allow-empty", "-m", repo)
        self.git(app, "branch", "lane/job-1-swarm")
        self.git(app, "worktree", "add", "-q", self.path("elsewhere"), "-b", "side")
        self.git(main, "config", "remote.origin.url", "https://github.com/someone/Real-Name.git")
        os.makedirs(self.path("workspace/app/deep/er"))
        os.makedirs(self.path("plain"))
        book = Repos(self.dir)
        for folder, name in ((app + "/deep/er", "app"), (self.path("elsewhere"), "app"), (main, "Real-Name"),
                             (job, UNKNOWN), (nested, "example"),
                             (self.path("plain"), NONE), (self.path("gone"), UNKNOWN), ("", UNKNOWN),
                             ("/x/.codex/worktrees/ab12/app", "app"), ("/x/swarm/work/job-1", UNKNOWN)):
            self.assertEqual(book.of_folder(folder), name, folder)
        self.assertEqual(book.of_folder(self.path("gone"), "https://github.com/someone/real-name"), "Real-Name")
        head = self.git(app, "rev-parse", "HEAD")
        self.assertEqual(book.of_commits({head, "0" * 40}), {head: "app"})
        self.assertEqual(book.of_branches(), {"job-1": "app"})
        self.assertEqual(book.of_job({"repo": "", "cwd": self.path("gone")}, "app"), "app")
        self.assertEqual(book.of_job({"repo": "main"}, "app"), "Real-Name")
        self.assertEqual(book.of_job({}, "never-seen"), UNKNOWN)


class ReplTest(unittest.TestCase):
    def check(self, code, *want, env=None):
        code = code.replace("~", chr(96))  # a tilde stands for a backtick here
        self.assertEqual(repl.commands(code, {} if env is None else env), list(want))

    def test_commands_inside_a_script(self):
        env = {}
        self.check("const who = 'bob'; await $~crss send ${who} 'hi there'~.nothrow()", "crss send bob 'hi there'", env=env)
        self.check("await $~crss send ${who} again~", "crss send bob again", env=env)  # a constant lasts between calls
        self.check("await tools.Bash({command: 'crss send amy hi'})", "crss send amy hi")
        self.check("for (const n of ['a', 'b']) await $~crss send ${n} go~", "crss send a go", "crss send b go")
        # what a script computes is never guessed, and text it only prints is no command
        self.check("await $~crss send ${pick()} go~", "crss send $JS_VALUE go")
        self.check("log('crss send bob hi') // $~crss send bob hi~")

    def test_files_a_script_writes(self):
        wrote = {}
        repl.commands("await write('/x/m.txt', 'the ' + 'message')", {}, wrote.__setitem__)
        self.assertEqual(wrote, {"/x/m.txt": "the message"})


class SurfacesTest(TempDir):
    def test_a_job_that_left_commits_counts_once(self):
        tries = [{"base": job, "at": NOW + days * DAY, "base_sha": base, "head_sha": head} for job, days, base, head in (
            ("a", -2, "1", "2"), ("a", -1, "2", "3"), ("b", -1, "2", "2"), ("c", -1, None, "2"))]
        self.assertEqual(surfaces.branches_left(tries), {"2015-12-23": 1})

    def test_a_date_without_a_record_is_left_out_and_said(self):
        write(self.path("swarm/STATUS.tsv"), "2015-12-15T03:07Z\tfree\ta\tok")
        rows, notes = surfaces.timeline({"home": self.dir, "swarm": self.path("swarm")}, NOW)
        self.assertEqual([(r["date"], r["label"]) for r in rows], [("2015-12-15", surfaces.FIRST_JOB)])
        self.assertEqual(len(notes), len(surfaces.EVENTS))


class TokensTest(TempDir):
    def line(self, mid, out, model="claude-sonnet-5-6", advice=()):
        usage = {"input_tokens": 100, "cache_read_input_tokens": 1000, "output_tokens": out,
                 "iterations": [{"type": "message", "output_tokens": out}] + [
                     {"type": "advisor_message", "model": m, "input_tokens": 0, "output_tokens": n} for m, n in advice]}
        return json.dumps({"type": "assistant", "timestamp": "2015-12-22T01:00:00.000Z",
                           "message": {"id": mid, "model": model, "usage": usage}}, separators=(",", ":"))

    def test_a_message_counts_once_with_its_advisor_calls(self):
        write(self.path("lead"), "\n".join([self.line("m1", 5), self.line("m1", 200), self.line("m9", 1, "<synthetic>")]))
        write(self.path("fork"), "\n".join([self.line("m1", 200), self.line("m2", 20, advice=[("claude-opus-5-6", 90)])]))
        rows = {p: tokens.scan_usage(self.path(p)) for p in ("lead", "fork")}
        once = tokens.requests(rows, ["lead", "fork"])
        self.assertEqual([(r[0], r[3][4], len(r[4])) for r in once], [("lead", 200, 0), ("fork", 20, 1)])
        got = tokens.shares(rows, ["lead", "fork"], {"lead": ("lead", "Lead", "s1"), "fork": ("sub", "Films", "s2")}, NOW)
        self.assertEqual([p["key"] for p in got["periods"]], ["after", "recent"])
        last = got["periods"][-1]
        # weights: m1 100 + 50 + 1000, m2 100 + 50 + 100, its advisor call 2 * 5 * 90
        self.assertEqual({r["label"]: r["percent"] for r in last["by_role"]},
                         {"Lead sessions": 50.0, "Advisor calls": 39.1, "Subagents": 10.9})
        self.assertEqual({r["label"]: r["percent"] for r in last["by_model"]}, {"Sonnet": 60.9, "Opus": 39.1})
        self.assertEqual(last["advisor_from"], [{"label": "Subagents", "percent": 100.0}])
        self.assertEqual((last["requests"], last["sessions"], got["unknown"]), (2, 2, 0))

    def call_line(self, mid, blocks, advice=()):
        usage = {"input_tokens": 0, "cache_read_input_tokens": 0, "output_tokens": 0,
                 "iterations": [{"type": "advisor_message", "model": "claude-opus-5-6",
                                 "input_tokens": 0, "output_tokens": n} for n in advice]}
        return json.dumps({"type": "assistant", "timestamp": "2015-12-22T01:00:00.000Z",
                           "message": {"id": mid, "model": "claude-sonnet-5-6", "usage": usage,
                                       "content": blocks}}, separators=(",", ":"))

    def test_advisor_tool_calls_without_usage_entries_are_estimated(self):
        lines = [self.call_line("r%d" % i, [{"type": "tool_use", "id": "rec%d" % i, "name": "advisor"}], [n])
                 for i, n in ((1, 10), (2, 20), (3, 30))]
        lines.append(self.call_line("miss", [{"type": "server_tool_use", "id": "est1", "name": "advisor"}]))
        lines.append(self.call_line("bad", [{"type": "server_tool_use", "id": "err1", "name": "advisor"},
                                           {"type": "advisor_tool_result", "tool_use_id": "err1",
                                            "content": {"type": "advisor_tool_result_error"}}]))
        write(self.path("a"), "\n".join(lines))
        got = tokens.shares({"a": tokens.scan_usage(self.path("a"))}, ["a"], {"a": ("lead", "Lead", "s")}, NOW)
        last = got["periods"][-1]
        self.assertEqual((last["advisor_recorded"], last["advisor_estimated"]), (3, 1))
        self.assertEqual({r["label"]: r["percent"] for r in last["by_role"]}, {"Advisor calls": 100.0})
        self.assertEqual(last["advisor_from"], [{"label": "Lead sessions", "percent": 100.0}])

    def test_a_model_without_a_known_weight_is_reported(self):
        write(self.path("a"), self.line("m1", 5, "other-1") + "\n" + self.line("m2", 5))
        got = tokens.shares({"a": tokens.scan_usage(self.path("a"))}, ["a"], {"a": ("lead", "Lead", "s")}, NOW)
        self.assertEqual(got["unknown"], 1)


if __name__ == "__main__":
    unittest.main()
