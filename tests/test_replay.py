import os
import tempfile
import unittest
from unittest import mock

import extract as ex
import replay
import token_study


def node(nid, day, parent=None, last=None):
    n = {"id": nid, "parent": parent, "ts": ex.parse_iso(day + "T10:00:00Z"), "family": "claude"}
    if last:
        n["last_ts"] = ex.parse_iso(last + "T10:00:00Z")
    return n


def old_derive(d):
    """The page's per-day numbers, computed the old per-agent way."""
    n_days, n_ens, n_kinds = len(d["days"]), len(d["ensembles"]), len(d["kinds"])
    born, last, size = [n_days] * n_ens, [0] * n_ens, [0] * n_ens
    cum, act = [[0] * n_ens for _ in range(n_days)], [[0] * n_ens for _ in range(n_days)]
    started, fresh = [0] * n_days, [0] * n_days
    agents = [[0] * n_kinds for _ in range(n_days)]
    adds = [[] for _ in range(n_days)]
    opens = [[] for _ in range(n_days)]
    closes = [[] for _ in range(n_days + 1)]
    for s, dur, g, _t, k in d["agents"]:
        end = s + dur
        born[g] = min(born[g], s)
        last[g] = max(last[g], end)
        size[g] += 1
        adds[s].append(g)
        opens[s].append(g)
        closes[min(end + 1, n_days)].append(g)
        started[s] += 1
        if 0 <= k < n_kinds:
            agents[s][k] += 1
    c, o = [0] * n_ens, [0] * n_ens
    for day in range(n_days):
        for g in adds[day]:
            c[g] += 1
        for g in opens[day]:
            o[g] += 1
        for g in closes[day]:
            o[g] -= 1
        cum[day], act[day] = c[:], o[:]
    for g in range(n_ens):
        if born[g] < n_days:
            fresh[born[g]] += 1
    return born, last, size, cum, act, started, agents, fresh


def new_derive(a):
    """The page's per-day numbers, computed from the aggregated replay."""
    n_days, n_groups, n_kinds = len(a["days"]), len(a["groups"]), len(a["kinds"])
    born, last, size = [n_days] * n_groups, [0] * n_groups, [0] * n_groups
    cum, act = [[0] * n_groups for _ in range(n_days)], [[0] * n_groups for _ in range(n_days)]
    started, fresh = [0] * n_days, [0] * n_days
    agents = [list(row) for row in a["kind_days"]]
    add_ev = [[] for _ in range(n_days)]
    open_ev = [[] for _ in range(n_days)]
    for gi, g in enumerate(a["groups"]):
        born[gi], last[gi], size[gi] = g["b"], g["e"], g["n"]
        for day, count in g["s"]:
            add_ev[day].append((gi, count))
        for day, count in g["o"]:
            open_ev[day].append((gi, count))
    run = [0] * n_groups
    for day in range(n_days):
        for gi, count in add_ev[day]:
            run[gi] += count
            started[day] += count
        row = [0] * n_groups
        for gi, count in open_ev[day]:
            row[gi] = count
        cum[day], act[day] = run[:], row
    for gi in range(n_groups):
        if size[gi] and born[gi] < n_days:
            fresh[born[gi]] += 1
    return born, last, size, cum, act, started, agents, fresh


class Replay(unittest.TestCase):
    def test_build_writes_aggregated_groups_and_kind_days(self):
        nodes = {"a": node("a", "2015-09-28", last="2015-09-30"), "b": node("b", "2015-09-29", parent="a"),
                 "c": node("c", "2015-09-30"), "old": node("old", "2015-09-01")}
        ts = ex.parse_iso("2015-09-30T11:00:00Z")
        keep = {"nodes": nodes, "home": {k: "x" for k in nodes}, "what": {k: ("lead", "j") for k in nodes},
                "attempts": [], "send_edges": {("c", "b", ts): 2}, "peer_edges": {}, "bus": [],
                "find": lambda name, at: []}
        flow = {"views": [{"nodes": [{"key": "x", "label": "Team X"}]}], "kinds": [{"key": "lead", "label": "Lead"}]}
        fields = {"usage": [[2, "Claude", 5]], "study": {"to": "2015-09-30", "partial": False}}
        with mock.patch.object(token_study, "replay_fields", return_value=fields):
            got = replay.build({}, {"as_of": "2015-09-30T12:00:00Z"}, keep, flow)
        self.assertEqual(got["days"], ["2015-09-28", "2015-09-29", "2015-09-30"])
        self.assertEqual(got["groups"], [{"t": 0, "n": 2, "b": 0, "e": 2, "s": [[0, 1], [1, 1]],
                                          "o": [[0, 1], [1, 2], [2, 1]]},
                                         {"t": 0, "n": 1, "b": 2, "e": 2, "s": [[2, 1]], "o": [[2, 1]]}])
        self.assertEqual(got["kind_days"], [[1], [1], [1]])
        self.assertEqual(got["links"], [[2, 1, 0, 2]])
        self.assertEqual(got["usage"], [[2, "Claude", 5]])
        self.assertNotIn("agents", got)
        self.assertNotIn("ensembles", got)

    def test_unlinked_groups_get_a_class_and_only_a_recorded_caller_is_a_starter(self):
        def agent(nid, family, label="", **more):
            return dict(node(nid, "2015-09-29"), family=family, label=label, **more)

        nodes = {"claude:lead": agent("claude:lead", "claude", "boss", named=True),
                 "claude:dir": agent("claude:dir", "claude", "folderonly"),
                 "claude:run": agent("claude:run", "claude"),
                 "swarm:sent": agent("swarm:sent", "swarm", caller="ah_boss"),
                 "swarm:guess": agent("swarm:guess", "swarm", caller="folderonly"),
                 "swarm:anon": agent("swarm:anon", "swarm", caller=""),
                 "swarm:exam": agent("swarm:exam", "swarm", caller="")}
        keep = {"nodes": nodes, "home": {k: "arena" if k == "swarm:exam" else "x" for k in nodes},
                "what": {k: ("lead", "j") for k in nodes}, "attempts": [], "send_edges": {}, "peer_edges": {},
                "bus": [], "find": ex.session_finder(nodes, ex.parse_iso("2015-09-30T12:00:00Z")),
                "sid_index": {"one": "claude:run"}, "codex_into": {}, "codex_scans": {},
                "claude_scans": {"/p/one.jsonl": {"sid": "one", "entry": "sdk-cli"}}}
        flow = {"views": [{"nodes": [{"key": "x", "label": "Team X"}]}], "kinds": [{"key": "lead", "label": "Lead"}]}
        fields = {"usage": [], "study": {"to": "2015-09-30", "partial": False}}
        with mock.patch.object(token_study, "replay_fields", return_value=fields):
            got = replay.build({}, {"as_of": "2015-09-30T12:00:00Z"}, keep, flow)
        order = sorted(nodes)  # one group each, and same-day rows go by id
        self.assertEqual(dict(zip(order, got["unlinked"])),
                         {"claude:dir": "u", "claude:lead": "u", "claude:run": "d", "swarm:anon": "n",
                          "swarm:exam": "d", "swarm:guess": "u", "swarm:sent": "s"})
        self.assertEqual(got["starts"], [[1, order.index("claude:lead"), order.index("swarm:sent")]])
        self.assertEqual(got["links"], [])

    def test_aggregated_format_matches_the_old_one(self):
        per_agent = {"as_of": "2015-12-24T00:00:00Z",
                     "days": ["d0", "d1", "d2", "d3"], "teams": ["T"], "kinds": ["K0", "K1"],
                     "ensembles": [0, 0, -1], "agents": [[0, 3, 0, 0, 0], [1, 1, 0, 0, 1],
                                                          [2, 1, 1, 0, 0], [3, 0, 1, 0, -1]],
                     "links": [[2, 0, 1, 4]], "usage": [[1, "Claude", 5]], "study": {"to": "d1", "partial": False}}
        agg = replay._aggregate(per_agent)
        self.assertEqual(old_derive(per_agent), new_derive(agg))

    def test_token_figures_are_the_studys_own(self):
        columns = [column for column, _label in token_study.PROVIDERS]
        with tempfile.TemporaryDirectory() as folder:
            path = os.path.join(folder, "daily.csv")
            with open(path, "w", encoding="utf-8") as fh:
                fh.write("date,day_status,%s\n" % ",".join(columns))
                fh.write("2015-12-19,complete,%s\n" % ",".join(["5"] + ["0"] * 8))
                fh.write("2015-12-20,partial,%s\n" % ",".join(["7", "3"] + ["0"] * 7))
            with mock.patch.dict(os.environ, {"TOKEN_STUDY_CSV": path}):
                got = token_study.replay_fields(["2015-12-20", "2015-12-21"])
                with self.assertRaises(ValueError):
                    token_study.replay_fields(["2015-12-21"])
        self.assertEqual(got, {"usage": [[0, "Claude", 7], [0, "Codex", 3]],
                               "study": {"to": "2015-12-20", "partial": True}})


if __name__ == "__main__":
    unittest.main()
