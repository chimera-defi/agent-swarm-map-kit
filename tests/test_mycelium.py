"""The mycelium section: thread decay maths, first-day appearance, and the view inside the article."""
import json
import os
import shutil
import subprocess
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CHROME = os.environ.get("CHROME") or next((p for p in (shutil.which("google-chrome"), shutil.which("chromium"), shutil.which("chromium-browser"), "/usr/bin/google-chrome") if p and os.path.exists(p)), None)
NODE = shutil.which("node")


@unittest.skipUnless(NODE, "node is not installed")
class MyceliumMathTest(unittest.TestCase):
    def run_js(self, js):
        with tempfile.NamedTemporaryFile("w", suffix=".js", delete=False) as fh:
            fh.write(js)
            path = fh.name
        try:
            proc = subprocess.run([NODE, path], capture_output=True, text=True, timeout=30, cwd=ROOT)
        finally:
            os.unlink(path)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        return proc.stdout

    def test_thickness_grows_with_messages_and_halves_every_half_life(self):
        js = r"""
const fs = require("fs"), vm = require("vm"), assert = require("assert");
const ctx = { window: {}, console };
vm.runInNewContext(fs.readFileSync("mycelium.js", "utf8"), ctx);
const M = ctx.window.Mycelium;
const events = [[10, 8], [12, 4]];
assert.strictEqual(M.threadWeight(events, 10, 3), 8);
assert(Math.abs(M.threadWeight(events, 13, 3) - (8 * Math.pow(0.5, 1) + 4 * Math.pow(0.5, 1 / 3))) < 1e-9);
assert(Math.abs(M.threadWeight(events, 16, 3) - (8 * Math.pow(0.5, 2) + 4 * Math.pow(0.5, 4 / 3))) < 1e-9);
assert(Math.abs(M.threadWeight([[0, 10]], 3, 3) - 5) < 1e-9, "one half-life halves the weight");
assert(M.threadWeight(events, 16, 1) < M.threadWeight(events, 16, 3));
assert(M.threadWeight(events, 16, 7) > M.threadWeight(events, 16, 3));
assert(M.thickness(12) > M.thickness(6) && M.thickness(6) > M.thickness(1));
assert.strictEqual(M.thickness(0), 0);
// spent thread disappears
assert.strictEqual(M.threadsAt([[0, 1, 2, 1]], 0, 3).length, 1);
assert.strictEqual(M.threadsAt([[0, 1, 2, 1]], 20, 3).length, 0);
// a picked team keeps its spent threads
assert.strictEqual(M.threadsAt([[0, 1, 2, 1]], 20, 3, true).length, 1);
assert(Math.abs(M.threadsAt([[0, 1, 2, 8], [3, 2, 1, 4]], 3, 3)[0].w - M.threadWeight([[0, 8], [3, 4]], 3, 3)) < 1e-9);
console.log("ok");
"""
        self.assertEqual(self.run_js(js).strip(), "ok")

    def test_no_thread_before_the_pair_first_talks(self):
        js = r"""
const fs = require("fs"), vm = require("vm"), assert = require("assert");
const ctx = { window: {}, console };
vm.runInNewContext(fs.readFileSync("mycelium.js", "utf8"), ctx);
const M = ctx.window.Mycelium;
const links = [[5, 1, 2, 10], [6, 2, 1, 5], [7, 3, 4, 2]];
assert.strictEqual(M.threadsAt(links, 4, 3).length, 0, "nothing before the first day");
const day5 = M.threadsAt(links, 5, 3);
assert.strictEqual(day5.length, 1);
assert.strictEqual(day5[0].w, 10);
assert.strictEqual(day5[0].first, 5);
const day6 = M.threadsAt(links, 6, 3);
assert.strictEqual(day6.length, 1);
const pair = day6.find(p => p.a === 1 && p.b === 2);
assert(Math.abs(pair.w - (10 * Math.pow(0.5, 1 / 3) + 5)) < 1e-9, "same pair thickens with new messages");
assert.strictEqual(M.threadsAt(links, 7, 3).length, 2);
assert.strictEqual(M.threadsAt(links, 2, 3).length, 0);
console.log("ok");
"""
        self.assertEqual(self.run_js(js).strip(), "ok")

    def test_pairs_heading_one_way_share_a_smooth_trunk_round_unrelated_teams(self):
        js = r"""
const fs = require("fs"), vm = require("vm"), assert = require("assert");
const ctx = { window: {}, console };
vm.runInNewContext(fs.readFileSync("mycelium.js", "utf8"), ctx);
const M = ctx.window.Mycelium;
// team 1 stands between team 0 and teams 2 and 3, which lie the same way
const circles = [{ x: 60, y: 150, r: 30 }, { x: 250, y: 150, r: 55 }, { x: 440, y: 130, r: 30 }, { x: 440, y: 230, r: 30 }];
const pairs = [{ a: 0, b: 2, m: 100 }, { a: 0, b: 3, m: 10 }];
const net = M.buildNet(circles, pairs, { w: 500, h: 300, step: 10 });
assert.strictEqual(JSON.stringify(net), JSON.stringify(M.buildNet(circles, pairs, { w: 500, h: 300, step: 10 })), "same input, same network");
net.chains.forEach(c => {
  c.pts.forEach(p => circles.forEach((k, i) => {
    if (!c.within.includes(i)) assert(Math.hypot(p[0] - k.x, p[1] - k.y) > k.r - 0.5, "thread enters unrelated team " + i);
  }));
  // a curve, not a corner: the heading turns little from one point to the next
  for (let i = 2; i < c.pts.length; i++) {
    const a = c.pts[i - 2], b = c.pts[i - 1], d = c.pts[i];
    let turn = Math.abs(Math.atan2(d[1] - b[1], d[0] - b[0]) - Math.atan2(b[1] - a[1], b[0] - a[0]));
    if (turn > Math.PI) turn = 2 * Math.PI - turn;
    assert(turn < 0.8, "corner of " + turn);
  }
});
pairs.forEach((pair, i) => {
  const pts = M.routePoints(net, i), from = circles[pair.a], to = circles[pair.b];
  assert(Math.hypot(pts[0][0] - from.x, pts[0][1] - from.y) < 1, "starts at its disc");
  assert(Math.hypot(pts[pts.length - 1][0] - to.x, pts[pts.length - 1][1] - to.y) < 1, "ends at its disc");
  for (let j = 1; j < pts.length; j++) assert(Math.hypot(pts[j][0] - pts[j - 1][0], pts[j][1] - pts[j - 1][1]) < 9, "unbroken");
});
const shared = net.chains.filter(c => c.pairs.includes(0) && c.pairs.includes(1));
const length = c => c.pts.slice(1).reduce((s, p, i) => s + Math.hypot(p[0] - c.pts[i][0], p[1] - c.pts[i][1]), 0);
assert(shared.reduce((s, c) => s + length(c), 0) > 150, "one trunk for most of the way");
console.log("ok");
"""
        self.assertEqual(self.run_js(js).strip(), "ok")

    def test_a_name_keeps_off_a_thick_thread_but_is_not_lost_to_it(self):
        js = r"""
const assert = require("assert");
const M = require(process.cwd() + "/mycelium.js");
const items = [{ team: 1, name: "a", x: 100, y: 100, r: 10, cr: 60, weight: 1 }];
const place = soft => M.placeLabels(items, [[100, 100, 10, 1]], 300, 300, 12, () => 30, 5, [], soft)[0];
const free = place([]);
const moved = place([[free.x, free.y, 5, 5]]);
assert(moved && (moved.x !== free.x || moved.y !== free.y), "steps off the thread");
assert(place([[150, 150, 300, 300]]), "placed although every spot is on a thread");
console.log("ok");
"""
        self.assertEqual(self.run_js(js).strip(), "ok")

    def test_focus_stats_counts_linked_teams_and_messages_in_window(self):
        js = r"""
const fs = require("fs"), vm = require("vm"), assert = require("assert");
const ctx = { window: {}, console };
vm.runInNewContext(fs.readFileSync("mycelium.js", "utf8"), ctx);
const M = ctx.window.Mycelium;
const teamOf = { 1: 10, 2: 11, 3: 12, 4: 11 };
const links = [[0, 1, 2, 5], [0, 1, 3, 4], [5, 1, 3, 7], [0, 4, 1, 2]];
const early = M.focusStats(links, teamOf, 10, 4);
assert.strictEqual(early.linkedTeams, 2);
assert.strictEqual(early.messages, 11);
const late = M.focusStats(links, teamOf, 10, 5);
assert.strictEqual(late.linkedTeams, 2);
assert.strictEqual(late.messages, 18);
assert.strictEqual(JSON.stringify(M.focusStats(links, teamOf, -1, 5)), JSON.stringify({ team: -1, linkedTeams: 0, messages: 0 }));
console.log("ok");
"""
        self.assertEqual(self.run_js(js).strip(), "ok")


@unittest.skipUnless(CHROME and NODE, "Chrome and node are required")
class MyceliumPageTest(unittest.TestCase):
    def test_the_section_mounts_is_scriptable_and_respects_reduced_motion(self):
        script = r"""
const { spawn } = require("child_process");
const fs = require("fs"), os = require("os"), path = require("path");
const site = process.argv[2], chromePath = process.argv[3];
const profile = fs.mkdtempSync(path.join(os.tmpdir(), "mycelium-"));
const chrome = spawn(chromePath, ["--headless=new", "--remote-debugging-port=0", "--no-sandbox",
  "--allow-file-access-from-files", "--hide-scrollbars", "--user-data-dir=" + profile, "about:blank"], { stdio: "ignore" });
const sleep = ms => new Promise(r => setTimeout(r, ms));
(async () => {
  let code = 1;
  try {
    const portFile = path.join(profile, "DevToolsActivePort");
    for (let i = 0; i < 100 && !fs.existsSync(portFile); i++) await sleep(100);
    await sleep(300);
    const port = fs.readFileSync(portFile, "utf8").split("\n")[0];
    const target = (await (await fetch("http://127.0.0.1:" + port + "/json")).json()).find(t => t.type === "page");
    const ws = new WebSocket(target.webSocketDebuggerUrl);
    await new Promise(r => ws.addEventListener("open", r));
    let id = 0; const wait = new Map(); const errors = [];
    ws.addEventListener("message", e => {
      const m = JSON.parse(e.data);
      if (wait.has(m.id)) wait.get(m.id)(m.result);
      if (m.method === "Runtime.exceptionThrown") errors.push("exception: " + m.params.exceptionDetails.text);
      if (m.method === "Runtime.consoleAPICalled" && (m.params.type === "error" || m.params.type === "assert")) errors.push("console." + m.params.type);
    });
    const send = (method, params = {}) => new Promise(r => { wait.set(++id, r); ws.send(JSON.stringify({ id, method, params })); });
    const run = async expression => (await send("Runtime.evaluate", { expression, returnByValue: true, awaitPromise: true })).result.value;
    await send("Runtime.enable"); await send("Page.enable");
    const open = async (width, hash) => {
      await send("Emulation.setDeviceMetricsOverride", { width, height: 900, deviceScaleFactor: 1, mobile: false });
      await send("Page.navigate", { url: "about:blank" });
      await send("Page.navigate", { url: "file://" + site + "/index.html" + hash });
    };
    const mounted = async () => {
      for (let i = 0; i < 400; i++) { await sleep(150); if (await run("!!window.myceliumView && window.myceliumView.state().W > 0")) return true; }
      return false;
    };
    await open(1280, "");
    const early = await mounted();
    const article = await run("document.body.innerText");
    const empty = await run("Array.from(document.querySelectorAll('[data-f]')).filter(e => !e.closest('[hidden]') && !e.textContent.trim()).map(e => e.dataset.f).join(',')");
    const out = [];
    for (const width of [390, 1280]) {
      await open(width, "#mycelium");
      if (!await mounted()) throw new Error("the section did not mount");
      out.push(JSON.parse(await run(`(() => {
        const m = window.myceliumView, o = { width: ${width} };
        o.set = m.setDate("2026-12-15"); o.date = m.state().date; o.bad = m.setDate("1999-01-01");
        const L = m.layout();
        o.rest = L.labels.length;
        o.covered = L.labels.filter(l => L.discs.some(d => d[3] !== l.team && Math.hypot(d[0] - Math.max(l.x - l.w / 2, Math.min(d[0], l.x + l.w / 2)),
          d[1] - Math.max(l.y - l.h / 2, Math.min(d[1], l.y + l.h / 2))) < d[2])).length;
        o.stray = L.labels.filter(l => L.clouds.some(c => c.team !== l.team && Math.hypot(l.x - c.x, l.y - c.y) < c.r)).map(l => l.name);
        const top = () => Math.round(document.querySelector(".my-stage").getBoundingClientRect().top);
        o.top = [top()]; document.getElementById("myc-play").click(); o.top.push(top()); m.pause(); m.setDate("2026-12-15");
        const name = m.teams()[m.teams().length - 1];
        o.picked = m.focusTeam(name) && m.layout().labels.some(l => l.name === name);
        o.unknown = m.focusTeam("no such team"); m.focusTeam(null); o.cleared = m.state().focus;
        const colours = () => m.layout().chains.map(c => c.lead).join(), before = colours();
        m.setDate("2026-12-03"); o.steady = colours() === before; m.setDate("2026-12-15");
        const routed = () => new Set(m.layout().chains.flatMap(c => c.pairs)).size;
        o.all = routed(); m.focusTeam(m.teams()[0]);
        o.own = routed(); o.oneColour = new Set(m.layout().chains.map(c => c.lead)).size;
        m.focusTeam(null); o.back = colours() === before;
        m.play(); o.playing = m.state().playing; m.pause(); o.paused = m.state().playing;
        const G = m.layout();
        o.chains = G.chains.length;
        o.through = G.chains.reduce((s, c) => s + c.pts.filter(p => G.clouds.some((k, i) => !c.within.includes(i) && Math.hypot(p[0] - k.x, p[1] - k.y) < k.r - 1.5)).length, 0);
        o.scroll = document.documentElement.scrollWidth;
        o.text = document.querySelector("#mycelium").textContent;
        return JSON.stringify(o);
      })()`)));
    }
    await send("Emulation.setEmulatedMedia", { features: [{ name: "prefers-reduced-motion", value: "reduce" }] });
    await open(1280, "#mycelium");
    if (!await mounted()) throw new Error("the section did not mount");
    await sleep(500);
    const still = await run("window.myceliumView.state().playing");
    await run('window.myceliumView.setDate("2026-12-15"); window.myceliumView.play()');
    await sleep(200);
    const calm = await run("JSON.stringify(window.myceliumView.state())");
    console.log(JSON.stringify({ errors, early, empty, article, out, still, calm: JSON.parse(calm) }));
    code = errors.length ? 2 : 0;
    ws.close();
  } catch (e) { console.error(e); }
  finally { chrome.kill(); await sleep(300); fs.rmSync(profile, { recursive: true, force: true }); process.exit(code); }
})();
"""
        with tempfile.NamedTemporaryFile("w", suffix=".js", delete=False) as fh:
            fh.write(script)
            path = fh.name
        import sys, tempfile as _tf
        tmp = _tf.mkdtemp()
        try:
            env = dict(os.environ, HOME=os.path.join(tmp, "home"))
            os.makedirs(env["HOME"], exist_ok=True)
            built = subprocess.run([sys.executable, os.path.join(ROOT, "swarmmap.py"), "build", "--sample"],
                                   cwd=tmp, env=env, text=True, capture_output=True)
            if built.returncode:
                raise AssertionError(built.stdout + built.stderr)
            proc = subprocess.run([NODE, path, os.path.join(tmp, "out", "public"), CHROME],
                                  capture_output=True, text=True, timeout=240)
        finally:
            os.unlink(path)
            shutil.rmtree(tmp, ignore_errors=True)
        self.assertEqual(proc.returncode, 0, proc.stdout[-1000:] + proc.stderr[-1000:])
        r = json.loads(proc.stdout)
        self.assertEqual(r["errors"], [])
        self.assertTrue(r["early"], "the view must draw without scrolling")
        self.assertEqual(r["empty"], "")
        self.assertNotRegex(r["article"], r"(?i)\b(codex|bus|queue|landings?)\b")
        self.assertIn("17 typed messages", r["article"])
        self.assertIn("day by day from 30 Nov", r["article"])
        for row in r["out"]:
            width = row["width"]
            self.assertEqual((row["set"], row["bad"], row["date"]), (True, False, "2026-12-15"), width)
            self.assertLessEqual(row["rest"], 8 if width == 390 else 14, width)
            self.assertGreater(row["rest"], 0, width)
            self.assertEqual(row["covered"], 0, "a name covers another team's disc at %d" % width)
            self.assertEqual(row["stray"], [], "a name sits in another team's cloud at %d" % width)
            self.assertEqual(row["top"][0], row["top"][1], "the picture moves on Play at %d" % width)
            self.assertEqual((row["picked"], row["unknown"], row["cleared"]), (True, False, -1), width)
            self.assertEqual((row["playing"], row["paused"]), (True, False), width)
            self.assertGreater(row["chains"], 0, width)
            self.assertTrue(row["steady"] and row["back"], "trunk colours change between days at %d" % width)
            self.assertLess(row["own"], row["all"], "a picked team is routed on its own pairs at %d" % width)
            self.assertEqual(row["oneColour"], 1, width)
            self.assertEqual(row["through"], 0, "a thread passes through an unrelated cloud at %d" % width)
            self.assertLessEqual(row["scroll"], width, "page overflows at %d" % width)
            self.assertIn("fades by half", row["text"])
        self.assertFalse(r["still"], "nothing plays unasked")
        # reduced motion: whole days, no growth between them
        self.assertEqual(r["calm"]["view"], r["calm"]["at"])


if __name__ == "__main__":
    unittest.main()
