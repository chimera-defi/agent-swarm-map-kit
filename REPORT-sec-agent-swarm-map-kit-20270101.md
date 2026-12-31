# Security pass — swarmmap.py, tests/test_cli.py, leakcheck.py

## Findings reproduced

1. **PEM/PGP private key blocks were missed** (`leakcheck.py` `private-key` rule).
   The rule added in `58a4fe8` only allowed one word before `PRIVATE KEY`,
   so `-----BEGIN PGP PRIVATE KEY BLOCK-----` (and `-----BEGIN PRIVATE KEY BLOCK-----`)
   returned no hits. Fixed by allowing extra words and an optional `BLOCK`.

2. **JSON `\/`-escaped home paths were missed** (`leakcheck.py` `_alt`).
   `{"cwd":"\/home\/alice\/proj"}` returned no hits because `_alt` decoded only
   `\uXXXX` escapes. Fixed by also decoding `\/` to `/` before rule matching.
   (Name/label checks use the same decoded text.)

## Commit

- `ff6f60c` — Leak check: catch PGP key blocks and escaped-slash JSON paths
  (`leakcheck.py`, `tests/test_leakcheck.py`)

## Commands that prove it

- Before fix, via `uv run --frozen python`:
  - `leakcheck.check_text("-----BEGIN PGP PRIVATE KEY BLOCK-----")` -> `[]`
  - `leakcheck.check_text('{"cwd":"\\/home\\/alice\\/proj"}')` -> `[]`
  - `leakcheck.check_text("-----BEGIN CERTIFICATE-----")` -> `[]` (unchanged)
- After fix:
  - `-----BEGIN PGP PRIVATE KEY BLOCK-----` -> `['private-key']`
  - `{"cwd":"\/home\/alice\/proj"}` -> `['home-path']`
  - `-----BEGIN CERTIFICATE-----` -> `[]`
- End to end sample build + bundle + check (in a temp dir):
  `uv run --frozen python swarmmap.py build --sample` then `bundle` then `check out/public` -> exit 0.
- Test run: `uv run --frozen python tests/test_leakcheck.py` ran 6 unittest cases;
  4 passed, 2 (`test_each_planted_leak_fails_and_is_not_echoed`,
  `test_replay_output_is_covered`) fail only because pytest's `tests/conftest.py`
  autouse fixture is not loaded when running the file directly; both need
  `extract.PRIVATE = [re.compile("hidden")]`, which I verified restores the
  `name` hit. pytest is not installed in this checkout's venv and `uvx --offline`
  has no cached pytest, and `boxrun` is not present on this host, so the new test
  function `test_pgp_key_blocks_and_escaped_slash_paths_are_caught` was not run
  through pytest; its exact assertions were run directly with the commands above.
  The targeted pytest command I would run is:
  `uv run --frozen python -m pytest tests/test_leakcheck.py -q -p no:cacheprovider`.

## Not covered / left

- Only the three listed files were reviewed; other modules were not audited.
- No flaws reproduced in `swarmmap.py` or `tests/test_cli.py`; no changes made there.
- Did not add broader secret-shape rules (e.g. `token` keys, Stripe `sk_live_`)
  since those are new checks outside the changed rules.
- Full test suite was not run (pytest unavailable locally; no boxrun here).
