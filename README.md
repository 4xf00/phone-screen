# phoen-screen

Design the screen of **vince** (a postmarketOS phone, msm8953) in your
browser, then push the design to the device with one button.

The phone has no desktop environment. Its screen is painted by writing
pixels straight into `/dev/fb0` (1080x2160, 32bpp). `phoen-screen` puts a
small editor in front of that: you drag elements around, see the result
rendered live, and sync it over SSH.

```
   ┌──────────────────┐   http://127.0.0.1:8787    ┌──────────────────┐
   │  phoen-screen    │──────────────────────────────▶│  vince           │
   │  editor (browser)│   JSON layout over ssh       │  phoen-screen   │
   │  renders preview │                               │  service → /dev/fb0
   └──────────────────┘                               └──────────────────┘
         ▲
         │  same renderer/render.py
         └────────────── shared code, one implementation
```

The preview is not an approximation. The editor asks the server for a PNG,
and the server renders it with `renderer/render.py` — the exact module the
device daemon uses to paint the panel. If it looks right in the browser, it
looks the same on the phone.

## Quick start

```bash
cd ~/Work/phoen-screen

./phoen-screen install     # copy renderer + fonts + service to vince
./phoen-screen serve       # editor at http://127.0.0.1:8787
```

Open the URL, drag the clock around, press **同步到 vince**.

## Commands

| Command | What it does |
|---|---|
| `./phoen-screen serve` | start the editor (also the preview/sync API) |
| `./phoen-screen sync` | push `layouts/current.json` to the device and restart its service |
| `./phoen-screen status` | device service state, backlight level, ambient light |
| `./phoen-screen shot` | capture the live framebuffer to a PNG |
| `./phoen-screen render` | render a layout to a PNG locally, no device needed |
| `./phoen-screen install` | install renderer, fonts and the systemd unit on the device |

The device is reached over SSH as the `vince` host in `~/.ssh/config`.
Override with `PHOEN_DEVICE=ssh user@host`.

## The layout format

A layout is plain JSON (`layouts/current.json`) with one section per
orientation. The panel itself is always the portrait 1080x2160 framebuffer;
landscape content is authored in a 2160x1080 space and rotated into the
panel, so it reads upright when the phone is held sideways.

```json
{
  "portrait": {
    "background": "#07090c",
    "elements": [
      {"id": "clock", "type": "digits", "value": "{HH}:{MM}",
       "x": 540, "y": 620, "height": 820, "color": "#e8f0ff",
       "accent": "#ffb04a", "max_width": 1000},
      {"id": "rule", "type": "rect", "x": 540, "y": 1660,
       "w": 900, "h": 4, "color": "#202a38"},
      {"id": "foot", "type": "text", "value": "{SS}  {DATE}  {BATT}",
       "x": 540, "y": 1740, "size": 54, "color": "#a8b8ce"}
    ]
  },
  "landscape": { "background": "#07090c", "elements": [] },
  "brightness": {
    "auto": true,
    "min_ratio": 0.0,
    "curve": [[0.0, 0.0], [1.0, 0.10], [3.0, 0.25], [6.0, 0.45],
              [10.0, 0.70], [18.0, 1.0]]
  }
}
```

### Element types

| Type | Keys | Notes |
|---|---|---|
| `digits` | `style`, `value`, `x`, `y`, `height`, `color`, `accent`, `weight`, `max_width`, `colon_style`, `colon_blink`, `ghost`, `glow`, `slant`, `card_color`, `border_color` | 6 styles: `bevel` (chamfered 7-seg), `rounded` (pill LED), `flip` (Solari split-flap cards), `matrix` (5×7 LED dot matrix), `minimal` (typographic), `outline` (neon tube) |
| `analog` | `style`, `x`, `y`, `radius`, `color`, `accent`, `face_color`, `border_color`, `show_seconds`, `show_numbers`, `smooth_sweep`, `glow` | 4 dial styles: `swiss` (Mondaine), `braun`, `chronograph`, `minimal` |
| `progress` | `shape`, `source`, `x`, `y`, `w`, `h`, `radius`, `thickness`, `segments`, `color`, `track_color`, `glow` | `shape`: `bar` / `ring` / `dots`; `source`: `seconds` / `minutes` / `day` / `battery` |
| `text` | `value`, `x`, `y`, `size`, `color`, `align`, `font`, `letter_spacing`, `bg_color`, `border_color`, `pad_x`, `pad_y`, `radius` | `font`: `sans` / `bold` / `mono` / `mono_bold` / `cjk`; supports pill badges & tracking |
| `rect` | `x`, `y`, `w`, `h`, `radius`, `color`, `border_color`, `border_width`, `opacity` | solid or rounded rectangle / divider |

### Placeholders

`{HH}` `{MM}` `{SS}` `{H12}` `{AMPM}` `{DATE}` `{DATE_CN}` `{YEAR}` `{MONTH_EN}`
`{DAY}` `{TIME}` `{WEEK}` `{WEEK_EN}` `{BATT}` `{BATT_NUM}` `{BATT_ICON}`
`{UPTIME}` — resolved on the device every frame, so the layout stays static.

## Hardware behaviour on the device

The daemon (`renderer/daemon.py`) owns the things that are properties of the
phone rather than of the design:

- **Orientation** — the accelerometer (lsm6dsl) picks portrait / landscape /
  reversed; the matching layout section is rendered and rotated into the panel.
- **Power key** — toggles the backlight.
- **Ambient light** — the LTRF216A sensor drives the backlight through the
  `brightness.curve` mapping. On vince the light path is partly blocked, so
  the sensor only reports under strong light; `min_ratio` sets the floor.
- **Burn-in** — the whole frame is shifted a few pixels every few minutes.

## Layout of this repo

| Path | Purpose |
|---|---|
| `renderer/layout.py` | layout schema, defaults, brightness curve |
| `renderer/presets.py` | 8 curated portrait + landscape clock face themes |
| `renderer/render.py` | the shared renderer (PIL) — preview and device |
| `renderer/daemon.py` | the device service: fb0, rotation, backlight, power key |
| `sync/server.py` | editor API: preview PNG + element boxes, sync, status |
| `editor/` | the browser editor (plain HTML/CSS/JS, no build step) |
| `layouts/current.json` | the design that gets pushed to the device |
| `systemd/phoen-screen.service` | the unit that runs on vince |
| `assets/fonts/` | fonts used by both sides, so preview == device |
| `tools/check_layout.py` | check a layout for overflow and bad centring |
| `tools/test_rotation.py` | verify the rotation mapping against the original code |

## Checks

```bash
python3 tools/check_layout.py            # geometry: overflow, centring, overlaps
python3 tools/check_layout.py --presets  # validate all built-in clock themes
python3 tools/test_rotation.py           # rotation mapping matches vince-clock
```

`test_rotation.py` pins the panel rotation to the mapping of the original
`vince-clock.py`, so the device keeps behaving exactly as before while the
styling becomes editable.

## Requirements

Workstation: `python3` with Pillow, `ssh`/`scp`, the `vince` host in
`~/.ssh/config`.

Device: `python3-pil` and `fonts-dejavu-core` / `fonts-wqy-microhei`
(installed by `phoen-screen install` if missing).

## Credits

The framebuffer approach follows the same ideas as
[kevinboone/fbclock](https://github.com/kevinboone/fbclock) (direct-to-framebuffer
drawing with a stride that is not width*4) and
[XtendedGreg/digital-clock-with-video](https://github.com/XtendedGreg/digital-clock-with-video)
(a configuration file driving a clock on a framebuffer). The rotation
mapping and the seven-segment face come from the original `vince-clock.py`
that this project replaces.
