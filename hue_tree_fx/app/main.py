"""Hue Tree FX: effects engine, Hue Entertainment streaming, MQTT discovery and ingress UI."""

from __future__ import annotations

import asyncio
import json
import logging
import math
import os
import time
from dataclasses import asdict, dataclass, field, fields
from pathlib import Path

import aiomqtt
from aiohttp import web
from hue_entertainment import (
    EntertainmentSession,
    HueEntertainmentAPI,
    LightColorCommand,
    discover_bridges,
)

from .direct import DIRECT_EFFECTS, DirectEngine, is_direct
from .effects import BLACK, EFFECTS, TV_MODES, WARM, Color, make_effect, mix, scale

LOGGER = logging.getLogger("tree_fx")
DATA_DIR = Path(os.environ.get("DATA_DIR", "./data"))
FPS = 25
STATUS_CHECK_S = 15.0
RETRY_S = 10.0
ALLOWED_PEERS = {"172.30.32.2", "127.0.0.1", "::1"}  # Supervisor ingress + local

BASE = "hue_tree_fx"
AVAIL = f"{BASE}/status"
LIGHT_SET, LIGHT_STATE = f"{BASE}/light/set", f"{BASE}/light/state"
SPEED_SET, SPEED_STATE = f"{BASE}/speed/set", f"{BASE}/speed/state"
TV_SET, TV_STATE = f"{BASE}/tv/set", f"{BASE}/tv/state"


@dataclass
class State:
    on: bool = False
    effect: str = "candy_cane"
    brightness: int = 200  # 0-255
    speed: int = 50  # 1-100
    tv_mode: str = "match_tree"
    bridge_ip: str = ""
    app_key: str = ""
    client_key: str = ""
    area_id: str = ""
    assign: dict = field(default_factory=dict)  # light name -> tree | tv | off
    reverse_tree: bool = False
    direct_light_id: str = ""  # gradient light controlled through the REST API
    tv_area_id: str = ""  # TV-only entertainment area, streamed while a direct effect runs

    @property
    def has_bridge(self) -> bool:
        return bool(self.bridge_ip and self.app_key and self.client_key)

    @property
    def configured(self) -> bool:
        return self.has_bridge and bool(self.area_id)


ALL_EFFECTS = {**{k: v[0] for k, v in EFFECTS.items()}, **{k: v[0] for k, v in DIRECT_EFFECTS.items()}}


def load_state() -> State:
    try:
        raw = json.loads((DATA_DIR / "state.json").read_text())
        known = {f.name for f in fields(State)}
        return State(**{k: v for k, v in raw.items() if k in known})
    except (OSError, ValueError, TypeError):
        return State()


def save_state(st: State) -> None:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    tmp = DATA_DIR / "state.json.tmp"
    tmp.write_text(json.dumps(asdict(st), indent=2))
    tmp.replace(DATA_DIR / "state.json")


def split_channels(channels, assign: dict, reverse_tree: bool = False):
    """Return (tree_ids, tv_ids). Unassigned lights default to the tree."""
    tree, tv = [], []
    for ch in sorted(channels, key=lambda c: c.channel_id):
        role = assign.get(ch.name, "tree")
        if role == "tree":
            tree.append(ch.channel_id)
        elif role == "tv":
            tv.append(ch.channel_id)
    if reverse_tree:
        tree.reverse()
    return tree, tv


def to_cmd(channel_id: int, col: Color, k: float) -> LightColorCommand:
    def c(v: float) -> int:
        return int(max(0.0, min(1.0, v * k)) * 65535)

    return LightColorCommand(channel_id, c(col[0]), c(col[1]), c(col[2]))


class App:
    def __init__(self, session_factory=EntertainmentSession, direct_factory=DirectEngine) -> None:
        self.state = load_state()
        self.session_factory = session_factory
        self.direct_factory = direct_factory
        self.session = None
        self.direct = None
        self._direct_key = None
        self.status = "idle"
        self.areas: dict[str, list] = {}  # area id -> channels
        self.channels = []  # channels of the main area (for the web UI)
        self.tree_ids: list[int] = []
        self.tv_ids: list[int] = []
        self._fx_key = None
        self._tree_fx = None
        self._tv_fx = None
        self._tv_avg: Color = BLACK
        self._retry_at = 0.0
        self._next_check = 0.0
        self.mqtt: aiomqtt.Client | None = None

    # ---------- state changes ----------
    async def apply(self, patch: dict) -> None:
        st = self.state
        if "on" in patch:
            st.on = bool(patch["on"])
        if patch.get("effect") in ALL_EFFECTS:
            st.effect = patch["effect"]
        if "brightness" in patch:
            st.brightness = max(1, min(255, int(patch["brightness"])))
        if "speed" in patch:
            st.speed = max(1, min(100, int(patch["speed"])))
        if patch.get("tv_mode") in TV_MODES:
            st.tv_mode = patch["tv_mode"]
        save_state(st)
        await self.publish_state()

    async def configure(self, patch: dict) -> None:
        st = self.state
        for key in ("bridge_ip", "app_key", "client_key", "area_id", "direct_light_id", "tv_area_id"):
            if key in patch:
                setattr(st, key, str(patch[key]))
        if "assign" in patch:
            st.assign = {k: v for k, v in patch["assign"].items() if v in ("tree", "tv", "off")}
        if "reverse_tree" in patch:
            st.reverse_tree = bool(patch["reverse_tree"])
        save_state(st)
        await self.refresh_channels()
        await self.restart_stream()

    async def refresh_channels(self) -> None:
        self.areas, self.channels, self._fx_key = {}, [], None
        if not self.state.has_bridge:
            return
        api = HueEntertainmentAPI(self.state.bridge_ip, self.state.app_key)
        try:
            for area in await api.get_entertainment_areas():
                self.areas[area.id] = area.channels
        finally:
            await api.close()
        self.channels = self.areas.get(self.state.area_id, [])

    def layout(self):
        """(tree channel ids, tv channel ids, area to stream) for the selected effect."""
        st = self.state
        if is_direct(st.effect):
            chans = self.areas.get(st.tv_area_id, [])
            return [], sorted(c.channel_id for c in chans), st.tv_area_id
        tree, tv = split_channels(self.areas.get(st.area_id, []), st.assign, st.reverse_tree)
        return tree, tv, st.area_id

    def get_direct(self):
        st = self.state
        if not st.has_bridge:
            return None
        key = (st.bridge_ip, st.app_key)
        if self.direct is None or self._direct_key != key:
            self.direct = self.direct_factory(st.bridge_ip, st.app_key)
            self._direct_key = key
        return self.direct

    async def restart_stream(self) -> None:
        if self.session is not None:
            try:
                await self.session.stop()
            except Exception:  # noqa: BLE001
                LOGGER.exception("Error stopping stream")
        self._retry_at = 0.0

    # ---------- rendering ----------
    def build_frame(self, dt: float) -> list[LightColorCommand]:
        st = self.state
        direct = is_direct(st.effect)
        key = (st.effect, len(self.tree_ids), len(self.tv_ids), st.tv_mode)
        if key != self._fx_key:
            self._fx_key = key
            self._tree_fx = (
                make_effect(st.effect, len(self.tree_ids)) if self.tree_ids and not direct else None
            )
            same = st.tv_mode == "same_effect" and not direct
            self._tv_fx = make_effect(st.effect, len(self.tv_ids)) if self.tv_ids and same else None
        speed = st.speed / 100
        k = st.brightness / 255
        cmds: list[LightColorCommand] = []

        tree_cols = self._tree_fx.render(dt, speed) if self._tree_fx else []
        cmds += [to_cmd(i, c, k) for i, c in zip(self.tree_ids, tree_cols)]

        if self.tv_ids:
            if st.tv_mode == "same_effect" and self._tv_fx:
                tv_cols = self._tv_fx.render(dt, speed)
            else:
                src = tree_cols
                if direct and self.direct is not None:
                    src = [self.direct.avg]  # colour of the Festavia palette
                if st.tv_mode in ("match_tree", "same_effect") and src:
                    n = len(src)
                    target = tuple(sum(c[j] for c in src) / n for j in range(3))
                    self._tv_avg = mix(self._tv_avg, target, 1 - math.exp(-dt * 2.5))
                    base = scale(self._tv_avg, 0.7)
                elif st.tv_mode == "warm_glow":
                    base = scale(WARM, 0.35)
                else:
                    base = BLACK
                tv_cols = [base] * len(self.tv_ids)
            cmds += [to_cmd(i, c, k) for i, c in zip(self.tv_ids, tv_cols)]
        return cmds

    async def render_loop(self) -> None:
        last = time.monotonic()
        while True:
            await asyncio.sleep(1 / FPS)
            now = time.monotonic()
            dt, last = now - last, now
            try:
                await self.tick(now, dt)
            except Exception as err:  # noqa: BLE001
                self.status = f"error: {err}"
                LOGGER.warning("Stream error: %s", err)
                self._retry_at = now + RETRY_S
                try:
                    if self.session:
                        await self.session.stop()
                except Exception:  # noqa: BLE001
                    pass

    async def tick(self, now: float, dt: float) -> None:
        st = self.state
        if st.has_bridge and not self.areas:
            await self.refresh_channels()
        self.tree_ids, self.tv_ids, area = self.layout()
        if not (st.on and st.has_bridge and area and (self.tree_ids or self.tv_ids)):
            if self.session is not None and self.session.is_streaming:
                await self.session.stop()
            if not st.has_bridge:
                self.status = "not configured"
            elif st.on and is_direct(st.effect) and not st.tv_area_id:
                self.status = "direct effect running (no TV area set)"
            else:
                self.status = "idle"
            return
        if now < self._retry_at:
            return
        if self.session is None:
            self.session = self.session_factory(
                st.bridge_ip, st.app_key, st.client_key, idle_timeout=0
            )
        if not self.session.is_streaming or self.session.active_area != area:
            await self.session.start(area)
            self._next_check = now + STATUS_CHECK_S
            LOGGER.info("Streaming to area %s (%d tree / %d tv channels)", area,
                        len(self.tree_ids), len(self.tv_ids))
        if now >= self._next_check:
            self._next_check = now + STATUS_CHECK_S
            status, _ = await self.session.remote_status()
            if status != "active":
                raise RuntimeError(f"bridge ended the stream ({status or 'unknown'})")
        self.session.send(self.build_frame(dt))
        self.status = "streaming"

    async def direct_loop(self) -> None:
        while True:
            await asyncio.sleep(0.25)
            st = self.state
            engine = self.get_direct()
            if engine is None or not st.direct_light_id:
                continue
            run = st.on and is_direct(st.effect)
            try:
                await engine.tick(time.monotonic(), st, run)
            except Exception as err:  # noqa: BLE001
                LOGGER.warning("Direct control error: %s", err)
                engine.error = str(err)

    # ---------- MQTT ----------
    def light_payload(self) -> str:
        st = self.state
        return json.dumps({
            "state": "ON" if st.on else "OFF",
            "brightness": st.brightness,
            "effect": ALL_EFFECTS[st.effect],
            "color_mode": "brightness",
        })

    async def publish_state(self) -> None:
        c = self.mqtt
        if c is None:
            return
        try:
            await c.publish(LIGHT_STATE, self.light_payload(), retain=True)
            await c.publish(SPEED_STATE, str(self.state.speed), retain=True)
            await c.publish(TV_STATE, TV_MODES[self.state.tv_mode], retain=True)
        except aiomqtt.MqttError:
            LOGGER.debug("publish failed", exc_info=True)

    async def publish_discovery(self, c: aiomqtt.Client) -> None:
        device = {"identifiers": [BASE], "name": "Hue Tree FX", "manufacturer": "Home-built",
                  "model": "Entertainment streamer"}
        common = {"availability_topic": AVAIL, "device": device}
        items = {
            f"homeassistant/light/{BASE}/light/config": {
                **common, "name": None, "unique_id": f"{BASE}_light", "schema": "json",
                "command_topic": LIGHT_SET, "state_topic": LIGHT_STATE,
                "brightness": True, "supported_color_modes": ["brightness"],
                "effect": True, "effect_list": list(ALL_EFFECTS.values()),
            },
            f"homeassistant/number/{BASE}/speed/config": {
                **common, "name": "Effect speed", "unique_id": f"{BASE}_speed",
                "command_topic": SPEED_SET, "state_topic": SPEED_STATE,
                "min": 1, "max": 100, "step": 1, "mode": "slider", "icon": "mdi:speedometer",
            },
            f"homeassistant/select/{BASE}/tv/config": {
                **common, "name": "TV backlight mode", "unique_id": f"{BASE}_tv",
                "command_topic": TV_SET, "state_topic": TV_STATE,
                "options": list(TV_MODES.values()), "icon": "mdi:television-ambient-light",
            },
        }
        for topic, payload in items.items():
            await c.publish(topic, json.dumps(payload), retain=True)

    async def handle_mqtt(self, topic: str, payload: str) -> None:
        by_label = {v: k for k, v in ALL_EFFECTS.items()}
        tv_by_label = {v: k for k, v in TV_MODES.items()}
        patch: dict = {}
        if topic == LIGHT_SET:
            data = json.loads(payload)
            if "state" in data:
                patch["on"] = data["state"].upper() == "ON"
            if "brightness" in data:
                patch["brightness"] = data["brightness"]
            if "effect" in data:
                patch["effect"] = by_label.get(data["effect"])
            if patch.get("on") and "effect" not in patch:
                pass
        elif topic == SPEED_SET:
            patch["speed"] = float(payload)
        elif topic == TV_SET:
            patch["tv_mode"] = tv_by_label.get(payload)
        patch = {k: v for k, v in patch.items() if v is not None}
        if patch:
            await self.apply(patch)

    async def mqtt_loop(self) -> None:
        host = os.environ.get("MQTT_HOST")
        if not host:
            LOGGER.warning("MQTT not configured; running with the web UI only")
            return
        while True:
            try:
                async with aiomqtt.Client(
                    hostname=host,
                    port=int(os.environ.get("MQTT_PORT", "1883")),
                    username=os.environ.get("MQTT_USER") or None,
                    password=os.environ.get("MQTT_PASSWORD") or None,
                    will=aiomqtt.Will(AVAIL, "offline", retain=True),
                ) as c:
                    self.mqtt = c
                    await self.publish_discovery(c)
                    await c.publish(AVAIL, "online", retain=True)
                    await self.publish_state()
                    for t in (LIGHT_SET, SPEED_SET, TV_SET):
                        await c.subscribe(t)
                    async for msg in c.messages:
                        try:
                            await self.handle_mqtt(msg.topic.value, msg.payload.decode())
                        except (ValueError, KeyError):
                            LOGGER.warning("Bad MQTT command on %s", msg.topic.value)
            except aiomqtt.MqttError as err:
                LOGGER.warning("MQTT connection lost: %s", err)
            self.mqtt = None
            await asyncio.sleep(5)

    # ---------- web UI ----------
    def make_web_app(self) -> web.Application:
        @web.middleware
        async def only_ingress(request, handler):
            if os.environ.get("ALLOW_ANY_PEER") != "1" and request.remote not in ALLOWED_PEERS:
                raise web.HTTPForbidden()
            return await handler(request)

        app = web.Application(middlewares=[only_ingress])
        app.add_routes([
            web.get("/", self.h_index),
            web.get("/api/state", self.h_state),
            web.post("/api/discover", self.h_discover),
            web.post("/api/pair", self.h_pair),
            web.get("/api/areas", self.h_areas),
            web.get("/api/direct_lights", self.h_direct_lights),
            web.post("/api/config", self.h_config),
            web.post("/api/control", self.h_control),
        ])
        return app

    async def h_index(self, request):
        html = (Path(__file__).parent / "ui.html").read_text()
        return web.Response(text=html, content_type="text/html")

    async def h_state(self, request):
        st = asdict(self.state)
        st["paired"] = bool(st.pop("app_key") and st.pop("client_key"))
        return web.json_response({
            "state": st, "status": self.status,
            "effects": [{"id": k, "label": v, "engine": "direct" if is_direct(k) else "zones"}
                        for k, v in ALL_EFFECTS.items()],
            "tv_modes": TV_MODES,
            "direct_error": self.direct.error if self.direct else "",
            "lights": sorted({c.name for c in self.channels}),
        })

    async def h_discover(self, request):
        try:
            found = await discover_bridges(4.0)
        except Exception as err:  # noqa: BLE001
            return web.json_response({"error": str(err)}, status=500)
        return web.json_response([{"host": b.host, "name": b.name, "id": b.id} for b in found])

    async def h_pair(self, request):
        ip = (await request.json()).get("ip", "").strip()
        if not ip:
            return web.json_response({"error": "Enter the bridge IP"}, status=400)
        api = HueEntertainmentAPI(ip)
        try:
            keys = await api.pair("tree_fx#homeassistant")
        except Exception as err:  # noqa: BLE001
            return web.json_response({"error": str(err)}, status=400)
        finally:
            await api.close()
        await self.configure({"bridge_ip": ip, "app_key": keys["username"],
                              "client_key": keys["clientkey"]})
        return web.json_response({"ok": True})

    async def h_areas(self, request):
        if not (self.state.bridge_ip and self.state.app_key):
            return web.json_response({"error": "Not paired"}, status=400)
        api = HueEntertainmentAPI(self.state.bridge_ip, self.state.app_key)
        try:
            areas = await api.get_entertainment_areas()
        except Exception as err:  # noqa: BLE001
            return web.json_response({"error": str(err)}, status=500)
        finally:
            await api.close()
        return web.json_response([
            {"id": a.id, "name": a.name,
             "channels": [{"id": c.channel_id, "name": c.name} for c in a.channels]}
            for a in areas
        ])

    async def h_direct_lights(self, request):
        engine = self.get_direct()
        if engine is None:
            return web.json_response({"error": "Not paired"}, status=400)
        try:
            return web.json_response(await engine.lights())
        except Exception as err:  # noqa: BLE001
            return web.json_response({"error": str(err)}, status=500)

    async def h_config(self, request):
        await self.configure(await request.json())
        return web.json_response({"ok": True})

    async def h_control(self, request):
        await self.apply(await request.json())
        return web.json_response({"ok": True})

    # ---------- run ----------
    async def run(self) -> None:
        runner = web.AppRunner(self.make_web_app())
        await runner.setup()
        await web.TCPSite(runner, "0.0.0.0", int(os.environ.get("PORT", "8099"))).start()
        try:
            await self.refresh_channels()
        except Exception as err:  # noqa: BLE001
            LOGGER.warning("Could not load entertainment area yet: %s", err)
        await asyncio.gather(self.render_loop(), self.direct_loop(), self.mqtt_loop())
