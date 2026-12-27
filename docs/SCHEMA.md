# Agent swarm map data

Run `uv run swarmmap.py build` from the kit directory. Claude Code projects default to
`~/.claude/projects`. Use `--from DIR` to override the directory. Copy
`swarmmap.example.toml` to `swarmmap.toml` to set optional sources and labels.
Codex sessions are JSONL trees. A bus database has a SQLite coordination_messages table
with sender, recipient, created_at, summary and optionally kind. A queue folder can
contain STATUS.tsv, telemetry.db and briefs. The optional session listing command
is detected when configured. The extractor also recognizes direct session sends
and queue submissions in logs.

The four script files under `out/public/data/` can be loaded from a local page.
Run `uv run swarmmap.py check out/public` to scan again. The exporter replaces
session names and unlisted repositories with numbered labels. Choose public team,
party, event and window labels. Keep the transcript cache and config private.
`build --names` writes real names under `out/local/`. Do not publish that folder.
`open` opens the public index if installed or prints the data directory.

## data.js

The extractor holds the following structure in memory. The file contains
as_of, split, weeks, months, instructions, compare, first and top.

```
{
 "as_of": "ISO-8601 UTC",
 "families": ["claude","codex","swarm","bus","other"],            // "swarm" = queue jobs; no node is "bus" or "other"
 "sources": [{"key","label","counted","skipped","note"}],         // one per source; "swarm-log" = queue jobs older than telemetry
 "nodes": [[family_i, parent_i, swarm_i, epoch_s, weight, x, y, label_i, project_i]],
                                                                  // parent_i -1 = root; weight = messages/turns
                                                                  // x,y = force layout, stdlib only; label_i/project_i index labels/projects
 "edges": [[a_i, b_i, n, kind, day_epoch]],                       // kind 0 parent (a=child, b=parent), 1 messages, 2 named session
 "swarms": [{"label","family","size","separate_runs":bool,"bucket":bool}],  // largest first; bucket = runs with no real parent, not a lead swarm
 "operator": [node_i],                                            // named sessions running at run time, not where your instructions went
 "weeks": [{"monday":"YYYY-MM-DD","count":n,"complete":bool,"so_far":bool}],    // Mon-Sun, UTC
 "months": [{"month":"YYYY-MM","agents":n,"swarms":n,"alone":n,"parented":n,
             "bus":n,"crss":n,"direct":n,                         // the channel numbers of flow.js, per month
             "messages":n,                                        // their sum; a crss send that left a copy on the bus counts once
             "linked":n}],                                        // messages with both ends known, so a line on the map
 "instructions": {"months":["YYYY-MM"],"rows":[{"key","label","counts":[n],"relayed"?}],
                  "match":[{"key","label","counts":[n]}],"limits":[str]},
 "usage": {"split":"YYYY-MM-DD","periods":[{"key":"all"|"before"|"from","label","agents":n,
           "by_project","by_lead","by_bucket","by_family":[{"label","count"}]}]},   // top 10 each; only COUNTS.md shows them
 "compare": {"daily": {"days":["YYYY-MM-DD"],               // the days of both windows, up to as_of: the first picture
                       "claude","codex","queue":[n],         // runs and jobs by the day they started
                       "bus_automated","bus_other":[n]},     // bus messages from scripts and timers, and from all other senders
             "windows":[{"key":"before"|"after","label","from","to","days"}],       // 12-05..14 and 12-15..24, everywhere the same
             "swarm_from":"YYYY-MM-DD",                           // first full day of telemetry
             "rows":[{"key","label","unit"?,"before":cell,"after":cell}],
             "to_date":{"attempts_unusable"|"review_share": cell}, // same queue shares, up to as_of instead of the fixed window end
             "takeaways":[str]},                                  // from rows, halves rounded to even as in the page's table; only COUNTS.md shows them
 "labels": [str], "projects": [str], "split": "YYYY-MM-DD",
 "total": n,                                                      // == nodes.length
 "first": "YYYY-MM-DD",                                           // the first dated agent
 "top": {"all"|"before"|"after": {"swarms":[[label,n] x12],       // the largest swarms of the period
                                  "batches":n,"batched":n,        // batches without a lead, and their agents
                                  "largest":[[label,n] x3]}}      // the largest batches
}
```

A `compare` cell is `{"n","days","per_day","low","high","mean"}`. `per_day` is a typical day: the median of the window's full UTC days, with the quartiles in `low` and `high`; `mean` is the total over all days. Rows measured as a share have `{"percent","n"}` or `{"percent","hours"}` instead: `jobs_unusable` counts jobs, `attempts_unusable` counts every try, `review_share` and `landing_share` are shares of the hours of all tries. `null` = no record.

## flow.js

Count arrays follow the periods in order, all records then the earlier and later windows.
By default the first half includes the middle day when the number of days is odd.
A single day leaves the second window empty.

```
{
 "as_of", "periods": [{"key":"all"|"before"|"after","label"}],
 "you": {"label","you":[n,n,n],"clicked":[n,n,n],"unknown":[n,n,n]},   // unknown = terminal turns with no sender mark
 "kinds": [{"key","label","models":[str]}],                            // up to 3 models, most used first; [] = not recorded
 "cells": [[team, kind, job, [n,n,n], repo]],                          // every agent once; the map's dots come from here
 "views": [{"key":"team"|"kind"|"job"|"repo","label",
            "nodes":[{"key","label","agents":[n,n,n],                  // each view adds up to the fleet total
                      "swarms":[[[label,n,{job:count},first,last]] x3], // five largest runs per group and period. Job keys as in cells (x-* = not recorded), first and last agent dates YYYY-MM-DD in that slice
                      "you":[n,n,n],"clicked":[n,n,n],"unknown":[n,n,n],
                      "work":[{"key","label","n":[n,n,n]}],                    // Lead sessions node: descendant teams that did the work
                      "unrecorded":[n,n,n],                                       // team view: agents here with their lead, no record of own work
                      "about":"one line",                                         // team view: what the team is (teams.ABOUT)
                      "channels":{key:{"out":[n,n,n],"in":[n,n,n],"parts":{server:[n,n,n]}}}}],   // out = node -> channel; missing = none counted
            "unplaced":{key:{"out","in","parts"}},                     // what this view can give to no single node
            "pairs":[{"a","b","n":[n,n,n]}]}],                         // messages between two nodes, both ways; the busiest only
 "inside": [{"label","agents":n,                                       // the six biggest teams, folds and catch-alls left out
             "swarms":[[label,n,[n x6]]],                              // up to 5 largest; agents per colour: lead, subagent, script, Codex, DeepSeek job, other job
             "periods":[{"agents":n,"swarms":[[label,n,[n x6]]]}]}],   // the same per period, in the order of periods; the fields above are the "all" period
 "channels": [{"key","label","unit","out_label","in_label",
               "n":[n,n,n],                                            // the channel's one number: use this one
               "out","in",                                             // totals per direction
               "outside":[{"label","out"?,"in"?}]}],                   // ends that are not agents
 "surfaces": [{"key","label","what","unit","n":[n,n|null,n|null],"since"}],   // every way work and messages move; null = its log had not begun
 "timeline": [{"date":"YYYY-MM-DD","label"}],                          // UTC
 "tokens": {"periods":[{"key":"before"|"after"|"recent","label",
                        "top10","top20",                               // % of tokens in the 10 and 20 biggest sessions
                        "reread",                                      // % of unweighted tokens that were read again from the cache
                        "by_type","by_role","by_model","by_team",      // [{"label","percent"}], largest first
                       }],
            "unknown":n},                                              // requests of a model with no known weight, left at zero
                                                                       // by_role, by_model, by_team list the same names in every period
 "notes": [str]
}
```

## work.js

Each section holds a title, count statistics and tables. Queue and bus counts
can be zero. Git history is read from configured project folders.

## replay.js

A job is one brief with its retries, an attempt is one try. "Usable" is the queue's own test: a review wrote a verdict line, a scan that or its named report; any other job left commits, a moved branch, a change made in place, its report, or two smaller jobs in its place. "Ran, nothing to show" finished without any of that. The map counts jobs that finished ok at least once and older jobs from the queue log; so jobs here, minus those never marked done, plus the older ones, is the map's number.
"Landed" is a row in the queue's `lands` table by the as-of time, and a floor: for a usable build without one, git is asked whether its commit is on the default branch.
Code counts source lines that landed on the default branch, each commit once, by the model the commit names.

## Rules for all files

- No message text, brief text, absolute or home paths, addresses, holdings or money. Labels are session, repository, mailbox and script names.
- Names that match your `[private]` words or regexes are written as `research-N` in every file (map in `~/.local/share/agent-swarm-map/neutral.json`, or `SWARM_MAP_NEUTRAL`, shared by every worktree); `extract.publish` does it for every file it writes. So are the names of sessions, folders and jobs that worked below such a folder or in such a repository (`extract.mask_places`).
- A node is one agent. Week counts plus undated nodes add up to `total` (`sources[].note` says how many are undated).
- A record copied into a resumed or forked transcript counts once. Claude Code logs each command a REPL script ran as a record of its own: those count, dated at the script's start, and the script's text is read only when it has none.
- Lines that came in with a repository merged whole (a history with its own first commit) are moved code, not code written here.
- Message lines (edge kind 1) join two agents when exactly one session answers to each name at that moment, or when the text was delivered to one session. A script's name never draws a line, and a bus row that copies a `crss send` is not drawn twice.
- Parent links: a review `rvN-<id>` is a child of job `<id>`; another queue job is a child of the session named in telemetry `jobs.caller`. A caller counts only when it names a job or a session the session list names; a folder name alone never does. An unmatched caller becomes the label of a bucket.
- Usage by lead session counts each agent under the root of its parent chain.
- Instructions are turns per month, by the marks in the transcript. A terminal turn is an agent's when it matches a mirrored or recent session send of the same text, or opens the way timers, briefs and signed messages open; what is left is "cannot say", never you.

## data/replay.js (window.REPLAY), read by replay.html

No names: agents and groups are numbers. Every page dates a run, job or attempt by one rule, the UTC day it
started (a queue job: its first attempt), so the replay's starts per day are the article's. `days` UTC dates from the first record; `teams`, `kinds` labels as in flow.js.
`ensembles[g]` team of group g (a lead session or job and all it started). `agents` rows [first day, days after it
still open, group, team, kind]. `links` rows [day, group a, group b, messages]. `usage` rows [day, provider, tokens]
and `study` {to, partial} are read by `token_study.py` from the CSV that `TOKEN_STUDY_CSV` names; without it both are
empty. The sample build ignores it. The public export reads the study again.

`unlinked` is one letter per group: `.` it has a message line; `s` a queue job whose caller field names a session
the session list knew by that name then, with no line for it; `d` independent by design (an arena exam, or a `claude -p` /
`codex exec` run); `n` sender not recorded (a queue job with no caller); `u` unknown. `starts` rows [day,
starter's group, group] are the recorded callers of the `s` groups: draw them unlike a message. No starter is inferred.
The public file has neither (per group they add over 5% to it), only `unlinked_totals`: {class: [groups, agents]}.
