#!/usr/bin/env python3
"""Public copy of the map data: only allowlisted vocabulary survives.

Reads data/flow.js, data/data.js and data/work.js and writes fresh flow.js, data.js and work.js into OUTDIR.
Every field is rebuilt from an explicit schema, so a field the exporter does not name is dropped. Names in
team, repository, campaign, job, provider, session, role and model fields are kept only when on ALLOW; all
other names become generic buckets and their counts stay where they were. Prose fields are scrubbed of names,
paths, addresses, identifiers and prompt-like text. data/places.js is never exported.
"""
import argparse
import ast
import functools
import json
import os
import re
import sys
from collections import Counter, OrderedDict

import compare
import extract as ex
import flow as flow_mod
import kinds
import surfaces
import teams
import token_study
import tokens
import work as work_mod

ROOT = os.path.dirname(os.path.abspath(__file__))
DATA = os.path.join(ROOT, "data")

# Explicit name allowlist. Starts with fixed vocabulary only; the owner adds public names here later.
ALLOW = {
    "team": set(),
    "repo": set(),
    "job": set(),
    "campaign": set(),
    "session": set(),
    "provider": set(),
    "job_family": set(),
    "model": set(),
    "model_family": set(),
    "role": set(),
}


ALLOW["team"].update([label for _, label, _ in teams.GROUPS if not ex.is_neutral_name(label)] + [teams.TAIL_LABEL, teams.NO_TEAM[1]])
ALLOW["repo"].update(name for name in ex.config.SETTINGS["publish"]["repos"] if not ex.is_neutral_name(name))

KIND_LABELS = dict(kinds.KINDS)
JOB_LABELS = dict(kinds.JOBS)
_FIXED_KEYS = (set(KIND_LABELS) | set(JOB_LABELS)
               | {teams.NO_TEAM[0], teams.NO_REPO[0], teams.RESEARCH, "tail", "x-unknown"})
VIEW_LABELS = dict(flow_mod.VIEWS)
CHANNEL_DEFS = {c[0]: (c[1], c[2], c[3], c[4]) for c in flow_mod.CHANNELS}
CHANNEL_KEYS = set(CHANNEL_DEFS)
PARTY_LABELS = set(flow_mod.PARTIES.values()) | {"Other mailboxes", "The operator"}
ROLE_LABELS = set(tokens.ROLES.values()) | PARTY_LABELS
MODEL_FAMILIES = {f for f, _rx in work_mod.FAMILIES} | {"Fable", "Opus", "Sonnet", "Haiku",
                                                        "DeepSeek V4.1 Flash", "Others"}
CATCH_ALL = re.compile(r"All others|\d+ smaller (?:projects|repositories)")  # a remainder, not a name
MODEL_RE = re.compile(r"^(?:Claude|DeepSeek|Codex|GPT|Fable|Opus|Sonnet|Haiku|SubQ|Intellect|Particle|"
                      r"Devin SWE|Fireworks|SWE|swe)[A-Za-z0-9 ._-]*$", re.I)
_ABOUT_TAIL = re.compile(re.escape(teams.ABOUT_TAIL).replace("%d", r"\d+"))
PART_LABELS = {label for label, _rx in __import__("calls").SERVERS} | {"Other servers"}
TYPE_LABELS = set(surfaces.WAYS[i][0] for i in range(len(surfaces.WAYS)))
SURFACE_DEFS = {}
for _key, _label, _what, _unit in surfaces.WAYS:
    _clabel, _cunit, _wo, _wi = CHANNEL_DEFS.get(_key, (_label, _unit, "", ""))
    SURFACE_DEFS[_key] = {"label": _label or _clabel, "what": _what, "unit": _unit or _cunit}
EVENT_LABELS = {e["label"] for e in surfaces.EVENTS} | {surfaces.FIRST_JOB}
WINDOW_KEYS = tuple(w[0] for w in ex.WINDOWS)
WINDOW_LABELS = [label for _key, label, _first, _last in ex.WINDOWS]
BASE_INSTRUCTIONS = ex.build_instructions([], {}, {})
INSTR_LABELS = {r["key"]: r["label"] for r in BASE_INSTRUCTIONS["rows"]}
INSTR_LABELS.update({"codex:" + k: "Codex, " + v for k, v in ex.CODEX_SOURCES.items()})
INSTR_LABELS["codex_agent"] = "Codex, subagents and its own notices"
MATCH_LABELS = {r["key"]: r["label"] for r in BASE_INSTRUCTIONS["match"]}
REPLAY_KEYS = {"as_of", "days", "teams", "kinds", "groups", "kind_days", "links", "usage", "study"}
GROUP_KEYS = {"t", "n", "b", "e", "s", "o"}
# Private replay only, together or not at all. Public gets totals per class: per group they add over 5% to the file.
UNLINKED_KEYS = {"unlinked", "starts"}
UNLINKED_CLASSES = "sdnu"

PROSE_PATTERNS = [re.compile(p, re.I) for p in (
    r"ignore\s+(?:all\s+|any\s+)?(?:previous|prior|above|earlier)",
    r"disregard\s+(?:all\s+|any\s+)?(?:previous|prior|above|earlier|rules|instructions)",
    r"system\s+prompt", r"you\s+are\s+(?:an?\s+)?(?:ai|assistant|helpful|language\s+model|unrestricted)",
    r"\bas\s+an?\s+(?:ai|assistant|language\s+model)\b", r"jailbreak|do\s+anything\s+now|developer\s+mode",
    r"\b(?:prompt|instruction|instructions)\s*:", r"<\|?(?:im_start|system|user|assistant|endoftext)",
    r"\b(?:system|assistant|user)\s*:", r"<!--|-->|\{\{|\}\}", r"\bact\s+as\b",
    r"\bwrite\s+(?:a|the)\s+(?:function|script|program|prompt|essay)\b",
    r"\b(?:api[_ ]?key|password|passwd|secret)\b",
    r"[/\\~]", r"@", r"https?://", r"\bwww\.",
    r"\b[0-9a-f]{8,}\b", r"\b[0-9a-f]{8}-[0-9a-f-]{8,}\b",
    r"\b[A-Za-z0-9_-]*[0-9]{5,}[A-Za-z0-9_-]*\b",
    r"[$€£]\s*[\d,.]", r"\b(?:USD|EUR|GBP)\s*\d", r"[\r\n\t\x00-\x1f]",
)]
DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
MONTH_RE = re.compile(r"^\d{4}-\d{2}$")
DATETIME_RE = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$")
RANGE_RE = re.compile(r"^(?:\d{2}-\d{2} to \d{2}-\d{2}|since \d{2}-\d{2}|All)$")
NUM_RE = re.compile(r"^-?\d[\d,.]*$")
PCT_RE = re.compile(r"^\d+(?:\.\d+)?%$")
STAT_RE = re.compile(r"^(?:since \d{4}-\d{2}-\d{2}|queued \d{4}-\d{2}-\d{2} to \d{4}-\d{2}-\d{2}|no jobs|"
                     r"p90 \d[\d,.]* min, \d[\d,.]*% over 1 hour|\d[\d,.]*(?:%| of \d[\d,.]*)?"
                     r"(?: (?:attempts|hours|minutes|min|messages|jobs|repos|removed))?"
                     r"(?:, \d[\d,.]* (?:attempts|hours|messages|jobs|repos|removed))*)$")
SAFE_KEY_RE = re.compile(r"^[a-z][a-z0-9_]*$")


class Buckets:
    """Consistent generic buckets for names not on ALLOW; one bucket per distinct original key/label."""

    def __init__(self):
        self.pairs = {}
        self.keys = {}
        self.labels = {}
        self.originals = []
        self._n = {}

    def _alloc(self, domain, key=None, label=None):
        d = domain
        n = self._n.get(d, 0) + 1
        self._n[d] = n
        title = {"job_family": "Job family"}.get(d, d.capitalize())
        out_key = "%s-%d" % (d.replace("_", "-"), n)
        out_label = "%s %d" % (title, n)
        self.keys.setdefault(d, {})
        self.labels.setdefault(d, {})
        if key is not None:
            self.keys[d][key] = out_key
        if label is not None:
            self.labels[d][label] = out_label
            self.originals.append((label, out_label))
        return out_key, out_label

    def pair(self, domain, key, label):
        key, label = str(key), str(label)
        self.keys.setdefault(domain, {})
        self.labels.setdefault(domain, {})
        if key in self.keys[domain]:
            out_key = self.keys[domain][key]
            if label not in self.labels[domain]:
                out_label = next((l for k, l in self.pairs.get(domain, {}).values() if k == out_key), None)
                if out_label:
                    self.labels[domain][label] = out_label
                    self.originals.append((label, out_label))
            return out_key, self.labels[domain].get(label, out_key)
        if label in ALLOW.get(domain, ()) or CATCH_ALL.fullmatch(label):
            # A public label may sit on a private machine key, so only keys this code builds pass as they are.
            out_label = label
            known = key == label or key in _FIXED_KEYS or key == "r-" + re.sub("[^a-z0-9]+", "-", label.lower())
            out_key = key if known else self._alloc(domain, key)[0]
            self.keys[domain][key] = out_key
            self.labels[domain][label] = out_label
        else:
            out_key, out_label = self._alloc(domain, key, label)
        self.pairs.setdefault(domain, {})[(key, label)] = (out_key, out_label)
        return out_key, out_label

    def key_only(self, domain, key):
        key = str(key)
        self.keys.setdefault(domain, {})
        self.labels.setdefault(domain, {})
        if key in self.keys[domain]:
            return self.keys[domain][key]
        if key in ALLOW.get(domain, ()):
            out_key = key
            self.keys[domain][key] = out_key
        else:
            out_key, _out_label = self._alloc(domain, key=key)
        return out_key

    def label_only(self, domain, label):
        label = str(label)
        self.keys.setdefault(domain, {})
        self.labels.setdefault(domain, {})
        if label in self.labels[domain]:
            return self.labels[domain][label]
        if label in ALLOW.get(domain, ()) or CATCH_ALL.fullmatch(label):
            self.labels[domain][label] = label
            return label
        _out_key, out_label = self._alloc(domain, label=label)
        return out_label

    def replacements(self):
        out = {}
        for orig, label in self.originals:
            if not isinstance(orig, str) or len(orig) < 2 or orig in out:
                continue
            if re.fullmatch(r"[\d,.%\s]+", orig):
                continue
            out[orig] = label
        return sorted(out.items(), key=lambda kv: -len(kv[0]))


class Prose:
    def __init__(self, buckets):
        self.buckets = buckets
        self.tasks = []

    def scalar(self, obj, key, raw):
        obj[key] = None
        self.tasks.append(("scalar", obj, key, raw))

    def strings(self, obj, key, raw):
        obj[key] = []
        self.tasks.append(("list", obj, key, raw))

    def finish(self):
        for kind, obj, key, raw in self.tasks:
            if kind == "scalar":
                obj[key] = self.clean(raw)
            else:
                items = raw if isinstance(raw, list) else []
                obj[key] = [s for s in (self.clean(x) for x in items) if s]

    @staticmethod
    def clean(raw):
        if not isinstance(raw, str):
            return ""
        text = raw
        if not text.strip() or len(text) > 800:
            return ""
        if any(rx.search(text) for rx in PROSE_PATTERNS):
            return ""
        return text if owned_prose(text) else ""


def _load_prose_vocab():
    """Fixed strings and anchored templates from the page's generator code."""
    fmt = re.compile(r"%(?:\([^)]*\))?[+ #0-9.*-]*[hlL]?[diouxXeEfFgGcrsa%]")
    fixed, templates = set(), []

    def concat(node, assigns, seen=()):
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            return node.value
        if isinstance(node, ast.Name) and node.id not in seen:
            value = assigns.get(node.id)
            return concat(value, assigns, seen + (node.id,)) if value is not None else None
        if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Mod):
            return concat(node.left, assigns, seen)
        if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
            left, right = concat(node.left, assigns, seen), concat(node.right, assigns, seen)
            if left is None and right is None:
                return None
            return (left if left is not None else "%s") + (right if right is not None else "%s")
        return None

    for name in sorted(os.listdir(ROOT)):
        if not name.endswith(".py") or name in (os.path.basename(__file__), "teams.py"):
            continue
        try:
            with open(os.path.join(ROOT, name), encoding="utf-8") as fh:
                tree = ast.parse(fh.read())
        except (OSError, SyntaxError):
            continue
        assigns = {t.id: n.value for n in ast.walk(tree) if isinstance(n, ast.Assign)
                   for t in n.targets if isinstance(t, ast.Name)}
        extra = []
        for node in ast.walk(tree):
            if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Mod) and not isinstance(node.left, ast.Constant):
                src = concat(node, assigns)
                if src:
                    extra.append(src)
        values = [n.value for n in ast.walk(tree) if isinstance(n, ast.Constant)] + extra
        for src in values:
            if not isinstance(src, str) or not src:
                continue
            if " " in src:
                fixed.add(src)
            parts, last, slots = [], 0, 0
            for m in fmt.finditer(src):
                parts.append(src[last:m.start()])
                if m.group(0) == "%%":
                    parts.append(("%", None))
                else:
                    parts.append(None)
                    slots += 1
                last = m.end()
            # A template with no word of its own ("%s", "%s · %s") would own any amount.
            if not slots or not re.search(r"[A-Za-z]{3}", fmt.sub(" ", src)):
                continue
            parts.append(src[last:])
            pat = "".join("(.*?)" if p is None else re.escape(p[0] if isinstance(p, tuple) else p)
                          for p in parts)
            templates.append(re.compile("^" + pat + "$", re.S))
    return fixed, templates

_PROSE_FIXED, _PROSE_TEMPLATES = _load_prose_vocab()
_DATE_SLOT = re.compile(r"^(?:\d{4}-\d{2}-\d{2}(?:T\d{2}:\d{2}:\d{2}Z)?|\d{4}-\d{2}|\d{2}-\d{2})$")
_NUM_SLOT = re.compile(r"^-?\d[\d,]*(?:\.\d+)?%?(?: of \d[\d,]*)?$")


@functools.lru_cache(maxsize=4096)
def _slot_ok(value, depth=0):
    if value == "" or _DATE_SLOT.fullmatch(value) or RANGE_RE.fullmatch(value) or _NUM_SLOT.fullmatch(value):
        return True
    if value in _PROSE_FIXED:
        return True
    if value in JOB_LABELS or value in JOB_LABELS.values() or any(value in names for names in ALLOW.values()):
        return True
    if depth > 4:
        return False
    return any(_template_match(rx, value, depth + 1) for rx in _PROSE_TEMPLATES)


def _template_match(rx, text, depth=0):
    m = rx.match(text)
    return bool(m) and all(_slot_ok(g, depth) for g in m.groups())


def _names_a_team(text):
    """Team labels are names: only those on ALLOW may appear in prose."""
    return any(re.search(r"(?<![A-Za-z0-9])%s(?![A-Za-z0-9])" % re.escape(label), text, re.I)
               for _key, label, _rx in teams.GROUPS if label not in ALLOW["team"])


def _owned_single(text):
    return text in _PROSE_FIXED or any(_template_match(rx, text) for rx in _PROSE_TEMPLATES)


def owned_prose(text):
    if _names_a_team(text):
        return False
    if _owned_single(text):
        return True
    # Some generated prose is the same anchored template repeated as semicolon-separated clauses.
    return "; " in text and all(_owned_single(part) for part in text.split("; "))


def dumps(obj):
    return json.dumps(obj, separators=(",", ":"), ensure_ascii=False)


def numlist(v):
    if not isinstance(v, list):
        return []
    return [x if isinstance(x, (int, float)) and not isinstance(x, bool) else 0 for x in v]


def numlist_nulls(v):
    if not isinstance(v, list):
        return []
    return [x if x is None or (isinstance(x, (int, float)) and not isinstance(x, bool)) else 0 for x in v]


def num(v, default=0):
    return v if isinstance(v, (int, float)) and not isinstance(v, bool) else default


def date(v, rx=DATE_RE):
    return v if isinstance(v, str) and rx.fullmatch(v) else ""


def fixed_key(b, domain, key, labels):
    key = str(key) if key is not None else ""
    if key in labels:
        return key, labels[key]
    return b.pair(domain, key, key)


def clean_dir_map(b, raw):
    if not isinstance(raw, dict):
        return {}
    out = {}
    for d in ("in", "out"):
        if d in raw:
            out[d] = numlist(raw[d])
    parts = raw.get("parts")
    if isinstance(parts, dict):
        clean_parts = OrderedDict()
        for p, arr in parts.items():
            p = str(p)
            label = p if p in PART_LABELS else b.label_only("part", p)
            clean_parts[label] = numlist(arr)
        out["parts"] = clean_parts
    return out


def clean_channels(b, raw):
    if not isinstance(raw, dict):
        return {}
    out = OrderedDict()
    for k, v in raw.items():
        if k in CHANNEL_KEYS:
            out[k] = clean_dir_map(b, v)
    return out


def clean_period_items(b, domain, raw, fixed):
    out = []
    for item in raw if isinstance(raw, list) else []:
        if not isinstance(item, dict):
            continue
        label = str(item.get("label", ""))
        if fixed is not None:
            allowed = set(fixed) | set(ALLOW.get(domain, ()))
            label = label if label in allowed else b.label_only(domain, label)
        else:
            label = b.label_only(domain, label)
        pct = item.get("percent")
        out.append({"label": label, "percent": num(pct, 0)})
    return out


def valid_range(label):
    return RANGE_RE.fullmatch(label) or label in {w[1] for w in ex.WINDOWS}


def clean_tokens(b, raw):
    if not isinstance(raw, dict):
        return {"periods": [], "unknown": 0}
    out = {"periods": [], "unknown": num(raw.get("unknown"), 0)}
    for p in raw.get("periods") if isinstance(raw.get("periods"), list) else []:
        if not isinstance(p, dict) or p.get("key") not in (*WINDOW_KEYS, "recent"):
            continue
        row = OrderedDict([
            ("key", p["key"]),
            ("label", p.get("label") if isinstance(p.get("label"), str) and valid_range(p.get("label")) else ""),
            ("top10", num(p.get("top10"), 0)), ("top20", num(p.get("top20"), 0)),
            ("reread", num(p.get("reread"), 0)),
            ("by_type", clean_period_items(b, "type", p.get("by_type"), set(tokens.TYPES))),
            ("by_role", clean_period_items(b, "role", p.get("by_role"), ROLE_LABELS)),
            ("by_model", clean_period_items(b, "model", p.get("by_model"), MODEL_FAMILIES)),
            ("by_team", clean_period_items(b, "team", p.get("by_team"), None)),
        ])
        out["periods"].append(row)
    return out


def clean_flow(raw, b, prose):
    out = OrderedDict()
    out["as_of"] = date(raw.get("as_of"), DATETIME_RE)
    periods = []
    for p in raw.get("periods") if isinstance(raw.get("periods"), list) else []:
        if isinstance(p, dict) and p.get("key") in ("all", *WINDOW_KEYS) and \
                isinstance(p.get("label"), str) and valid_range(p.get("label")):
            periods.append({"key": p["key"], "label": p["label"]})
    out["periods"] = periods
    you_raw = raw.get("you") if isinstance(raw.get("you"), dict) else {}
    you_label = you_raw.get("label")
    you_label = you_label if you_label in ROLE_LABELS else b.label_only("role", you_label or "")
    out["you"] = {"label": you_label, "you": numlist(you_raw.get("you")), "clicked": numlist(you_raw.get("clicked")),
                  "unknown": numlist(you_raw.get("unknown"))}
    ks = []
    for k in raw.get("kinds") if isinstance(raw.get("kinds"), list) else []:
        if not isinstance(k, dict):
            continue
        key, label = fixed_key(b, "kind", k.get("key"), KIND_LABELS)
        models = []
        for m in k.get("models") if isinstance(k.get("models"), list) else []:
            if isinstance(m, str):
                models.append(m if m in ALLOW["model"] else b.label_only("model", m))
        ks.append({"key": key, "label": label, "models": models})
    out["kinds"] = ks

    views_raw = raw.get("views") if isinstance(raw.get("views"), list) else []
    # Allocate team and repository bucket keys/labels first so cells, pairs and prose agree.
    for v in views_raw:
        if not isinstance(v, dict) or v.get("key") not in ("team", "repo"):
            continue
        domain = v["key"]
        for n in v.get("nodes") if isinstance(v.get("nodes"), list) else []:
            if isinstance(n, dict):
                b.pair(domain, n.get("key", ""), n.get("label", ""))

    cells = []
    for row in raw.get("cells") if isinstance(raw.get("cells"), list) else []:
        if not isinstance(row, list) or len(row) < 5:
            continue
        team = b.key_only("team", row[0])
        kind, _kl = fixed_key(b, "kind", row[1], KIND_LABELS)
        job, _jl = fixed_key(b, "job", row[2], JOB_LABELS)
        repo = b.key_only("repo", row[4])
        cells.append([team, kind, job, numlist(row[3]), repo])
    out["cells"] = cells

    views = []
    for v in views_raw:
        if not isinstance(v, dict) or v.get("key") not in VIEW_LABELS:
            continue
        vkey = v["key"]
        nodes = []
        for n in v.get("nodes") if isinstance(v.get("nodes"), list) else []:
            if not isinstance(n, dict):
                continue
            if vkey in ("team", "repo"):
                nkey, nlabel = b.pair(vkey, n.get("key", ""), n.get("label", ""))
            else:
                labels = KIND_LABELS if vkey == "kind" else JOB_LABELS
                nkey, nlabel = fixed_key(b, vkey, n.get("key"), labels)
            swarms = []
            for period in n.get("swarms") if isinstance(n.get("swarms"), list) else []:
                rows = []
                for pair in period if isinstance(period, list) else []:
                    if isinstance(pair, list) and len(pair) >= 2:
                        row = [b.label_only("session", pair[0]), num(pair[1], 0)]
                        if len(pair) == 5 and isinstance(pair[2], dict):   # job counts, first day, last day
                            jobs = Counter()
                            for job, count in pair[2].items():
                                jobs[job if job in JOB_LABELS else "x-unknown"] += num(count, 0)
                            row += [dict(jobs), date(pair[3]), date(pair[4])]
                        rows.append(row)
                swarms.append(rows)
            node = OrderedDict([
                ("key", nkey), ("label", nlabel), ("agents", numlist(n.get("agents"))),
                ("swarms", swarms),
                ("you", numlist(n.get("you"))), ("clicked", numlist(n.get("clicked"))),
                ("unknown", numlist(n.get("unknown"))),
                ("channels", clean_channels(b, n.get("channels"))),
            ])
            about = n.get("about")
            if about in teams.ABOUT.values() or (isinstance(about, str) and _ABOUT_TAIL.fullmatch(about)):
                node["about"] = about  # fixed text from teams.py only
            if "unrecorded" in n:
                node["unrecorded"] = numlist(n["unrecorded"])
            if isinstance(n.get("work"), list):
                node["work"] = [{"key": b.key_only("team", w.get("key", "")),
                                 "label": b.label_only("team", w.get("label", "")),
                                 "n": numlist(w.get("n"))}
                                for w in n["work"] if isinstance(w, dict)]
            nodes.append(node)
        pairs = []
        for p in v.get("pairs") if isinstance(v.get("pairs"), list) else []:
            if not isinstance(p, dict):
                continue
            labels = KIND_LABELS if vkey == "kind" else JOB_LABELS if vkey == "job" else None
            if vkey in ("team", "repo"):
                a = b.key_only(vkey, p.get("a", ""))
                bb = b.key_only(vkey, p.get("b", ""))
            else:
                a, _ = fixed_key(b, vkey, p.get("a", ""), labels)
                bb, _ = fixed_key(b, vkey, p.get("b", ""), labels)
            pairs.append({"a": a, "b": bb, "n": numlist(p.get("n"))})
        views.append(OrderedDict([("key", vkey), ("label", VIEW_LABELS[vkey]), ("nodes", nodes),
                                  ("unplaced", clean_channels(b, v.get("unplaced"))), ("pairs", pairs)]))
    out["views"] = views

    inside = []
    for item in raw.get("inside") if isinstance(raw.get("inside"), list) else []:
        if not isinstance(item, dict):
            continue
        swarms = []
        for s in item.get("swarms") if isinstance(item.get("swarms"), list) else []:
            if isinstance(s, list) and len(s) >= 3:
                swarms.append([b.label_only("session", s[0]), num(s[1], 0), numlist(s[2])])
        entry = {"label": b.label_only("team", item.get("label", "")), "agents": num(item.get("agents"), 0),
                 "swarms": swarms}
        if isinstance(item.get("periods"), list):
            periods = []
            for p in item["periods"]:
                if not isinstance(p, dict):
                    continue
                pswarms = []
                for s in p.get("swarms") if isinstance(p.get("swarms"), list) else []:
                    if isinstance(s, list) and len(s) >= 3:
                        pswarms.append([b.label_only("session", s[0]), num(s[1], 0), numlist(s[2])])
                periods.append({"agents": num(p.get("agents"), 0), "swarms": pswarms})
            entry["periods"] = periods
        inside.append(entry)
    out["inside"] = inside

    chans = []
    for c in raw.get("channels") if isinstance(raw.get("channels"), list) else []:
        if not isinstance(c, dict) or c.get("key") not in CHANNEL_DEFS:
            continue
        key = c["key"]
        label, unit, w_out, w_in = CHANNEL_DEFS[key]
        outside = []
        for o in c.get("outside") if isinstance(c.get("outside"), list) else []:
            if not isinstance(o, dict):
                continue
            ol = o.get("label")
            ol = ol if ol in PARTY_LABELS else b.label_only("party", ol or "")
            row = OrderedDict([("label", ol)])
            for d in ("in", "out"):
                if d in o:
                    row[d] = numlist(o[d])
            outside.append(row)
        chans.append(OrderedDict([
            ("key", key), ("label", label), ("unit", unit), ("out_label", w_out), ("in_label", w_in),
            ("n", numlist(c.get("n"))), ("out", numlist(c.get("out"))), ("in", numlist(c.get("in"))),
            ("outside", outside),
        ]))
    out["channels"] = chans

    surf = []
    for s in raw.get("surfaces") if isinstance(raw.get("surfaces"), list) else []:
        if not isinstance(s, dict) or s.get("key") not in SURFACE_DEFS:
            continue
        key = s["key"]
        d = SURFACE_DEFS[key]
        surf.append(OrderedDict([
            ("key", key), ("label", d["label"]), ("what", d["what"]), ("unit", d["unit"]),
            ("n", numlist_nulls(s.get("n"))), ("since", date(s.get("since"))),
        ]))
    out["surfaces"] = surf

    timeline = []
    for t in raw.get("timeline") if isinstance(raw.get("timeline"), list) else []:
        if isinstance(t, dict) and t.get("label") in EVENT_LABELS and date(t.get("date")):
            timeline.append({"date": t["date"], "label": t["label"]})
    out["timeline"] = timeline

    out["tokens"] = clean_tokens(b, raw.get("tokens"))
    out["notes"] = []
    prose.strings(out, "notes", raw.get("notes"))
    return out


DAILY_SERIES = ("claude", "codex", "queue", "bus_automated", "bus_other")


def clean_daily(raw):
    """The first picture: ISO dates and one count per date per series; anything else is refused."""
    if not isinstance(raw, dict) or set(raw) != {"days", *DAILY_SERIES}:
        raise ValueError("compare.daily must have exactly days and %s" % ", ".join(DAILY_SERIES))
    days = raw["days"]
    if not isinstance(days, list) or not all(isinstance(x, str) and DATE_RE.fullmatch(x) for x in days):
        raise ValueError("compare.daily days must be ISO dates")
    out = OrderedDict([("days", days)])
    for key in DAILY_SERIES:
        row = raw[key]
        if not isinstance(row, list) or len(row) != len(days) or \
                not all(type(x) is int and x >= 0 for x in row):
            raise ValueError("compare.daily %s must be one count per day" % key)
        out[key] = row
    return out


def clean_data(raw, b, prose):
    out = OrderedDict()
    out["as_of"] = date(raw.get("as_of"), DATETIME_RE)
    out["split"] = date(raw.get("split"))
    weeks = []
    for w in raw.get("weeks") if isinstance(raw.get("weeks"), list) else []:
        if isinstance(w, dict) and date(w.get("monday")):
            weeks.append({"monday": w["monday"], "count": num(w.get("count"), 0),
                          "complete": bool(w.get("complete")), "so_far": bool(w.get("so_far"))})
    out["weeks"] = weeks
    months = []
    mkeys = ("agents", "swarms", "alone", "parented", "linked", "bus", "crss", "direct", "messages")
    for m in raw.get("months") if isinstance(raw.get("months"), list) else []:
        if isinstance(m, dict) and date(m.get("month"), MONTH_RE):
            row = OrderedDict([("month", m["month"])] + [(k, num(m.get(k), 0)) for k in mkeys])
            months.append(row)
    out["months"] = months

    ins = raw.get("instructions") if isinstance(raw.get("instructions"), dict) else {}
    iout = OrderedDict()
    iout["months"] = [m for m in ins.get("months", []) if isinstance(m, str) and MONTH_RE.fullmatch(m)] \
        if isinstance(ins.get("months"), list) else []
    irows = []
    for r in ins.get("rows") if isinstance(ins.get("rows"), list) else []:
        if not isinstance(r, dict):
            continue
        k, l = r.get("key"), r.get("label")
        if k in INSTR_LABELS:
            row = OrderedDict([("key", k), ("label", INSTR_LABELS[k]), ("counts", numlist(r.get("counts")))])
            if k == "bus_external" and r.get("relayed") is True:
                row["relayed"] = True
        else:
            ok, ol = b.pair("instruction", k if isinstance(k, str) else "", l if isinstance(l, str) else "")
            row = OrderedDict([("key", ok), ("label", ol), ("counts", numlist(r.get("counts")))])
        irows.append(row)
    iout["rows"] = irows
    iout["limits"] = []
    prose.strings(iout, "limits", ins.get("limits"))
    mrows = []
    for r in ins.get("match") if isinstance(ins.get("match"), list) else []:
        if not isinstance(r, dict):
            continue
        k, l = r.get("key"), r.get("label")
        if k in MATCH_LABELS:
            mrows.append(OrderedDict([("key", k), ("label", MATCH_LABELS[k]), ("counts", numlist(r.get("counts")))]))
        else:
            ok, ol = b.pair("instruction", k if isinstance(k, str) else "", l if isinstance(l, str) else "")
            mrows.append(OrderedDict([("key", ok), ("label", ol), ("counts", numlist(r.get("counts")))]))
    iout["match"] = mrows
    out["instructions"] = iout

    cmp_ = raw.get("compare") if isinstance(raw.get("compare"), dict) else {}
    cout = OrderedDict()
    if "daily" in cmp_:
        cout["daily"] = clean_daily(cmp_["daily"])
    wins = []
    for w in cmp_.get("windows") if isinstance(cmp_.get("windows"), list) else []:
        if isinstance(w, dict) and w.get("key") in WINDOW_KEYS:
            wins.append({"key": w["key"], "label": w.get("label") if isinstance(w.get("label"), str) and
                         valid_range(w.get("label")) else "", "from": date(w.get("from")),
                         "to": date(w.get("to")), "days": num(w.get("days"), 0)})
    cout["windows"] = wins
    crows = []
    for r in cmp_.get("rows") if isinstance(cmp_.get("rows"), list) else []:
        if not isinstance(r, dict) or r.get("key") not in compare.LABELS:
            continue
        row = OrderedDict([("key", r["key"]), ("label", compare.LABELS[r["key"]])])
        for side in WINDOW_KEYS:
            cell = r.get(side)
            if isinstance(cell, dict):
                row[side] = OrderedDict((k, num(cell.get(k), 0)) for k in
                                        ("n", "days", "per_day", "low", "high", "percent") if k in cell)
            else:
                row[side] = None
        if "unit" in r:
            u = r.get("unit")
            row["unit"] = u if u in ("jobs", "attempts", "hours", "messages") else b.label_only("unit", u or "")
        crows.append(row)
    cout["rows"] = crows
    cout["takeaways"] = []
    prose.strings(cout, "takeaways", cmp_.get("takeaways"))
    out["compare"] = cout

    out["first"] = date(raw.get("first"))
    top = OrderedDict()
    top_raw = raw.get("top") if isinstance(raw.get("top"), dict) else {}
    for key in ("all", *WINDOW_KEYS):
        t = top_raw.get(key)
        if not isinstance(t, dict):
            continue
        sw = [[b.label_only("session", s[0]), num(s[1], 0)] for s in t.get("swarms", [])
              if isinstance(s, list) and len(s) >= 2] if isinstance(t.get("swarms"), list) else []
        big = [[b.label_only("session", s[0]), num(s[1], 0)] for s in t.get("largest", [])
               if isinstance(s, list) and len(s) >= 2] if isinstance(t.get("largest"), list) else []
        top[key] = OrderedDict([("swarms", sw), ("batches", num(t.get("batches"), 0)),
                                ("batched", num(t.get("batched"), 0)), ("largest", big)])
    out["top"] = top
    return out


def _replay_int(value):
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError("replay value must be an integer")
    return value


def _replay_label(value):
    if not isinstance(value, str) or not value:
        raise ValueError("replay label must be a non-empty string")
    return value


def _replay_sparse(value, n_days):
    if not isinstance(value, list):
        raise ValueError("replay sparse counts must be a list")
    out = []
    for pair in value:
        if not isinstance(pair, list) or len(pair) != 2:
            raise ValueError("replay sparse entry must be [day, count]")
        day, count = _replay_int(pair[0]), _replay_int(pair[1])
        if not 0 <= day < n_days or count <= 0:
            raise ValueError("replay sparse entry out of range")
        out.append([day, count])
    return out


def _count_lone(groups, links):
    """One-agent groups that sent and got no message become one record per team and days, with a count c,
    so the public file does not list them one by one. They follow the others; links are renumbered."""
    linked = {g for link in links for g in link[1:3]}
    kept, index, lone = [], {}, {}
    for i, g in enumerate(groups):
        if g["n"] != 1 or i in linked:
            index[i] = len(kept)
            kept.append(g)
        else:
            key = (g["t"], g["b"], g["e"])
            lone.setdefault(key, OrderedDict(g, c=0))["c"] += 1
    return (kept + [lone[key] for key in sorted(lone)],
            [[day, index[a], index[b], n] for day, a, b, n in links])


def clean_replay(raw, b):
    """The replay has no per-agent rows: per-group, per-day counts and kind starts per day. Every string is an
    allowlisted label or an ISO date; any other key or type is refused, not guessed at."""
    if not isinstance(raw, dict) or set(raw) not in (REPLAY_KEYS, REPLAY_KEYS | UNLINKED_KEYS):
        raise ValueError("replay.js must have exactly the keys %s" % sorted(REPLAY_KEYS))
    days = raw["days"]
    if not isinstance(days, list) or not days or not all(isinstance(x, str) and DATE_RE.fullmatch(x) for x in days):
        raise ValueError("replay days must be ISO dates")
    n_days = len(days)
    as_of = raw["as_of"]
    if not isinstance(as_of, str) or not DATETIME_RE.fullmatch(as_of):
        raise ValueError("replay as_of must be an ISO timestamp")
    if not isinstance(raw["teams"], list) or not isinstance(raw["kinds"], list):
        raise ValueError("replay teams and kinds must be lists")
    teams = [t if t in ALLOW["team"] else b.label_only("team", t)
             for t in (_replay_label(x) for x in raw["teams"])]
    kinds = [k if k in KIND_LABELS.values() else b.label_only("kind", k)
             for k in (_replay_label(x) for x in raw["kinds"])]
    groups = []
    for g in raw["groups"] if isinstance(raw["groups"], list) else []:
        if not isinstance(g, dict) or set(g) != GROUP_KEYS:
            raise ValueError("replay group must have exactly the keys %s" % sorted(GROUP_KEYS))
        t, n, born, last = (_replay_int(g[k]) for k in ("t", "n", "b", "e"))
        if t < -1 or t >= len(teams) or n < 0 or not 0 <= born <= n_days or not 0 <= last <= n_days:
            raise ValueError("replay group index out of range")
        groups.append(OrderedDict([("t", t), ("n", n), ("b", born), ("e", last),
                                   ("s", _replay_sparse(g["s"], n_days)), ("o", _replay_sparse(g["o"], n_days))]))
    n_groups = len(groups)
    kind_days = []
    for row in raw["kind_days"] if isinstance(raw["kind_days"], list) else []:
        if not isinstance(row, list) or len(row) != len(kinds):
            raise ValueError("replay kind_days rows must match kinds")
        kind_days.append([_replay_int(x) for x in row])
    if len(kind_days) != n_days:
        raise ValueError("replay kind_days must have one row per day")
    links = []
    for link in raw["links"] if isinstance(raw["links"], list) else []:
        if not isinstance(link, list) or len(link) != 4:
            raise ValueError("replay link must be [day, a, b, n]")
        day, a, other, n = (_replay_int(x) for x in link)
        if not (0 <= day < n_days and 0 <= a < n_groups and 0 <= other < n_groups and n >= 0):
            raise ValueError("replay link out of range")
        links.append([day, a, other, n])
    totals = None
    if "unlinked" in raw:
        letters = raw["unlinked"]
        if not isinstance(letters, str) or len(letters) != n_groups or set(letters) - set("." + UNLINKED_CLASSES):
            raise ValueError("replay unlinked must be one class letter per group")
        totals = OrderedDict((c, [0, 0]) for c in UNLINKED_CLASSES)  # [groups, agents]
        for c, g in zip(letters, groups):
            if c in totals:
                totals[c][0] += 1
                totals[c][1] += g["n"]
        starts = raw["starts"]
        if not isinstance(starts, list):
            raise ValueError("replay starts must be a list")
        for row in starts:
            if not isinstance(row, list) or len(row) != 3:
                raise ValueError("replay start must be [day, starter, group]")
            day, starter, target = (_replay_int(x) for x in row)
            if not (0 <= day < n_days and 0 <= starter < n_groups and 0 <= target < n_groups):
                raise ValueError("replay start out of range")
    groups, links = _count_lone(groups, links)
    usage = []
    for row in raw["usage"] if isinstance(raw["usage"], list) else []:
        if not isinstance(row, list) or len(row) != 3:
            raise ValueError("replay usage must be [day, provider, tokens]")
        day = _replay_int(row[0])
        if not 0 <= day < n_days or row[1] not in token_study.LABELS:
            raise ValueError("replay usage out of range")
        usage.append([day, row[1], _replay_int(row[2])])
    study = raw["study"]
    if (not isinstance(study, dict) or set(study) != {"to", "partial"} or not isinstance(study["partial"], bool)
            or not isinstance(study["to"], str) or study["to"] and not DATE_RE.fullmatch(study["to"])):
        raise ValueError("replay study must be {to, partial}")
    return OrderedDict([("as_of", as_of), ("days", days), ("teams", teams), ("kinds", kinds), ("groups", groups),
                        ("kind_days", kind_days), ("links", links), ("usage", usage),
                        ("study", OrderedDict([("to", study["to"]), ("partial", study["partial"])]))]
                       + ([] if totals is None else [("unlinked_totals", totals)]))


def clean_cell(kind, value, b):
    if value is None:
        return ""
    text = str(value)
    if kind in ("num", "num_or_dash"):
        if text == "-" and kind == "num_or_dash":
            return "-"
        return text if NUM_RE.fullmatch(text) else "0"
    if kind in ("pct", "pct_or_dash"):
        if text == "-" and kind == "pct_or_dash":
            return "-"
        return text if PCT_RE.fullmatch(text) else "0.0%"
    if kind == "week":
        return text if re.fullmatch(r"\d{2}-\d{2}( \(so far\))?", text) else b.label_only("week", text)
    if kind == "month":
        return text if MONTH_RE.fullmatch(text) else b.label_only("month", text)
    if kind == "job_type":
        return text if text in JOB_LABELS else b.label_only("job", text)
    if kind == "unusable_reason":
        return text if text in work_mod.UNUSABLE_ORDER or text == "Total" else ""
    if kind == "provider":
        return b.label_only("provider", text)
    if kind == "campaign":
        return b.label_only("campaign", text)
    if kind == "job_family":
        return b.label_only("job_family", text)
    if kind == "session_role":
        return b.label_only("session", text)
    if kind == "day":
        return text if DATE_RE.fullmatch(text) else b.label_only("day", text)
    if kind == "requester":
        if text == work_mod.NOT_RECORDED or text in ALLOW["team"]:
            return text
        return b.label_only("session", text)
    if kind == "repo":
        return b.label_only("repo", text)
    if kind == "model_family_or_lines":
        if text == "Lines added" or text in MODEL_FAMILIES or text in ALLOW["model_family"]:
            return text
        return b.label_only("model_family", text)
    if kind == "model_name":
        return text if text in ALLOW["model"] else b.label_only("model", text)
    return ""


SECTION_TITLES = {"work": "Queue jobs", "campaign": "Campaigns and job names",
                  "queue_timing": "Queue wait and requesters",
                  "messages": "Messages between agents", "code": "Which models the commits named",
                  "repeats": "Repeated messages and wakes"}
TABLE_DEFS = {
    "work": [
        ("By type", ["Type", "Jobs", "Attempts", "% usable", "% ran, nothing to show", "% never finished",
                     "% landed, at least", "Median minutes"],
         ["job_type", "num", "num", "pct", "pct", "pct", "pct_or_dash", "num_or_dash"]),
        ("By provider, last %d hours, weakest first" % work_mod.LANE_HOURS,
         ["Provider", "Type", "Attempts", "% usable", "Ran, nothing to show", "Provider error",
          "Quota or rate limit", "Timeout", "Other"],
         ["provider", "job_type", "num", "pct", "num", "num", "num", "num", "num"]),
        ("Unusable attempts by reason", ["Reason", "Attempts", "% of unusable"],
         ["unusable_reason", "num", "pct_or_dash"]),
    ],
    "campaign": [
        ("Campaigns", ["Campaign", "Jobs", "% usable", "% of builds landed, at least"],
         ["campaign", "num", "pct", "pct"]),
        ("Largest job families", ["Family", "Jobs", "% usable", "% of builds landed, at least"],
         ["job_family", "num", "pct", "pct"]),
    ],
    "queue_timing": [
        ("Median wait by day, minutes", ["Day", "Median minutes"], ["day", "num"]),
        ("Wait by day and type", ["Day", "Type", "Jobs", "Median min", "p90 min", "% over 1 hour"],
         ["day", "job_type", "num", "num", "num", "pct"]),
        ("Requesters", ["Requester", "Jobs", "%"],
         ["requester", "num", "pct"]),
    ],
    "messages": [
        ("Per week, newest first", ["Week of", "Bus", "From scripts", "Reports", "Questions", "Session send", "Direct"],
         ["week", "num", "num", "num", "num", "num", "num"]),
        ("Busiest pairs on the bus, last 7 days, scripts left out", ["From", "To", "Messages"],
         ["session_role", "session_role", "num"]),
        ("Loudest scripts, last 7 days", ["Sender", "Messages", "% of the bus"],
         ["session_role", "num", "pct"]),
    ],
    "code": [
        ("Added lines, by the model family commits named", ["Model family"] + WINDOW_LABELS,
         ["model_family_or_lines"] + ["pct"] * len(WINDOW_LABELS)),
        ("Per month, newest first", ["Month", "Landings", "Lines added", "Lines removed"],
         ["month", "num", "num", "num"]),
        ("By model, most landings first", ["Model named", "Landings", "Lines added", "Lines removed"],
         ["model_name", "num", "num", "num"]),
        ("By repository, most landings first", ["Repository", "Landings", "Lines added", "Lines removed"],
         ["repo", "num", "num", "num"]),
    ],
    "repeats": [],
}
STAT_LABELS = {
    "work": {"Jobs", "Attempts with nothing usable"},
    "campaign": {"Jobs with a campaign"},
    "queue_timing": {"First attempts", "Median wait"},
    "messages": {"Bus messages", "From scripts and timers"},
    "code": {"Lines added", "Landings"},
    "repeats": {"Exact repeats", "Repeated templates", "Mailbox-started turns with no edit, queue or Git command"},
}


def clean_work(raw, b, prose):
    out = OrderedDict()
    out["as_of"] = date(raw.get("as_of"), DATETIME_RE)
    sections = []
    for s in raw.get("sections") if isinstance(raw.get("sections"), list) else []:
        if not isinstance(s, dict) or s.get("id") not in SECTION_TITLES:
            continue
        sid = s["id"]
        sec = OrderedDict([("id", sid), ("title", SECTION_TITLES[sid])])
        for field in ("line", "note"):
            if field in s:
                prose.scalar(sec, field, s.get(field))
        stats = []
        for row in s.get("stats") if isinstance(s.get("stats"), list) else []:
            if isinstance(row, list) and len(row) >= 2 and row[0] in STAT_LABELS[sid]:
                cells = [row[0]]
                for i, x in enumerate(row[1:], 1):
                    text = str(x) if isinstance(x, str) else ""
                    cells.append(text if STAT_RE.fullmatch(text) else "")
                    if sid == "repeats" and i == 2 and not cells[-1]:
                        prose.scalar(cells, i, text)
                stats.append(cells)
        sec["stats"] = stats
        tables = []
        defs = {title: (cols, types) for title, cols, types in TABLE_DEFS[sid]}
        for t in s.get("tables") if isinstance(s.get("tables"), list) else []:
            if not isinstance(t, dict) or t.get("title") not in defs:
                continue
            title = t["title"]
            cols, types = defs[title]
            rows = []
            for row in t.get("rows") if isinstance(t.get("rows"), list) else []:
                if not isinstance(row, list):
                    continue
                # The "Lines added" row of the by-model percent table holds counts.
                lines = types[0] == "model_family_or_lines" and row[:1] == ["Lines added"]
                cells = [clean_cell("num" if lines and j else types[j], row[j] if j < len(row) else "", b)
                         for j in range(len(cols))]
                if types[0] == "unusable_reason" and not cells[0]:
                    continue
                rows.append(cells)
            table = OrderedDict([("title", title), ("cols", cols), ("rows", rows)])
            if "keep" in t:
                table["keep"] = num(t.get("keep"), 0)
            for extra in ("folded", "bars", "chart"):
                if isinstance(t.get(extra), bool):
                    table[extra] = t[extra]
            tables.append(table)
        sec["tables"] = tables
        sections.append(sec)
    out["sections"] = sections
    return out


def load_js(path, var):
    with open(path, encoding="utf-8") as fh:
        text = fh.read().strip()
    prefix = "window.%s =" % var
    if not text.startswith(prefix):
        raise ValueError("%s does not start with %s" % (path, prefix))
    body = text[len(prefix):].strip()
    if body.endswith(";"):
        body = body[:-1].strip()
    return json.loads(body)


def export(data_dir, out_dir):
    out_real = os.path.realpath(out_dir)
    for private in {os.path.realpath(DATA), os.path.realpath(data_dir)}:
        if out_real == private or out_real.startswith(private + os.sep):
            raise ValueError("OUTDIR must not be inside data/")
    src = data_dir
    fl = load_js(os.path.join(src, "flow.js"), "FLOW")
    da = load_js(os.path.join(src, "data.js"), "FLEET")
    wo = load_js(os.path.join(src, "work.js"), "WORK")
    b, prose = Buckets(), None
    prose = Prose(b)
    flow_out = clean_flow(fl, b, prose)
    data_out = clean_data(da, b, prose)
    work_out = clean_work(wo, b, prose)
    replay_path = os.path.join(src, "replay.js")
    replay_out = None
    if os.path.exists(replay_path):
        replay_raw = load_js(replay_path, "REPLAY")
        replay_raw.update(token_study.replay_fields(replay_raw["days"]))  # provider figures come from the study
        replay_out = clean_replay(replay_raw, b)
    prose.finish()
    os.makedirs(out_dir, exist_ok=True)
    files = [("flow.js", "FLOW", flow_out), ("data.js", "FLEET", data_out), ("work.js", "WORK", work_out)]
    if replay_out is not None:
        files.append(("replay.js", "REPLAY", replay_out))
    for name, var, obj in files:
        with open(os.path.join(out_dir, name), "w", encoding="utf-8") as fh:
            fh.write("window.%s = %s;\n" % (var, dumps(obj)))
    return flow_out, data_out, work_out


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("outdir", help="directory for public flow.js, data.js and work.js (not data/)")
    args = ap.parse_args()
    try:
        export(DATA, args.outdir)
    except ValueError as exc:
        print("export_public.py: %s" % exc, file=sys.stderr)
        raise SystemExit(2)


if __name__ == "__main__":
    main()
