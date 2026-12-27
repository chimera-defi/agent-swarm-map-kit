"""Synthetic settings for the original multi-source fixtures."""
import re
import pytest

import config
import extract
import flow
import repos
import teams
import work


@pytest.fixture(autouse=True)
def fixture_settings(monkeypatch, request):
    if request.module.__name__.split(".")[-1] not in {
        "test_compare", "test_extract", "test_flow", "test_sources", "test_teams",
        "test_work", "test_replay", "test_leakcheck"
    }:
        return
    windows = [dict(key=k, label=label, first="2015-" + a, last="2015-" + b)
               for k, label, a, b in [("before", "12-05 to 12-14", "12-05", "12-14"),
                                      ("after", "12-15 to 12-24", "12-15", "12-24")]]
    monkeypatch.setitem(config.SETTINGS, "windows", windows)
    monkeypatch.setattr(extract, "WINDOWS", config.periods("", ""))
    monkeypatch.setattr(extract, "SPLIT_DATE", "2015-12-15")
    monkeypatch.setattr(extract, "HISTORY_FROM", "2015-09-28")
    monkeypatch.setattr(extract, "PRIVATE", [re.compile("hidden")])
    monkeypatch.setattr(repos, "PLACES", ["workspace"])
    monkeypatch.setattr(work, "PLACES", ["workspace"])
    monkeypatch.setitem(config.SETTINGS, "parties", {"client": "Client", "you": "You", "script": "Scripts and timers"})
    for key in ("client", "you", "script"):
        monkeypatch.setitem(flow.PARTIES, key, key.title())
    rules = {"studio": "studio", "markets": "alpha", "bench": "bench", "film": "video",
             "lead": "lead", "docs": "docs", "tools": "wt-example", "host": "remote",
             "general": "^/tmp$", "swarm": "queue-team"}
    matches = [(key, key.title(), re.compile(pattern)) for key, pattern in rules.items()]
    monkeypatch.setattr(teams, "MATCHES", matches)
    monkeypatch.setattr(flow, "GROUPS", matches + teams.GROUPS)
    monkeypatch.setitem(work.LABELS, "swarm", "Example team")
