"""Team evidence and publication boundaries."""
import json
import os
import re
from collections import Counter
from unittest.mock import patch

import export_public
import teams


def session(key, folder, parent=None):
    return dict(id=key, family="claude", label=folder, at=(folder, ""), parent=parent)


def job(key, parent=None, folder=""):
    return dict(id=key, family="swarm", label=key, parent=parent, repo=teams.UNKNOWN, folder=folder)


def test_majority_counts_unknowns_and_yields_to_an_established_team():
    nodes = {"a": session("a", "/tmp"), "b": session("b", "child", "a"),
             "c": job("c", "a"), "d": job("d", "a")}
    repo = {"a": teams.NONE, "b": "video", "c": teams.UNKNOWN, "d": teams.NONE}
    assert teams.place_agents(nodes, repo)[0]["a"] == "general"
    repo["c"] = "video"
    assert set(teams.place_agents(nodes, repo)[0].values()) == {"film"}
    nodes["a"] = session("a", "studio")
    assert set(teams.place_agents(nodes, repo)[0].values()) == {"film"}
    del nodes["d"]
    repo["c"] = "remote"
    nodes["a"] = session("a", "/tmp")
    home = teams.place_agents(nodes, repo)[0]
    assert (home["a"], home["b"], home["c"]) == ("leads", "film", "host")
    assert home["a"] == teams.LEAD[0]


def test_lead_sessions_rule_cross_project_single_project_and_unknown():
    lead = session("root", "lead-tool")
    kids = [session("one", "child", "root"), job("j1", "root"), job("j2", "root")]
    nodes = {**{"root": lead}, **{n["id"]: n for n in kids}}
    repo = {"root": "lead-tool", "one": "lead-tool",
            "j1": "alpha-study", "j2": "video-cut"}
    home = teams.place_agents(nodes, repo)[0]
    assert home == {"root": "leads", "one": "lead", "j1": "markets", "j2": "film"}
    repo["j1"] = repo["j2"] = teams.UNKNOWN
    home = teams.place_agents(nodes, repo)[0]
    assert home == {"root": "lead", "one": "lead", "j1": "lead", "j2": "lead"}
    assert teams.place_agents({"root": lead}, repo)[0] == {"root": "lead"}


def lead_with(*repos, lead="lead-tool"):
    """A lead and one queue job per repository; -> (homes of the lead and the jobs, those with no record)."""
    nodes = {"root": session("root", lead), **{"j%d" % i: job("j%d" % i, "root") for i in range(len(repos))}}
    repo = {"root": lead, **{"j%d" % i: r for i, r in enumerate(repos)}}
    unrecorded = set()
    home = teams.place_agents(nodes, repo, unrecorded=unrecorded)[0]
    return [home[k] for k in nodes], unrecorded


def test_one_stray_descendant_does_not_make_a_lead_session():
    home, _ = lead_with(*["video"] * 9, "alpha-study")
    assert home[0] == "film" and home[-1] == "markets"
    assert lead_with("video", "alpha-study")[0][0] == teams.LEAD[0]  # nothing holds most
    assert lead_with(*["video"] * 3, *["alpha-site"] * 2, "studio", "studio")[0][0] == teams.LEAD[0]


def test_a_few_known_descendants_never_speak_for_all():
    home, unrecorded = lead_with("video", *[teams.UNKNOWN] * 9)
    assert home == ["lead", "film"] + ["lead"] * 9
    assert len(unrecorded) == 9 and "j0" not in unrecorded


def test_a_repository_with_no_team_is_known_work_but_renames_no_lead():
    home, unrecorded = lead_with(*["example-repo"] * 3, "video")
    assert home == ["lead", "lead", "lead", "lead", "film"] and not unrecorded
    home, _ = lead_with("example-repo", "other-rig", "video")
    assert home == [teams.LEAD[0], "tail", "tail", "film"]


def test_worktrees_of_one_masked_project_are_one_project():
    root = session("a", "hidden-build-1201")
    root["at"] = ("/home/someone/.sessions/hidden-build-1201", "")
    nodes = {"a": root}
    for i, path in enumerate(("/home/someone/.sessions/hidden-build-1201/wt-one",
                              "/home/someone/.sessions/hidden-build-1201/wt-two")):
        nodes[str(i)] = session(str(i), "child", "a")
        nodes[str(i)]["at"] = (path, "")
    assert teams.place_agents(nodes, dict.fromkeys(nodes, teams.UNKNOWN))[0] == dict.fromkeys(nodes, "research")


def test_every_team_has_one_public_line_and_a_clear_label(monkeypatch):
    import export_public
    import leakcheck
    # The labels say "team" and "Agents"; on a machine with such a login that is a real hit, not what this tests.
    monkeypatch.setattr(leakcheck.getpass, "getuser", lambda: "zq-person")
    keys = {key for key, _label, _rx in teams.GROUPS} | {teams.RESEARCH, teams.NO_TEAM[0]}
    assert keys == set(teams.ABOUT)
    labels = [label for _key, label, _rx in teams.GROUPS] + [teams.TAIL_LABEL, teams.NO_TEAM[1]]
    for text in [*teams.ABOUT.values(), teams.ABOUT_TAIL % 12, *labels]:
        assert "\n" not in text and len(text) <= 110, text
        assert leakcheck.find(text) == [], text
    for label in labels:
        assert label in export_public.ALLOW["team"], label


def test_research_work_is_masked_and_counts_as_projects():
    lead = session("root", "lead-tool")
    kids = [job("a", "root"), job("b", "root")]
    nodes = {"root": lead, "a": kids[0], "b": kids[1]}
    repo = {"root": "lead-tool", "a": "hidden-x", "b": "hidden-y"}
    assert teams.place_agents(nodes, repo)[0]["root"] == "leads"
    repo["b"] = "hidden-x"
    assert teams.place_agents(nodes, repo)[0]["root"] == teams.RESEARCH


def test_folder_evidence_and_queue_precedence():
    nodes = {"swarm:x": job("swarm:x"), "a": session("a", "unknown"),
             "b": job("b", "a", "task-list"), "c": job("c", "a", "wt-example"),
             "d": job("d", folder="wt-example")}
    nodes["d"]["repo"] = "unrelated"
    home, _, how = teams.place_agents(nodes, briefs={"x": {"cwd": "/tmp/remote"}})
    assert home == {"swarm:x": "host", "a": "tail", "b": "tail", "c": "tools", "d": "tools"}
    assert how == {"repository": 3, "none": 1}


def test_research_thresholds_and_names():
    nodes = {}
    for prefix in ("rv-", "land-", "other-"):
        for i in range(150):
            key = f"swarm:{prefix}{i}"
            nodes[key] = job(key)
            nodes[key]["repo"] = "example-hidden"
    for i in range(149):
        nodes[str(i)] = session(str(i), f"other-hidden-{i}")
    with patch.object(teams.ex, "is_neutral_name", lambda s: "hidden" in s):
        home = teams.place_agents(nodes)[0]
        assert Counter(home.values()) == {"research-review": 150, "research-land": 150,
                                          "rp-1": 150, "research": 149}
        nodes["last"] = session("last", "other-hidden-last")
        ranked = teams.place_agents(nodes)[0]
        assert ranked["last"] == ranked["0"] == "rp-1"
        assert ranked["swarm:other-0"] == "rp-2"
    for key, label, _ in teams.GROUPS:
        if key.startswith(("research-", "rp-")):
            assert label in export_public.ALLOW["team"]
            assert not teams.ex.is_neutral_name(label)
            assert not re.fullmatch(r"(?i)research-\d+", label)

