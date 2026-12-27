"""Every way messages and work move between agents, each counted from its own log, and the dates they arrived."""
from collections import Counter

import extract as ex
from queuelog import read_status

WAYS = (  # key, label ("" = as on the map), what it is in plain words, unit
    ("bus", "", "Mail between agents, people and scripts.", ""),
    ("crss", "", "Types into another running session.", ""),
    ("peer", "", "Messages sent directly between sessions.", ""),
    ("agents", "", "Helpers a session starts itself.", ""),
    ("queue", "", "Other models work alone from a written brief.", ""),
    ("branches", "Git branches handed back", "Queue jobs leave their commits on a branch.", "jobs that left commits"),
    ("memory", "", "Notes agents read and update.", ""),
    ("ledger", "", "Open work, requests and decisions.", ""),
    ("mcp", "", "Agents call external tools.", ""),
)
FIRST_JOB = "The first queue job"
EVENTS = ex.config.SETTINGS["events"]


def branches_left(tries):
    """Day of every queue job that left commits of its own; telemetry keeps both ends of a branch."""
    last = {}
    for r in tries:
        if r["head_sha"] and r["base_sha"] and r["head_sha"] != r["base_sha"]:
            last[r["base"]] = max(last.get(r["base"], 0), r["at"])
    return Counter(map(ex.day_of, last.values()))


def surfaces(paths, keep, channels, days, now):
    """-> [{key, label, what, unit, n, since}]. n: [all, before, after], None where the log had not begun."""
    own = {"branches": branches_left(keep["attempts"])}
    known, out = {c["key"]: c for c in channels}, []
    for key, label, what, unit in WAYS:
        c = known.get(key)
        dated = own.get(key) or Counter() if not c else Counter({d: 1 for at, by in days.items() if at[0] == key for d in by if d})
        since = min(dated, default="")
        n = c["n"] if c else [sum(dated.values())] + [
            None if not since or since > last else sum(v for d, v in dated.items() if first <= d <= last)
            for _key, _label, first, last in ex.WINDOWS]
        out.append({"key": key, "label": label or c["label"], "what": what, "unit": unit or c["unit"], "n": n, "since": since})
    return out


def timeline(paths, now):
    """-> [{date, label}], configured dates (UTC) and the queue's own log; notes on what could not be read."""
    rows = [{"date": str(e["day"]), "label": e["label"]} for e in EVENTS if str(e["day"]) <= ex.day_of(now)]
    log = read_status(paths["swarm"])
    if log:
        rows.append({"date": log[0][0][:10], "label": FIRST_JOB})
    return sorted(rows, key=lambda r: r["date"]), []
