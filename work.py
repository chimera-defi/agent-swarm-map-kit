#!/usr/bin/env python3
"""The work page's data: queue jobs, bus messages and landed code, read-only.

flow.py calls extract() with the map's own records and its as-of time, so a number that stands on both pages
is the same number. Writes data/work.js and data/WORK.md as generic sections of stats and tables. Names and
counts only.
"""
import json
import os
import re
import sqlite3
import statistics
import subprocess
import urllib.parse
from collections import Counter, defaultdict
from functools import lru_cache

import extract as ex
import repeats
from jobtype import JUDGED
from queuelog import find_brief
from repos import PLACES, git
from teams import GROUPS, group_of

HOUR, WEEK = 3600, 7 * 86400
LANE_HOURS, LANE_LEAST = 48, 20  # the lane table: its span, and the attempts a row needs
CODE_RULE = "Counts source lines on the main branch of configured projects with an agent author or trailer."
SAFE_RX = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,47}$")
AGENT_EMAIL_RX = re.compile(
    r"(@(anthropic\.com|openai\.com|openai\.invalid|deepseek\.com|fireworks\.ai|subq\.ai|cli\.devin\.ai|cursor\.com|"
    r"opencode\.ai|x\.ai|example\.invalid)$|^codex-agent@local$|"
    r"devin-ai-integration|^deepseek[^@]*@users\.noreply)")
FAMILIES = [(label, re.compile(rx)) for label, rx in (  # of the model a commit names
    ("Claude", "claude|fable|opus|sonnet|haiku"), ("DeepSeek", "deepseek"), ("Codex and GPT", "codex|gpt|openai"),
    ("Fireworks router, model not named", "fireworks"))]
SOURCE_EXT = {"py", "js", "mjs", "cjs", "jsx", "ts", "tsx", "sh", "bash", "go", "rs", "sol", "c", "h", "cpp", "hpp",
              "cc", "java", "kt", "swift", "rb", "php", "css", "scss", "html", "sql", "vue", "svelte", "lua", "zig",
              "move", "cairo", "vy", "yul", "proto", "tf"}
SKIP_DIRS = {"data", "dataset", "datasets", "fixtures", "snapshots", "results", "research",
             "artifacts", "cache", ".cache", "runs", "run", "logs", "log", "reports", "out", "outputs", "dist",
             "build", "coverage", "generated", "gen", "vendor", "vendored", "node_modules", "third_party",
             "third-party", "external", "deps", "three", ".venv", "venv", "__pycache__", ".next"}
GENERATED_RX = re.compile(r"(\.min\.|\.bundle\.|-min\.|[._]generated\.|_pb2\.py$|\.pb\.go$|(^|[-_.])data\.js$)")


def pct(n, d):
    return "%.1f%%" % (100.0 * n / d) if d else "-"


def num(n):
    return format(n, ",")


def safe_name(name, other="(other)"):
    """A name safe to publish: one token, on-chain addresses cut."""
    name = re.sub(r"0x[0-9a-fA-F]{4,}", "0x..", (name or "").strip())
    return name if SAFE_RX.fullmatch(name) else other


def ro(db):
    return sqlite3.connect("file:%s?mode=ro" % urllib.parse.quote(db or "", safe="/"), uri=True)


def tip(repo, as_of):
    """The last commit of a repository's default branch at as_of."""
    for name in ("origin/HEAD", "origin/main", "origin/master", "main", "master"):
        if git(repo, "rev-parse", "--verify", "-q", name) is not None:
            return git(repo, "rev-list", "-1", "--first-parent", "--before=" + as_of, name) or None
    return None


def table(title, cols, rows, keep=None):
    return {"title": title, "cols": cols, "rows": rows, "keep": keep}


# -- queue work ------------------------------------------------------------

RAN = "Ran, nothing to show"
NEVER_ASKED = "Never asked for a verdict"
UNREAD = "Verdict present, unread"
NOT_A_REVIEW = "Typed review, no verdict matched"
NOT_CHECKABLE = "Not checkable"
OTHER_FAIL = "Other failure"
UNUSABLE_ORDER = ("Provider error", "Quota or rate limit", "Timeout", OTHER_FAIL, RAN,
                  NEVER_ASKED, UNREAD, NOT_A_REVIEW, NOT_CHECKABLE)
CAUSES = {"noop": RAN, "provider_error": "Provider error", "quota": "Quota or rate limit",
          "rate_limit": "Quota or rate limit", "timeout": "Timeout"}
ANSI_RX = re.compile(r"\x1b\[[0-9;]*m")
VERDICT_VALUE = r"(?:land|drop|fix(?:\s+first)?|ship|reject|approve|fail|pass|block|no\s+arm\s+added|changes?\s+requested|fix-needed)"
VERDICT_PRESENT = re.compile(r"(?im)\bVERDICT\b\W{0,12}(?:" + VERDICT_VALUE + r")\b|^\W*(?:land|fix first|fix|do not land)\W*$")
VERDICT_ACCEPTED = re.compile(
    r"(?im)^\W*(?:\*{0,2})?(?:final\s+|review\s+|overall\s+)?VERDICT\b[^.\n]{0,120}\b(land|drop|fix(?:\s+first)?)\b"
    r"|^\W*(land|fix first|fix|do not land)\W*$")
LOG_NOISE = re.compile(
    r"(?i)git commit|commit -q|commit -m|end with|ending with|end each|review\s*=\s*[\"']|verdict\.md|drafting|"
    r"scratchpad|two independent|\$\s|write_text|^[0-9a-f]{7,}\s|^review:|^[a-f0-9]+ review:|objective|\.verdict\b|^\s*\(root")


def verdict_present(text):
    """True when a log has a line that states a verdict, ignoring code, commands and prompts that mention one."""
    for line in ANSI_RX.sub("", text or "").splitlines():
        if not LOG_NOISE.search(line) and VERDICT_PRESENT.search(line):
            return True
    return False


def verdict_accepted(text):
    """True when the log holds a verdict line the queue's review parser would accept."""
    return any(VERDICT_ACCEPTED.match(line) for line in ANSI_RX.sub("", text or "").splitlines())


def unusable_bucket(r, brief, log_path):
    """Why an attempt left nothing usable: missing log, failure, never asked, unread verdict or not a review."""
    if not r["finished"] and r["type"] == "review" and brief.get("verdict") is not False and log_path and not os.path.exists(log_path):
        return NOT_CHECKABLE
    if not r["finished"]:
        return CAUSES.get(r["fail_cause"], OTHER_FAIL)
    if r["type"] in JUDGED and brief.get("verdict") is False:
        return NEVER_ASKED
    if r["type"] == "review":
        try:
            if log_path:
                with open(log_path, errors="replace") as fh:
                    text = fh.read()
            else:
                text = ""
        except OSError:
            return NOT_CHECKABLE
        if verdict_accepted(text):
            return RAN
        if verdict_present(text):
            return UNREAD
        return NOT_A_REVIEW
    return RAN


def _slug(text):
    """A job or lane name that cannot escape its folder: letters, digits, dot, dash, underscore."""
    return text if re.fullmatch(r"[A-Za-z0-9._-]+", text or "") else ""


def read_jobs(tries, telemetry, now, briefs=None, swarm=None):
    """{job: its attempts, oldest first}, each with what became of it, why it left nothing usable and its landing on record."""
    jobs, landed = defaultdict(list), set()
    if tries:
        conn = ro(telemetry)
        if {"brief_id", "ts"} <= {r[1] for r in conn.execute("pragma table_info(lands)")}:
            landed = {brief for brief, at in conn.execute("select brief_id,ts from lands") if 0 < ex.parse_iso(at) <= now}
        conn.close()
    out = os.path.join(swarm, "out") if swarm else ""
    for r in tries:
        fate = "" if r["usable"] else RAN if r["finished"] else CAUSES.get(r["fail_cause"], "Other")
        brief = find_brief(briefs or {}, r["job"], r["brief_id"])
        log = os.path.join(out, "%s.%s.log" % (_slug(r["job"]), _slug(r["lane"]))) if out else ""
        bucket = "" if r["usable"] else unusable_bucket(r, brief, log)
        jobs[r["base"]].append(dict(r, fate=fate, bucket=bucket, landed=r["brief_id"] in landed or r["job"] in landed))
    return jobs


def job_family(job):
    tok = re.sub(r"[^a-z0-9]", "", re.split(r"[-_]", (job or "").lower())[0])
    return "rv" if re.fullmatch(r"rv(\d*|b)", tok) else tok or "other"


def usable(jobs):
    return sum(any(r["usable"] for r in attempts) for attempts in jobs)


def landed(jobs):
    return sum(any(r["landed"] for r in attempts) for attempts in jobs)


def build_target(row, briefs, home):
    folder = find_brief(briefs, row["job"], row["brief_id"]).get("cwd")
    name = row["repo"]
    if folder and os.path.isabs(folder) and os.path.exists(os.path.join(folder, ".git")):
        return folder
    if name and os.path.basename(name) == name and name not in (".", ".."):
        choices = [os.path.join(home, place, name) for place in PLACES]
        found = {os.path.realpath(d) for d in choices if os.path.exists(os.path.join(d, ".git"))}
        if len(found) == 1:
            return found.pop()
    return None


def add_named_merges(jobs, briefs, home, now):
    """Credit exact queue branches named by a main merge during the job's lifetime or later."""
    by_repo = defaultdict(list)
    for attempts in jobs.values():
        if attempts[-1]["type"] != "build" or landed([attempts]):
            continue
        for row in attempts:
            folder = build_target(row, briefs, home)
            if folder:
                by_repo[folder].append(row)
    for folder, rows in by_repo.items():
        subjects = git(folder, "log", "--merges", "--format=%ct %s", "refs/heads/main") or ""
        latest = {}
        for line in subjects.splitlines():
            stamp, _, subject = line.partition(" ")
            if not stamp.isdigit() or int(stamp) > now:
                continue
            for name in re.findall(r"(?<![\w.-])lane/([\w.-]+)-swarm(?![\w./-])", subject):
                latest[name] = max(latest.get(name, 0), int(stamp))
        for row in rows:
            start = row["from"] or row["at"]
            if any(latest.get(k, 0) >= start > 0 for k in (row["job"], row["base"], row["brief_id"])):
                row["landed"] = True


def landed_check(jobs, briefs, home, as_of):
    """Usable builds with no landing on record: is the commit they left on the default branch all the same?"""
    res, tips = Counter(), {}
    for attempts in jobs.values():
        builds = [r for r in attempts if r["type"] == "build" and r["usable"]]
        if not builds or landed([attempts]):
            continue
        res["unmarked"] += 1
        left = [r for r in builds if r["head_sha"] and r["head_sha"] != r["base_sha"]]
        if not left:
            continue
        last = left[-1]
        folders = [find_brief(briefs, last["job"], last["brief_id"]).get("cwd")]
        folders += [os.path.join(home, place, last["repo"]) for place in PLACES
                    if last["repo"] and os.path.basename(last["repo"]) == last["repo"] and last["repo"] not in (".", "..")]
        for folder in filter(os.path.isdir, filter(None, folders)):
            if folder not in tips:
                tips[folder] = tip(folder, as_of)
            if tips[folder] and git(folder, "cat-file", "-e", last["head_sha"] + "^{commit}") is not None:
                break
        else:
            continue
        res["checked"] += 1
        if git(folder, "merge-base", "--is-ancestor", last["head_sha"], tips[folder]) is not None:
            res["on_default"] += 1
        else:
            lines = (git(folder, "cherry", tips[folder], last["head_sha"]) or "").splitlines()
            res["on_default"] += bool(lines) and all(x.startswith("-") for x in lines)
    return res


def lane_rows(tries):
    """Lane and job type, weakest first: attempts, share usable, and what became of the rest."""
    lanes, causes = defaultdict(list), [RAN, "Provider error", "Quota or rate limit", "Timeout", "Other"]
    for r in tries:
        lanes[safe_name(r["lane"], "(none)"), r["type"] or "(none)"].append(r)
    rows = []
    for (lane, kind), rs in lanes.items():
        fates, good = Counter(r["fate"] for r in rs), sum(r["usable"] for r in rs)
        if len(rs) >= LANE_LEAST:
            rows.append((good / len(rs), [lane, kind, num(len(rs)), pct(good, len(rs))] + [num(fates[c]) for c in causes]))
    return ["Provider", "Type", "Attempts", "% usable"] + causes, [row for _share, row in sorted(rows)]


def unusable_rows(tries):
    """One row per reason an attempt left nothing usable; the rows add up to the unusable total."""
    counts = Counter(r["bucket"] for r in tries if not r["usable"] and r.get("bucket"))
    total = sum(counts.values())
    rows = [[label, num(counts[label]), pct(counts[label], total)] for label in UNUSABLE_ORDER if counts[label]]
    extra = sum(v for k, v in counts.items() if k not in UNUSABLE_ORDER)
    if extra:
        rows.append([OTHER_FAIL, num(extra), pct(extra, total)])
    rows.append(["Total", num(total), "100.0%" if total else "-"])
    return rows


def unasked(jobs, briefs):
    """Reviews and scans that ran and left no verdict where the brief never asks for one."""
    return sum(r["fate"] == RAN and r["type"] in JUDGED
               and find_brief(briefs, r["job"], r["brief_id"]).get("verdict") is False for attempts in jobs.values() for r in attempts)


def map_count(jobs, unfinished, on_map):
    """Why the map's number of queue jobs is not this table's."""
    if not on_map:
        return "The map leaves out the %s jobs the queue never marked done." % num(unfinished)
    older = on_map - (jobs - unfinished)
    return "The map counts %s queue jobs: the %s here, less %s the queue never marked done%s." % (
        num(on_map), num(jobs), num(unfinished),
        ", plus %s older ones from log files" % num(older) if older > 0 else "")


def work_section(jobs, check, now, on_map=0):
    """on_map: the number of queue jobs the map shows, to say why it is another one."""
    tries, types = [r for attempts in jobs.values() for r in attempts], defaultdict(list)
    for attempts in jobs.values():
        types[attempts[-1]["type"] or "(none)"].append(attempts)
    type_rows = []
    for kind, group in sorted(types.items(), key=lambda kv: -len(kv[1])):
        spent = [r["dur_s"] for attempts in group for r in attempts if r["dur_s"]]
        good, ran = usable(group), sum(any(r["fate"] in ("", RAN) for r in attempts) for attempts in group)
        type_rows.append([
            kind, num(len(group)), num(sum(map(len, group))), pct(good, len(group)), pct(ran - good, len(group)),
            pct(len(group) - ran, len(group)), pct(landed(group), len(group)) if kind == "build" else "-",
            "%.1f" % (statistics.median(spent) / 60) if spent else "-"])
    bad = [r for r in tries if not r["usable"]]
    unfinished = sum(not any(r["finished"] or r["usable"] for r in attempts) for attempts in jobs.values())
    since = ex.since_day(min(r["at"] for r in tries)) if tries else "no jobs"
    scans = [r["brief_type"] in JUDGED for r in tries if r["type"] == "scan"]
    return {
        "id": "work", "title": "Queue jobs",
        "line": "From the queue's own records since %s. A job is a base job id with its -cont and -retry attempts. Its type comes "
                "from its name, else the brief's opening, else the queue's recorded guess. Usable means the queue marked the "
                "attempt success or ok, or, for a type other than review or scan, its log names commits, a moved branch, an in-place "
                "change or a split.%s A provider is the queue's name for one route to a model; it is listed "
                "from %d attempts." % (since, "" if all(scans) else " The queue took %s of the %s scan attempts for builds and judged "
                                       "those by their commits." % (num(scans.count(False)), num(len(scans))), LANE_LEAST),
        "note": "Landed counts queue records and exact job branches named by merges on local main. Neither source "
                "records a landing for %s usable builds; git could check %s of them, and "
                "%s of those are on the main branch. %s" % (
                    num(check["unmarked"]), num(check["checked"]), num(check["on_default"]),
                    map_count(len(jobs), unfinished, on_map)),
        "stats": [["Jobs", num(len(jobs)), "%s attempts" % num(len(tries))],
                  ["Attempts with nothing usable", pct(len(bad), len(tries)),
                   "%s attempts, %s hours" % (num(len(bad)), num(round(sum(r["dur_s"] or 0 for r in bad) / HOUR)))]],
        "tables": [
            table("By type", ["Type", "Jobs", "Attempts", "% usable", "% ran, nothing to show", "% never finished",
                              "% landed, at least", "Median minutes"], type_rows),
            dict(table("By provider, last %d hours, weakest first" % LANE_HOURS,
                       *lane_rows(r for r in tries if r["at"] > now - LANE_HOURS * HOUR), 8), folded=True),
            table("Unusable attempts by reason", ["Reason", "Attempts", "% of unusable"], unusable_rows(tries))],
    }


def campaign_section(jobs, briefs):
    camps, fams = defaultdict(list), defaultdict(list)
    for attempts in jobs.values():
        last = attempts[-1]
        raw = find_brief(briefs, last["job"], last["brief_id"]).get("campaign")
        if raw:  # a market study is named after what it trades
            name = safe_name(raw, "(free text)")
            camps[name].append(attempts)
        fams[safe_name(job_family(last["job"]))].append(attempts)

    def rows_of(groups):
        out = []
        for name, group in sorted(groups.items(), key=lambda kv: (-len(kv[1]), kv[0])):
            builds = [attempts for attempts in group if attempts[-1]["type"] == "build"]
            out.append([name, num(len(group)), pct(usable(group), len(group)), pct(landed(builds), len(builds))])
        return out

    named = sum(map(len, camps.values()))
    cols = ["Jobs", "% usable", "% of builds landed, at least"]
    return {
        "id": "campaign", "title": "Campaigns and job names",
        "line": "A brief can name its campaign. A family is the first token of a job name, except rv-numbered jobs share the family rv.",
        "stats": [["Jobs with a campaign", pct(named, len(jobs)), "%s of %s" % (num(named), num(len(jobs)))]],
        "tables": [table("Campaigns", ["Campaign"] + cols, rows_of(camps), 8),
                   table("Largest job families", ["Family"] + cols, rows_of(fams)[:15], 8)],
    }


# -- queue timing ------------------------------------------------------------

NOT_RECORDED = "not recorded"
LABELS = {key: label for key, label, _rx in GROUPS}


def nearest_rank(vals, q):
    vals = sorted(vals)
    return vals[min(len(vals) - 1, int(q * len(vals) + 0.999999) - 1)] if vals else None


def requester(caller):
    """The team the queued job's caller belongs to, shown by its label on the map; no caller is "not recorded"."""
    if not caller:
        return NOT_RECORDED
    key = group_of(caller)
    return LABELS.get(key, key) or "(no team rule)"


def queue_section(telemetry, now):
    """First attempts' wait from queued to started, by day and type; who queued them, when recorded (jobs.caller only)."""
    rows = []
    if os.path.exists(telemetry):
        conn = ro(telemetry)
        cols = {r[1] for r in conn.execute("pragma table_info(jobs)")}
        if {"queued", "started", "brief_type", "caller", "attempt_no"} <= cols:
            rows = [r for r in conn.execute("select queued, started, brief_type, caller from jobs where attempt_no=1 "
                                            "and queued is not null and started is not null")
                    if 0 < ex.parse_iso(r[0]) <= now]
        conn.close()
    waits = [(q[:10], t or "(none)", (ex.parse_iso(s) - ex.parse_iso(q)) / 60, c) for q, s, t, c in rows]
    waits = [w for w in waits if w[2] >= 0]
    mins = [w[2] for w in waits]
    by_day = defaultdict(list)
    for w in waits:
        by_day[w[0]].append(w[2])
        by_day[(w[0], w[1])].append(w[2])
    day_rows = []
    for key in sorted(k for k in by_day if isinstance(k, tuple)):
        vals = by_day[key]
        day_rows.append([key[0], key[1], num(len(vals)), "%.1f" % statistics.median(vals),
                         "%.1f" % nearest_rank(vals, 0.9), pct(sum(v > 60 for v in vals), len(vals))])
    chart = [[day, "%.1f" % statistics.median(by_day[day])] for day in sorted(k for k in by_day if isinstance(k, str))]
    asked = Counter()
    for w in waits:
        asked[requester(w[3])] += 1
    total = sum(asked.values())
    req_rows = [[name, num(n), pct(n, total)] for name, n in sorted(asked.items(), key=lambda kv: (-kv[1], kv[0]))]
    return {
        "id": "queue_timing", "title": "Queue wait and requesters",
        "line": "First attempts from the queue's telemetry: wait is the time from queued to started, in minutes. Requesters are "
                "jobs.caller only. Missing callers are %s." % NOT_RECORDED,
        "stats": [["First attempts", num(len(waits)), "queued %s to %s" % (
                       min(w[0] for w in waits), max(w[0] for w in waits)) if waits else "no jobs"],
                  ["Median wait", "%.1f min" % statistics.median(mins) if mins else "-",
                   "p90 %.1f min, %s over 1 hour" % (nearest_rank(mins, 0.9), pct(sum(m > 60 for m in mins), len(mins)))
                   if mins else ""]],
        "tables": [dict(table("Median wait by day, minutes", ["Day", "Median minutes"], chart), chart=True),
                   table("Wait by day and type", ["Day", "Type", "Jobs", "Median min", "p90 min", "% over 1 hour"], day_rows, 12),
                   table("Requesters", ["Requester", "Jobs", "%"], req_rows, 10)],
    }


# -- messages ----------------------------------------------------------------

def role(name):
    """A mailbox name with its MMDD launch date dropped, so one role is one row."""
    return re.sub(r"[-_](0[1-9]|1[0-2])[0-3]\d$", "", safe_name(ex._bare(name or ""), "(other mailbox)"))


def message_section(bus_db, days, now):
    """Messages per week and channel, and who was busiest on the bus in the last seven days."""
    rows = []
    if bus_db and os.path.isfile(bus_db):
        conn = ro(bus_db)
        cols = {r[1] for r in conn.execute("pragma table_info(coordination_messages)")}
        if {"sender", "recipient", "created_at"} <= cols:
            kind = "kind" if "kind" in cols else "''"
            rows = [(a or "", b or "", (k or "").lower(), ex.parse_iso(at)) for a, b, k, at in
                    conn.execute(f"select sender,recipient,{kind},created_at from coordination_messages")]
        conn.close()
    rows = [r for r in rows if 0 < r[3] <= now]
    weeks, pairs, scripts, feeds = defaultdict(Counter), Counter(), Counter(), Counter()
    for sender, recipient, kind, ts in rows:
        by_script = ex.bus_party(sender) == "script"
        weeks[ex.monday_of(ts)].update(["bus", "script" if by_script else kind])
        if ts > now - WEEK:
            ends = role(sender), role(recipient)
            if by_script or ends[0] != ends[1]:
                (feeds if by_script else pairs)[ends] += 1
            scripts[ends[0]] += by_script
    for channel in ("crss", "peer"):  # the map's own totals
        for day, n in days.get((channel, "out"), {}).items():
            weeks[ex.monday_of(ex.parse_iso(day + "T00:00Z"))][channel] += n
    auto, recent = sum(c["script"] for c in weeks.values()), sum(r[3] > now - WEEK for r in rows)
    cols = ("bus", "script", "report", "question", "crss", "peer")
    section = {
        "id": "messages", "title": "Messages between agents",
        "line": "Scripts and timers are told by their mailbox names. Reports and questions are from agents, clients or you. "
                "A pair is two roles: mail between two sessions of one role is left out there.",
        "stats": [["Bus messages", num(len(rows)), "since %s" % ex.day_of(min(r[3] for r in rows)) if rows else "none"],
                  ["From scripts and timers", pct(auto, len(rows)), "%s messages" % num(auto)]],
        "tables": [
            table("Per week, newest first",
                  ["Week of", "Bus", "From scripts", "Reports", "Questions", "Session message", "Direct"],
                  [[week[5:] + (" (so far)" if week == ex.monday_of(now) else "")] + [num(c[k]) for k in cols]
                   for week, c in sorted(weeks.items(), reverse=True)], 8),
            table("Busiest pairs on the bus, last 7 days, scripts left out", ["From", "To", "Messages"],
                  [[a, b, num(n)] for (a, b), n in sorted(pairs.items(), key=lambda kv: (-kv[1], kv[0]))[:10]]),
            table("Loudest scripts, last 7 days", ["Sender", "Messages", "% of the bus"],
                  [[s, num(n), pct(n, recent)] for s, n in sorted(scripts.items(), key=lambda kv: (-kv[1], kv[0]))[:8] if n]),
        ],
    }
    return section, sorted(feeds.items(), key=lambda kv: (-kv[1], kv[0]))[:2], recent


# -- landed code -----------------------------------------------------------

def is_source(path):
    parts = path.lower().split("/")
    base = parts[-1]
    return ("." in base and base.rsplit(".", 1)[-1] in SOURCE_EXT and not GENERATED_RX.search(base)
            and not any(p in SKIP_DIRS for p in parts[:-1]))


@lru_cache(maxsize=None)
def operator_email():
    """The operator's own address, from the global git config."""
    r = subprocess.run(["git", "config", "--global", "user.email"], capture_output=True, text=True)
    return r.stdout.strip().lower()


def is_own(email):
    return bool(AGENT_EMAIL_RX.search(email)
                or (email and email.lower() == operator_email()))


def model_of(commit):
    """Model named by an agent trailer, else by an agent author identity, else None."""
    for value in commit["trailers"]:
        m = re.match(r"^(.*?)\s*(?:<([^>]*)>)?\s*$", value)
        name, email = m.group(1).strip(), (m.group(2) or "").lower()
        if name and (AGENT_EMAIL_RX.search(email) or re.match(
                r"(?i)(claude|gpt|codex|gemini|deepseek|fireworks|grok|devin|subq)\b", name)):
            return clean_model(name)
    return clean_model(commit["name"]) if AGENT_EMAIL_RX.search(commit["email"]) else None


def clean_model(name):
    name = re.sub(r"\s*\(.*\)\s*$", "", name).strip()[:40]
    if re.match(r"(?i)deepseek[ -]*v4\.1[ -]*flash", name):
        return "DeepSeek V4.1 Flash"
    return name if re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9 ._\[\]-]*", name) else "(other agent)"


def family(model):
    return next((label for label, rx in FAMILIES if rx.search(model.lower())), "Others")


def renamed(path):
    """numstat -M path 'a/{b => c}/d' or 'a => b' -> the new path."""
    path = re.sub(r"\{[^{}]* => ([^{}]*)\}", r"\1", path).replace("//", "/")
    return path.split(" => ")[-1]


def read_history(repo, top):
    out = git(repo, "log", top, "--format=%H%x1f%P%x1f%ae%x1f%an%x1f%(trailers:key=Co-Authored-By,valueonly,separator=%x1e)")
    commits = {}
    for line in filter(None, (out or "").split("\n")):  # splitlines() would cut at \x1e
        h, parents, email, name, trailers = line.split("\x1f", 4)
        commits[h] = {"parents": parents.split(), "email": email.lower(), "name": name,
                      "trailers": [t for t in trailers.split("\x1e") if t]}
    return commits


def landings(repo, top):
    """First-parent commits up to top with their source lines and the model behind them (None: not ours)."""
    commits = read_history(repo, top)
    out = git(repo, "log", top, "--first-parent", "--diff-merges=first-parent", "-M", "--numstat",
              "--format=%x00%H%x1f%ct%x1f%s")
    chain = []
    for block in (out or "").split("\x00")[1:]:
        head, *stat = block.split("\n")
        h, at, subject = head.split("\x1f", 2)
        files = []
        for line in stat:
            cols = line.split("\t", 2)
            if len(cols) == 3 and cols[0] != "-" and is_source(renamed(cols[2])):
                files.append((renamed(cols[2]), int(cols[0]), int(cols[1])))
        chain.append((h, ex.day_of(int(at)), subject, tuple(sorted(files))))
    seen = {c[0] for c in chain}
    result = []
    for h, day, subject, files in reversed(chain):
        side, todo = [], list(commits[h]["parents"][1:])
        while todo:
            c = todo.pop()
            if c in commits and c not in seen:
                seen.add(c)
                side.append(c)
                todo.extend(commits[c]["parents"])
        if any(not commits[c]["parents"] for c in side):
            continue  # a history of its own came in: moved code
        work = [commits[c] for c in side if len(commits[c]["parents"]) < 2] or [commits[h]]
        models = Counter(m for m in map(model_of, work) if m)
        ours = sum(is_own(c["email"]) for c in work) * 2 > len(work)
        result.append({"sha": h, "day": day, "key": (subject, files), "files": files,
                       "model": models.most_common(1)[0][0] if ours and models else None})
    return result


def own_repos(workspace, book, as_of):
    """One entry per git dir whose default branch is mostly ours; repos with another owner are left out."""
    found = {}
    for name in sorted(os.listdir(workspace)) if os.path.isdir(workspace) else []:
        p = os.path.join(workspace, name)
        if not os.path.exists(os.path.join(p, ".git")):
            continue
        common = git(p, "rev-parse", "--path-format=absolute", "--git-common-dir")
        if not common or os.path.realpath(common) in found:
            continue
        top = None if "upstream" in (git(p, "remote") or "").split() else tip(p, as_of)
        emails = (git(p, "log", top, "--no-merges", "--format=%ae") or "").lower().split() if top else []
        if sum(map(is_own, emails)) * 2 > len(emails):
            found[os.path.realpath(common)] = (safe_name(book.label(p)), p, top)
    # the shortest checkout name first, so a clone's shared commits count for the original
    return sorted(found.values(), key=lambda r: (len(os.path.basename(r[1])), r[1]))


def code_section(folders, book, as_of):
    seen_sha, seen_key = set(), set()
    months, models, repos = defaultdict(Counter), defaultdict(Counter), defaultdict(Counter)
    windows = [Counter() for _ in ex.WINDOWS]
    for label, path, top in (row for folder in folders for row in own_repos(folder, book, as_of)):
        for c in landings(path, top):
            if c["sha"] in seen_sha or (c["files"] and c["key"] in seen_key):
                continue
            seen_sha.add(c["sha"])
            seen_key.add(c["key"])
            if not c["model"] or not c["files"]:
                continue
            n = Counter(commits=1, added=sum(f[1] for f in c["files"]), removed=sum(f[2] for f in c["files"]))
            for bucket in (months[c["day"][:7]], models[c["model"]], repos[label]):
                bucket.update(n)
            for lines, (_key, _label, first, last) in zip(windows, ex.WINDOWS):
                if first <= c["day"] <= last:
                    lines[family(c["model"])] += n["added"]

    def cells(k, c):
        return [k, num(c["commits"]), num(c["added"]), num(c["removed"])]

    total = sum(months.values(), Counter())
    cols = ["Landings", "Lines added", "Lines removed"]
    top = lambda d: [cells(k, c) for k, c in sorted(d.items(), key=lambda kv: (-kv[1]["commits"], kv[0]))[:10]]
    wrote = sorted(set().union(*windows), key=lambda name: (name == "Others", -windows[-1][name], name))
    return {
        "id": "code", "title": "Which models the commits named", "line": CODE_RULE,
        "stats": [["Lines added", num(total["added"]), "%s removed" % num(total["removed"])],
                  ["Landings", num(total["commits"]), "%d repos" % len(repos)]],
        "tables": [dict(table("Added lines, by the model family commits named", ["Model family"] + [w[1] for w in ex.WINDOWS],
                              [[name] + [pct(lines[name], sum(lines.values())) for lines in windows] for name in wrote]
                              + [["Lines added"] + [num(sum(lines.values())) for lines in windows]]), bars=True),
                   table("Per month, newest first", ["Month"] + cols,
                         [cells(k, months[k]) for k in sorted(months, reverse=True)], 8),
                   table("By model, most landings first", ["Model named"] + cols, top(models), 5),
                   table("By repository, most landings first", ["Repository"] + cols, top(repos), 5)],
    }


# -- findings and output ---------------------------------------------------

def token_findings(shares):
    """Uses of Claude tokens a rule could change, largest share first, for the period the page's bars show."""
    periods = (shares or {}).get("periods") or [{}]
    last = next((p for p in periods if p.get("key") == ex.WINDOWS[1][0]), periods[-1])
    roles, asked = ({r["label"]: r["percent"] for r in last.get(k, ())} for k in ("by_role", "advisor_from"))
    of = "%s%% of Claude tokens, " + last.get("label", "") + ", weighted by list price"
    from_subs = round(asked.get("Subagents", 0) + asked.get("Workflow subagents", 0))
    return [f for f, n in sorted((
        ({"title": "Advisor calls", "count_label": (of + "; %s%% of that was asked by subagents") % (roles.get("Advisor calls"), from_subs),
          "change": "Review advisor use."},
         roles.get("Advisor calls")),
        ({"title": "Workflow subagents", "count_label": (of + ", their advisor calls not included") % roles.get("Workflow subagents"),
          "change": "Send scans and bulk reviews to the job queue instead."}, roles.get("Workflow subagents")),
    ), key=lambda row: -(row[1] or 0)) if n]


def build_findings(shares, sections, feeds, recent, silent):
    work, campaigns = sections[:2]
    out, (jobs, bad) = token_findings(shares), work["stats"]
    if bad[1] not in ("-", "0.0%"):
        out.append({"title": "Queue attempts with nothing usable",
                    "count_label": "%s of %s: %s. %s were reviews and scans never asked for a verdict" % (
                        bad[1], jobs[2], bad[2], num(silent)),
                    "change": "Check whether briefs specify a deliverable."})
    weak = [r for r in work["tables"][1]["rows"] if float(r[3][:-1]) < 70][:3]
    if weak:
        out.append({"title": "Weakest providers, last %d hours" % LANE_HOURS,
                    "count_label": "; ".join("%s on %s jobs: %s of %s attempts usable" % (r[0], r[1], r[3], r[2]) for r in weak),
                    "change": "Before sending more, look for a spent quota or a brief that asks for no verdict."})
    if feeds:
        out.append({"title": "Largest script feeds, last 7 days",
                    "count_label": "%s: %s of %s bus messages" % (
                        " and ".join("%s to %s" % pair for pair, _n in feeds), num(sum(n for _pair, n in feeds)), num(recent)),
                    "change": "Check who reads them, then batch or cut."})
    name, share, count = campaigns["stats"][0]
    if share != "-" and float(share[:-1]) < 50:
        out.append({"title": "Few jobs name a campaign", "count_label": "%s jobs" % count,
                    "change": "Check campaign attribution."})
    return out


def extract(paths, keep, as_of, days, shares=None):
    """keep, days, shares: extract.py's records, flow.py's daily totals per channel, tokens.py's shares."""
    now, briefs = ex.parse_iso(as_of), keep["briefs"]
    jobs = read_jobs(keep["attempts"], os.path.join(paths["swarm"], "telemetry.db"), now, briefs, paths["swarm"])
    add_named_merges(jobs, briefs, paths["home"], now)
    messages, feeds, recent = message_section(paths["bus_db"], days, now)
    on_map = sum(days.get(("queue", "in"), {}).values())
    sections = [work_section(jobs, landed_check(jobs, briefs, paths["home"], as_of), now, on_map), campaign_section(jobs, briefs),
                queue_section(os.path.join(paths["swarm"], "telemetry.db"), now), messages,
                code_section([os.path.join(paths["home"], p) for p in PLACES], keep["repos"], as_of),
                repeats.section(paths["bus_db"], keep, as_of)]
    return {"as_of": as_of, "sections": sections,
            "findings": build_findings(shares, sections, feeds, recent, unasked(jobs, briefs))}


def write_outputs(ledger, outdir, map_path):
    public = {k: v for k, v in ledger.items() if k != "findings"}
    for name, text in (("work.js", "window.WORK = %s;\n" % json.dumps(public, separators=(",", ":"))),
                       ("WORK.md", render_markdown(ledger))):
        ex.publish(os.path.join(outdir, name), text, map_path)


def render_markdown(ledger):
    out = ["# Fleet work counts", "", "As of %s." % ledger["as_of"], "", "## What to change next", ""]
    out += ["%d. **%s**: %s. %s" % (i, f["title"], f["count_label"], f["change"])
            for i, f in enumerate(ledger["findings"], 1)]
    for s in ledger["sections"]:
        out += ["", "## " + s["title"], "", s["line"]]
        if s.get("note"):
            out += ["", s["note"]]
        out += [""] + ["- %s: %s (%s)" % tuple(x) for x in s["stats"]]
        for t in s["tables"]:
            out += ["", "### " + t["title"], "", "| " + " | ".join(t["cols"]) + " |", "|" + "---|" * len(t["cols"])]
            out += ["| " + " | ".join(r) + " |" for r in t["rows"]]
    return "\n".join(out) + "\n"
