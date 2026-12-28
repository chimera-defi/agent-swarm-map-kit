# Build a map of this person's agents

Everything runs locally with `uv`, from the repository root. Do not send log contents anywhere.

1. **Try the sample.** `uv run swarmmap.py build --sample && uv run swarmmap.py open`. This proves the setup works before any real log is read.
2. **Name the teams.** List the folders in `~/.claude/projects` (each is a working directory with `/` written as `-`). Group them into a few teams, copy `swarmmap.example.toml` to `swarmmap.toml`, and write one `[[teams]]` entry each: a short `key`, a `label`, and a `match` regex tested on the session name, then the folder, in lowercase. First match wins. Labels appear in the output, so make them generic ("Website", not a client's name) and show them to the person.
3. **List private words.** Ask the person for names that must never appear (their own, company, clients, unreleased projects) and put them under `[private]` `words`. Add optional sources under `[sources]` only if they have them.
4. **Build.** `uv run swarmmap.py build`. If it exits non-zero it names the file and rule. Fix the setting that let the text through; do not edit the output or weaken `leakcheck.py`.
5. **Check the output yourself.** `uv run swarmmap.py check out/public`, then read the strings in `out/public/data/*.js` and search them for the person's name, project folder names and anything from step 3. The leak check ignores login and host name matches on lines that match a shipped page or design CSS line after trimming whitespace. Tell them every label that will be visible.
6. **Show it.** `uv run swarmmap.py open`.
7. **Publish only if they ask.** Publish from `out/public/` only, never `out/local/`, as a private artifact first, and let them decide who sees it. A Claude artifact is one self-contained HTML file, so relative CSS, JS and data files will not load there: run `uv run swarmmap.py bundle` after `build` and publish `out/public/bundle.html`, which inlines every stylesheet, script and data file and needs no external requests to render. Check it with `uv run swarmmap.py check out/public` first.
