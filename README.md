# Agent swarm map

Paste this into Claude Code:

> Clone https://github.com/chimera-defi/agent-swarm-map-kit, read its CLAUDE.md, and build a map of my agents.

It reads your Claude Code logs on your own machine and draws your agents: who started whom, who wrote to whom, and how that changed over time.

See one built this way: [the Chimeric Labs swarm map](https://chimericlabs.xyz/research/agent-swarm-map/).

## By hand

You need macOS or Linux, [uv](https://docs.astral.sh/uv/) and a browser.

```sh
git clone https://github.com/chimera-defi/agent-swarm-map-kit
cd agent-swarm-map-kit
uv run swarmmap.py build --sample   # made-up data, reads none of your logs
uv run swarmmap.py open
uv run swarmmap.py build            # your logs, from ~/.claude/projects
uv run swarmmap.py open
```

Logs somewhere else: `uv run swarmmap.py build --from DIR`.

To get one self-contained page with every stylesheet, script and data file
inlined (no external requests), run `uv run swarmmap.py bundle` after `build`.
It writes `out/public/bundle.html`.

## What is in the output

`build` writes `out/public/`. It masks project and session names and leaves out prompts, messages and file paths, then runs a leak check and fails if the check finds something.

The words you type into `swarmmap.toml` as team labels, party labels and event labels do appear, as do repository names you list under `[publish]`. Read them before you share anything.

`build --names` keeps real names, writes to `out/local/` and is for your eyes only.

The leak check matches known shapes (home paths, email and IP addresses, keys, money amounts, this machine's host and user name) and the words you list under `[private]`. It cannot know a client's name you never told it.

## What it reads and keeps

`build` reads your logs and the optional sources you set. To name repositories it also runs read-only `git` commands (no network) in the folders your logs name and in any `project_folders` you list. `--sample` does neither.

It keeps a cache in `.cache/`, readable only by you. The cache holds log paths and session names; delete the folder whenever you like. Each build replaces its output folder.

## Settings

Copy `swarmmap.example.toml` to `swarmmap.toml`. It sets teams, extra words to mask, and optional sources: Codex logs, a message-bus database and a job-queue folder. None is required.

## Tests

```sh
uv run --with pytest python -m pytest -q tests
```

MIT licence.
