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
        self.assertEqual(len(re.findall(r'<details class="sec"', body)), 7)
        self.assertNotIn("replay-peek", body)
        self.assertNotIn('rel="preload"', body)

    def test_the_map_replay_and_mycelium_come_first_and_the_reading_after(self):
        page = open(os.path.join(ROOT, "index.html"), encoding="utf-8").read()
        at = [page.index(s) for s in ('class="art-lede"', 'class="asm-links"', 'id="map-view"', 'id="replay"', 'id="mycelium"', 'class="asm-about', 'id="changed"', 'id="growth"', 'id="method"')]
        self.assertEqual(at, sorted(at))

    def test_three_visuals_each_with_one_closed_legend_and_no_film_or_pictures(self):
        page = open(os.path.join(ROOT, "index.html"), encoding="utf-8").read()
        visuals = re.findall(r'<section class="asm-viz" id="([^"]+)".*?</section>', page, re.S)
        self.assertEqual(visuals, ["map-view", "replay", "mycelium"])
        for body in re.findall(r'<section class="asm-viz" id=.*?</section>', page, re.S):
            name = re.search(r'id="([^"]+)"', body).group(1)
            legends = re.findall(r'<details class="asm-key" id="[^"]+">\n<summary>Legend<span class="asm-vh"> for [a-z ]+</span></summary>.*?</details>', body, re.S)
            self.assertEqual((len(legends), body.count("<details")), (1, 1), name)
        for i in ("ranks", "legend", "keys"):
            self.assertIn('id="%s"' % i, re.search(r'id="map-key".*?</details>', page, re.S).group(0))
        for i in ("replay-more",):
            self.assertIn('id="%s"' % i, re.search(r'id="replay-key".*?</details>', page, re.S).group(0))
        links = re.search(r'<nav class="asm-links".*?</nav>', page, re.S).group(0)
        self.assertEqual(re.findall(r'<a href="#([^"]+)"', links), ["map", "replay", "mycelium"])
        self.assertNotIn("<img", links)
        self.assertNotIn("commits-film", page)
        self.assertNotIn("media/", page)
        self.assertNotIn("asm-demos", page)

    def test_without_scripts_none_of_the_three_visuals_or_their_links_show(self):
        page = open(os.path.join(ROOT, "index.html"), encoding="utf-8").read()
        rule = re.search(r"<noscript><style>(.*?)</style></noscript>", page, re.S).group(1)
        for sel in ("#map-view", "#replay", "#mycelium", '[href="#replay"]', '[href="#mycelium"]'):
            self.assertIn(sel, rule)

    def test_replay_only_blocks_start_hidden_when_a_data_file_is_missing(self):
        page = open(os.path.join(ROOT, "index.html"), encoding="utf-8").read()
        for key in ("shortReplay", "lone", "hasProviders"):
            for tag in re.findall(r"<[^>]*data-if=\"" + key + r"\"[^>]*>", page):
                self.assertIn(" hidden", tag, tag)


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
            self.assertRegex(dom, r'<section[^>]*id="mycelium"[^>]*>')
            self.assertNotRegex(dom, r'<section[^>]*id="mycelium"[^>]*hidden')
            self.assertRegex(dom, r'<details[^>]*id="tokens"[^>]*open')
            legend = re.search(r'<details[^>]*id="replay-key".*?<section[^>]*id="mycelium"', dom, re.S).group(0)
            for i in ("rp-legend", "rp-keys", "rp-weeks", "rp-note"):    # the keys and notes moved into the Legend
                self.assertIn('id="%s"' % i, legend)


if __name__ == "__main__":
    unittest.main()
