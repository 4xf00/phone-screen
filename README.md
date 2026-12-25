# phoen-screen

Design and run a multi-screen smart desk display & voice assistant on **vince**
(Redmi 5 Plus / msm8953, Debian 13 aarch64), painting pixels straight into
`/dev/fb0` (1080×2160, 32bpp) with zero desktop environment.

```
   ┌──────────────────┐   http://127.0.0.1:8787    ┌──────────────────────────────────┐
   │  phoen-screen    │───────────────────────────▶│  vince                           │
   │  editor (browser)│   JSON layout over ssh     │  phoen-screen.service → /dev/fb0 │
   │  renders preview │                            │  phoen-voice.service (Gemini)    │
   └──────────────────┘                            │    ├─ sherpa-onnx wake ("小豆小豆") │
         ▲                                         │    ├─ Holographic SQLite+HRR mem   │
         │  same renderer/render.py                │    ├─ ncm-cli + mpv (BT speaker)   │
         └────────────── shared code               │    └─ Doubao CLI agent delegation  │
                                                   └──────────────────────────────────┘
```

The browser preview uses `renderer/render.py` — the exact module the device
daemon runs on `vince`. What you design in the browser matches the panel
pixel-for-pixel.

## Features

### 5-Screen Smart Display (`phoen-screen.service`)
Tap the left half of the touchscreen to go to the previous screen, or the right
half for the next screen (auto-returns to Screen 1 after 5 min idle).

1. **主时钟 (Clock)** — Swiss Railway / Braun / Chronograph / Minimal analog dials, plus 6 digital styles (`bevel`, `rounded`, `flip`, `matrix`, `minimal`, `outline`), refreshed every minute or second depending on the layout.
2. **日历 (Calendar)** — Card / minimal / editorial monthly calendar with Chinese & English support, daily midnight refresh.
3. **天气 (Weather)** — Live temperature & 7-day forecast via Open-Meteo (zero API key), bespoke 2× vector icons, city search (`/api/geocode`), daily refresh.
4. **AI 额度 (Omarchy Agents)** — Displays AI subscription quotas, reset countdowns, and prepaid balances synced from the workstation via `phoen-screen sync-agents` (hourly timer).
5. **音乐 (Music Control)** — Interactive turntable UI controlling `ncm-cli` + `mpv` directly over Unix sockets (~6 ms latency). Supports **Play/Pause, Prev, Next, Volume −/+, and Progress Seek** via touch hit-testing while keeping left/right screen switching outside controls.

### Gemini Live Voice Assistant (`phoen-voice.service`)
- **Dual trigger**:
  - Local offline Chinese wake word via **sherpa-onnx** (`小豆小豆`, configurable with automatic Mandarin tone-3 sandhi expansion).
  - Hardware **Volume Up / Down** button to start or stop a conversation anytime.
- **Realtime audio**: Streams 16 kHz PCM from `hw:0,1` mic to Gemini Live (`realtimeInput.audio`, compatible with Gemini 2.5 / 3.x / 4 Live models) and plays 24 kHz PCM over Bluetooth speaker (`bluealsa`), suspending/resuming `mpv` automatically.
- **Sci-Fi Nebula HUD**: Large cached cosmic nebula overlay with state-reactive colors (listening / speaking / tool / connecting / error), orbital waveform core, starfield particles, and wrapped Chinese subtitles.
- **15 Local Tools + Google Search Grounding**:
  - Music: `music_control`, `music_play`, `music_discover` (favorite playlist, daily recommendations, FM, named playlists), `music_like`
  - Display & info: `switch_screen`, `screen_control` (brightness / auto-lux / power off), `get_device_info`
  - Time: `set_timer`, `alarm_pomodoro` (persistent alarms & Pomodoro cycles)
  - Dual-brain delegation: `doubao_agent` & `doubao_agent_status` (Hermes-style sync/background delegation to local `doubao` CLI with `--resume` session memory)
  - Long-term memory: `memory_remember`, `memory_search`, `memory_forget` backed by **Holographic local memory** (`renderer/memory.py`: SQLite WAL + CJK bigram FTS5 + 512-dim NumPy HRR associative vectors + conflict detection)
  - Session: `end_conversation`

## Quick start

```bash
cd ~/Work/phoen-screen

./phoen-screen install      # copy renderer, fonts, voice setup script & systemd units to vince
./phoen-screen sync         # push layouts/current.json to vince
./phoen-screen serve        # open editor at http://127.0.0.1:8787
```

Configure Gemini Live on the device (stored root-only in `/etc/phoen-screen/gemini.env`, `chmod 600`):

```bash
ssh vince
phoen-voice-setup
```

## Commands

| Command | What it does |
|---|---|
| `./phoen-screen serve` | start the browser editor & preview/sync API |
| `./phoen-screen sync` | push `layouts/current.json` to `vince` and restart display service |
| `./phoen-screen sync-agents` | push latest Omarchy agent quota snapshot to `vince` |
| `./phoen-screen status` | show device service state, backlight level, ambient light |
| `./phoen-screen shot` | capture live `/dev/fb0` framebuffer to a PNG |
| `./phoen-screen render` | render a layout/screen locally to PNG (no device needed) |
| `./phoen-screen install` | install renderer, assets, setup script, and systemd units on `vince` |

Override the SSH host with `PHOEN_DEVICE=user@host`.

## Hardware behaviour on the device

- **Orientation** — `lsm6dsl` accelerometer polled in a background thread so I2C reads never block touch events.
- **Ambient light & touch boost** — `ltrf216a` drives backlight via `brightness.curve`; touching the screen boosts brightness to 70% for 2 minutes before handing back to auto-lux.
- **Power key** — toggles the backlight cleanly.
- **Burn-in protection** — shifts the full frame ±28 px periodically (touch hit-testing compensates automatically).
- **Adaptive refresh** — per-screen `refresh_seconds` (auto-inferred: `1s` for seconds, `5s` playing music / `60s` paused, `60s` minute clock, `3600s` agents, `86400s` midnight-aligned calendar/weather).

## Repository layout

| Path | Purpose |
|---|---|
| `renderer/layout.py` | multi-screen schema, defaults, refresh cadence, brightness curve |
| `renderer/presets.py` | clock themes & multi-screen templates (calendar, weather, agents, music) |
| `renderer/render.py` | shared PIL renderer: clocks, widgets, music hitboxes, Nebula voice HUD |
| `renderer/daemon.py` | display daemon: mmap fb0, sensors, touch dispatch, IPC commands |
| `renderer/music.py` | zero-dep Unix socket client for `ncm-cli` + `mpv` |
| `renderer/weather.py` | zero-dep Open-Meteo weather & geocoding client |
| `renderer/agents.py` | Omarchy AI agent usage snapshot loader |
| `renderer/voice.py` | Gemini Live WebSocket daemon, sherpa-onnx wake word, 15 tools, Doubao CLI bridge |
| `renderer/memory.py` | Holographic local memory (SQLite FTS5 + CJK bigrams + NumPy HRR vectors) |
| `sync/server.py` | workstation editor HTTP API |
| `editor/` | browser editor (plain HTML/CSS/JS, no build step) |
| `layouts/current.json` | active 5-screen layout pushed to `vince` |
| `systemd/` | `phoen-screen.service`, `phoen-voice.service`, `phoen-screen-agents.{service,timer}` |
| `tools/setup-gemini-key.sh` | interactive Gemini API key, model, voice & wake word setup wizard |
| `tools/check_layout.py` | check layouts/presets for overflow, centring, overlaps |
| `tools/test_rotation.py` | verify forward & inverse coordinate rotation across all 4 orientations |

## Checks

```bash
python3 tools/check_layout.py
python3 tools/check_layout.py --presets
python3 tools/test_rotation.py
```

## Credits

The framebuffer approach follows [kevinboone/fbclock](https://github.com/kevinboone/fbclock)
and [XtendedGreg/digital-clock-with-video](https://github.com/XtendedGreg/digital-clock-with-video).
Local Chinese wake word spotting uses [sherpa-onnx](https://github.com/k2-fsa/sherpa-onnx).
