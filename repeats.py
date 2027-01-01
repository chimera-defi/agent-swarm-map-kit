#!/usr/bin/env python3
"""Repeat counts for bus messages and wake outcomes, read-only.

Aggregate counts only: message text is read to tell repeats apart, then dropped. No text,
names or amounts leave this module.
"""
import argparse
import re
import sqlite3
import sys
import urllib.parse

import extract as ex
import turns

DAY = 86400
_UUID_RX = re.compile(r"\b[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}\b")
_HASH_RX = re.compile(r"\b(?:0x)?[0-9a-fA-F]{8,}\b")
_ID_RX = re.compile(r"\b(?=[A-Za-z0-9_-]{8,}\b)(?=[A-Za-z0-9_-]*\d)(?=[A-Za-z0-9_-]*[A-Za-z])[A-Za-z0-9_-]+\b")
_DIGIT_RX = re.compile(r"\d+")


def pct(n, d):
    return "%.1f%%" % (100.0 * n / d) if d else "-"


def num(n):
    return format(n, ",")


def mask_template(summary):
    """A summary with UUIDs, hashes, ids and digits masked."""
    s = _UUID_RX.sub("<id>", summary or "")
    s = _HASH_RX.sub("<hash>", s)
    s = _ID_RX.sub("<id>", s)
    s = _DIGIT_RX.sub("<n>", s)
    return " ".join(s.split())


def repeat_counts(rows, window=DAY):
    """rows: [(sender, recipient, summary, ts)] -> (n, exact, template) within window seconds."""
    rows = sorted(rows, key=lambda r: r[3])
    seen, templates, exact, template = {}, {}, 0, 0
    for sender, recipient, summary, ts in rows:
        key = (sender, recipient, summary)
        tmpl = (sender, recipient, mask_template(summary))
        if key in seen and ts - seen[key] <= window:
            exact += 1
        elif tmpl in templates and ts - templates[tmpl] <= window:
            template += 1
        seen[key] = ts
        templates[tmpl] = ts
    return len(rows), exact, template


def bus_rows(bus_db, now):
    try:
        conn = sqlite3.connect("file:%s?mode=ro" % urllib.parse.quote(bus_db or "/dev/null", safe="/"), uri=True)
        rows = conn.execute("select sender,recipient,summary,created_at from coordination_messages").fetchall()
        conn.close()
    except sqlite3.Error:
        return []
    out = []
    for sender, recipient, summary, at in rows:
        ts = ex.parse_iso(at)
        if 0 < ts <= now:
            out.append((sender or "", recipient or "", summary or "", ts))
    return out


def message_repeats(bus_db, now):
    rows = bus_rows(bus_db, now)
    n, exact, template = repeat_counts(rows)
    since = ex.day_of(min(r[3] for r in rows)) if rows else ""
    return {"n": n, "exact": exact, "template": template, "since": since}


def wake_outcomes(keep, as_of):
    """Mailbox-wake turns from the transcripts already in keep; None when there are none."""
    scans = (keep or {}).get("claude_scans") or (keep or {}).get("transcripts")
    if not scans:
        return None
    paths = scans.keys() if isinstance(scans, dict) else scans
    now = ex.parse_iso(as_of)
    seen, n, idle, first = set(), 0, 0, None
    for path in paths:
        if not isinstance(path, str):
            continue
        try:
            recs = turns.split_transcript(path, limits={"now": now})
        except (OSError, ValueError):
            continue
        for rec in recs:
            if rec["ts"] > now or rec["opener"] != turns.OP_MAILBOX:
                continue
            uid = rec["uuid"]
            key = uid or (rec["path"], rec["ts"])
            if key in seen:
                continue
            seen.add(key)
            n += 1
            idle += rec["outcome"] != "led"
            first = rec["ts"] if first is None else min(first, rec["ts"])
    if not n:
        return None
    return {"n": n, "idle": idle, "since": ex.day_of(first)}


def section(bus_db, keep, as_of):
    now = ex.parse_iso(as_of)
    msg = message_repeats(bus_db, now)
    wake = wake_outcomes(keep, as_of)
    stats = [
        ["Exact repeats", pct(msg["exact"], msg["n"]),
         "%s of %s bus messages, same sender, recipient and summary within 24 h%s" % (
             num(msg["exact"]), num(msg["n"]), ", since %s" % msg["since"] if msg["since"] else "")],
        ["Repeated templates", pct(msg["template"], msg["n"]),
         "%s of %s bus messages, same after masking digits, hashes and ids, exact repeats excluded%s" % (
             num(msg["template"]), num(msg["n"]), ", since %s" % msg["since"] if msg["since"] else "")],
    ]
    if wake:
        stats.append(["Mailbox-started turns with no edit, queue or Git command", pct(wake["idle"], wake["n"]),
                      "%s of %s mailbox-started turns, since %s" % (num(wake["idle"]), num(wake["n"]), wake["since"])])
    return {
        "id": "repeats", "title": "Repeated messages and wakes",
        "line": "Bus messages up to %s, each row compared with earlier rows within 24 hours. A template is the same "
                "sender, recipient and summary after masking digits, hashes and ids. A mailbox-started turn is a session turn "
                "that new mail opened, counted from the session records, not from the watcher's wake-up actions. A reply "
                "alone records no edit, queue or Git command. "
                "Command: `uv run python repeats.py --as-of %s`." % (as_of, as_of),
        "stats": stats,
        "tables": [],
    }


def report(paths, as_of=None):
    as_of = as_of or ex.now_iso()
    s = section(paths["bus_db"], {}, as_of)
    out = ["# Repeated messages and wakes", "", "As of %s." % as_of, "",
           "Command: `uv run python repeats.py --as-of %s`" % as_of, ""]
    out += ["- %s: %s (%s)" % tuple(x) for x in s["stats"]]
    return "\n".join(out) + "\n"


def main(argv=None):
    ap = argparse.ArgumentParser(description="Repeat counts for bus messages and wake outcomes")
    ap.add_argument("--as-of")
    args = ap.parse_args(argv)
    sys.stdout.write(report(ex.default_paths(), args.as_of))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
