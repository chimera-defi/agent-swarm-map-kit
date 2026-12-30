"""Fixture tests for extract.py. Builds a tiny fake source tree (temp dir)
and checks counting, dedupe, folding, edges and the output contract."""
import json
import os
import re
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import extract  # noqa: E402


def claude_line(sid, cwd, ts, uuid, role="assistant"):
    return json.dumps({"parentUuid": None, "isSidechain": False,
                       "message": {"role": role, "content": []},
                       "type": role, "uuid": uuid, "timestamp": ts,
                       "sessionId": sid, "cwd": cwd}, separators=(",", ":"))


def claude_bash(sid, cwd, ts, uuid, cmd):
    return json.dumps({"parentUuid": None, "isSidechain": False,
                       "message": {"role": "assistant", "content": [
                           {"type": "tool_use", "id": "t-" + uuid, "name": "Bash",
                            "input": {"command": cmd}}]},
                       "type": "assistant", "uuid": uuid, "timestamp": ts,
                       "sessionId": sid, "cwd": cwd}, separators=(",", ":"))


def claude_human(sid, cwd, ts, uuid, text, entrypoint="cli"):
    return json.dumps({"type": "user", "message": {"role": "user", "content": text},
                       "origin": {"kind": "human"}, "entrypoint": entrypoint,
                       "sessionId": sid, "cwd": cwd, "uuid": uuid,
                       "timestamp": ts}, separators=(",", ":"))


class ScanClaudeTest(unittest.TestCase):
    def test_reply_found_in_any_field_order(self):
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, "a.jsonl")
            with open(p, "w") as fh:
                fh.write('{"uuid":"u","type":"assistant","message":{"role":"assistant"}}\n{"type":"assistant"}\n')
            self.assertEqual(extract.scan_claude(p)["weight"], 1)


def codex_meta(sid, cwd, originator="codex_exec"):
    return json.dumps({"timestamp": "2015-12-18T00:00:00.000Z", "type": "session_meta",
                       "payload": {"session_id": sid, "id": sid, "cwd": cwd, "originator": originator}},
                      separators=(",", ":"))


def codex_user(text, ts="2015-12-18T00:02:00.000Z"):
    return json.dumps({"timestamp": ts, "type": "response_item",
                       "payload": {"type": "message", "id": "u1", "role": "user",
                                   "content": [{"type": "input_text", "text": text}]}},
                      separators=(",", ":"))


def codex_msg(text):
    return json.dumps({"timestamp": "2015-12-18T00:01:00.000Z", "type": "response_item",
                       "payload": {"type": "message", "id": "m1", "role": "assistant",
                                   "content": [{"type": "output_text", "text": text}]}},
                      separators=(",", ":"))


def write(path, text):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w") as fh:
        fh.write(text + "\n")


class Fixture(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        r = self.tmp.name
        self.paths = {
            "home": r,
            "swarm": os.path.join(r, "swarm"),
            "claude_projects": os.path.join(r, "claude"),
            "codex_sessions": os.path.join(r, "codex/sessions"),
            "codex_archived": os.path.join(r, "codex/archived"),
            "bus_db": os.path.join(r, "bus/state.sqlite"),
            "wakes": os.path.join(r, "watch"),
            "pushes": os.path.join(r, "sent.jsonl"),
            "crss_json": os.path.join(r, "crss.json"),
            "cache": os.path.join(r, ".cache/transcripts.json"),
        }
        for d in ("swarm/done", "claude/-tmp-alpha", "codex/sessions", "codex/archived", "bus"):
            os.makedirs(os.path.join(r, d), exist_ok=True)

        # --- swarm jobs: myjob + myjob-cont fold to one node; queued skipped ---
        db = sqlite3.connect(os.path.join(self.paths["swarm"], "telemetry.db"))
        db.execute("""CREATE TABLE jobs (id TEXT, job TEXT, repo TEXT, brief_type TEXT, kind TEXT,
                      ok INTEGER, success INTEGER, started TEXT, ended TEXT, session_ids TEXT, lane TEXT, caller TEXT,
                      dur_s INTEGER DEFAULT 60, brief_id TEXT, fail_cause TEXT, model_key TEXT, base_sha TEXT, head_sha TEXT)""")
        db.execute("CREATE TABLE lands (brief_id TEXT, repo TEXT, ts TEXT)")
        db.executemany("INSERT INTO jobs (id,job,repo,brief_type,kind,ok,success,started,ended,session_ids,lane,caller)"
                       " VALUES (?,?,?,?,?,?,?,?,?,?,?,?)", [
            ("a|deepseek|1", "myjob", "alpha-repo", "build", "work", 1, 1,
             "2015-12-18T00:00Z", "2015-12-18T00:05Z", "ses_1", "deepseek", None),
            ("b|deepseek|2", "myjob-cont", "alpha-repo", "build", "work", 1, 0,
             "2015-12-18T00:06Z", "2015-12-18T00:10Z", None, "deepseek", None),
            ("c|free|3", "queued-job", "alpha-repo", "build", "work", 0, 0,
             "2015-12-18T00:11Z", "2015-12-18T00:12Z", None, "free", None),
            ("d|review|4", "rv-myjob", "alpha-repo", "review", "rv", 1, 1,
             "2015-12-18T00:13Z", "2015-12-18T00:15Z", None, "deepseek", None),
            ("e|caller|5", "called-job", "beta-repo", "build", "work", 1, 1,
             "2015-12-18T00:16Z", "2015-12-18T00:18Z", None, "deepseek", "ah_alpha-session"),
            ("g|caller|7", "folder-called", "beta-repo", "build", "work", 1, 1,
             "2015-12-18T00:21Z", "2015-12-18T00:22Z", None, "deepseek", "codexrepo"),
            ("f|caller|6", "orphan-called", "beta-repo", "build", "work", 1, 1,
             "2015-12-18T00:19Z", "2015-12-18T00:20Z", None, "deepseek", "no-such-session"),
        ])
        db.commit()
        db.close()

        # --- a job older than telemetry: its line has no date, the first line with one is a day later ---
        write(os.path.join(self.paths["swarm"], "STATUS.tsv"),
              "22:50Z\tfree\toldjob\tok\n2015-12-18T00:00Z\tdeepseek\tmyjob\tstart\n2015-12-18T00:05Z\tdeepseek\tmyjob\tok")

        # --- Claude: main + duplicate zst + subagent + no-reply + swarm/work fold ---
        sid = "11111111-1111-1111-1111-111111111111"
        main_lines = [
            claude_line(sid, "/tmp/alpha", "2015-12-18T01:00:00.000Z", "u1"),
            json.dumps({"type": "user", "message": {"role": "user", "content": "do it"},
                        "origin": {"kind": "human"}, "entrypoint": "cli",
                        "sessionId": sid, "cwd": "/tmp/alpha", "uuid": "u6",
                        "timestamp": "2015-12-18T01:01:00.000Z"}, separators=(",", ":")),
            json.dumps({"type": "user", "message": {"role": "user", "content": "meta"},
                        "origin": {"kind": "human"}, "isMeta": True, "entrypoint": "cli",
                        "sessionId": sid, "cwd": "/tmp/alpha", "uuid": "u7",
                        "timestamp": "2015-12-17T01:01:00.000Z"}, separators=(",", ":")),
            json.dumps({"type": "user", "message": {"role": "user", "content": "desk"},
                        "origin": {"kind": "human"}, "entrypoint": "claude-desktop",
                        "sessionId": sid, "cwd": "/tmp/alpha", "uuid": "u8",
                        "timestamp": "2015-11-20T01:01:00.000Z"}, separators=(",", ":")),
            json.dumps({"type": "user", "message": {"role": "user", "content": "done"},
                        "origin": {"kind": "task-notification"}, "entrypoint": "cli",
                        "sessionId": sid, "cwd": "/tmp/alpha", "uuid": "u9",
                        "timestamp": "2015-12-18T01:02:00.000Z"}, separators=(",", ":")),
            json.dumps({"type": "user", "message": {"role": "user", "content": "Wake (status): RED loop"},
                        "origin": {"kind": "human"}, "entrypoint": "cli",
                        "sessionId": sid, "cwd": "/tmp/alpha", "uuid": "u11",
                        "timestamp": "2015-12-18T01:03:00.000Z"}, separators=(",", ":")),
            json.dumps({"type": "user", "message": {"role": "user", "content": "I sent this from the app"},
                        "origin": {"kind": "human"}, "entrypoint": "cli", "queueSkipSlashCommands": True,
                        "sessionId": sid, "cwd": "/tmp/alpha", "uuid": "u12",
                        "timestamp": "2015-12-18T01:04:00.000Z"}, separators=(",", ":")),
            json.dumps({"type": "user", "message": {"role": "user", "content": "repeated phrase"},
                        "origin": {"kind": "human"}, "entrypoint": "cli",
                        "sessionId": sid, "cwd": "/tmp/alpha", "uuid": "u13",
                        "timestamp": "2015-12-18T01:05:00.000Z"}, separators=(",", ":")),
        ]
        write(os.path.join(self.paths["claude_projects"], "-tmp-alpha", sid + ".jsonl"),
              "\n".join(main_lines))
        write(os.path.join(self.paths["claude_projects"], "-tmp-alpha", sid + ".jsonl.zst"),
              claude_line(sid, "/tmp/alpha", "2015-12-18T01:00:00.000Z", "u1"))
        write(os.path.join(self.paths["claude_projects"], "-tmp-alpha", sid, "subagents", "agent-1.jsonl"),
              claude_line(sid, "/tmp/alpha", "2015-12-18T01:05:00.000Z", "u2"))
        write(os.path.join(self.paths["claude_projects"], "-tmp-alpha", "22222222-2222-2222-2222-222222222222.jsonl"),
              claude_line("22222222-2222-2222-2222-222222222222", "/tmp/alpha",
                          "2015-12-18T01:06:00.000Z", "u3", role="user"))
        write(os.path.join(self.paths["claude_projects"], "-tmp-folded", "33333333-3333-3333-3333-333333333333.jsonl"),
              claude_line("33333333-3333-3333-3333-333333333333",
                          "/tmp/jobs/swarm/work/myjob",
                          "2015-12-18T01:07:00.000Z", "u4"))

        # --- Codex: one session with a reply ---
        write(os.path.join(self.paths["codex_sessions"], "rollout-x.jsonl"),
              "\n".join([codex_meta("44444444-4444-4444-4444-444444444444", "/tmp/codexrepo"),
                          codex_user("# AGENTS.md instructions for /tmp/codexrepo"),
                          codex_user("please fix it"), codex_msg("hi")]))

        # a subagent thread shares session_id with its root and still counts
        write(os.path.join(self.paths["codex_sessions"], "rollout-y.jsonl"),
              codex_meta("44444444-4444-4444-4444-444444444444", "/tmp/codexrepo").replace(
                  '"id":"44444444', '"id":"55555555') + "\n" + codex_msg("sub"))

        # --- crss relabels the main Claude node ---
        with open(self.paths["crss_json"], "w") as fh:
            json.dump([{"name": "alpha-session", "sid": sid, "by": "Lead main", "status": "idle"},
                       {"name": "fold-session", "sid": "66666666-6666-6666-6666-666666666666"}], fh)

        # --- bus ---
        bdb = sqlite3.connect(self.paths["bus_db"])
        bdb.execute("""CREATE TABLE coordination_messages (sequence INTEGER PRIMARY KEY,
                       message_id TEXT, idempotency_key TEXT, sender TEXT, recipient TEXT,
                       task_id TEXT, kind TEXT, summary TEXT, evidence_json TEXT,
                       message_sha256 TEXT, created_at TEXT)""")
        other = "66666666-6666-6666-6666-666666666666"
        peer_line = json.dumps({"type": "user", "message": {"role": "user", "content": "hi"},
                                "origin": {"kind": "peer", "name": "peer-only", "from": "local_" + sid},
                                "isMeta": True, "entrypoint": "claude-desktop",
                                "sessionId": other, "cwd": "/tmp/beta", "uuid": "u10",
                                "timestamp": "2015-12-16T01:00:00.000Z"}, separators=(",", ":"))
        write(os.path.join(self.paths["claude_projects"], "-tmp-alpha", other + ".jsonl"),
              claude_line(other, "/tmp/beta", "2015-12-18T01:08:00.000Z", "u5") + "\n" + peer_line)
        bdb.executemany("INSERT INTO coordination_messages (sender,recipient,created_at) VALUES (?,?,?)",
                        [("alpha-session", "orphan-box", "2015-12-18T02:00:00Z"),
                         ("alpha-session", "fold-session", "2015-12-18T02:00:00Z"),
                         ("alpha-session", "fold-session", "2015-12-18T02:01:00Z"),
                         ("alpha-session", "orphan-box", "2015-12-18T02:01:00Z"),
                         ("client", "alpha-session", "2015-12-18T03:00:00Z")])
        # crss mirror of a send: same text and timestamp as the human-origin turn at 01:01
        bdb.executemany("INSERT INTO coordination_messages (sender,recipient,summary,created_at) VALUES (?,?,?,?)",
                        [("alpha-session", "alpha-session", "do it", "2015-12-18T01:00:59Z"),
                         # same text much later: hash seen, time far off -> unclassified, not typed
                         ("alpha-session", "alpha-session", "repeated phrase", "2015-12-17T05:00:00Z")])
        bdb.commit()
        bdb.close()

    def tearDown(self):
        self.tmp.cleanup()

    def test_counts_and_folds(self):
        data, meta = extract.extract(self.paths)
        # swarm: myjob + myjob-cont fold to 1 node (2 attempts) + folded transcript
        sw = [n for n in data["nodes"] if data["families"][n[0]] == "swarm"]
        self.assertEqual(sum(1 for n in sw if n[4] >= 2), 1)
        self.assertTrue(any(n[4] == 3 for n in sw))
        # claude: main + subagent + folded-away = 2 nodes (dup zst and no-reply skipped)
        cl = [n for n in data["nodes"] if data["families"][n[0]] == "claude"]
        self.assertEqual(len(cl), 3)
        # exactly one claude node has a resolved parent (the subagent)
        self.assertEqual(sum(1 for n in cl if n[1] != -1), 1)
        # codex root + subagent thread
        cx = [n for n in data["nodes"] if data["families"][n[0]] == "codex"]
        self.assertEqual(len(cx), 2)
        self.assertEqual(sum(1 for n in cx if n[1] != -1), 1)
        # mailboxes with no session are reported, never counted
        self.assertEqual(meta["bus"]["bus_only"], 2)
        self.assertFalse([n for n in data["nodes"] if data["families"][n[0]] == "bus"])
        self.assertEqual(meta["crss"]["matched"], 2)

    def test_contract_shape(self):
        data, _ = extract.extract(self.paths)
        for key in ("as_of", "families", "sources", "nodes", "edges", "swarms", "operator", "weeks", "total"):
            self.assertIn(key, data)
        self.assertEqual(data["total"], len(data["nodes"]))
        self.assertEqual(data["families"], extract.FAMILIES)
        for n in data["nodes"]:
            self.assertEqual(len(n), 9)
            self.assertLess(n[0], len(data["families"]))
            self.assertGreaterEqual(n[2], 0)
        for e in data["edges"]:
            self.assertEqual(len(e), 5)
        # bus edges resolve between two real nodes; 2 bus rows + 1 peer message
        bus_edges = [e for e in data["edges"] if e[3] == 1]
        self.assertEqual(sum(e[2] for e in bus_edges), 3)
        self.assertEqual(sum(e[2] for e in bus_edges if e[4] == 0), 0)
        # week counts equal the dated nodes; the rest are undated
        self.assertEqual(sum(w["count"] for w in data["weeks"]),
                         sum(1 for n in data["nodes"] if n[3] > 0))
        # usage: per-period top lists; all periods partition the dated nodes
        per = {p["key"]: p for p in data["usage"]["periods"]}
        self.assertEqual(set(per), {"all", "before", "from"})
        self.assertEqual(per["all"]["agents"], sum(1 for n in data["nodes"] if n[3] > 0))
        self.assertLessEqual(per["before"]["agents"] + per["from"]["agents"], per["all"]["agents"])
        for p in per.values():
            for key in ("by_project", "by_lead", "by_family", "by_bucket"):
                self.assertLessEqual(len(p[key]), 10)
                self.assertEqual(sum(x["count"] for x in p[key]) <= p["agents"], True)
        # each agent sits in exactly one lead tree
        self.assertEqual(sum(x["count"] for x in per["all"]["by_lead"]) <= per["all"]["agents"], True)

    def test_written_file_keeps_what_the_page_reads(self):
        data, meta = extract.extract(self.paths)
        with tempfile.TemporaryDirectory() as d:
            extract.write_outputs(data, meta, d, os.path.join(d, "map.json"))
            with open(os.path.join(d, "data.js")) as fh:
                text = fh.read()
        got = json.loads(text[text.index("{"):text.rindex("}") + 1])
        self.assertEqual(set(got), {"as_of", "split", "weeks", "months", "instructions", "first", "top"})  # flow.py adds "compare"
        for top in got["top"].values():
            self.assertLessEqual(len(top["swarms"]), 12)
        self.assertNotIn("rv-myjob", text)

    def test_a_scripts_send_dates_from_its_start(self):
        def row(ts, uid, name, inp, **extra):
            return json.dumps(dict({"type": "assistant", "timestamp": ts, "sessionId": "s", "cwd": "/x", "uuid": uid,
                                    "message": {"role": "assistant", "id": "m1", "content": [
                                        {"type": "tool_use", "id": uid, "name": name, "input": inp}]}}, **extra), separators=(",", ":"))
        start, end = "2015-12-18T04:00:00.000Z", "2015-12-18T04:00:30.000Z"
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, "s.jsonl")
            write(p, "\n".join([row(start, "toolu_1", "REPL", {"code": "await $`crss send bob 'hello there you'`"}),
                                row(end, "repl_1", "Bash", {"command": "crss send bob 'hello there you'"}, isVirtual=True)]))
            sends = extract.scan_claude(p)["sends"]
        self.assertEqual([(s[0], s[1]) for s in sends], [(extract.parse_iso(start), "bob")])

    def test_swarm_parent_links(self):
        data, meta = extract.extract(self.paths)
        labels = data["labels"]
        by_label = {}
        for i, n in enumerate(data["nodes"]):
            by_label.setdefault(labels[n[7]], []).append(i)
        # review job rv-myjob -> parent job myjob
        rv = by_label["rv-myjob"][0]
        myjob = by_label["myjob"][0]
        self.assertEqual(data["nodes"][rv][1], myjob)
        # caller matching a session node -> parent alpha-session
        called = by_label["called-job"][0]
        self.assertEqual(labels[data["nodes"][called][1]], "alpha-session")
        # unmatched caller becomes the swarm label, never a new agent
        orphan = by_label["orphan-called"][0]
        self.assertEqual(data["nodes"][orphan][1], -1)
        self.assertEqual(data["swarms"][data["nodes"][orphan][2]]["label"], "no-such-session")
        # linked share report
        self.assertEqual(meta["linked"]["review"], 1)
        self.assertEqual(meta["linked"]["review_linked"], 1)
        self.assertEqual(meta["linked"]["caller"], 3)
        self.assertEqual(meta["linked"]["caller_linked"], 1)
        # a caller that only equals a folder name is not a parent
        self.assertEqual(meta["linked"]["caller_unmatched"], 2)
        self.assertEqual(data["nodes"][by_label["folder-called"][0]][1], -1)
        # a linked job joins its lead's swarm; runs with no real parent are buckets
        lead = data["nodes"][data["nodes"][called][1]]
        self.assertEqual(data["nodes"][called][2], lead[2])
        self.assertFalse(data["swarms"][lead[2]]["bucket"])
        self.assertTrue(data["swarms"][data["nodes"][orphan][2]]["bucket"])
        self.assertEqual(meta["linked"]["linked"], 2)

    def test_instruction_sources(self):
        data, _ = extract.extract(self.paths)
        ins = data["instructions"]
        cols = ins["months"]
        rows = {r["key"]: dict(zip(cols, r["counts"])) for r in ins["rows"]}
        # mirrored "do it" and a timer tag are agents'; the marked turn is yours; the unmarked one stays open
        self.assertEqual(rows["claude_agent"].get("2015-12"), 2)
        self.assertEqual(rows["claude_you_app"].get("2015-12"), 1)
        self.assertEqual(rows["claude_unclassified"].get("2015-12"), 1)
        self.assertEqual(rows["claude_you_desktop"].get("2015-11"), 1)
        self.assertEqual(rows["claude_peer"].get("2015-12"), 1)
        self.assertEqual(rows["claude_task_notification"].get("2015-12"), 1)
        self.assertEqual(rows["codex:codex_exec"].get("2015-12"), 1)
        self.assertEqual(rows["bus_external"].get("2015-12"), 1)
        self.assertNotIn("2015-12-17", cols)
        # matching ways are reported separately; unclassified is its own row, never typed
        matches = {r["key"]: dict(zip(cols, r["counts"])) for r in ins["match"]}
        self.assertEqual(matches["bus"].get("2015-12"), 1)
        self.assertEqual(matches["tag:timers"].get("2015-12"), 1)
        self.assertEqual(matches["unclassified"].get("2015-12"), 1)
        self.assertEqual(matches["remote"].get("2015-12"), 1)
        self.assertGreater(len(ins["limits"]), 0)

    def test_copies_count_once_clicks_and_codex_agents(self):
        sid = "99999999-9999-9999-9999-999999999999"
        offer = json.dumps({"type": "assistant", "uuid": "w1", "timestamp": "2015-12-18T02:00:00.000Z",
                            "sessionId": sid, "cwd": "/tmp/gamma", "message": {"role": "assistant", "content": [
                                {"type": "tool_use", "id": "t1", "name": extract.SUGGEST_TOOL,
                                 "input": {"actions": [{"label": "Ship it", "message": "Ship it now"}]}}]}},
                           separators=(",", ":"))
        click = claude_human(sid, "/tmp/gamma", "2015-12-18T02:01:00.000Z", "c1", "Ship it now", "claude-desktop")
        for name in (sid, "aaaaaaaa-9999-9999-9999-999999999999"):  # the second is a forked copy
            write(os.path.join(self.paths["claude_projects"], "-tmp-gamma", name + ".jsonl"),
                  (offer + "\n" + click).replace(sid, name))
        sub = codex_meta("66666666-aaaa", "/tmp/codexrepo", "Codex Desktop").replace(
            '"cwd"', '"source":{"subagent":{}},"cwd"')
        write(os.path.join(self.paths["codex_sessions"], "rollout-s.jsonl"),
              "\n".join([sub, codex_user("do the subtask"), codex_msg("ok")]))
        write(os.path.join(self.paths["codex_sessions"], "rollout-h.jsonl"),
              "\n".join([codex_meta("77777777-aaaa", "/tmp/codexrepo", "Codex Desktop"),
                         codex_user("<subagent_notification>x"), codex_user("my own words"), codex_msg("ok")]))
        data, _ = extract.extract(self.paths)
        ins = data["instructions"]
        rows = {r["key"]: dict(zip(ins["months"], r["counts"])) for r in ins["rows"]}
        self.assertEqual(rows["claude_you_clicked"]["2015-12"], 1)
        self.assertEqual(rows["codex_agent"]["2015-12"], 2)
        self.assertEqual(rows["codex:Codex Desktop"]["2015-12"], 1)

    def test_crss_send_edges_and_turns(self):
        sid = "11111111-1111-1111-1111-111111111111"
        alpha = os.path.join(self.paths["claude_projects"], "-tmp-alpha", sid + ".jsonl")
        target_sid = "77777777-7777-7777-7777-777777777777"
        target_dir = os.path.join(self.paths["claude_projects"], "-tmp-send-target")
        msg_file = os.path.join(self.tmp.name, "sent_body.txt")
        with open(msg_file, "w") as fh:
            fh.write("body of the message that was sent from a file\n")
        # target transcript: two turns sent by crss, one plain turn that must stay open
        os.makedirs(target_dir, exist_ok=True)
        with open(os.path.join(target_dir, target_sid + ".jsonl"), "w") as fh:
            fh.write("\n".join([
                claude_line(target_sid, "/tmp/send-target", "2015-12-18T01:20:00.000Z", "a0"),
                claude_human(target_sid, "/tmp/send-target", "2015-12-18T01:21:00.000Z", "h1", "hello from crss, please check the build log"),
                claude_human(target_sid, "/tmp/send-target", "2015-12-18T01:25:00.000Z", "h4",
                             "operator words that a session quotes afterwards", "claude-desktop"),
                claude_human(target_sid, "/tmp/send-target", "2015-12-18T01:26:00.000Z", "h5",
                             "terminal words that the same session forwards later"),
                claude_human(target_sid, "/tmp/send-target", "2015-12-18T01:22:00.000Z", "h2", "body of the message that was sent from a file"),
                claude_human(target_sid, "/tmp/send-target", "2015-12-18T01:23:00.000Z", "h3", "plain unmatched terminal"),
                json.dumps({"type": "user", "message": {"role": "user", "content": "peer"},
                            "origin": {"kind": "peer", "name": "builder", "from": "abc123",
                                       "senderTaskId": "abc123"},
                            "isMeta": True, "entrypoint": "claude-desktop",
                            "sessionId": target_sid, "cwd": "/tmp/send-target", "uuid": "p1",
                            "timestamp": "2015-12-18T01:24:00.000Z"}, separators=(",", ":")),
            ]) + "\n")
        # a second session with the same folder label later: the 12-18 sends must pick the live one
        other_sid = "88888888-8888-8888-8888-888888888888"
        write(os.path.join(target_dir, other_sid + ".jsonl"),
              claude_line(other_sid, "/tmp/send-target", "2015-12-20T01:00:00.000Z", "a1"))
        # sender adds two Bash crss sends; subagent id abc123 is the peer sender
        with open(alpha, "a") as fh:
            fh.write("\n".join([
                claude_bash(sid, "/tmp/alpha", "2015-12-18T01:21:00.000Z", "b1",
                            'crss send send-target "hello from crss, please check the build log"'),
                claude_bash(sid, "/tmp/alpha", "2015-12-18T01:22:00.000Z", "b2",
                            "crss send send-target --file " + msg_file),
                claude_bash(sid, "/tmp/alpha", "2015-12-18T01:30:00.000Z", "b3",
                            'crss send nobody "operator words that a session quotes afterwards"'),
                claude_bash(sid, "/tmp/alpha", "2015-12-18T01:31:00.000Z", "b4",
                            'echo crss send send-target hi; crss send send-target --help'),
            ]) + "\n")
        with open(os.path.join(target_dir, target_sid + ".jsonl"), "a") as fh:
            fh.write(claude_bash(target_sid, "/tmp/send-target", "2015-12-18T01:26:00.000Z", "own",
                                 'crss send x "terminal words that the same session forwards later"') + "\n")
        write(os.path.join(self.paths["claude_projects"], "-tmp-alpha", sid, "subagents", "agent-abc123.jsonl"),
              claude_line(sid, "/tmp/alpha", "2015-12-18T01:10:00.000Z", "s1"))
        data, meta = extract.extract(self.paths)
        labels = data["labels"]
        by_label = {}
        for i, n in enumerate(data["nodes"]):
            by_label.setdefault(labels[n[7]], []).append(i)
        sender = by_label["alpha-session"][0]
        target = by_label["send-target"][0]
        # two crss sends from alpha to the target session live that day
        send_edges = [e for e in data["edges"] if e[3] == 1 and e[0] == sender and e[1] == target]
        self.assertEqual(sum(e[2] for e in send_edges), 2)
        self.assertEqual(meta["sends"]["matched"], 2)
        # peer senderTaskId resolves to the subagent node
        sub_ts = extract.parse_iso("2015-12-18T01:10:00Z")
        sub = [i for i, n in enumerate(data["nodes"])
               if labels[n[7]] == "subagent" and n[3] == sub_ts][0]
        peer_edges = [e for e in data["edges"] if e[3] == 1 and e[0] == sub and e[1] == target]
        self.assertEqual(sum(e[2] for e in peer_edges), 1)
        self.assertGreaterEqual(meta["peers"]["task"], 1)
        # instruction attribution: two moved, plain unmatched terminal never becomes yours
        ins = data["instructions"]
        cols = ins["months"]
        rows = {r["key"]: dict(zip(cols, r["counts"])) for r in ins["rows"]}
        matches = {r["key"]: dict(zip(cols, r["counts"])) for r in ins["match"]}
        self.assertEqual(matches["send"].get("2015-12"), 2)
        self.assertEqual(rows["claude_agent"].get("2015-12"), 4)
        self.assertEqual(rows["claude_unclassified"].get("2015-12"), 3)
        self.assertEqual(rows["claude_you_app"].get("2015-12"), 1)
        self.assertEqual(rows["claude_you_desktop"].get("2015-12"), 1)

    def test_refused_send_is_dropped(self):
        sends = [[0, "bob", "h", 1, "k"], [0, "amy", "h", 1, "k"]]
        down = "crss: bob is down (crss up bob)"
        self.assertEqual(extract._delivered(sends, {"content": down, "is_error": True}), [])
        self.assertEqual(extract._delivered(sends, {"content": down + "\ndelivered"}), sends[1:])

    def test_top_trees_follow_parents_across_swarms(self):
        data = {"families": ["claude", "swarm"], "labels": ["lead", "job", "lone"],
                "swarms": [{"label": "lead 12-18", "family": "claude", "separate_runs": False},
                           {"label": "swarm jobs in x", "family": "swarm", "separate_runs": True}],
                "nodes": [[0, -1, 0, 0, 1, 0, 0, 0], [1, 0, 1, 0, 1, 0, 0, 1], [1, -1, 1, 0, 1, 0, 0, 2]]}
        self.assertEqual(extract.top_trees(data),
                         ([("lead 12-18", "claude", 2)], [("swarm jobs in x", "swarm", 1)]))

    def test_no_paths_in_output(self):
        data, _ = extract.extract(self.paths)
        blob = json.dumps(data)
        self.assertNotIn("/home/", blob)
        self.assertNotIn("/tmp/", blob)


class InstructionClassifyTest(unittest.TestCase):
    def test_remote_mark_wins_and_unmarked_terminal_is_never_yours(self):
        ts = extract.parse_iso("2015-12-18T01:00:00Z")
        ins, match = {}, {}
        extract.classify_turns([[ts, "a", "", 1, 1, 0, "s"], [ts, "b", "", 1, 0, 0, "s"], [ts, "c", "", 0, 0, 1, "s"]],
                               {"a": [ts]}, ins, match)
        self.assertEqual(ins["claude_you_app"]["2015-12-18"], 1)
        self.assertEqual(ins["claude_unclassified"]["2015-12-18"], 1)
        self.assertEqual(ins["claude_you_clicked"]["2015-12-18"], 1)
        self.assertNotIn("claude_agent", ins)


class BusNameTest(unittest.TestCase):
    def test_who_signs_a_bus_message(self):
        for name, party in (("Client", "client"), ("script", "script"), ("ordinary", ""), (None, "")):
            self.assertEqual(extract.bus_party(name), party, name)

    def test_a_name_means_the_session_running_then(self):
        def node(ts, last, label, **more):
            return dict({"ts": ts, "last_ts": last, "label": label}, **more)
        find = extract.session_finder({
            "claude:old": node(1000, 2000, "desk"), "claude:new": node(5000, 6000, "desk"),
            "claude:live": node(3000, 3100, "Lead-1", named=True, aliases=["home"]),
            "claude:folder": node(3000, 9000, "lead-1"), "codex:x": node(1000, 9000, "desk")}, 9000)
        self.assertEqual(find("desk", 1500), {"claude:old"})
        self.assertEqual(find("ah_desk", 5500), {"claude:new"})
        self.assertEqual(find("desk", 3500), set())
        self.assertEqual(find("desk"), {"claude:old", "claude:new"})
        self.assertEqual(find("lead-1", 8000), {"claude:live"})  # a name crss gave comes before a folder name
        self.assertEqual(find("home", 8000), {"claude:live"})
        self.assertEqual(find("", 8000), set())


class CrssSendContinuationTest(unittest.TestCase):
    """A backslash-newline joins two shell lines; it must not become part of a word."""
    def test_continued_send_parses_like_the_one_line_send(self):
        msg = "hello there this is a long message for the test case"
        one = extract.parse_crss_sends('crss send alpha-1 "%s"' % msg)
        self.assertEqual(one, [{"name": "alpha-1", "kind": "text", "value": msg}])
        self.assertEqual(extract.parse_crss_sends('crss send alpha-1 \\\n  "%s"' % msg), one)
        self.assertEqual(extract.parse_crss_sends('crss send \\\n  alpha-1 "%s"' % msg), one)
        mid = extract.parse_crss_sends('crss send alpha-1 hello there this is a long message \\\n  for the test case')
        self.assertEqual(mid, one)

    def test_nested_loop_without_list_keeps_outer_values(self):
        got = extract.parse_crss_sends(
            "for x in a b; do for y; do crss send $y hi; done; crss send $x after; done")
        self.assertEqual(got, [
            {"name": "", "kind": "text", "value": "hi"},
            {"name": "a", "kind": "text", "value": "after"},
            {"name": "b", "kind": "text", "value": "after"},
        ])


class NeutralMapPathTest(unittest.TestCase):
    def test_two_fresh_worktrees_share_labels_and_seed_the_new_map(self):
        def git(*args):
            subprocess.run(["git", "-C", args[0], "-c", "user.email=t@example.invalid",
                            "-c", "user.name=t", *args[1:]], check=True, capture_output=True)

        with tempfile.TemporaryDirectory() as d:
            main = os.path.join(d, "main")
            os.makedirs(main)
            git(main, "init", "-q")
            with open(os.path.join(main, "f"), "w") as fh:
                fh.write("x")
            git(main, "add", "f")
            git(main, "commit", "-qm", "init")
            fresh = []
            for name in ("one", "two"):
                path = os.path.join(d, name)
                git(main, "worktree", "add", "-q", path, "-b", name)
                fresh.append(path)
            os.makedirs(os.path.join(main, ".cache"))
            with open(os.path.join(main, ".cache/neutral.json"), "w") as fh:
                json.dump({"hiddenfirst": 7}, fh)
            target = os.path.join(d, "shared", "neutral.json")
            outs = [os.path.join(d, "out1"), os.path.join(d, "out2")]
            got = []
            with mock.patch.dict(os.environ, {"SWARM_MAP_NEUTRAL": target}):
                for root, out in zip(fresh, outs):
                    with mock.patch.object(extract, "ROOT", root), \
                         mock.patch.object(extract, "shown", lambda _d: {"swarm": "hiddenfirst hiddenalt-demo"}), \
                         mock.patch.object(extract, "render_counts", lambda _d, _m: "clear"):
                        extract.write_outputs({}, {}, out)
                    with open(os.path.join(out, "data.js")) as fh:
                        got.append(fh.read())
            self.assertTrue(os.path.exists(target))
            self.assertIn("research-7", got[0])
            self.assertNotIn("hiddenfirst", got[0])
            import re
            first = re.findall(r"research-\d+", got[0])
            second = re.findall(r"research-\d+", got[1])
            self.assertEqual(first, second)
            self.assertEqual(len(set(first)), 2)
            self.assertNotIn("hiddenfirst", got[1])

    def test_this_checkout_seeds_when_main_has_no_map(self):
        with tempfile.TemporaryDirectory() as d:
            root = os.path.join(d, "checkout")
            os.makedirs(os.path.join(root, ".cache"))
            with open(os.path.join(root, ".cache/neutral.json"), "w") as fh:
                json.dump({"hiddenalt-demo": 4}, fh)
            target = os.path.join(d, "map.json")
            with mock.patch.dict(os.environ, {"SWARM_MAP_NEUTRAL": target}), \
                 mock.patch.object(extract, "ROOT", root):
                self.assertEqual(extract.neutralize("hiddenalt-demo", extract.neutral_map_path()), "research-4")


class NeutralNameTest(unittest.TestCase):
    def test_hidden_names_get_stable_labels(self):
        with tempfile.TemporaryDirectory() as d:
            m = os.path.join(d, "names.json")
            out = extract.neutralize('"hiddenfirst · Dec 14" "rv-hiddenpair-x-1222" "hidden-demo-1221" "hiddenalt-demo"', m)
            for word in ("hiddenfirst", "hiddenpair-x", "hidden", "hiddenalt"):
                self.assertNotIn(word, out)
            self.assertIn('research-1 · Dec 14', out)
            again = extract.neutralize("hidden-demo hiddenfirst.", m)
            self.assertEqual(again, "research-3 research-1.")
        for name in ("hidden-task", "lab-hidden", "hidden-123"):
            self.assertTrue(extract.is_neutral_name(name), name)
        keep = "apply method together session-chain action-chain bench-lag"
        self.assertEqual([w for w in keep.split() if extract.is_neutral_name(w)], [])

    def test_names_below_a_masked_place_are_masked_too(self):
        def agent(label, key, swarm, project=None, folder=None):
            return dict({"label": label, "swarm_key": key, "swarm_label": swarm, "project": project or label},
                        **({"at": (folder, "")} if folder else {}))

        study = "/x/hidden-lab/trial_1202"
        nodes = {"claude:a": agent("trial_1202", "claude:a", "trial_1202 · Dec 02", folder=study),
                 "claude-sub:a:1": agent("subagent", "claude:a", "trial_1202 · Dec 02", "trial_1202", study),
                 "codex:t": agent("wt-3", "codex:t", "wt-3 · Dec 03", folder="/tmp/wt-3"),
                 "swarm:j": agent("fix-j", "caller:bf", "bf", "hidden-x"), "swarm:k": agent("fix-k", "caller:bf", "bf", "app"),
                 "swarm:m": agent("fix-m", "swarm-auto:land", "landing jobs", "hidden-x"),
                 "claude:c": agent("app", "claude:c", "app", folder="/x/app")}
        extract.mask_places(nodes, dict(dict.fromkeys(nodes, "app"), **{"codex:t": "hidden-x", "swarm:j": "hidden-x", "swarm:m": "hidden-x"}))
        self.assertEqual([(n["label"], n["project"], n["swarm_label"]) for n in nodes.values()], [
            ("hidden-lab-trial_1202", "hidden-lab-trial_1202", "hidden-lab-trial_1202 · Dec 02"),
            ("subagent", "hidden-lab-trial_1202", "hidden-lab-trial_1202 · Dec 02"),
            ("hidden-x-wt-3", "hidden-x-wt-3", "hidden-x-wt-3 · Dec 03"),
            ("hidden-x-fix-j", "hidden-x", "bf"), ("fix-k", "app", "bf"),  # one of the two jobs worked elsewhere
            ("hidden-x-fix-m", "hidden-x", "landing jobs"), ("app", "app", "app")])


class LayoutTest(unittest.TestCase):
    def test_tree_nodes_sit_nearer_their_parent_than_median_pair(self):
        nodes = {"root": {"id": "root", "parent": None, "separate_runs": False, "swarm_key": "s"}}
        for k in range(12):
            nid = "kid%d" % k
            nodes[nid] = {"id": nid, "parent": "root", "separate_runs": False, "swarm_key": "s"}
            for g in range(3):
                gid = "%s-g%d" % (nid, g)
                nodes[gid] = {"id": gid, "parent": nid, "separate_runs": False, "swarm_key": "s"}
        for k in range(80):
            nid = "alone%d" % k
            nodes[nid] = {"id": nid, "parent": None, "separate_runs": False, "swarm_key": "a%d" % k}
        node_list = list(nodes.values())
        id_to_i = {n["id"]: i for i, n in enumerate(node_list)}
        X, Y = extract.force_layout(node_list, id_to_i)
        import math, random, statistics
        parent_d = []
        for i, n in enumerate(node_list):
            p = n["parent"]
            if p:
                j = id_to_i[p]
                parent_d.append(math.hypot(X[i] - X[j], Y[i] - Y[j]))
        rng = random.Random(7)
        pairs = []
        for _ in range(3000):
            a, b = rng.randrange(len(node_list)), rng.randrange(len(node_list))
            if a != b:
                pairs.append(math.hypot(X[a] - X[b], Y[a] - Y[b]))
        self.assertLess(statistics.median(parent_d), statistics.median(pairs))


class NeutralLockTest(unittest.TestCase):
    def test_an_old_name_map_folder_and_files_are_made_private(self):
        with tempfile.TemporaryDirectory() as d:
            folder = os.path.join(d, "shared")
            os.makedirs(folder)
            path = os.path.join(folder, "neutral.json")
            with open(path, "w") as fh:
                json.dump({"hidden-demo": 1}, fh)
            with open(path + ".lock", "w"):
                pass
            for p in (folder, path, path + ".lock"):
                os.chmod(p, 0o755 if p == folder else 0o644)
            old = os.umask(0o022)
            try:
                with mock.patch.object(extract, "PRIVATE", [re.compile("hidden")]):
                    self.assertEqual(extract.neutralize("hidden-demo", path), "research-1")
            finally:
                os.umask(old)
            self.assertEqual(os.stat(folder).st_mode & 0o777, 0o700)
            self.assertEqual(os.stat(path).st_mode & 0o777, 0o600)
            self.assertEqual(os.stat(path + ".lock").st_mode & 0o777, 0o600)

    def test_folder_symlinks_are_not_followed(self):
        with tempfile.TemporaryDirectory() as d:
            victim = os.path.join(d, "victim")
            os.makedirs(victim)
            os.chmod(victim, 0o755)
            map_dir = os.path.join(d, "map")
            os.symlink(victim, map_dir)
            with mock.patch.object(extract, "PRIVATE", [re.compile("hidden")]):
                with self.assertRaises(OSError):
                    extract.neutralize("hidden-demo", os.path.join(map_dir, "neutral.json"))
            self.assertEqual(os.listdir(victim), [])
            self.assertEqual(os.stat(victim).st_mode & 0o777, 0o755)
            cache_dir = os.path.join(d, "cache")
            os.symlink(victim, cache_dir)
            existing = os.path.join(victim, "transcripts-v1.json")
            with open(existing, "w") as fh:
                fh.write("{}")
            os.chmod(existing, 0o644)
            log = os.path.join(d, "log.jsonl")
            with open(log, "w") as fh:
                fh.write("x")
            got = extract.scan_cached({"cache": os.path.join(cache_dir, "transcripts.json")},
                                      "transcripts", 1, lambda p: {"ok": True}, [log])
            self.assertEqual(got[0][log], {"ok": True})
            self.assertEqual(os.stat(existing).st_mode & 0o777, 0o644)
            self.assertEqual(os.listdir(victim), ["transcripts-v1.json"])
            self.assertEqual(os.stat(victim).st_mode & 0o777, 0o755)

    def test_temp_and_lock_files_do_not_follow_planted_symlinks(self):
        with tempfile.TemporaryDirectory() as d:
            victim = os.path.join(d, "victim.txt")
            with open(victim, "w") as fh:
                fh.write("ORIGINAL")
            os.chmod(victim, 0o644)
            path = os.path.join(d, "neutral.json")
            os.symlink(victim, "%s.tmp.%d" % (path, os.getpid()))
            extract._write_json_map(path, {"hidden-demo": 1})
            self.assertEqual(open(victim).read(), "ORIGINAL")
            os.symlink(victim, path + ".lock")
            with self.assertRaises(OSError):
                with extract._map_lock(path):
                    pass
            self.assertEqual(os.stat(victim).st_mode & 0o777, 0o644)
            self.assertEqual(open(victim).read(), "ORIGINAL")
        with tempfile.TemporaryDirectory() as d:
            victim = os.path.join(d, "victim.txt")
            with open(victim, "w") as fh:
                fh.write("ORIGINAL")
            cache = os.path.join(d, "cache", "transcripts-v1.json")
            os.makedirs(os.path.dirname(cache))
            os.symlink(victim, "%s.tmp.%d" % (cache, os.getpid()))
            log = os.path.join(d, "log.jsonl")
            with open(log, "w") as fh:
                fh.write("x")
            got = extract.scan_cached({"cache": os.path.join(d, "cache", "transcripts.json")},
                                      "transcripts", 1, lambda p: {"ok": True}, [log])
            self.assertEqual(got[0][log], {"ok": True})
            self.assertEqual(open(victim).read(), "ORIGINAL")
            self.assertEqual(os.stat(cache).st_mode & 0o777, 0o600)

    def test_parallel_writers_give_each_name_its_own_number(self):
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "neutral.json")
            code = "import sys, extract, re; extract.PRIVATE = [re.compile('hidden')]; [extract.neutralize('hiddenalt-%s-%d' % (sys.argv[1], i), sys.argv[2]) for i in range(25)]"
            root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
            procs = [subprocess.Popen([sys.executable, "-c", code, side, path], cwd=root) for side in ("a", "b", "c", "d")]
            self.assertEqual([p.wait() for p in procs], [0, 0, 0, 0])
            with open(path) as fh:
                known = json.load(fh)
            self.assertEqual(len(known), 100)
            self.assertEqual(len(set(known.values())), 100)


if __name__ == "__main__":
    unittest.main()
