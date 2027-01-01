"""Build or inspect a static map from local session logs."""
import argparse
import contextlib
import os
from pathlib import Path
import shutil
import re
import tempfile
import webbrowser

import extract
import flow
import leakcheck
import public_page
import repos
import sample


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="action", required=True)
    build = commands.add_parser("build")
    build.add_argument("--from", dest="source")
    build.add_argument("--sample", action="store_true", help="use the made-up sample logs")
    build.add_argument("--names", action="store_true", help="keep names in a local copy")
    commands.add_parser("open")
    commands.add_parser("bundle", help="inline the public page into out/public/bundle.html")
    commands.add_parser("check").add_argument("path")
    args = parser.parse_args()
    public = Path("out/public")
    if args.action == "check":
        return leakcheck.main([args.path])
    if args.action == "bundle":
        page = public / "index.html"
        if not page.is_file():
            print("No page to bundle. Run build first")
            return 2
        return bundle(public)
    if args.action == "open":
        page = public / "index.html"
        if page.is_file():
            webbrowser.open(page.resolve().as_uri())
        else:
            print("Map data directory:", public / "data")
        return 0

    paths = extract.default_paths()
    if args.sample:
        # Sample logs only: none of this machine's sources are read.
        paths.update(codex_sessions="", codex_archived="", bus_db="", swarm=os.devnull, detect_sessions=False)
        os.environ.pop("TOKEN_STUDY_CSV", None)
    source = args.source if args.source is not None else paths["claude_projects"]
    if not args.sample and not (source and Path(source).expanduser().is_dir()):
        parser.error("Claude projects directory missing. Use build --from DIR")
    source = Path(source)
    for key, label in (("codex_sessions", "Codex"), ("bus_db", "Message bus"), ("swarm", "Job queue")):
        path = Path(paths[key])
        if not (paths[key] and (path.is_file() if key == "bus_db" else path.is_dir())):
            print(f"{label} unavailable, skipped")
    out = Path("out/local") if args.names else public
    for folder in (out, out.parent, Path(".cache"), public):
        if folder.is_symlink():
            parser.error("refusing symlinked folder: %s" % folder)
    # A rebuild starts empty: an old bundle or page file could still hold names since withdrawn.
    shutil.rmtree(out, ignore_errors=True)
    if args.names:
        out.mkdir(parents=True, mode=0o700, exist_ok=True)
        os.chmod(out, 0o700)
    # The caches hold log paths and session names, so only this user may read them.
    os.makedirs(".cache", mode=0o700, exist_ok=True)
    os.chmod(".cache", 0o700)
    if args.names:
        print("WARNING: local copy contains real names and must not be published")
    out.parent.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(dir=out.parent) as temp:
        if args.sample:
            source = Path(sample.write(Path(temp) / "sample"))
            # Nothing of this machine's: no earlier cache, no repository lookups outside the sample.
            paths.update(home=temp, cache=str(Path(temp) / "cache" / "transcripts.json"))
            repos.PLACES.clear()  # in place: work.py holds the same list
        paths["claude_projects"] = str(source.expanduser().resolve())
        data, _, _ = flow.run(paths, temp, as_of=sample.AS_OF if args.sample else None,
                              map_path=str(Path(temp) / "names.json") if args.sample else None)
        if not data["total"]:
            parser.error("No sessions with replies found")
        _refuse_symlinked_assets()
        result = public_page.build(out, source=temp, names=args.names)
    if result:
        shutil.rmtree(out, ignore_errors=True)
    if args.names:
        for root, dirs, files in os.walk(out):
            for name in dirs + files:
                with contextlib.suppress(OSError):
                    os.chmod(os.path.join(root, name), 0o700 if name in dirs else 0o600)
        with contextlib.suppress(OSError):
            os.chmod(out, 0o700)
    if not result:
        print(f'{data["total"]} agents in {out}/data')
    return result


def _refuse_symlinked_assets():
    root = Path(public_page.ROOT)
    for name in public_page.PAGE_FILES:
        if (root / name).is_symlink():
            raise SystemExit("refusing symlinked page asset: %s" % name)
    design = root / "design"
    if design.is_symlink():
        raise SystemExit("refusing symlinked folder: %s" % design)
    if design.is_dir():
        for dp, dirs, files in os.walk(design):
            for name in dirs + files:
                if (Path(dp) / name).is_symlink():
                    raise SystemExit("refusing symlinked asset: %s" % (Path(dp) / name))


def _inside(folder, relative):
    root = folder.resolve()
    path = (folder / relative).resolve()
    return path if path.is_relative_to(root) else None


def bundle(folder):
    """Write one self-contained HTML page with every stylesheet, script and data file inlined."""
    folder = Path(folder)
    for path in (folder, folder.parent):
        if path.is_symlink():
            raise SystemExit("refusing symlinked folder: %s" % path)
    out = folder / "bundle.html"
    if out.is_symlink():
        raise SystemExit("refusing symlinked asset: %s" % out)
    index = _inside(folder, "index.html")
    if index is None:
        raise SystemExit("refusing symlinked asset: %s" % (folder / "index.html"))
    html = index.read_text(encoding="utf-8")
    html = re.sub(r'<link rel="preload"[^>]*>\n?', "", html)

    def style(match):
        path = _inside(folder, match.group(1))
        if path is None or not path.is_file():
            return ""
        css = re.sub(r"</(style)", lambda m: "<\\/" + m.group(1), path.read_text(encoding="utf-8"), flags=re.I)
        return "<style>\n" + css + "\n</style>"

    html = re.sub(r'<link rel="stylesheet" href="([^"]+)">', style, html)
    html = html.replace('href="replay.html"', 'href="#replay"').replace('href="work.html"', 'href="#finished"')
    order = []
    for src in re.findall(r'<script src="([^"]+)"[^>]*></script>', html):
        path = _inside(folder, src)
        if path is not None and path.is_file() and src not in order:
            order.append(src)
    scripts = []
    for src in order:
        code = re.sub(r"</(script)", lambda m: "<\\/" + m.group(1), _inside(folder, src).read_text(encoding="utf-8"), flags=re.I)
        scripts.append("<script>\n" + code + "\n</script>")
    html = re.sub(r'<script src="[^"]+"[^>]*></script>\n?', "", html)
    html = html.replace("</body>", "\n".join(scripts) + "\n</body>", 1)
    out.write_text(html, encoding="utf-8")
    result = leakcheck.main([str(out)])
    if result:
        shutil.rmtree(folder, ignore_errors=True)
    else:
        print(f"{out} written")
    return result


if __name__ == "__main__":
    raise SystemExit(main())
