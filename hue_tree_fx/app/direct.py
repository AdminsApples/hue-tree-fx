"""Direct control of a gradient light (Festavia) through the Hue v2 REST API.

REST is limited to roughly 10 requests a second, so these effects are slow palette changes
that the light itself fades between, not frame-by-frame animation.
"""

from __future__ import annotations

import logging
import random
from dataclasses import dataclass

import aiohttp

from .effects import AMBER, BLUE, CREAM, GOLD, GREEN, RED, WARM, Color

LOGGER = logging.getLogger("tree_fx.direct")

# CIE xy values (what the bridge expects) and an RGB stand-in used to colour-match the TV.
XY = {
    "red": (0.675, 0.322),
    "green": (0.17, 0.70),
    "gold": (0.52, 0.41),
    "amber": (0.56, 0.40),
    "warm": (0.4578, 0.41),
    "white": (0.3227, 0.329),
    "blue": (0.16, 0.07),
}
RGB: dict[str, Color] = {
    "red": RED, "green": GREEN, "gold": GOLD, "amber": AMBER, "warm": WARM,
    "white": CREAM, "blue": BLUE,
}
N_POINTS = 5


@dataclass
class Step:
    names: list[str]  # colour names for the gradient points
    modes: list[str]  # gradient modes to try, in order of preference
    wait: float  # seconds until the next step
    transition_ms: int  # fade time sent to the light
    effect: str | None = None  # Hue built-in effect (then names/modes are unused)

    @property
    def avg(self) -> Color:
        if not self.names:
            return WARM
        n = len(self.names)
        cols = [RGB[x] for x in self.names]
        return (sum(c[0] for c in cols) / n, sum(c[1] for c in cols) / n, sum(c[2] for c in cols) / n)


def _ms(seconds: float) -> int:
    return max(100, int(seconds * 10) * 100)


def _wait(speed: float, slow: float = 6.0, fast: float = 1.5) -> float:
    return max(1.0, slow - (slow - fast) * speed)


class Scatter:
    """Random-pixelated palette: every bulb a random colour from a small set, reshuffled slowly."""

    def __init__(self, palette: list[str], slow: float = 6.0, fast: float = 1.5, jitter: float = 0.0):
        self.palette, self.slow, self.fast, self.jitter = palette, slow, fast, jitter

    def step(self, speed: float) -> Step:
        names = [self.palette[i % len(self.palette)] for i in range(N_POINTS)]
        random.shuffle(names)
        wait = _wait(speed, self.slow, self.fast)
        if self.jitter:
            wait = max(1.0, wait * random.uniform(1 - self.jitter, 1 + self.jitter))
        return Step(names, ["random_pixelated"], wait, _ms(wait * 0.8))


class Rotating:
    """A cycle of colours shifted one place per step; the light fades between steps (scrolling bands)."""

    def __init__(self, cycle: list[str], modes: list[str], slow: float = 5.0, fast: float = 1.5):
        self.cycle, self.modes, self.slow, self.fast = cycle, modes, slow, fast
        self.offset = 0

    def step(self, speed: float) -> Step:
        names = [self.cycle[(self.offset + i) % len(self.cycle)] for i in range(N_POINTS)]
        self.offset += 1
        wait = _wait(speed, self.slow, self.fast)
        return Step(names, self.modes, wait, _ms(wait))


class Builtin:
    """One of the light's own effects (sparkle, glisten, ...); sent once and left to run."""

    def __init__(self, effect: str):
        self.effect = effect

    def step(self, speed: float) -> Step:
        return Step([], [], 60.0, 0, effect=self.effect)


TRAD = ["red", "green", "gold", "warm", "blue"]
BUILTIN = ["sparkle", "glisten", "candle", "fireplace", "prism", "cosmos", "enchant",
           "sunbeam", "opal", "underwater"]

DIRECT_EFFECTS = {
    "direct_traditional": ("Direct: Traditional multicolour", lambda: Scatter(TRAD, 7.0, 3.0)),
    "direct_twinkle": ("Direct: Twinkle", lambda: Scatter(TRAD, 3.2, 1.2, jitter=0.25)),
    "direct_peppermint": ("Direct: Peppermint scatter", lambda: Scatter(["red", "white"], 5.0, 1.8)),
    "direct_candy_bands": (
        "Direct: Candy cane bands",
        lambda: Rotating(["red", "white"], ["interpolated_palette"], 4.0, 1.5),
    ),
    "direct_xmas_wave": (
        "Direct: Christmas wave",
        lambda: Rotating(["red", "gold", "green", "warm"], ["interpolated_palette"], 5.0, 2.0),
    ),
    "direct_warm_glow": (
        "Direct: Warm glow", lambda: Scatter(["warm", "amber", "gold", "warm"], 9.0, 4.0, jitter=0.3)
    ),
}
for _e in BUILTIN:
    DIRECT_EFFECTS[f"hue_{_e}"] = (f"Hue: {_e.capitalize()}", (lambda e=_e: Builtin(e)))


def is_direct(effect_id: str) -> bool:
    return effect_id in DIRECT_EFFECTS


class DirectEngine:
    """Sends the steps of the selected effect to one light, at most about once a second."""

    def __init__(self, host: str, app_key: str) -> None:
        self.host, self.app_key = host, app_key
        self._session: aiohttp.ClientSession | None = None
        self._fx = None
        self._effect_id = ""
        self._brightness = -1
        self._next = 0.0
        self._lit = False
        self._builtin_running = False
        self._bad_modes: set[str] = set()
        self.avg: Color = WARM
        self.error = ""

    async def _http(self) -> aiohttp.ClientSession:
        if self._session is None or self._session.closed:
            self._session = aiohttp.ClientSession(
                headers={"hue-application-key": self.app_key},
                timeout=aiohttp.ClientTimeout(total=8),
                connector=aiohttp.TCPConnector(ssl=False),
            )
        return self._session

    async def close(self) -> None:
        if self._session and not self._session.closed:
            await self._session.close()

    async def lights(self) -> list[dict]:
        """Gradient-capable lights on the bridge."""
        s = await self._http()
        async with s.get(f"https://{self.host}/clip/v2/resource/light") as r:
            data = (await r.json()).get("data", [])
        out = []
        for light in data:
            if "gradient" not in light:
                continue
            out.append({
                "id": light["id"],
                "name": light.get("metadata", {}).get("name", light["id"]),
                "effects": light.get("effects_v2", {}).get("action", {}).get("effect_values", []),
            })
        return out

    async def put(self, light_id: str, body: dict) -> tuple[bool, str]:
        s = await self._http()
        try:
            async with s.put(f"https://{self.host}/clip/v2/resource/light/{light_id}", json=body) as r:
                if r.status == 429:
                    return False, "rate limited"
                payload = await r.json()
        except (aiohttp.ClientError, TimeoutError) as err:
            return False, str(err) or err.__class__.__name__
        errors = payload.get("errors") or []
        if errors:
            return False, "; ".join(e.get("description", str(e)) for e in errors)
        return True, ""

    def _body(self, step: Step, brightness: int) -> dict:
        body: dict = {"on": {"on": True}, "dimming": {"brightness": round(max(1, brightness) / 255 * 100, 1)}}
        if step.effect:
            body["effects_v2"] = {"action": {"effect": step.effect}}
            return body
        mode = next((m for m in step.modes if m not in self._bad_modes), step.modes[-1])
        body["gradient"] = {
            "points": [{"color": {"xy": {"x": XY[n][0], "y": XY[n][1]}}} for n in step.names],
            "mode": mode,
        }
        body["dynamics"] = {"duration": step.transition_ms}
        return body

    async def tick(self, now: float, st, run: bool) -> None:
        """run=True: animate. run=False: if we had the light on and the app was switched off, turn it off."""
        light_id = st.direct_light_id
        if not run:
            if self._lit and not st.on and light_id:
                await self.put(light_id, {"on": {"on": False}})
            self._lit = False
            self._fx, self._effect_id, self._builtin_running = None, "", False
            return
        if self._fx is None or self._effect_id != st.effect:
            self._fx = DIRECT_EFFECTS[st.effect][1]()
            self._effect_id = st.effect
            self._next = 0.0
            if self._builtin_running and not st.effect.startswith("hue_"):
                await self.put(light_id, {"effects_v2": {"action": {"effect": "no_effect"}}})
                self._builtin_running = False
        elif st.brightness != self._brightness:
            self._next = 0.0
        if now < self._next:
            return
        self._brightness = st.brightness
        step = self._fx.step(st.speed / 100)
        body = self._body(step, st.brightness)
        ok, err = await self.put(light_id, body)
        if ok:
            self.error, self._lit = "", True
            self._builtin_running = bool(step.effect)
            if step.names:
                self.avg = step.avg
            self._next = now + step.wait
            return
        if "mode" in err.lower() and len(step.modes) > 1:
            self._bad_modes.add(body["gradient"]["mode"])
            LOGGER.warning("Bridge rejected gradient mode %s; falling back", body["gradient"]["mode"])
            self._next = now + 0.5
        else:
            self.error = err
            LOGGER.warning("Direct control failed: %s", err)
            self._next = now + 10.0

