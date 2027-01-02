"""A pixel-art banner of Auckland harbour at sunrise, drawn in code as one inline SVG.

Each layer is a grid of palette keys. Pixels of one colour become horizontal runs in a single
path, which keeps the edges hard at any width and the markup small.
"""

import math
import random
from functools import lru_cache

WIDTH, HEIGHT, HORIZON = 480, 72, 44
SUN_X, SUN_Y = 262, 38
TOWER_X = 331

# key: (light theme, dark theme)
PALETTE = {
    # sky, from the top of the frame towards the sun
    "s0": ("#2d4f6e", "#0b1626"), "s1": ("#3d6882", "#0f2133"), "s2": ("#568598", "#153042"),
    "s3": ("#7da3a8", "#20424f"), "s4": ("#adb9ae", "#39535a"), "s5": ("#d9c3a6", "#665d60"),
    "s6": ("#f0bd92", "#93675d"), "s7": ("#f8ab7c", "#ba755a"), "s8": ("#fcca92", "#d99463"),
    "s9": ("#ffe6b4", "#efbd7f"),
    "sun": ("#fff7dc", "#ffe3ac"),
    # clouds, shadow to rim light
    "c0": ("#8a8fa3", "#28384c"), "c1": ("#b99aa0", "#4b4858"), "c2": ("#eab198", "#87605f"),
    "c3": ("#ffdcb3", "#c98a69"),
    # far ranges, Rangitoto, the near headland
    "h0": ("#b3a7a4", "#4c515d"), "h1": ("#98989e", "#3b4755"),
    "v0": ("#4a6a80", "#172c3f"), "v1": ("#5b7b8c", "#1f394b"), "v2": ("#7d8e97", "#2f4a59"),
    "v3": ("#c49d8f", "#76605f"),
    "n0": ("#234a55", "#0c1f2b"), "n1": ("#356261", "#14303a"), "n2": ("#6b7f68", "#2b4746"),
    "n3": ("#d9ab83", "#8f6a58"),
    # city, far haze to near face, then lit edges and windows
    "b0": ("#a09aa2", "#35424f"), "b1": ("#7c8796", "#25364a"), "b2": ("#4d6a80", "#182b3f"),
    "b3": ("#34536c", "#112133"), "b4": ("#234058", "#0c1928"), "b5": ("#f3b98e", "#a06d58"),
    "b6": ("#6f8b9a", "#2b4456"), "b7": ("#ffe3a6", "#ffc873"),
    # water, horizon to foreground
    "w0": ("#f3c398", "#a8705c"), "w1": ("#cdb7a2", "#6a5b60"), "w2": ("#93aba8", "#3b515b"),
    "w3": ("#5f919b", "#234453"), "w4": ("#3f7388", "#183546"), "w5": ("#2d5971", "#102738"),
    "w6": ("#21445f", "#0b1b2a"),
    "g0": ("#ffd9a0", "#e0a06b"), "g1": ("#fff3cf", "#ffdb9c"),
    # boats
    "k0": ("#fbf3e2", "#a9b2b5"), "k1": ("#d3cdc8", "#6f7f8a"), "k2": ("#1e3a55", "#0a1624"),
    "k3": ("#2c8a8c", "#1f6668"), "k4": ("#e26d52", "#b4513f"),
    # pohutukawa and shore
    "t0": ("#2b2530", "#0c0d16"), "t1": ("#4d3a3c", "#1b1a24"), "t2": ("#8f6450", "#4a3636"),
    "l0": ("#122f35", "#07131a"), "l1": ("#1f4a45", "#0d222a"), "l2": ("#3b6a52", "#173638"),
    "l3": ("#7d9160", "#33524a"),
    "r0": ("#8d2233", "#4f1726"), "r1": ("#cf3540", "#8c2833"), "r2": ("#f4685a", "#c44a43"),
    "r3": ("#ffcf7d", "#dd9c5a"),
}

FERRY = """
....................k.................
..................k.k.................
..................k.k..r..............
..............wwwwwwwwwwwwg...........
.............wddyddyddwwgg............
..........wwwwwwwwwwwwwwwwwwwwww......
.........wddyddyddyddyddyddyddygg.....
........wwwwwwwwwwwwwwwwwwwwwwwwwwg...
......wdddydddydddydddydddydddydddgg..
..wwwwwwwwwwwwwwwwwwwwwwwwwwwwwwwwwwg.
.tttttttttttttttttttttttttttttttttttt.
..kkkkkkkkkkkkkkkkkkkkkkkkkkkkkkkkkkk.
...kkkkkk...kkkkkkkkkkkkkkkk..kkkkkk..
"""
YACHT = """
....w....
....wg...
...wwg...
...wwgg..
..wwwgg..
..wwwggg.
.wwwwggg.
....k....
.kkkkkkk.
..kkkkk..
"""
FAR_YACHT = """
..w.
.ww.
.wwg
wwwg
.kk.
"""
BOAT_KEYS = {"w": "k0", "g": "k1", "d": "b3", "y": "b7", "t": "k3", "k": "k2", "r": "k4"}

BLOSSOMS = (
    (".3.2.", "32123", "12211", ".1110", "..0.."),
    ("3.2.", "1213", "2110", ".01."),
    (".3.", "212", "110"),
)
LEFT_CANOPY = (
    (4, 27, 15, 8), (26, 25, 13, 6), (8, 13, 19, 11), (72, 21, 15, 6), (88, 25, 9, 4),
    (52, 15, 18, 8), (31, 8, 23, 10), (64, 6, 15, 6),
)
RIGHT_CANOPY = ((474, 20, 11, 6), (452, 12, 12, 5), (470, 6, 17, 9), (438, 5, 9, 4))

# Each building: left edge, width, roof height, roof style.
BUILDINGS = (
    (291, 7, 37, "flat"), (297, 6, 33, "step"), (304, 8, 30, "flat"), (311, 5, 35, "flat"),
    (315, 7, 27, "slant"), (322, 6, 34, "flat"), (336, 7, 29, "mast"), (343, 6, 35, "flat"),
    (347, 9, 24, "step"), (356, 6, 32, "flat"), (361, 8, 28, "slant"), (369, 6, 34, "mast"),
    (374, 9, 31, "flat"), (383, 7, 36, "step"), (390, 9, 34, "flat"), (399, 8, 38, "flat"),
    (407, 11, 40, "flat"),
)

STYLE = """
.panorama{display:block;width:100%;height:auto;aspect-ratio:480/72;min-height:88px;overflow:hidden}
.panorama path{fill:none;stroke-width:1}
.panorama .p-wing{opacity:0}
@media (prefers-reduced-motion:no-preference){
.panorama .p-cloud{animation:panorama-drift 96s steps(12) infinite alternate}
.panorama .p-ferry{animation:panorama-sail 120s steps(30) infinite alternate}
.panorama .p-bob{animation:panorama-bob 5s steps(1) infinite}
.panorama .p-glint{animation:panorama-glint 6s steps(4) infinite alternate}
.panorama .p-glint+.p-glint{animation-delay:-2.5s}
.panorama .p-glint+.p-glint+.p-glint{animation-delay:-4.5s}
.panorama .p-birds{animation:panorama-drift 40s steps(12) infinite alternate-reverse}
.panorama .p-glide{animation:panorama-flap 2.4s steps(1) infinite}
.panorama .p-wing{animation:panorama-beat 2.4s steps(1) infinite}
}
@keyframes panorama-drift{to{transform:translateX(12px)}}
@keyframes panorama-sail{to{transform:translateX(-30px)}}
@keyframes panorama-bob{50%{transform:translateY(1px)}}
@keyframes panorama-glint{to{opacity:.15}}
@keyframes panorama-flap{0%{opacity:1}75%{opacity:0}}
@keyframes panorama-beat{0%{opacity:0}75%{opacity:1}}
"""


class Canvas(dict):
    """Palette keys by (x, y); anything drawn outside the frame is dropped."""

    def dot(self, x: int, y: int, key: str) -> None:
        if 0 <= x < WIDTH and 0 <= y < HEIGHT:
            self[x, y] = key

    def block(self, x: int, y: int, width: int, height: int, key: str) -> None:
        for row in range(y, y + height):
            for column in range(x, x + width):
                self.dot(column, row, key)

    def sprite(self, x: int, y: int, rows, keys: dict) -> None:
        for row, line in enumerate(rows):
            for column, mark in enumerate(line):
                if mark != ".":
                    self.dot(x + column, y + row, keys[mark])

    def paths(self) -> str:
        runs: dict[str, list] = {}
        for x, y in sorted(self, key=lambda point: (point[1], point[0])):
            key = self[x, y]
            key_runs = runs.setdefault(key, [])
            if key_runs and key_runs[-1][1:] == [x, y]:
                key_runs[-1][1] += 1
            else:
                key_runs.append([x, x + 1, y])
        return "".join(_path(key, runs[key]) for key in sorted(runs))


def _path(key: str, runs: list) -> str:
    """Relative moves are about half the size of absolute ones."""
    commands, pen_x, pen_y = [], 0, 0
    for start, end, y in runs:
        down = y - pen_y
        commands.append(f"m{start - pen_x}{'' if down < 0 else ' '}{down}h{end - start}")
        pen_x, pen_y = end, y
    return f'<path class="p-{key}" d="{"".join(commands)}"/>'


def _ramp(prefix: str, level: float, last: int) -> str:
    return f"{prefix}{max(0, min(last, math.floor(level)))}"


def _sky(art: Canvas) -> None:
    # Ordered dithering on cells three pixels wide reads as brushed bands rather than static.
    bayer = ((0, 8, 2, 10), (12, 4, 14, 6), (3, 11, 1, 9), (15, 7, 13, 5))
    for y in range(HORIZON):
        for x in range(WIDTH):
            distance = math.hypot((x - SUN_X) * 0.36, (y - SUN_Y) * 1.15)
            level = 6.7 * (y / HORIZON) ** 1.1 + 3.1 * math.exp(-distance / 19)
            dither = (bayer[y % 4][x // 3 % 4] / 16 - 0.47) * 0.27
            art.dot(x, y, _ramp("s", level + dither + 0.25, 9))
    for y in range(SUN_Y - 6, HORIZON):
        half = round(math.sqrt(max(0, 6.4**2 - (y - SUN_Y) ** 2)))
        art.block(SUN_X - half, y, half * 2 + 1, 1, "sun")


def _cloud(art: Canvas, base: int, puffs) -> None:
    """Puffs on a flat base, lit from the side that faces the sun."""
    for centre_x, centre_y, radius_x, radius_y in puffs:
        side = 1 if centre_x < SUN_X else -1
        for y in range(centre_y - radius_y, base + 1):
            for x in range(centre_x - radius_x, centre_x + radius_x + 1):
                across, down = (x - centre_x) / radius_x, (y - centre_y) / radius_y
                if across**2 + down**2 > 1:
                    continue
                light = across * side * 0.7 - down * 1.55 + 1.3 + ((x // 2 + y) % 2) * 0.2
                art.dot(x, y, _ramp("c", light, 3))


def _clouds(art: Canvas) -> None:
    _cloud(art, 18, ((126, 16, 13, 3), (139, 13, 10, 5), (153, 11, 12, 7), (168, 14, 12, 5),
                     (182, 16, 12, 3)))
    _cloud(art, 9, ((222, 8, 11, 2), (233, 6, 9, 4), (245, 7, 12, 3)))
    _cloud(art, 21, ((366, 19, 12, 3), (380, 16, 11, 5), (394, 13, 13, 8), (410, 17, 14, 5),
                     (426, 19, 11, 3)))
    streaks = ((108, 20, 44, "c1"), (140, 21, 58, "c2"), (196, 15, 30, "c2"), (206, 16, 42, "c3"),
               (272, 12, 34, "c2"), (282, 13, 18, "c3"), (286, 21, 26, "c3"), (352, 23, 50, "c2"),
               (384, 24, 46, "c3"), (96, 28, 40, "c2"), (112, 29, 20, "c3"), (204, 26, 30, "c3"),
               (292, 6, 22, "c1"), (300, 7, 26, "c2"), (408, 30, 34, "c3"))
    for x, y, width, key in streaks:
        art.block(x, y, width, 1, key)


def _land(art: Canvas, rng: random.Random) -> None:
    for x in range(292):
        far = 4 + 2.2 * math.sin(x / 23) + 1.3 * math.sin(x / 9 + 1)
        for y in range(HORIZON - max(1, round(far)), HORIZON):
            art.dot(x, y, "h0" if y < HORIZON - 2 else "h1")

    # Rangitoto: a long even shield, a flat-topped cone and a knoll on each shoulder.
    summit_x = 162
    for x in range(summit_x - 92, summit_x + 93):
        offset = abs(x - summit_x)
        height = 10.5 * (1 - offset / 93) ** 0.95
        height += min(3.6, max(0, 5.6 - offset * 0.42))
        height += max(0, 1.7 - abs(offset - 17) * 0.4)
        if offset < 2:
            height -= 1
        top = HORIZON - round(height)
        for y in range(top, HORIZON):
            ridge = math.sin((x - summit_x) * 0.42 + (y - top) * (0.5 if x < summit_x else -0.5))
            tone = 1 + (x > summit_x) * 0.8 + ridge * 0.75 - (y - top) * 0.05
            art.dot(x, y, _ramp("v", tone, 2))
        if x > summit_x + 1 or offset in (4, 5, 6):
            art.dot(x, top, "v3")

    # The near headland across the channel, another old cone with houses along the shore.
    for x in range(188, 247):
        height = 8.2 * max(0, math.cos((x - 217) / 30 * math.pi / 2)) ** 0.8 + rng.choice((0, 0, 0.7))
        top = HORIZON + 1 - round(height)
        for y in range(top, HORIZON + 1):
            tone = 0.5 + (x > 217) * 0.6 + rng.random() * 0.9 - (y > HORIZON - 1)
            art.dot(x, y, _ramp("n", tone, 2))
        if x > 219:
            art.dot(x, top, "n3")
    for x in (197, 201, 204, 209, 214, 222, 226, 229, 235):
        art.dot(x, 42, "k0")
        art.dot(x + 1, 42, "b5")
        art.dot(x, 41, "k4")


def _city(art: Canvas, rng: random.Random) -> None:
    x = 286
    while x < 424:
        width, top = rng.randint(4, 8), rng.randint(31, 38) + max(0, (x - 395) // 6)
        art.block(x, top, width, HORIZON - top, "b0")
        art.block(x + width - 2, top + 1, 2, HORIZON - top, "b1")
        x += width

    for index, (left, width, top, roof) in enumerate(BUILDINGS):
        face, shade = (("b2", "b3"), ("b3", "b4"), ("b1", "b2"))[index % 3]
        art.block(left, top, width, HORIZON - top, face)
        art.block(left + width - 2, top, 2, HORIZON - top, shade)
        art.block(left, top, 1, HORIZON - top, "b5")
        if roof == "step":
            art.block(left + 2, top - 2, width - 3, 2, face)
            art.block(left + 2, top - 2, 1, 2, "b5")
        elif roof == "slant":
            for step in range(3):
                art.block(left + step * 2, top - step - 1, width - step * 2, 1, face)
                art.dot(left + step * 2, top - step - 1, "b5")
        elif roof == "mast":
            art.block(left + width // 2, top - 5, 1, 5, shade)
        for y in range(top + 2, HORIZON - 1, 2):
            if index % 3 == 1:
                art.block(left + 2, y, width - 4, 1, "b6")
            for column in range(left + 2, left + width - 1, 2):
                lit = rng.random() < 0.17
                if lit or index % 3 != 1:
                    art.dot(column, y, "b7" if lit else "b6")

    # Wharf and quayside trees tie the towers to the waterline.
    art.block(284, HORIZON, 142, 1, "b4")
    for x in range(286, 424):
        if rng.random() < 0.42:
            art.dot(x, HORIZON - 1, rng.choice(("n0", "n0", "n1")))
    for x in (295, 308, 321, 340, 353, 366, 380, 393, 405, 416):
        art.dot(x, HORIZON - 1, "b7")
    _sky_tower(art)


def _sky_tower(art: Canvas) -> None:
    # Half widths by row: mast, upper decks, the pod, then the shaft flaring into its legs.
    for first, last, half in ((1, 7, 0), (8, 12, 1), (13, 13, 2), (14, 14, 4), (15, 16, 5),
                              (17, 17, 4), (18, 18, 3), (19, 19, 2), (20, 38, 1), (39, 41, 2),
                              (42, 43, 3)):
        for y in range(first, last + 1):
            art.block(TOWER_X - half, y, half * 2 + 1, 1, "b2")
            if half:
                art.dot(TOWER_X - half, y, "b5")
                art.block(TOWER_X + 1, y, half, 1, "b4")
    art.dot(TOWER_X, 1, "k4")
    art.block(TOWER_X - 1, 5, 3, 1, "b3")
    art.block(TOWER_X - 4, 14, 3, 1, "k0")
    for x in range(TOWER_X - 4, TOWER_X + 5, 2):
        art.dot(x, 16, "b7")
    for y in (24, 29, 34):
        art.dot(TOWER_X, y, "b6")


def _water(art: Canvas, rng: random.Random) -> None:
    for y in range(HORIZON, HEIGHT):
        depth = y - HORIZON
        x = -rng.randint(0, 6)
        while x < WIDTH:
            length = rng.randint(3 + depth // 3, 8 + depth)
            level = 6.2 * (depth / 27) ** 0.62 + rng.uniform(-0.5, 0.75)
            middle = x + length / 2
            level -= 1.7 * math.exp(-(((middle - SUN_X) / (20 + depth * 1.5)) ** 2))
            if depth < 9 and 286 < middle < 424:
                level += 1.7 - depth * 0.15
            if depth < 5 and 90 < middle < 245:
                level += 1.1
            art.block(x, y, length, 1, _ramp("w", level, 6))
            x += length
    for y in range(HORIZON + 1, 65):
        if rng.random() < 0.8:
            sway = rng.choice((-1, 0, 0, 1))
            art.block(TOWER_X - 1 + sway, y, 3, 1, "w5" if y < 56 else "w6")
    for x in (295, 308, 340, 353, 380, 405):
        for y in range(HORIZON + 1, HORIZON + 8, 2):
            art.block(x + rng.choice((-1, 0)), y, 2, 1, "g0")
    for _ in range(45):
        y = rng.randint(HORIZON + 6, HEIGHT - 1)
        length = 2 + (y - HORIZON) // 4
        art.block(rng.randrange(WIDTH), y, length, 1, "w3" if y < 60 else "w4")


def _glints(layers: list[Canvas], rng: random.Random) -> None:
    for y in range(HORIZON, HEIGHT):
        depth = y - HORIZON
        for _ in range(11 if depth < 16 else 8):
            x = round(rng.gauss(SUN_X, 4 + depth * 0.85))
            length = rng.randint(1, 3 + depth // 4)
            bright = abs(x - SUN_X) < 4 + depth * 0.5
            rng.choice(layers).block(x - length // 2, y, length, 1, "g1" if bright else "g0")
    for _ in range(60):
        x, y = rng.randrange(80, 440), rng.randint(HORIZON + 2, HEIGHT - 2)
        rng.choice(layers).block(x, y, rng.randint(1, 3), 1, "g0")


def _boats(ferry: Canvas, yachts: Canvas, rng: random.Random) -> None:
    ferry.sprite(206, 46, FERRY.split(), BOAT_KEYS)
    ferry.block(204, 59, 40, 1, "k0")
    ferry.block(209, 60, 42, 1, "k1")
    for x in range(244, 292, 4):
        ferry.block(x, 58 + rng.randint(0, 2), rng.randint(1, 4), 1, rng.choice(("k0", "k1")))
    ferry.block(211, 61, 26, 1, "w6")
    yachts.sprite(302, 46, YACHT.split(), BOAT_KEYS)
    yachts.block(303, 56, 7, 1, "k1")
    yachts.block(304, 58, 4, 1, "k1")
    yachts.sprite(138, 42, FAR_YACHT.split(), BOAT_KEYS)
    yachts.sprite(119, 43, FAR_YACHT.split(), BOAT_KEYS)
    yachts.sprite(392, 45, FAR_YACHT.split(), BOAT_KEYS)


def _birds(glide: Canvas, flap: Canvas) -> None:
    for x, y in ((262, 26), (271, 22), (277, 26), (206, 20), (214, 23), (252, 19)):
        glide.sprite(x, y, ("#...#", ".#.#.", "..#.."), {"#": "k2"})
        flap.sprite(x, y, (".....", ".###.", "#...#"), {"#": "k2"})


def _limb(art: Canvas, points, thick: int, thin: int) -> None:
    """A tapering branch through the points, lit along the side that faces the sun."""
    total = len(points) - 1
    for index, ((x1, y1), (x2, y2)) in enumerate(zip(points, points[1:])):
        steps = max(abs(x2 - x1), abs(y2 - y1))
        for step in range(steps + 1):
            along = (index + step / steps) / total
            width = round(thick + (thin - thick) * along)
            x, y = round(x1 + (x2 - x1) * step / steps), round(y1 + (y2 - y1) * step / steps)
            art.block(x, y, width, max(1, width // 2), "t0")
            if width > 2:
                art.dot(x + width - 2, y, "t1")
                art.dot(x + width // 2, y, "t1" if step % 3 else "t0")
            art.dot(x + width - 1, y, "t2" if step % 5 else "t1")


def _canopy(art: Canvas, clumps, blossom_count: int, sun_side: int, rng: random.Random) -> None:
    lit_leaves = []
    for centre_x, centre_y, radius_x, radius_y in clumps:
        ragged: dict = {}
        for y in range(centre_y - radius_y, centre_y + radius_y + 1):
            for x in range(centre_x - radius_x, centre_x + radius_x + 1):
                across, down = (x - centre_x) / radius_x, (y - centre_y) / radius_y
                leaf = ragged.setdefault((x // 4, y // 2), rng.random())
                if across**2 + down**2 + leaf * 0.38 > 1.08:
                    continue
                light = 1.25 + across * sun_side * 0.9 - down * 1.15 + (leaf - 0.5) * 1.5
                key = _ramp("l", light, 3)
                art.dot(x, y, key)
                if key in ("l2", "l3"):
                    lit_leaves.append((x, y))
    marks = {str(shade): f"r{shade}" for shade in range(4)}
    for x, y in rng.sample(lit_leaves, blossom_count):
        art.sprite(x - 2, y - 1, rng.choice(BLOSSOMS), marks)


def _shore(art: Canvas, rng: random.Random) -> None:
    for x in range(WIDTH):
        left = 60 + x * 0.12 + 1.4 * math.sin(x / 7) if x < 84 else 70 + (x - 84) * 0.3
        right = 61 + (WIDTH - x) * 0.17 + 1.2 * math.sin(x / 5)
        top = round(min(left, right))
        for y in range(top, HEIGHT):
            tone = 2.3 - (y - top) * 0.42 + rng.uniform(-0.3, 0.3)
            art.dot(x, y, _ramp("l" if y - top < 4 else "t", tone, 3 if y - top < 4 else 1))
    # Flax: stiff blades fanning from one root, with a flower stalk.
    for root_x, root_y in ((60, 68), (76, 70), (436, 69), (458, 66)):
        for lean in (-5, -3, -2, 0, 1, 3, 5):
            height = 9 - abs(lean) // 2
            for step in range(height):
                x = root_x + round(lean * (step / height) ** 1.4)
                art.dot(x, root_y - step, "l3" if lean > 1 and step > 2 else "l1")
        for step in range(13):
            art.dot(root_x + 1 + step // 6, root_y - step, "t1")
        art.sprite(root_x + 2, root_y - 14, ("1.", "01", "1.", "01"), {"0": "r0", "1": "r1"})


def _foreground(art: Canvas, rng: random.Random) -> None:
    _shore(art, rng)
    _limb(art, ((20, 66), (25, 55), (22, 44), (30, 32), (27, 18)), 9, 3)
    _limb(art, ((25, 50), (36, 41), (46, 30), (54, 17)), 6, 2)
    _limb(art, ((40, 36), (56, 32), (70, 25), (86, 25)), 4, 1)
    _limb(art, ((22, 46), (12, 37), (4, 27)), 5, 2)
    _canopy(art, LEFT_CANOPY, 46, 1, rng)
    _limb(art, ((479, 22), (468, 13), (452, 11), (438, 6)), 4, 1)
    _canopy(art, RIGHT_CANOPY, 17, -1, rng)


def _theme(selector: str, column: int) -> str:
    return "".join(f"{selector}.p-{key}{{stroke:{shades[column]}}}" for key, shades in PALETTE.items())


@lru_cache(maxsize=1)
def panorama() -> str:
    """The banner as a self-contained SVG string, identical on every call."""
    rng = random.Random(1840)
    scene, clouds, land, ferry, yachts, glide, flap, foreground = (Canvas() for _ in range(8))
    glints = [Canvas() for _ in range(3)]
    _sky(scene)
    _water(scene, rng)
    _clouds(clouds)
    _land(land, rng)
    _city(land, rng)
    _glints(glints, rng)
    _boats(ferry, yachts, rng)
    _birds(glide, flap)
    _foreground(foreground, rng)

    style = STYLE.replace("\n", "") + _theme("", 0) + _theme(":root[data-theme=dark] ", 1)
    shimmer = "".join(f'<g class="p-glint">{layer.paths()}</g>' for layer in glints)
    return (
        f'<svg class="panorama" xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {WIDTH} {HEIGHT}" '
        'preserveAspectRatio="xMidYMid slice" shape-rendering="crispEdges" aria-hidden="true" focusable="false">'
        # Strokes are centred on their line, so half a pixel down puts each run on its own row.
        f'<style>{style}</style><g transform="translate(0 .5)">{scene.paths()}'
        f'<g class="p-cloud">{clouds.paths()}</g>{land.paths()}{shimmer}'
        f'<g class="p-bob">{yachts.paths()}</g>'
        f'<g class="p-ferry"><g class="p-bob">{ferry.paths()}</g></g>'
        f'<g class="p-birds"><g class="p-glide">{glide.paths()}</g><g class="p-wing">{flap.paths()}</g></g>'
        f"{foreground.paths()}</g></svg>"
    )
