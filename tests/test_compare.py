"""Fixture tests for flow.run() and compare.py: one as-of time, one number per channel, typical days."""
import json
import os
import sqlite3
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import compare  # noqa: E402
import extract  # noqa: E402
import flow  # noqa: E402
import test_extract as base  # noqa: E402
import tokens  # noqa: E402

AS_OF = "2015-12-24T12:00:00Z"


class RunTest(unittest.TestCase):
    def setUp(self):
        tree = base.Fixture()
        tree.setUp()
        self.addCleanup(tree.tearDown)
        self.out = os.path.join(tree.tmp.name, "out")
        self.data, self.flow, self.work = flow.run(tree.paths, self.out, AS_OF, os.path.join(tree.tmp.name, "names.json"))
        self.rows = {r["key"]: r for r in self.data["compare"]["rows"]}

    def test_every_file_has_the_same_as_of(self):
        self.assertEqual({self.data["as_of"], self.flow["as_of"], self.work["as_of"]}, {AS_OF})
        for name in ("data.js", "flow.js", "work.js", "COUNTS.md", "WORK.md"):
            with open(os.path.join(self.out, name)) as fh:
                self.assertIn(AS_OF, fh.read(), name)

    def test_one_number_per_channel(self):
        n = {c["key"]: c["n"] for c in self.flow["channels"]}
        for channel, key in (("bus", "messages_bus"), ("crss", "messages_send"), ("peer", "messages_peer"), ("queue", "agents_swarm")):
            self.assertEqual([self.rows[key][w]["n"] for w in ("before", "after")], n[channel][1:], channel)
        self.assertEqual(sum(m["bus"] for m in self.data["months"]), n["bus"][0])
        self.assertEqual({s["key"]: s["n"] for s in self.flow["surfaces"] if s["key"] in n}, n)
        stats = {row[0]: row[1] for s in self.work["sections"] for row in s["stats"]}
        self.assertEqual(stats["Bus messages"], str(n["bus"][0]))

    def test_shares_and_totals(self):
        rows, windows = self.rows, self.data["compare"]["windows"]
        self.assertEqual([w["days"] for w in windows], [10, 9.5])
        self.assertIsNone(rows["jobs_unusable"]["before"])  # no telemetry that early
        # of six jobs only the queued one never gave a usable result; a later unusable retry does not undo one
        self.assertEqual(rows["jobs_unusable"]["after"], {"percent": 16.7, "n": 6})
        self.assertEqual({k: rows["attempts_unusable"]["after"][k] for k in ("percent", "n")}, {"percent": 28.6, "n": 7})
        self.assertEqual(rows["agents_total"]["after"]["n"],
                         sum(rows["agents_" + f]["after"]["n"] for f in ("claude", "codex", "swarm")))
        self.assertGreater(rows["review_share"]["after"]["percent"], 0)
        self.assertEqual(rows["landing_share"]["after"]["percent"], 0)
        self.assertEqual(rows["messages_bus"]["after"]["n"], 7)
        self.assertEqual(rows["bus_scripts"]["after"], {"percent": 0.0, "n": 7})
        self.assertTrue(4 <= len(self.data["compare"]["takeaways"]) <= 6)
        to_date = self.data["compare"]["to_date"]
        self.assertGreaterEqual(to_date["attempts_unusable"]["n"], rows["attempts_unusable"]["after"]["n"])
        with open(os.path.join(self.out, "COUNTS.md")) as fh:
            self.assertIn("## Comparison", fh.read())


class OneListTest(unittest.TestCase):
    def test_a_team_outside_one_periods_top_ten_still_has_its_share_there(self):
        early = {"t%02d" % i: 20 - i for i in range(12)}  # "late" is twelfth or lower before
        early.update(late=1)
        late = dict(early, late=100)
        periods, tallies = [], []
        for parts in (early, late):
            tallies.append({"by_role": {}, "by_model": {}, "by_team": parts})
            periods.append({"by_role": [], "by_model": [], "by_team": tokens._percent(parts, 10)})
        tokens._one_list(periods, tallies)
        before, after = ({r["label"]: r["percent"] for r in p["by_team"]} for p in periods)
        self.assertEqual(set(before), set(after))
        self.assertEqual(before["late"], round(100.0 / sum(early.values()), 1))
        self.assertEqual(tokens._percent({"a": 1}, None, {"b"})[-1], {"label": "b", "percent": 0.0})


class DailyTest(unittest.TestCase):
    """The article's data and the replay count the same runs and jobs on the same UTC days."""

    def setUp(self):
        tree = base.Fixture()
        tree.setUp()
        self.addCleanup(tree.tearDown)
        db = sqlite3.connect(os.path.join(tree.paths["swarm"], "telemetry.db"))
        # first tried on a Sunday, finished by a retry on the Monday: one job, on the Sunday
        db.executemany("INSERT INTO jobs (id,job,repo,brief_type,kind,ok,success,started,ended,lane)"
                       " VALUES (?,?,'alpha-repo','build','work',?,?,?,?,'deepseek')", [
                           ("n|1", "night", 0, 0, "2015-12-20T23:50Z", "2015-12-20T23:55Z"),
                           ("n|2", "night-cont", 1, 1, "2015-12-21T00:05Z", "2015-12-21T00:10Z")])
        db.commit()
        db.close()
        out = os.path.join(tree.tmp.name, "out")
        self.data, _flow, _work = flow.run(tree.paths, out, AS_OF, os.path.join(tree.tmp.name, "names.json"))
        with open(os.path.join(out, "replay.js")) as fh:
            self.replay = json.loads(fh.read().split("=", 1)[1].strip().rstrip(";"))
        self.daily = self.data["compare"]["daily"]

    def test_totals_agree_on_every_day(self):
        days, article = self.replay["days"], self.daily
        started = {}
        for group in self.replay["groups"]:
            for day, n in group["s"]:
                started[days[day]] = started.get(days[day], 0) + n
        self.assertEqual((article["days"][0], article["days"][-1], len(article["days"])), ("2015-12-05", "2015-12-24", 20))
        self.assertTrue(started)
        for i, day in enumerate(article["days"]):
            ours = article["claude"][i] + article["codex"][i] + article["queue"][i]
            self.assertEqual(ours, started.get(day, 0), day)
            self.assertEqual(ours, sum(self.replay["kind_days"][days.index(day)]), day)
        weeks = {}
        for day, row in zip(days, self.replay["kind_days"]):
            monday = extract.monday_of(extract.parse_iso(day + "T12:00:00Z"))
            weeks[monday] = weeks.get(monday, 0) + sum(row)
        self.assertEqual({w["monday"]: w["count"] for w in self.data["weeks"] if w["monday"] >= days[0]},
                         {monday: n for monday, n in weeks.items() if n})

    def test_a_job_counts_on_the_day_it_started(self):
        queue = dict(zip(self.daily["days"], self.daily["queue"]))
        self.assertEqual((queue["2015-12-20"], queue["2015-12-21"]), (1, 0))

    def test_bus_messages_split_by_sender(self):
        bus = [r for r in self.data["compare"]["rows"] if r["key"] == "messages_bus"][0]
        self.assertEqual(sum(self.daily["bus_automated"]) + sum(self.daily["bus_other"]),
                         bus["before"]["n"] + bus["after"]["n"])
        at = extract.parse_iso("2015-12-18T12:00Z")
        got = compare.by_day({"claude": {}, "codex": {}, "swarm": {}},
                             [("cron-x", "a", at), ("chatgpt", "a", at)], compare.spans(extract.parse_iso(AS_OF)))
        i = got["days"].index("2015-12-18")
        self.assertEqual((got["bus_automated"][i], got["bus_other"][i]),
                         (int(extract.bus_party("cron-x") == "script"), 1 + int(extract.bus_party("cron-x") != "script")))


class TypicalDayTest(unittest.TestCase):
    LO, HI = extract.parse_iso("2015-12-05T00:00Z"), extract.parse_iso("2015-12-08T12:00Z")

    def test_one_busy_day_does_not_make_a_typical_day(self):
        row = compare.typical({"2015-12-04": 9, "2015-12-05": 10, "2015-12-06": 900, "2015-12-08": 30}, self.LO, self.HI)
        # three full days (10, 900, 0) and half of a fourth
        self.assertEqual((row["n"], row["days"], row["per_day"], row["mean"]), (940, 3.5, 10, 268.57))
        self.assertIsNone(compare.typical({}, self.HI, self.HI))

    def test_words(self):
        early, late = {"per_day": 76.5, "low": 60, "high": 120}, {"per_day": 88}
        self.assertEqual(compare.moved(early, late), "76 before, 88 after")
        self.assertEqual(compare.moved(early, {"per_day": 0.5}), "76 before, 0.5 after")

    def test_records_that_begin_in_an_afternoon_count_from_the_next_day(self):
        self.assertEqual([extract.since_day(extract.parse_iso(t)) for t in ("2015-12-17T23:25Z", "2015-12-18T03:00Z")], ["2015-12-18"] * 2)

    def test_a_send_that_left_a_copy_on_the_bus_is_one_message(self):
        months, at = [{"month": "2015-12"}], extract.parse_iso("2015-12-18T00:00Z")
        days = {("bus", ""): {"2015-12-18": 5, "2015-11-30": 9}, ("crss", "out"): {"2015-12-18": 2}, ("peer", "out"): {"2015-12-01": 1}}
        compare.fill_months(months, days, [("a", "b", at, True, True), ("a", "b", at, False, False)])
        self.assertEqual(months, [{"month": "2015-12", "bus": 5, "crss": 2, "direct": 1, "messages": 7}])


if __name__ == "__main__":
    unittest.main()
