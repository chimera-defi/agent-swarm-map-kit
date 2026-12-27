"""Shell commands inside the JavaScript that Claude's REPL tool runs.

Some sessions have one tool, REPL, so a "crss send" is typed inside a template
literal, a string or tools.Bash({command: ...}). commands() returns those as plain shell text, for
the parser extract.py already uses on Bash calls. Constants the script sets are filled in; anything
it computes stays the unknown shell variable $JS_VALUE and is never guessed.

Claude Code also logs the calls a script made, each as a record of its own (isVirtual). logged() names those
scripts: their text is not parsed as well, or each call would count twice.
"""
import itertools
import json
import re
import shlex

UNKNOWN = "$JS_VALUE"
_SKIP = re.compile(r"(?:\s+|//[^\n]*|/\*.*?\*/)+", re.S)
_ID = re.compile(r"[A-Za-z_$][\w$]*")
_STR = re.compile(r"'((?:[^'\\]|\\.)*)'|\"((?:[^\"\\]|\\.)*)\"", re.S)
_TPL = re.compile(r"(?:[^`\\$]+|\\.|\$(?!\{))*", re.S)
_REGEX = re.compile(r"/(?:[^/\\\[\n]|\\.|\[(?:[^\]\\\n]|\\.)*\])+/[a-z]*")
_ESC = re.compile(r"\\(?:u\{([0-9a-fA-F]+)\}|u([0-9a-fA-F]{4})|x([0-9a-fA-F]{2})|(.))", re.S)
_PLAIN = {"n": "\n", "t": "\t", "r": "\r", "0": "\0", "b": "\b", "f": "\f", "v": "\v", "\n": ""}
_WORDS = {"return", "typeof", "case", "in", "of", "void", "throw", "else", "do", "await", "yield"}
# const sh = (c) => ... $(c ...): a helper that runs its first argument
_HELPER = re.compile(r"\b([A-Za-z_]\w*)\s*=\s*(?:async\s*)?\(?\s*([A-Za-z_]\w*)[^()]*\)?\s*=>[^;]{0,200}?\$\(\s*\2\b")


def logged(raw):
    """Ids of the scripts in a transcript whose calls stand beside them, just before or after the script's own
    record. The scripts of one message share them."""
    rows, seen = [], set()  # (message id, script id); a logged call is ("", "")
    for line in raw.split(b"\n") if b'"isVirtual":true' in raw else ():
        if b'"tool_use"' not in line or b'"isVirtual":true' not in line and b'"name":"REPL"' not in line:
            continue
        try:
            o = json.loads(line)
        except ValueError:
            continue
        msg = o.get("message") if o.get("type") == "assistant" else None
        for b in (msg.get("content") if isinstance(msg, dict) and isinstance(msg.get("content"), list) else ()):
            if not isinstance(b, dict) or b.get("type") != "tool_use":
                continue
            if b.get("name") == "REPL":  # one marked isVirtual only repeats an error
                if not o.get("isVirtual") and b.get("id") not in seen:
                    seen.add(b.get("id"))
                    rows.append((msg.get("id") or b.get("id"), b.get("id")))
            elif o.get("isVirtual"):
                rows.append(("", ""))
    groups = [(key, [sid for _key, sid in group]) for key, group in itertools.groupby(rows, key=lambda r: r[0])]
    near = [any(not key for key, _ids in groups[max(0, i - 1):i + 2]) for i in range(len(groups))]
    return {sid for (key, ids), beside in zip(groups, near) if key and beside for sid in ids}


def _cooked(raw):
    def one(m):
        code = m.group(1) or m.group(2) or m.group(3)
        if code:
            return chr(int(code, 16)) if int(code, 16) < 0x110000 else ""
        return _PLAIN.get(m.group(4), m.group(4))
    return _ESC.sub(one, raw)


def _lex(code, i=0, nested=False):
    """-> (tokens, end). A token is (kind, value, starts a line); kinds: id, str, tpl, re, p."""
    toks, depth, n = [], 0, len(code)
    while i < n:
        m = _SKIP.match(code, i)
        line = bool(m and "\n" in m.group())
        i = m.end() if m else i
        if i >= n:
            break
        c = code[i]
        m = _ID.match(code, i)
        if m:
            kind, val, i = "id", m.group(), m.end()
        elif c in "'\"":
            m = _STR.match(code, i)
            kind, val, i = "str", _cooked((m.group(1) or m.group(2) or "") if m else ""), m.end() if m else i + 1
        elif c == "`":
            kind, val, i = "tpl", [], i + 1
            while i < n:
                m = _TPL.match(code, i)
                val.append(m.group())
                i = m.end()
                if not code.startswith("${", i):
                    break
                inner, i = _lex(code, i + 2, True)
                val.append(inner)
            i += 1
        else:
            before = toks[-1] if toks else ("p", ";")
            m = c == "/" and (before[1] in _WORDS if before[0] == "id" else
                              before[0] == "p" and before[1] not in ")]}") and _REGEX.match(code, i)
            if m:
                kind, val, i = "re", "", m.end()
            else:
                if nested and c == "{":
                    depth += 1
                elif nested and c == "}":
                    if not depth:
                        return toks, i + 1
                    depth -= 1
                kind, val, i = "p", c, i + 1
        toks.append((kind, val, line))
    return toks, i


def _is(toks, i, *want):
    return [t[1] for t in toks[i:i + len(want)] if t[0] in ("id", "p")] == list(want)


def _skip_item(toks, i):
    """Index of the comma or closing bracket that ends the item at token i."""
    depth = 0
    while i < len(toks):
        if toks[i][0] == "p":
            if toks[i][1] in "([{":
                depth += 1
            elif toks[i][1] in ")]}":
                if not depth:
                    break
                depth -= 1
            elif toks[i][1] == "," and not depth:
                break
        i += 1
    return i


def _items(toks, i, env):
    """Values of the list or object that opens at token i -> (list or dict, next index)."""
    keyed, out, i = toks[i][1] == "{", [], i + 1
    while i < len(toks) and not (toks[i][0] == "p" and toks[i][1] in "]}"):
        key = toks[i][1] if keyed and toks[i][0] in ("id", "str") else None
        if key is not None and _is(toks, i + 1, ":"):
            i += 2
        out.append((key, _const(toks, i, env)[0]))
        i = _skip_item(toks, i)
        if _is(toks, i, ","):
            i += 1
    return (dict(out) if keyed else [v for _k, v in out]), i + 1


def _const(toks, i, env):
    """The constant written at token i -> (text, list, dict or None when unknown, next index)."""
    out = None
    while i < len(toks):
        kind, val = toks[i][:2]
        if kind == "tpl":
            parts = [_cooked(p) if isinstance(p, str) else _const(p, 0, env)[0] for p in val]
            piece, i = "".join(parts) if all(isinstance(p, str) for p in parts) else None, i + 1
        elif kind == "p" and val in "[{":
            piece, i = _items(toks, i, env)
        elif _is(toks, i, "Object", ".", "entries", "("):
            piece, i = _const(toks, i + 4, env)
            piece, i = [list(kv) for kv in piece.items()] if isinstance(piece, dict) else None, i + 1
        else:
            piece, i = val if kind == "str" else env.get(val) if kind == "id" else None, i + 1
        if piece is None or out is not None and not (isinstance(out, str) and isinstance(piece, str)):
            return None, i
        out = piece if out is None else out + piece
        if not _is(toks, i, "+"):
            break
        i += 1
    # .trim(), [0], ?: and the like change the value, so only a clean end counts
    if i < len(toks) and not toks[i][2] and not (toks[i][0] == "p" and toks[i][1] in ",;)]}"):
        return None, i
    return out, i


def _shell(parts, env):
    """$`...`: only the escapes before a backtick or a dollar brace go; values are quoted as $ quotes them."""
    out = []
    for p in parts:
        if isinstance(p, str):
            out.append(re.sub(r"\\(`|\$\{)", r"\1", p))
            continue
        raw = _is(p, 0, "{", "raw", ":")
        val, end = _const(p, 3 if raw else 0, env)
        items = val if isinstance(val, list) else [val]
        if end < len(p) - raw or not all(isinstance(v, str) for v in items):
            out.append(UNKNOWN)
        else:
            out.append(" ".join(v if raw else shlex.quote(v) for v in items))
    return "".join(out)


def _uses(toks):
    """Names a token list mentions, nested templates included."""
    out = set()
    for kind, val, _line in toks:
        if kind == "id":
            out.add(val)
        elif kind == "tpl":
            for p in val:
                out |= set() if isinstance(p, str) else _uses(p)
    return out


def commands(code, env, wrote=None):
    """Shell commands a script runs, in order. env keeps constants between the calls of one
    transcript, as the REPL does; wrote(path, text) is told of every file the script writes."""
    out = []
    helpers = env.setdefault("", {"$"})  # "" is no JavaScript name
    helpers.update(m.group(1) for m in _HELPER.finditer(code))
    loops = []  # [names, the values they take one after another]

    def bindings(toks):
        """One env per pass of the loop these tokens depend on."""
        used = _uses(toks)
        for names, rows in reversed(loops):
            if used & set(names):
                return [dict(env, **{k: v for k, v in zip(names, row) if v is not None}) for row in rows]
        return [env]

    def names_before(toks, i):
        """Parameter or loop names that end before token i: n, (n, t) or [n, t]."""
        if i >= 1 and toks[i - 1][0] == "id":
            return i - 1, [toks[i - 1][1]]
        j = i - 1
        while j > 0 and not (toks[j][0] == "p" and toks[j][1] in "([{"):
            j -= 1
        return j, [t[1] for t in toks[max(j, 0):i] if t[0] == "id"]

    def walk(toks):
        for i, (kind, val, _line) in enumerate(toks):
            if kind == "tpl":
                for p in val:
                    if not isinstance(p, str):
                        walk(p)
            if _is(toks, i, "=", ">"):  # parameters hide an outer constant of the same name
                for name in names_before(toks, i)[1]:
                    env.pop(name, None)
            if kind != "id":
                continue
            if val == "of":
                names = names_before(toks, i)[1]
                rows = _const(toks, i + 1, env)[0]
                for name in names:
                    env.pop(name, None)
                if isinstance(rows, list) and rows:
                    loops.append((names, [r if isinstance(r, list) else [r] for r in rows]))
            elif _is(toks, i + 1, "=") and not _is(toks, i + 2, "=") and not _is(toks, i + 2, ">") \
                    and not (i and toks[i - 1][0] == "p" and toks[i - 1][1] in ".=!<>"):
                value = _const(toks, i + 2, env)[0]
                env.pop(val, None)
                if value is not None:
                    env[val] = value
            elif val in helpers and i + 1 < len(toks) and toks[i + 1][0] == "tpl" and val == "$":
                for one in bindings(toks[i + 1:i + 2]):
                    out.append(_shell(toks[i + 1][1], one))
            elif (val in helpers and _is(toks, i + 1, "(") and i + 2 < len(toks)
                  or val == "command" and _is(toks, i + 1, ":") and i + 2 < len(toks)):
                arg = toks[i + 2:_skip_item(toks, i + 2)]
                for one in bindings(arg):
                    text = _loose(arg, one)
                    if text:
                        out.append(text)
            elif val == "write" and wrote and _is(toks, i + 1, "(") and not _is(toks, i - 1, "."):
                stop = _skip_item(toks, i + 2)
                for one in bindings(toks[i + 2:_skip_item(toks, stop + 1)]):
                    path, text = _const(toks, i + 2, one)[0], _const(toks, stop + 1, one)[0]
                    if isinstance(path, str) and isinstance(text, str):
                        wrote(path, text)

    walk(_lex(code)[0])
    return out


def _loose(toks, env):
    """A command given as a string: unknown parts stay unknown, the rest is kept."""
    out, i = [], 0
    while i < len(toks):
        kind, val = toks[i][:2]
        if kind == "tpl":
            for p in val:
                known = _cooked(p) if isinstance(p, str) else _const(p, 0, env)[0]
                out.append(known if isinstance(known, str) else UNKNOWN)
        else:
            known = val if kind == "str" else env.get(val) if kind == "id" else None
            out.append(known if isinstance(known, str) else UNKNOWN)
        i = next((j + 1 for j in range(i + 1, len(toks)) if toks[j][:2] == ("p", "+")), len(toks))
    return "".join(out)
