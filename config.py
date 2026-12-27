"""Settings for the kit: swarmmap.toml (tomllib). A missing file means the built-in defaults."""
from datetime import date, timedelta
from copy import deepcopy
import os
import tomllib

CONFIG_NAME = "swarmmap.toml"

DEFAULTS = {
    "sources": {
        "claude_projects": "~/.claude/projects",
        "codex_sessions": "",
        "bus_db": "",
        "queue_dir": "",
        "session_list": "",
    },
    "teams": [  # [{key, label, match}] in order; match is a regex on session name or folder
        {"key": "atlas", "label": "Atlas Lab", "match": "atlas-lab"},
        {"key": "harbor", "label": "Harbor Notes", "match": "harbor-notes"},
        {"key": "quill", "label": "Quill Tools", "match": "quill-tools"},
    ],
    "private": {"words": [], "regexes": []},  # own names to mask in every output
    "publish": {"repos": []},  # repository names that may appear in the public copy
    "project_folders": [],  # folders that hold projects
    "parties": {},  # message-party labels, e.g. {"you": "You"}
    "windows": [],  # [{key, label, first, last}]; empty = derived from the data (two halves)
    "split_date": "",
    "events": [],  # [{day, label}] timeline events
}


def _merge(base, over):
    out = deepcopy(base)
    for key, value in over.items():
        out[key] = _merge(base[key], value) if isinstance(base.get(key), dict) and isinstance(value, dict) else value
    return out


def load(path=None):
    """-> merged settings dict. A missing file is not an error."""
    path = path or os.path.join(os.getcwd(), CONFIG_NAME)
    if not os.path.exists(path):
        return _merge(DEFAULTS, {})
    with open(path, "rb") as fh:
        return _merge(DEFAULTS, tomllib.load(fh))


def expand(p):
    return os.path.expanduser(p) if p else ""


def periods(first, last):
    """Return two inclusive UTC windows. One day belongs to the first half."""
    if SETTINGS["windows"]:
        rows = [(w["key"], w["label"], str(w["first"]), str(w["last"])) for w in SETTINGS["windows"]]
        if len(rows) != 2 or any(date.fromisoformat(a) > date.fromisoformat(b) for _, _, a, b in rows):
            raise ValueError("windows requires two valid date ranges")
        return rows
    a, b = map(date.fromisoformat, (first, last))
    split = SETTINGS.get("split_date")
    mid = date.fromisoformat(str(split)) if split else a + timedelta(days=(b - a).days // 2 + 1)
    return [("before", "Earlier", first, str(mid - timedelta(days=1))),
            ("after", "Later", str(mid), max(str(mid), last))]


SETTINGS = load()
