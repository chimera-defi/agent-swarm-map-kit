#!/usr/bin/env python3
"""Fail when files that would be committed or published contain private shapes.

Usage: python leakcheck.py [paths...], default data/. Prints only file and rule,
never the matched text. Exits 1 on any hit.
"""
import json
import os
import re
import sys

import getpass
import socket
import extract


def shipped_text():
    """The kit's own page files, as shipped: the words in them identify nobody."""
    import public_page

    root = os.path.dirname(os.path.abspath(__file__))
    paths = [os.path.join(root, name) for name in public_page.PAGE_FILES]
    for folder, _dirs, files in os.walk(os.path.join(root, "design")):
        paths += [os.path.join(folder, name) for name in files if name.endswith(".css")]
    out = []
    for path in paths:
        if os.path.isfile(path) and not os.path.islink(path):
            with open(path, encoding="utf-8") as fh:
                out.append(fh.read())
    return "\n".join(out)


def identities():
    """Whole-word patterns for this machine's host and user name."""
    for rule, name in (("hostname", socket.gethostname()), ("username", getpass.getuser())):
        if not name:
            continue
        rx = re.compile(r"(?<!\w)" + re.escape(name) + r"(?!\w)", re.I)
        yield rule, rx


RULES = (
    ("home-path", re.compile(r"/home/|/Users/|/root/|[A-Za-z]:\\{1,2}Users\\{1,2}", re.I)),
    # Anything that looks like an address, cut short or not, except the map's one random-number constant.
    ("0x-address", re.compile(r"0[xX](?!6[Dd]2[Bb]79[Ff]5(?![0-9a-fA-F]))[0-9a-fA-F]{4,}")),
    ("key-shape", re.compile(
        r"\bsk-[A-Za-z0-9_-]{8,}"
        r"|\b(?:ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9]{10,}"
        r"|\bgithub_pat_[A-Za-z0-9_]{10,}"
        r"|\bAKIA[0-9A-Z]{12,}"
        r"|\bxox[baprs]-[A-Za-z0-9-]{8,}"
        r"|(?<![A-Za-z0-9_])(?:[A-Za-z0-9]+[_-])*(?:api[_-]?key|secret|password)"
        r"(?:[_-][A-Za-z0-9]+)*(?![A-Za-z0-9_])\s*['\"]?\s*[:=]\s*['\"]?\s*[A-Za-z0-9_\-]{8,}", re.I)),
    ("email", re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")),
    ("ipv4", re.compile(r"\b(?:(?:25[0-5]|2[0-4]\d|1?\d?\d)\.){3}(?:25[0-5]|2[0-4]\d|1?\d?\d)\b")),
    ("money", re.compile(r"[$€£¥]\s?\d|\b\d[\d,.]*\s?(?:USD|EUR|GBP|USDC|USDT)\b", re.I)),
    ("private-key", re.compile(r"-----BEGIN (?:[A-Za-z0-9]+ )*PRIVATE KEY(?: BLOCK)?-----", re.I)),
    ("bearer-token", re.compile(r"\bBearer\s+[A-Za-z0-9._~+/-]{16,}=*", re.I)),
)


def identity_text(text, patterns):
    """In map assignments, distinguish data strings from field names and generator prose."""
    if not re.match(r"^window\.(?:FLOW|WORK|REPLAY|FLEET) = ", text):
        return text
    import export_public

    def value(match):
        raw = match.group()
        if not any(rx.search(raw) for _, rx in patterns):
            return raw
        try:
            s = json.loads(raw)
        except ValueError:
            return raw
        # A channel id can also be the machine login. Check unknown keys as data.
        if s in export_public.CHANNEL_KEYS and (text.startswith(":", match.end())
                                                or text.endswith('"key":', 0, match.start())):
            return " " * len(raw)
        if " " in s and export_public.owned_prose(s):
            return " " * len(raw)
        return raw

    return re.sub(r'"(?:[^"\\]|\\.)*"', value, text)


def _alt(text):
    """\\uXXXX, \\u{...} and \\xHH escapes decoded, except line breaks, so a private shape hidden behind an escape still hits."""
    def rep(match):
        code = match.group(1)
        return chr(int(code, 16)) if code.lower() not in ("000a", "000d") else match.group(0)
    text = re.sub(r"\\u([0-9a-fA-F]{4})", rep, text)

    def rep_braced(match):
        try:
            char = chr(int(match.group(1), 16))
        except (ValueError, OverflowError):
            return match.group(0)
        return char if char not in "\n\r" else match.group(0)
    text = re.sub(r"\\u\{([0-9a-fA-F]+)\}", rep_braced, text)

    def rep_hex(match):
        code = match.group(1)
        char = chr(int(code, 16))
        return char if code.lower() not in ("0a", "0d") else match.group(0)
    text = re.sub(r"\\x([0-9a-fA-F]{2})", rep_hex, text)
    return text.replace("\\/", "/")


def find(text):
    """-> sorted (line number, rule) pairs. The whole text is scanned, so a shape split over lines still hits."""
    hits = {(text.count("\n", 0, m.start()) + 1, rule) for rule, rx in RULES for m in rx.finditer(text)}
    alt = _alt(text)
    hits |= {(alt.count("\n", 0, m.start()) + 1, rule) for rule, rx in RULES for m in rx.finditer(alt)}
    for rx in extract.PRIVATE:
        for match in rx.finditer(text):
            hits.add((text.count("\n", 0, match.start()) + 1, "name"))
        for match in rx.finditer(alt):
            hits.add((alt.count("\n", 0, match.start()) + 1, "name"))
    patterns = list(identities())
    shipped = {line.strip() for line in shipped_text().splitlines()}
    lines = text.split("\n")
    for number, line in enumerate(identity_text(text, patterns).split("\n"), 1):
        # bundle() puts each map assignment on its own line after <script>.
        if number > 1 and lines[number - 2] == "<script>":
            line = identity_text(line, patterns)
        if lines[number - 1].strip() in shipped:
            continue
        decoded = _alt(line)
        for rule, rx in patterns:
            if rx.search(line) or rx.search(decoded):
                hits.add((number, rule))
    return sorted(hits)


def check_text(text):
    return sorted({rule for _line, rule in find(text)})


def check_replay(path):
    """Scan a built replay.js: a published replay must carry no private name, path or other shape."""
    with open(path, encoding="utf-8") as fh:
        return find(fh.read())


def iter_files(paths):
    for path in paths:
        if os.path.isdir(path):
            seen = set()
            for root, dirs, files in os.walk(path, followlinks=True):
                real = os.path.realpath(root)
                if real in seen:
                    dirs[:] = []
                    continue
                seen.add(real)
                dirs.sort()
                for name in sorted(files):
                    yield os.path.join(root, name)
        else:
            yield path


def main(argv=None):
    paths = (argv if argv is not None else sys.argv[1:]) or ["data"]
    hits = 0
    for path in iter_files(paths):
        try:
            with open(path, encoding="utf-8") as fh:
                text = fh.read()
        except UnicodeDecodeError:
            with open(path, "rb") as fh:
                text = fh.read().decode(errors="replace")
        except OSError:
            print("%s: unreadable" % path)
            hits += 1
            continue
        for number, rule in find(text):
            print("%s:%d: %s" % (path, number, rule))
            hits += 1
    return 1 if hits else 0


if __name__ == "__main__":
    sys.exit(main())
