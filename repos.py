"""One name per git repository, from recorded folders, URLs, commits and branches.

A folder takes the name its repository has on GitHub, else the folder name of its main checkout. A
folder that is gone counts only when its worktree path, its recorded URL or the folder it was in names
a repository we have. The rest stays NONE (a folder outside any repository) or UNKNOWN; nothing is
guessed from how a folder is called.
"""
import os
import re
import subprocess
from collections import defaultdict

import config

NONE, UNKNOWN = "x-none", "x-unknown"

PLACES = [os.path.abspath(config.expand(p)) for p in config.SETTINGS["project_folders"]]
_RX_CODEX_TREE = re.compile(r"/\.codex/worktrees/[^/]+/([^/]+)")
_RX_JOB_TREE = re.compile(r"/swarm/work/[^/]+/?$")  # a queue job's own folder: the job says which repository
_RX_DATED = re.compile(r"\d{4}-|runs$")  # the folder of one run
_RX_LANE = re.compile(r"/lane/(.+)-swarm$")  # the branch the queue cuts for a job


def git(path, *args, ask=None):
    try:
        r = subprocess.run(["git", "-C", path, *args], capture_output=True, text=True, errors="replace", timeout=300, input=ask)
    except (OSError, subprocess.TimeoutExpired):
        return None
    return r.stdout.strip("\n ") if r.returncode == 0 else None


def _in_one(holds):
    return {what: next(iter(names)) for what, names in holds.items() if len(names) == 1}


def chain(nodes, nid):
    """An agent and everyone above it, up to the root."""
    line, seen = [nodes[nid]], {nid}
    while line[-1].get("parent") in nodes and line[-1]["parent"] not in seen:
        line.append(nodes[line[-1]["parent"]])
        seen.add(line[-1]["id"])
    return line


class Repos:
    def __init__(self, home=None):
        self.home = home or os.path.expanduser("~")
        # Git returns physical paths even when the configured home is a symlink.
        self._boundaries = {"", "/", self.home, os.path.realpath(self.home)}
        self._label, self._folder, self._stores = {"": "", self.home: ""}, {}, {}
        self.known = {}  # lower-case folder or repository name -> repository name
        for place in PLACES:
            d = os.path.join(self.home, place)
            for name in sorted(os.listdir(d)) if os.path.isdir(d) else ():
                if os.path.exists(os.path.join(d, name, ".git")):
                    label = self.label(os.path.join(d, name))
                    if label:
                        self.known.setdefault(label.lower(), label)
                        self.known.setdefault(name.lower(), label)

    def label(self, root):
        """Name of the repository whose checkout or worktree is at root; "" for a throwaway one."""
        if root not in self._label:
            self._label[root] = ""  # a clone of itself ends here
            common = git(root, "rev-parse", "--path-format=absolute", "--git-common-dir") or ""
            origin = (git(root, "config", "--get", "remote.origin.url") or "").rstrip("/")
            own = os.path.dirname(common)
            name = os.path.basename(origin) if "github.com" in origin else ""
            if not name and origin.startswith("/"):  # a clone of a local checkout is that repository
                name = self.label(self._root(origin))
            ours = bool(own)
            if not name and ours and not _RX_JOB_TREE.search(own):
                outer = self._root(os.path.dirname(own))
                while _RX_DATED.match(os.path.basename(own)):
                    own = os.path.dirname(own)
                name = self.label(outer) or os.path.basename(own)
            self._label[root] = name = name.removesuffix(".git")
            if name:
                self._stores[common] = name
        return self._label[root]

    def _root(self, folder):
        while folder not in self._boundaries and not os.path.exists(os.path.join(folder, ".git")):
            folder = os.path.dirname(folder)
        return folder if folder not in self._boundaries else ""

    def of_folder(self, folder, url=""):
        """Repository of a recorded working folder, NONE or UNKNOWN. url: the origin recorded with it."""
        if not folder:
            return self.of_url(url) or UNKNOWN
        if folder not in self._folder:
            self._folder[folder] = self._find(folder)
        found = self._folder[folder]
        return self.of_url(url) or found if found in (NONE, UNKNOWN) else found

    def _find(self, folder):
        here = os.path.isdir(folder)
        if not here:
            m = _RX_CODEX_TREE.search(folder)
            if m:
                return self.known.get(m.group(1).lower(), UNKNOWN)
            if _RX_JOB_TREE.search(folder):
                return UNKNOWN
            while folder not in ("", "/") and not os.path.isdir(folder):
                folder = os.path.dirname(folder)
        root = self._root(folder)
        if root not in ("", self.home):
            return self.label(root) or (UNKNOWN if _RX_JOB_TREE.search(root) else NONE)
        return NONE if here else UNKNOWN

    def of_url(self, url):
        name = os.path.basename((url or "").rstrip("/")).removesuffix(".git")
        if "github.com" in (url or ""):
            return self.known.get(name.lower(), name)
        if (url or "").startswith("/"):
            found = self.of_folder(url)
            return "" if found in (NONE, UNKNOWN) else found
        return ""

    def of_commits(self, shas):
        """{commit: repository} for the commits that exactly one repository we have holds."""
        holds, asked = defaultdict(set), sorted(shas)
        for common, name in list(self._stores.items()) if asked else ():
            kinds = git(common, "cat-file", "--batch-check=%(objecttype)", ask="\n".join(asked) + "\n") or ""
            for sha, kind in zip(asked, kinds.split("\n")):
                if kind == "commit":
                    holds[sha].add(name)
        return _in_one(holds)

    def of_branches(self):
        """{queue job: repository} for the job branches that exactly one repository we have holds."""
        holds = defaultdict(set)
        for common, name in list(self._stores.items()):
            for ref in (git(common, "for-each-ref", "--format=%(refname)") or "").split("\n"):
                m = _RX_LANE.search(ref)
                if m:
                    holds[m.group(1)].add(name)
        return _in_one(holds)

    def _written(self, text):
        """A path, URL or name somebody wrote down."""
        text = os.path.expanduser((text or "").strip())
        if text.startswith("/"):
            return self.of_folder(text)
        name = os.path.basename(text.rstrip("/")).lower().removesuffix(".git")
        return self.of_url(text) or self.known.get(name) or self.known.get(name.removeprefix("train-")) or UNKNOWN

    def of_job(self, brief, folder, *proof, landed=""):
        """Repository of a queue job: the one its brief names, its working folder, the one that holds its commits
        or its branch (proof), the one it landed in, else the folder name telemetry kept."""
        found = [self._written(brief.get("repo")), self._written(brief.get("cwd")), *(p or UNKNOWN for p in proof),
                 self._written((landed or "").removesuffix("/.git")), self._written(folder)]
        return next((name for name in found if name not in (NONE, UNKNOWN)), NONE if NONE in found else UNKNOWN)

    def of_agents(self, nodes):
        """{agent id: repository name, NONE or UNKNOWN}. A queue job has "repo", any other agent "at": (folder, origin URL).

        Where a folder is gone, a subagent has the repository of its starter and a review that of the reviewed job;
        who queued a job says nothing about where it worked."""
        out = {}
        for nid, n in nodes.items():
            found = UNKNOWN
            for c in chain(nodes, nid):
                if c["family"] != "swarm" and n["family"] == "swarm":
                    break
                found = c["repo"] if c["family"] == "swarm" else self.of_folder(*c["at"])
                if found != UNKNOWN:
                    break
            out[nid] = found
        return out
