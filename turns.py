#!/usr/bin/env python3
"""Turns per opener: what started a Claude turn, who sent it, and what the reply did.

The splitter reads the text of each user record (extract.scan_claude keeps only its hash) and
tags it with extract.normalize_turn_text and extract._turn_tag. One turn ends at the next user
record of the same transcript; assistant records in between are its reply and tool calls.
Opener is how the turn arrived, sender is who it came from (classify_turns rules), outcome is
edit/queue/git ("led"), text-only reply ("replied"), or neither ("nothing done").
Tokens reuse tokens.scan_usage/weigh; calls reuse calls.tool_calls/classify_call and repl.commands.
Aggregate counts only: no turn text is printed, written or stored in the report.
"""
import argparse
import bisect
import collections
import json
import os
import re
import sys
from datetime import datetime, timezone

import calls
import extract as ex
import repl
import tokens

OP_MAILBOX = "mailbox wake"
OP_SWARM = "swarm notice"
OP_SCRIPT = "script text"
OP_SUBAGENT = "subagent finished"
OP_OPERATOR = "operator"
OP_UNKNOWN = "sender unknown"
OP_ORDER = (OP_MAILBOX, OP_SWARM, OP_SCRIPT, OP_SUBAGENT, OP_OPERATOR, OP_UNKNOWN)
WHO_ORDER = ("agent", "operator", "unknown")
OUTCOMES = ("led", "replied", "nothing")
SUB_SCRIPT = ("timers", "briefs", "session-to-session", "notices", "unknown")
EDIT_TOOLS = ("Write", "Edit", "MultiEdit", "NotebookEdit", "apply_patch")
_RX_GIT = re.compile(r"(?:^|[;&|(\n`]|\b(?:do|then|cmd|command)\s+|\\n)\s*"
                     r"(?:(?:\w+=\S*|timeout \w+|rtk|proxy|batch)\s+)*"
                     r"(?:[\w/.~-]*/)?git\s+(?!-advice\b|--version\b)")
_RX_SHELL_EDIT = re.compile(
    r"(?:^|[;&|(\n`]|\b(?:do|then)\s+)\s*(?:(?:\w+=\S*|timeout \w+|rtk|proxy|batch)\s+)*"
    r"(?:sed\s+-i\b|tee\b|cp\s|mv\s|rm\s|mkdir\s|touch\s|install\s|patch\s|apply_patch\b)"
    r"|(?:^|[^0-9>])>{1,2}\s*(?!/dev/null|&)[^\s]")
_RX_INLINE_WRITE = re.compile(r"\.write_text\(|\.write\(|open\([^)]*['\"][wa]['\"]|writeFile|Path\([^)]*\)\.write")


def _user_text(o):
    msg = o.get("message") if isinstance(o.get("message"), dict) else {}
    cont = msg.get("content")
    if isinstance(cont, list):
        return "".join(x.get("text") or "" for x in cont
                       if isinstance(x, dict) and x.get("type") in ("text", "input_text"))
    return cont if isinstance(cont, str) else ""


def _assistant_parts(o):
    msg = o.get("message") if isinstance(o.get("message"), dict) else {}
    cont = msg.get("content")
    text, tools = [], []
    if isinstance(cont, list):
        for b in cont:
            if not isinstance(b, dict):
                continue
            if b.get("type") == "text" and b.get("text"):
                text.append(b["text"])
            if b.get("type") == "tool_use":
                tools.append((b.get("name") or "", b.get("input") or {}))
    return "".join(text), tools, msg.get("id") or ""


def _offer_texts(tools, offered):
    for name, inp in tools:
        if name == ex.SUGGEST_TOOL and isinstance(inp, dict):
            for a in inp.get("actions") or []:
                for v in ((a.get("message"), a.get("label")) if isinstance(a, dict) else ()):
                    if isinstance(v, str) and v.strip():
                        offered.add(ex._sha(ex.normalize_turn_text(v)))


def _safe_ts(v):
    try:
        return int(v)
    except (TypeError, ValueError):
        return ex.parse_iso(str(v)) if isinstance(v, str) else 0


def split_turns(path, raw=None, mirror=None, send_index=None, now=None):
    """Importable turn splitter for one Claude transcript.

    -> list of dicts: ts, uuid, session, kind, tag, remote, is_cli, opened, sender, text.
    Text stays in memory: callers must not print or store it. mirror/send_index are optional
    (from extract.load_mirror_index / transcript sends) to tell an unmarked agent message apart.
    """
    raw = ex.read_all(path) if raw is None else raw
    if not raw:
        return []
    cwd = ex._rx(ex._RX_CWD, raw)
    sid = ex._rx(ex._RX_SID, raw) or os.path.basename(path).split(".")[0]
    mirror = mirror or {}
    send_index = send_index or {}
    out, offered = [], set()
    for line in raw.split(b"\n"):
        if b'"type":"assistant"' in line:
            try:
                o = json.loads(line)
            except ValueError:
                continue
            if isinstance(o, dict) and o.get("type") == "assistant":
                if now is not None and ex.parse_iso(o.get("timestamp")) > now:
                    continue
                _txt, tools, _mid = _assistant_parts(o)
                _offer_texts(tools, offered)
            continue
        if b'"type":"user"' not in line:
            continue
        try:
            o = json.loads(line)
        except ValueError:
            continue
        if not isinstance(o, dict) or o.get("type") != "user":
            continue
        orig = o.get("origin") if isinstance(o.get("origin"), dict) else {}
        kind = orig.get("kind")
        ent = o.get("entrypoint")
        ts = ex.parse_iso(o.get("timestamp"))
        if not ts:
            continue
        if now is not None and ts > now:
            continue
        is_cli = ent == "cli"
        if kind == "peer":
            text = ex.normalize_turn_text(_user_text(o))
            out.append({"ts": ts, "uuid": o.get("uuid") or "", "session": sid, "kind": "peer",
                        "tag": "", "remote": False, "is_cli": is_cli, "opened": OP_SCRIPT,
                        "sender": "agent", "text": text, "ent": ent, "cwd": cwd})
            continue
        if o.get("isMeta") or ent not in ("cli", "claude-desktop"):
            continue
        if kind == "task-notification":
            text = ex.normalize_turn_text(_user_text(o))
            out.append({"ts": ts, "uuid": o.get("uuid") or "", "session": sid, "kind": kind,
                        "tag": "", "remote": False, "is_cli": is_cli, "opened": OP_SUBAGENT,
                        "sender": "agent", "text": text, "ent": ent, "cwd": cwd})
            continue
        if kind != "human":
            continue
        text = ex.normalize_turn_text(_user_text(o))
        h = ex._sha(text)
        tag = ex._turn_tag(text, is_cli)
        remote = bool(o.get("queueSkipSlashCommands"))
        clicked = h in offered
        times = mirror.get(h) if h != ex._EMPTY_HASH else None
        sent = is_cli and any(-ex.SEND_EARLY <= ts - t <= ex.SEND_WINDOW and src != sid
                              for t, src in send_index.get(h, ()))
        if clicked and (remote or not is_cli):
            sender = "operator"
        elif remote:
            sender = "operator"
        elif times and any(abs(t - ts) <= ex.MIRROR_WINDOW for t in times):
            sender = "agent"
        elif sent:
            sender = "agent"
        elif tag:
            sender = "agent"
        elif not is_cli:
            sender = "operator"
        else:
            sender = "unknown"
        if sender == "operator":
            opened = OP_OPERATOR
        elif tag == "mailbox-watch":
            opened = OP_MAILBOX
        elif tag == "swarm-job":
            opened = OP_SWARM
        elif tag in ("crss", "timers", "lead", "brief") or sender == "agent":
            opened = OP_SCRIPT
        else:
            opened = OP_UNKNOWN
        out.append({"ts": ts, "uuid": o.get("uuid") or "", "session": sid, "kind": kind,
                    "tag": tag, "remote": remote, "is_cli": is_cli, "clicked": clicked,
                    "opened": opened, "sender": sender, "text": text, "ent": ent, "cwd": cwd})
    return out


def opener_sub(t):
    """For script-text turns: the record-proven subtype, else unknown; empty for other openers."""
    if t.get("opened") != OP_SCRIPT:
        return ""
    if t.get("kind") == "peer" or t.get("tag") == "lead":
        return "session-to-session"
    return {"timers": "timers", "brief": "briefs", "crss": "notices"}.get(t.get("tag") or "", "unknown")


def _shells(name, inp, env, writes):
    """Shell commands a tool call ran: Bash/exec text, or REPL scripts expanded by repl.py."""
    if name.lower() in ("bash", "exec"):
        cmd = inp.get("command") if isinstance(inp, dict) else None
        if isinstance(cmd, list):
            cmd = cmd[-1] if cmd else ""
        return [cmd] if isinstance(cmd, str) and cmd else []
    if name == "REPL" and isinstance(inp, dict) and isinstance(inp.get("code"), str):
        return list(repl.commands(inp["code"], env,
                                  lambda p, text: writes.append(p) if isinstance(p, str) else None))
    return []


def _productive(name, inp, env):
    """-> (is_edit, is_queue, is_git) for one call."""
    hits = calls.classify_call(name, inp)
    queue = any(k == "queue" and d == "out" for k, d, _p in hits)
    edit = name in EDIT_TOOLS or any(k in ("ledger", "memory") and d == "out" for k, d, _p in hits)
    git = False
    writes = []
    for cmd in _shells(name, inp, env, writes):
        if _RX_GIT.search(cmd):
            git = True
        body = ex._heredocs(cmd)[0] if "<<" in cmd else cmd
        if _RX_SHELL_EDIT.search(body):
            edit = True
        if ("python" in body or "node" in body) and _RX_INLINE_WRITE.search(body):
            edit = True
    if writes:
        edit = True
    return edit, queue, git


def transcript_events(path, raw, limits=None):
    """-> (turns, (text_of, calls_of)): turns from split_turns plus assistant text/calls in each turn."""
    limits = limits or {}
    turns = split_turns(path, raw, limits.get("mirror"), limits.get("send_index"), limits.get("now"))
    if not turns:
        return [], ([], [])
    times = [t["ts"] for t in turns]
    now = limits.get("now")
    text_of = [[] for _ in turns]
    seen_text_uuid = set()
    for line in raw.split(b"\n"):
        if b'"type":"assistant"' not in line:
            continue
        try:
            o = json.loads(line)
        except ValueError:
            continue
        if not isinstance(o, dict) or o.get("type") != "assistant" or o.get("isVirtual"):
            continue
        uid = o.get("uuid") or ""
        if uid and uid in seen_text_uuid:
            continue
        seen_text_uuid.add(uid)
        ts = ex.parse_iso(o.get("timestamp"))
        if now is not None and ts > now:
            continue
        i = bisect.bisect_right(times, ts) - 1
        if 0 <= i < len(turns):
            txt, _tools, _mid = _assistant_parts(o)
            if txt.strip():
                text_of[i].append(txt)
    calls_of = [[] for _ in turns]
    for cid, ts, name, inp in calls.tool_calls(raw):
        if now is not None and ts > now:
            continue
        i = bisect.bisect_right(times, ts) - 1
        if 0 <= i < len(turns):
            calls_of[i].append((name, inp))
    return turns, (text_of, calls_of)


def split_transcript(path, raw=None, limits=None):
    """Importable turn splitter with outcome: one dict per turn (text kept in memory only)."""
    raw = ex.read_all(path) if raw is None else raw
    turns, (text_of, calls_of) = transcript_events(path, raw, limits)
    env = {}
    out = []
    for i, t in enumerate(turns):
        edit = queue = git = False
        for name, inp in calls_of[i]:
            e, q, g = _productive(name, inp, env)
            edit = edit or e
            queue = queue or q
            git = git or g
        reply = "".join(text_of[i]).strip()
        outcome = "led" if (edit or queue or git) else ("replied" if reply else "nothing")
        out.append({"path": path, "ts": t["ts"], "uuid": t["uuid"], "session": t["session"],
                    "opener": t["opened"], "sub": opener_sub(t), "sender": t["sender"], "tag": t["tag"],
                    "outcome": outcome, "edit": edit, "queue": queue, "git": git,
                    "weight": 0.0, "text": t["text"], "reply_text": reply,
                    "tools": [n for n, _ in calls_of[i]]})
    return out


def collect(paths, since, as_of=None, keep_records=False):
    """Aggregate turns since a YYYY-MM-DD day (UTC). Returns counters and optional records."""
    as_of = as_of or ex.now_iso()
    now = ex.parse_iso(as_of)
    since_ts = ex.parse_iso(since + "T00:00Z")
    files = list(ex.walk_transcripts([paths["claude_projects"]]))
    scans, _hits, _total = ex.transcript_cache(paths, files)
    scans = {p: r for p, r in scans.items() if r and r.get("ts", 0) <= now}
    mirror = ex.load_mirror_index(ex.bus_rows(paths, now))
    send_index = collections.defaultdict(list)
    for p, r in scans.items():
        sid = r.get("sid") or os.path.basename(p).split(".")[0]
        for ts, _name, h, length, _key in r.get("sends") or []:
            if h and length >= ex.SEND_MIN_LEN and ts <= now:
                send_index[h].append((ts, sid))
    limits = {"mirror": mirror, "send_index": send_index, "now": now}

    records = []
    seen = set()
    for path, r in sorted(scans.items(), key=lambda kv: (kv[1].get("ts") or 0, kv[0])):
        if (r.get("last_ts") or 0) < since_ts:
            continue
        has_recent = any(_safe_ts(t[0]) >= since_ts for t in r.get("turns") or ())
        has_recent = has_recent or any(_safe_ts(e[1]) >= since_ts for e in r.get("events") or ())
        if not has_recent:
            continue
        raw = ex.read_all(path)
        for rec in split_transcript(path, raw, limits):
            uid = rec["uuid"]
            key = ("t", uid) if uid else ("t", path, rec["ts"], ex._sha(rec["text"]))
            if key in seen:
                continue
            seen.add(key)
            if rec["ts"] < since_ts:
                continue
            if not keep_records:
                rec = {k: v for k, v in rec.items() if k not in ("text", "reply_text", "tools")}
            records.append(rec)
    # weighted tokens: dedupe requests by message id, assign to the turn holding their time
    usage_files = sorted((p for p, r in scans.items() if (r.get("last_ts") or 0) >= since_ts),
                         key=lambda p: ((scans[p].get("ts") or 0), p))
    usage = ex.scan_cached(paths, "usage", tokens.CACHE_VERSION, tokens.scan_usage, usage_files)[0]
    by_path_turns = collections.defaultdict(list)
    for rec in records:
        by_path_turns[rec["path"]].append(rec)
    for rows in by_path_turns.values():
        rows.sort(key=lambda x: x["ts"])
    total_weight = 0.0
    unassigned_weight = 0.0
    weights_by_time = collections.defaultdict(float)
    turn_times = {p: ([r["ts"] for r in rows], rows) for p, rows in by_path_turns.items()}
    for path, ts, model, counts, advice, _calls in tokens.requests(usage, usage_files):
        if not (since_ts <= ts <= now):
            continue
        fam, weights = tokens.weigh(model, counts)
        w = sum(weights)
        for m, c in advice:
            _fam, ws = tokens.weigh(m, c)
            w += sum(ws)
        if not fam and not advice:
            # still spend: a model without a list price has zero weight, keep consistent with tokens.py
            pass
        total_weight += w
        weights_by_time[ts] += w
        times, rows = turn_times.get(path, ([], []))
        i = bisect.bisect_right(times, ts) - 1
        if 0 <= i < len(rows):
            rows[i]["weight"] += w
        else:
            unassigned_weight += w
    return {"since": since, "as_of": as_of, "records": records, "total_weight": total_weight,
            "unassigned_weight": unassigned_weight, "now": now,
            "weights_by_time": dict(weights_by_time)}


def week_of(ts):
    return ex.monday_of(ts)


def summarize(records, total_weight):
    """-> rows keyed (week, opener, sender) with counts and weighted token share."""
    buckets = collections.defaultdict(lambda: {"turns": 0, **{o: 0 for o in OUTCOMES}, "weight": 0.0})
    for r in records:
        b = buckets[(week_of(r["ts"]), r["opener"], r["sender"])]
        b["turns"] += 1
        b[r["outcome"]] += 1
        b["weight"] += r["weight"]
    rows = []
    for (week, opener, sender), b in sorted(buckets.items()):
        share = 100.0 * b["weight"] / total_weight if total_weight else 0.0
        rows.append({"week": week, "opener": opener, "sender": sender, "turns": b["turns"],
                     "led": b["led"], "replied": b["replied"], "nothing": b["nothing"],
                     "share": share})
    return rows


def window_total(result, start_ts):
    by_time = result.get("weights_by_time")
    if by_time is not None:
        return sum(w for t, w in by_time.items() if t >= start_ts)
    by_hour = result.get("weights_by_day")
    if by_hour:
        return sum(w for h, w in by_hour.items() if h >= start_ts)
    return result["total_weight"]


def outcome_rows(records, total, start_ts=None, end_ts=None, script=False):
    """-> per opener (and script subtype) turns and weighted tokens by outcome."""
    buckets = collections.defaultdict(lambda: {"turns": 0, **{o: 0 for o in OUTCOMES},
                                               "weights": {o: 0.0 for o in OUTCOMES}})
    for r in records:
        if start_ts is not None and r["ts"] < start_ts:
            continue
        if end_ts is not None and r["ts"] > end_ts:
            continue
        if script and r["opener"] != OP_SCRIPT:
            continue
        b = buckets[r.get("sub") if script else r["opener"]]
        b["turns"] += 1
        b[r["outcome"]] += 1
        b["weights"][r["outcome"]] += r["weight"]
    order = SUB_SCRIPT if script else OP_ORDER
    rows = []
    for name in order:
        b = buckets.get(name)
        if not b:
            continue
        tot = sum(b["weights"].values())
        rows.append({"name": name, "turns": b["turns"], "led": b["led"],
                     "replied": b["replied"], "nothing": b["nothing"],
                     "weights": b["weights"], "weight": tot,
                     "share": 100.0 * tot / total if total else 0.0})
    return rows


def _outcome_table(lines, rows, label):
    lines += ["| %s | Turns | Led | Replied only | Nothing done | Led wt | Replied wt | Nothing wt | Share |" % label,
              "|---|---:|---:|---:|---:|---:|---:|---:|---:|"]
    for r in rows:
        lines.append("| %s | %d | %d | %d | %d | %.0f | %.0f | %.0f | %.1f%% |" % (
            r["name"], r["turns"], r["led"], r["replied"], r["nothing"],
            r["weights"]["led"], r["weights"]["replied"], r["weights"]["nothing"], r["share"]))


def markdown(result):
    records, total = result["records"], result["total_weight"]
    rows = summarize(records, total)
    n = len(records)
    lines = [
        "# Turns by opener",
        "",
        "Period: since %s (UTC), as of %s. n=%d turns; weighted tokens n=%.0f (sum of relative weights). "
        "Share is each row's weighted tokens over all weighted requests in the period." % (
            result["since"], result["as_of"], n, total),
        "Command: `uv run python turns.py --since %s --out TURNS.md`" % result["since"],
        "",
        "| Week | Opener | Sender | Turns | Led (edit/queue/git) | Replied only | Nothing done | Token share |",
        "|---|---|---|---:|---:|---:|---:|---:|",
    ]
    for r in rows:
        lines.append("| %s | %s | %s | %d | %d | %d | %d | %.1f%% |" % (
            r["week"], r["opener"], r["sender"], r["turns"], r["led"], r["replied"], r["nothing"], r["share"]))
    # totals by opener and by sender
    lines += ["", "## By opener", "", "| Opener | Turns | Led | Replied only | Nothing done | Token share |",
              "|---|---:|---:|---:|---:|---:|"]
    ops = collections.defaultdict(lambda: {"turns": 0, **{o: 0 for o in OUTCOMES}, "weight": 0.0})
    whos = collections.defaultdict(lambda: {"turns": 0, **{o: 0 for o in OUTCOMES}, "weight": 0.0})
    for rec in records:
        for acc in (ops[rec["opener"]], whos[rec["sender"]]):
            acc["turns"] += 1
            acc[rec["outcome"]] += 1
            acc["weight"] += rec["weight"]
    for name in OP_ORDER:
        b = ops.get(name)
        if not b:
            continue
        lines.append("| %s | %d | %d | %d | %d | %.1f%% |" % (
            name, b["turns"], b["led"], b["replied"], b["nothing"],
            100.0 * b["weight"] / total if total else 0.0))
    lines += ["", "## By sender class", "", "| Sender | Turns | Led | Replied only | Nothing done | Token share |",
              "|---|---:|---:|---:|---:|---:|"]
    for name in WHO_ORDER:
        b = whos.get(name)
        if not b:
            continue
        lines.append("| %s | %d | %d | %d | %d | %.1f%% |" % (
            name, b["turns"], b["led"], b["replied"], b["nothing"],
            100.0 * b["weight"] / total if total else 0.0))
    now_ts = result.get("now") or ex.parse_iso(result["as_of"])
    since_ts = ex.parse_iso(result["since"] + "T00:00Z")
    windows = [("Since %s" % result["since"], since_ts, now_ts)]
    last7 = now_ts - 7 * 86400
    if last7 > since_ts:
        windows.append(("Last 7 days", last7, now_ts))
    for label, a, b in windows:
        total_w = window_total(result, a)
        lines += ["", "## %s: opener and outcome" % label, ""]
        _outcome_table(lines, outcome_rows(records, total_w, a, b), "Opener")
        lines += ["", "### %s: script text split" % label, ""]
        _outcome_table(lines, outcome_rows(records, total_w, a, b, script=True), "Script subtype")
    lines += ["", "Notes: opener and sender are separate: an operator turn may carry a launch brief, and a crss "
              "paste without the Remote Control mark is agent text when it matches a mirrored/sent message, "
              "otherwise sender unknown. Script text covers timers, lead/brief notices, Launcher/crss text and "
              "peer session messages. Nothing done means no edit (tool, REPL or shell write), queue (`swarm add`) or git command, and no "
              "assistant text reply. Token share counts advice calls where tokens.py lists them; unassigned "
              "requests (outside any turn window) are in the denominator (n=%.0f weighted)." % total]
    return "\n".join(lines) + "\n"


def main(argv=None):
    ap = argparse.ArgumentParser(description="Weekly turns per opener and sender class")
    ap.add_argument("--since", default=ex.HISTORY_FROM, help="first UTC day (YYYY-MM-DD)")
    ap.add_argument("--as-of", help="count nothing later than this UTC time")
    ap.add_argument("--out", help="write the markdown report here")
    args = ap.parse_args(argv)
    paths = ex.default_paths()
    result = collect(paths, args.since, args.as_of)
    text = markdown(result)
    if args.out:
        with open(args.out, "w", encoding="utf-8") as fh:
            fh.write(text)
    else:
        sys.stdout.write(text)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
