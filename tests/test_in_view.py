"""An IntersectionObserver may hand over several entries at once; the newest one says what is on screen."""
import os
import re
import shutil
import subprocess
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
NODE = shutil.which("node")
SOURCE = r"""
const vm = require("vm");
let tell, woke = 0;
const ctx = { wrap: {}, screen: {}, seen: null, still: () => false, wake: () => { woke++; }, stop: () => {} };
ctx.window = ctx;
ctx.IntersectionObserver = function (callback) { tell = callback; this.observe = () => {}; };
vm.createContext(ctx);
vm.runInContext(process.argv[1], ctx);
tell([{ isIntersecting: false }, { isIntersecting: true }]);
const shown = ctx.seen === true && woke === 1;
tell([{ isIntersecting: true }, { isIntersecting: false }]);
console.log(shown && ctx.seen === false);
"""


@unittest.skipUnless(NODE, "node is not installed")
class InViewTest(unittest.TestCase):
    def test_the_newest_entry_of_a_batch_wins(self):
        for name in ("map.js", "play.js"):
            with self.subTest(name=name):
                with open(os.path.join(ROOT, name), encoding="utf-8") as fh:
                    lines = re.findall(r"^.*new IntersectionObserver.*\bseen = .*$", fh.read(), re.M)
                self.assertEqual(len(lines), 1)
                run = subprocess.run([NODE, "-e", SOURCE, lines[0]], capture_output=True, text=True, timeout=30, check=True)
                self.assertEqual(run.stdout.strip(), "true")


if __name__ == "__main__":
    unittest.main()
