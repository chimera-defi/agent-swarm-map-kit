"""Build a file:// public copy of the map; publish nothing."""
import os
import shutil

import export_public
import leakcheck

ROOT = os.path.dirname(os.path.abspath(__file__))
PAGE_FILES = (
    "index.html", "work.html", "replay.html",
    "page.css", "work.css", "play.css", "mycelium.css",
    "dates.js", "layout.js", "map.js", "page.js", "work.js", "play.js", "sections.js", "mycelium.js",
)


def clear_old_places(outdir):
    """Do not let a previous generated placement file pose as part of a fresh no-places build."""
    path = os.path.join(outdir, "data", "places.js")
    if not os.path.exists(path):
        return
    with open(path, encoding="utf-8", errors="ignore") as fh:
        if not fh.read(16).startswith("window.PLACES"):
            raise ValueError("%s exists and is not a generated places file" % path)
    os.unlink(path)


def drop_places_script(path):
    """A build without data/places.js must not ask for it: the request would fail in the console."""
    with open(path, encoding="utf-8") as fh:
        text = fh.read()
    with open(path, "w", encoding="utf-8") as fh:
        fh.write(text.replace('<script src="data/places.js"></script>\n', ""))


def copy_page(outdir, source=None, names=False):
    os.makedirs(outdir, exist_ok=True)
    data = os.path.join(outdir, "data")
    if names:
        os.makedirs(data, exist_ok=True)
        for name in ("data.js", "flow.js", "work.js", "replay.js"):
            shutil.copy2(os.path.join(source, name), data)
    else:
        export_public.export(source or export_public.DATA, data)
    clear_old_places(outdir)
    for name in PAGE_FILES:
        if os.path.isfile(os.path.join(ROOT, name)):
            shutil.copy2(os.path.join(ROOT, name), os.path.join(outdir, name))
    if os.path.isdir(os.path.join(ROOT, "design")):
        shutil.copytree(os.path.join(ROOT, "design"), os.path.join(outdir, "design"), dirs_exist_ok=True,
                        ignore=shutil.ignore_patterns("theme.json"))


def build(outdir, source=None, names=False):
    outdir = os.path.abspath(outdir)
    copy_page(outdir, source, names)
    if os.path.isfile(os.path.join(outdir, "index.html")):
        drop_places_script(os.path.join(outdir, "index.html"))
    return 0 if names else leakcheck.main([outdir])
