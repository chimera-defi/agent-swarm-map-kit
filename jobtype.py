"""What a queue job was for: build, review, scan, plan, or land (get finished branches onto main).

The queue keeps only a guess from words in the brief. This reads the job's name, which says it for the jobs the
queue's own loops write, and for the rest how the brief opens. Of 80 of those, read one by one after the rule was
fixed, it had 7 wrong, mostly a scan or a landing taken for a build; the queue's guess had 25 wrong.
"""
import re

JUDGED = ("review", "scan")  # the queue wants a written verdict from these, and a change or a report from the others

_NAMES = tuple((kind, re.compile(rx)) for kind, rx in (
    ("review", r"(rv[a-z]*\d*|ulrv)-"),
    ("land", r"(rb\d*|rbb|resb?|land|prep-land|train|bundle|ul|residue|rnl|sweeph)-"),
    ("plan", r"(draft|split)-")))
_LEAD = r"^\W*((task|goal|brief|title|asks?|operator|repo|row)\b[^.:]{0,60}[.:]\s+)?\W*"  # "# Task", "ASKS 12.", "Goal:"
_OPENINGS = tuple((kind, re.compile(rx, re.I)) for kind, rx in (  # the first match wins; a brief with none is a build
    ("review", _LEAD + r"((pass|independent|adversarial|read-only|second|third|final|quick|short|fresh|cold|one|an?|do|run|the)[ ,-]+){0,4}"
                       r"(re-?)?review\b(?!-|\s+(finding|follow|fix|said|found|verdict|comment|note|job|queue|page)|[^.]{0,120}\bsaid\b)"),
    ("land", _LEAD + r"(bring|port|land|merge|rebase|reconcile|combine|stack|assemble|bundle|integrate|restack|cherry-pick)\b"
                     r"[^.]{0,120}?(\blane/|\b(main|master|default branch|branch(es)?|commits?|batch)\b)"),
    ("land", r"^[^.]{0,160}\b(no longer merges?|conflicts? (in|with) (main|master)|could not land|cannot land|does not merge|land all)\b"),
    ("plan", r"^[^.]{0,60}\bplan( only|, no code)\b|" + _LEAD + r"(plan|design|propose|outline|draft a (plan|design))\b"),
    ("scan", _LEAD + r"(scan|triage|survey|inventory|list|classify|validate open|mine|research only|read[- ]only|"
                     r"find (the|where|which|every|all|out)|how (much|many|do|does)|what|which|where|why)\b"),
    ("scan", r"\bread[- ]only\b[^.]{0,30}\b(task|scan|audit|analysis|triage|report|sweep|brief)\b|"
             r"\b(scan|triage|report|audit|analysis) only\b(?! what)|\bwrite (your )?findings to\b"),
    ("scan", r"(^|[.;:(] ?)(edit|change|commit|modify) (nothing|no (code|files?))\b|"
             r"(^|[.;:(,] ?)no (code|file|repo)( (changes?|edits?|commits?))?(?=[.,;)])")))
_HEADER = re.compile(r"[a-z_]+:([ \t]|$)")
_BATCH = re.compile(r"^(Do these \d+ briefs in order|\d+ small tasks in one repo).*?## (1\.|Part 1) (\(was [^)]*\)|\S+) ")
_SECOND = re.compile(r"\s*## (?:2\.|Part 2)(?!\w).*")


def named(job):
    """The type a job's name gives it, or ""."""
    return next((kind for kind, rx in _NAMES if rx.match(job.lower())), "")


def asked(text):
    """The type a brief asks for, by its first 700 characters; a batch goes by its first part. "" = it has no text."""
    lines = text.splitlines()
    first = next((i for i, line in enumerate(lines) if not _HEADER.match(line)), len(lines))
    body = " ".join(" ".join(lines[first:]).split())
    if _BATCH.match(body):
        body = _SECOND.sub("", _BATCH.sub("", body))
    body = body[:700]
    return next((kind for kind, rx in _OPENINGS if rx.search(body)), "build") if body else ""
