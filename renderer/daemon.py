"""phoen-screen device daemon.

Runs on vince. Reads a layout JSON file, renders it to /dev/fb0 every
second, and handles the hardware bits that belong to the device rather
than to the design:

  * accelerometer orientation (portrait / landscape / reversed)
  * power key toggles the backlight
  * ambient light sensor drives the backlight
  * pixel shift protects the panel from burn-in

The layout itself comes from the editor on the workstation, so this file
holds no styling.
"""

import datetime
import glob
import json
import os
import random
import signal
import struct
import select
import sys
import time

from PIL import Image

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from renderer import layout as L
from renderer import presets as P
from renderer import render as R

FB = '/dev/fb0'
STRIDE = 4352
LAYOUT_PATH = os.environ.get('PHOEN_LAYOUT', '/etc/phoen-screen/layout.json')
STATE_PATH = '/run/phoen-screen.json'

SHIFT_RANGE = 28
SHIFT_INTERVAL = float(os.environ.get('SHIFT_INTERVAL', '180'))
BRIGHT_INTERVAL = 2.0
EMA_ALPHA = 0.35
TOUCH_DEBOUNCE = 0.35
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


def write_state(screen_idx, layout, rot, bl_on):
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
            }, f, ensure_ascii=False)
    except Exception:
        pass


def find_accel():
    for d in sorted(glob.glob('/sys/bus/iio/devices/iio:device*')):
        try:
            with open(os.path.join(d, 'name')) as f:
                if f.read().strip() == 'lsm6dsl_accel':
                    return d
        except Exception:
            continue
    return None


def read_accel(d):
    if not d:
        return None
    try:
        ax = int(open(os.path.join(d, 'in_accel_x_raw')).read())
        ay = int(open(os.path.join(d, 'in_accel_y_raw')).read())
        az = int(open(os.path.join(d, 'in_accel_z_raw')).read())
        return ax, ay, az
    except Exception:
        return None


def orient_from_accel(ax, ay, az):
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


def layout_mtime():
    try:
        return os.path.getmtime(LAYOUT_PATH)
    except OSError:
        return 0


def main():
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))

    write_str('/sys/class/graphics/fb0/blank', 0)
    write_str('/sys/class/graphics/fbcon/cursor_blink', 0)

    bl = Backlight()
    log('backlight dir=%s max=%s' % (bl.dir, bl.max))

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

    rot = 1
    pressed = False
    touch_down = False
    last_touch_ts = 0.0
    next_draw = 0.0
    last_accel = 0.0
    last_bright = 0.0
    last_find = 0.0
    cand = None
    cand_count = 0
    bright_ema = None
    dx = dy = 0
    next_shift = time.time() + SHIFT_INTERVAL
    layout = load_layout()
    layout_stamp = layout_mtime()
    screen_idx = layout.get('active_screen', 0) % max(1, len(layout['screens']))
    write_state(screen_idx, layout, rot, bl.on)

    while True:
        now = time.time()

        if layout_mtime() != layout_stamp:
            layout = load_layout()
            layout_stamp = layout_mtime()
            screen_idx = layout.get('active_screen', 0) % max(1, len(layout['screens']))
            next_draw = 0.0
            write_state(screen_idx, layout, rot, bl.on)
            log('layout reloaded (screens=%d active=%d)'
                % (len(layout['screens']), screen_idx))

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

        if now - last_accel >= 0.3:
            last_accel = now
            vals = read_accel(accel_dir)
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
                            next_draw = 0.0
                            log('orientation -> %d' % rot)

        bcfg = layout.get('brightness', {})
        if bl.on and bl.dir and now - last_bright >= BRIGHT_INTERVAL:
            last_bright = now
            lux = read_lux(lux_path)
            if lux is not None:
                bright_ema = (lux if bright_ema is None else
                              bright_ema + (lux - bright_ema) * EMA_ALPHA)
                ratio = L.lux_to_ratio(bright_ema, bcfg.get('curve'))
                if ratio is not None:
                    lo = max(1, int(bl.max * bcfg.get('min_ratio', 0.0)))
                    want = max(lo, min(bl.max, int(ratio * bl.max)))
                    cur = read_int(os.path.join(bl.dir, 'brightness'), want)
                    if abs(want - cur) >= max(40, int(bl.max * 0.02)):
                        write_str(os.path.join(bl.dir, 'brightness'), want)
                        bl.saved = want
                        log('auto brightness: lux=%.2f -> %d' % (bright_ema, want))

        if bl.on and now >= next_draw:
            orientation = 'landscape' if rot in (1, 3) else 'portrait'
            ctx = {
                'now': datetime.datetime.now(),
                'battery': read_battery(),
                'uptime': read_uptime(),
            }
            try:
                img = R.render(orientation, layout, ctx, screen_index=screen_idx)
                # rotate into the panel orientation first, then apply the
                # burn-in pixel shift (the shift is in panel coordinates)
                img = R.to_panel(img, rot)
                scr = layout['screens'][screen_idx % len(layout['screens'])]
                sec_bg = R.hex_to_rgb(
                    (scr.get(orientation) or {}).get('background'),
                    (7, 9, 12))
                shifted = Image.new('RGB', (R.PANEL_W, R.PANEL_H), sec_bg)
                shifted.paste(img, (dx, dy))
                raw = R.to_framebuffer_bytes(shifted, STRIDE)
                if VERBOSE:
                    log('draw: scr=%d/%d rot=%d orientation=%s shift=(%d,%d) bytes=%d'
                        % (screen_idx + 1, len(layout['screens']), rot,
                           orientation, dx, dy, len(raw)))
                fd = os.open(FB, os.O_RDWR)
                try:
                    os.lseek(fd, 0, os.SEEK_SET)
                    written = 0
                    while written < len(raw):
                        written += os.write(fd, raw[written:])
                finally:
                    os.close(fd)
            except Exception as e:
                log('render failed: %s' % e)
            next_draw = int(now) + 1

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

        timeout = 0.3
        if bl.on:
            timeout = max(0.03, min(0.3, next_draw - time.time()))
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
                                bl.set_off()
                                write_state(screen_idx, layout, rot, bl.on)
                                log('power key: screen off')
                            else:
                                bl.set_on()
                                next_draw = 0.0
                                write_state(screen_idx, layout, rot, bl.on)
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
                    # BTN_TOUCH (type=1, code=330)
                    if etype == 1 and code == 330:
                        if val == 1 and not touch_down:
                            touch_down = True
                            n_scr = len(layout.get('screens') or [])
                            if bl.on and n_scr > 1 and (ev_now - last_touch_ts) >= TOUCH_DEBOUNCE:
                                screen_idx = (screen_idx + 1) % n_scr
                                last_touch_ts = ev_now
                                next_draw = 0.0
                                write_state(screen_idx, layout, rot, bl.on)
                                log('touch: screen -> %d/%d (%s)'
                                    % (screen_idx + 1, n_scr,
                                       layout['screens'][screen_idx].get('name', '')))
                        elif val == 0:
                            touch_down = False
        else:
            time.sleep(timeout)


if __name__ == '__main__':
    main()
