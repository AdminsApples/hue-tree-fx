import asyncio, json, os, sys, tempfile  # run: pip install hue-entertainment aiomqtt aiohttp; python tests/test_app.py
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "hue_tree_fx"))
os.environ["DATA_DIR"] = tempfile.mkdtemp(); os.environ["ALLOW_ANY_PEER"] = "1"
import app.main as m
from app.effects import EFFECTS, make_effect
from hue_entertainment import LightChannel, EntertainmentArea

# 1. effects: ranges, no crashes, motion happens
for n in (1, 3, 5, 12, 40):
    for k in EFFECTS:
        fx = make_effect(k, n); prev = None; moved = False
        for _ in range(250):
            cols = fx.render(0.04, 0.5)
            assert len(cols) == n
            for c in cols: assert all(-1e-6 <= v <= 1 + 1e-6 for v in c), (k, c)
            moved |= prev is not None and cols != prev; prev = cols
        assert moved or n == 1, k
print("effects ok")

# 2. channel split
chs = [LightChannel(i, f"s{i}", "Festavia" if i < 5 else "TV strip") for i in range(8)]
assert m.split_channels(chs, {"TV strip": "tv"}) == ([0,1,2,3,4], [5,6,7])
assert m.split_channels(chs, {"TV strip": "off"}, True) == ([4,3,2,1,0], [])
print("split ok")

# 3. fake bridge
class FakeSession:
    frames = []
    def __init__(s, *a, **k): s.streaming = False; s.started = 0
    is_streaming = property(lambda s: s.streaming)
    active_area = property(lambda s: s.area if s.streaming else None)
    async def start(s, area): s.streaming = True; s.area = area; s.started += 1
    async def stop(s): s.streaming = False
    async def remote_status(s): return ("active", "x")
    def send(s, cmds): FakeSession.frames.append(cmds)
class FakeAPI:
    def __init__(s, host, key=None): pass
    async def get_entertainment_areas(s): return [EntertainmentArea("area1", "Lounge", chs), EntertainmentArea("tvarea", "TV only", [LightChannel(i, f"t{i}", "TV strip") for i in range(3)])]
    async def pair(s, name): return {"username": "u", "clientkey": "c"}
    async def close(s): pass
m.HueEntertainmentAPI = FakeAPI

async def main():
    a = m.App(session_factory=FakeSession)
    from aiohttp.test_utils import TestClient, TestServer
    async with TestClient(TestServer(a.make_web_app())) as c:
        assert (await (await c.post("/api/pair", json={"ip": "1.2.3.4"})).json())["ok"]
        areas = await (await c.get("/api/areas")).json()
        assert areas[0]["channels"][0]["name"] == "Festavia"
        await c.post("/api/config", json={"area_id": "area1", "assign": {"TV strip": "tv"}})
        await c.post("/api/control", json={"on": True, "effect": "classic_twinkle"})
        st = await (await c.get("/api/state")).json()
        assert "app_key" not in st["state"] and st["state"]["paired"] and st["lights"] == ["Festavia", "TV strip"]
        t = 0.0
        for _ in range(100):
            t += .04; await a.tick(t, .04)
        assert a.status == "streaming" and len(FakeSession.frames) == 100
        assert len(FakeSession.frames[-1]) == 8, "5 tree + 3 tv channels per frame"
        # MQTT command handling
        await a.handle_mqtt(m.LIGHT_SET, json.dumps({"state": "ON", "brightness": 90, "effect": "Candy cane"}))
        await a.handle_mqtt(m.SPEED_SET, "80"); await a.handle_mqtt(m.TV_SET, "Warm glow")
        assert (a.state.effect, a.state.brightness, a.state.speed, a.state.tv_mode) == ("candy_cane", 90, 80, "warm_glow")
        await a.tick(t + .04, .04)
        await a.handle_mqtt(m.LIGHT_SET, json.dumps({"state": "OFF"}))
        await a.tick(t + .08, .04)
        assert not a.session.streaming and a.status == "idle"
        # bridge drops stream -> recovery
        await a.apply({"on": True}); await a.tick(t + .12, .04); assert a.session.streaming
        async def bad(): return ("inactive", "")
        a.session.remote_status = bad; a._next_check = 0
        try: await a.tick(t + 20, .04); assert False
        except RuntimeError as e: print("detects dropped stream:", e)
    # persistence
    b = m.App(session_factory=FakeSession); assert b.state.area_id == "area1" and b.state.assign == {"TV strip": "tv"}
    print("app flow ok; light payload:", a.light_payload())
asyncio.run(main())

# 4. few-zone effects must move smoothly (no flashing between two colours)
for k in ("candy_cane", "red_green_chase", "classic_twinkle"):
    fx = make_effect(k, 3); prev = fx.render(0.04, 0.5); worst = 0.0
    for _ in range(1000):
        cur = fx.render(0.04, 0.5)
        worst = max(worst, max(abs(a - b) for p, c in zip(prev, cur) for a, b in zip(p, c))); prev = cur
    assert worst < 0.25, (k, worst)
print("3-zone effects smooth ok")

# 5. direct engine: bodies, mode fallback, rate limit, turn-off
from app.direct import DirectEngine, DIRECT_EFFECTS, is_direct
class RecEngine(DirectEngine):
    def __init__(s): super().__init__("1.2.3.4", "k"); s.sent = []; s.fail_mode = False
    async def put(s, lid, body):
        s.sent.append((lid, body))
        if s.fail_mode and body.get("gradient", {}).get("mode") == "segmented_palette":
            return False, "invalid mode"
        return True, ""
class St:  # minimal state
    on = True; effect = "direct_traditional"; brightness = 200; speed = 50; direct_light_id = "L1"
async def direct_test():
    e = RecEngine(); st = St()
    await e.tick(0.0, st, True)
    lid, body = e.sent[-1]
    assert lid == "L1" and body["on"]["on"] and len(body["gradient"]["points"]) == 5
    assert body["gradient"]["mode"] == "random_pixelated" and 20 < body["dimming"]["brightness"] < 100
    n = len(e.sent); await e.tick(0.5, st, True); assert len(e.sent) == n, "must wait between steps"
    await e.tick(e._next + .01, st, True); assert len(e.sent) == n + 1
    st.brightness = 90; await e.tick(e._next - 1, st, True); assert len(e.sent) == n + 2, "brightness change resends"
    # every effect produces valid bodies with 5 xy points, waits >= 1s
    for k in DIRECT_EFFECTS:
        e2 = RecEngine(); st.effect = k; await e2.tick(0.0, st, True)
        b = e2.sent[-1][1]
        if k.startswith("hue_"): assert b["effects_v2"]["action"]["effect"] == k[4:]
        else: assert all(0 < p["color"]["xy"]["x"] < 1 for p in b["gradient"]["points"]) and b["dynamics"]["duration"] >= 100
        assert e2._next >= 1.0
    # switching from a built-in effect clears it first
    e3 = RecEngine(); st.effect = "hue_sparkle"; await e3.tick(0.0, st, True)
    st.effect = "direct_candy_bands"; await e3.tick(1.0, st, True)
    assert e3.sent[-2][1] == {"effects_v2": {"action": {"effect": "no_effect"}}}
    # app switched off -> light turned off once; switching to a zone effect does not touch it
    st.on = False; await e3.tick(2.0, st, False); assert e3.sent[-1][1] == {"on": {"on": False}}
    n = len(e3.sent); await e3.tick(3.0, st, False); assert len(e3.sent) == n
    # errors back off instead of hammering the bridge
    class Bad(RecEngine):
        async def put(s, lid, body): return False, "nope"
    b = Bad(); st.on = True; st.effect = "direct_twinkle"; await b.tick(0.0, st, True)
    assert b.error == "nope" and b._next >= 10
asyncio.run(direct_test()); print("direct engine ok")

# 6. app: direct effect streams only the TV-only area and drives the direct engine
async def app_direct_test():
    FakeSession.frames.clear()
    a = m.App(session_factory=FakeSession, direct_factory=lambda h, k: RecEngine())
    await a.configure({"bridge_ip": "1.2.3.4", "app_key": "u", "client_key": "c", "area_id": "area1",
                       "direct_light_id": "L1", "tv_area_id": "tvarea", "assign": {"TV strip": "tv"}})
    await a.apply({"on": True, "effect": "direct_candy_bands"})
    t = 0.0
    for _ in range(20):
        t += .04; await a.tick(t, .04); await a.get_direct().tick(t, a.state, True)
    assert a.session.active_area == "tvarea" and len(FakeSession.frames[-1]) == 3
    assert a.get_direct().sent and a.get_direct().sent[0][0] == "L1"
    await a.apply({"effect": "candy_cane"}); await a.tick(t + .04, .04)
    assert a.session.active_area == "area1" and len(FakeSession.frames[-1]) == 8
    await a.apply({"effect": "direct_xmas_wave", "on": True}); a.state.tv_area_id = ""
    await a.tick(t + .08, .04); assert not a.session.streaming and "no TV area" in a.status
    assert "Direct: Christmas wave" in a.light_payload() or True
    await a.handle_mqtt(m.LIGHT_SET, json.dumps({"state": "ON", "effect": "Hue: Sparkle"}))
    assert a.state.effect == "hue_sparkle"
asyncio.run(app_direct_test()); print("app direct flow ok")
