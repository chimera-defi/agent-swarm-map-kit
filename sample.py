#!/usr/bin/env python3
"""Made-up Claude Code log tree, for trying the kit without real logs.

write(dir) lays out dir/<encoded cwd>/<session>.jsonl for lead sessions and
dir/<encoded cwd>/<session>/subagents/agent-<id>.jsonl for their subagents: the layout
extract.py reads from ~/.claude/projects. Every name is invented and the seed is fixed,
so the same call always writes the same files.

Usage: python sample.py OUTDIR
"""
import json
import os
import random
import sys
import uuid
from datetime import datetime, timedelta, timezone
from itertools import zip_longest

SEED = 20261102
START = datetime(2026, 11, 30, 9, 0, tzinfo=timezone.utc)
PROJECTS = {  # cwd -> lead session names; peers in a list message each other in turn
    "/workspace/atlas-lab": ["map-tiles", "grid-tests", "sensor-fit", "route-notes", "legend-copy", "cache-audit"],
    "/workspace/harbor-notes": ["tide-table", "dock-copy", "buoy-feed", "pier-index", "chart-q"],
    "/workspace/quill-tools": ["lint-rules", "snippet-kit", "theme-pass", "docs-sweep", "token-map", "pipe-check"],
}
# One lead per day, alternating projects. Freeze the replay just after the final day.
LEADS = [name for group in zip_longest(*PROJECTS.values()) for name in group if name]
AS_OF = (START + timedelta(days=len(LEADS))).strftime("%Y-%m-%dT%H:%M:%SZ")
TASKS = [
    "Look over the open items in the notes folder and list what is blocked.",
    "Check the sample feed for gaps and write a short summary of what is missing.",
    "Tidy the naming in the helpers module and keep the public names as they are.",
    "Run the quick checks and report only the failures, with the file and line.",
    "Draft the changelog entry for this week's fixes and keep it to five lines.",
]
PEER_NOTES = [
    "Cache keys look stale after the rename; can you confirm before I touch the loader?",
    "Sending the two open questions from the review; the third one is already answered.",
    "Finished the first pass on the index. The remaining rows need your call.",
]
BRIEFS = [
    "Survey the cache directory and name the keys that no code reads any more.",
    "Find every place that still calls the old parser and list them with paths.",
    "Read the tide sample and report the first gap longer than one hour.",
]
FILES = ["notes/plan.md", "src/loader.py", "src/index.py", "tests/test_index.py", "docs/guide.md"]


def _uid(rng):
    return str(uuid.UUID(int=rng.getrandbits(128)))


def _iso(ts):
    return ts.strftime("%Y-%m-%dT%H:%M:%S.000Z")


def _record(rng, sid, cwd, ts, sidechain=False, **body):
    return dict(parentUuid=None, isSidechain=sidechain, sessionId=sid, cwd=cwd, uuid=_uid(rng),
                timestamp=_iso(ts), **body)


def _assistant(rng, sid, cwd, ts, sidechain, *blocks):
    model = rng.choice(["claude-sonnet-4-5", "claude-sonnet-4-5", "claude-opus-4-1"])
    usage = {"input_tokens": rng.randint(40, 400), "cache_read_input_tokens": rng.randint(800, 6000),
             "cache_creation_input_tokens": rng.randint(100, 900), "output_tokens": rng.randint(30, 450)}
    return _record(rng, sid, cwd, ts, sidechain, type="assistant",
                   message={"id": "msg_" + _uid(rng), "role": "assistant", "model": model,
                            "content": list(blocks), "usage": usage})


def _text(text):
    return {"type": "text", "text": text}


def _tool(rng, name, inp):
    return {"type": "tool_use", "id": "toolu_" + rng.getrandbits(64).to_bytes(8, "big").hex(), "name": name, "input": inp}


def _user(rng, sid, cwd, ts, sidechain, text):
    return _record(rng, sid, cwd, ts, sidechain, type="user", message={"role": "user", "content": text})


def _subagents(rng, rows_dir, sid, cwd, ts):
    """Each subagent is its own transcript under the lead's session folder; returns the time it ended."""
    end = ts
    for _ in range(rng.randint(1, 3)):
        agent = "agent-" + rng.getrandbits(64).to_bytes(8, "big").hex()
        t = ts + timedelta(seconds=rng.randint(30, 240))
        rows = [_user(rng, sid, cwd, t, True, rng.choice(BRIEFS))]
        for _ in range(rng.randint(2, 5)):
            t += timedelta(seconds=rng.randint(10, 120))
            name = rng.choice(["Read", "Grep", "Bash"])
            inp = {"command": "ls -la notes"} if name == "Bash" else {"file_path": rng.choice(FILES)}
            if name == "Grep":
                inp = {"pattern": "TODO", "path": "src"}
            rows.append(_assistant(rng, sid, cwd, t, True, _tool(rng, name, inp)))
        t += timedelta(seconds=rng.randint(10, 60))
        rows.append(_assistant(rng, sid, cwd, t, True, _text("Done. Three rows need a look; details are in the notes.")))
        path = os.path.join(rows_dir, sid, "subagents", agent + ".jsonl")
        _dump(path, rows)
        end = max(end, t)
    return end


def _dump(path, rows):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w") as fh:
        for row in rows:
            fh.write(json.dumps(row, separators=(",", ":")) + "\n")


def write(outdir):
    rng = random.Random(SEED)
    os.makedirs(outdir, exist_ok=True)
    peer_rows = {}  # lead name -> rows that a peer's message puts in that lead's transcript
    all_sids = {name: _uid(rng) for names in PROJECTS.values() for name in names}
    sessions, paths = {}, {}
    for cwd, names in PROJECTS.items():
        proj = os.path.join(outdir, cwd.replace("/", "-"))
        for i, name in enumerate(names):
            sid = all_sids[name]
            ts = START + timedelta(days=LEADS.index(name), hours=rng.randint(0, 8), minutes=rng.randint(0, 59))
            rows = list(peer_rows.pop(name, []))
            rows.append(_record(rng, sid, cwd, ts, type="user", entrypoint="claude-desktop", origin={"kind": "human"},
                                message={"role": "user", "content": rng.choice(TASKS)}))
            ts += timedelta(seconds=rng.randint(20, 300))
            rows.append(_assistant(rng, sid, cwd, ts, False, _tool(rng, "Agent", {"description": "survey", "subagent_type": "builder"})))
            ts = _subagents(rng, proj, sid, cwd, ts)
            ts += timedelta(seconds=rng.randint(20, 120))
            rows.append(_assistant(rng, sid, cwd, ts, False, _tool(rng, "Read", {"file_path": rng.choice(FILES)})))
            ts += timedelta(seconds=rng.randint(20, 120))
            target = names[(i + 1) % len(names)]
            note = rng.choice(PEER_NOTES)
            rows.append(_assistant(rng, sid, cwd, ts, False, _tool(rng, "Bash", {"command": 'crss send %s "%s"' % (target, note)})))
            target_cwd = next(c for c, ns in PROJECTS.items() if target in ns)
            peer_rows.setdefault(target, []).append(
                _record(rng, all_sids[target], target_cwd, ts + timedelta(seconds=5), type="user", entrypoint="cli",
                        origin={"kind": "peer", "name": name, "fromSession": sid}, message={"role": "user", "content": note}))
            ts += timedelta(seconds=rng.randint(60, 600))
            rows.append(_assistant(rng, sid, cwd, ts, False, _text("Done with the pass. Left the open questions for the owner.")))
            sessions[name] = (sid, cwd, ts, rows)
            paths[name] = os.path.join(proj, sid + ".jsonl")
    # a few messages across projects so team-to-team threads exist too
    projects = list(PROJECTS.items())
    for k, (cwd, names) in enumerate(projects):
        src_name, dst_name = names[-2], projects[(k + 1) % len(projects)][1][-2]
        src_sid, src_cwd, src_ts, src_rows = sessions[src_name]
        dst_sid, dst_cwd, dst_ts, dst_rows = sessions[dst_name]
        ts = max(src_ts, dst_ts) + timedelta(seconds=120)
        note = rng.choice(PEER_NOTES)
        src_rows.append(_assistant(rng, src_sid, src_cwd, ts, False, _tool(rng, "Bash", {"command": 'crss send %s "%s"' % (dst_name, note)})))
        dst_rows.append(_record(rng, dst_sid, dst_cwd, ts + timedelta(seconds=5), type="user", entrypoint="cli",
                                origin={"kind": "peer", "name": src_name, "fromSession": src_sid},
                                message={"role": "user", "content": note}))
    for name, (sid, cwd, _ts, rows) in sessions.items():
        _dump(paths[name], rows)
    return outdir

if __name__ == "__main__":
    write(sys.argv[1])
