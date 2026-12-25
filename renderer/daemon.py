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
from renderer import render as R

FB = '/dev/fb0'
STRIDE = 4352
LAYOUT_PATH = os.environ.get('PHOEN_LAYOUT', '/etc/phoen-screen/layout.json')
STATE_PATH = '/run/phoen-screen.json'

SHIFT_RANGE = 28
SHIFT_INTERVAL = float(os.environ.get('SHIFT_INTERVAL', '180'))
BRIGHT_INTERVAL = 2.0
EMA_ALPHA = 0.35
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


def load_layout():
    try:
        with open(LAYOUT_PATH) as f:
            return L.normalize(json.load(f))
    except Exception as e:
        log('layout load failed (%s), using builtin default' % e)
        return L.normalize({})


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

    accel_dir = find_accel()
    lux_path = find_lux_input()
    log('accel dir=%s lux=%s' % (accel_dir, lux_path))

    rot = 1
    pressed = False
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

    while True:
        now = time.time()

        if layout_mtime() != layout_stamp:
            layout = load_layout()
            layout_stamp = layout_mtime()
            next_draw = 0.0
            log('layout reloaded')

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
            ctx = {'now': datetime.datetime.now(), 'battery': read_battery()}
            try:
                img = R.render(orientation, layout, ctx)
                # rotate into the panel orientation first, then apply the
                # burn-in pixel shift (the shift is in panel coordinates)
                img = R.to_panel(img, rot)
                shifted = Image.new('RGB', (R.PANEL_W, R.PANEL_H), (7, 9, 12))
                shifted.paste(img, (dx, dy))
                raw = R.to_framebuffer_bytes(shifted, STRIDE)
                if VERBOSE:
                    log('draw: rot=%d orientation=%s logical=%s panel=%s '
                        'shift=(%d,%d) bytes=%d'
                        % (rot, orientation, img.size, shifted.size, dx, dy,
                           len(raw)))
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

        if pwr_fd is None and now - last_find > 2:
            last_find = now
            pwr_path = find_power_dev()
            if pwr_path:
                try:
                    pwr_fd = os.open(pwr_path, os.O_RDONLY | os.O_NONBLOCK)
                    log('power device late=%s' % pwr_path)
                except Exception:
                    pwr_fd = None

        timeout = 0.3
        if bl.on:
            timeout = max(0.03, min(0.3, next_draw - time.time()))
        if pwr_fd is not None:
            try:
                r, _, _ = select.select([pwr_fd], [], [], timeout)
            except Exception:
                r = []
            if r:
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
                                log('power key: screen off')
                            else:
                                bl.set_on()
                                next_draw = 0.0
                                log('power key: screen on')
                        elif val == 0:
                            pressed = False
        else:
            time.sleep(timeout)


if __name__ == '__main__':
    main()
