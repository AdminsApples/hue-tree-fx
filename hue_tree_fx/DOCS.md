# Hue Tree FX

Streams Christmas effects (candy cane, classic twinkle, red/green chase, warm shimmer, snow sparkle)
to a Hue Festavia and an optional TV backlight via the Hue Entertainment API.

## Install
1. Copy the `hue_tree_fx` folder into your Home Assistant `/addons` share (Samba or SSH).
2. Settings > Apps (Add-ons) > App store > menu > Check for updates; Hue Tree FX appears under Local apps. Install and start it.
3. Open **Tree FX** in the sidebar: Find/enter the bridge IP, press the bridge button, click Pair.
4. Load areas, choose your Entertainment area, set each light to Tree / TV backlight / Ignore, Save.
5. With the Mosquitto app installed, a light, a speed slider and a TV-mode select appear in HA automatically.

Notes: only one Entertainment area can stream at a time per bridge. The tree and TV lights must be in the same area.
