# Hue Tree FX – Home Assistant app repository

Christmas tree and TV backlight effects (candy cane, classic twinkle, red/green chase, warm shimmer,
snow sparkle) for Hue Festavia and gradient lights, streamed over the Hue Entertainment API and
controlled from Home Assistant via MQTT discovery.

## Install
1. Home Assistant: Settings > Apps (Add-ons) > App store > ⋮ > Repositories, add this repo's URL.
2. Install **Hue Tree FX**, start it, and open **Tree FX** in the sidebar.
3. Pair with the bridge, pick the Entertainment area, assign lights to Tree / TV backlight. See `hue_tree_fx/DOCS.md`.

## Develop
```
pip install hue-entertainment aiomqtt aiohttp
python tests/test_app.py
```
