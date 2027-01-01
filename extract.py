#!/usr/bin/env python3
"""Read-only fleet extractor: agents, who started them, who wrote to whom.

One function per source. Sources are only read (sqlite opened mode=ro, transcripts streamed once and
cached by path+mtime+size); the only writes are inside this repo (data/, .cache/). flow.py is the one
entry point: it runs extract() and writes every data file from it with a single as-of time.
"""
import contextlib
import fcntl
import functools
import hashlib
import json
import math
import os
import re
import shutil
import sqlite3
import subprocess
import tempfile
import time
import urllib.parse
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from multiprocessing import Pool

import config
import repl
from jobtype import JUDGED, named
from queuelog import base_job as _base_job, find_brief, job_type, left_change, read_status, scan_briefs
from repos import NONE, UNKNOWN, Repos, chain

ROOT = os.path.dirname(os.path.abspath(__file__))
FAMILIES = ["claude", "codex", "swarm", "bus", "other"]

HISTORY_FROM = datetime.now(timezone.utc).date().isoformat()
WINDOWS = config.periods(HISTORY_FROM, HISTORY_FROM)
SPLIT_DATE = WINDOWS[1][2]
SUGGEST_TOOL = "mcp__ccd_turn__wrap_up"  # its actions are the desktop app's reply buttons
_HARNESS_PREFIX = ("<subagent_notification>", "<goal_context>", "<codex_delegation>",
                   "<external_codex_apps_open_page>")
# Names in these areas are published as research-N: substrings of the joined name, or whole words of it.
PRIVATE = [re.compile(pattern, re.I) for pattern in
           [re.escape(w) for w in config.SETTINGS["private"]["words"] if w] + config.SETTINGS["private"]["regexes"]]
_RX_NAME = re.compile(r"[A-Za-z0-9_.\-]+")
CACHE_VERSION = 15
MIRROR_WINDOW = 900  # seconds between a mirrored crss bus row and its transcript turn
SEND_WINDOW = 900  # seconds a transcript turn may follow its crss send
SEND_EARLY = 5  # clock slack: how far a turn may precede its send
SEND_MIN_LEN = 40  # shorter messages are too generic to match on text alone
RETRY_WINDOW = 600  # the same message to the same name again is a retry
SEND_SLACK = 120  # seconds a session's lifespan may miss a message timestamp
_RX_PASTED = re.compile(r'^<pasted_content id="([0-9a-fA-F]+)">\s*\n?(.*?)</pasted_content id="\1">$', re.S)
_INSN_TAGS = (
    ("timers", re.compile(r"^(?:Wake(?:\s|:|\(|$)|timer:|Timed check \(from )")),
    ("mailbox-watch", re.compile(r"^\[mailbox-watch\]")),
    ("swarm-job", re.compile(r"^swarm job ")),
    ("crss", re.compile(r"^Launcher: ")),
)
# Terminal turns only: a timer, another session or a launch brief typed them, not the operator. Checked by
# reading the shapes that match; what no rule knows stays "sender unknown".
_TERMINAL_TAGS = (
    ("timers", re.compile(
        r"^(?:(?:Wake|wake|WAKE)(?! up\b)(?:\s|:|\(|$)|Timer(?: \(|:| \d| \S+-\S+ \()|TIMER WAKE\b"
        r"|(?:\S+ ){1,4}\(?(?:timer|wake)\)?(?::| \(| \d)|\S+-(?:watch|mix|health): |\S+Z \w+WATCH\b|USAGE WATCH\b"
        r"|(?:Hourly|Overnight|Fleet|Nightly|Daily|Morning) (?:\S+ ){0,2}sweep\b|Sweep(?: \(| \d| findings)"
        r"|Fleet pace hold|Swarm queue is |\d\d?[:-]\d\d (?:\S+ ){0,3}(?:check|check-in)\b)")),
    ("lead", re.compile(r"^(?:\[lead\]|(?:From|SendMessage) [\w-]+\b|[\w-]+ (?:->|→) [\w-]+|report on bus\b)")),
    ("brief", re.compile(
        r"^(?:# \S(?=[\s\S]{400})|You (?:are|run) (?=[\s\S]{200})|(?:First r|R)ead (?:~|/)\S+(?=[\s\S]{80})"
        r"|(?:New t|T)ask(?: \([^)]*\))?[:.] (?=[\s\S]{200})|OPERATOR ASK|Operator\b)")),
)
AUTO_LABEL = {"review": "automatic reviews", "land": "landing jobs"}  # jobs the queue's own loops write, by their names
_RX_PREFIX = re.compile(r"^(?:[A-Za-z_]\w*=.*|-.*|\d+[smh]?|timeout|env|do|then|else|if|elif|while|!|\{|time|nohup|batch|command|exec|rtk|proxy)$")
_RX_SENT = re.compile(r"^(?:delivered$|queued \(session )", re.M)
_RX_REFUSED = re.compile(r"not sent|nothing sent|is down \(|no live claude|waiting on a dialog|empty message|"
                         r"cannot read|unknown session|no such session|session down|UNVERIFIED")
_RX_HEX = re.compile(r"0x[0-9a-fA-F]{4,}")
_RX_SID = re.compile(rb'"sessionId":"([0-9a-fA-F-]{36})"')
_RX_CWD = re.compile(rb'"cwd":"([^"]*)"')
_RX_ENTRY = re.compile(rb'"entrypoint":"([^"]+)"')
_RX_TS = re.compile(rb'"timestamp":"([0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9:.]*Z?)"')
_RX_RV = re.compile(r"^rv\d*-(.+)$")
_INJECTED_PREFIX = ("# AGENTS.md", "<environment_context>", "<recommended_plugins>",
                    "<codex_internal_context", "<permissions", "# Context from my IDE setup",
                    "# Files mentioned by the user:")


def is_neutral_name(token):
    return any(rx.search(token) for rx in PRIVATE)


def _read_json_map(path):
    try:
        with open(path) as fh:
            data = json.load(fh)
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _private_folder(folder):
    os.makedirs(folder, mode=0o700, exist_ok=True)
    if os.path.islink(folder):
        raise OSError("refusing symlinked folder: %s" % folder)
    with contextlib.suppress(OSError):
        os.chmod(folder, 0o700)


def _write_json_map(path, known):
    folder = os.path.dirname(path) or "."
    _private_folder(folder)
    tmp = None
    try:
        fd, tmp = tempfile.mkstemp(prefix=os.path.basename(path) + ".tmp.", dir=folder)
        with os.fdopen(fd, "w") as fh:
            json.dump(known, fh)
        os.replace(tmp, path)
        tmp = None
        with contextlib.suppress(OSError):
            os.chmod(path, 0o600)
    finally:
        if tmp:
            with contextlib.suppress(OSError):
                os.unlink(tmp)


@contextlib.contextmanager
def _map_lock(path):
    """One writer at a time across worktrees: two refreshes must not give two names the same number."""
    folder = os.path.dirname(path) or "."
    _private_folder(folder)
    with contextlib.suppress(OSError):
        if not os.path.islink(path):
            os.chmod(path, 0o600)
    fd = os.open(path + ".lock", os.O_WRONLY | os.O_CREAT | os.O_APPEND | os.O_NOFOLLOW, 0o600)
    with contextlib.suppress(OSError):
        os.fchmod(fd, 0o600)
    with os.fdopen(fd, "a") as fh:
        fcntl.flock(fh, fcntl.LOCK_EX)
        yield


def _seed_map_paths(root):
    seeds = []
    try:
        common = subprocess.run(["git", "-C", root, "rev-parse", "--git-common-dir"],
                                capture_output=True, text=True, timeout=10).stdout.strip()
        if common:
            if not os.path.isabs(common):
                common = os.path.normpath(os.path.join(root, common))
            main = os.path.dirname(common) if os.path.basename(common) == ".git" else common
            seeds.append(os.path.join(main, ".cache/neutral.json"))
    except (OSError, subprocess.SubprocessError):
        pass
    here = os.path.join(root, ".cache/neutral.json")
    if here not in seeds:
        seeds.append(here)
    return seeds


def neutral_map_path():
    """One shared name -> N map across worktrees: the env override or the user data dir."""
    path = (os.environ.get("SWARM_MAP_NEUTRAL") or "").strip() or os.path.expanduser(
        "~/.local/share/agent-swarm-map/neutral.json")
    if not os.path.exists(path):
        with _map_lock(path):
            for seed in _seed_map_paths(ROOT) if not os.path.exists(path) else ():
                known = _read_json_map(seed)
                if known:
                    _write_json_map(path, known)
                    break
    return path


def neutralize(text, map_path):
    """Swap configured names for research-N. The name -> N map stays outside
    every worktree, so a name keeps its label from one refresh to the next."""
    if not PRIVATE or not _RX_NAME.search(text):
        return text
    with _map_lock(map_path):
        known = _read_json_map(map_path)
        before = len(known)


        def sub(m):
            # keep a launch date and a full stop, so "name-1221" and "name" share a label
            name, tail = re.match(r"(.*?)((?:-\d{4})?\.*)$", m.group(0)).groups()
            if not is_neutral_name(name):
                return m.group(0)
            return "research-%d%s" % (known.setdefault(name.lower(), len(known) + 1), tail)

        out = _RX_NAME.sub(sub, text)
        if len(known) != before:
            _write_json_map(map_path, known)
        return out


def now_iso():
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def parse_iso(s):
    """ISO with microseconds -> epoch seconds, else 0."""
    if not s:
        return 0
    s = s.strip()
    try:
        if s.endswith("Z"):
            s = s[:-1] + "+00:00"
        return int(datetime.fromisoformat(s).timestamp())
    except ValueError:
        try:
            return int(datetime.strptime(s[:16], "%Y-%m-%dT%H:%M").replace(tzinfo=timezone.utc).timestamp())
        except ValueError:
            return 0


def monday_of(ts):
    d = datetime.fromtimestamp(ts, tz=timezone.utc).date()
    return (d - timedelta(days=d.weekday())).isoformat()


def month_of(ts):
    return datetime.fromtimestamp(ts, tz=timezone.utc).strftime("%Y-%m") if ts else ""


def day_start(ts):
    return int(ts // 86400) * 86400


def _rx(rx, raw):
    m = rx.search(raw)
    return m.group(1).decode("utf-8", "replace") if m else ""


def _first_ts(raw):
    m = _RX_TS.search(raw)
    return parse_iso(m.group(1).decode()) if m else 0


def read_all(path):
    raw = _read_bytes(path)
    if b'"type": ' not in raw:
        return raw
    lines = []
    for line in raw.splitlines():
        try:
            lines.append(json.dumps(json.loads(line), separators=(",", ":"), ensure_ascii=False).encode())
        except (ValueError, UnicodeError):
            lines.append(line)
    return b"\n".join(lines)


def _read_bytes(path):
    if path.endswith(".zst"):
        try:
            return subprocess.run(["zstd", "-dc", path], capture_output=True).stdout
        except OSError:
            return b""
    try:
        with open(path, "rb") as fh:
            return fh.read()
    except OSError:
        return b""


def _add_ins(ins, channel, day, n=1):
    """Turns are counted per day; build_instructions folds days into months."""
    if not day:
        return
    d = ins.setdefault(channel, {})
    d[day] = d.get(day, 0) + n


def day_of(ts):
    return datetime.fromtimestamp(ts, tz=timezone.utc).strftime("%Y-%m-%d") if ts else ""


def since_day(ts):
    """The day to name for records that begin at ts: the next day when they begin in an afternoon."""
    return day_of(ts + 43200)


# --------------------------------------------------------------------------
# transcript pass (Claude + Codex), cached by path+mtime+size
# --------------------------------------------------------------------------
def normalize_turn_text(text, *pastes):
    """Strip Claude's pasted_content wrapper (crss pastes) and outer whitespace."""
    t = (text or "").strip()
    for _ in range(pastes[0] if pastes else 1):
        m = _RX_PASTED.match(t)
        if not m:
            break
        t = m.group(2).strip()
    return t


def _turn_tag(text, terminal=False):
    return next((name for name, rx in _INSN_TAGS + (_TERMINAL_TAGS if terminal else ()) if rx.match(text)), "")


def _heredocs(cmd):
    """-> (cmd without heredoc bodies, [(opening line, body)])."""
    out, found, lines, i = [], [], cmd.split("\n"), 0
    while i < len(lines):
        line = lines[i]
        out.append(line)
        i += 1
        for m in re.finditer(r"(?<!<)<<(-?)[ \t]*(['\"]?)([A-Za-z_][A-Za-z0-9_]*)\2", line):
            buf = []
            while i < len(lines):
                body = lines[i]
                i += 1
                if (body.lstrip("\t") if m.group(1) else body) == m.group(3):
                    break
                buf.append(body)
            found.append((line, "\n".join(buf)))
    return "\n".join(out), found


def _shell_lex(cmd):
    toks, i, n = [], 0, len(cmd)
    while i < n:
        c = cmd[i]
        if c in " \t\r":
            i += 1
            continue
        if c == "\\" and i + 1 < n and cmd[i + 1] == "\n":  # line continuation: the shell joins the lines
            i += 2
            continue
        if c == "\n" or c in ";()":
            toks.append(("op", c)); i += 1; continue
        if c == "#" and (not toks or toks[-1][0] == "op"):
            j = cmd.find("\n", i)
            i = n if j < 0 else j
            continue
        start = i
        if c.isdigit():
            j = i
            while j < n and cmd[j].isdigit():
                j += 1
            if j < n and cmd[j] in "<>":
                i = j
                c = cmd[i]
            else:
                start = None
        if start is not None and c in "<>":
            j = i + 1
            if j < n and cmd[j] in "<>&":
                j += 1
                if j < n and cmd[j] == "&":
                    j += 1
                elif j < n and cmd[j] == ">":
                    j += 1
            if j < n and cmd[j].isdigit() and "&" in cmd[i:j]:
                j += 1
            toks.append(("op", cmd[i:j])); i = j; continue
        if c in "&|":
            if i + 1 < n and cmd[i + 1] == c:
                toks.append(("op", cmd[i:i + 2])); i += 2
            else:
                toks.append(("op", c)); i += 1
            continue
        if start is not None and c.isdigit():
            i = start
        buf = []
        while i < n:
            c = cmd[i]
            if c in " \t\r\n;()<>":
                break
            if c in "&|":
                if c == "&" and i + 1 < n and cmd[i + 1] == ">":
                    break
                if buf:
                    break
                break
            if c == "\\":
                if i + 1 < n:
                    if cmd[i + 1] != "\n":
                        buf.append(cmd[i + 1])
                    i += 2; continue
                i += 1; continue
            if c == "'":
                j = cmd.find("'", i + 1)
                if j < 0:
                    j = n
                buf.append(cmd[i + 1:j]); i = j + 1; continue
            if c == '"':
                i += 1
                while i < n and cmd[i] != '"':
                    if cmd[i] == "\\" and i + 1 < n and cmd[i + 1] in '"\\$`\n':
                        if cmd[i + 1] != "\n":
                            buf.append(cmd[i + 1])
                        i += 2; continue
                    buf.append(cmd[i]); i += 1
                i += 1; continue
            if c == "`":
                j = cmd.find("`", i + 1)
                j = n if j < 0 else j
                buf.append(cmd[i:j + 1]); i = j + 1; continue
            if c == "$" and i + 1 < n and cmd[i + 1] == "(":
                depth, j = 1, i + 2
                while j < n and depth:
                    if cmd[j] == "(":
                        depth += 1
                    elif cmd[j] == ")":
                        depth -= 1
                    j += 1
                buf.append(cmd[i:j]); i = j; continue
            buf.append(c); i += 1
        toks.append(("word", "".join(buf)))
    return toks


def _shell_segments(cmd):
    segs, cur = [], []
    for kind, val in _shell_lex(cmd):
        if kind == "op" and val in (";", "&&", "||", "|", "\n", "(", ")", "&"):
            if cur:
                segs.append(cur); cur = []
        else:
            cur.append((kind, val))
    if cur:
        segs.append(cur)
    return segs


def _expand_vars(s, env):
    if not s:
        return s
    def rep(m):
        k = m.group(1) or m.group(2)
        return env.get(k, m.group(0))
    for _ in range(3):
        ns = re.sub(r"\$\{([A-Za-z_][A-Za-z0-9_]*)\}|\$([A-Za-z_][A-Za-z0-9_]*)", rep, s)
        if ns == s:
            break
        s = ns
    return s


def _cmd_substitutions(s):
    out, i, n = [], 0, len(s)
    while i < n:
        if s[i] == "$" and i + 1 < n and s[i + 1] == "(":
            depth, j, quote = 1, i + 2, None
            while j < n and depth:
                c = s[j]
                if quote:
                    if c == "\\" and quote == '"' and j + 1 < n:
                        j += 2; continue
                    if c == quote:
                        quote = None
                elif c in "'\"":
                    quote = c
                elif c == "(":
                    depth += 1
                elif c == ")":
                    depth -= 1
                j += 1
            if depth == 0:
                out.append(s[i + 2:j - 1]); i = j; continue
        elif s[i] == "`":
            j = s.find("`", i + 1)
            if j > 0:
                out.append(s[i + 1:j]); i = j + 1; continue
        i += 1
    return out


def parse_crss_sends(cmd):
    clean = _heredocs(cmd or "")[0]
    env = {}
    loop_vars = {}
    _missing = object()
    loops = []
    out = []

    def passes(*texts):
        """The texts once per pass of every loop whose variable they use."""
        rows = [texts]
        for var, items in loop_vars.items():
            rx = re.compile(r"\$\{" + re.escape(var) + r"\}|\$" + re.escape(var) + r"(?![A-Za-z0-9_])")
            if any(rx.search(t) for t in texts):
                rows = [tuple(rx.sub(lambda _m, it=it: it, t) for t in row) for row in rows for it in items]
        return rows

    def walk(segs):
        for seg in segs:
            _keys = {"do", "then", "else", "elif", "fi", "done", "in", "!", "{", "}", "case", "esac"}
            _fi = next((i for i, (k, v) in enumerate(seg) if k == "word" and v not in _keys), None)
            _first = seg[_fi][1] if _fi is not None else None
            if _first in ("while", "until"):
                loops.append(("w", None, None))
            elif _first == "for":
                var = None
                vals = []
                if _fi + 1 < len(seg) and seg[_fi + 1][0] == "word":
                    var = seg[_fi + 1][1]
                    if _fi + 2 < len(seg) and seg[_fi + 2] == ("word", "in"):
                        for k, v in seg[_fi + 3:]:
                            if k != "word":
                                break
                            vals.extend(x for x, in passes(v) if x and "$" not in x)
                prev = loop_vars.get(var, _missing)
                if vals and var is not None:
                    loop_vars[var] = vals
                loops.append(("f", var, prev))
            for i, (kind, val) in enumerate(seg):
                if kind != "word":
                    continue
                for sub in _cmd_substitutions(val):
                    if "crss" in sub and "send" in sub:
                        walk(_shell_segments(sub))
                m = re.match(r"^(?:export\s+)?([A-Za-z_][A-Za-z0-9_]*)=(.*)$", val)
                if m and "$(" not in m.group(2) and "`" not in m.group(2):
                    env[m.group(1)] = _expand_vars(m.group(2), env)
                if val in ("bash", "sh") and i + 2 < len(seg) and seg[i + 1] == ("word", "-c") and seg[i + 2][0] == "word":
                    walk(_shell_segments(seg[i + 2][1]))
            for i in range(len(seg) - 2):
                k0, v0 = seg[i]
                if k0 != "word" or not re.search(r"(^|/)crss(\.sh)?$", v0):
                    continue
                k1, v1 = seg[i + 1]
                k2, v2 = seg[i + 2]
                if k1 != "word" or v1 != "send" or k2 != "word":
                    continue
                # crss must be the command being run, not an argument of echo and the like
                if not all(k != "word" or _RX_PREFIX.match(v) for k, v in seg[:i]):
                    continue
                if any(v in ("--help", "-h") for k, v in seg[i + 2:i + 4] if k == "word"):
                    continue
                kind, val = "text", ""
                text_parts, j = [], i + 3
                while j < len(seg):
                    tk, tv = seg[j]
                    if tk == "op":
                        if tv in (">", ">>", "<"):
                            j += 2
                            continue
                        if tv.startswith((">", "<")) or ">&" in tv or "&>" in tv:
                            j += 1
                            continue
                        break
                    if tv == "--file":
                        if j + 1 < len(seg) and seg[j + 1][0] == "word":
                            kind, val = "file", _expand_vars(seg[j + 1][1], env)
                            j += 2
                            continue
                        j += 2
                        continue
                    if tv == "--expect-identity":
                        j += 2
                        continue
                    text_parts.append(_expand_vars(tv, env))
                    j += 1
                if kind == "text":
                    val = " ".join(text_parts)
                    if not val.strip():
                        continue
                for name, value in passes(_expand_vars(v2, env), val):
                    if name.startswith("-"):
                        continue
                    if not re.match(r"^[A-Za-z0-9_.-]+$", name):
                        name = ""  # only the running shell knew who: one message, nobody named
                    out.append({"name": name, "kind": kind, "value": value})
            def closer(i, tk):
                if tk != ("word", "done"):
                    return False
                prev = seg[:i]
                if not all(t[0] == "op" for t in prev):
                    return False
                return not prev or not (prev[-1][1][0] in "<>" or "&>" in prev[-1][1])
            ndone = sum(1 for i, tk in enumerate(seg) if closer(i, tk))
            for _ in range(ndone):
                if not loops:
                    continue
                kind, var, prev = loops.pop()
                if kind == "f" and var is not None:
                    if prev is _missing:
                        loop_vars.pop(var, None)
                    else:
                        loop_vars[var] = prev
    walk(_shell_segments(clean))
    return out


def _sha(text):
    return hashlib.sha256(text.encode("utf-8", "replace")).hexdigest()


def _mirror_key(text):
    """Survives the bus truncating a long mirrored send."""
    return _sha(text[:3000])


def _full_path(path, cwd, home=None):
    if not path or "$" in path or "`" in path:
        return ""
    path = os.path.expanduser(path)
    if not os.path.isabs(path):
        if not cwd:
            return ""
        path = os.path.join(cwd, path)
    path = os.path.normpath(path)
    home = home or os.path.expanduser("~")
    roots = [r for r in (home, cwd) if r]
    real = os.path.realpath(path)
    if not any(os.path.realpath(r) == real or real.startswith(os.path.realpath(r) + os.sep) for r in roots):
        return ""
    return path


def _note_heredoc_files(cmd, cwd, written, home=None):
    """Remember what a heredoc wrote to a file, for a later `send --file`."""
    env = {}
    for m in re.finditer(r"""(?:^|[;&\s])([A-Za-z_]\w*)=(["']?)([^\s"';&|]+)\2""", cmd):
        env[m.group(1)] = _expand_vars(m.group(3), env)
    for line, body in _heredocs(cmd)[1]:
        m = re.search(r"""(?:(?<![<>&0-9])>(?!&)|\btee\s+(?:-a\s+)?)\s*(["']?)([^\s"';&|<>]+)\1""", line)
        path = _full_path(_expand_vars(m.group(2), env), cwd, home) if m else ""
        if path:
            written[path] = body


def _send_text(ev, cwd, written, home=None):
    """The message a parsed send carried, or "" when it cannot be recovered."""
    if ev["kind"] == "text":
        return normalize_turn_text(ev["value"])
    path = _full_path(ev["value"], cwd, home)
    if not path:
        return ""
    if path in written:
        return normalize_turn_text(written[path])
    try:
        if not os.path.isfile(path) or os.path.getsize(path) > 4 * 1024 * 1024:
            return ""
        with open(path, "rb") as fh:
            return normalize_turn_text(fh.read().decode("utf-8", "replace"))
    except OSError:
        return ""


def _delivered(sends, result, script=False):
    """Drop the sends of one tool call that its output says were refused. A REPL script runs many
    commands, so there a send goes only when the refusal names its recipient."""
    out = result.get("content")
    if isinstance(out, list):
        out = "\n".join(x.get("text") or "" for x in out if isinstance(x, dict))
    out = out if isinstance(out, str) else ""
    refused = [ln for ln in out.split("\n") if _RX_REFUSED.search(ln)]
    if not script and not _RX_SENT.search(out) and (refused or result.get("is_error")):
        return []
    return [s for s in sends if not s[1] or
            not any(re.search(r"(?<![\w.-])%s(?![\w.-])" % re.escape(s[1]), ln) for ln in refused)]


def scan_claude(path, home=None):
    raw = read_all(path)
    if not raw:
        return None
    cwd = _rx(_RX_CWD, raw)
    weight = 0
    events = []  # [record uuid, time, channel]
    peers = []
    offered = set()  # hashes of reply buttons offered so far in this transcript
    sends = []
    pending = {}  # tool_use id -> [is a REPL script, its sends], until the result says they went
    written = {}
    js = {} if b'"name":"REPL"' in raw and b"crss" in raw and b"send" in raw else None  # constants of its scripts
    began = 0  # when the last script started; its calls are all logged when it ends
    itemised = repl.logged(raw) if js is not None else ()  # their calls stand beside them as Bash and Write

    def note(path, text):
        if _full_path(path, cwd, home):
            written[_full_path(path, cwd, home)] = text

    turns = []
    last_ts = 0
    for line in raw.split(b"\n"):
        if b'"type":"assistant"' in line:  # field order varies, so read the top level
            try:
                o = json.loads(line)
            except ValueError:
                continue
            if o.get("type") == "assistant" and o.get("message"):
                weight += not o.get("isVirtual")  # a script's own call is no turn
                ts = parse_iso(o.get("timestamp"))
                if ts > last_ts:
                    last_ts = ts
                msg = o["message"] if isinstance(o["message"], dict) else {}
                cont = msg.get("content")
                if ts and isinstance(cont, list):
                    for block in cont:
                        if not isinstance(block, dict) or block.get("type") != "tool_use":
                            continue
                        inp = block.get("input") or {}
                        if block.get("name") == SUGGEST_TOOL:
                            for a in inp.get("actions") or []:
                                for v in (a.get("message"), a.get("label")) if isinstance(a, dict) else ():
                                    if isinstance(v, str) and v.strip():
                                        offered.add(_sha(normalize_turn_text(v)))
                        if block.get("name") == "Write":
                            path, body = _full_path(inp.get("file_path"), cwd, home), inp.get("content")
                            if path and isinstance(body, str):
                                written[path] = body
                        if block.get("name") == "Bash" and isinstance(inp.get("command"), str):
                            cmds = [inp["command"]]
                        elif block.get("name") == "REPL" and js is not None and isinstance(inp.get("code"), str):
                            cmds = list(repl.commands(inp["code"], js, note))
                            if not o.get("isVirtual"):
                                began = ts
                            if block.get("id") in itemised:  # only the files it writes are news
                                cmds = []
                        else:
                            continue
                        for cmd in cmds:
                            if "<<" in cmd:
                                _note_heredoc_files(cmd, cwd, written, home)
                            if "crss" not in cmd or "send" not in cmd:
                                continue
                            for ev in parse_crss_sends(cmd):
                                txt = _send_text(ev, cwd, written, home)
                                pending.setdefault(block.get("id"), [block["name"] == "REPL", []])[1].append(
                                    [began if o.get("isVirtual") and began else ts, ev["name"], _sha(txt) if txt else "", len(txt),
                                     _mirror_key(txt) if txt else ""])
        if b'"type":"user"' in line:
            try:
                o = json.loads(line)
            except ValueError:
                continue
            if o.get("type") != "user":
                continue
            body = o.get("message") if isinstance(o.get("message"), dict) else {}
            if pending and isinstance(body.get("content"), list):
                for block in body["content"]:
                    if isinstance(block, dict) and block.get("type") == "tool_result":
                        got = pending.pop(block.get("tool_use_id"), None)
                        if got:
                            sends += _delivered(got[1], block, got[0])
            orig = o.get("origin") if isinstance(o.get("origin"), dict) else {}
            kind = orig.get("kind")
            ent = o.get("entrypoint")
            is_meta = bool(o.get("isMeta"))
            ts = parse_iso(o.get("timestamp"))
            if ts > last_ts:
                last_ts = ts
            if kind == "peer":
                if ts:
                    events.append([o.get("uuid") or "", ts, "claude_peer"])
                    peers.append([ts, orig.get("name") or "",
                                  orig.get("fromSession") or orig.get("from") or "",
                                  orig.get("senderTaskId") or "", o.get("uuid") or ""])
                continue
            if is_meta or ent not in ("cli", "claude-desktop"):
                continue
            if kind == "human":
                msg = o.get("message") if isinstance(o.get("message"), dict) else {}
                cont = msg.get("content")
                if isinstance(cont, list):
                    text = "".join(x.get("text") or "" for x in cont
                                   if isinstance(x, dict) and x.get("type") in ("text", "input_text"))
                else:
                    text = cont if isinstance(cont, str) else ""
                norm = normalize_turn_text(text)
                h = _sha(norm)
                turns.append([ts, h, _turn_tag(norm, ent == "cli"), 1 if ent == "cli" else 0,
                              1 if o.get("queueSkipSlashCommands") else 0,
                              1 if h in offered else 0, o.get("uuid") or ""])
            elif kind == "task-notification":
                events.append([o.get("uuid") or "", ts, "claude_task_notification"])
    for _script, got in pending.values():  # no result recorded: keep
        sends += got
    first_ts = _first_ts(raw)
    return {"sid": _rx(_RX_SID, raw), "cwd": cwd, "ts": first_ts, "last_ts": max(last_ts, first_ts),
            "entry": _rx(_RX_ENTRY, raw), "reply": weight > 0, "weight": weight, "events": events, "turns": turns,
            "peers": peers, "sends": sends}


def _codex_user_text(payload):
    cont = payload.get("content")
    texts = []
    if isinstance(cont, list):
        for x in cont:
            if isinstance(x, dict) and x.get("type") in ("input_text", "text"):
                texts.append(x.get("text") or "")
    elif isinstance(cont, str):
        texts.append(cont)
    return "".join(texts).strip()


def scan_codex(path):
    raw = read_all(path)
    if not raw:
        return None
    weight = 0
    meta = {}
    turns = []  # [record key, time, channel]
    try:
        meta = json.loads(raw.split(b"\n", 1)[0]).get("payload") or {}
    except ValueError:
        meta = {}
    originator = meta.get("originator") or "unknown"
    src = meta.get("source")
    subagent = isinstance(src, dict) and "subagent" in src
    for line in raw.split(b"\n"):
        if b'"role":"assistant"' in line and b"response_item" in line:
            try:
                o = json.loads(line)
            except ValueError:
                continue
            p = o.get("payload") or {}
            if o.get("type") == "response_item" and p.get("type") == "message" and p.get("role") == "assistant":
                weight += 1
        if b'"role":"user"' in line and b"response_item" in line:
            try:
                o = json.loads(line)
            except ValueError:
                continue
            p = o.get("payload") or {}
            if o.get("type") == "response_item" and p.get("type") == "message" and p.get("role") == "user":
                txt = _codex_user_text(p)
                if txt and not txt.startswith(_INJECTED_PREFIX):
                    agent = subagent or txt.startswith(_HARNESS_PREFIX)
                    turns.append(["%s|%s" % (p.get("id") or o.get("timestamp"), _sha(txt)),
                                  parse_iso(o.get("timestamp")),
                                  "codex_agent" if agent else "codex:" + str(originator)])
    # session_meta: "id" is the thread; "session_id" is shared by a root and its subagents
    sub = src.get("subagent") if isinstance(src, dict) else src or ""
    spawn = (sub.get("thread_spawn") or {}) if isinstance(sub, dict) else {}
    parent = spawn.get("parent_thread_id") or ""
    if not parent and meta.get("session_id") != meta.get("id"):
        parent = meta.get("session_id") or ""
    return {"sid": meta.get("id") or "", "parent": parent, "cwd": _rx(_RX_CWD, raw), "ts": _first_ts(raw),
            "url": (meta.get("git") or {}).get("repository_url") or "",
            "sub": isinstance(src, dict),  # role: the subagent's type, or for a thread of its own what started it
            "role": spawn.get("agent_role") or (sub if isinstance(sub, str) else ""),
            "reply": weight > 0, "weight": weight, "turns": turns, "originator": originator}


def walk_transcripts(roots):
    """Yield (path, is_subagent) for every .jsonl / .jsonl.zst under roots."""
    for root in roots:
        if not os.path.isdir(root):
            continue
        for dp, _dn, fns in os.walk(root, followlinks=True):
            for fn in fns:
                if fn.endswith(".jsonl") or fn.endswith(".jsonl.zst"):
                    yield os.path.join(dp, fn), ("/subagents/" in os.path.join(dp, fn))


def scan_cached(paths, name, version, scan, files):
    """-> {path: scan(path)}, how many were read now. A transcript is read once per mtime and size;
    results stay in .cache/<name>-v<version>.json."""
    cache_path = os.path.join(os.path.dirname(paths["cache"]), "%s-v%d.json" % (name, version))
    folder = os.path.dirname(cache_path)
    if folder and os.path.isdir(folder) and not os.path.islink(folder):
        with contextlib.suppress(OSError):
            os.chmod(folder, 0o700)
    if os.path.isfile(cache_path) and not os.path.islink(cache_path) and not os.path.islink(folder):
        with contextlib.suppress(OSError):
            os.chmod(cache_path, 0o600)
    try:
        if os.path.islink(folder) or os.path.islink(cache_path):
            raise OSError
        with open(cache_path) as fh:
            cache = json.load(fh)
    except (OSError, ValueError):
        cache = {}
    stamp = {}
    for path in files:
        try:
            st = os.stat(path)
        except OSError:
            continue
        stamp[path] = [int(st.st_mtime), st.st_size]
    todo = [p for p in stamp if cache.get(p, [None])[0] != stamp[p]]

    def save():
        folder = os.path.dirname(cache_path) or "."
        os.makedirs(folder, mode=0o700, exist_ok=True)
        if os.path.islink(folder):
            return
        with contextlib.suppress(OSError):
            os.chmod(folder, 0o700)
        tmp = None
        try:
            fd, tmp = tempfile.mkstemp(prefix=os.path.basename(cache_path) + ".tmp.", dir=folder)
            with os.fdopen(fd, "w") as fh:
                json.dump(cache, fh, separators=(",", ":"))
            os.replace(tmp, cache_path)
            tmp = None
            with contextlib.suppress(OSError):
                os.chmod(cache_path, 0o600)
        finally:
            if tmp:
                with contextlib.suppress(OSError):
                    os.unlink(tmp)

    saved = time.time()
    with Pool(3) if sum(stamp[p][1] for p in todo) > 5e7 else contextlib.nullcontext() as pool:
        for path, got in zip(todo, pool.imap(scan, todo, chunksize=4) if pool else map(scan, todo)):
            cache[path] = [stamp[path], got]
            if time.time() - saved > 180:  # a pass over everything takes many minutes
                save()
                saved = time.time()
    if todo:
        save()
    return {p: cache[p][1] for p in stamp if cache[p][1] is not None}, len(todo)


def _scan(path, claude_root, home=None):
    return scan_claude(path, home) if path.startswith(claude_root) else scan_codex(path)


def transcript_cache(paths, files):
    out, read = scan_cached(paths, "transcripts", CACHE_VERSION,
                            functools.partial(_scan, claude_root=paths["claude_projects"], home=paths.get("home")),
                            [path for path, _sub in files])
    return out, len(files) - read, len(files)


def _merge_ins(acc, ins):
    for ch, days in (ins or {}).items():
        d = acc.setdefault(ch, defaultdict(int))
        for day, c in days.items():
            d[day] += c


def _by_month(ins):
    out = defaultdict(int)
    for day, c in ins.items():
        out[day[:7]] += c
    return out


def _count_once(acc, events, seen):
    """Add [record key, time, channel] events, skipping copies of a record already counted."""
    for key, ts, channel in events:
        if key:
            if key in seen:
                continue
            seen.add(key)
        _add_ins(acc, channel, day_of(ts))


# --------------------------------------------------------------------------
# sources
# --------------------------------------------------------------------------
def read_attempts(swarm, briefs, now):
    """telemetry.db's attempts that had ended by now, oldest first: a dict of columns each, with "base" (the job without
    its retries), "from" and "at" (start and end), "type" and "usable".

    The queue marks a build usable for its commits and a review for its verdict, by a type it guesses from words in
    the brief. A build it took for a review is judged here by its commits."""
    try:
        conn = sqlite3.connect("file:%s?mode=ro" % urllib.parse.quote(os.path.join(swarm, "telemetry.db"), safe="/"), uri=True)
        conn.row_factory = sqlite3.Row
        rows = [dict(r) for r in conn.execute(
            "select job,brief_id,lane,model_key,repo,brief_type,caller,session_ids,started,ended,dur_s,fail_cause,base_sha,"
            "head_sha,ok=1 as finished,coalesce(success,ok)=1 as usable from jobs order by started,id")]
        conn.close()
    except sqlite3.Error:
        return []
    changed, types, out = left_change(swarm), {}, []
    for r in rows:
        begun, ended = parse_iso(r["started"]), parse_iso(r["ended"])
        if not 0 < max(begun, ended) <= now:  # still running then
            continue
        base = _base_job(r["job"] or "")
        kind = types.setdefault(base, job_type(briefs, base, r["brief_id"], r["brief_type"] or ""))
        made = kind not in JUDGED and (r["job"], r["lane"], (r["ended"] or "")[11:16]) in changed
        r.update({"base": base, "from": begun, "at": ended or begun, "type": kind,
                  "usable": bool(r["usable"] or r["finished"] and made)})
        out.append(r)
    return out


def source_swarm_jobs(swarm, book, briefs, tries):
    """One node per base job id: retries and -cont fold in."""
    nodes, skips, jobs, landed = {}, defaultdict(int), defaultdict(list), {}
    for r in tries:
        jobs[r["base"]].append(r)
    if tries:
        conn = sqlite3.connect("file:%s?mode=ro" % urllib.parse.quote(os.path.join(swarm, "telemetry.db"), safe="/"), uri=True)
        if {"brief_id", "repo"} <= {r[1] for r in conn.execute("pragma table_info(lands)")}:
            landed = dict(conn.execute("select brief_id,repo from lands where repo is not null"))
        conn.close()
    commits = book.of_commits({s for r in tries for s in (r["base_sha"], r["head_sha"]) if s})
    branches = book.of_branches()
    for base, rows in jobs.items():
        if not any(r["finished"] or r["usable"] for r in rows):
            skips["queued or dropped, never finished ok"] += len(rows)
            continue

        def one(key):
            return next((r[key].strip() for r in rows if (r[key] or "").strip()), "")
        brief = rows[0]["brief_id"] or rows[0]["job"]
        folder = os.path.basename(one("repo").rstrip("/")).removesuffix(".git")
        made = {commits[s] for r in rows for s in (r["base_sha"], r["head_sha"]) if s in commits}
        nodes["swarm:" + base] = _job_node(
            "swarm:" + base, base, rows[0]["type"], folder,
            book.of_job(find_brief(briefs, base, brief), folder, made.pop() if len(made) == 1 else "",
                        branches.get(base) or branches.get(brief), landed=landed.get(brief)),
            # one rule for every page: a job belongs to the UTC day its first attempt started
            ts=min(r["from"] or r["at"] for r in rows), last_ts=max(r["at"] for r in rows),
            weight=len(rows), caller=one("caller"),
            sessions={s.strip() for r in rows for s in (r["session_ids"] or "").split(",") if s.strip()})
    return nodes, skips


def _job_node(nid, job, what, folder, repo, **more):
    """A queue job. what: its type; repo: its repository or a key saying there is none; folder: the name telemetry kept."""
    name, auto = folder if repo in (NONE, UNKNOWN) else repo, named(job)
    key, label = ("swarm-auto:" + auto, AUTO_LABEL[auto]) if auto in AUTO_LABEL else (
        "swarm:" + name, "queue jobs in " + name if name else "queue jobs, folder not recorded")
    return dict({"id": nid, "family": "swarm", "parent": None, "swarm_key": key, "swarm_label": label, "what": what,
                 "swarm_family": "swarm", "separate_runs": True, "weight": 1, "owner": "", "label": job,
                 "project": name or "(no repo)", "caller": "", "sessions": set(), "repo": repo, "folder": folder}, **more)


def source_queue_log(paths, counted, first, book, briefs, now):
    """Jobs older than telemetry: one per base id with an "ok" line in STATUS.tsv before the first telemetry
    row, dated by its last one, unless telemetry counts it already."""
    nodes, skips, last, begun = {}, defaultdict(int), {}, {}
    rows, branches = read_status(paths["swarm"]), book.of_branches()
    if not rows:
        return nodes, skips, ["STATUS.tsv missing or undated"]
    for at, lane, job, status, model in rows:
        ts = parse_iso(at)
        if status == "start" and ts:
            begun.setdefault(_base_job(job), ts)
        if status == "ok" and ts < (first or now):
            last[_base_job(job)] = (ts, lane, model)
    for job, (ts, lane, model) in last.items():
        if job in counted:
            skips["counted from telemetry"] += 1
            continue
        nodes["swarmlog:" + job] = _job_node("swarmlog:" + job, job, job_type(briefs, job), "",
                                             book.of_job(find_brief(briefs, job), "", branches.get(job)),
                                             ts=begun.get(job, ts), last_ts=ts, lane=lane, model=model)
    return nodes, skips, []


def _mirror_texts(summary):
    """The message texts a mirrored crss bus row may stand for."""
    s = (summary or "").strip()
    cands = [s]
    if s.endswith(" ... [truncated]"):
        cands.append(s[:-len(" ... [truncated]")].rstrip())
    if s.startswith("/"):
        _first, sep, rest = s.partition(": ")
        if sep and "\n" not in _first:
            cands.append(rest.strip())  # crss --file mirrors as "<path>: <message>"
    return [c for c in cands if c]


def load_mirror_index(rows):
    """Hash -> times of the bus messages that may mirror a crss send (message text only)."""
    idx = defaultdict(list)
    for _sender, _recipient, ts, summary in rows:
        for c in _mirror_texts(summary):
            idx[_sha(c)].append(ts)
    return idx


def bus_rows(paths, now):
    """[(sender, recipient, time, summary)] of every bus message up to now; [] without a database."""
    try:
        conn = sqlite3.connect("file:%s?mode=ro" % urllib.parse.quote(paths.get("bus_db") or "/dev/null", safe="/"), uri=True)
        rows = conn.execute("select sender,recipient,created_at,summary from coordination_messages").fetchall()
        conn.close()
    except sqlite3.Error:
        return []
    rows = [(a or "", b or "", parse_iso(at), text or "") for a, b, at, text in rows]
    return [r for r in rows if 0 < r[2] <= now]


_EMPTY_HASH = hashlib.sha256(b"").hexdigest()


def classify_turns(turns, mirror, ins_acc, match_acc, send_index=None):
    """Say who sent each human turn. Remote Control marks what arrives from the
    Claude app (queueSkipSlashCommands). Without it, a turn is an agent's if it
    matches a mirrored crss send or a fixed tag, or (terminal only) follows a crss
    send of the same text from another session; else it cannot be told."""
    send_index = send_index or {}
    for turn in turns:
        ts, h, tag, is_cli, remote, clicked, sid = turn
        day = day_of(ts)
        if not day:
            continue
        times = mirror.get(h) if mirror and h != _EMPTY_HASH else None
        sent = is_cli and any(-SEND_EARLY <= ts - t <= SEND_WINDOW and src != sid
                              for t, src in send_index.get(h, ()))
        if clicked and (remote or not is_cli):
            bucket, method = "you_clicked", "clicked"
        elif remote:
            bucket, method = "you_app" if is_cli else "you_desktop", "remote"
        elif times and any(abs(t - ts) <= MIRROR_WINDOW for t in times):
            bucket, method = "agent", "bus"
        elif sent:
            bucket, method = "agent", "send"
        elif tag:
            bucket, method = "agent", "tag:" + tag
        elif not is_cli:
            bucket, method = "you_desktop", "desktop"
        else:
            bucket, method = "unclassified", "unclassified"
        _add_ins(ins_acc, "claude_" + bucket, day)
        _add_ins(match_acc, "claude_" + method, day)


def _until(r, now):
    """A transcript as it stood at now: later turns, sends and messages are left out."""
    late = {k: [row for row in r[k] if row[at] <= now] for k, at in (("events", 1), ("turns", 0), ("peers", 0), ("sends", 0))}
    return dict(r, last_ts=min(r["last_ts"], now), **late)


def source_claude(paths, job_nodes, job_by_sid, mirror, now, keep=None):
    """Claude main + subagent transcripts. Fold into a swarm job when the
    sessionId is in jobs.session_ids or the cwd is under swarm/work/<job>."""
    nodes, skips = {}, defaultdict(int)
    files = list(walk_transcripts([paths["claude_projects"]]))
    scans, _hits, total = transcript_cache(paths, files)
    scans = {path: _until(r, now) for path, r in scans.items() if r["ts"] <= now}
    mains, sub_by = {}, {}
    ins_acc = {}
    peers = []
    folded = defaultdict(int)
    for path, is_sub in files:
        r = scans.get(path)
        if r is None:
            skips["unreadable or later"] += 1
            continue
        if is_sub:
            parent_sid = path.split("/subagents/")[0].rsplit("/", 1)[-1]
            # a subagent can sit as both .jsonl and .jsonl.zst: keep one, or its messages count twice
            skey = (parent_sid, os.path.basename(path).split(".")[0])
            prev = sub_by.get(skey)
            if prev and prev[1]["weight"] >= r["weight"]:
                skips["duplicate subagent (raw/zst)"] += 1
                continue
            sub_by[skey] = (path, r, parent_sid)
        else:
            sid = r["sid"] or os.path.basename(path).split(".")[0]
            prev = mains.get(sid)
            if prev and prev[1]["weight"] >= r["weight"]:
                skips["duplicate sessionId (raw/zst)"] += 1
                continue
            mains[sid] = (path, r)
    subs = list(sub_by.values())
    match_acc = {}
    all_turns = []
    send_index = defaultdict(list)  # message hash -> (send time, sending session)
    session_of = {}
    for path, r in scans.items():
        session_of[path] = sid = r.get("sid") or os.path.basename(path).split(".")[0]
        for ts, _name, h, length, _key in r.get("sends") or []:
            if h and length >= SEND_MIN_LEN:
                send_index[h].append((ts, sid))
    deliveries = defaultdict(list)  # message hash -> (turn time, receiving session)
    for path, r in mains.values():
        for t in r.get("turns") or []:
            if t[3] and not t[4]:
                deliveries[t[1]].append((t[0], session_of[path]))
    seen = set()  # record uuids: resumed and forked sessions copy earlier records
    ordered = [(r, sid) for sid, (_path, r) in sorted(mains.items(), key=lambda kv: (kv[1][1]["ts"], kv[0]))]
    ordered += [(r, r.get("sid") or parent_sid) for _path, r, parent_sid in sorted(subs, key=lambda x: (x[1]["ts"], x[0]))]
    for r, sid in ordered:
        _count_once(ins_acc, r.get("events") or [], seen)
        for turn in r.get("turns") or []:
            uid = turn[6]
            if uid and uid in seen:
                continue
            seen.add(uid)
            all_turns.append(turn[:6] + [sid])
        for *peer, uid in r["peers"]:
            if uid and ("peer", uid) in seen:
                continue
            seen.add(("peer", uid))
            peers.append(peer + [sid])  # [time, name, from session, task id, receiving session]
    classify_turns(all_turns, mirror, ins_acc, match_acc, send_index)
    if keep is not None:
        keep.update(turns=all_turns, send_index=send_index, claude_scans=scans)
    folded_sids = {}  # session folded into a swarm job -> that job node
    node_by_path = {}
    for sid, (path, r) in mains.items():
        if not r["reply"]:
            skips["no assistant reply"] += 1
            continue
        tgt, rule = _fold_target(r, job_nodes, job_by_sid)
        if tgt is not None:
            tgt["weight"] += r["weight"]
            tgt["sessions"].add(sid)
            tgt["last_ts"] = max(tgt.get("last_ts") or 0, r.get("last_ts") or 0)
            folded[rule] += 1
            folded_sids[sid] = tgt
            node_by_path[path] = tgt["id"]
            continue
        nid = "claude:" + sid
        nodes[nid] = {"id": nid, "family": "claude", "parent": None, "swarm_key": "claude:" + sid,
                      "swarm_label": _dated(_dir_label(r["cwd"]) or sid[:8], r["ts"]), "swarm_family": "claude",
                      "separate_runs": False, "ts": r["ts"], "last_ts": max(r.get("last_ts") or 0, r["ts"]),
                      "weight": max(1, r["weight"]), "owner": "", "label": _dir_label(r["cwd"]) or sid,
                      "project": _dir_label(r["cwd"]) or "(none)", "sessions": {sid}, "at": (r["cwd"], "")}
        node_by_path[path] = nid
    for path, r, parent_sid in subs:
        if not r["reply"]:
            skips["no assistant reply"] += 1
            continue
        nid = "claude-sub:%s:%s" % (parent_sid, os.path.basename(path).split(".")[0])
        job, main = folded_sids.get(parent_sid), nodes.get("claude:" + parent_sid)
        top = job or main
        swarm = ((top["swarm_key"], top["swarm_label"], top["swarm_family"], top["separate_runs"]) if top
                 else ("claude:" + parent_sid, _dated(_dir_label(r["cwd"]) or parent_sid[:8], r["ts"]),
                       "claude", False))
        nodes[nid] = {"id": nid, "family": "claude", "parent": top["id"] if top else None,
                      "swarm_key": swarm[0], "swarm_label": swarm[1], "swarm_family": swarm[2],
                      "separate_runs": swarm[3], "ts": r["ts"], "last_ts": max(r.get("last_ts") or 0, r["ts"]),
                      "weight": max(1, r["weight"]), "owner": "", "label": "subagent",
                      "project": _dir_label(r["cwd"]) or (top.get("project") if top else "") or "(none)",
                      "sessions": set(), "at": (r["cwd"], "")}
        node_by_path[path] = nid
    send_events = []
    for path, nid in node_by_path.items():
        r = scans.get(path)
        if not r:
            continue
        for ts, name, h, length, key in r.get("sends") or []:
            got = {s for t, s in deliveries.get(h, ())
                   if length >= SEND_MIN_LEN and -SEND_EARLY <= t - ts <= SEND_WINDOW and s != session_of[path]}
            send_events.append((nid, ts, name.lower(), h, key, sorted(got)))
    return nodes, skips, folded, total, ins_acc, peers, match_acc, send_events


def _fold_target(r, job_nodes, job_by_sid):
    for s in job_by_sid.get(r["sid"], []):
        return job_nodes[s], "sessionId in jobs.session_ids"
    m = re.search(r"/swarm/work/([^/]+)", r["cwd"])
    if m:
        base = m.group(1)
        for nid, n in job_nodes.items():
            if n["label"] == base or nid == "swarm:" + base:
                return n, "cwd under swarm/work/<job>"
    return None, ""


def _dir_label(cwd):
    return os.path.basename(cwd.rstrip("/")) if cwd else ""


def source_codex(paths, job_nodes, job_by_sid, folded, now, keep=None):
    """One node per thread; a subagent thread hangs under its parent thread."""
    nodes, skips, found = {}, defaultdict(int), {}
    files = list(walk_transcripts([paths["codex_sessions"], paths["codex_archived"]]))
    scans, _hits, _total = transcript_cache(paths, files)
    scans = {path: dict(r, turns=[t for t in r["turns"] if t[1] <= now]) for path, r in scans.items() if r["ts"] <= now}
    ins_acc = {}
    for path, _sub in files:
        r = scans.get(path)
        if r is None:
            skips["unreadable or later"] += 1
            continue
        sid = r["sid"] or os.path.basename(path).split(".")[0]
        prev = found.get(sid)
        if prev and prev["weight"] >= r["weight"]:
            skips["duplicate thread (raw/zst)"] += 1
            continue
        found[sid] = r
    seen = set()
    for sid, r in sorted(found.items(), key=lambda kv: (kv[1]["ts"], kv[0])):
        _count_once(ins_acc, r.get("turns") or [], seen)
    into = {}  # folded thread -> swarm job node id
    for sid, r in found.items():
        if not r["reply"]:
            skips["no assistant reply"] += 1
            continue
        tgt, rule = _fold_target(r, job_nodes, job_by_sid)
        if tgt is not None:
            tgt["weight"] += r["weight"]
            into[sid] = tgt["id"]
            folded[rule] += 1
    if keep is not None:
        keep.update(codex=found, codex_into=into, codex_scans=scans)
    for sid, r in found.items():
        if sid in into or not r["reply"]:
            continue
        root, seen = sid, {sid}
        while found[root].get("parent") in found and found[root]["parent"] not in seen:
            root = found[root]["parent"]
            seen.add(root)
        par = r.get("parent")
        parent = into.get(par) or ("codex:" + par if par in found else None)
        label = _dir_label(found[root]["cwd"]) or "codex"
        if root in into:
            job = job_nodes[into[root]]
            swarm = (job["swarm_key"], job["swarm_label"], job["swarm_family"], job["separate_runs"])
        else:
            swarm = ("codex:" + root, _dated(label, found[root]["ts"]), "codex", False)
        nodes["codex:" + sid] = {"id": "codex:" + sid, "family": "codex", "parent": parent,
                                 "swarm_key": swarm[0], "swarm_label": swarm[1],
                                 "swarm_family": swarm[2], "separate_runs": swarm[3],
                                 "ts": r["ts"], "weight": max(1, r["weight"]), "owner": "",
                                 "label": label, "project": label or "(none)", "sessions": {sid},
                                 "at": (r["cwd"], r["url"])}
    return nodes, skips, [], ins_acc


def _dated(label, ts):
    return "%s · %s" % (label, datetime.fromtimestamp(ts, timezone.utc).strftime("%b %d")) if ts else label


def source_crss(paths):
    """crss sessions relabel their Claude node (matched by sid); never a new node."""
    stats = {"live": 0, "matched": 0, "unmatched": 0, "with_owner": 0}
    rows = []
    try:
        if paths.get("crss_json"):
            with open(paths["crss_json"]) as fh:
                rows = json.load(fh)
        elif paths.get("detect_sessions") and shutil.which("crss"):
            rows = json.loads(subprocess.run(["crss", "ls", "--json"], capture_output=True).stdout or "[]")
    except (OSError, ValueError):
        return [], stats
    return rows, stats


def relabel_crss(rows, nodes, stats):
    for s in rows:
        stats["live"] += 1
        sid = s.get("sid") or ""
        if s.get("by"):
            stats["with_owner"] += 1
        n = nodes.get("claude:" + sid)
        if not n:
            stats["unmatched"] += 1
            continue
        stats["matched"] += 1
        if s.get("name"):
            old = n.get("label")
            if old and old.lower() != s["name"].lower():
                n.setdefault("aliases", [])
                if old not in n["aliases"]:
                    n["aliases"].append(old)
            n["label"] = s["name"]
            n["swarm_label"] = s["name"]
            n["named"] = True
        n["owner"] = s.get("by") or ""
    return stats


def source_bus(rows, find, sent):
    """Bus messages. A line only where exactly one session had the name of each end at that moment; mailboxes
    are addresses, not agents. sent: crss sends by text key, [time, drawn]; their copy on the bus is the same message.
    -> edges, stats, External messages per month, [(sender, recipient, time, is a copy, the send has its line)]."""
    edges, relayed, found, boxes, out = defaultdict(int), defaultdict(int), set(), set(), []
    for sender, recipient, ts, summary in rows:
        ends = [set() if bus_party(box) else find(box, ts) for box in (sender, recipient)]
        boxes.update((sender, recipient))
        found.update(box for box, who in zip((sender, recipient), ends) if len(who) == 1)
        copy = None
        for times in [sent.get(_mirror_key(c), []) for c in _mirror_texts(summary)]:
            copy = next((s for s in times if abs(s[0] - ts) <= MIRROR_WINDOW), None)
            if copy:
                times.remove(copy)
                break
        if not (copy and copy[1]) and len(ends[0]) == len(ends[1]) == 1 and ends[0] != ends[1]:
            edges[(*ends[0], *ends[1], day_start(ts))] += 1
        out.append((sender, recipient, ts, bool(copy), bool(copy and copy[1])))
        if bus_party(sender):
            relayed[month_of(ts)] += 1
    stats = {"rows": len(out), "copies": sum(r[3] for r in out), "mailboxes": len(boxes),
             "matched": len(found), "bus_only": len(boxes - found)}
    return edges, stats, relayed, out


# Names on the bus that a script or a timer signs with. A name that ends in a launch date is a session.
def bus_party(name):
    key = (name or "").strip().lower()
    return key if key in config.SETTINGS["parties"] else ""


def session_finder(nodes, now):
    """-> find(name, time=None): the Claude sessions of that name running then, or at any time. crss names come
    before folder names; a session crss still lists counts as running until now."""
    named, folder = defaultdict(list), defaultdict(list)
    for nid, n in nodes.items():
        if nid.startswith("claude:") and n["ts"]:
            span = (n["ts"] - SEND_SLACK, (now if n.get("named") else n.get("last_ts") or n["ts"]) + SEND_SLACK, nid)
            if n.get("named"):
                named[n["label"].lower()].append(span)
            for label in {(x or "").lower() for x in [n.get("label"), *n.get("aliases", ())]}:
                folder[label].append(span)

    def find(name, ts=None):
        name = _bare(name).lower()
        for index in (named, folder) if name else ():
            hits = {nid for lo, hi, nid in index.get(name, ()) if ts is None or lo <= ts <= hi}
            if hits:
                return hits
        return set()
    return find


def _bare(name):
    name = (name or "").strip()
    return name[3:] if name.startswith("ah_") else name


def link_swarm_parents(nodes):
    """rvN-<id> jobs hang under job <id>; other queue jobs hang under the session
    or job named in jobs.caller (a folder name is not a match). An unmatched
    caller becomes the label of a bucket. Children then join their root's swarm."""
    stats = {"swarm_nodes": 0, "review": 0, "review_linked": 0,
             "caller": 0, "caller_linked": 0, "caller_unmatched": 0, "linked": 0}
    swarm_ids = {nid: n for nid, n in nodes.items() if n["family"] == "swarm"}
    by_job = {}
    for nid, n in swarm_ids.items():
        by_job[(n.get("label") or "").lower()] = nid
        if nid.startswith("swarm:"):
            by_job[nid[len("swarm:"):].lower()] = nid
    callers = {lbl: nid for lbl, nid in by_job.items() if lbl}
    callers.update({_bare(n["label"]).lower(): nid for nid, n in nodes.items() if n.get("named")})
    for nid, n in swarm_ids.items():
        stats["swarm_nodes"] += 1
        m = _RX_RV.match(n.get("label") or "")
        if m:
            stats["review"] += 1
            cand = _base_job(m.group(1)).lower()
            pid = by_job.get(cand)
            if pid and pid != nid:
                n["parent"] = pid
                stats["review_linked"] += 1
                stats["linked"] += 1
            continue
        caller = _bare(n.get("caller"))
        if not caller:
            continue
        stats["caller"] += 1
        pid = callers.get(caller.lower())
        if pid and pid != nid:
            n["parent"] = pid
            stats["caller_linked"] += 1
            stats["linked"] += 1
        else:
            stats["caller_unmatched"] += 1
            n["swarm_key"] = "caller:" + caller.lower()
            n["swarm_label"] = caller
            n["swarm_family"] = "swarm"
            n["separate_runs"] = True
    adopt_root_swarms(nodes)
    return stats


def adopt_root_swarms(nodes):
    """A swarm is a root and all it started; a root with no real session is a bucket."""
    fields = ("swarm_key", "swarm_label", "swarm_family", "separate_runs")
    for nid, n in nodes.items():
        root = chain(nodes, nid)[-1]
        if root is not n:
            n.update({k: root[k] for k in fields})


def mask_places(nodes, repo):
    """Put the masked folder or repository an agent worked in before its names, so publish() masks those too: a
    study's or a job's name alone does not say where it belongs. Names find links, so this comes after them."""
    def named(where, name):
        return "%s-%s" % (where, name) if where and not is_neutral_name(name) else name

    place, swarms = {}, defaultdict(list)
    for nid, n in nodes.items():
        parts = _RX_NAME.findall("%s/%s" % (repo[nid], n["at"][0] if "at" in n else ""))
        place[nid] = next((p for p in reversed(parts) if is_neutral_name(p)), "")
        if not n["swarm_key"].startswith("swarm"):  # those are called after a repository or a kind of job
            swarms[n["swarm_key"]].append(nid)
    for key, ids in swarms.items():
        where = place[key] if key in nodes else place[ids[0]] if all(place[nid] for nid in ids) else ""
        label = named(where, nodes[ids[0]]["swarm_label"])
        for nid in ids:
            nodes[nid]["swarm_label"] = label
    for nid, n in nodes.items():
        if n["label"] != "subagent":
            n["label"] = named(place[nid], n["label"])
        if not n["project"].startswith("("):
            n["project"] = named(place[nid], n["project"])


def resolve_peer_edges(events, find, sid_index, agent_index):
    """Received direct messages: sender by task id, else by session id, else the one session of that name."""
    edges = defaultdict(int)
    stats = {"rows": 0, "matched": 0, "unmatched": 0, "self": 0, "task": 0}

    def agent(key):
        return agent_index.get((key or "").lower()) or agent_index.get((key or "").lower().removeprefix("agent-"))

    for ts, name, from_sid, task_id, to in events:
        stats["rows"] += 1
        a, b = agent(task_id), sid_index.get(to)
        stats["task"] += bool(a)
        sid = from_sid.removeprefix("local_").removeprefix("agent-")
        a = a or sid_index.get(sid) or agent(sid)
        for label in (from_sid, name, task_id) if not a else ():
            near = find(label, ts) - {b}
            if len(near) == 1:
                a = near.pop()
                break
        kind = "unmatched" if not a or not b else "self" if a == b else "matched"
        stats[kind] += 1
        if kind == "matched":
            edges[(a, b, day_start(ts))] += 1
    return edges, stats


def resolve_send_edges(send_events, find, sid_index):
    """Recipient: the one session the text was delivered to, else the one session of that name running
    then, else nobody. -> edges, stats, {text key: [[time, drawn], …]} for the copies on the bus,
    {(sender, day): sends without retries}."""
    edges, days = defaultdict(int), defaultdict(int)
    stats = {"rows": 0, "matched": 0, "unmatched": 0, "self": 0, "retry": 0, "by_text": 0}
    sent, last = defaultdict(list), {}
    for sender, ts, name, h, key, got in sorted(send_events, key=lambda e: e[1]):
        if h:
            prev = last.get((sender, name, h))
            last[(sender, name, h)] = ts
            if prev is not None and ts - prev <= RETRY_WINDOW:
                stats["retry"] += 1
                continue
        stats["rows"] += 1
        days[sender, day_of(ts)] += 1
        cands = {sid_index[s] for s in got if s in sid_index}
        if len(cands) == 1:
            stats["by_text"] += 1
        else:
            cands = find(name, ts)
        others = cands - {sender}
        drawn = len(others) == 1
        stats["matched" if drawn else "self" if cands == {sender} else "unmatched"] += 1
        if drawn:
            edges[(sender, others.pop(), day_start(ts))] += 1
        if key:
            sent[key].append([ts, drawn])
    return edges, stats, sent, days


# --------------------------------------------------------------------------
# layout: force-directed, x/y precomputed (stdlib only, deterministic)
# --------------------------------------------------------------------------
def _unit_hash(i, seed=0):
    x = math.sin((i + 1) * 12.9898 + seed * 78.233 + 0.137) * 43758.5453
    return x - math.floor(x)


def _free_ray_distance(placed, ux, uy, r, gap, t_min):
    """Smallest distance >= t_min along unit ray (ux,uy) that keeps a disk of
    radius r clear of every placed (x, y, radius) disk by gap."""
    intervals = []
    for px, py, pr in placed:
        R = r + pr + gap
        proj = px * ux + py * uy
        perp2 = px * px + py * py - proj * proj
        if perp2 >= R * R:
            continue
        half = math.sqrt(R * R - perp2)
        a, b = proj - half, proj + half
        if b <= t_min or b <= 0:
            continue
        if a < t_min:
            a = t_min
        if b > a:
            intervals.append((a, b))
    if not intervals:
        return t_min
    intervals.sort()
    t = t_min
    for a, b in intervals:
        if a > t + 1e-9:
            break
        if b >= t:
            t = b + 1e-6
    return t


def _pack_disks(radii, gap, min_radial=0.0, center_first=False):
    """Pack circles around the origin along deterministic golden-angle rays."""
    k = len(radii)
    if not k:
        return []
    order = sorted(range(k), key=lambda j: (-radii[j], j))
    pos = [(0.0, 0.0)] * k
    placed = []
    ga = math.pi * (3.0 - math.sqrt(5.0))
    for rank, j in enumerate(order):
        r = radii[j]
        if center_first and rank == 0:
            px = py = 0.0
        else:
            ang = rank * ga + 0.35 * (_unit_hash(j, 1) - 0.5)
            ux, uy = math.cos(ang), math.sin(ang)
            t_min = 0.0 if center_first else r + min_radial
            t = _free_ray_distance(placed, ux, uy, r, gap, t_min)
            px, py = ux * t, uy * t
        pos[j] = (px, py)
        placed.append((px, py, r))
    return pos


LAYOUT_LEAF = 0.8
LAYOUT_SPOKE_GAP = 1.25
LAYOUT_SIBLING_GAP = 0.45
LAYOUT_CLUSTER_GAP = 6.0


def _layout_tree(root, children):
    """Recursive radial tree: parent at centre, child subtrees packed around it."""
    def rec(u, stack):
        kids = [c for c in children.get(u, ()) if c not in stack]
        if not kids:
            return LAYOUT_LEAF, {u: (0.0, 0.0)}
        child_res = []
        for c in kids:
            cr, coff = rec(c, stack | {u})
            child_res.append((c, cr, coff))
        pos = _pack_disks([x[1] for x in child_res], LAYOUT_SIBLING_GAP, LAYOUT_SPOKE_GAP)
        offs = {u: (0.0, 0.0)}
        radius = LAYOUT_LEAF
        for (c, cr, coff), (px, py) in zip(child_res, pos):
            for nid, (ox, oy) in coff.items():
                offs[nid] = (px + ox, py + oy)
            radius = max(radius, math.hypot(px, py) + cr)
        return radius, offs
    return rec(root, set())


def force_layout(node_list, id_to_i, msg_pairs=None):
    """Deterministic stdlib layout built from real parent links:
    - each real parent tree is a radial cluster: parent at its centre, child
      subtrees packed around it (spokes), grandchildren sub-clusters around them;
    - "separate runs" swarms are packed as a blob of their own disconnected
      trees/dots, with no invented parent links;
    - unlinked single agents sit in a loose scatter around the packed clusters.
    Clusters are packed side by side, largest nearest the middle."""
    n = len(node_list)
    X = [0.0] * n
    Y = [0.0] * n
    if not n:
        return X, Y
    par = [-1] * n
    for i, nd in enumerate(node_list):
        p = nd.get("parent")
        if p is not None and p in id_to_i:
            pi = id_to_i[p]
            if pi != i:
                par[i] = pi
    children = defaultdict(list)
    for i, pi in enumerate(par):
        if pi >= 0:
            children[pi].append(i)
    root_of = [0] * n
    for i in range(n):
        cur, seen = i, {i}
        while par[cur] >= 0 and par[cur] not in seen:
            seen.add(cur)
            cur = par[cur]
        if par[cur] >= 0:
            par[cur] = -1
            children[cur] = [c for c in children[cur] if c != cur]
        root_of[i] = cur
    comp = defaultdict(list)
    for i in range(n):
        comp[root_of[i]].append(i)

    units = []          # {radius, offsets, sep_key or None}
    sep_groups = defaultdict(list)
    scatter = []
    for root, members in comp.items():
        if len(members) == 1:
            offs = {root: (0.0, 0.0)}
            radius = LAYOUT_LEAF
        else:
            radius, offs = _layout_tree(root, children)
        nd = node_list[root]
        if nd.get("separate_runs") and nd.get("swarm_key"):
            sep_groups[nd["swarm_key"]].append((radius, offs))
        elif len(members) == 1:
            scatter.append(root)
        else:
            units.append({"radius": radius, "offsets": offs})

    for _key, parts in sep_groups.items():
        if len(parts) == 1:
            radius, offs = parts[0]
            units.append({"radius": radius, "offsets": offs})
            continue
        pos = _pack_disks([p[0] for p in parts], LAYOUT_SIBLING_GAP, center_first=True)
        offs = {}
        radius = LAYOUT_LEAF
        for (pr, poffs), (px, py) in zip(parts, pos):
            for nid, (ox, oy) in poffs.items():
                offs[nid] = (px + ox, py + oy)
            radius = max(radius, math.hypot(px, py) + pr)
        units.append({"radius": radius, "offsets": offs})

    # Pack the clusters together, biggest first near the middle.
    centers = _pack_disks([u["radius"] for u in units], LAYOUT_CLUSTER_GAP, center_first=True)
    central = []
    for u, (cx, cy) in zip(units, centers):
        for nid, (ox, oy) in u["offsets"].items():
            X[nid] = cx + ox
            Y[nid] = cy + oy
            central.append(nid)
    cluster_disks = []
    if central:
        minx = min(X[i] for i in central)
        maxx = max(X[i] for i in central)
        miny = min(Y[i] for i in central)
        maxy = max(Y[i] for i in central)
        sx, sy = (minx + maxx) / 2.0, (miny + maxy) / 2.0
        for i in central:
            X[i] -= sx
            Y[i] -= sy
        for u, (cx, cy) in zip(units, centers):
            cluster_disks.append((cx - sx, cy - sy, u["radius"]))
        inner = max(math.hypot(X[i], Y[i]) for i in central) * 1.03 + LAYOUT_LEAF
    else:
        inner = 0.0

    # Unlinked agents: loose outer scatter, pushed clear of every cluster disk.
    ns = len(scatter)
    if ns:
        outer = math.sqrt(inner * inner + ns * 18.0)
        lo = inner * 0.82
        ga = math.pi * (3.0 - math.sqrt(5.0))
        for k, i in enumerate(scatter):
            frac = (k + 0.5) / ns
            r0 = math.sqrt(lo * lo + frac * (outer * outer - lo * lo))
            r0 += (_unit_hash(i, 7) - 0.5) * (outer - lo) * 0.14
            ang = k * ga + (_unit_hash(i, 5) - 0.5) * 0.9
            ux, uy = math.cos(ang), math.sin(ang)
            rr = _free_ray_distance(cluster_disks, ux, uy, 0.0, 1.0, max(0.0, r0)) if cluster_disks else max(0.0, r0)
            X[i] = ux * rr
            Y[i] = uy * rr
    # Wide field for the page's landscape canvas; keeps circles gently elliptical.
    return [round(v * 1.9, 2) for v in X], [round(v, 2) for v in Y]


# --------------------------------------------------------------------------
# finalize: swarms, weeks, indices, edges, contract
# --------------------------------------------------------------------------
def finalize(nodes, message_edges, as_of, sources, instructions):
    swarm_meta = {}
    for n in nodes.values():
        k = n["swarm_key"]
        m = swarm_meta.get(k)
        if m is None:
            m = swarm_meta[k] = {"label": n["swarm_label"], "family": n["swarm_family"],
                                 "size": 0, "separate_runs": n["separate_runs"]}
        m["size"] += 1
        m["separate_runs"] = m["separate_runs"] or n["separate_runs"]
    ordered = sorted(swarm_meta.items(), key=lambda kv: -kv[1]["size"])
    swarm_index = {k: i for i, (k, _v) in enumerate(ordered)}
    swarms = [dict(v, bucket=v["separate_runs"]) for _k, v in ordered]

    node_list = list(nodes.values())
    node_list.sort(key=lambda n: (FAMILIES.index(n["family"]), n["ts"], n["id"]))
    id_to_i = {n["id"]: i for i, n in enumerate(node_list)}

    msg_edges = [(id_to_i[a], id_to_i[b], cnt, 1, day) for edges in message_edges for (a, b, day), cnt in edges.items()
                 if a in id_to_i and b in id_to_i and a != b]

    X, Y = force_layout(node_list, id_to_i, [(e[0], e[1]) for e in msg_edges])

    labels, label_i = [], {}
    projects, project_i = [], {}

    def _idx(val, table, table_i):
        i = table_i.get(val)
        if i is None:
            i = table_i[val] = len(table)
            table.append(val)
        return i

    fam_i = {f: i for i, f in enumerate(FAMILIES)}
    out_nodes = []
    for i, n in enumerate(node_list):
        p = n.get("parent")
        pi = id_to_i.get(p, -1) if p else -1
        out_nodes.append([fam_i[n["family"]], pi, swarm_index[n["swarm_key"]], int(n["ts"]),
                          int(n["weight"]), X[i], Y[i],
                          _idx(n.get("label") or "", labels, label_i),
                          _idx(n.get("project") or "(none)", projects, project_i)])

    edges = []
    for i, n in enumerate(node_list):
        p = n.get("parent")
        if p and p in id_to_i:
            edges.append([i, id_to_i[p], 1, 0, int(n["ts"])])
    for ia, ib, cnt, kind, day in msg_edges:
        edges.append([ia, ib, cnt, kind, int(day)])

    # the named sessions running now; the sources do not say who woke them
    operator = [i for i, n in enumerate(node_list) if n.get("named")]
    for i in operator:
        edges.append([i, -1, 1, 2, 0])

    week_counts = defaultdict(int)
    for n in node_list:
        if n["ts"] > 0:
            week_counts[monday_of(n["ts"])] += 1
    weeks = _weeks(week_counts, as_of)
    return {"as_of": as_of, "families": FAMILIES, "sources": sources, "nodes": out_nodes,
            "edges": edges, "swarms": swarms, "operator": operator, "months": _month_summary(
                node_list, msg_edges, out_nodes), "instructions": instructions,
            "usage": _usage(node_list), "labels": labels, "projects": projects,
            "split": SPLIT_DATE, "weeks": weeks,
            "total": len(out_nodes)}, node_list


def _top10(counts):
    return [{"label": k, "count": v}
            for k, v in sorted(counts.items(), key=lambda kv: (-kv[1], kv[0].lower()))[:10]]


def top_trees(data):
    """Biggest parent-child trees by root ancestor -> (lead swarms, buckets), each
    [(label, family, size)]. A tree whose root has no real parent sits in a
    "separate runs" swarm and is counted in that bucket instead."""
    nodes, swarms = data["nodes"], data["swarms"]
    sizes = defaultdict(int)
    for i in range(len(nodes)):
        r, seen = i, {i}
        while nodes[r][1] >= 0 and nodes[r][1] not in seen:
            r = nodes[r][1]
            seen.add(r)
        sizes[r] += 1
    trees, catches = [], defaultdict(int)
    for r, size in sizes.items():
        sw, family = swarms[nodes[r][2]], data["families"][nodes[r][0]]
        if sw["separate_runs"]:
            catches[(sw["label"], sw["family"])] += size
        else:
            label = sw["label"] if family in ("claude", "codex") else data["labels"][nodes[r][7]]
            trees.append((label, family, size))
    order = lambda row: (-row[2], row[0])
    return sorted(trees, key=order), sorted(((k[0], k[1], v) for k, v in catches.items()), key=order)


def _usage(node_list):
    """How it was used: agents by project, lead session and family, per period."""
    by_id = {n["id"]: n for n in node_list}
    lead = {}
    for n in node_list:
        cur, seen = n, {n["id"]}
        while cur.get("parent") in by_id and cur["parent"] not in seen:
            cur = by_id[cur["parent"]]
            seen.add(cur["id"])
        bucket = bool(cur.get("separate_runs"))
        label = cur.get("swarm_label") or cur.get("label") or cur["id"]
        lead[n["id"]] = (cur["swarm_key"] if bucket else cur["id"], label, bucket)
    # the same two equal windows as the before/after table
    def within(first, last):
        lo, hi = parse_iso(first + "T00:00Z"), parse_iso(last + "T00:00Z") + 86400
        return lambda ts: lo <= ts < hi

    periods = [("all", "All", lambda ts: True)] + [
        (key, label, within(first, last))
        for key, (_k, label, first, last) in zip(("before", "from"), WINDOWS)]
    out = []
    for key, label, keep in periods:
        sel = [n for n in node_list if keep(n["ts"])]
        proj, leads, fams = defaultdict(int), defaultdict(int), defaultdict(int)
        lead_labels = {}
        buckets = defaultdict(int)
        for n in sel:
            proj[n.get("project") or "(none)"] += 1
            rid, rlabel, bucket = lead[n["id"]]
            if bucket:
                buckets[rlabel] += 1
            else:
                lead_labels[rid] = rlabel
                leads[rid] += 1
            fams[n["family"]] += 1
        top_lead = [{"label": lead_labels[rid], "count": cnt}
                    for rid, cnt in sorted(leads.items(), key=lambda kv: (-kv[1], lead_labels[kv[0]].lower()))[:10]]
        by_lead = []
        seen_lbl = {}
        for row in top_lead:
            lbl, k = row["label"], seen_lbl.get(row["label"], 0)
            seen_lbl[row["label"]] = k + 1
            by_lead.append({"label": lbl if k == 0 else "%s (%d)" % (lbl, k + 1), "count": row["count"]})
        out.append({"key": key, "label": label, "agents": len(sel),
                    "by_project": _top10(proj), "by_lead": by_lead,
                    "by_family": _top10(fams), "by_bucket": _top10(buckets)})
    return {"split": SPLIT_DATE, "periods": out}


def _month_summary(node_list, msg_edges, out_nodes):
    """Per month: agents, swarms, alone, parented, and messages with both ends known ("linked").
    flow.py adds the totals of each message channel."""
    agents = defaultdict(int)
    swarms = defaultdict(set)
    alone = defaultdict(int)
    parented = defaultdict(int)
    for n, row in zip(node_list, out_nodes):
        m = month_of(n["ts"])
        if not m:
            continue
        agents[m] += 1
        swarms[m].add(row[2])
        if row[1] >= 0:
            parented[m] += 1
        else:
            alone[m] += 1
    msgs = defaultdict(int)
    for _a, _b, cnt, _k, day in msg_edges:
        m = month_of(day)
        if m:
            msgs[m] += cnt
    months = sorted(set(agents) | set(msgs))
    out = []
    for m in months:
        a = agents[m]
        out.append({"month": m, "agents": a, "swarms": len(swarms[m]),
                    "alone": alone[m], "parented": parented[m], "linked": msgs[m]})
    return out


def _weeks(week_counts, as_of):
    if not week_counts:
        return []
    lo = min(week_counts)
    cur = monday_of(parse_iso(as_of))
    mondays = []
    d = datetime.strptime(lo, "%Y-%m-%d").replace(tzinfo=timezone.utc)
    end = datetime.strptime(max(week_counts), "%Y-%m-%d").replace(tzinfo=timezone.utc)
    while d <= end:
        mondays.append(d.date().isoformat())
        d += timedelta(days=7)
    # Complete = closed, and within recorded history.
    return [{"monday": m, "count": week_counts.get(m, 0), "complete": HISTORY_FROM <= m < cur,
             "so_far": m == cur} for m in mondays]


def _month_range(months):
    if not months:
        return []
    lo, hi = min(months), max(months)
    y, m = int(lo[:4]), int(lo[5:7])
    out = []
    while True:
        cur = "%04d-%02d" % (y, m)
        out.append(cur)
        if cur >= hi:
            break
        m += 1
        if m > 12:
            m = 1
            y += 1
    return out


CODEX_SOURCES = {"codex_exec": "started by a command", "Codex Desktop": "desktop app", "codex-tui": "terminal",
                 "codex_work_desktop": "work desktop app"}  # Codex's own names for where a session was started


def build_instructions(months, ins_counts, relayed, match_counts=None):
    ins_counts = {ch: _by_month(v) for ch, v in ins_counts.items()}
    match_counts = {ch: _by_month(v) for ch, v in (match_counts or {}).items()}
    all_months = set(months)
    for ch, mm in ins_counts.items():
        all_months.update(m for m, c in mm.items() if c)
    for ch, mm in match_counts.items():
        all_months.update(m for m, c in mm.items() if c)
    all_months.update(m for m, c in relayed.items() if c)
    cols = _month_range(sorted(all_months))
    labels = {
        "claude_you_app": "The operator, from the Claude app",
        "claude_you_desktop": "The operator, from the Claude desktop app",
        "claude_you_clicked": "The operator, by a suggested reply",
        "claude_agent": "Another agent or a script",
        "claude_unclassified": "Terminal, sender unknown",
        "claude_peer": "Another Claude agent, direct",
        "claude_task_notification": "Claude's own task notices",
    }
    rows = []
    for key, label in labels.items():
        mm = ins_counts.get(key, {})
        rows.append({"key": key, "label": label, "counts": [mm.get(c, 0) for c in cols]})
    codex_keys = sorted((k for k in ins_counts if k.startswith("codex:")),
                        key=lambda k: -sum(ins_counts[k].values()))
    for key in codex_keys:
        mm = ins_counts[key]
        rows.append({"key": key, "label": "Codex, " + CODEX_SOURCES.get(key[len("codex:"):], key[len("codex:"):]),
                     "counts": [mm.get(c, 0) for c in cols]})
    rows.append({"key": "codex_agent", "label": "Codex, subagents and its own notices",
                 "counts": [ins_counts.get("codex_agent", {}).get(c, 0) for c in cols]})
    rows.append({"key": "bus_external", "label": "External messages over the bus",
                 "relayed": True, "counts": [relayed.get(c, 0) for c in cols]})
    methods = (
        ("clicked", "Same text as an offered reply button · you, clicked"),
        ("remote", "Remote Control mark · you"),
        ("desktop", "Desktop app, no agent match · you"),
        ("bus", "Mirrored session send · agent"),
        ("send", "Follows a session send of the same text · agent"),
        ("tag:timers", "Fixed opening · timers and wakes"),
        ("tag:mailbox-watch", "Fixed opening · mailbox watcher"),
        ("tag:swarm-job", "Fixed opening · queue job notice"),
        ("tag:crss", "Fixed opening · session launcher"),
        ("tag:lead", "Fixed opening · signed or addressed by another session"),
        ("tag:brief", "Fixed opening · launch brief"),
        ("unclassified", "No mark, no match · cannot say"),
    )
    match_rows = []
    for mk, label in methods:
        mm = match_counts.get("claude_" + mk, {})
        match_rows.append({"key": mk, "label": label, "counts": [mm.get(c, 0) for c in cols]})
    limits = [
        "Claude app messages are identified by their mark at any date; turns without the mark are told apart by the other rules.",
        "Terminal text counts as an agent's when it follows another session's send of the same 40+ characters within 15 minutes or opens with a known tag. Unmatched text is listed as sender unknown.",
        "Messages between agents, and Claude's own task notices, never count as yours.",
        "A suggested reply has the same text as a button the agent had offered.",
        "A message copied into a resumed or forked session counts once.",
    ]
    if codex_keys or ins_counts.get("codex_agent"):
        limits.append("Codex names its source once per session. A session started by a command may be yours or a script's.")
    if match_counts.get("claude_bus"):
        limits.append("A matching bus message within 15 minutes also identifies agent input.")
    if relayed:
        limits.append("External messages are counted by sender.")
    return {"months": cols, "rows": rows, "limits": limits, "match": match_rows}


# --------------------------------------------------------------------------
# driver
# --------------------------------------------------------------------------
def default_paths():
    src = {k: config.expand(v) for k, v in config.SETTINGS["sources"].items()}
    return dict(home=os.path.expanduser("~"), claude_projects=src["claude_projects"],
                swarm=src["queue_dir"] or os.devnull, bus_db=src["bus_db"],
                codex_sessions=src["codex_sessions"], codex_archived="", crss_json=None, detect_sessions=src.get("session_list") == "crss",
                cache=os.path.abspath(".cache/transcripts.json"))


def set_dates(nodes, rows, counts, now):
    global HISTORY_FROM, WINDOWS, SPLIT_DATE
    dates = [day_of(n[k]) for n in nodes.values() for k in ("ts", "last_ts") if 0 < (n.get(k) or 0) <= now]
    dates.extend(day_of(row[2]) for row in rows)
    dates.extend(d for days in counts.values() for d in days if d)
    HISTORY_FROM = min(dates, default=day_of(now))
    last_day = max(dates, default=day_of(now))
    WINDOWS = config.periods(HISTORY_FROM, last_day)
    SPLIT_DATE = WINDOWS[1][2]
    return last_day


def extract(paths, keep=None, as_of=None):
    """keep: a dict that receives the unmerged records flow.py groups again. as_of: nothing later counts."""
    as_of = as_of or now_iso()
    now = parse_iso(as_of)
    missing, nodes, sources = [], {}, []
    book, briefs = Repos(paths.get("home")), scan_briefs(paths["swarm"])

    tries = read_attempts(paths["swarm"], briefs, now)
    if not tries:
        missing.append("telemetry.db missing or empty")
    first = min((r["from"] for r in tries if r["from"]), default=0)
    jn, jskip = source_swarm_jobs(paths["swarm"], book, briefs, tries)
    nodes.update(jn)
    job_by_sid = defaultdict(list)
    for nid, n in jn.items():
        for s in n["sessions"]:
            job_by_sid[s].append(nid)
    sources.append({"key": "swarm", "label": "Queue jobs", "counted": len(jn), "skipped": sum(jskip.values()),
                    "note": "one node per job that finished ok at least once; retries and -cont fold in; %s" % _skip_note(jskip)})

    ln, lskip, lmiss = source_queue_log(paths, {n["label"] for n in jn.values()}, first, book, briefs, now)
    missing += lmiss
    nodes.update(ln)
    sources.append({"key": "swarm-log", "label": "Queue jobs before telemetry", "counted": len(ln), "skipped": sum(lskip.values()),
                    "note": "one per job with an ok line in STATUS.tsv before the first telemetry row (%s); days counted back from "
                            "the first dated line; %s" % (day_of(first) or "none", _skip_note(lskip))})

    rows = bus_rows(paths, now)
    if not rows:
        missing.append("bus state.sqlite missing or empty")
    mirror = load_mirror_index(rows)
    cn, cskip, cfold, ctotal, cins, cpeers, cmatch, csends = source_claude(paths, jn, job_by_sid, mirror, now, keep)
    nodes.update(cn)
    sources.append({"key": "claude", "label": "Claude transcripts", "counted": len(cn), "skipped": sum(cskip.values()),
                    "note": "node per transcript with a reply; %d undated; %s" % (
                        sum(1 for n in cn.values() if n["ts"] == 0), _skip_note(cskip))})

    xn, xskip, xmiss, xins = source_codex(paths, jn, job_by_sid, cfold, now, keep)
    missing += xmiss
    nodes.update(xn)
    sources.append({"key": "codex", "label": "Codex runs", "counted": len(xn), "skipped": sum(xskip.values()),
                    "note": "one node per thread with a reply (subagents included); %d undated; %s" % (
                        sum(1 for n in xn.values() if n["ts"] == 0), _skip_note(xskip))})

    crss_rows, crss_stats = source_crss(paths)
    relabel_crss(crss_rows, nodes, crss_stats)
    find = session_finder(nodes, now)
    link_stats = link_swarm_parents(nodes)

    sid_index, agent_index = {}, {}
    for nid, n in nodes.items():
        for s in n.get("sessions") or ():
            sid_index[s] = nid
        if nid.startswith("claude-sub:"):
            base = nid.rsplit(":", 1)[-1].lower()
            agent_index[base] = agent_index[base.removeprefix("agent-")] = nid
    peer_edges, peer_stats = resolve_peer_edges(cpeers, find, sid_index, agent_index)
    send_edges, send_stats, sent, send_days = resolve_send_edges(csends, find, sid_index)
    bus_edges, bus_stats, relayed, bus = source_bus(rows, find, sent)
    sources.append({"key": "bus", "label": "Bus mailboxes", "counted": 0, "skipped": bus_stats["bus_only"],
                    "note": "messages are lines, not agents: %d mailboxes, %d matched a session running then, %d left out"
                            % (bus_stats["mailboxes"], bus_stats["matched"], bus_stats["bus_only"])})

    ins_counts = {}
    _merge_ins(ins_counts, cins)
    _merge_ins(ins_counts, xins)
    node_months = [month_of(n["ts"]) for n in nodes.values() if n["ts"]]
    last_day = set_dates(nodes, rows, ins_counts, now)
    instructions = build_instructions(node_months, ins_counts, relayed, cmatch)
    repo = book.of_agents(nodes)
    mask_places(nodes, repo)
    if keep is not None:
        keep.update(last_day=last_day, nodes=nodes, sid_index=sid_index, find=find, repos=book, repo=repo, mirror=mirror, bus=bus,
                    send_days=send_days, send_edges=send_edges, peers=cpeers, peer_edges=peer_edges,
                    instructions=ins_counts, attempts=tries, briefs=briefs)

    data, node_list = finalize(nodes, (bus_edges, peer_edges, send_edges), as_of, sources, instructions)
    meta = {"job_skips": dict(jskip), "log_skips": dict(lskip), "claude_skips": dict(cskip),
            "codex_skips": dict(xskip), "folds": dict(cfold), "crss": crss_stats,
            "bus": bus_stats, "claude_files": ctotal, "missing": missing,
            "linked": link_stats, "peers": peer_stats, "sends": send_stats,
            "undated": sum(1 for n in node_list if n["ts"] == 0),
            "ins_rows": instructions["rows"]}
    return data, meta


def _skip_note(skips):
    return "; ".join("%s=%d" % (k, v) for k, v in sorted(skips.items())) or "none"


def publish(path, text, map_path):
    """Write a data file: addresses cut, private project names masked."""
    with open(path, "w") as fh:
        fh.write(neutralize(_RX_HEX.sub("0x..", text), map_path))


def shown(data):
    """What index.html reads of it. The agents, their links and every other name stay out of the file."""
    nodes, swarms, top = data["nodes"], data["swarms"], {}
    for key, _label, first, last in [("all", "All", "", "9999")] + list(WINDOWS):
        sizes = defaultdict(int)
        for n in nodes:
            if first <= day_of(n[3]) <= last:
                sizes[n[2]] += 1
        rows = sorted(((swarms[i]["label"], size, swarms[i]["bucket"]) for i, size in sizes.items()), key=lambda r: (-r[1], r[0].lower()))
        batches = [r[:2] for r in rows if r[2]]
        top[key] = {"swarms": [r[:2] for r in rows if not r[2]][:12], "batches": len(batches),
                    "batched": sum(r[1] for r in batches), "largest": batches[:3]}
    return dict({k: data[k] for k in ("as_of", "split", "weeks", "months", "instructions", "compare") if k in data},
                first=min((day_of(n[3]) for n in nodes if n[3] > 0), default=""), top=top)


def write_outputs(data, meta, outdir, map_path=None):
    os.makedirs(outdir, exist_ok=True)
    map_path = map_path or neutral_map_path()
    publish(os.path.join(outdir, "data.js"), "window.FLEET = " + json.dumps(shown(data), separators=(",", ":")) + ";\n", map_path)
    publish(os.path.join(outdir, "COUNTS.md"), render_counts(data, meta), map_path)


def _table(L, head, rows):
    L += ["| " + " | ".join(head) + " |", "|---|" + "---:|" * (len(head) - 1)]
    L += ["| " + " | ".join(str(x) for x in row) + " |" for row in rows]
    L.append("")


def render_counts(data, meta):
    L = ["# Fleet counts", "", "As of %s. Total %d nodes (a floor)." % (data["as_of"], data["total"]), ""]
    lk = meta["linked"]
    share = (100.0 * lk["linked"] / lk["swarm_nodes"]) if lk["swarm_nodes"] else 0.0
    cmp_ = data.get("compare")
    if cmp_:
        def cell(c, unit):
            if not c:
                return "no record"
            if "percent" in c:
                return "%s%% of %s %s" % (c["percent"], format(c.get("n", c.get("hours")), ","), unit)
            return "%s a day (%s in all)" % (format(c["per_day"], ",.6g"), format(c["n"], ","))
        L += ["## Comparison", ""] + ["- " + t for t in cmp_["takeaways"]] + [""]
        _table(L, ["typical day (median)"] + ["%s, %s days" % (w["label"], w["days"]) for w in cmp_["windows"]],
               [[r["label"]] + [cell(r[w["key"]], r.get("unit")) for w in cmp_["windows"]] for r in cmp_["rows"]])
    L += ["## Parent links", ""]
    L.append("- Linked share of queue jobs: %.1f%% (%d of %d): review jobs %d of %d, caller-linked %d of %d; unmatched callers %d"
             % (share, lk["linked"], lk["swarm_nodes"], lk["review_linked"], lk["review"],
                lk["caller_linked"], lk["caller"], lk["caller_unmatched"]))
    p, sd, b, c = meta["peers"], meta["sends"], meta["bus"], meta["crss"]
    L.append("- Claude direct messages: %d received, %d with both ends known (%d by sender task id), %d not, %d to itself"
             % (p["rows"], p["matched"], p["task"], p["unmatched"], p["self"]))
    L.append("- crss sends in Claude transcripts: %d, %d with both ends known (%d by delivered text), %d not, %d to itself; "
             "%d retries left out" % (sd["rows"], sd["matched"], sd["by_text"], sd["unmatched"], sd["self"], sd["retry"]))
    L.append("- Bus messages: %d, %d of them copies of a crss send" % (b["rows"], b["copies"]))
    L += ["", "## Per source (counted / skipped)", ""]
    for s in data["sources"]:
        L.append("- **%s**: %d counted, %d skipped — %s" % (s["label"], s["counted"], s["skipped"], s["note"]))
    L += ["", "## Folds (dedupe)", ""]
    for rule in ("sessionId in jobs.session_ids", "cwd under swarm/work/<job>"):
        L.append("- %s: %d" % (rule, meta["folds"].get(rule, 0)))
    L.append("- Claude same sessionId / raw+zst: %d" % meta["claude_skips"].get("duplicate sessionId (raw/zst)", 0))
    L.append("- Codex same thread raw+zst: %d" % meta["codex_skips"].get("duplicate thread (raw/zst)", 0))
    L.append("- crss sessions: %d live, %d matched a Claude node (relabelled, no new node), %d unmatched"
             % (c["live"], c["matched"], c["unmatched"]))
    L += ["", "## Per-week totals (Mon-Sun, UTC)", ""]
    weeks = data["weeks"]
    tail = weeks[-16:] if len(weeks) > 16 else weeks
    head = weeks[:len(weeks) - len(tail)]
    if head:
        L.append("- before %s: %d nodes over %d sparse weeks" % (tail[0]["monday"], sum(w["count"] for w in head), len(head)))
    for w in tail:
        L.append("- %s: %d%s" % (w["monday"], w["count"], "" if w["complete"] else " (incomplete)"))
    L.append("- undated nodes: %d" % meta["undated"])
    L += ["", "## Per-month totals", ""]
    keys = ("month", "agents", "swarms", "alone", "parented", "bus", "crss", "direct", "messages", "linked")
    _table(L, ["month", "agents", "swarms", "alone", "started by another agent", "bus messages", "crss sends",
               "direct messages", "messages, copies once", "messages with both ends known"],
           [[r.get(k, "") for k in keys] for r in data["months"]])
    L += ["## Where instructions came from (turns per month)", ""]
    ins = data["instructions"]
    _table(L, ["channel"] + ins["months"], [[row["label"]] + row["counts"] for row in ins["rows"]])
    L += ["Claude human-turn matching (both entrypoints):", ""]
    _table(L, ["match"] + ins["months"], [[row["label"]] + row["counts"] for row in ins["match"]])
    L += ["- %s" % lim for lim in ins["limits"]]
    L += ["", "## How it was used (top 10 per period)", ""]
    for period in (data.get("usage") or {}).get("periods") or []:
        L += ["**%s** (%d agents)" % (period["label"], period["agents"]), ""]
        for dim, title in (("by_project", "Project"), ("by_lead", "Lead session"), ("by_bucket", "Bucket, no real parent"),
                           ("by_family", "Family")):
            items = ", ".join("%s %d" % (x["label"], x["count"]) for x in period[dim])
            L.append("- %s: %s" % (title, items or "none"))
        L.append("")
    L += ["## Top 10 lead swarms", ""]
    trees, catches = top_trees(data)
    for i, (label, family, size) in enumerate(trees[:10]):
        L.append("%d. %s (%s) — %d" % (i + 1, label, family, size))
    if catches:
        L += ["", "Buckets (runs with no real parent): %s — %d agents in %d buckets."
              % (", ".join("%s %d" % (k[0], k[2]) for k in catches[:3]), sum(k[2] for k in catches), len(catches))]
    L += ["", "## Missing / caveats", ""]
    L.append("- %d Claude files scanned; weights are assistant turns (top-level assistant records)." % meta["claude_files"])
    L.append("- weeks before %s and the running week are marked incomplete." % HISTORY_FROM)
    L += ["- missing: %s" % m for m in meta["missing"]]
    return "\n".join(L) + "\n"
