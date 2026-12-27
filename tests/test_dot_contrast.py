"""Every map dot colour reads on the map's surface in both schemes, and no two look alike."""
import itertools
import os
import re
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def read(*parts):
    with open(os.path.join(ROOT, *parts)) as fh:
        return fh.read()


def linear(hexa):
    c = [int(hexa[i:i + 2], 16) / 255 for i in (1, 3, 5)]
    return [v / 12.92 if v <= 0.04045 else ((v + 0.055) / 1.055) ** 2.4 for v in c]


def luminance(rgb):
    return sum(k * v for k, v in zip((0.2126, 0.7152, 0.0722), rgb))


def oklab(hexa):
    r, g, b = linear(hexa)
    l, m, s = [v ** (1 / 3) for v in (.4122214708 * r + .5363325363 * g + .0514459929 * b,
                                       .2119034982 * r + .6806995451 * g + .1073969566 * b,
                                       .0883024619 * r + .2817188376 * g + .6299787005 * b)]
    return (.2104542553 * l + .793617785 * m - .0040720468 * s,
            1.9779984951 * l - 2.428592205 * m + .4505937099 * s,
            .0259040371 * l + .7827717662 * m - .808675766 * s)


class DotTest(unittest.TestCase):
    def check(self, dots, surface, accent):
        dots = {n: accent if v == "accent" else v for n, v in dots.items()}
        self.assertEqual(sorted(dots), ["codex", "deepseek", "lead", "queue", "script", "sub"])
        for name, hexa in dots.items():
            # a lit dot is painted at 0.96 alpha (map.js draw); no group is faded further
            mixed = "#" + "".join("%02x" % round(.96 * int(hexa[i:i + 2], 16) + .04 * int(surface[i:i + 2], 16)) for i in (1, 3, 5))
            low, high = sorted((luminance(linear(surface)), luminance(linear(mixed))))
            self.assertGreaterEqual((high + .05) / (low + .05), 3.3, name)
        for (a, x), (b, y) in itertools.combinations(dots.items(), 2):
            apart = 100 * sum((p - q) ** 2 for p, q in zip(oklab(x), oklab(y))) ** .5
            self.assertGreaterEqual(apart, 15, (a, b, apart))

    def test_every_dot_reaches_three_to_one_as_drawn_and_stays_apart(self):
        ours = read("design", "tokens.css")
        site = read("design", "field-lab", "tokens.css")
        light, rest = ours.split("@media", 1)
        media, forced = rest.split('[data-theme="dark"] {')
        schemes = (("light", light, site.split("@media")[0]),
                   ("dark by preference", media, site.split("@media (prefers-color-scheme: dark)")[1].split('[data-theme="dark"]')[0]),
                   ("dark forced", forced, site.split('[data-theme="dark"] {')[1]))
        for name, block, theme in schemes:
            with self.subTest(name):
                value = lambda token: re.search(r"--%s: (#\w{6})" % token, theme).group(1)
                dots = dict(re.findall(r"--dot-(\w+): (#\w{6})", block))
                if "--dot-sub: var(--accent)" in block:
                    dots["sub"] = "accent"
                dots["lead"] = value("ink")
                self.check(dots, value("surface"), value("accent"))
        self.assertNotIn("--asm-faint", ours + read("map.js"))


if __name__ == "__main__":
    unittest.main()
