"""Which team and which repository each agent worked for, from the names and folders on record."""
import os
import re
from collections import Counter, defaultdict

import extract as ex
from repos import NONE, UNKNOWN, chain

RESEARCH = "research"  # every name extract.py would mask
NO_TEAM = ("queue", "Queued jobs, project not recorded")
TAIL_LABEL = "Other small projects"
NO_REPO = ("home", "No repository: home and session folders")
# First match wins, on the lead session's name, then on its folder.
MATCHES = [(t["key"], t["label"], re.compile(t["match"], re.I)) for t in ex.config.SETTINGS["teams"]]
MIN_TEAM = 150
# A lead session is one where no project holds more than this share of the descendants with known work
# (measured on the first fleet this map was drawn for).
MOST = 0.5
OTHER = "other:"  # project token of a repository that matches no team
# Letters give the size order in this snapshot. Never "research-N": the masked names use that form.
RANKS = [f"rp-{i}" for i in range(1, 11)]
RESEARCH_LABELS = {"research-review": "Research reviews", "research-land": "Research branch integration",
                   **{key: "Research project " + chr(64 + i) for i, key in enumerate(RANKS, 1)}}
LEAD = ("leads", "Lead sessions", None)
GROUPS = MATCHES + [LEAD] + [(key, label, None) for key, label in RESEARCH_LABELS.items()]

# Optional descriptions: configured teams may set an "about" line; the rest are generic.
ABOUT = {t["key"]: t.get("about") or "Agents counted under the team %s." % t["label"] for t in ex.config.SETTINGS["teams"]}
ABOUT.update({
    LEAD[0]: "Sessions whose agents worked on several projects, none holding more than half.",
    "research-review": "Automatic reviews of research work; the projects are not named.",
    "research-land": "Jobs that merge research branches.",
    **{key: "One research project whose name is not public. Letters go by size." for key in RANKS},
    RESEARCH: "Smaller research projects whose names are not public.",
    NO_TEAM[0]: "Jobs from the queue with no record of which project they were for.",
})
ABOUT_TAIL = "Work too small to list by itself, under %d session names."

def group_of(*names):
    """Team key for a lead session (name, folder), a repository or a mailbox name; "" = no rule."""
    for name in names:
        name = (name or "").lower()
        for key, _label, rx in MATCHES:
            if rx.search(name):
                return key
        if any(ex.is_neutral_name(part) for part in name.split("/")):
            return RESEARCH
    return ""


def _fallback(name):
    key = group_of(name)
    if key and key != "general":
        return key
    return ""


def _research_project(name, root):
    """Prefer a masked repository. Otherwise group related work folders by
    their shortest masked prefix, keeping folder families apart from repos."""
    if ex.is_neutral_name(name):
        return ("repo", name)
    folder = root.get("folder") or root.get("at", ("",))[0]
    for part in folder.lower().split("/"):
        if ex.is_neutral_name(part):
            words = re.split(r"[-_.]", part)
            for end in range(1, len(words) + 1):
                prefix = "-".join(words[:end])
                if ex.is_neutral_name(prefix):
                    return ("folder", prefix)
    return None


def _split_research(nodes, repo, home, leads):
    """Use queue IDs before masking, never the description or the brief's prose."""
    projects, by_type = defaultdict(list), defaultdict(list)
    for nid, key in home.items():
        if key != RESEARCH:
            continue
        n = nodes[nid]
        kind = ex.named(nid.partition(":")[2]) if n["family"] == "swarm" else ""
        if kind in ("review", "land"):
            by_type["research-" + kind].append(nid)
        elif project := _research_project(repo[nid], leads[nid]):
            projects[project].append(nid)
    largest = sorted(projects, key=lambda name: (-len(projects[name]), name))
    for key, name in zip(RANKS, largest):
        if len(projects[name]) >= MIN_TEAM:
            home.update(dict.fromkeys(projects[name], key))
    for key, ids in by_type.items():
        if len(ids) >= MIN_TEAM:
            home.update(dict.fromkeys(ids, key))


def _job_team(n, briefs):
    brief = ex.find_brief(briefs or {}, n["id"].partition(":")[2])
    cwd = os.path.basename(brief.get("cwd", "").rstrip("/"))
    for folder in (n.get("folder"), cwd):
        if folder:
            key = _fallback(folder)
            if key:
                return key
    return ""


def _project_token(key, name):
    """The project behind a team key: a masked folder counts once per name, not once per worktree."""
    if key != RESEARCH:
        return key
    for part in name.lower().split("/"):
        if ex.is_neutral_name(part):
            words = re.split(r"[-_.]", part)
            return "research:" + next(("-".join(words[:end]) for end in range(1, len(words) + 1)
                                       if ex.is_neutral_name("-".join(words[:end]))), part)
    return "research:" + name


def _own_work(nid, n, root, repo, briefs):
    """-> (team, project token) for one agent's own recorded work, ("", "") where it is unknown.

    A masked repository keeps a token per repository so two research projects stay apart, while the team
    remains RESEARCH. A repository that matches no team is a project too, in the team "tail". Folders only
    count when they lie outside the lead session's own project or session folder; an absent record is
    never filled in from the lead."""
    r = repo.get(nid)
    folder = n.get("folder") or (n.get("at")[0] if "at" in n else "")
    if r not in (NONE, UNKNOWN):
        key = _fallback(r)
        if key and key != "general":
            return key, ("research:" + r if key == RESEARCH else key)
    if n.get("family") == "swarm":
        key = _job_team(n, briefs)
        if key:
            return key, _project_token(key, folder)
    root_folder = root.get("folder") or (root.get("at")[0] if "at" in root else "")
    # Everything below the lead's own project folder is the lead's own.
    inside = root_folder.count("/") >= 4 and folder.startswith(root_folder + "/")
    if folder and folder != root_folder and not inside:
        key = _fallback(folder)
        if key and key != "general":
            return key, _project_token(key, folder)
    if r not in (NONE, UNKNOWN) and not group_of(r):
        return "tail", OTHER + r
    return "", ""


def _most(works, total):
    """-> the project that holds most of the known work, LEAD when none does, "" when the record is too thin:
    known work must itself cover most of the descendants, so that a few of them never speak for all."""
    known = sum(works.values())
    if not known or known * 2 <= total:
        return ""
    token, count = works.most_common(1)[0]
    return token if count > known * MOST else LEAD[0]


def _lead_team(root, folder, repo, votes, works=None, total=0):
    token = _most(works or Counter(), total)
    if token == LEAD[0]:
        return token
    if token and not token.startswith(OTHER):  # a smaller project never renames a lead
        return RESEARCH if token.startswith("research:") else token
    key = group_of(root["label"], folder)
    if key not in ("", "general"):
        return key
    direct = _fallback(repo) or _fallback(root["label"]) or _fallback(folder)
    if direct:
        return direct
    if votes and (key == "general" or folder.startswith("/tmp/") or "scratch" in folder):
        # Unknown and absent repositories still count in the denominator.
        name, count = votes.most_common(1)[0]
        if count * 2 > votes.total():
            return _fallback(name) or key
    return key


def place_agents(nodes, repo=None, briefs=None, unrecorded=None):
    """Return teams, remaining small projects and how queue jobs were attributed.

    unrecorded: a set that receives the agents counted with their lead's team for want of any record of
    their own work."""
    if repo is None:
        repo = {nid: n.get("repo") or UNKNOWN for nid, n in nodes.items()}
    home, tail, how = {}, set(), Counter()
    votes, works, desc_total, leads = defaultdict(Counter), defaultdict(Counter), Counter(), {}
    for nid, n in nodes.items():
        root = chain(nodes, nid)[-1]
        leads[nid] = root
        if n is not root:
            rid = root["id"]
            votes[rid][repo[nid]] += 1
            desc_total[rid] += 1
            own, token = _own_work(nid, n, root, repo, briefs)
            if own:
                works[rid][token] += 1

    teams = {}
    for nid, n in nodes.items():
        root = leads[nid]
        rid = root["id"]
        folder = root["at"][0] if "at" in root else ""
        if root["family"] == "swarm":
            line = list(reversed(chain(nodes, nid)))
            names = [c.get(k) for c in line for k in ("repo", "folder")]
            key, rule = group_of(*(x for x in names if x not in (NONE, UNKNOWN))), "repository"
            if not key:
                for c in line:
                    key = _fallback(repo[c["id"]]) or _job_team(c, briefs)
                    if key:
                        break
            if not key:
                key, rule = NO_TEAM[0], "none"
        else:
            if rid not in teams:
                teams[rid] = _lead_team(root, folder, repo[rid], votes[rid], works[rid], desc_total[rid])
            if n is root:
                key, rule = teams[rid], "lead"
                if key in ("", "general"):
                    own = _fallback(repo[nid])
                    if n["family"] == "swarm":
                        own = own or _job_team(n, briefs)
                        if own:
                            rule = "repository"
                    key = own or key
                if not key:
                    key = "tail"
                    tail.add(re.sub(r"([-_]\d+)+$", "", root["label"].lower()))
            else:
                own, _token = _own_work(nid, n, root, repo, briefs)
                if own == "tail" and teams[rid] not in ("", "general", "tail", LEAD[0]):
                    key, rule = teams[rid], "lead"  # its repository has no team of its own: the lead's stands
                elif own:
                    key, rule = own, ("repository" if n["family"] == "swarm" else "lead")
                else:
                    key = teams[rid] or "tail"
                    rule = "none" if key == "tail" and n["family"] == "swarm" else "lead"
                    if unrecorded is not None:
                        unrecorded.add(nid)
                if key == "tail":
                    tail.add(re.sub(r"([-_]\d+)+$", "", root["label"].lower()))
        home[nid] = key
        if n["family"] == "swarm":
            how[rule] += 1
    _split_research(nodes, repo, home, leads)
    for rid in teams:
        token = works[rid].most_common(1)[0][0] if _most(works[rid], desc_total[rid]) not in ("", LEAD[0]) else ""
        if home.get(rid) == RESEARCH and token.startswith("research:"):
            ranks = Counter(home[nid] for nid in nodes
                            if leads[nid]["id"] == rid and home[nid].startswith("rp-"))
            if len(ranks) == 1:
                home[rid] = next(iter(ranks))
    return home, tail, how


def repo_keys(names, sizes, top=10):
    """-> {repository name: view key}, {view key: label}. sizes: one Counter of agents per period; what is not among
    the biggest of any period shares the key "tail"."""
    keys = {name: {NONE: NO_REPO[0], UNKNOWN: UNKNOWN}.get(name) or (RESEARCH if ex.is_neutral_name(name) else "")
            for name in names}
    named = [n for n in names if not keys[n]]
    big = {n for size in sizes for n in sorted(named, key=lambda n: (-size[n], n))[:top] if size[n]}
    keys.update({n: "r-" + re.sub("[^a-z0-9]+", "-", n.lower()) if n in big else "tail" for n in named})
    labels = {keys[n]: n for n in big}
    labels.update([NO_REPO, (RESEARCH, "Research repositories"), (UNKNOWN, "Unsorted: no repository on record")],
                  tail="%d smaller repositories" % sum(key == "tail" for key in keys.values()))
    return keys, labels
