"""Checks of the public page: generic text, sample build, render, and the one-file bundle."""
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CLI = os.path.join(ROOT, "swarmmap.py")
CHROME = os.environ.get("CHROME") or next((p for p in (shutil.which("google-chrome"), shutil.which("chromium"), "/usr/bin/google-chrome") if p and os.path.exists(p)), None)


def build(tmp, *args):
    env = dict(os.environ, HOME=os.path.join(tmp, "home"))
    os.makedirs(env["HOME"], exist_ok=True)
    proc = subprocess.run([sys.executable, CLI, *args], cwd=tmp, env=env, text=True, capture_output=True)
    if proc.returncode:
        raise AssertionError(proc.stdout + proc.stderr)
    return proc


class SourceTest(unittest.TestCase):
    def test_page_is_generic_and_has_no_site_chrome(self):
        page = open(os.path.join(ROOT, "index.html"), encoding="utf-8").read()
        body = re.sub(r"<script.*?</script>|<!--.*?-->", "", page, flags=re.S)
        for bad in ("../../", "site-header", "site-footer",
                    "art-crumb", "byline", "fonts.googleapis.com", "crss"):
            self.assertNotIn(bad, body, bad)
        self.assertIn("your", body.lower())
        self.assertIn("daemon-swarm", body)  # credit stays
        self.assertEqual(len(re.findall(r'<details class="sec"', body)), 9)
        self.assertNotIn("replay-peek", body)
        self.assertNotIn('rel="preload"', body)

    def test_the_map_comes_first_and_the_mycelium_view_after_how_it_grew(self):
        page = open(os.path.join(ROOT, "index.html"), encoding="utf-8").read()
        at = [page.index(s) for s in ('class="art-lede"', 'id="map-title"', 'class="asm-stage"', 'class="asm-about', 'id="changed"', 'id="replay"', 'id="growth"', 'id="mycelium"', 'id="method"')]
        self.assertEqual(at, sorted(at))


class SamplePageTest(unittest.TestCase):
    def test_sample_builds_and_bundle_is_self_contained(self):
        with tempfile.TemporaryDirectory() as tmp:
            build(tmp, "build", "--sample")
            out = os.path.join(tmp, "out", "public")
            self.assertTrue(os.path.isfile(os.path.join(out, "bundle.html")) is False)
            build(tmp, "bundle")
            bundle = open(os.path.join(out, "bundle.html"), encoding="utf-8").read()
            markup = re.sub(r"<style>.*?</style>", "", bundle, flags=re.S)
            self.assertNotRegex(markup, r'<script src="')
            self.assertNotRegex(markup, r'<link rel="stylesheet" href=')
            self.assertNotIn("https://fonts", markup)
            self.assertNotIn('href="replay.html"', markup)
            self.assertIn("window.FLOW", bundle)
            self.assertIn("window.REPLAY", bundle)

    @unittest.skipUnless(CHROME, "headless Chrome is required")
    def test_sample_page_renders_no_undefined_or_nan_and_hides_empty_optional_section(self):
        with tempfile.TemporaryDirectory() as tmp:
            build(tmp, "build", "--sample")
            page = os.path.join(tmp, "out", "public", "index.html")
            proc = subprocess.run([CHROME, "--headless", "--no-sandbox", "--disable-gpu",
                                   "--allow-file-access-from-files", "--virtual-time-budget=8000",
                                   "--dump-dom", "file://" + page], capture_output=True, text=True, timeout=180)
            self.assertEqual(proc.returncode, 0, proc.stderr[-500:])
            dom = proc.stdout
            body = re.sub(r"<script.*?</script>", "", dom, flags=re.S)
            text = re.sub(r"<[^>]+>", " ", body)
            self.assertNotIn("NaN", text)
            self.assertNotIn("undefined", text)
            self.assertIn("Atlas Lab", text)
            self.assertIn("1 dot = 1 run", text)
            self.assertRegex(dom, r'<details[^>]*id="finished"[^>]*hidden')
            self.assertRegex(dom, r'<details[^>]*id="mycelium"[^>]*open')
            self.assertRegex(dom, r'<details[^>]*id="tokens"[^>]*open')


if __name__ == "__main__":
    unittest.main()
