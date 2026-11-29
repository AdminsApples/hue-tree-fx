"""Pure effect generators. Each effect renders a list of (r, g, b) floats (0-1) for n channels."""

from __future__ import annotations

import math
import random

Color = tuple[float, float, float]

RED: Color = (1.0, 0.0, 0.0)
GREEN: Color = (0.0, 0.75, 0.03)
GOLD: Color = (1.0, 0.42, 0.0)
WARM: Color = (1.0, 0.5, 0.14)
AMBER: Color = (1.0, 0.28, 0.02)
CREAM: Color = (1.0, 0.82, 0.62)
BLUE: Color = (0.03, 0.15, 1.0)
ICE: Color = (0.75, 0.9, 1.0)
DEEP_BLUE: Color = (0.0, 0.03, 0.2)
BLACK: Color = (0.0, 0.0, 0.0)


def mix(a: Color, b: Color, t: float) -> Color:
    return (a[0] + (b[0] - a[0]) * t, a[1] + (b[1] - a[1]) * t, a[2] + (b[2] - a[2]) * t)


def scale(c: Color, k: float) -> Color:
    return (c[0] * k, c[1] * k, c[2] * k)


def smoothstep(e0: float, e1: float, x: float) -> float:
    t = min(1.0, max(0.0, (x - e0) / (e1 - e0)))
    return t * t * (3 - 2 * t)


class Stripes:
    """Two colours scrolling along the string (candy cane, red/green chase)."""

    def __init__(self, n: int, a: Color, b: Color, crisp: float = 0.2) -> None:
        self.n, self.a, self.b = n, a, b
        self.small = n <= 6
        # With only a few zones, use a single slow, smooth wave instead of a flashing alternation.
        self.crisp = 0.5 if self.small else crisp
        self.width = n / 2 if self.small else max(1.0, n / 10)  # pixels per stripe
        self.phase = 0.0

    def render(self, dt: float, speed: float) -> list[Color]:
        rate = (0.12 + 0.6 * speed) if self.small else (0.4 + 3.0 * speed)
        self.phase += dt * rate
        lo, hi = 0.5 - self.crisp, 0.5 + self.crisp
        out = []
        for i in range(self.n):
            w = 0.5 + 0.5 * math.cos(math.pi * (i / self.width - self.phase))
            out.append(mix(self.a, self.b, smoothstep(lo, hi, w)))
        return out


class Twinkle:
    """Each light slowly fades between palette colours at its own pace."""

    def __init__(self, n: int, palette: list[Color] | None = None) -> None:
        self.n = n
        self.palette = palette or [RED, GREEN, GOLD, WARM, BLUE]
        self.cur = [self._pick(None) for _ in range(n)]
        self.nxt = [self._pick(c) for c in self.cur]
        self.slowness = 2.5 if n <= 6 else 1.0  # few zones: longer, calmer fades
        self.dur = [random.uniform(0.8, 2.4) * self.slowness for _ in range(n)]
        self.age = [random.uniform(0, d) for d in self.dur]

    def _pick(self, avoid: Color | None) -> Color:
        for _ in range(5):
            c = random.choice(self.palette)
            if c != avoid:
                break
        return scale(c, random.uniform(0.3, 1.0))

    def render(self, dt: float, speed: float) -> list[Color]:
        rate = 0.4 + 2.6 * speed
        out = []
        for i in range(self.n):
            self.age[i] += dt * rate
            if self.age[i] >= self.dur[i]:
                self.cur[i] = self.nxt[i]
                self.nxt[i] = self._pick(None)
                self.age[i] = 0.0
                self.dur[i] = random.uniform(0.8, 2.4) * self.slowness
            out.append(mix(self.cur[i], self.nxt[i], smoothstep(0, 1, self.age[i] / self.dur[i])))
        return out


class WarmShimmer:
    """Traditional warm-white fairy lights with a gentle flicker."""

    def __init__(self, n: int) -> None:
        self.n = n
        self.t = 0.0
        self.f1 = [random.uniform(0.6, 1.6) for _ in range(n)]
        self.f2 = [random.uniform(1.5, 3.5) for _ in range(n)]
        self.p1 = [random.uniform(0, 6.28) for _ in range(n)]
        self.p2 = [random.uniform(0, 6.28) for _ in range(n)]

    def render(self, dt: float, speed: float) -> list[Color]:
        self.t += dt * (0.4 + 1.6 * speed)
        out = []
        for i in range(self.n):
            tone = 0.5 + 0.5 * math.sin(self.t * self.f1[i] + self.p1[i])
            level = 0.62 + 0.38 * (0.5 + 0.5 * math.sin(self.t * self.f2[i] + self.p2[i]))
            out.append(scale(mix(AMBER, CREAM, tone * 0.6), level))
        return out


class SnowSparkle:
    """Cold blue base with random white sparkles."""

    def __init__(self, n: int) -> None:
        self.n = n
        self.level = [0.0] * n

    def render(self, dt: float, speed: float) -> list[Color]:
        decay = math.exp(-dt * 3.0)
        chance = (0.3 + 1.5 * speed) * dt
        out = []
        for i in range(self.n):
            self.level[i] *= decay
            if random.random() < chance:
                self.level[i] = 1.0
            out.append(mix(DEEP_BLUE, ICE, self.level[i]))
        return out


EFFECTS = {
    "candy_cane": ("Candy cane", lambda n: Stripes(n, RED, CREAM)),
    "classic_twinkle": ("Classic twinkle", lambda n: Twinkle(n)),
    "red_green_chase": ("Red/green chase", lambda n: Stripes(n, RED, GREEN, crisp=0.3)),
    "warm_shimmer": ("Warm shimmer", lambda n: WarmShimmer(n)),
    "snow_sparkle": ("Snow sparkle", lambda n: SnowSparkle(n)),
}

TV_MODES = {
    "match_tree": "Match tree",
    "warm_glow": "Warm glow",
    "same_effect": "Same effect",
    "off": "Off",
}


def make_effect(effect_id: str, n: int):
    return EFFECTS[effect_id][1](n)
