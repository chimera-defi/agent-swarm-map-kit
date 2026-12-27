"""Where Claude tokens went, as shares. Never money, never a price.

A request is one message id; its lines repeat in a transcript and in copies of it, so the copy with the
largest output counts once. An advisor call inside a request is listed only under its iterations, with
its own model, and is added from there. Tokens are weighted by relative list price (an input token of
Sonnet = 1), so a cached re-read weighs far less than a written one.
"""
import json
import re
from collections import Counter

import extract as ex

CACHE_VERSION = 2
_RATES = [(re.compile(rx), family, rate, read) for rx, family, rate, read in (  # input weight, a cache read as a share of it
    (r"fable-5-2", "Fable", 4, .025), (r"fable-5-1", "Fable", 5, .025), (r"fable", "Fable", 5, .1),
    (r"opus-5-[56]", "Opus", 2, .05), (r"opus", "Opus", 2.5, .1), (r"sonnet-5-[56]", "Sonnet", 1, .05),
    (r"sonnet", "Sonnet", 1, .1), (r"haiku", "Haiku", .25, .1))]
SHORT = 100000  # up to this many prompt tokens a Haiku request costs a fifth

TYPES = ("New input", "Re-read from the cache", "Written to the cache", "Written to the cache", "Output")
ROLES = {"lead": "Lead sessions", "sub": "Subagents", "workflow": "Workflow subagents", "script": "Script calls",
         "advisor": "Advisor calls"}


def _counts(u):
    made = u.get("cache_creation") if isinstance(u.get("cache_creation"), dict) else {}
    hour = made.get("ephemeral_1h_input_tokens") or 0
    return [u.get("input_tokens") or 0, u.get("cache_read_input_tokens") or 0,
            max(0, (u.get("cache_creation_input_tokens") or 0) - hour), hour, u.get("output_tokens") or 0]


def _advisor_blocks(o, m, calls, errored, meta):
    content = m.get("content")
    if not isinstance(content, list):
        return
    mid = m.get("id")
    for b in content:
        if not isinstance(b, dict):
            continue
        kind = b.get("type")
        if kind in ("server_tool_use", "tool_use") and b.get("name") == "advisor" and b.get("id"):
            cid = b["id"]
            key = mid or cid
            ts, model = ex.parse_iso(o.get("timestamp")), m.get("model") or ""
            meta.setdefault(key, (ts, model))
            calls.setdefault(key, {}).setdefault(cid, [ts, model])
        elif kind == "advisor_tool_result":
            tid, result = b.get("tool_use_id"), b.get("content")
            rtype = str(result.get("type") or "") if isinstance(result, dict) else ""
            if b.get("is_error") is True or "error" in rtype.lower():
                errored.add(tid)


def scan_usage(path):
    """-> [[message id, time, model, counts, [[advisor model, counts], …], advisor tool calls], …]."""
    rows, calls, errored, meta = {}, {}, set(), {}
    for line in ex.read_all(path).split(b"\n"):
        if b'"usage"' not in line and b'advisor' not in line:
            continue
        try:
            o = json.loads(line)
        except ValueError:
            continue
        m = o.get("message")
        if not isinstance(m, dict):
            continue
        _advisor_blocks(o, m, calls, errored, meta)
        if o.get("type") != "assistant" or not isinstance(m.get("usage"), dict):
            continue
        u, model = m["usage"], m.get("model") or ""
        if not m.get("id") or model == "<synthetic>":
            continue
        advice = [[i.get("model") or "", _counts(i)] for i in u.get("iterations") or ()
                  if isinstance(i, dict) and i.get("type") == "advisor_message"]
        row = [m["id"], ex.parse_iso(o.get("timestamp")), model, _counts(u), advice]
        old = rows.get(m["id"])
        if not old or (row[3][4], len(advice)) >= (old[3][4], len(old[4])):
            rows[m["id"]] = row if not old else row[:1] + [old[1]] + row[2:]
    for key, found in calls.items():
        if key not in rows:
            ts, model = meta.get(key, (0, ""))
            rows[key] = [key, ts, model, [0, 0, 0, 0, 0], []]
    for row in rows.values():
        found = calls.get(row[0], {})
        row.append([[cid, info[0], info[1], cid in errored] for cid, info in sorted(found.items(), key=lambda kv: (kv[1][0], kv[0]))])
    return list(rows.values()) or None


def weigh(model, counts):
    """-> model family, weight of each of the five counts; ("", …) for a model without a list price here."""
    fresh, read, short, hour, made = counts
    family, rate, cached = next(((f, r, c) for rx, f, r, c in _RATES if rx.search(model.lower())), ("", 0, 0))
    if family == "Haiku" and fresh + read + short + hour <= SHORT:
        rate /= 5
    return family, [rate * x for x in (fresh, cached * read, 1.25 * short, 2 * hour, 5 * made)]


def requests(rows, order):
    """One row per message id: [transcript that had it first, time, model, counts, advisor calls, calls]."""
    best = {}
    for path in order:
        for mid, ts, model, counts, advice, calls in rows.get(path) or ():
            old = best.get(mid)
            if not old:
                best[mid] = [path, ts, model, counts, advice, list(calls)]
                continue
            seen = {c[0]: c for c in old[5]}
            for c in calls:
                if c[0] not in seen or (c[3] and not seen[c[0]][3]):
                    seen[c[0]] = c
            merged_calls = list(seen.values())
            if (counts[4], len(advice)) > (old[3][4], len(old[4])):
                old[2:] = model, counts, advice, merged_calls
            else:
                old[5] = merged_calls
    return list(best.values())


def _percent(parts, top=None, keep=()):
    """Shares, largest first. keep: names listed even when below the top or at nothing."""
    whole = sum(parts.values())
    rows = sorted(parts.items(), key=lambda kv: (-kv[1], kv[0]))
    if top and len(rows) > top + 1:
        rest = [kv for kv in rows[top:] if kv[0] not in keep]
        rows = rows[:top] + [kv for kv in rows[top:] if kv[0] in keep] + [("All others", sum(v for _k, v in rest))]
    listed = {k for k, _v in rows}
    rows += [(k, 0) for k in sorted(keep) if k not in listed]
    return [{"label": k, "percent": round(100.0 * v / whole, 1)} for k, v in rows if v or k in keep]


def _one_list(periods, tallies):
    """Every name one period leads with stands in all of them, so no share has to be guessed from a cut list."""
    for dim, top in (("by_role", None), ("by_model", None), ("by_team", 10)):
        names = {r["label"] for p in periods for r in p[dim]} - {"All others", ""}
        for period, tally in zip(periods, tallies):
            period[dim] = _percent(tally[dim], top, names)


def _median_call(items):
    items = sorted(items, key=lambda x: x[0])
    n = len(items)
    if n % 2:
        _total, am, c = items[n // 2]
        return am, list(c)
    _t1, am1, c1 = items[n // 2 - 1]
    _t2, am2, c2 = items[n // 2]
    return am1, [float(a + b) / 2 for a, b in zip(c1, c2)]


def shares(rows, order, place, now):
    """rows: transcript -> scan_usage(it); order: transcripts, oldest first; place: transcript -> (role, team, session).

    -> {"periods": [...], "unknown": requests of a model without a weight}."""
    RECENT = ex.SPLIT_DATE
    spans = [(k, label, a, b) for k, label, a, b in ex.WINDOWS] + [("recent", "since " + RECENT[5:], RECENT, "9999")]
    once, out, unknown, tallies = requests(rows, order), [], 0, []
    samples = {}
    for path, ts, model, counts, advice, calls in once:
        if ts > now:
            continue
        day = ex.day_of(ts)
        for am, c in advice:
            family, weights = weigh(am, c)
            if not family:
                continue
            total = sum(weights)
            for name in {am, model}:
                if name:
                    samples.setdefault((day, name), []).append((total, am, c))
    for key, label, first, last in spans:
        kinds, roles, models, teams, sessions, asked = (Counter() for _ in range(6))
        n = reread = raw = recorded = estimated = 0
        seen_calls = set()
        for path, ts, model, counts, advice, calls in once:
            if not (ts <= now and first <= ex.day_of(ts) <= last):
                continue
            role, team, session = place[path]
            n += 1
            extra = []
            for i, (cid, call_ts, call_model, is_error) in enumerate(sorted(calls, key=lambda c: (c[3], c[0]))):
                if cid in seen_calls:
                    continue
                seen_calls.add(cid)
                if i < len(advice):
                    recorded += 1
                elif is_error:
                    continue
                else:
                    day, name = ex.day_of(call_ts or ts), call_model or model
                    found = samples.get((day, name))
                    if found:
                        am, c = _median_call(found)
                        extra.append((am, c))
                        estimated += 1
            for who, name, c in [(role, model, counts)] + [("advisor", m, c) for m, c in advice + extra]:
                family, weights = weigh(name, c)
                unknown += not family and key != "recent"
                reread, raw, weight = reread + c[1], raw + sum(c), sum(weights)
                for kind, w in zip(TYPES, weights):
                    kinds[kind] += w
                roles[ROLES[who]] += weight
                models[family] += weight
                teams[team] += weight
                sessions[session] += weight
                if who == "advisor":
                    asked[ROLES[role]] += weight
        whole = sum(sessions.values())
        if whole:
            top = sorted(sessions.values(), reverse=True)
            tallies.append({"by_role": roles, "by_model": models, "by_team": teams})
            out.append({"key": key, "label": label, "requests": n, "sessions": len(sessions),
                        "top10": round(100.0 * sum(top[:10]) / whole, 1), "top20": round(100.0 * sum(top[:20]) / whole, 1),
                        "reread": round(100.0 * reread / raw, 1), "by_type": _percent(kinds), "by_role": _percent(roles),
                        "by_model": _percent(models), "by_team": _percent(teams, 10), "advisor_from": _percent(asked),
                        "advisor_recorded": recorded, "advisor_estimated": estimated})
    _one_list(out, tallies)
    return {"periods": out, "unknown": unknown}
