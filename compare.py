"""Compare typical UTC days in two windows."""
import statistics
from collections import defaultdict

import extract as ex

DAY = 86400
# The table's row names by key. The public export takes them from here, so a row is never published unnamed.
LABELS = {
    "agents_claude": "Claude runs, script calls included", "agents_codex": "Codex runs", "agents_swarm": "Queue jobs",
    "agents_total": "All runs", "messages_bus": "Bus messages", "messages_send": "Direct session messages",
    "messages_peer": "Direct messages", "turns_you": "Your messages",
    "turns_clicked": "Suggested replies you clicked", "turns_unknown": "Terminal messages, sender unknown",
    "jobs_unusable": "Queue jobs with no usable result", "attempts_unusable": "Queue attempts with no usable result",
    "review_share": "Review share of queue job hours", "landing_share": "Landing share of queue job hours",
    "bus_scripts": "Bus messages sent by scripts and timers",
}


def number(x):  # halves go to the even number, as in the page's table
    return format(round(x), ",") if x >= 10 or x == int(x) else "%.1f" % x


def spans(now):
    """[(key, label, first day, last day, start, end)] of the two windows, the later one up to now."""
    out = []
    for key, label, first, last in ex.WINDOWS:
        lo, hi = ex.parse_iso(first + "T00:00Z"), ex.parse_iso(last + "T00:00Z") + DAY
        out.append((key, label, first, last, lo, max(lo, min(hi, now))))
    return out


def typical(daily, lo, hi):
    """{day: count} in one window -> its total, median day, mean and quartiles; None before it begins."""
    if hi <= lo:
        return None
    days = [daily.get(ex.day_of(t), 0) for t in range(lo, hi, DAY)]
    full = days[:(hi - lo) // DAY] or days
    low, mid, high = statistics.quantiles(full, n=4, method="inclusive") if len(full) > 1 else full * 3
    return {"n": sum(days), "days": round((hi - lo) / DAY, 2), "per_day": mid, "low": low, "high": high,
            "mean": round(sum(days) * DAY / (hi - lo), 2)}


def moved(a, b):
    """"76 before, 89 after": the two medians, with no verdict on the difference."""
    return "%s before, %s after" % (number(a["per_day"]), number(b["per_day"]))


def share(rows, wanted, weight=lambda row: 1):
    whole = sum(map(weight, rows))
    return round(100.0 * sum(weight(r) for r in rows if wanted(r)) / whole, 1) if whole else None


def by_day(runs, bus, windows):
    """The first picture: one number per UTC day of the two windows, up to as_of. runs: {family: {day: n}}."""
    days = [ex.day_of(t) for *_w, lo, hi in windows for t in range(lo, hi, DAY)]
    sent = {True: defaultdict(int), False: defaultdict(int)}
    for sender, _recipient, ts, *_rest in bus:
        sent[ex.bus_party(sender) == "script"][ex.day_of(ts)] += 1
    series = {"claude": runs["claude"], "codex": runs["codex"], "queue": runs["swarm"],
              "bus_automated": sent[True], "bus_other": sent[False]}
    return dict({"days": days}, **{key: [counts.get(day, 0) for day in days] for key, counts in series.items()})


def queue_shares(tries, bus, windows):
    """[(key, unit, cells)] measured on queue attempts and on bus messages, one cell per window."""
    def spent(r):
        return r["dur_s"] or 0

    def hours(rows):
        return round(sum(map(spent, rows)) / 3600.0, 1)

    def began(r):
        return r["from"] or r["at"]
    first = {}
    for r in tries:
        first[r["base"]] = min(first.get(r["base"], began(r)), began(r))
    out = {k: [] for k in ("jobs_unusable", "attempts_unusable", "review_share", "landing_share", "bus_scripts")}
    for *_w, lo, hi in windows:
        inside = [r for r in tries if lo <= began(r) < hi]
        good = {base: False for base, at in first.items() if lo <= at < hi}
        for r in tries:
            if r["base"] in good:
                good[r["base"]] |= r["usable"]
        out["jobs_unusable"].append(
            {"percent": share(list(good.values()), lambda ok: not ok), "n": len(good)} if good else None)
        out["attempts_unusable"].append(
            {"percent": share(inside, lambda r: not r["usable"]), "n": len(inside),
             "hours": hours(r for r in inside if not r["usable"])} if inside else None)
        for key, kind in (("review_share", "review"), ("landing_share", "land")):
            out[key].append({"percent": share(inside, lambda r: r["type"] == kind, spent), "hours": hours(inside)}
                            if hours(inside) else None)
        sent = [r for r in bus if lo <= r[2] < hi]
        out["bus_scripts"].append({"percent": share(sent, lambda r: ex.bus_party(r[0]) == "script"), "n": len(sent)}
                                  if sent else None)
    return [(key, unit, out[key]) for key, unit in (("jobs_unusable", "jobs"), ("attempts_unusable", "attempts"),
            ("review_share", "hours"), ("landing_share", "hours"), ("bus_scripts", "messages"))]


def build(keep, days, as_of):
    """-> {"daily", "windows", "swarm_from", "rows", "takeaways"}. days: {(channel, direction): {day: count}}, the same
    totals flow.js shows, so a channel has one number."""
    now, nodes, ins = ex.parse_iso(as_of), keep["nodes"], keep["instructions"]
    windows, rows = spans(now), []

    def row(key, cells, **more):
        rows.append(dict({"key": key, "label": LABELS[key]}, **{w[0]: c for w, c in zip(windows, cells)}, **more))
        return cells

    def daily(key, counts):
        return row(key, [typical(counts, lo, hi) for *_w, lo, hi in windows])

    def summed(tables):
        out = defaultdict(int)
        for table in tables:
            for day, n in table.items():
                out[day] += n
        return out

    runs = {fam: defaultdict(int) for fam in ("claude", "codex", "swarm")}
    for n in nodes.values():
        runs[n["family"]][ex.day_of(n["ts"])] += 1
    claude = daily("agents_claude", runs["claude"])
    codex = daily("agents_codex", runs["codex"])
    queue = daily("agents_swarm", runs["swarm"])
    every = daily("agents_total", summed(runs.values()))
    bus = daily("messages_bus", days.get(("bus", ""), {}))
    daily("messages_send", days.get(("crss", "out"), {}))
    daily("messages_peer", days.get(("peer", "out"), {}))
    typed = ["claude_you_app", "claude_you_desktop"] + [k for k in ins if k.startswith("codex:") and k != "codex:codex_exec"]
    you = daily("turns_you", summed(ins.get(k, {}) for k in typed))
    daily("turns_clicked", ins.get("claude_you_clicked", {}))
    daily("turns_unknown", ins.get("claude_unclassified", {}))
    since_day = ex.since_day(min((r["from"] for r in keep["attempts"] if r["from"]), default=now))
    extra = {key: row(key, cells, unit=unit) for key, unit, cells in queue_shares(
        keep["attempts"], keep["bus"], windows)}
    # the windows above are fixed; the history file tracks the same shares up to now
    later = windows[-1]
    to_date = {key: cells[0] for key, _unit, cells in queue_shares(
        keep["attempts"], keep["bus"], [later[:5] + (now + 1,)])
        if key in ("attempts_unusable", "review_share")}

    take = []
    if every[1] and every[1]["n"]:
        take.append("Agents on a typical day: %s. Over the whole later period, queue jobs are %.0f%% of agents."
                    % (moved(*every), 100.0 * queue[1]["n"] / every[1]["n"]))
        take.append("Claude agents on a typical day: %s. Codex agents: %s." % (moved(*claude), moved(*codex)))
    if you[1] and (you[0]["n"] or you[1]["n"]):
        take.append("Your messages on a typical day: %s." % moved(*you))
    if bus[1] and extra["bus_scripts"][1]:
        take.append("Bus messages on a typical day: %s. Scripts and timers sent %.0f%% of the later ones."
                    % (moved(*bus), extra["bus_scripts"][1]["percent"]))
    jobs, tries, review, land = (extra[k][1] for k in ("jobs_unusable", "attempts_unusable", "review_share", "landing_share"))
    if jobs:
        take.append("Since %s, %.0f%% of queue attempts and %.0f%% of queue jobs gave no usable result."
                    % (since_day[5:], tries["percent"], jobs["percent"]))
    if review:
        take.append("Since %s, reviews took %.0f%% of queue job hours, and getting finished branches onto main %.0f%%."
                    % (since_day[5:], review["percent"], land["percent"]))
    return {"daily": by_day(runs, keep["bus"], windows), "windows": [{"key": k, "label": label, "from": a, "to": b, "days": round((hi - lo) / DAY, 2)}
                        for k, label, a, b, lo, hi in windows],
            "swarm_from": since_day, "rows": rows, "to_date": to_date, "takeaways": take}


def fill_months(months, days, bus):
    """Add each month's message totals. A session send that also left a copy on the bus is one message."""
    for row in months:
        of = {k: sum(n for day, n in days.get(at, {}).items() if day[:7] == row["month"])
              for k, at in (("bus", ("bus", "")), ("crss", ("crss", "out")), ("direct", ("peer", "out")))}
        copies = sum(r[3] for r in bus if ex.month_of(r[2]) == row["month"])
        row.update(of, messages=sum(of.values()) - copies)
