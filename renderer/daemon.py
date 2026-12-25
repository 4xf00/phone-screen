"""phoen-screen device daemon.

Runs on vince. Reads a layout JSON file, renders it to /dev/fb0 every
second, and handles the hardware bits that belong to the device rather
than to the design:

  * accelerometer orientation (background thread so I2C never blocks touch)
  * ambient light sensor drives the backlight (background thread)
  * touchscreen tap switches screens + temporarily boosts brightness to 70%
    and hands back to auto-lux after 2 minutes idle
  * idle auto-home returns to Screen 1 after 5 minutes without touch
  * power key toggles the backlight
  * pixel shift protects the panel from burn-in

The layout itself comes from the editor on the workstation, so this file
holds no styling.
"""

import datetime
import glob
import json
import mmap
import os
import random
import select
import signal
import struct
import sys
import threading
import time

from PIL import Image

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from renderer import agents as AAPI
from renderer import layout as L
from renderer import music as MAPI
from renderer import presets as P
from renderer import render as R
from renderer import weather as WAPI

FB = '/dev/fb0'
STRIDE = 4352
LAYOUT_PATH = os.environ.get('PHOEN_LAYOUT', '/etc/phoen-screen/layout.json')
STATE_PATH = '/run/phoen-screen.json'
VOICE_STATE_PATH = '/run/phoen-voice.json'
SCREEN_CMD_PATH = '/run/phoen-screen-cmd.json'

SHIFT_RANGE = 28
SHIFT_INTERVAL = float(os.environ.get('SHIFT_INTERVAL', '180'))
ACCEL_INTERVAL = 0.8
BRIGHT_INTERVAL = 2.0
EMA_ALPHA = 0.35
TOUCH_DEBOUNCE = 0.25
VERBOSE = os.environ.get('PHOEN_VERBOSE', '1') not in ('0', 'no', 'false')


def log(msg):
    print('%s' % msg, flush=True)


def read_int(path, default=0):
    try:
        with open(path) as f:
            return int(f.read().strip())
    except Exception:
        return default


def write_str(path, val):
    try:
        with open(path, 'w') as f:
            f.write(str(val))
    except Exception as e:
        log('write %s failed: %s' % (path, e))


class Backlight:
    def __init__(self):
        cands = sorted(glob.glob('/sys/class/backlight/*'))
        self.dir = cands[0] if cands else None
        self.on = True
        self.saved = 2048
        self.max = 4095
        if self.dir:
            self.max = read_int(os.path.join(self.dir, 'max_brightness'), 4095)
            cur = read_int(os.path.join(self.dir, 'brightness'), self.max // 2)
            self.saved = cur if cur > 0 else max(1, self.max // 2)

    def current(self):
        if not self.dir:
            return self.saved
        return read_int(os.path.join(self.dir, 'brightness'), self.saved)

    def set_level(self, val):
        if not self.dir:
            return
        val = max(1, min(self.max, int(val)))
        write_str(os.path.join(self.dir, 'brightness'), val)
        self.saved = val

    def set_off(self):
        if not self.dir:
            return
        write_str(os.path.join(self.dir, 'bl_power'), 4)
        write_str(os.path.join(self.dir, 'brightness'), 0)
        self.on = False

    def set_on(self):
        if not self.dir:
            return
        write_str(os.path.join(self.dir, 'bl_power'), 0)
        write_str(os.path.join(self.dir, 'brightness'), self.saved)
        self.on = True


class Framebuffer:
    """Persistent mmap framebuffer writer with safe os.write fallback."""

    def __init__(self, path=FB, size=R.PANEL_H * STRIDE):
        self.path = path
        self.size = size
        self.fd = None
        self.mm = None
        self._open()

    def _open(self):
        try:
            self.fd = os.open(self.path, os.O_RDWR)
            try:
                self.mm = mmap.mmap(
                    self.fd, self.size, mmap.MAP_SHARED,
                    mmap.PROT_WRITE | mmap.PROT_READ)
            except Exception as e:
                log('fb mmap unavailable (%s), using write fallback' % e)
                self.mm = None
        except Exception as e:
            log('fb open failed: %s' % e)
            self.fd = None
            self.mm = None

    def write(self, raw):
        if self.mm is not None:
            try:
                self.mm[:len(raw)] = raw
                return len(raw)
            except Exception:
                self.close()
                self._open()
        if self.fd is None:
            self._open()
        if self.fd is None:
            return 0
        os.lseek(self.fd, 0, os.SEEK_SET)
        written = 0
        while written < len(raw):
            written += os.write(self.fd, raw[written:])
        return written

    def close(self):
        if self.mm is not None:
            try:
                self.mm.close()
            except Exception:
                pass
            self.mm = None
        if self.fd is not None:
            try:
                os.close(self.fd)
            except Exception:
                pass
            self.fd = None


def find_power_dev():
    for p in sorted(glob.glob('/sys/class/input/event*')):
        try:
            with open(os.path.join(p, 'device/name')) as f:
                name = f.read().strip()
        except Exception:
            continue
        if 'pm8941_pwrkey' in name:
            return '/dev/input/' + os.path.basename(p)
    return None


def _has_cap_bit(path, bit):
    try:
        words = [int(w, 16) for w in open(path).read().strip().split()]
    except Exception:
        return False
    word_idx = bit // 64
    bit_off = bit % 64
    if word_idx >= len(words):
        return False
    return bool(words[len(words) - 1 - word_idx] & (1 << bit_off))


def find_touch_dev():
    """Find the touchscreen evdev node via BTN_TOUCH / ABS_MT_POSITION_X."""
    for p in sorted(glob.glob('/sys/class/input/event*')):
        key_cap = os.path.join(p, 'device/capabilities/key')
        abs_cap = os.path.join(p, 'device/capabilities/abs')
        if _has_cap_bit(key_cap, 330) or _has_cap_bit(abs_cap, 53):
            return '/dev/input/' + os.path.basename(p)
    for p in sorted(glob.glob('/sys/class/input/event*')):
        try:
            name = open(os.path.join(p, 'device/name')).read().strip().lower()
        except Exception:
            continue
        if any(k in name for k in ('touch', 'synaptics', 'goodix', 'focaltech', 'ft5')):
            return '/dev/input/' + os.path.basename(p)
    return None


def panel_to_logical_xy(px, py, rot):
    """Map raw touchscreen panel coords (0..1079, 0..2159) to (lx, ly, lw, lh).

    Exact inverse of render.to_panel / orig_panel for all four rotations:
      ROT=0 (portrait):           panel=(lx, ly)           -> (px, py)
      ROT=1 (landscape):          panel=(W-1-ly, lx)       -> (py, W-1-px)
      ROT=2 (portrait reversed):  panel=(W-1-lx, H-1-ly)   -> (W-1-px, H-1-py)
      ROT=3 (landscape reversed): panel=(ly, H-1-lx)       -> (H-1-py, px)
    """
    if rot == 1:
        return py, (R.PANEL_W - 1) - px, R.PANEL_H, R.PANEL_W
    if rot == 2:
        return (R.PANEL_W - 1) - px, (R.PANEL_H - 1) - py, R.PANEL_W, R.PANEL_H
    if rot == 3:
        return (R.PANEL_H - 1) - py, px, R.PANEL_H, R.PANEL_W
    return px, py, R.PANEL_W, R.PANEL_H


def panel_to_logical_x(px, py, rot):
    """Backward-compatible wrapper returning (lx, logical_w)."""
    lx, _, lw, _ = panel_to_logical_xy(px, py, rot)
    return lx, lw


def hit_test_music(scr, orientation, lx, ly):
    """Test whether logical tap (lx, ly) hits an interactive music control.

    Returns ``(action, value)`` or ``(None, None)`` if outside all controls.
    """
    sec = (scr or {}).get(orientation) or {}
    for el in reversed(sec.get('elements') or []):
        if not el.get('visible', True) or el.get('type') != 'music':
            continue
        zones = R.music_hit_zones(el, orientation)
        for name in ('toggle', 'prev', 'next', 'vol_down', 'vol_up'):
            rect = zones.get(name)
            if rect and rect[0] <= lx <= rect[2] and rect[1] <= ly <= rect[3]:
                return name, None
        srect = zones.get('seek')
        if srect and srect[0] <= lx <= srect[2] and srect[1] <= ly <= srect[3]:
            tx0, tx1 = zones.get('seek_track', (srect[0], srect[2]))
            frac = max(0.0, min(1.0, (lx - tx0) / max(1.0, float(tx1 - tx0))))
            return 'seek', frac
    return None, None


def find_accel():
    for d in sorted(glob.glob('/sys/bus/iio/devices/iio:device*')):
        try:
            with open(os.path.join(d, 'name')) as f:
                if f.read().strip() == 'lsm6dsl_accel':
                    return d
        except Exception:
            continue
    return None


def read_accel_xy(d):
    """Read only X and Y axes (Z is unused for portrait/landscape orientation)."""
    if not d:
        return None
    try:
        ax = int(open(os.path.join(d, 'in_accel_x_raw')).read())
        ay = int(open(os.path.join(d, 'in_accel_y_raw')).read())
        return ax, ay
    except Exception:
        return None


def orient_from_accel(ax, ay):
    """0 portrait, 1 landscape, 2 portrait reversed, 3 landscape reversed."""
    if abs(ax) > abs(ay) * 1.3 and abs(ax) > 3000:
        return 3 if ax > 0 else 1
    if abs(ay) > abs(ax) * 1.3 and abs(ay) > 3000:
        return 0 if ay > 0 else 2
    return None


def find_lux_input():
    for d in sorted(glob.glob('/sys/bus/iio/devices/iio:device*')):
        try:
            with open(os.path.join(d, 'name')) as f:
                if f.read().strip() != 'ltrf216a':
                    continue
        except Exception:
            continue
        p = os.path.join(d, 'in_illuminance_input')
        if os.path.exists(p):
            return p
    return None


def read_lux(path):
    if not path:
        return None
    try:
        with open(path) as f:
            return float(f.read().strip())
    except Exception:
        return None


class SensorPoller:
    """Poll slow I2C/IIO sensors (accel + lux) off the main event loop.

    On msm8953 / vince each IIO sysfs read can take 300-650ms; keeping them
    in a dedicated background thread guarantees the main loop stays in
    select() and reacts to touchscreen taps in <1ms.
    """

    def __init__(self, accel_dir, lux_path):
        self.accel_dir = accel_dir
        self.lux_path = lux_path
        self._lock = threading.Lock()
        self._accel = None
        self._accel_seq = 0
        self._lux = None
        self._lux_seq = 0
        self._stop = False
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()

    def _run(self):
        last_accel = 0.0
        last_lux = 0.0
        while not self._stop:
            now = time.time()
            if self.accel_dir and (now - last_accel) >= ACCEL_INTERVAL:
                last_accel = now
                vals = read_accel_xy(self.accel_dir)
                if vals is not None:
                    with self._lock:
                        self._accel = vals
                        self._accel_seq += 1
            if self.lux_path and (now - last_lux) >= BRIGHT_INTERVAL:
                last_lux = now
                lux = read_lux(self.lux_path)
                if lux is not None:
                    with self._lock:
                        self._lux = lux
                        self._lux_seq += 1
            time.sleep(0.15)

    def latest_accel(self, last_seq):
        with self._lock:
            if self._accel_seq != last_seq:
                return self._accel, self._accel_seq
        return None, last_seq

    def latest_lux(self, last_seq):
        with self._lock:
            if self._lux_seq != last_seq:
                return self._lux, self._lux_seq
        return None, last_seq


def read_battery():
    for p in ('/sys/class/power_supply/qcom-battery/capacity',
              '/sys/class/power_supply/battery/capacity'):
        try:
            with open(p) as f:
                return int(f.read().strip())
        except Exception:
            continue
    return None


def read_uptime():
    try:
        with open('/proc/uptime') as f:
            secs = int(float(f.read().split()[0]))
        days, rem = divmod(secs, 86400)
        hrs, rem = divmod(rem, 3600)
        mins = rem // 60
        if days > 0:
            return '%dd %dh' % (days, hrs)
        if hrs > 0:
            return '%dh %dm' % (hrs, mins)
        return '%dm' % mins
    except Exception:
        return ''


def load_layout():
    try:
        with open(LAYOUT_PATH) as f:
            return L.normalize(json.load(f))
    except Exception as e:
        log('layout load failed (%s), using builtin default' % e)
        return P.default_layout()


def agents_mtime():
    try:
        return os.path.getmtime(AAPI.SNAPSHOT_PATH)
    except OSError:
        return 0


def layout_mtime():
    try:
        return os.path.getmtime(LAYOUT_PATH)
    except OSError:
        return 0


def _file_mtime(path):
    try:
        return os.path.getmtime(path)
    except OSError:
        return 0


def read_voice_state():
    try:
        with open(VOICE_STATE_PATH) as f:
            data = json.load(f)
        if not isinstance(data, dict) or not data.get('active'):
            return None
        # Auto-expire stale HUD (> 90s without updates)
        if (time.time() - float(data.get('ts') or 0)) > 90.0:
            return None
        return data
    except Exception:
        return None


def pop_screen_cmd():
    if not os.path.exists(SCREEN_CMD_PATH):
        return None
    try:
        with open(SCREEN_CMD_PATH) as f:
            cmd = json.load(f)
    except Exception:
        cmd = None
    try:
        os.unlink(SCREEN_CMD_PATH)
    except OSError:
        pass
    return cmd if isinstance(cmd, dict) else None


def resolve_screen_target(layout, target):
    """Map a target name/id/number to a 0-based screen index, or None."""
    screens = layout.get('screens') or []
    if not screens:
        return None
    t = str(target or '').strip().lower()
    if t.isdigit():
        idx = int(t) - 1
        return idx if 0 <= idx < len(screens) else None
    aliases = {
        'clock': ('clock', '主时钟', '时钟', 'digits', 'analog'),
        'calendar': ('calendar', '日历'),
        'weather': ('weather', '天气'),
        'agents': ('agents', 'ai', '额度', 'ai 额度'),
        'music': ('music', '音乐'),
    }
    keys = aliases.get(t, (t,))
    for i, s in enumerate(screens):
        sid = str(s.get('id') or '').lower()
        sname = str(s.get('name') or '').lower()
        if sid in keys or sname in keys:
            return i
        for o in ('landscape', 'portrait'):
            for e in (s.get(o) or {}).get('elements') or []:
                if str(e.get('type') or '').lower() in keys:
                    return i
    return None


def write_state(screen_idx, layout, rot, bl_on, boosted=False):
    try:
        screens = layout.get('screens') or []
        name = screens[screen_idx].get('name', '') if screen_idx < len(screens) else ''
        with open(STATE_PATH, 'w') as f:
            json.dump({
                'screen_index': screen_idx,
                'screen_count': len(screens),
                'screen_name': name,
                'rotation': rot,
                'backlight': bl_on,
                'brightness_boost': boosted,
            }, f, ensure_ascii=False)
    except Exception:
        pass


def prefetch_weather(layout):
    """Warm weather caches in background for any weather elements in layout."""
    for scr in (layout.get('screens') or []):
        for orient in ('portrait', 'landscape'):
            for el in (scr.get(orient) or {}).get('elements') or []:
                if el.get('type') == 'weather':
                    WAPI.get_weather(el, blocking=False)


def apply_auto_brightness(bl, bright_ema, bcfg, force=False):
    """Compute and apply backlight level from ambient lux EMA."""
    if not bl.on or not bl.dir or bright_ema is None:
        return
    if not bcfg.get('auto', True):
        return
    ratio = L.lux_to_ratio(bright_ema, bcfg.get('curve'))
    if ratio is None:
        return
    lo = max(1, int(bl.max * float(bcfg.get('min_ratio', 0.0) or 0.0)))
    want = max(lo, min(bl.max, int(ratio * bl.max)))
    cur = bl.current()
    thresh = 0 if force else max(40, int(bl.max * 0.02))
    if abs(want - cur) >= thresh:
        bl.set_level(want)
        log('auto brightness: lux=%.2f -> %d' % (bright_ema, want))


def compute_next_draw(now, interval):
    """Schedule next frame aligned to wall-clock boundaries."""
    interval = max(1, int(interval or 1))
    if interval <= 1:
        return int(now) + 1
    if interval == 60:
        return (int(now) // 60 + 1) * 60
    if interval >= 86400:
        # Next local midnight (+1s) so daily calendar/weather flips cleanly
        dt = datetime.datetime.now().replace(
            hour=0, minute=0, second=1, microsecond=0
        ) + datetime.timedelta(days=1)
        return dt.timestamp()
    return now + interval


def main():
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))

    write_str('/sys/class/graphics/fb0/blank', 0)
    write_str('/sys/class/graphics/fbcon/cursor_blink', 0)

    bl = Backlight()
    fb = Framebuffer()
    log('backlight dir=%s max=%s fb_mmap=%s' % (bl.dir, bl.max, fb.mm is not None))

    pwr_path = find_power_dev()
    pwr_fd = None
    if pwr_path:
        try:
            pwr_fd = os.open(pwr_path, os.O_RDONLY | os.O_NONBLOCK)
        except Exception as e:
            log('open power dev failed: %s' % e)
    log('power device=%s' % pwr_path)

    touch_path = find_touch_dev()
    touch_fd = None
    if touch_path:
        try:
            touch_fd = os.open(touch_path, os.O_RDONLY | os.O_NONBLOCK)
        except Exception as e:
            log('open touch dev failed: %s' % e)
    log('touch device=%s' % touch_path)

    accel_dir = find_accel()
    lux_path = find_lux_input()
    log('accel dir=%s lux=%s' % (accel_dir, lux_path))
    sensors = SensorPoller(accel_dir, lux_path)

    rot = 1
    pressed = False
    touch_down = False
    touch_pending = False
    touch_x = R.PANEL_W // 2
    touch_y = R.PANEL_H // 2
    last_touch_ts = 0.0
    last_interact_ts = time.time()
    boost_until = 0.0
    next_draw = 0.0
    last_find = 0.0
    accel_seq = 0
    lux_seq = 0
    cand = None
    cand_count = 0
    bright_ema = None
    dx = dy = 0
    next_shift = time.time() + SHIFT_INTERVAL
    layout = load_layout()
    layout_stamp = layout_mtime()
    agents_stamp = agents_mtime()
    weather_ver = WAPI.version()
    music_ver = MAPI.version()
    voice_stamp = _file_mtime(VOICE_STATE_PATH)
    voice_state = read_voice_state()
    screen_idx = layout.get('active_screen', 0) % max(1, len(layout['screens']))
    warmup_queue = [i for i in range(len(layout['screens'])) if i != screen_idx]
    write_state(screen_idx, layout, rot, bl.on, boosted=False)
    prefetch_weather(layout)

    while True:
        now = time.time()

        if agents_mtime() != agents_stamp:
            agents_stamp = agents_mtime()
            scr_cur = layout['screens'][screen_idx % len(layout['screens'])]
            if any(e.get('type') == 'agents'
                   for o in ('portrait', 'landscape')
                   for e in (scr_cur.get(o) or {}).get('elements') or []):
                next_draw = 0.0
            log('agents snapshot reloaded')

        if WAPI.version() != weather_ver:
            weather_ver = WAPI.version()
            scr_cur = layout['screens'][screen_idx % len(layout['screens'])]
            if any(e.get('type') == 'weather'
                   for o in ('portrait', 'landscape')
                   for e in (scr_cur.get(o) or {}).get('elements') or []):
                next_draw = 0.0
            log('weather data updated')

        if MAPI.version() != music_ver:
            music_ver = MAPI.version()
            scr_cur = layout['screens'][screen_idx % len(layout['screens'])]
            if any(e.get('type') == 'music'
                   for o in ('portrait', 'landscape')
                   for e in (scr_cur.get(o) or {}).get('elements') or []):
                next_draw = 0.0
            log('music state updated')

        # Watch Gemini Live voice HUD updates
        v_mt = _file_mtime(VOICE_STATE_PATH)
        if v_mt != voice_stamp:
            voice_stamp = v_mt
            prev_active = bool(voice_state and voice_state.get('active'))
            voice_state = read_voice_state()
            now_active = bool(voice_state and voice_state.get('active'))
            if now_active:
                if not bl.on:
                    bl.set_on()
                last_interact_ts = now
                boost_ratio = float(layout.get('brightness', {}).get('touch_boost_ratio', 0.70) or 0.0)
                boost_secs = int(layout.get('brightness', {}).get('touch_boost_seconds', 120) or 0)
                if boost_ratio > 0 and boost_secs > 0 and bl.dir:
                    target_b = max(1, min(bl.max, int(round(bl.max * boost_ratio))))
                    bl.set_level(max(bl.current(), target_b))
                    boost_until = now + boost_secs
                next_draw = 0.0
            elif prev_active:
                next_draw = 0.0

        # Watch external commands (e.g. from voice assistant)
        scmd = pop_screen_cmd()
        if scmd:
            act = scmd.get('action')
            if act == 'switch_screen':
                t_idx = resolve_screen_target(layout, scmd.get('target'))
                if t_idx is not None:
                    screen_idx = t_idx
                    if not bl.on:
                        bl.set_on()
                    last_interact_ts = now
                    next_draw = 0.0
                    write_state(screen_idx, layout, rot, bl.on,
                                boosted=(boost_until > now))
                    log('cmd(switch_screen): -> screen %d/%d (%s)'
                        % (screen_idx + 1, len(layout['screens']),
                           layout['screens'][screen_idx].get('name', '')))
            elif act == 'screen_control':
                sub = str(scmd.get('cmd') or '')
                if sub == 'power_off':
                    boost_until = 0.0
                    bl.set_off()
                    write_state(screen_idx, layout, rot, bl.on, boosted=False)
                    log('cmd(screen_control): screen off')
                elif sub == 'power_on':
                    bl.set_on()
                    last_interact_ts = now
                    next_draw = 0.0
                    write_state(screen_idx, layout, rot, bl.on,
                                boosted=(boost_until > now))
                    log('cmd(screen_control): screen on')
                elif sub == 'brightness_auto':
                    boost_until = 0.0
                    if not bl.on:
                        bl.set_on()
                    apply_auto_brightness(bl, bright_ema, bcfg, force=True)
                    write_state(screen_idx, layout, rot, bl.on, boosted=False)
                    log('cmd(screen_control): brightness auto')
                elif sub in ('brightness_set', 'brightness_up', 'brightness_down') and bl.dir:
                    if not bl.on:
                        bl.set_on()
                    cur_pct = (bl.current() / float(max(1, bl.max))) * 100.0
                    if sub == 'brightness_set':
                        try:
                            pct = max(5.0, min(100.0, float(scmd.get('level', cur_pct))))
                        except Exception:
                            pct = cur_pct
                    elif sub == 'brightness_up':
                        pct = min(100.0, cur_pct + 20.0)
                    else:
                        pct = max(5.0, cur_pct - 20.0)
                    want = max(1, min(bl.max, int(round(bl.max * pct / 100.0))))
                    bl.set_level(want)
                    # Hold manual brightness for 30 min so auto-lux doesn't overwrite immediately
                    boost_until = now + 1800
                    last_interact_ts = now
                    next_draw = 0.0
                    write_state(screen_idx, layout, rot, bl.on, boosted=True)
                    log('cmd(screen_control): %s -> %d (%.0f%%)' % (sub, want, pct))

        if layout_mtime() != layout_stamp:
            layout = load_layout()
            layout_stamp = layout_mtime()
            screen_idx = layout.get('active_screen', 0) % max(1, len(layout['screens']))
            warmup_queue = [i for i in range(len(layout['screens'])) if i != screen_idx]
            last_interact_ts = now
            next_draw = 0.0
            write_state(screen_idx, layout, rot, bl.on, boosted=(boost_until > now))
            prefetch_weather(layout)
            log('layout reloaded (screens=%d active=%d)'
                % (len(layout['screens']), screen_idx))

        # Idle auto-home back to Screen 1 (default 5 minutes)
        auto_home = int(layout.get('auto_home_seconds', 300) or 0)
        if (bl.on and auto_home > 0 and screen_idx != 0
                and len(layout['screens']) > 1
                and (now - last_interact_ts) >= auto_home):
            screen_idx = 0
            last_interact_ts = now
            next_draw = 0.0
            write_state(screen_idx, layout, rot, bl.on, boosted=(boost_until > now))
            log('auto-home: idle %ds -> screen 1/%d (%s)'
                % (auto_home, len(layout['screens']),
                   layout['screens'][0].get('name', '')))

        # Burn-in pixel shift
        if now >= next_shift:
            while True:
                ndx = random.randint(-SHIFT_RANGE, SHIFT_RANGE)
                ndy = random.randint(-SHIFT_RANGE, SHIFT_RANGE)
                if abs(ndx - dx) >= 8 or abs(ndy - dy) >= 8:
                    break
            dx, dy = ndx, ndy
            next_shift = now + SHIFT_INTERVAL
            next_draw = 0.0
            log('pixel shift -> %d,%d' % (dx, dy))

        # Non-blocking orientation check from background sensor thread
        vals, accel_seq = sensors.latest_accel(accel_seq)
        if vals:
            want = orient_from_accel(*vals)
            if want is not None:
                if want == rot:
                    cand = None
                    cand_count = 0
                else:
                    if want == cand:
                        cand_count += 1
                    else:
                        cand = want
                        cand_count = 1
                    if cand_count >= 2:
                        rot = cand
                        cand = None
                        cand_count = 0
                        warmup_queue = [i for i in range(len(layout['screens']))
                                        if i != screen_idx]
                        next_draw = 0.0
                        log('orientation -> %d' % rot)

        # Non-blocking ambient lux update + touch boost expiry handoff
        bcfg = layout.get('brightness', {})
        lux, lux_seq = sensors.latest_lux(lux_seq)
        if lux is not None:
            bright_ema = (lux if bright_ema is None else
                          bright_ema + (lux - bright_ema) * EMA_ALPHA)
            if boost_until == 0.0 or now >= boost_until:
                apply_auto_brightness(bl, bright_ema, bcfg, force=False)

        if boost_until > 0.0 and now >= boost_until:
            boost_until = 0.0
            write_state(screen_idx, layout, rot, bl.on, boosted=False)
            log('brightness: touch boost expired -> auto-lux')
            apply_auto_brightness(bl, bright_ema, bcfg, force=True)

        # Render frame
        if bl.on and now >= next_draw:
            orientation = 'landscape' if rot in (1, 3) else 'portrait'
            scr = layout['screens'][screen_idx % len(layout['screens'])]
            ref_sec = L.screen_refresh_seconds(scr, orientation)
            ctx = {
                'now': datetime.datetime.now(),
                'battery': read_battery(),
                'uptime': read_uptime(),
                'music_allow_demo': False,
                'voice': voice_state,
            }
            has_music = any(
                e.get('type') == 'music' and e.get('visible', True)
                for e in ((scr.get(orientation) or {}).get('elements') or [])
            )
            if has_music:
                m_state = MAPI.get_music_state(allow_demo=False)
                ctx['music_override'] = m_state
                if not int(scr.get('refresh_seconds', 0) or 0):
                    ref_sec = 5 if m_state.get('status') == 'playing' else 60
            try:
                t0 = time.perf_counter()
                img = R.render(orientation, layout, ctx, screen_index=screen_idx)
                img = R.to_panel(img, rot)
                sec_bg = R.hex_to_rgb(
                    (scr.get(orientation) or {}).get('background'),
                    (7, 9, 12))
                if dx != 0 or dy != 0:
                    shifted = Image.new('RGB', (R.PANEL_W, R.PANEL_H), sec_bg)
                    shifted.paste(img, (dx, dy))
                    out_img = shifted
                else:
                    out_img = img
                raw = R.to_framebuffer_bytes(out_img, STRIDE)
                nbytes = fb.write(raw)
                dt_ms = int((time.perf_counter() - t0) * 1000)
                if VERBOSE:
                    log('draw: scr=%d/%d rot=%d %s shift=(%d,%d) %dms ref=%ds'
                        % (screen_idx + 1, len(layout['screens']), rot,
                           orientation, dx, dy, dt_ms, ref_sec))
            except Exception as e:
                log('render failed: %s' % e)
            next_draw = compute_next_draw(time.time(), ref_sec)

            # Warm one non-active screen during idle headroom so first tap is instant
            if warmup_queue and (next_draw - time.time()) > 0.45:
                w_idx = warmup_queue.pop(0)
                if 0 <= w_idx < len(layout['screens']):
                    try:
                        R.render(orientation, layout, ctx, screen_index=w_idx)
                        log('warmed cache for screen %d/%d'
                            % (w_idx + 1, len(layout['screens'])))
                    except Exception:
                        pass

        # Late device discovery
        if (pwr_fd is None or touch_fd is None) and now - last_find > 2:
            last_find = now
            if pwr_fd is None:
                pwr_path = find_power_dev()
                if pwr_path:
                    try:
                        pwr_fd = os.open(pwr_path, os.O_RDONLY | os.O_NONBLOCK)
                        log('power device late=%s' % pwr_path)
                    except Exception:
                        pwr_fd = None
            if touch_fd is None:
                touch_path = find_touch_dev()
                if touch_path:
                    try:
                        touch_fd = os.open(touch_path, os.O_RDONLY | os.O_NONBLOCK)
                        log('touch device late=%s' % touch_path)
                    except Exception:
                        touch_fd = None

        timeout = 0.25
        if bl.on:
            timeout = max(0.02, min(0.25, next_draw - time.time()))
        watch_fds = [fd for fd in (pwr_fd, touch_fd) if fd is not None]
        if watch_fds:
            try:
                r, _, _ = select.select(watch_fds, [], [], timeout)
            except Exception:
                r = []

            if pwr_fd is not None and pwr_fd in r:
                try:
                    data = os.read(pwr_fd, 24 * 64)
                except BlockingIOError:
                    data = b''
                for i in range(0, len(data) - 23, 24):
                    _, _, etype, code, val = struct.unpack_from('<qqHHi', data, i)
                    if etype == 1 and code == 116:
                        if val == 1 and not pressed:
                            pressed = True
                            if bl.on:
                                boost_until = 0.0
                                bl.set_off()
                                write_state(screen_idx, layout, rot, bl.on, boosted=False)
                                log('power key: screen off')
                            else:
                                bl.set_on()
                                wake_now = time.time()
                                auto_home = int(layout.get('auto_home_seconds', 300) or 0)
                                if (auto_home > 0 and screen_idx != 0
                                        and (wake_now - last_interact_ts) >= auto_home):
                                    screen_idx = 0
                                    log('auto-home on wake -> screen 1')
                                last_interact_ts = wake_now
                                next_draw = 0.0
                                write_state(screen_idx, layout, rot, bl.on, boosted=False)
                                log('power key: screen on')
                        elif val == 0:
                            pressed = False

            if touch_fd is not None and touch_fd in r:
                try:
                    data = os.read(touch_fd, 24 * 128)
                except BlockingIOError:
                    data = b''
                ev_now = time.time()
                for i in range(0, len(data) - 23, 24):
                    _, _, etype, code, val = struct.unpack_from('<qqHHi', data, i)
                    # Track latest touch coordinates before SYN_REPORT
                    if etype == 3:  # EV_ABS
                        if code in (0, 53):      # ABS_X / ABS_MT_POSITION_X
                            touch_x = val
                        elif code in (1, 54):    # ABS_Y / ABS_MT_POSITION_Y
                            touch_y = val
                    elif etype == 1 and code == 330:  # BTN_TOUCH
                        if val == 1 and not touch_down:
                            touch_down = True
                            touch_pending = True
                        elif val == 0:
                            touch_down = False
                    elif etype == 0 and code == 0 and touch_pending:  # SYN_REPORT
                        touch_pending = False
                        if bl.on and (ev_now - last_touch_ts) >= TOUCH_DEBOUNCE:
                            last_touch_ts = ev_now
                            last_interact_ts = ev_now

                            # Temporary touch brightness boost (default 70% for 2 min)
                            boost_ratio = float(bcfg.get('touch_boost_ratio', 0.70) or 0.0)
                            boost_secs = int(bcfg.get('touch_boost_seconds', 120) or 0)
                            if boost_ratio > 0 and boost_secs > 0 and bl.dir:
                                target = max(1, min(bl.max, int(round(bl.max * boost_ratio))))
                                want = max(bl.current(), target)
                                bl.set_level(want)
                                boost_until = ev_now + boost_secs
                                log('touch: brightness boost -> %d (%.0f%%) for %ds'
                                    % (want, boost_ratio * 100.0, boost_secs))

                            n_scr = len(layout.get('screens') or [])
                            orientation = 'landscape' if rot in (1, 3) else 'portrait'
                            lx, ly, lw, lh = panel_to_logical_xy(
                                touch_x - dx, touch_y - dy, rot)
                            scr_cur = (layout['screens'][screen_idx % n_scr]
                                       if n_scr > 0 else None)
                            action, aval = hit_test_music(scr_cur, orientation, lx, ly)
                            if action is not None:
                                ok = MAPI.send_action(action, aval)
                                next_draw = 0.0
                                log('touch(music:%s): raw=(%d,%d) logical=(%d,%d) ok=%s'
                                    % (action, touch_x, touch_y, lx, ly, ok))
                            elif n_scr > 1:
                                step = -1 if lx < (lw * 0.5) else 1
                                side = 'left' if step < 0 else 'right'
                                screen_idx = (screen_idx + step) % n_scr
                                next_draw = 0.0
                                log('touch(%s): raw=(%d,%d) lx=%d/%d -> screen %d/%d (%s)'
                                    % (side, touch_x, touch_y, lx, lw,
                                       screen_idx + 1, n_scr,
                                       layout['screens'][screen_idx].get('name', '')))
                            write_state(screen_idx, layout, rot, bl.on,
                                        boosted=(boost_until > ev_now))
        else:
            time.sleep(timeout)


if __name__ == '__main__':
    main()
