"""Tool calls that touch a shared channel, read from Claude and Codex transcripts.

flow.py turns these into line weights. Each transcript is read once per
(mtime, size); only call id, time, channel, direction and server name are kept.
"""
import json
import re

import extract as ex
import repl

CACHE_VERSION = 7
SERVERS = [(label, re.compile(rx)) for label, rx in (
    ("Chrome browser", r"claude-in-chrome|Claude_Browser"), ("Playwright browser", r"playwright"),
    ("Desktop control", r"computer-use"), ("GitHub", r"^github"),
)]
_RX_APP = re.compile(r"^(?:ccd_|terminal\b)")  # the desktop app's own plan list, reply buttons and panes

_PATH = r"[^\s\"'`;|&<>()]*"
STORES = {"memory": _PATH + r"(?:/memory/[\w./-]*\.md|\.claude/rules/|"
                            r"(?:CLAUDE|AGENTS|GEMINI|MEMORY|LESSONS)\.md)",
          "ledger": _PATH + r"task-list/(?!swarm/)[\w.-]"}
_ARG = r"(?:'[^'\n]*'|\"[^\"\n]*\"|[^;&|\n>'\"]){0,400}?"
_READ = r"\b(?:cat|head|tail|sed(?!\s+-i)|e?grep|rg|awk|wc|nl|jq|diff)\s" + _ARG + r"|\b(?:Read|file)\([^)\n]{0,200}?"
_WRITE = (r">>?\s*[\"']?|\btee\s+(?:-a\s+)?[\"']?|\bsed\s+-i\s" + _ARG + r"|\b(?:edit|write|Edit|Write)\([^)\n]{0,200}?"
          r"|\*\*\* (?:Update|Add) File: ")
_RX_STORE = {k: re.compile(p) for k, p in STORES.items()}
_RX_HINT = re.compile(r"/memory/|\.claude/rules/|(?:CLAUDE|AGENTS|GEMINI|MEMORY|LESSONS)\.md|task-list/")
_RX_TEXT = [(k, d, re.compile("(?:%s)%s" % (verb, p))) for k, p in STORES.items() for d, verb in (("in", _READ), ("out", _WRITE))]
_CMD = r"(?:^|[;&|(\n`]|\\n|\bdo\s|\bthen\s|\b(?:cmd|command)[\"']?\s*:\s*[\"'])\s*(?:(?:\w+=\S*|timeout \w+|rtk|proxy|batch)\s+)*(?:[\w/.~-]*/)?"
_RX_ADD = re.compile(_CMD + r"swarm\s+add\s+(?!-h|--help)")
_RX_SEND = re.compile(_CMD + r"crss\s+send\s+(?!-h|--help)")
_RX_INNER = re.compile(r"\b(mcp__[\w-]+)[\"']?\]?\(")
_RX_INNER_MSG = re.compile(r"\bSendMessage\(")
MESSAGE_TOOLS = ("SendMessage", "send_message", "followup_task", "send_input")
START_TOOLS = ("Agent", "Task", "Workflow", "spawn_agent")


def server_of(tool):
    """mcp__github__get_pr -> github; Codex lists every app under codex_apps."""
    return tool[5:].replace("codex_apps__", "").split("__")[0].split(":")[0]


def server_label(name):
    return next((label for label, rx in SERVERS if rx.search(name)), "Other servers")


def mcp_hits(tools):
    return {("mcp", "out", s) for s in map(server_of, tools) if not _RX_APP.match(s)}


def classify_call(name, inp):
    """One tool call -> {(channel, direction, part)}. Each pair counts once per call."""
    out = set()
    if name.startswith("mcp__"):
        return {("peer", "out", "")} if name.endswith("__send_message") else mcp_hits([name])
    if name in START_TOOLS:
        return {("agents", "out", "")}
    if name in MESSAGE_TOOLS:
        return {("peer", "out", "")}
    if name in ("Read", "Write", "Edit", "MultiEdit"):
        path = str(inp.get("file_path") or "") if isinstance(inp, dict) else ""
        return {(k, "in" if name == "Read" else "out", "") for k, rx in _RX_STORE.items() if rx.match(path)}
    if isinstance(inp, dict):
        text = inp.get("command") or inp.get("cmd") or inp.get("code") or ""
        text = text[-1] if isinstance(text, list) and text else text
    else:
        text = inp
    if not isinstance(text, str) or not text:
        return out
    if name != "apply_patch":
        text = ex._heredocs(text)[0]
    for k, d, rx in _RX_TEXT if _RX_HINT.search(text) else ():
        if rx.search(text):
            out.add((k, d, ""))
    if "swarm" in text and _RX_ADD.search(text):
        out.add(("queue", "out", ""))
    if name not in ("Bash", "REPL") and "crss" in text and _RX_SEND.search(text):  # extract.py counts those two
        out.add(("crss", "out", ""))
    if name in ("REPL", "exec"):
        out |= mcp_hits(_RX_INNER.findall(text))
        if _RX_INNER_MSG.search(text):
            out.add(("peer", "out", ""))
    return out


def tool_calls(raw):
    """Yield (call id, time, tool name, input) from a Claude or Codex transcript. A REPL script whose calls are
    logged one by one is left out: those stand for it."""
    itemised = repl.logged(raw)
    for line in raw.split(b"\n"):
        claude = b'"tool_use"' in line
        if not claude and b'_call"' not in line:
            continue
        try:
            o = json.loads(line)
        except ValueError:
            continue
        ts = ex.parse_iso(o.get("timestamp"))
        if claude and o.get("type") == "assistant":
            content = (o.get("message") or {}).get("content")
            for b in content if isinstance(content, list) else ():
                if o.get("isVirtual") and isinstance(b, dict) and b.get("name") == "REPL":  # repeats a script's error
                    continue
                if isinstance(b, dict) and b.get("type") == "tool_use" and b.get("id") not in itemised:
                    yield b.get("id") or "", ts, b.get("name") or "", b.get("input") or {}
        elif o.get("type") == "response_item":
            p = o.get("payload") or {}
            name, space = p.get("name") or "", p.get("namespace") or ""
            if p.get("type") == "custom_tool_call":
                yield p.get("call_id") or "", ts, name, p.get("input") or ""
            elif p.get("type") == "function_call":
                try:
                    args = json.loads(p.get("arguments") or "{}")
                except ValueError:
                    args = {}
                yield (p.get("call_id") or "", ts,
                       "%s__%s" % (space, name) if space.startswith("mcp__") else name, args)


def scan_calls(path):
    return [[cid, ts] + list(hit) for cid, ts, name, inp in tool_calls(ex.read_all(path))
            for hit in sorted(classify_call(name, inp))]


def cached_calls(paths, files):
    """Channel calls per transcript: {path: [[call id, time, channel, direction, part], …]}."""
    return ex.scan_cached(paths, "calls", CACHE_VERSION, scan_calls, files)[0]
