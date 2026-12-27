import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import extract  # noqa: E402
import sample  # noqa: E402


def test_sample_tree_extracts_agents_and_parent_links(tmp_path):
    projects = sample.write(str(tmp_path / "projects"))
    (tmp_path / "swarm").mkdir()
    paths = {"home": str(tmp_path), "swarm": str(tmp_path / "swarm"), "claude_projects": projects,
             "codex_sessions": str(tmp_path / "codex"), "codex_archived": "", "bus_db": str(tmp_path / "bus.sqlite"),
             "cache": str(tmp_path / ".cache" / "transcripts.json")}
    data, _meta = extract.extract(paths, as_of=sample.AS_OF)
    counts = {row["key"]: sum(row["counts"]) for row in data["instructions"]["rows"]}
    assert counts["claude_you_desktop"] == len(sample.LEADS)
    assert counts["claude_unclassified"] == 0
    assert data["total"] > 20
    assert any(kind == 0 for *_rest, kind, _day in data["edges"])
