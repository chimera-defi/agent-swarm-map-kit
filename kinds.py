"""What kind of agent each node is, and what type of job it did, from recorded fields.

Kind: the Claude entrypoint, the Codex family, or the model that ran a queue job.
Job type: what a queue job's name and brief ask for (jobtype.py), the agent type of
a subagent, or an interactive session. Anything else is labelled as not recorded.
"""
import json
import os
import re
import subprocess
from collections import Counter, defaultdict

KINDS = [("lead", "Claude lead sessions"), ("sub", "Claude subagents"), ("script", "Claude script calls"),
         ("codex", "Codex"), ("q-deepseek", "DeepSeek queue jobs"), ("q-subq", "SubQ queue jobs"),
         ("q-intellect", "INTELLECT queue jobs"), ("q-claude", "Claude queue jobs"), ("q-swe", "Devin SWE queue jobs"),
         ("q-particle", "Particle queue jobs"), ("q-unknown", "Queue jobs, model not recorded")]
JOBS = [("chat", "Chat and lead sessions"), ("build", "Build"), ("review", "Review"), ("scan", "Scan and search"),
        ("plan", "Plan and advise"), ("land", "Land and rebase"), ("x-script", "One-shot runs, job not recorded"),
        ("x-sub", "Subagents, job not recorded"), ("x-queue", "Queue jobs with no brief on file")]
_MODELS = [(k, re.compile(rx)) for k, rx in (
    ("q-deepseek", "deepseek"), ("q-subq", "subq"), ("q-intellect", "intellect"),
    ("q-claude", "claude|haiku|sonnet|opus|fable"), ("q-swe", "swe-"), ("q-particle", "particle"))]
_ROLES = [(k, re.compile(rx)) for k, rx in (  # subagent type; first match wins
    ("review", "review"), ("scan", "scan|explore|web-fetch"), ("plan", "^plan$|advis|decider"), ("build", "^builder$|^worker$"))]


def model_kind(model):
    return next((k for k, rx in _MODELS if rx.search((model or "").lower())), "q-unknown")


def role_job(role):
    return next((k for k, rx in _ROLES if rx.search((role or "").lower())), "x-sub")


def queue_models(tries):
    """-> {base job id: model kind}, {kind: model names, most used first}, {lane: model kind} for the lanes that
    always ran one kind."""
    ran, models, lanes = {}, defaultdict(Counter), defaultdict(set)
    for r in tries:
        kind = model_kind(r["model_key"])
        lanes[r["lane"]].add(kind)
        if r["finished"] or r["usable"]:
            ran[r["base"]] = kind
            models[kind][r["model_key"] or ""] += 1
    return (ran, {k: [m for m, _n in c.most_common(3)] for k, c in models.items() if k != "q-unknown"},
            {lane: next(iter(kinds)) for lane, kinds in lanes.items() if len(kinds) == 1})



_SKIP_TEXT = ("<subagent_notification>", "<goal_context>", "<command-", "<local-command-",
              "<environment_context>", "<recommended_plugins>", "<codex_internal_context",
              "# AGENTS.md", "# Context from my IDE setup", "# Files mentioned by the user:",
              "<permissions", "<codex_delegation>", "<external_codex_apps_open_page>")


def _lines(path):
    if path.endswith(".zst"):
        try:
            proc = subprocess.Popen(["zstd", "-dc", path], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
        except OSError:
            return
        try:
            for line in proc.stdout:
                yield line
        finally:
            proc.stdout.close()
            if proc.poll() is None:
                proc.kill()
            proc.wait()
    else:
        try:
            with open(path, "rb") as fh:
                for line in fh:
                    yield line
        except OSError:
            return


def _user_text(o, codex):
    if codex:
        if o.get("type") != "response_item":
            return ""
        p = o.get("payload") or {}
        if p.get("type") != "message" or p.get("role") != "user":
            return ""
        c = p.get("content")
        if isinstance(c, list):
            t = "".join(x.get("text") or "" for x in c if isinstance(x, dict) and x.get("type") in ("text", "input_text"))
        else:
            t = c if isinstance(c, str) else ""
    else:
        if o.get("type") != "user" or o.get("isMeta"):
            return ""
        c = (o.get("message") or {}).get("content")
        if isinstance(c, list):
            t = "".join(x.get("text") or "" for x in c if isinstance(x, dict) and x.get("type") in ("text", "input_text"))
        else:
            t = c if isinstance(c, str) else ""
    t = t.strip()
    if not t or t.startswith(_SKIP_TEXT):
        return ""
    return t


def _task_text(text):
    marker = "computed task text follows"
    if marker in text:
        text = text.split(marker, 1)[1].lstrip(" :\n")
    return text


def prompt_text(paths, codex=False):
    """The first real task prompt in a transcript, read like agent_role reads the meta file."""
    for path in paths:
        first = ""
        for line in _lines(path):
            needle = b'"role":"user"' if codex else b'"type":"user"'
            if needle not in line:
                continue
            try:
                o = json.loads(line)
            except ValueError:
                continue
            t = _user_text(o, codex)
            if not t:
                continue
            if codex:
                return _task_text(t)
            low = t.lower()
            if ("harness" in low and "user request" in low or "relayed request is the only user voice" in low) and not first:
                first = t
                continue
            if first:
                return _task_text(t)
            return _task_text(t)
        if first:
            return _task_text(first)
    return ""


_RE_NOEDIT = re.compile(r"(?is)\b(?:do not edit|not edit|no edits|edit nothing|change nothing|change no file|"
                        r"never checkout|no commits|not edit files|do not edit or push|do not touch)\b")
_RE_PLAN = re.compile(r"(?is)\b(?:proposal|plan|design)\b[^.]{0,120}\b(?:no code|no file edits?|prose|only)\b|"
                      r"\bno code\b[^.]{0,80}\b(?:proposal|plan)\b")
_RE_ROLE_REVIEW = re.compile(r"(?is)(?<!'s )\b(?:independent|adversarial|final|cold|blind|design|film|regression-only|delta)"
                             r"\s+(?:\w+[- ]){0,3}(?:reviewer|review|judge)\b")
_RE_REVIEW_OBJ = re.compile(r"(?is)\b(?:diff|commit|pull request|pr\b|patch|branch)\b[^.]{0,120}"
                            r"\b(?:review|reviewer|findings?|defect|merge-blocking|regression)\b|"
                            r"\b(?:review|reviewer)\b[^.]{0,120}\b(?:diff|commit|pull request|pr\b|patch|branch|defect|merge-blocking)\b")
_RE_REVIEW_REJECT = re.compile(r"(?is)\b(?:add (?:a |an |the )?(?:regression )?test|implement\b|modify\b|repair\b|"
                               r"write [^.]{0,50}\b(?:test|tests|code|script|utility)\b|commit (?:it|the|on|your)\b|"
                               r"fix (?:it|this|the|in place|what|a |an )\b|advance\b|produce [^.]{0,40}\butility\b)")
_RE_BUILD_ROLE = re.compile(r"(?is)^\W*(?:build worker|are (?:a|an) builder|you are (?:a|an) builder|you are building\b|build\b|"
                            r"implementation (?:research )?worker)\b")
_RE_BUILD_ASK = re.compile(r"""(?isx)
 \b(?:fix in place|fix what you find|fix the|fix a|fix this|fix it|implement\b|modify\b|refactor\b|repair\b|harden\b|
   fix at most|fail(?:s)? before and pass(?:es)? after|commit,? push|work on branch|status subcommand|
   prefer adoption|do not edit configs|
   add (?:a |an |the )?(?:regression )?test|make [^.]{0,80} pass|so that [^.]{0,80} passes|
   scripts tests [^.]{0,60} pass|
   write [^.]{0,60}\b(?:test|tests|code\b(?!-)|script|scripts|function|helper|subcommand|worker|utility|dashboard|yml|yaml|py)\b|
   (?:add|modify|change|update|create) [^.]{0,60}\b(?:test|tests|code\b(?!-)|script|scripts|function|helper|subcommand|worker|utility|dashboard|yml|yaml|py)\b|
   produce [^.]{0,90}\butility\b[^.]{0,30}\btests?\b|utility\b[^.]{0,40}\b(?:with tests|and tests)\b|
   commit (?:it|on your branch|the branch|push|the file)|commit on\b|
   make\s+(?:a|an|the)\s+(?:short\s+)?(?:animated\s+)?(?:film|video)\b)
""")
_RE_BUILD_VERIFY = re.compile(r"(?is)\b(?:scripts tests?|tests? py)\b[^.]{0,100}\b(?:fails? on|passes|so that)\b|"
                              r"\bcommit on your branch\b|\bworktree\b[^.]{0,80}\b(?:modify|write|add|fix|commit)\b")
_RE_SCAN_START = re.compile(r"""(?isx)^\W*(?:read[- ]only|no[- ]edit|no network no edits|audit\b|scan\b|survey\b|inventory\b|
   triage\b|verify\b|research\b|mining task|look at the image|drafting task|
   are (?:a|an|the) (?:read[- ]only\s+)?(?:research scanner|audit owner|bounded audit))\b""")
_RE_SCAN_PAIR = re.compile(r"""(?isx)
 \b(?:read[- ]only|no edits|edit nothing|change nothing|do not edit|not edit|change no file)\b[^.]{0,140}
   \b(?:report|findings?|summary|verdict|recommendations?|audit|verify|check|status|keys|quota|minutes|usage|re-check|recheck|look at|print)\b
 | \b(?:audit|scan|survey|inventory|report|verify|check|summarize|mining task)\b[^.]{0,120}
   \b(?:read[- ]only|no edits|edit nothing|change nothing|do not edit|not edit|change no file)\b
 | \b(?:write|put|leave)\b[^.]{0,60}\b(?:findings|report)\b[^.]{0,60}\b(?:\.md|file)\b
 | \bonly with the path and a line summary\b
""")
_RE_IMPERATIVE = re.compile(r"(?is)\b(?:fix (?:it|this|the|in place|what|a |an )|implement\b|modify\b|repair\b|"
                            r"harden\b|add (?:a |an |the )?(?:regression )?test|commit (?:it|the|on|your)\b|"
                            r"make [^.]{0,60} pass|write [^.]{0,50}\b(?:test|tests|code|utility)\b|"
                            r"produce [^.]{0,60}\butility\b)")


def prompt_job(text):
    """The job type an unrecorded agent's prompt clearly asks for, else "" so it stays unrecorded."""
    if not text:
        return ""
    t = text.strip()
    head = t[:500].lower()
    if "<turn>" in head or head.startswith(("user:", "a person asked", "reply")):
        return ""
    h = t[:1500]
    if _RE_PLAN.search(h):
        return "plan"
    if (_RE_ROLE_REVIEW.search(h)
            or (re.search(r"(?is)^\W*(?:review|read[- ]only review|review round)", h) and not _RE_REVIEW_REJECT.search(h))
            or (_RE_REVIEW_OBJ.search(h) and _RE_NOEDIT.search(h))
            or (_RE_NOEDIT.search(h[:300]) and re.search(r"(?is)\b(?:diff|commit|pull request|pr\b|patch|branch)\b", h)
                and re.search(r"(?is)\b(?:findings?|defect|review|merge-blocking|regression|fixed)\b", h))):
        if not _RE_REVIEW_REJECT.search(_RE_NOEDIT.sub(" ", h)):
            return "review"
    if _RE_BUILD_ROLE.search(h) or ((_RE_BUILD_ASK.search(h) or _RE_BUILD_VERIFY.search(h)) and not _RE_NOEDIT.search(h[:300])):
        return "build"
    clean_n = _RE_NOEDIT.sub(" ", h)
    if _RE_SCAN_START.search(h) and not _RE_IMPERATIVE.search(clean_n):
        return "scan"
    if _RE_SCAN_PAIR.search(h) and not _RE_IMPERATIVE.search(clean_n):
        return "scan"
    if (_RE_NOEDIT.search(h)
            and not re.search(r"(?is)\b(?:review|reviewer|verdict|diff|commit|pr\b|merge-ok|fix-first)\b", h)
            and not _RE_IMPERATIVE.search(clean_n)):
        return "scan"
    return ""


def prompt_role_job(paths, codex=False):
    return prompt_job(prompt_text(paths, codex))


def agent_role(path):
    try:
        with open(re.sub(r"\.jsonl(\.zst)?$", ".meta.json", path)) as fh:
            return json.load(fh).get("agentType") or ""
    except (OSError, ValueError, AttributeError):
        return ""


def classify(nodes, scans, agent_of, tries):
    """-> {agent id: (kind, job type)}, {kind: model names}. scans: transcript -> its scan; tries: the queue's attempts."""
    paths = defaultdict(list)
    for path, nid in agent_of.items():
        paths[nid].append(path)
    ran, models, lanes = queue_models(tries)
    out = {}
    for nid, n in nodes.items():
        own = sorted(paths[nid])
        first = scans[own[0]] if own else {}
        if n["family"] == "swarm":  # a job older than telemetry has its lane and at most a model name
            older = model_kind(n.get("model")) if n.get("model") else lanes.get(n.get("lane"), "q-unknown")
            kind = ran.get(nid.split(":", 1)[1], older)  # by its id: the label may carry a masked place
            job = n["what"] if n["what"] in dict(JOBS) else "x-queue"
        elif nid.startswith("claude-sub:"):
            role = next((r for r in map(agent_role, own) if r), "")
            kind, job = "sub", role_job(role) if role_job(role) != "x-sub" else (prompt_role_job(own) or "x-sub")
        elif n["family"] == "codex":
            by_exec = first.get("role") == "exec"
            kind, job = "codex", role_job(first["role"]) if first.get("sub") else (prompt_role_job(own, True) or "x-script") if by_exec else "chat"
        else:
            script = any(scans[p].get("entry", "").startswith("sdk") for p in own)
            kind, job = ("script", prompt_role_job(own) or "x-script") if script else ("lead", "chat")
        out[nid] = (kind, job)
    return out, models
