import os
import json
from pathlib import Path
import re
import subprocess
import sys

import pytest


def test_private_build(tmp_path):
    cli = Path(__file__).resolve().parents[1] / "swarmmap.py"
    folder = tmp_path / "logs" / "hidden-orchard"
    folder.mkdir(parents=True)
    records = [dict(type=role, timestamp=f"2023-02-0{i}T12:00:00Z", cwd="/tmp/hidden-orchard",
                    sessionId="secret-session", uuid=str(i), message=dict(role=role, content="hidden dialogue"))
               for i, role in enumerate(["user", "assistant"], 1)]
    (folder / "secret-session.jsonl").write_text("\n".join(map(json.dumps, records)))
    def run(*args):
        return subprocess.run([sys.executable, cli, *args], cwd=tmp_path, text=True, capture_output=True)
    result = run("build", "--from", "logs")
    assert result.returncode == 0, result.stdout + result.stderr
    assert run("check", "out/public").returncode == 0
    data = tmp_path / "out/public/data"
    assert {f.name for f in data.iterdir()} == {"flow.js", "data.js", "work.js", "replay.js"}
    text = "".join(f.read_text() for f in data.iterdir())
    assert all(x not in text for x in ("hidden-orchard", "hidden dialogue", "secret-session", "/tmp/"))
    assert "2023-02-02" in text
    local = run("build", "--from", "logs", "--names")
    assert local.returncode == 0 and "must not be published" in local.stdout
    assert "hidden-orchard" in (tmp_path / "out/local/data/data.js").read_text()


def test_private_labels_are_stable_across_rebuilds(tmp_path):
    cli = Path(__file__).resolve().parents[1] / "swarmmap.py"

    def write(name, day):
        folder = tmp_path / "logs" / ("-tmp-orchard-" + name)
        folder.mkdir(parents=True)
        records = [dict(type=role, timestamp=f"2023-02-{day}T12:00:0{i}Z", cwd="/tmp/orchard-" + name,
                        sessionId=name + "-session", uuid=str(i), message=dict(role=role, content="x"))
                   for i, role in enumerate(["user", "assistant"], 1)]
        (folder / (name + "-session.jsonl")).write_text("\n".join(map(json.dumps, records)))

    write("alpha", "01")
    write("banana", "02")
    (tmp_path / "swarmmap.toml").write_text("""
[sources]
claude_projects = "logs"
[private]
words = ["orchard-alpha", "orchard-banana"]
""")
    env = dict(os.environ, SWARM_MAP_NEUTRAL=str(tmp_path / "neutral.json"))

    def build():
        result = subprocess.run([sys.executable, cli, "build", "--names"], cwd=tmp_path, env=env, text=True,
                                capture_output=True)
        assert result.returncode == 0, result.stdout + result.stderr
        text = (tmp_path / "out/local/data/flow.js").read_text()
        labels = set(re.findall(r"research-\d+ · Feb 02", text))
        assert len(labels) == 1
        return labels.pop()

    before = build()
    (tmp_path / "logs/-tmp-orchard-alpha").rename(tmp_path / "alpha-away")
    assert build() == before
    assert (tmp_path / "neutral.json").is_file()


def test_configured_build_and_leak_report(tmp_path):
    cli = Path(__file__).resolve().parents[1] / "swarmmap.py"
    folder = tmp_path / "logs"
    folder.mkdir()
    (folder / "test.jsonl").write_text(json.dumps({
        "type": "assistant", "timestamp": "2023-02-01T04:00:00Z", "cwd": "/tmp/orchard",
        "message": {"role": "assistant", "content": "never publish this text"},
    }))
    (tmp_path / "swarmmap.toml").write_text("""
events = [{day=2023-02-01, label="Launch"}]
windows = [
    {key="early", label="First", first=2023-02-01, last=2023-02-02},
    {key="late", label="Second", first=2023-02-03, last=2023-02-04}
]
[sources]
claude_projects = "logs"
[[teams]]
key = "internal-name"
label = "Garden"
match = "orchard"
[private]
words = ["orchard"]
regexes = ["classified-[0-9]+"]
""")
    cmd = [sys.executable, cli, "build"]
    result = subprocess.run(cmd, cwd=tmp_path, text=True, capture_output=True)
    assert result.returncode == 0, result.stdout + result.stderr
    page = tmp_path / "out/public"
    text = (page / "data/flow.js").read_text()
    assert "Garden" in text and "Launch" in text and "internal-name" not in text
    assert "orchard" not in text and "never publish" not in text
    assert "First" in text and "Second" in text
    (page / "extra.txt").write_text("classified-73")
    result = subprocess.run([sys.executable, cli, "check", "out/public"], cwd=tmp_path, text=True, capture_output=True)
    assert result.returncode == 1 and "extra.txt:1: name" in result.stdout
    assert "classified-73" not in result.stdout


def test_sample_build(tmp_path):
    cli = Path(__file__).resolve().parents[1] / "swarmmap.py"
    result = subprocess.run([sys.executable, cli, "build", "--sample"], cwd=tmp_path, text=True, capture_output=True)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "agents in" in result.stdout


def test_rebuild_drops_the_old_bundle_and_caches_are_private(tmp_path):
    cli = Path(__file__).resolve().parents[1] / "swarmmap.py"
    stale = tmp_path / "out/public/bundle.html"
    stale.parent.mkdir(parents=True)
    stale.write_text("a withdrawn name")
    result = subprocess.run([sys.executable, cli, "build", "--sample"], cwd=tmp_path, text=True, capture_output=True)
    assert result.returncode == 0, result.stdout + result.stderr
    assert not stale.exists()
    assert (tmp_path / ".cache").stat().st_mode & 0o077 == 0
    assert not list((tmp_path / ".cache").glob("*.json"))


def test_names_build_folder_is_private_before_writing(tmp_path, monkeypatch):
    import public_page
    import swarmmap
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(sys, "argv", ["swarmmap.py", "build", "--sample", "--names"])
    modes = []
    original = public_page.copy_page

    def spy(outdir, source=None, names=False):
        modes.append(os.stat(outdir).st_mode & 0o777)
        original(outdir, source, names)

    monkeypatch.setattr(public_page, "copy_page", spy)
    assert swarmmap.main() == 0
    assert modes == [0o700]
    assert (tmp_path / "out/local").stat().st_mode & 0o777 == 0o700


def test_sample_build_runs_no_git_on_configured_folders(tmp_path):
    cli = Path(__file__).resolve().parents[1] / "swarmmap.py"
    (tmp_path / "projects/app/.git").mkdir(parents=True)
    (tmp_path / "swarmmap.toml").write_text('project_folders = ["%s"]\n' % (tmp_path / "projects"))
    calls = tmp_path / "git-calls"
    fake = tmp_path / "bin/git"
    fake.parent.mkdir()
    fake.write_text('#!/bin/sh\necho "$@" >> "%s"\nexit 1\n' % calls)
    fake.chmod(0o755)
    env = dict(os.environ, PATH="%s%s%s" % (fake.parent, os.pathsep, os.environ["PATH"]),
               TOKEN_STUDY_CSV=str(tmp_path / "local-study.csv"))  # absent: reading it would fail
    result = subprocess.run([sys.executable, cli, "build", "--sample"], cwd=tmp_path, env=env, text=True,
                            capture_output=True)
    assert result.returncode == 0, result.stdout + result.stderr
    assert not calls.exists() or str(tmp_path / "projects") not in calls.read_text(), calls.read_text()


def test_symlinked_cache_and_output_folders_are_refused(tmp_path):
    cli = Path(__file__).resolve().parents[1] / "swarmmap.py"
    for link in (".cache", "out/public", "out"):
        cwd, victim = tmp_path / link.replace("/", "-"), tmp_path / ("victim-" + link.replace("/", "-"))
        cwd.mkdir()
        victim.mkdir()
        victim.chmod(0o755)
        if link.startswith("out/"):
            (cwd / "out").mkdir()
            (cwd / link).symlink_to(victim)
        else:
            (cwd / link).symlink_to(victim)
        result = subprocess.run([sys.executable, cli, "build", "--sample"], cwd=cwd, text=True, capture_output=True)
        assert result.returncode != 0 and "refusing symlinked folder" in result.stderr, result.stdout + result.stderr
        assert victim.stat().st_mode & 0o777 == 0o755
        assert list(victim.iterdir()) == []


def test_symlinked_page_and_design_assets_are_refused(tmp_path, monkeypatch):
    import public_page
    import swarmmap
    victim = tmp_path / "victim"
    victim.mkdir()
    root = tmp_path / "root"
    root.mkdir()
    monkeypatch.setattr(public_page, "ROOT", str(root))
    (root / "map.js").symlink_to(victim)
    with pytest.raises(SystemExit):
        swarmmap._refuse_symlinked_assets()
    (root / "map.js").unlink()
    design = root / "design"
    design.mkdir()
    (design / "leak.css").symlink_to(victim)
    with pytest.raises(SystemExit):
        swarmmap._refuse_symlinked_assets()


def test_empty_claude_projects_source_does_not_scan_cwd(tmp_path):
    cli = Path(__file__).resolve().parents[1] / "swarmmap.py"
    (tmp_path / "swarmmap.toml").write_text('[sources]\nclaude_projects = ""\n')
    result = subprocess.run([sys.executable, cli, "build"], cwd=tmp_path, text=True, capture_output=True)
    assert result.returncode == 2 and "Claude projects directory missing" in result.stderr


def test_bundle_refuses_symlinked_output_and_outside_files(tmp_path):
    cli = Path(__file__).resolve().parents[1] / "swarmmap.py"
    victim = tmp_path / "victim"
    victim.mkdir()
    (victim / "index.html").write_text("<script src=\"secret.js\"></script>")
    (victim / "secret.js").write_text("secret")
    cwd = tmp_path / "linked"
    (cwd / "out").mkdir(parents=True)
    (cwd / "out/public").symlink_to(victim)
    result = subprocess.run([sys.executable, cli, "bundle"], cwd=cwd, text=True, capture_output=True)
    assert result.returncode != 0 and "refusing symlinked folder" in result.stderr
    assert not (victim / "bundle.html").exists()
    (cwd / "out/public").unlink()
    page = cwd / "out/public"
    page.mkdir()
    (page / "index.html").write_text('<script src="%s"></script>' % (victim / "secret.js"))
    result = subprocess.run([sys.executable, cli, "bundle"], cwd=cwd, text=True, capture_output=True)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "secret" not in (page / "bundle.html").read_text().replace("<script>\n\n</script>", "")
    (page / "index.html").unlink()
    (page / "index.html").symlink_to(victim / "secret.js")
    result = subprocess.run([sys.executable, cli, "bundle"], cwd=cwd, text=True, capture_output=True)
    assert result.returncode != 0 and "refusing symlinked asset" in result.stderr


def test_bundle_escapes_case_insensitive_closing_tags(tmp_path):
    import swarmmap
    page = tmp_path / "page"
    page.mkdir()
    (page / "index.html").write_text('<link rel="stylesheet" href="a.css"><script src="a.js"></script></body>')
    (page / "a.css").write_text("/* </STYLE> */")
    (page / "a.js").write_text('var x = "</SCRIPT>";')
    assert swarmmap.bundle(page) == 0
    out = (page / "bundle.html").read_text()
    assert "</STYLE" not in out and "</SCRIPT" not in out
    assert "<\\/STYLE>" in out and "<\\/SCRIPT>" in out


def test_failed_leak_check_leaves_no_public_output(tmp_path):
    cli = Path(__file__).resolve().parents[1] / "swarmmap.py"
    folder = tmp_path / "logs"
    folder.mkdir()
    (folder / "test.jsonl").write_text(json.dumps({
        "type": "assistant", "timestamp": "2023-02-01T04:00:00Z", "cwd": "/tmp/orchard",
        "message": {"role": "assistant", "content": "never publish this text"},
    }))
    config = """
windows = [
    {key="early", label="%s", first=2023-02-01, last=2023-02-02},
    {key="late", label="Second", first=2023-02-03, last=2023-02-04}
]
[sources]
claude_projects = "logs"
[[teams]]
key = "garden"
label = "Garden"
match = "orchard"
[private]
words = ["orchard"]
"""
    (tmp_path / "swarmmap.toml").write_text(config % "orchard First")
    result = subprocess.run([sys.executable, cli, "build"], cwd=tmp_path, text=True, capture_output=True)
    assert result.returncode == 1 and "orchard" not in result.stdout + result.stderr
    assert not (tmp_path / "out/public").exists()
    (tmp_path / "swarmmap.toml").write_text(config % "First")
    assert subprocess.run([sys.executable, cli, "build"], cwd=tmp_path, text=True,
                          capture_output=True).returncode == 0
    with open(tmp_path / "out/public/data/work.js", "a", encoding="utf-8") as fh:
        fh.write("\norchard\n")
    result = subprocess.run([sys.executable, cli, "bundle"], cwd=tmp_path, text=True, capture_output=True)
    assert result.returncode == 1 and "orchard" not in result.stdout + result.stderr
    assert not (tmp_path / "out/public").exists()
