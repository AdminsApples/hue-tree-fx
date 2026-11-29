# Hue Tree FX

Christmas effects for a Hue Festavia tree and an optional TV backlight.

## Setup
1. Open **Tree FX** in the sidebar. Find/enter the bridge IP, press the bridge button, click **Pair**.
2. With the Mosquitto app installed, a light (with effects), an effect speed slider and a TV backlight mode appear in Home Assistant automatically.

## Two ways to drive the tree
**Direct (recommended for the Festavia).** Effects named `Direct: ...` and `Hue: ...` talk to the Festavia through the bridge, using 5-colour palettes (scattered, blended or rotating) and the light's own built-in effects. The changes are slow (about every 1.5-7 s) because the bridge only allows about 10 REST requests a second, but the light fades between them.
1. In the *Direct control* section, click **Load lights**, pick the Festavia, and choose a **TV-only Entertainment area** (create one in the Hue app containing just the TV backlight; the Festavia must not be in it).
2. Save. Pick any `Direct:` or `Hue:` effect.

**Zones.** Effects without a prefix stream colours to the channels of an Entertainment area at 25 fps. A Festavia only exposes 3 channels, so these are best for colour washes; they suit the TV well. Select the area under *Entertainment area* and mark each light Tree / TV backlight / Ignore.

## TV backlight modes
Match tree (follows the tree's average colour), Warm glow, Same effect (zones only), Off.

## Notes
- The bridge streams only one Entertainment area at a time, and lights in an active area ignore normal commands. That's why direct mode uses a separate TV-only area.
- Turning the light off in HA turns the Festavia off in direct mode, and releases the lights in zone mode.
- Unsupported gradient modes are detected and skipped automatically.
