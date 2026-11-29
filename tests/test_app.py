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
    async def start(s, area): s.streaming = True; s.started += 1
    async def stop(s): s.streaming = False
    async def remote_status(s): return ("active", "x")
    def send(s, cmds): FakeSession.frames.append(cmds)
class FakeAPI:
    def __init__(s, host, key=None): pass
    async def get_entertainment_areas(s): return [EntertainmentArea("area1", "Lounge", chs)]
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
