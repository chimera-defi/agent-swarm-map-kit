"""Fixture tests for flow.py and calls.py: grouping, channel counts, periods, masking."""
import json
import os
import sqlite3
import sys
import tempfile
import textwrap
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import calls  # noqa: E402
import flow  # noqa: E402
import kinds  # noqa: E402
import teams  # noqa: E402
import test_extract as base  # noqa: E402
from repos import Repos  # noqa: E402

SID = "77777777-7777-7777-7777-777777777777"
TS = "2015-12-18T04:00:00.000Z"


def call(uid, name, inp, ts=TS, sid=SID):
    return json.dumps({"type": "assistant", "uuid": "r-" + uid, "timestamp": ts, "sessionId": sid,
                       "cwd": "/tmp/sessions/studio-coach-1218",
                       "message": {"role": "assistant", "content": [
                           {"type": "tool_use", "id": "toolu_" + uid, "name": name, "input": inp}]}}, separators=(",", ":"))


class ClassifyTest(unittest.TestCase):
    def check(self, name, inp, *want):
        self.assertEqual(calls.classify_call(name, inp), set(want), (name, inp))

    def test_channels(self):
        mem_in, mem_out = ("memory", "in", ""), ("memory", "out", "")
        self.check("Read", {"file_path": "/x/CLAUDE.md"}, mem_in)
        self.check("Edit", {"file_path": "/x/memory/a/note.md"}, mem_out)
        self.check("Read", {"file_path": "/x/src/main.py"})
        self.check("Bash", {"command": "cd /x && sed -n 1,9p AGENTS.md"}, mem_in)
        self.check("Bash", {"command": "sed -i s/a/b/ AGENTS.md"}, mem_out)
        self.check("Bash", {"command": "echo hi >> /x/task-list/ASKS.md"}, ("ledger", "out", ""))
        self.check("Bash", {"command": "cat /x/task-list/swarm/STATS.md"})
        self.check("Bash", {"command": "cat > b.md <<'E'\ncat AGENTS.md\nE\nswarm add b.md --id x"}, ("queue", "out", ""))
        self.check("Bash", {"command": "rg -n 'swarm add ' docs"})
        for name, key in (("Bash", "command"), ("REPL", "code")):  # extract.py counts these
            self.check(name, {key: "crss send a hi"})
        self.check("exec", 'await tools.exec_command({cmd:"crss send a hi"})', ("crss", "out", ""))
        self.check("apply_patch", "*** Begin Patch\n*** Update File: /x/MEMORY.md\n", mem_out)
        self.check("mcp__codex_apps__github__get_pr", {}, ("mcp", "out", "github"))
        self.check("mcp__ccd_turn__update_plan", {})
        self.check("REPL", {"code": "await mcp__claude_docs__search({})"}, ("mcp", "out", "claude_docs"))
        self.check("Agent", {}, ("agents", "out", ""))
        self.check("SendMessage", {}, ("peer", "out", ""))


    def test_a_scripts_logged_calls_stand_for_it(self):
        def row(uid, name, inp, **extra):
            return json.dumps(dict({"type": "assistant", "timestamp": TS, "message": {"id": "m1", "content": [
                {"type": "tool_use", "id": uid, "name": name, "input": inp}]}}, **extra), separators=(",", ":"))

        def counted(*rows):
            return [(name, calls.classify_call(name, inp)) for _id, _ts, name, inp in calls.tool_calls("\n".join(rows).encode())]
        code, queue = {"code": "await $`swarm add b.md --id x`"}, {("queue", "out", "")}
        script = row("toolu_1", "REPL", code)
        self.assertEqual(counted(script, row("repl_1", "Bash", {"command": "swarm add b.md --id x"}, isVirtual=True)), [("Bash", queue)])
        self.assertEqual(counted(script), [("REPL", queue)])  # no logged call: read from its text
        self.assertEqual(counted(script, row("repl_2", "REPL", code, isVirtual=True)), [("REPL", queue)])  # an error's copy


class LabelTest(unittest.TestCase):
    def test_channel_names_fit_two_lines_on_a_phone(self):
        room = [8, 15] + [12] * (len(flow.CHANNELS) - 3) + [9]  # characters; the first and last stand at the edge
        for width, (_key, label, *_rest) in zip(room, flow.CHANNELS):
            self.assertLessEqual(max(map(len, textwrap.wrap(label, width))), width, label)
            self.assertLessEqual(len(textwrap.wrap(label, width)), 2, label)


class FlowTest(unittest.TestCase):
    def setUp(self):
        tree = base.Fixture()
        tree.setUp()
        self.addCleanup(tree.doCleanups)
        self.addCleanup(tree.tearDown)
        self.paths = tree.paths
        folder = os.path.join(self.paths["claude_projects"], "-studio")
        turn = json.dumps({"type": "user", "message": {"role": "user", "content": "from the app"},
                           "origin": {"kind": "human"}, "entrypoint": "cli", "queueSkipSlashCommands": True,
                           "sessionId": SID, "cwd": "/tmp", "uuid": "h1", "timestamp": TS}, separators=(",", ":"))
        lines = [call("1", "Read", {"file_path": "/x/CLAUDE.md"}),
                 call("2", "Bash", {"command": "swarm add b.md --id x"}),
                 call("3", "Read", {"file_path": "/x/CLAUDE.md"}, "2015-12-10T04:00:00.000Z"),
                 call("4", "mcp__claude-in-chrome__computer", {}), turn]
        base.write(os.path.join(folder, SID + ".jsonl"), "\n".join(lines))
        fork = "88888888-8888-8888-8888-888888888888"  # a resumed copy adds nothing
        base.write(os.path.join(folder, fork + ".jsonl"),
                   "\n".join([call("1", "Read", {"file_path": "/x/CLAUDE.md"}, sid=fork), turn]))
        self.data, _ = base.extract.extract(self.paths, keep := {}, "2015-12-24T12:00:00Z")
        self.keep, (self.flow, _days) = keep, flow.build(self.paths, self.data, keep)
        self.views = {v["key"]: {n["key"]: n for n in v["nodes"]} for v in self.flow["views"]}
        self.nodes = self.views["team"]

    def test_swarm_jobs_and_dates(self):
        for view in self.flow["views"]:
            for node in view["nodes"]:
                for rows, (_, _, start, end) in zip(node["swarms"], flow.PERIODS, strict=True):
                    for _, count, jobs, first, last in rows:
                        self.assertEqual(sum(jobs.values()), count)
                        self.assertTrue(start <= first <= last <= end)
        self.assertEqual(self.nodes["markets"]["swarms"][0][0][1:],
                         [3, {"build": 1, "chat": 1, "x-sub": 1}, "2015-12-18", "2015-12-18"])

    def test_counts_and_periods(self):
        n = self.nodes["studio"]
        self.assertEqual(n["agents"], [2, 0, 2])
        self.assertEqual(n["you"], [1, 0, 1])
        self.assertEqual(n["channels"]["memory"]["in"], [2, 1, 1])
        self.assertEqual(n["channels"]["queue"]["out"], [1, 0, 1])
        self.assertEqual(n["channels"]["mcp"]["parts"], {"Chrome browser": [1, 0, 1]})

    def test_agents_with_no_record_are_marked(self):
        for node in self.views["team"].values():
            self.assertTrue(all(0 <= u <= a for u, a in zip(node["unrecorded"], node["agents"], strict=True)))
        note = next(n for n in self.flow["notes"] if "with no record of their own work" in n)
        self.assertEqual(int(note.split()[0]), sum(n["unrecorded"][0] for n in self.views["team"].values()))

    def test_every_team_node_says_what_it_is(self):
        for key, node in self.views["team"].items():
            self.assertEqual(node["about"], teams.ABOUT.get(key) or node["about"])
            self.assertTrue(node["about"])

    def test_totals_add_up(self):
        def summed(rows):
            return [sum(col) for col in zip([0, 0, 0], *rows)]

        for view in self.flow["views"]:  # four groupings of the same agents and the same messages
            at = {"team": 0, "kind": 1, "job": 2, "repo": 4}[view["key"]]
            self.assertEqual(sum(n["agents"][0] for n in view["nodes"]), self.data["total"])
            for n in view["nodes"]:
                self.assertEqual(summed(c[3] for c in self.flow["cells"] if c[at] == n["key"]), n["agents"])
            for c in self.flow["channels"]:
                for d in ("out", "in"):
                    rows = [n["channels"].get(c["key"], {}).get(d, [0, 0, 0]) for n in view["nodes"]]
                    rows.append(view["unplaced"].get(c["key"], {}).get(d, [0, 0, 0]))
                    if c["key"] != "mcp":  # there the outside calls stand beside the number
                        rows += [o.get(d, [0, 0, 0]) for o in c["outside"]]
                    self.assertEqual(summed(rows), c[d], (view["key"], c["key"], d))
            self.assertEqual(self.flow["you"]["you"], summed(n["you"] for n in view["nodes"]))

    def test_kind_and_job_come_from_records(self):
        for model, kind in (("deepseek-v4.1-flash", "q-deepseek"), ("subq-savant-1.4", "q-subq"), ("claude-haiku-5-5", "q-claude"),
                            ("alias:auto", "q-unknown"), ("", "q-unknown"), ("gpt-5.6-example", "q-unknown")):
            self.assertEqual(kinds.model_kind(model), kind, model)
        for role, job in (("haiku-reviewer", "review"), ("builder", "build"), ("Explore", "scan"), ("Plan", "plan"),
                          ("general-purpose", "x-sub"), ("", "x-sub")):
            self.assertEqual(kinds.role_job(role), job, role)
        with tempfile.TemporaryDirectory() as d:
            sub = os.path.join(d, "sub.jsonl")
            base.write(os.path.join(d, "sub.meta.json"), '{"agentType":"builder"}')
            scans = {"lead": {"entry": "cli"}, "sdk": {"entry": "sdk-cli"}, sub: {}, "exec": {"role": "exec"},
                     "thread": {"role": "explorer", "sub": True}, "app": {"role": ""}}
            ids = dict(zip(scans, ("claude:lead", "claude:sdk", "claude-sub:s:sub", "codex:exec", "codex:thread", "codex:app")))
            nodes = {nid: {"family": nid[:nid.find(":")].split("-")[0]} for nid in ids.values()}
            nodes["swarmlog:x"] = {"family": "swarm", "label": "x", "what": "review", "model": "subq-savant-1.4"}
            nodes["swarm:y"] = {"family": "swarm", "label": "hidden-paper-y", "what": ""}
            ran = {"base": "y", "lane": "free", "model_key": "claude-haiku-5-5", "finished": 1, "usable": True}
            what, _models = kinds.classify(nodes, scans, ids, [ran])
        self.assertEqual(what["swarmlog:x"], ("q-subq", "review"))
        self.assertEqual(what["swarm:y"], ("q-claude", "x-queue"))  # by its id: the label may carry a masked place
        self.assertEqual([what[nid] for nid in ids.values()], [
            ("lead", "chat"), ("script", "x-script"), ("sub", "build"), ("codex", "x-script"), ("codex", "scan"), ("codex", "chat")])

    def test_queue_job_goes_with_its_caller_then_its_repository(self):
        nodes = {i: {"id": i, "family": f, "parent": p, "label": lb, "repo": repo, "folder": ""} for i, f, p, lb, repo in (
            ("claude:a", "claude", None, "studio-1", ""), ("swarm:x", "swarm", "claude:a", "x", "benchmark"),
            ("swarm:y", "swarm", None, "y", "benchmark"), ("swarm:z", "swarm", None, "z", teams.UNKNOWN))}
        home, _tail, how = teams.place_agents(nodes)
        self.assertEqual([home["swarm:" + k] for k in "xyz"], ["bench", "bench", "queue"])
        self.assertEqual(how, {"repository": 2, "none": 1})

        class Book(Repos):  # the caller's folder says nothing about where a job worked
            of_folder = staticmethod(lambda folder, url="": "home-repo")
        nodes["claude:a"]["at"] = ("/x", "")
        self.assertEqual([Book("/nowhere").of_agents(nodes)[i] for i in nodes], ["home-repo", "benchmark", "benchmark", teams.UNKNOWN])

    def test_small_repositories_share_a_key(self):
        names = ["app", "Big.One", "hidden-x", teams.NONE, teams.UNKNOWN]
        keys, labels = teams.repo_keys(names, [{"Big.One": 9, "app": 1, "hidden-x": 50}], top=1)
        self.assertEqual([keys[n] for n in names], ["tail", "r-big-one", "research", "home", teams.UNKNOWN])
        self.assertEqual((labels["r-big-one"], labels["tail"]), ("Big.One", "1 smaller repositories"))

    def test_research_is_named_after_what_the_view_groups(self):
        lead = next(nid for nid, n in self.keep["nodes"].items() if n["family"] == "claude" and not n["parent"])
        self.keep["repo"][lead] = self.keep["nodes"][lead]["label"] = "hidden-x"
        built, _days = flow.build(self.paths, self.data, self.keep)
        self.assertEqual({v["key"]: n["label"] for v in built["views"] for n in v["nodes"] if n["key"] == teams.RESEARCH},
                         {"team": "Research projects", "repo": "Research repositories"})

    def test_inside_the_biggest_teams(self):
        keys = {n["label"]: n["key"] for n in self.flow["views"][0]["nodes"]}
        self.assertTrue(self.flow["inside"])
        for team in self.flow["inside"]:
            self.assertNotIn(keys[team["label"]], ("tail", "oneshot", "queue", "general"))
            self.assertLessEqual(len(team["swarms"]), 5)
            self.assertLessEqual(sum(n for _label, n, _tones in team["swarms"]), team["agents"])
            for label, n, tones in team["swarms"]:
                self.assertEqual((len(tones), sum(tones)), (6, n), label)

    def test_inside_periods_and_readable_names(self):
        def per(tones):
            return [list(t) + [0] * (6 - len(t)) for t in tones]
        teams = {"nodes": [{"key": "team-a", "label": "Documentation", "agents": [6, 2, 4]},
                           {"key": "team-b", "label": "Research projects", "agents": [4, 2, 2]}]}
        mix = {
            ("team-a", "claude:1", "repo-one · Dec 14"): per([[1], [1], []]),
            ("team-a", "claude:2", "st"): per([[1], [1], []]),
            ("team-a", "claude:3", "ah-docs-1108-0004 · Nov 07"): per([[4], [], [4]]),
            ("team-a", "claude:4", "queue jobs in repo-one"): per([[1], [], [1]]),
            ("team-b", "claude:5", "other-repo"): per([[4], [2], [2]]),
        }
        teams["nodes"][0]["agents"] = [7, 2, 5]
        built = flow.inside(teams, mix)
        a = built[0]
        self.assertEqual((a["label"], a["agents"]), ("Documentation", 7))
        self.assertEqual([sum(s[1] for s in p["swarms"]) for p in a["periods"]], [7, 2, 5])
        self.assertNotEqual(a["periods"][1]["swarms"], a["periods"][2]["swarms"])
        self.assertEqual((a["agents"], a["swarms"]), (a["periods"][0]["agents"], a["periods"][0]["swarms"]))
        labels = [s[0] for p in a["periods"] for s in p["swarms"]]
        self.assertIn("Dec 14", labels)
        self.assertIn("lead session", labels)
        self.assertIn("queue jobs", labels)
        for label in labels:
            self.assertNotIn("ah-", label)
            self.assertNotIn("repo-one", label)
            self.assertNotIn("st", label.split())
        for label in [s[0] for p in built[1]["periods"] for s in p["swarms"]]:
            self.assertNotIn("ah_", label)

    def test_inside_keeps_swarms_that_read_the_same_apart(self):
        teams = {"nodes": [{"key": "t", "label": "Team", "agents": [5, 0, 0]}]}
        mix = {("t", "claude:%d" % i, "ab · Nov 04"): [[n], [0], [0]] for i, n in ((1, 3), (2, 2))}
        swarms = flow.inside(teams, mix)[0]["swarms"]
        self.assertEqual([s[:2] for s in swarms], [["lead session · Nov 04", 3], ["lead session · Nov 04", 2]])

    def test_mailboxes_outside_the_fleet(self):
        bus = next(c for c in self.flow["channels"] if c["key"] == "bus")
        beside = {o["label"]: o for o in bus["outside"]}
        self.assertEqual(beside["Client"]["out"], [1, 0, 1])
        self.assertEqual(beside["Other mailboxes"]["in"], [2, 0, 2])  # orphan-box

    def test_group_rules(self):
        for name, key in (("lead-1214", "lead"), ("queue-team", "swarm"), ("bench-team-1214", "bench"),
                          ("video-team-1214", "film"), ("docs-team", "docs"), ("hidden-paper", "research"), ("nothing", "")):
            self.assertEqual(flow.group_of(name), key, name)

    def test_written_file_is_masked(self):
        with tempfile.TemporaryDirectory() as d:
            self.flow["views"][0]["nodes"][0]["swarms"][0][0][0] = "hidden-paper-1221"
            flow.write_flow(self.flow, d, os.path.join(d, "map.json"))
            with open(os.path.join(d, "flow.js")) as fh:
                text = fh.read()
        self.assertTrue(text.startswith("window.FLOW = {") and text.endswith("};\n"))
        self.assertIn("research-1-1221", text)
        self.assertNotIn("hidden-paper", text)
        self.assertNotIn("/home/", text)
        self.assertNotIn("from the app", text)


if __name__ == "__main__":
    unittest.main()
