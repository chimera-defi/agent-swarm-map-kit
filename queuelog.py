"""The job queue's own files: STATUS.tsv, one line per event, and its briefs."""
import os
import re
from datetime import date, timedelta

from jobtype import asked, named

NEW_DAY = 60  # minutes the clock must step back to be a new day; lines land a few minutes out of order
_RX_TIME = re.compile(r"^(?:(\d{4}-\d{2}-\d{2})T)?(\d\d):(\d\d)Z$")
_RX_MODEL = re.compile(r"\bmodel=([\w.:/-]+)")
_RX_CHANGE = re.compile(r"\bcommits=[1-9]|\bbranches=[1-9]|\bapplied live\b")  # the queue's own test of a build


def base_job(job):
    """A job and its -cont/-retry chain are one agent."""
    return re.sub(r"(-(cont|retry)\d*)+$", "", job)


def read_status(swarm):
    """-> [(time, lane, job, status, model or "")] in file order.

    An undated line carries only HH:MM. Its day is counted back from the first line with a date, one
    day for every time the clock steps back. Undated lines after that one are skipped: telemetry.db has those jobs."""
    rows, dated = [], None
    try:
        with open(os.path.join(swarm, "STATUS.tsv"), errors="replace") as fh:
            for line in fh:
                cols = line.rstrip("\n").split("\t")
                m = _RX_TIME.match(cols[0])
                if not m or len(cols) < 4:
                    continue
                if m.group(1) and dated is None:
                    dated = len(rows)
                elif not m.group(1) and dated is not None:
                    continue
                model = _RX_MODEL.search(" ".join(cols[4:]))
                rows.append([m.group(1), int(m.group(2)) * 60 + int(m.group(3)), cols[1], cols[2], cols[3],
                             model.group(1) if model else ""])
    except OSError:
        return []
    if dated is None:
        return []
    day = date.fromisoformat(rows[dated][0])
    for i in range(dated - 1, -1, -1):
        if rows[i][1] > rows[i + 1][1] + NEW_DAY:
            day -= timedelta(days=1)
        rows[i][0] = day.isoformat()
    return [("%sT%02d:%02dZ" % (d, t // 60, t % 60), lane, job, status, model) for d, t, lane, job, status, model in rows]


def left_change(swarm):
    """(job, lane, "HH:MM") of every attempt whose closing line names commits, a moved branch or a change made in place,
    and of those that split a job into parts the queue then took in."""
    try:
        with open(os.path.join(swarm, "STATUS.tsv"), errors="replace") as fh:
            rows = [line.split("\t") for line in fh]
    except OSError:
        return set()
    return {(c[2], c[1], c[0][-6:-1]) for c in rows
            if len(c) > 4 and (c[3] == "ok" and _RX_CHANGE.search(c[4]) or c[3] == "split-done")}


def scan_briefs(swarm):
    """Brief id -> campaign, cwd and repo from its leading key: value block, the type of job its text asks for, and
    whether it asks for a verdict."""
    briefs = {}
    for place in ("done", "queue", "queue-parked", "taken"):
        d = os.path.join(swarm, place)
        if not os.path.isdir(d):
            continue
        for name in sorted(os.listdir(d)):
            p = os.path.join(d, name)
            if not name.endswith(".md") or not os.path.isfile(p):
                continue
            head = {}
            with open(p, errors="ignore") as fh:
                text = fh.read()
            for line in text.splitlines():
                m = re.match(r"([A-Za-z_-]+):[ \t]*(.*?)[ \t]*$", line)
                if not m:
                    break
                head[m.group(1).lower()] = m.group(2)
            briefs[name[:-3]] = dict({k: head.get(k, "") for k in ("campaign", "cwd", "repo")},
                                     asks=asked(text), verdict="verdict" in text.lower())
    return briefs


def find_brief(briefs, job, brief_id=""):
    for cand in (job, base_job(job or ""), brief_id, base_job(brief_id or "")):
        if cand in briefs:
            return briefs[cand]
    return {}


def job_type(briefs, job, brief_id="", recorded=""):
    """What a job was for: by its name, else by its brief, else the type the queue recorded."""
    return named(job) or find_brief(briefs, job, brief_id).get("asks") or recorded
