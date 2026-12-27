"""data/replay.js: the swarm day by day. No names and no per-agent rows: per group per day, agents started and
open; plus kind starts per day. Only team, kind and source labels. An ensemble is one lead session or job and
everything it started. An agent is open from the day of its first record to the day of its last (Codex runs
keep only the first)."""
import json
import os
from collections import Counter, defaultdict

import extract as ex
import token_study
from repos import chain

FIRST = "2026-09-28"  # ex.HISTORY_FROM; records before it are thin
# One letter per group in the "unlinked" string: why no message line reaches it.
LINKED, STARTER, BY_DESIGN, NO_SENDER, UNKNOWN = ".", "s", "d", "n", "u"


def _one_shots(keep):
    """Agents whose every transcript is one non-interactive run: `claude -p` (or the SDK) or `codex exec`."""
    from flow import agents_of  # here: flow imports this module
    seen = defaultdict(set)
    scans = dict(keep.get("claude_scans") or {}, **keep.get("codex_scans") or {})
    if scans:
        for path, nid in agents_of(keep).items():
            r = scans[path]
            one = (r["originator"] == "codex_exec" and not r["sub"]) if "originator" in r else r["entry"] == "sdk-cli"
            seen[nid].add(one)
    return {nid for nid, kinds in seen.items() if kinds == {True}}


def _starter(nodes, keep, nid):
    """The session a queue job's caller field names, only if exactly one session crss knows by that name was
    running then. A folder name is not a match (extract.link_swarm_parents), and nothing is inferred."""
    n = nodes[nid]
    name = ex._bare(n.get("caller")).lower()
    if n.get("family") != "swarm" or not name:
        return None
    hits = [hit for hit in keep["find"](name, n["ts"])
            if hit != nid and nodes[hit].get("named") and nodes[hit]["label"].lower() == name]
    return hits[0] if len(hits) == 1 else None


def classify_groups(nodes, keep, roots, linked, born, group_of_agent):
    """-> (one letter per group, [[day, starter's group, group]]). Only a recorded caller names a starter."""
    one_shot, letters, starts = _one_shots(keep), [], []
    for g, root in enumerate(roots):
        if g in linked:
            letters.append(LINKED)
            continue
        by = _starter(nodes, keep, root)
        if by is not None and group_of_agent.get(by) != g:
            letters.append(STARTER)
            if group_of_agent.get(by) is not None:
                starts.append([born[g], group_of_agent[by], g])
        elif keep["home"][root] == "arena" or root in one_shot:
            letters.append(BY_DESIGN)
        elif nodes[root].get("family") == "swarm" and not nodes[root].get("caller"):
            letters.append(NO_SENDER)
        else:
            letters.append(UNKNOWN)
    return "".join(letters), starts


def build(paths, data, keep, flow):
    """Token figures come from the token usage study (token_study.py), not from a count made here."""
    nodes, home, what = keep["nodes"], keep["home"], keep["what"]
    FIRST = ex.HISTORY_FROM
    last_day = ex.day_of(ex.parse_iso(data["as_of"]))
    teams = [[t["key"], t["label"]] for t in flow["views"][0]["nodes"]]
    team_i = {key: i for i, (key, _label) in enumerate(teams)}
    kinds = [[k["key"], k["label"]] for k in flow["kinds"]]
    kind_i = {key: i for i, (key, _label) in enumerate(kinds)}

    rows, root_of = [], {}
    for nid, n in nodes.items():
        start = ex.day_of(n["ts"])  # the same day the article counts it on
        end = max(start, ex.day_of(n.get("last_ts") or n["ts"]))
        root_of[nid] = chain(nodes, nid)[-1]["id"]
        if n["ts"] > 0 and FIRST <= start <= last_day:
            rows.append((start, min(end, last_day), nid))
    rows.sort()
    days = []
    at = ex.parse_iso(FIRST + "T12:00:00Z")
    while ex.day_of(at) <= last_day:
        days.append(ex.day_of(at))
        at += 86400
    day_i = {d: i for i, d in enumerate(days)}

    ens_i, ensembles, agents, born = {}, [], [], []
    for start, end, nid in rows:
        root = root_of[nid]
        if root not in ens_i:
            ens_i[root] = len(ensembles)
            ensembles.append(team_i.get(home[root], -1))
            born.append(day_i[start])  # rows are in start order
        agents.append([day_i[start], day_i[end] - day_i[start], ens_i[root], team_i.get(home[nid], -1),
                       kind_i.get(what[nid][0], -1)])

    links = Counter()

    def link(a, b, ts, n):
        day = day_i.get(ex.day_of(ts))
        ea, eb = ens_i.get(root_of.get(a)), ens_i.get(root_of.get(b))
        if day is not None and ea is not None and eb is not None and ea != eb:
            links[day, ea, eb] += n

    for edges in (keep["send_edges"], keep["peer_edges"]):
        for (a, b, ts), n in edges.items():
            link(a, b, ts, n)
    find = keep["find"]
    for sender, recipient, ts, _copy, drawn in keep["bus"]:
        a, b = [[] if ex.bus_party(box) else list(find(box, ts)) for box in (sender, recipient)]
        if not drawn and len(a) == 1 and len(b) == 1:  # the rule of extract.source_bus
            link(a[0], b[0], ts, 1)

    linked = {g for _day, a, b in links for g in (a, b)}
    in_group = {nid: ens_i.get(root) for nid, root in root_of.items()}
    unlinked, starts = classify_groups(nodes, keep, list(ens_i), linked, born, in_group)
    return _aggregate({"unlinked": unlinked, "starts": starts, "as_of": data["as_of"], "days": days, "teams": [label for _key, label in teams],
                       "kinds": [label for _key, label in kinds], "ensembles": ensembles, "agents": agents,
                       "links": [[*key, n] for key, n in sorted(links.items())], **token_study.replay_fields(days)})


def _aggregate(d):
    """Turn per-agent rows into per-group, per-day counts; the page needs no agent rows.

    Each group keeps its team, total size, first and last day, the days agents started (s) and the number
    open on each day (o). kind_days counts agents that started each day by kind. Nothing names an agent."""
    days, ensembles, kinds = d["days"], d["ensembles"], d["kinds"]
    N, E, K = len(days), len(ensembles), len(kinds)
    starts = [defaultdict(int) for _ in range(E)]
    ends = [defaultdict(int) for _ in range(E)]
    kind_days = [[0] * K for _ in range(N)]
    for start, dur, g, _team, kind in d["agents"]:
        end = start + dur
        starts[g][start] += 1
        ends[g][end] += 1
        if 0 <= kind < K:
            kind_days[start][kind] += 1
    groups = []
    for g in range(E):
        s = starts[g]
        n = sum(s.values())
        if not n:
            groups.append({"t": ensembles[g], "n": 0, "b": N, "e": 0, "s": [], "o": []})
            continue
        b, e = min(s), max(ends[g])
        events = defaultdict(int)
        for day, count in s.items():
            events[day] += count
        for day, count in ends[g].items():
            events[day + 1] -= count
        cur, open_days = 0, []
        for day in range(b, e + 1):
            cur += events.get(day, 0)
            if cur:
                open_days.append([day, cur])
        groups.append({"t": ensembles[g], "n": n, "b": b, "e": e, "s": [list(x) for x in sorted(s.items())],
                       "o": open_days})
    return {"as_of": d["as_of"], "days": days, "teams": d["teams"], "kinds": kinds, "groups": groups,
            "kind_days": kind_days, "links": d["links"], "usage": d["usage"], "study": d["study"],
            **{key: d[key] for key in ("unlinked", "starts") if key in d}}


def write(paths, data, keep, flow, outdir, map_path):
    text = "window.REPLAY = " + json.dumps(build(paths, data, keep, flow), separators=(",", ":")) + ";\n"
    ex.publish(os.path.join(outdir, "replay.js"), text, map_path)
