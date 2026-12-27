#!/usr/bin/env python3
"""Who talks to what: You -> groups of agents -> shared channels. One pass writes every data file.

extract.py finds the agents and their messages. This file groups the agents by team, agent kind, job type
and repository, counts what each group sends through each channel, and has data.js, flow.js, work.js,
COUNTS.md and WORK.md written with one as-of time (docs/SCHEMA.md). Every number is a count of records;
what has no record is listed in "notes".

Run it as:  uv run swarmmap.py build
"""
import argparse
import json
import os
import re
from collections import Counter, defaultdict

import compare
import extract as ex
import replay
import surfaces
import tokens
import work
from calls import cached_calls, server_label
from kinds import JOBS, KINDS, classify
from repos import UNKNOWN, chain
from teams import (ABOUT, ABOUT_TAIL, GROUPS, LEAD, NO_TEAM, RESEARCH, TAIL_LABEL, group_of, place_agents,
                   repo_keys)

VIEWS = (("team", "Team"), ("kind", "Agent kind"), ("job", "Job type"), ("repo", "Repository"))
NOBODY = ("",) * len(VIEWS)
PERIODS = [("all", "All", "", "9999")] + list(ex.WINDOWS)
PARTIES = {"chatgpt": "ChatGPT", "app": "Claude app", "you": "You", "script": "Scripts and timers", **ex.config.SETTINGS["parties"]}
CHANNELS = (
    # key, label (a phone has room for two short lines; surfaces.py has the full names), what one unit is,
    # words for node -> channel and channel -> node, the counts that make its one number
    ("bus", "Message bus", "messages", "sent", "received", ("",)),
    ("crss", "Direct session message", "messages typed into a session", "sent", "received", ("out",)),
    ("peer", "Direct messages", "messages", "sent", "received", ("out",)),
    ("agents", "Subagents", "agents started", "start calls", "agents run", ("in",)),
    ("queue", "Job queue", "jobs", "add commands", "jobs run", ("in",)),
    ("memory", "Memory and rule files", "file calls", "writes", "reads", ("out", "in")),
    ("ledger", "Task lists and reports", "file calls", "writes", "reads", ("out", "in")),
    ("mcp", "Browser, MCP tools", "tool calls", "calls", "", ("out",)),
)
TONES = {"lead": 0, "sub": 1, "script": 2, "codex": 3, "q-deepseek": 4}  # the map's colours, in map.js's order; 5 = any other queue job
NOTES = {
    "memory": "A shell read or write counts when its text matches the store pattern, including a relative path after cd. Quoted reads are missed, some quoted writes count, and files loaded at session start are excluded.",
    "queue": "A command that adds several jobs in a loop counts once.",
    "bus": "A mailbox several sessions had in turn counts for the group they share, else as shared across groups.",
    "peer": "Direct messages count when sent. Only Claude marks received messages.",
    "mcp": "MCP calls leave out the Claude app's own controls.",
}


def slots():
    return [0] * len(PERIODS)


def add(row, day, n=1):
    for i, (_key, _label, first, last) in enumerate(PERIODS):
        if first <= day <= last:
            row[i] += n


def summed(rows):
    return [sum(col) for col in zip(slots(), *rows)]


def agents_of(keep):
    """-> {transcript: agent id}."""
    agent_of = {}
    for path, r in keep["claude_scans"].items():
        base = os.path.basename(path).split(".")[0]
        agent_of[path] = ("claude-sub:%s:%s" % (path.split("/subagents/")[0].rsplit("/", 1)[-1], base)
                          if "/subagents/" in path else keep["sid_index"].get(r["sid"] or base, ""))
    for path, r in keep["codex_scans"].items():
        sid = r["sid"] or os.path.basename(path).split(".")[0]
        agent_of[path] = keep["codex_into"].get(sid, "codex:" + sid)
    return agent_of


def typed_turns(keep, cell):
    """Turns of you, clicked suggestions and unknown senders, by extract.py's own rules run once per cell."""
    turn_days, by_key, seen, out = {}, defaultdict(list), set(), defaultdict(slots)
    for turn in keep["turns"]:
        by_key[cell.get(keep["sid_index"].get(turn[6]), NOBODY)].append(turn)
    for at, turns in by_key.items():
        ex.classify_turns(turns, keep["mirror"], turn_days.setdefault(at, {}), {}, keep["send_index"])
    for sid, r in sorted(keep["codex"].items(), key=lambda kv: (kv[1]["ts"], kv[0])):
        at = cell.get(keep["codex_into"].get(sid, "codex:" + sid), NOBODY)
        ex._count_once(turn_days.setdefault(at, {}), r["turns"], seen)
    for at, sources in turn_days.items():
        for source, days in sources.items():
            typed = source in ("claude_you_app", "claude_you_desktop") or source.startswith("codex:") and source != "codex:codex_exec"
            name = "you" if typed else {"claude_you_clicked": "clicked", "claude_unclassified": "unknown"}.get(source)
            for day, n in days.items() if name else ():
                add(out[at, name], day, n)
    return out


def build(paths, data, keep):
    """-> the FLOW object, {(channel, direction): {day: count}}."""
    PERIODS[1:] = ex.WINDOWS
    now, nodes, sid_index, find = ex.parse_iso(data["as_of"]), keep["nodes"], keep["sid_index"], keep["find"]
    scans = dict(keep["claude_scans"], **keep["codex_scans"])
    agent_of, repo = agents_of(keep), keep["repo"]
    unrecorded = set()
    home, tail, how = place_agents(nodes, keep.get("repo"), keep.get("briefs"), unrecorded)
    what, models = classify(nodes, scans, agent_of, keep["attempts"])
    keep.update(home=home, what=what)
    sizes = [Counter(repo[nid] for nid, n in nodes.items() if first <= ex.day_of(n["ts"]) <= last) for _k, _l, first, last in PERIODS]
    repo_key, labels = repo_keys(sorted(set(repo.values())), sizes)
    cell = {nid: (home[nid], *what[nid], repo_key[repo[nid]]) for nid in nodes}

    flow, outside, agents, pairs = (defaultdict(slots) for _ in range(4))
    days = defaultdict(Counter)  # one total per channel and direction, also for COUNTS.md
    runs = defaultdict(lambda: [Counter() for _ in PERIODS])
    mix = defaultdict(lambda: [[0] * (len(TONES) + 1) for _ in PERIODS])

    def count(at, channel, direction, day, n=1, part=""):
        add(flow[at, channel, direction, part], day, n)
        days[channel, direction][day] += n

    def mailbox(box, ts):
        """The cell of a mailbox, as far as the sessions of that name agree on it, else who it is."""
        if ex.bus_party(box):
            return NOBODY, PARTIES[ex.bus_party(box)]
        near = [set(values) for values in zip(*(cell[nid] for nid in find(box, ts)))] or [()] * len(VIEWS)
        at = tuple(next(iter(values)) if len(values) == 1 else "" for values in near)
        at = (group_of(ex._bare(box)) or at[0],) + at[1:]
        return at, "" if any(at) else "Other mailboxes"

    for nid, n in nodes.items():
        at, day = cell[nid], ex.day_of(n["ts"])
        add(agents[at], day)
        for i, (_key, _label, first, last) in enumerate(PERIODS):
            if first <= day <= last:
                runs[at][i][n["swarm_key"], n["swarm_label"], day] += 1
        for i, (_key, _label, first, last) in enumerate(PERIODS):
            if first <= day <= last:
                mix[home[nid], n["swarm_key"], n["swarm_label"]][i][TONES.get(what[nid][0], len(TONES))] += 1
        if n["family"] == "swarm":
            count(at, "queue", "in", day)
        elif nid.startswith("claude-sub:") or n.get("parent"):
            count(at, "agents", "in", day)

    for sender, recipient, ts, _copy, drawn in keep["bus"]:
        day, ends = ex.day_of(ts), []
        days["bus", ""][day] += 1
        for box, direction in ((sender, "out"), (recipient, "in")):
            at, who = mailbox(box, ts)
            ends.append(at)
            add(outside["bus", who, direction] if who else flow[at, "bus", direction, ""], day)
        if not drawn:
            add(pairs[tuple(ends)], day)
    for (sender, day), n in keep["send_days"].items():
        count(cell.get(sender, NOBODY), "crss", "out", day, n)
    for (_a, b, at), n in keep["send_edges"].items():
        count(cell[b], "crss", "in", ex.day_of(at), n)
    for ts, _name, _sid, _task, to in keep["peers"]:
        count(cell.get(sid_index.get(to), NOBODY), "peer", "in", ex.day_of(ts))
    for edges in (keep["send_edges"], keep["peer_edges"]):
        for (a, b, at), n in edges.items():
            add(pairs[cell[a], cell[b]], ex.day_of(at), n)

    # tool calls: a call copied into a resumed or forked transcript counts once, in the earliest
    calls, seen = cached_calls(paths, scans), set()
    for path in sorted(calls, key=lambda p: (scans[p]["ts"], p)):
        for cid, ts, channel, direction, part in calls[path]:
            mark = (cid, channel, direction, part)
            if ts > now or cid and mark in seen:
                continue
            seen.add(mark)
            count(cell.get(agent_of[path], NOBODY), channel, direction, ex.day_of(ts), 1, part and server_label(part))
    team_names = {k: label for k, label, _rx in GROUPS}
    labels.update({k: label for k, label, _rx in GROUPS})
    labels.update([NO_TEAM, *KINDS, *JOBS])
    order = {"kind": [k for k, _label in KINDS], "job": [k for k, _label in JOBS]}
    you, channels = typed_turns(keep, cell), channel_rows(outside, days)
    team_labels = {**labels, RESEARCH: "Research projects", "tail": TAIL_LABEL}
    about = {**{k: "Agents counted under the team %s." % label for k, label, _rx in GROUPS}, **ABOUT, "tail": ABOUT_TAIL % len(tail)}
    views = [dict(key=key, label=label, **view(
        i, team_labels if key == "team" else labels, order.get(key), agents, runs, you, flow, pairs)) for i, (key, label) in enumerate(VIEWS)]
    lead_work = defaultdict(slots)
    for nid, n in nodes.items():
        root = chain(nodes, nid)[-1]
        if nid != root["id"] and home.get(root["id"]) == LEAD[0]:
            target = home.get(nid)
            if target and target not in (LEAD[0], "tail", "general", NO_TEAM[0]):
                add(lead_work[target], ex.day_of(n["ts"]))
    alone = defaultdict(slots)
    for nid in unrecorded:
        add(alone[home[nid]], ex.day_of(nodes[nid]["ts"]))
    for v in views:
        if v["key"] != "team":
            continue
        for node in v["nodes"]:
            node["unrecorded"] = alone.get(node["key"], slots())
            node["about"] = about.get(node["key"], "")
            if node["key"] == LEAD[0]:
                node["work"] = [{"key": k, "label": team_labels.get(k, k), "n": row}
                                for k, row in sorted(lead_work.items(), key=lambda kv: (-kv[1][0], kv[0]))]
    dates, lost = surfaces.timeline(paths, now)
    notes = [NOTES[c["key"]] for c in channels if c["n"][0] and c["key"] in NOTES] + lost
    if sum(how.values()):
        notes.append("Of %s queue jobs, %s count for the team that queued them, %s for the repository they worked in, %s for neither." % tuple(
            format(x, ",") for x in (sum(how.values()), how["lead"], how["repository"], how["none"])))
    if sizes[0][UNKNOWN]:
        notes.append("%s of %s agents have no repository on record." % (format(sizes[0][UNKNOWN], ","), format(len(nodes), ",")))
    if unrecorded:
        notes.append("%s runs are counted with their lead session's team with no record of their own work (what they worked on is unknown)." % format(len(unrecorded), ","))
    return {"as_of": data["as_of"], "periods": [{"key": k, "label": label} for k, label, _first, _last in PERIODS],
            "you": {"label": PARTIES.get("you", "You"), **{k: summed(row for (_at, kind), row in you.items() if kind == k) for k in ("you", "clicked", "unknown")}},
            "kinds": [{"key": k, "label": label, "models": models.get(k, [])} for k, label in KINDS],
            "cells": [[*at[:3], row, at[3]] for at, row in sorted(agents.items())],
            "views": views, "inside": inside(views[0], mix), "channels": channels, "surfaces": surfaces.surfaces(paths, keep, channels, days, now),
            "timeline": dates, "tokens": token_shares(paths, keep, agent_of, home, views[0], now), "notes": notes}, days


def inside(teams, mix):
    """The six biggest teams, each with its five largest swarms: name, agents, agents by colour of the map,
    and the same per period. Folds and catch-alls are no teams."""
    raw = defaultdict(list)
    for (team, key, label), periods in mix.items():
        raw[team].append((key, label, periods))

    def is_id(label):
        base = label.split(" · ", 1)[0]
        return bool(re.fullmatch(r"[A-Za-z]{1,2}", base) or base.startswith(("ah_", "ah-")))

    def readable(key, label, repo):
        base, sep, date = label.partition(" · ")
        if is_id(label):
            role = "lead session" if key.startswith(("claude", "codex")) else "queue job"
            return role + (sep + date if sep else "")
        if repo:
            if base == repo:
                return date if sep else "lead session"
            if base == "queue jobs in " + repo:
                return "queue jobs"
        return label

    out = []
    for n in teams["nodes"]:
        if n["key"] in ("tail", "oneshot", "queue", "general"):
            continue
        items, repos = raw[n["key"]], set()
        for key, label, _periods in items:
            base = label.split(" · ", 1)[0]
            if is_id(label):
                continue
            if base.startswith("queue jobs in "):
                repos.add(base[len("queue jobs in "):])
            elif base not in ("landing jobs", "automatic reviews", "queue jobs, folder not recorded") and not base.startswith("queue jobs"):
                repos.add(base)
        repo = next(iter(repos)) if len(repos) == 1 else ""
        rows = []
        for i in range(len(PERIODS)):
            # One row per swarm: two swarms can read the same and must stay apart.
            swarms = sorted([[readable(key, label, repo), sum(periods[i]), list(periods[i])]
                             for key, label, periods in items if sum(periods[i])], key=lambda r: (-r[1], r[0], r[2]))[:5]
            rows.append({"agents": n["agents"][i], "swarms": swarms})
        out.append({"label": n["label"], "agents": n["agents"][0], "swarms": rows[0]["swarms"], "periods": rows})
    return out[:6]


def token_shares(paths, keep, agent_of, home, teams, now):
    """Claude tokens by type, role, model, team and session, for the transcripts of the two windows."""
    scans, label = keep["claude_scans"], {n["key"]: n["label"] for n in teams["nodes"]}
    start = ex.parse_iso(ex.WINDOWS[0][2] + "T00:00Z")
    files = sorted((p for p, r in scans.items() if r["last_ts"] >= start), key=lambda p: (scans[p]["ts"], p))
    place = {}
    for path in files:
        role = "workflow" if "/subagents/workflows/" in path else "sub" if "/subagents/" in path else (
            "script" if scans[path]["entry"].startswith("sdk") else "lead")
        session = os.path.basename(path.split("/subagents/")[0]).split(".")[0]
        place[path] = role, label.get(home.get(agent_of[path]), "Not placed"), session
    return tokens.shares(ex.scan_cached(paths, "usage", tokens.CACHE_VERSION, tokens.scan_usage, files)[0], files, place, now)


def merged(counts, dim):
    """Sum rows whose first key part is a cell, on one part of that cell ("" = unplaced)."""
    out = defaultdict(slots)
    for (at, *rest), row in counts.items():
        out[(at[dim], *rest)] = summed([out[(at[dim], *rest)], row])
    return out


def view(dim, labels, order, agents, runs, you, flow, pairs):
    """One grouping of the same agents: its groups, their links, what has no group, and the busiest pairs."""
    size = {at[0]: row for at, row in merged({(at,): row for at, row in agents.items()}, dim).items()}
    typed, links = merged(you, dim), defaultdict(dict)
    for (key, channel, direction, part), row in sorted(merged(flow, dim).items()):
        c = links[key].setdefault(channel, {})
        c[direction] = summed([c.get(direction, slots()), row])
        if part:
            c.setdefault("parts", {})[part] = row
    big = defaultdict(lambda: [defaultdict(Counter) for _ in PERIODS])
    for at, periods in runs.items():
        for mine, more in zip(big[at[dim]], periods):
            for (swarm, label, day), count in more.items():
                mine[swarm, label][at[2], day] += count

    def largest(group):
        totals = {key: counts.total() for key, counts in group.items()}
        rows = []
        for key in sorted(group, key=lambda k: (-totals[k], k[::-1]))[:5]:
            jobs, dates = Counter(), []
            for (job, day), count in group[key].items():
                jobs[job] += count
                dates.append(day)
            rows.append([key[1], totals[key], dict(sorted(jobs.items())), min(dates), max(dates)])
        return rows

    last = ("tail", UNKNOWN) if VIEWS[dim][0] == "repo" else ()
    nodes = [{"key": key, "label": labels[key], "agents": size[key],
              "swarms": [largest(c) for c in big[key]],
              **{k: typed.get((key, k), slots()) for k in ("you", "clicked", "unknown")}, "channels": links.get(key, {})}
             for key in sorted(size, key=lambda k: (k in last, order.index(k) if order else -size[k][0], k))]
    cross = defaultdict(slots)
    for (a, b), row in pairs.items():
        ends = tuple(sorted((a[dim], b[dim])))
        if ends[0] and ends[0] != ends[1]:
            cross[ends] = summed([cross[ends], row])
    top = {p for i in range(len(PERIODS)) for p in sorted(cross, key=lambda p: (-cross[p][i], p))[:10] if cross[p][i]}
    if VIEWS[dim][0] == "team":
        top |= {p for p in cross if LEAD[0] in p}
    return {"nodes": nodes, "unplaced": links.get("", {}),
            "pairs": [{"a": a, "b": b, "n": cross[a, b]} for a, b in sorted(top, key=lambda p: (-cross[p][0], p))]}


def channel_rows(outside, days):
    total = defaultdict(slots)
    for at, by_day in days.items():
        for day, n in by_day.items():
            add(total[at], day, n)
    rows = []
    for key, label, unit, w_out, w_in, counted in CHANNELS:
        who = defaultdict(dict)
        for (channel, name, direction), row in sorted(outside.items()):
            if channel == key and row[0]:
                who[name][direction] = row
        both = total.get(("bus", "")) if key == "bus" else None  # every bus message is sent and received
        rows.append({"key": key, "label": label, "unit": unit, "out_label": w_out, "in_label": w_in,
                     "n": summed(total[key, d] for d in counted),
                     **{d: both or total.get((key, d), slots()) for d in ("out", "in")},
                     "outside": [dict(label=name, **row) for name, row in who.items()]})
    return rows


def write_flow(flow, outdir, map_path):
    text = "window.FLOW = " + json.dumps(flow, separators=(",", ":"), ensure_ascii=False) + ";\n"
    ex.publish(os.path.join(outdir, "flow.js"), text, map_path)


def run(paths, outdir, as_of=None, map_path=None):
    """One pass over every source, then every data file, all as they stood at as_of (now, if none is given)."""
    keep, map_path = {}, map_path or ex.neutral_map_path()
    data, meta = ex.extract(paths, keep, as_of)
    flow, days = build(paths, data, keep)
    data["compare"] = compare.build(keep, days, data["as_of"])
    compare.fill_months(data["months"], days, keep["bus"])
    ledger = work.extract(paths, keep, data["as_of"], days, flow["tokens"])
    ex.write_outputs(data, meta, outdir, map_path)
    write_flow(flow, outdir, map_path)
    work.write_outputs(ledger, outdir, map_path)
    replay.write(paths, data, keep, flow, outdir, map_path)
    return data, flow, ledger


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("folder", nargs="?", default=os.path.join(ex.ROOT, "data"))
    ap.add_argument("--as-of", help="count nothing later than this UTC time")
    args = ap.parse_args()
    data, flow, _ledger = run(ex.default_paths(), args.folder, args.as_of)
    print("wrote %s: %d agents as of %s, %s" % (args.folder, data["total"], data["as_of"], ", ".join(
        "%d by %s" % (len(v["nodes"]), v["key"]) for v in flow["views"])))
    print("\n".join(note for note in flow["notes"] if note not in NOTES.values()))


if __name__ == "__main__":
    main()
