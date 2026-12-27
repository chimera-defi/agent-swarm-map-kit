"""Fixture tests for work.py: one end-to-end extract() on fake telemetry, briefs, bus and git."""
import os
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import extract  # noqa: E402
import work  # noqa: E402
from queuelog import scan_briefs  # noqa: E402
from repos import Repos  # noqa: E402

AGENT = "Co-Authored-By: Claude Sonnet 5.6 <noreply@anthropic.com>"
AS_OF, COMMITTED = "2015-12-22T00:00:00Z", "2015-12-20T00:00:00Z"


class MapCountTest(unittest.TestCase):
    def test_the_note_adds_up_and_names_log_jobs_only_when_there_are_some(self):
        self.assertEqual(work.map_count(14498, 514, 13984),
                         "The map counts 13,984 queue jobs: the 14,498 here, less 514 the queue never marked done.")
        self.assertEqual(work.map_count(10, 2, 11), "The map counts 11 queue jobs: the 10 here, less 2 the queue "
                         "never marked done, plus 3 older ones from log files.")


def git(repo, *args):
    return subprocess.run(["git", "-C", repo, *args], check=True, capture_output=True, text=True).stdout.strip()


def commit(repo, path, text, message, email="operator@example.test"):
    os.makedirs(os.path.dirname(os.path.join(repo, path)), exist_ok=True)
    with open(os.path.join(repo, path), "a") as fh:
        fh.write(text)
    git(repo, "add", ".")
    git(repo, "-c", "user.name=Someone", "-c", "user.email=" + email, "commit", "-m", message)


def merge(repo, branch, *extra):
    git(repo, "-c", "user.name=Example", "-c", "user.email=operator@example.test",
        "merge", "--no-ff", *extra, branch, "-m", "merge " + branch)


def cell(data, title, first):
    for s in data["sections"]:
        for t in s["tables"]:
            if t["title"] == title:
                return next(r for r in t["rows"] if r[0] in (first, first + " (so far)"))
    raise AssertionError(title)


class ExtractTest(unittest.TestCase):
    def setUp(self):
        cfg = tempfile.NamedTemporaryFile("w", delete=False)
        cfg.write("[user]\n\temail = operator@example.test\n")
        cfg.close()
        patch = mock.patch.dict(os.environ, {"GIT_CONFIG_GLOBAL": cfg.name, "GIT_COMMITTER_DATE": COMMITTED, "GIT_AUTHOR_DATE": COMMITTED})
        patch.start()
        work.operator_email.cache_clear()
        self.addCleanup(work.operator_email.cache_clear)
        self.addCleanup(patch.stop)
        self.addCleanup(os.unlink, cfg.name)

    def test_end_to_end(self):
        with tempfile.TemporaryDirectory() as d:
            ws = os.path.join(d, "workspace")
            repo = os.path.join(ws, "app")
            os.makedirs(repo)
            git(repo, "init", "-b", "main")
            commit(repo, "a.py", "1\n", "base, no agent")
            git(repo, "checkout", "-b", "side")
            commit(repo, "b.py", "1\n2\n", "feature\n\n" + AGENT + "\nCo-Authored-By: A Person <p@example.com>")
            commit(repo, "data/x.py", "1\n", "data\n\n" + AGENT)
            commit(repo, "run.log", "1\n", "log\n\n" + AGENT)
            git(repo, "checkout", "main")
            merge(repo, "side")
            head = git(repo, "rev-parse", "side")
            git(repo, "checkout", "-b", "upstream-sync")
            commit(repo, "up.py", "1\n" * 50, "theirs\n\n" + AGENT, email="someone@example.com")
            git(repo, "checkout", "main")
            merge(repo, "upstream-sync")
            # another repository imported whole: its lines are moved code, not written here
            other = os.path.join(d, "other")
            os.makedirs(other)
            git(other, "init", "-b", "main")
            commit(other, "moved.py", "1\n" * 90, "import\n\n" + AGENT)
            git(repo, "fetch", "-q", other, "main")
            merge(repo, "FETCH_HEAD", "--allow-unrelated-histories")
            git(ws, "clone", "-q", repo, os.path.join(ws, "app-clone"))

            swarm = os.path.join(d, "swarm")
            os.makedirs(os.path.join(swarm, "done"))
            for name, text in (("b1", "cwd: %s\ncampaign: camp-1\n\nSECRET_PROMPT\n" % repo),
                               ("b2", "cwd: /nowhere\n\ncampaign: not-a-header\n"), ("rv-2", "cwd: /nowhere\n\nHave a look.\n")):
                with open(os.path.join(swarm, "done", name + ".md"), "w") as fh:
                    fh.write(text)
            db = sqlite3.connect(os.path.join(swarm, "telemetry.db"))
            db.execute("create table jobs (id,job,brief_id,lane,repo,brief_type,started,ended,dur_s,ok,success,fail_cause,base_sha,head_sha,"
                       "model_key,caller,session_ids,queued,attempt_no)")
            db.execute("create table lands (brief_id, repo, ts)")
            for id_, job, kind, hour, ok, success, cause, base, tip in (
                    ("1", "b1", "build", "21T10", 0, None, "noop", None, None),
                    ("2", "b1-retry", "build", "21T11", 1, None, None, "x", head),  # on main, and nobody noted a landing in time
                    ("3", "b2", "build", "21T12", 1, None, None, None, None),
                    ("4", "rv-1", "review", "21T13", 1, None, None, None, None),
                    ("5", "rv-2", "review", "21T14", 1, 0, None, None, None),  # finished, wrote no verdict
                    ("6", "b3", "build", "21T15", 0, None, "quota", None, None),
                    ("7", "late", "build", "22T10", 1, 1, None, None, None)):  # after the as-of time
                at = "2015-12-%s:00Z" % hour
                db.execute("insert into jobs values (%s,null,null,null,null,null)" % ",".join("?" * 14),
                           (id_, job, job, "free", "app", kind, at, at, 60, ok, success, cause, base, tip))
            db.executemany("insert into lands values (?,'app',?)", [("b2", "2015-12-21T12:30Z"), ("b1", "2015-12-23T00:00Z")])
            db.commit()
            db.close()
            bus = os.path.join(d, "bus.db")
            db = sqlite3.connect(bus)
            db.execute("create table coordination_messages (sender,recipient,kind,summary,evidence_json,created_at)")
            for sender, to, kind in (("script", "client", "REPORT"), ("lead-1214", "peer", "REPORT"),
                                     ("lead-1221", "peer", "report"),
                                     ("bot-0x1234567890abcdef", "lead", "question")):
                db.execute("insert into coordination_messages values (?,?,?,?,?,?)",
                           (sender, to, kind, "SECRET_SUMMARY", "SECRET_EVIDENCE", "2015-12-21T10:00:00Z"))
            db.commit()
            db.close()

            briefs = scan_briefs(swarm)
            keep = {"briefs": briefs, "repos": Repos(d), "attempts": extract.read_attempts(swarm, briefs, extract.parse_iso(AS_OF))}
            days = {("crss", "out"): {"2015-12-21": 3, "2015-12-20": 2}, ("peer", "out"): {"2015-12-21": 1}}
            data = work.extract({"home": d, "swarm": swarm, "bus_db": bus}, keep, AS_OF, days)
            self.assertEqual(data["as_of"], AS_OF)
            self.assertNotIn("as_of_utc", data)

            # jobs, attempts, usable, ran with nothing to show, never finished, landed on record, median minutes
            self.assertEqual(cell(data, "By type", "build")[1:], ["3", "4", "66.7%", "0.0%", "33.3%", "33.3%", "1.0"])
            self.assertEqual(cell(data, "By type", "review")[1:], ["2", "2", "50.0%", "50.0%", "0.0%", "-", "1.0"])
            self.assertEqual(data["sections"][0]["stats"][1][1:], ["50.0%", "3 attempts, 0 hours"])
            note = data["sections"][0]["note"]
            self.assertIn("for 1 usable builds; git could check 1 of them, and 1 of those are on the main branch", note)
            self.assertIn("leaves out the 1 jobs the queue never marked done", note)
            self.assertEqual(cell(data, "Campaigns", "camp-1")[1:], ["1", "100.0%", "0.0%"])
            self.assertEqual(data["sections"][1]["stats"][0][1:], ["20.0%", "1 of 5"])
            week = cell(data, "Per week, newest first", "12-21")
            self.assertEqual(week[1:], ["4", "1", "2", "1", "3", "1"])
            self.assertEqual(cell(data, "Busiest pairs on the bus, last 7 days, scripts left out", "lead")[2], "2")
            self.assertEqual(cell(data, "Loudest scripts, last 7 days", "script")[1:], ["1", "25.0%"])
            # one landing of ours (2 source lines); the upstream merge, the import and the clone add nothing
            self.assertEqual(cell(data, "By repository, most landings first", "app")[1:], ["1", "2", "0"])
            self.assertEqual(cell(data, "By model, most landings first", "Claude Sonnet 5.6")[1], "1")
            self.assertEqual(cell(data, "Added lines, by the model family commits named", "Claude")[1:], ["-", "100.0%"])
            self.assertEqual([f["title"] for f in data["findings"]], [
                "Queue attempts with nothing usable", "Largest script feeds, last 7 days", "Few jobs name a campaign"])
            self.assertIn("1 were reviews and scans never asked for a verdict", data["findings"][0]["count_label"])

            work.write_outputs(data, d, os.path.join(d, "names.json"))
            for name in ("work.js", "WORK.md"):
                with open(os.path.join(d, name)) as fh:
                    text = fh.read()
                for bad in ("SECRET", d, "0x1234567890"):
                    self.assertNotIn(bad, text)
            with open(os.path.join(d, "work.js")) as fh:
                self.assertNotIn("findings", fh.read())
            with open(os.path.join(d, "WORK.md")) as fh:
                self.assertIn("## What to change next", fh.read())

    def test_unusable_split_buckets(self):
        with tempfile.TemporaryDirectory() as d:
            swarm = os.path.join(d, "swarm")
            os.makedirs(os.path.join(swarm, "done"))
            os.makedirs(os.path.join(swarm, "out"))
            for name, text in (("rv-1", "cwd: /nowhere\n\nHave a look.\n"),
                               ("rv-2", "cwd: /nowhere\n\nEnd with VERDICT.\n"),
                               ("rv-3", "cwd: /nowhere\n\nEnd with VERDICT.\n"),
                               ("rv-4", "cwd: /nowhere\n\nEnd with VERDICT.\n")):
                with open(os.path.join(swarm, "done", name + ".md"), "w") as fh:
                    fh.write(text)
            for name, text in (("rv-2.free.log", "Review complete \u2014 verdict **land**.\n"),
                               ("rv-3.free.log", "Nothing ran; no result.\n")):
                with open(os.path.join(swarm, "out", name), "w") as fh:
                    fh.write(text)
            db = sqlite3.connect(os.path.join(swarm, "telemetry.db"))
            db.execute("create table jobs (id,job,brief_id,lane,repo,brief_type,started,ended,dur_s,ok,success,fail_cause,base_sha,head_sha,"
                       "model_key,caller,session_ids)")
            db.execute("create table lands (brief_id, repo, ts)")
            rows = [
                ("1", "b-prov", "build", 0, None, "provider_error"),
                ("2", "b-quota", "build", 0, None, "quota"),
                ("3", "b-timeout", "build", 0, None, "timeout"),
                ("4", "b-other", "build", 0, None, "other"),
                ("5", "b-nothing", "build", 1, 0, None),
                ("6", "rv-1", "review", 1, 0, None),
                ("7", "rv-2", "review", 1, 0, None),
                ("8", "rv-3", "review", 1, 0, None),
                ("9", "rv-4", "review", 1, 0, None),
            ]
            for id_, job, kind, ok, success, cause in rows:
                at = "2015-12-21T10:00:00Z"
                db.execute("insert into jobs values (%s)" % ",".join("?" * 17),
                           (id_, job, job, "free", "app", kind, at, at, 60, ok, success, cause, None, None, None, None, None))
            db.commit()
            db.close()
            briefs = scan_briefs(swarm)
            now = extract.parse_iso(AS_OF)
            tries = extract.read_attempts(swarm, briefs, now)
            jobs = work.read_jobs(tries, os.path.join(swarm, "telemetry.db"), now, briefs, swarm)
            section = work.work_section(jobs, {"unmarked": 0, "checked": 0, "on_default": 0}, now)
            t = next(t for t in section["tables"] if t["title"] == "Unusable attempts by reason")
            got = {r[0]: int(r[1].replace(",", "")) for r in t["rows"]}
            self.assertEqual(got, {"Provider error": 1, "Quota or rate limit": 1, "Timeout": 1, "Other failure": 1,
                                   "Ran, nothing to show": 1, "Never asked for a verdict": 1,
                                   "Verdict present, unread": 1, "Typed review, no verdict matched": 1,
                                   "Not checkable": 1, "Total": 9})
            self.assertEqual(sum(v for k, v in got.items() if k != "Total"), got["Total"])


class RulesTest(unittest.TestCase):
    def test_source_paths(self):
        for p in ("src/main.py", "work.js", "index.html"):
            self.assertTrue(work.is_source(p), p)
        for p in ("data/x.py", "results/a.py", "a.log", "a.xml", "a.patch", "readme.md", "x.min.js", "uv.lock", "lib/three/three.core.js"):
            self.assertFalse(work.is_source(p), p)
        self.assertEqual(work.renamed("a/{b => c}/d.py"), "a/c/d.py")

    def test_lanes_weakest_first(self):
        def tries(lane, good, *fates):
            return [{"lane": lane, "type": "build", "usable": not f, "fate": f} for f in ("",) * good + fates]
        cols, rows = work.lane_rows(tries("a", 20) + tries("b", 15, *("Timeout",) * 4, work.RAN) + tries("c", 0, "Other"))
        self.assertEqual(rows, [["b", "build", "20", "75.0%", "1", "0", "0", "4", "0"], ["a", "build", "20", "100.0%"] + ["0"] * 5])
        self.assertEqual(len(cols), len(rows[0]))

    def test_model_families(self):
        for model, name in (("Claude Opus 5.6", "Claude"), ("DeepSeek V4.1 Flash", "DeepSeek"), ("GPT example", "Codex and GPT"),
                            ("Fireworks Auto", "Fireworks router, model not named"), ("Devin", "Others")):
            self.assertEqual(work.family(model), name, model)

    def test_token_findings_need_a_number(self):
        shares = {"periods": [
            {"key": "after", "label": "12-15 to 12-24", "by_role": [{"label": "Advisor calls", "percent": 16.7}],
             "by_team": [{"label": "Example team", "percent": 30.1}],
             "advisor_from": [{"label": "Subagents", "percent": 50.4}, {"label": "Workflow subagents", "percent": 21.9}]},
            {"key": "recent", "label": "since 12-21", "by_role": [], "by_team": [], "advisor_from": []}]}
        self.assertEqual([f["count_label"] for f in work.token_findings(shares)],  # the period of the page's bars, largest first
                         ["16.7% of Claude tokens, 12-15 to 12-24, weighted by list price; 72% of that was asked by subagents"])
        self.assertEqual(work.token_findings(None), [])


class QueueTimingTest(unittest.TestCase):
    def test_wait_and_requesters(self):
        with tempfile.TemporaryDirectory() as d:
            db = os.path.join(d, "telemetry.db")
            conn = sqlite3.connect(db)
            conn.execute("create table jobs (id text, queued text, started text, brief_type text, caller text, attempt_no int)")
            rows = [("a", "2015-12-21T10:00Z", "2015-12-21T10:30Z", "build", "queue-team", 1),  # 30 min, first attempt
                    ("b", "2015-12-22T10:00Z", "2015-12-22T10:10Z", "review", "", 1),           # 10 min, no caller
                    ("c", "2015-12-22T11:00Z", "2015-12-22T12:30Z", "build", "queue-team", 1),  # 90 min, over an hour
                    ("d", "2015-12-22T11:00Z", "2015-12-22T11:05Z", "build", "queue-team", 2),  # retry, left out
                    ("e", "2015-12-23T09:00Z", None, "build", "x", 1)]                          # never started
            conn.executemany("insert into jobs values (?,?,?,?,?,?)", rows)
            conn.commit()
            conn.close()
            sec = work.queue_section(db, work.ex.parse_iso("2015-12-24T00:00Z"))
        stats = {s[0]: s for s in sec["stats"]}
        self.assertEqual(stats["First attempts"][1], "3")
        self.assertEqual(stats["Median wait"][1], "30.0 min")
        by_day = {r[0]: r for r in sec["tables"][0]["rows"]}
        self.assertEqual(by_day["2015-12-22"][1], "50.0")
        req = {r[0]: r[1] for r in sec["tables"][2]["rows"]}
        self.assertEqual(req, {"not recorded": "1", "Example team": "2"})  # queue-team is the swarm team
        self.assertIn("2015-12-21", [r[0] for r in sec["tables"][1]["rows"]])  # waits are counted from every day


if __name__ == "__main__":
    unittest.main()
