"""Shared renderer: layout dict -> PIL image.

This module is imported by BOTH sides of the project:

  * the editor (on the workstation) to draw the live preview
  * the device daemon (on vince) to draw the real screen

One implementation is what makes the preview trustworthy: what you see in
the browser is produced by the same code that paints /dev/fb0.
"""

import calendar as _pycal
from collections import OrderedDict
import datetime
import math
import os

from PIL import Image, ImageChops, ImageDraw, ImageFilter, ImageFont

from . import agents as AAPI
from . import layout as L
from . import music as MAPI
from . import weather as WAPI

FONT_DIR = os.environ.get(
    'PHONE_FONT_DIR',
    os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                 'assets', 'fonts'))

_font_cache = {}
_bg_cache = OrderedDict()
_dial_cache = OrderedDict()
_digits_cache = OrderedDict()
_cal_cache = OrderedDict()
_weather_cache = OrderedDict()
_agents_cache = OrderedDict()
_vinyl_cache = OrderedDict()
_nebula_cache = OrderedDict()
_icon_cache = OrderedDict()
_CACHE_MAX = 16
_CACHE_LIMITS = {
    id(_bg_cache): 4,
    id(_dial_cache): 4,
    id(_digits_cache): 6,
    id(_cal_cache): 2,
    id(_weather_cache): 2,
    id(_agents_cache): 2,
    id(_vinyl_cache): 4,
    id(_nebula_cache): 6,
    id(_icon_cache): 16,
}

# 7-segment bitmaps
SEG_ON = {
    '0': 'abcdef', '1': 'bc', '2': 'abged', '3': 'abgcd',
    '4': 'fgbc', '5': 'afgcd', '6': 'afgecd', '7': 'abc',
    '8': 'abcdefg', '9': 'abcdfg', '-': 'g',
}
ALL_SEGS = 'abcdefg'

# 5x7 dot-matrix glyphs (5 columns x 7 rows)
MATRIX_GLYPHS = {
    '0': [
        '01110',
        '10001',
        '10011',
        '10101',
        '11001',
        '10001',
        '01110',
    ],
    '1': [
        '00100',
        '01100',
        '00100',
        '00100',
        '00100',
        '00100',
        '01110',
    ],
    '2': [
        '01110',
        '10001',
        '00001',
        '00110',
        '01000',
        '10000',
        '11111',
    ],
    '3': [
        '01110',
        '10001',
        '00001',
        '00110',
        '00001',
        '10001',
        '01110',
    ],
    '4': [
        '00010',
        '00110',
        '01010',
        '10010',
        '11111',
        '00010',
        '00010',
    ],
    '5': [
        '11111',
        '10000',
        '11110',
        '00001',
        '00001',
        '10001',
        '01110',
    ],
    '6': [
        '01110',
        '10000',
        '11110',
        '10001',
        '10001',
        '10001',
        '01110',
    ],
    '7': [
        '11111',
        '00001',
        '00010',
        '00100',
        '01000',
        '01000',
        '01000',
    ],
    '8': [
        '01110',
        '10001',
        '10001',
        '01110',
        '10001',
        '10001',
        '01110',
    ],
    '9': [
        '01110',
        '10001',
        '10001',
        '01111',
        '00001',
        '00001',
        '01110',
    ],
    '-': [
        '00000',
        '00000',
        '00000',
        '11111',
        '00000',
        '00000',
        '00000',
    ],
}

WEEK_CN = ('周一', '周二', '周三', '周四', '周五', '周六', '周日')
WEEK_SHORT_CN = ('一', '二', '三', '四', '五', '六', '日')
WEEK_EN = ('MON', 'TUE', 'WED', 'THU', 'FRI', 'SAT', 'SUN')
MONTH_EN = ('', 'JAN', 'FEB', 'MAR', 'APR', 'MAY', 'JUN',
            'JUL', 'AUG', 'SEP', 'OCT', 'NOV', 'DEC')
MONTH_FULL_EN = ('', 'JANUARY', 'FEBRUARY', 'MARCH', 'APRIL', 'MAY', 'JUNE',
                 'JULY', 'AUGUST', 'SEPTEMBER', 'OCTOBER', 'NOVEMBER', 'DECEMBER')

# Panel is always the native portrait 1080x2160 framebuffer.
PANEL_W, PANEL_H = 1080, 2160


def _cache_put(cache, key, val):
    cache[key] = val
    cache.move_to_end(key)
    limit = _CACHE_LIMITS.get(id(cache), _CACHE_MAX)
    while len(cache) > limit:
        cache.popitem(last=False)


def font_path(name):
    """Resolve a font hint or explicit file name to a real path."""
    if os.path.isabs(name) and os.path.exists(name):
        return name
    candidates = L.FONT_CANDIDATES.get(name)
    if candidates is None:
        candidates = [name]
    for cand in candidates:
        p = os.path.join(FONT_DIR, cand)
        if os.path.exists(p):
            return p
    if os.path.isdir(FONT_DIR):
        for cand in sorted(os.listdir(FONT_DIR)):
            if cand.lower().endswith(('.ttf', '.ttc', '.otf')):
                return os.path.join(FONT_DIR, cand)
    raise IOError('no usable font in %s' % FONT_DIR)


def load_font(name, size):
    size = max(6, int(round(size)))
    key = (name, size)
    if key not in _font_cache:
        _font_cache[key] = ImageFont.truetype(font_path(name), size)
    return _font_cache[key]


def hex_to_rgb(value, default=(232, 240, 255)):
    if not isinstance(value, str):
        return default
    v = value.strip().lstrip('#')
    if len(v) == 3:
        v = ''.join(c * 2 for c in v)
    if len(v) != 6:
        return default
    try:
        return tuple(int(v[i:i + 2], 16) for i in (0, 2, 4))
    except ValueError:
        return default


def blend_rgb(c1, c2, t):
    t = max(0.0, min(1.0, float(t)))
    return (
        int(round(c1[0] + (c2[0] - c1[0]) * t)),
        int(round(c1[1] + (c2[1] - c1[1]) * t)),
        int(round(c1[2] + (c2[2] - c1[2]) * t)),
    )


def rgba(rgb, alpha=1.0):
    a = max(0, min(255, int(round(alpha * 255))))
    return (rgb[0], rgb[1], rgb[2], a)


def resolve_tokens(value, ctx):
    """Replace {TOKEN} placeholders with live values."""
    if not isinstance(value, str):
        return ''
    now = ctx.get('now') or datetime.datetime.now()
    batt = ctx.get('battery')
    h12 = now.hour % 12 or 12
    ampm = 'AM' if now.hour < 12 else 'PM'
    out = value
    out = out.replace('{HH}', now.strftime('%H'))
    out = out.replace('{MM}', now.strftime('%M'))
    out = out.replace('{SS}', now.strftime('%S'))
    out = out.replace('{H12}', '%02d' % h12)
    out = out.replace('{AMPM}', ampm)
    out = out.replace('{DATE}', now.strftime('%Y-%m-%d'))
    out = out.replace('{DATE_CN}', '%d月%d日' % (now.month, now.day))
    out = out.replace('{YEAR}', now.strftime('%Y'))
    out = out.replace('{MONTH}', '%d' % now.month)
    out = out.replace('{MONTH_EN}', MONTH_EN[now.month])
    out = out.replace('{DAY}', '%02d' % now.day)
    out = out.replace('{TIME}', now.strftime('%H:%M'))
    out = out.replace('{WEEK}', WEEK_CN[now.weekday()])
    out = out.replace('{WEEK_EN}', WEEK_EN[now.weekday()])
    out = out.replace('{WEEK_NUM}', '%d' % now.isocalendar()[1])
    if batt is not None:
        out = out.replace('{BATT}', '%d%%' % batt)
        out = out.replace('{BATT_NUM}', '%d' % batt)
        out = out.replace('{BATT_ICON}', _batt_icon(batt))
    else:
        out = out.replace('{BATT}', '--')
        out = out.replace('{BATT_NUM}', '--')
        out = out.replace('{BATT_ICON}', '')
    up = ctx.get('uptime')
    out = out.replace('{UPTIME}', up if up else '')
    if any(k in out for k in ('{TEMP}', '{WEATHER}', '{CITY}', '{HUMIDITY}', '{WIND}')):
        wx = ctx.get('weather') or WAPI.get_weather(
            None, now=now, blocking=bool(ctx.get('weather_blocking', False)))
        cur = (wx or {}).get('current') or {}
        t_val = cur.get('temp')
        cond_zh, _ = WAPI.weather_meta(cur.get('code', 0), cur.get('is_day', 1), 'zh')
        out = out.replace('{TEMP}', ('%d°' % int(round(t_val))) if t_val is not None else '--')
        out = out.replace('{WEATHER}', cond_zh)
        out = out.replace('{CITY}', (wx or {}).get('city') or '')
        out = out.replace('{HUMIDITY}', '%d%%' % int(cur.get('humidity', 0)))
        out = out.replace('{WIND}', '%.0f km/h' % float(cur.get('wind', 0.0)))
    return out


def _batt_icon(pct):
    if pct >= 90:
        return '\u25a0\u25a0\u25a0\u25a0'
    if pct >= 60:
        return '\u25a0\u25a0\u25a0\u25a1'
    if pct >= 30:
        return '\u25a0\u25a0\u25a1\u25a1'
    return '\u25a0\u25a1\u25a1\u25a1'


# ---------------------------------------------------------------------------
# Background generator (cached)
# ---------------------------------------------------------------------------

def render_background(W, H, bg_hex, style='solid', bg_end_hex=None):
    c0 = hex_to_rgb(bg_hex, (7, 9, 12))
    if style == 'solid' or not bg_end_hex:
        return Image.new('RGB', (W, H), c0)

    c1 = hex_to_rgb(bg_end_hex, (14, 21, 34))
    key = (W, H, c0, c1, style)
    if key in _bg_cache:
        _bg_cache.move_to_end(key)
        return _bg_cache[key].copy()

    # Build gradient at 1/8 scale for instant performance, then upsample smoothly.
    sw = max(32, W // 8)
    sh = max(32, H // 8)
    buf = bytearray(sw * sh * 3)
    idx = 0

    if style == 'linear':
        denom = max(1, sh - 1)
        for y in range(sh):
            t = y / float(denom)
            r, g, b = blend_rgb(c0, c1, t)
            row = bytes((r, g, b)) * sw
            buf[idx:idx + sw * 3] = row
            idx += sw * 3
    else:
        # radial: center = c1 (glow), edges = c0
        # vignette: center = c1 (softer center), corners = c0 (darker vignette)
        cx = (sw - 1) * 0.5
        cy = (sh - 1) * (0.44 if style == 'radial' else 0.5)
        max_d = math.hypot(cx, cy) or 1.0
        for y in range(sh):
            dy = (y - cy) / max_d
            dy2 = dy * dy
            for x in range(sw):
                dx = (x - cx) / max_d
                d = math.sqrt(dx * dx + dy2)
                if style == 'radial':
                    t = max(0.0, 1.0 - min(1.0, d * 1.12))
                    t = t * t
                    r, g, b = blend_rgb(c0, c1, t)
                else:
                    t = max(0.0, 1.0 - min(1.0, d * 0.95))
                    t = math.sqrt(t)
                    r, g, b = blend_rgb(c0, c1, t)
                buf[idx] = r
                buf[idx + 1] = g
                buf[idx + 2] = b
                idx += 3

    small = Image.frombytes('RGB', (sw, sh), bytes(buf))
    img = small.resize((W, H), Image.BILINEAR)
    _cache_put(_bg_cache, key, img)
    return img.copy()


# ---------------------------------------------------------------------------
# Fast local layer + optional glow / opacity compositing
# ---------------------------------------------------------------------------

def _bake_glow(layer_rgba, glow):
    """Return an RGBA image with a fast downscaled Gaussian bloom baked beneath."""
    if not glow or glow <= 0.01:
        return layer_rgba
    lw, lh = layer_rgba.size
    if lw <= 0 or lh <= 0:
        return layer_rgba
    g_strength = min(1.0, max(0.0, float(glow)))
    scale = 4
    gw = max(4, lw // scale)
    gh = max(4, lh // scale)
    small = layer_rgba.resize((gw, gh), Image.BILINEAR)
    blur_r = max(2.0, (min(lw, lh) * 0.045) / scale + 2.5 * g_strength)
    blurred = small.filter(ImageFilter.GaussianBlur(radius=blur_r))
    r, g, b, a = blurred.split()
    a = a.point(lambda p: min(255, int(p * (0.85 * g_strength))))
    blurred = Image.merge('RGBA', (r, g, b, a)).resize((lw, lh), Image.BILINEAR)
    return Image.alpha_composite(blurred, layer_rgba)


def _composite_layer(base_img, layer_rgba, dest_xy, glow=0.0, opacity=1.0):
    """Alpha-composite an RGBA layer onto RGB base_img with optional bloom glow."""
    if opacity <= 0.0:
        return
    lw, lh = layer_rgba.size
    if lw <= 0 or lh <= 0:
        return

    if glow and glow > 0.01:
        layer_rgba = _bake_glow(layer_rgba, glow)

    if opacity < 0.999:
        r, g, b, a = layer_rgba.split()
        a = a.point(lambda p: int(p * opacity))
        layer_rgba = Image.merge('RGBA', (r, g, b, a))

    dx, dy = int(round(dest_xy[0])), int(round(dest_xy[1]))
    _paste_rgba(base_img, layer_rgba, dx, dy)


def _paste_rgba(base_rgb, overlay_rgba, dx, dy):
    """Alpha-composite overlay_rgba onto base_rgb in place using native C paste."""
    base_rgb.paste(overlay_rgba, (dx, dy), overlay_rgba)


# ---------------------------------------------------------------------------
# 7-Segment, Rounded, Outline, Matrix, Flip, Minimal Digits
# ---------------------------------------------------------------------------

def _seg_polygons(x, y, w, h, t, slant=0.0):
    """Return 6-point hexagonal beveled polygons for segments a..g."""
    gap = max(1.5, t * 0.14)
    half_t = t * 0.5
    mid = y + h * 0.5

    def shear(pts):
        if abs(slant) < 1e-4:
            return pts
        return [(px + (mid - py) * slant, py) for px, py in pts]

    # Horizontal segments: a (top), g (middle), d (bottom)
    def hseg(y_center, is_mid=False):
        if is_mid:
            xl = x + half_t + gap * 0.8
            xr = x + w - half_t - gap * 0.8
            yt = y_center - half_t
            yb = y_center + half_t
            return shear([
                (xl, y_center),
                (xl + half_t, yt),
                (xr - half_t, yt),
                (xr, y_center),
                (xr - half_t, yb),
                (xl + half_t, yb),
            ])
        xl = x + gap
        xr = x + w - gap
        yt = y_center - half_t
        yb = y_center + half_t
        if y_center < mid:
            # top bar: flat top, beveled bottom corners
            return shear([
                (xl + half_t * 0.5, yt),
                (xr - half_t * 0.5, yt),
                (xr - half_t * 0.2, yt + half_t * 0.3),
                (xr - t, yb),
                (xl + t, yb),
                (xl + half_t * 0.2, yt + half_t * 0.3),
            ])
        # bottom bar: flat bottom, beveled top corners
        return shear([
            (xl + t, yt),
            (xr - t, yt),
            (xr - half_t * 0.2, yb - half_t * 0.3),
            (xr - half_t * 0.5, yb),
            (xl + half_t * 0.5, yb),
            (xl + half_t * 0.2, yb - half_t * 0.3),
        ])

    # Vertical segments
    def vseg(x_left, y_top, y_bot, is_left=True, is_top=True):
        yt = y_top + gap
        yb = y_bot - gap
        xr = x_left + t
        if is_left:
            # outer edge on left
            in_top = yt + t * (0.95 if is_top else 0.55)
            in_bot = yb - t * (0.55 if is_top else 0.95)
            out_top = yt + (half_t * 0.3 if is_top else half_t * 0.5)
            out_bot = yb - (half_t * 0.5 if is_top else half_t * 0.3)
            return shear([
                (x_left, out_top),
                (x_left + half_t * 0.3, yt),
                (xr, in_top),
                (xr, in_bot),
                (x_left + half_t * 0.3, yb),
                (x_left, out_bot),
            ])
        in_top = yt + t * (0.95 if is_top else 0.55)
        in_bot = yb - t * (0.55 if is_top else 0.95)
        out_top = yt + (half_t * 0.3 if is_top else half_t * 0.5)
        out_bot = yb - (half_t * 0.5 if is_top else half_t * 0.3)
        return shear([
            (xr, out_top),
            (xr, out_bot),
            (xr - half_t * 0.3, yb),
            (x_left, in_bot),
            (x_left, in_top),
            (xr - half_t * 0.3, yt),
        ])

    return {
        'a': hseg(y + half_t),
        'd': hseg(y + h - half_t),
        'g': hseg(mid, is_mid=True),
        'f': vseg(x, y, mid, is_left=True, is_top=True),
        'e': vseg(x, mid, y + h, is_left=True, is_top=False),
        'b': vseg(x + w - t, y, mid, is_left=False, is_top=True),
        'c': vseg(x + w - t, mid, y + h, is_left=False, is_top=False),
    }


def _seg_capsules(x, y, w, h, t, slant=0.0):
    """Return endpoints ((x0, y0), (x1, y1)) for rounded pill segments a..g."""
    half_t = t * 0.5
    gap = max(2.5, t * 0.88)
    mid_gap = max(2.5, t * 0.72)
    mid = y + h * 0.5

    def sh(px, py):
        return (px + (mid - py) * slant, py)

    return {
        'a': (sh(x + gap, y + half_t), sh(x + w - gap, y + half_t)),
        'g': (sh(x + gap, mid), sh(x + w - gap, mid)),
        'd': (sh(x + gap, y + h - half_t), sh(x + w - gap, y + h - half_t)),
        'f': (sh(x + half_t, y + gap), sh(x + half_t, mid - mid_gap)),
        'e': (sh(x + half_t, mid + mid_gap), sh(x + half_t, y + h - gap)),
        'b': (sh(x + w - half_t, y + gap), sh(x + w - half_t, mid - mid_gap)),
        'c': (sh(x + w - half_t, mid + mid_gap), sh(x + w - half_t, y + h - gap)),
    }


def _draw_capsule(draw, p0, p1, thickness, fill):
    r = thickness * 0.5
    draw.line([p0, p1], fill=fill, width=max(1, int(round(thickness))))
    draw.ellipse((p0[0] - r, p0[1] - r, p0[0] + r, p0[1] + r), fill=fill)
    draw.ellipse((p1[0] - r, p1[1] - r, p1[0] + r, p1[1] + r), fill=fill)


def _draw_outline_poly(draw, pts, color, width):
    # Closed loop of lines with crisp mitered joins
    loop = list(pts) + [pts[0]]
    draw.line(loop, fill=color, width=max(1, int(round(width))), joint='curve')


def _digit_ink(ch, w, t, ghost=False):
    if ghost:
        return 0, w
    segs = SEG_ON.get(ch, '')
    if not segs:
        return 0, 0
    if 'e' in segs or 'f' in segs:
        left = 0
    elif 'a' in segs or 'd' in segs or 'g' in segs:
        left = int(t * 0.4)
    else:
        left = w - t
    if 'b' in segs or 'c' in segs:
        right = w
    else:
        right = w - int(t * 0.4)
    return left, right


def digits_metrics(text, height, weight=700, max_width=None, style='bevel',
                   gap_ratio=0.11, slant=0.0, ghost=False):
    """Compute segmented string geometry, scaling height proportionally if
    max_width would be exceeded.

    Returns (cells, total_w, cell_w, stroke_t, gap, colon_w, eff_height).
    """
    height = max(24, int(round(height)))
    gap_r = max(0.04, min(0.35, float(gap_ratio)))
    if style == 'matrix':
        ratio = 0.64
        colon_ratio = 0.24
    else:
        ratio = 0.56
        colon_ratio = 0.22
    stroke = 0.115 * (max(250, min(1200, float(weight))) / 700.0)
    stroke = max(0.055, min(0.18, stroke))

    def build(h):
        w = max(12, int(round(h * ratio)))
        t = max(4, int(round(h * stroke)))
        gap = max(4, int(round(h * gap_r)))
        colon_w = max(8, int(round(h * colon_ratio)))
        cells = []
        for ch in text:
            if ch == ':':
                cells.append((':', colon_w, 0, colon_w))
            elif ch == ' ':
                sp = max(6, int(round(h * 0.22)))
                cells.append((' ', sp, 0, sp))
            else:
                if style == 'matrix' or ghost:
                    cells.append((ch, w, 0, w))
                else:
                    l, r = _digit_ink(ch, w, t, ghost=False)
                    cells.append((ch, w, l, r))
        total = sum(r - l for _, _, l, r in cells)
        if cells:
            total += gap * (len(cells) - 1)
        slant_extra = int(round(abs(slant) * h * 0.5)) * 2
        total_with_slant = total + slant_extra
        return cells, total_with_slant, total, w, t, gap, colon_w

    cells, total_s, total, w, t, gap, colon_w = build(height)
    eff_h = height
    if max_width and total_s > max_width:
        scale = max_width / float(total_s)
        eff_h = max(24, int(height * scale))
        cells, total_s, total, w, t, gap, colon_w = build(eff_h)
    return cells, total_s, w, t, gap, colon_w, eff_h


def _split_flip_groups(text):
    """Group characters for Solari flip cards: '18:08' -> [('card','18'), ('colon',':'), ('card','08')]."""
    groups = []
    buf = ''
    for ch in text:
        if ch in (':', ' '):
            if buf:
                groups.append(('card', buf))
                buf = ''
            groups.append(('colon' if ch == ':' else 'space', ch))
        else:
            buf += ch
    if buf:
        groups.append(('card', buf))
    return groups


def _measure_flip(text, height, max_width=None, gap_ratio=0.11):
    groups = _split_flip_groups(text)
    height = max(40, int(round(height)))

    def build(h):
        gap = max(8, int(round(h * max(0.06, gap_ratio * 0.7))))
        items = []
        for kind, val in groups:
            if kind == 'card':
                # Single digit -> narrower card; 2+ digits -> wide classic Solari card
                if len(val) == 1:
                    cw = int(round(h * 0.72))
                elif len(val) == 2:
                    cw = int(round(h * 1.18))
                else:
                    cw = int(round(h * (0.55 * len(val) + 0.16)))
                items.append((kind, val, cw))
            elif kind == 'colon':
                items.append((kind, val, max(16, int(round(h * 0.14)))))
            else:
                items.append((kind, val, max(14, int(round(h * 0.18)))))
        total = sum(cw for _, _, cw in items)
        if items:
            total += gap * (len(items) - 1)
        return items, total, gap

    items, total, gap = build(height)
    eff_h = height
    if max_width and total > max_width:
        eff_h = max(40, int(height * (max_width / float(total))))
        items, total, gap = build(eff_h)
    return items, total, gap, eff_h


def _fit_font_to_cap_height(font_name, target_h, sample='8'):
    """Find font size whose ink height matches target_h."""
    # DejaVu cap height is ~0.73 of em-size
    guess = max(12, int(round(target_h / 0.73)))
    f = load_font(font_name, guess)
    bb = f.getbbox(sample)
    ink_h = max(1, bb[3] - bb[1])
    if abs(ink_h - target_h) > 2:
        guess = max(12, int(round(guess * (target_h / float(ink_h)))))
        f = load_font(font_name, guess)
    return f


def _measure_minimal_digits(text, height, font_name='bold', max_width=None,
                            gap_ratio=0.11):
    height = max(24, int(round(height)))
    tracking_scale = max(0.0, (float(gap_ratio) - 0.10) * 0.8)

    def build(h):
        f = _fit_font_to_cap_height(font_name, h)
        adv_gap = int(round(h * tracking_scale))
        glyphs = []
        ref_bb = f.getbbox('8')
        ref_h = max(1, ref_bb[3] - ref_bb[1])
        ref_mid_offset = (ref_bb[1] + ref_bb[3]) * 0.5
        for ch in text:
            bb = f.getbbox(ch) if ch != ' ' else (0, 0, int(h * 0.25), ref_h)
            gw = max(1, bb[2] - bb[0])
            if ch == ':':
                pad = max(6, int(round(h * 0.08)))
                glyphs.append((ch, gw + pad * 2, bb, pad))
            else:
                # Tabularize digits slightly using '0' width for calm stability
                zbb = f.getbbox('0')
                zw = max(gw, zbb[2] - zbb[0])
                glyphs.append((ch, zw, bb, (zw - gw) // 2))
        total = sum(gw for _, gw, _, _ in glyphs)
        if glyphs:
            total += adv_gap * (len(glyphs) - 1)
        return f, glyphs, total, adv_gap, ref_h, ref_mid_offset

    f, glyphs, total, adv_gap, ref_h, ref_mid = build(height)
    eff_h = ref_h
    if max_width and total > max_width:
        scale = max_width / float(total)
        f, glyphs, total, adv_gap, ref_h, ref_mid = build(max(24, int(height * scale)))
        eff_h = ref_h
    return f, glyphs, total, adv_gap, eff_h, ref_mid


def _colon_visible(el, ctx):
    if not el.get('colon_blink', False):
        return True
    now = ctx.get('now') or datetime.datetime.now()
    return (now.second % 2) == 0


def _draw_colon_shape(draw, cx, y, h, size, style, fill, slant=0.0):
    if style == 'none':
        return
    mid = y + h * 0.5
    for frac in (0.33, 0.67):
        cy = y + h * frac
        sx = cx + (mid - cy) * slant
        r = size * 0.5
        if style == 'dots':
            draw.ellipse((sx - r, cy - r, sx + r, cy + r), fill=fill)
        elif style == 'diamonds':
            r2 = r * 1.18
            draw.polygon([(sx, cy - r2), (sx + r2, cy),
                          (sx, cy + r2), (sx - r2, cy)], fill=fill)
        else:  # bars
            bw = r * 0.85
            bh = r * 1.6
            draw.rounded_rectangle((sx - bw, cy - bh, sx + bw, cy + bh),
                                   radius=max(2, bw * 0.4), fill=fill)


def _draw_digits_element(img, el, value, W, ctx, bg_rgb):
    if not value:
        return
    style = el.get('style', 'bevel')
    color = hex_to_rgb(el.get('color'), (232, 240, 255))
    accent = hex_to_rgb(el.get('accent'), (255, 176, 74))
    maxw = el.get('max_width') or int(W * 0.90)
    height = el.get('height', 460)
    weight = el.get('weight', 700)
    align = el.get('align', 'center')
    glow = float(el.get('glow', 0.0) or 0.0)
    opacity = float(el.get('opacity', 1.0))
    slant = float(el.get('slant', 0.0) or 0.0)
    gap_ratio = float(el.get('gap_ratio', 0.11) or 0.11)
    ghost = bool(el.get('ghost', True))
    ghost_opacity = float(el.get('ghost_opacity', 0.09) or 0.09)
    ghost_rgb = (hex_to_rgb(el['ghost_color'], color)
                 if el.get('ghost_color') else blend_rgb(bg_rgb, color, 0.75))
    colon_style = el.get('colon_style', 'dots')
    colon_on = _colon_visible(el, ctx)

    if style == 'flip':
        _draw_flip_digits(img, el, value, maxw, color, accent, opacity, glow,
                          colon_style, colon_on)
        return

    if style == 'minimal':
        _draw_minimal_digits(img, el, value, maxw, color, accent, opacity,
                             glow, colon_on, gap_ratio)
        return

    # Segmented / Matrix / Rounded / Outline styles rendered with 2x AA on local layer
    cells, total_s, cell_w, t, gap, colon_w, eff_h = digits_metrics(
        value, height, weight, maxw, style=style, gap_ratio=gap_ratio,
        slant=slant, ghost=ghost)

    if align == 'left':
        left_x = el['x']
    elif align == 'right':
        left_x = el['x'] - total_s
    else:
        left_x = el['x'] - total_s * 0.5

    pad = int(round(max(24, eff_h * (0.14 if glow > 0.01 else 0.04))))
    layer_w = max(8, int(math.ceil(total_s)) + pad * 2)
    layer_h = max(8, int(math.ceil(eff_h)) + pad * 2)

    cache_key = (
        style, value, eff_h, round(total_s, 1), color, accent, weight,
        colon_style, colon_on, ghost, ghost_rgb, round(ghost_opacity, 3),
        round(slant, 3), round(gap_ratio, 3), round(glow, 2), pad
    )
    if cache_key in _digits_cache:
        _digits_cache.move_to_end(cache_key)
        canvas = _digits_cache[cache_key]
    else:
        # Render at 2x if small/medium, 1x if giant, for speed + crisp diagonals
        ss = 2 if (layer_w * layer_h) <= 1400000 else 1
        canvas = Image.new('RGBA', (layer_w * ss, layer_h * ss), (0, 0, 0, 0))
        d = ImageDraw.Draw(canvas)

        slant_half = abs(slant) * eff_h * 0.5
        ox = (pad + slant_half) * ss
        oy = pad * ss
        sh = eff_h * ss
        st = t * ss
        sgap = gap * ss

        cursor = ox
        for ch, cw, l, r in cells:
            scw = cw * ss
            cell_x = cursor - l * ss
            if ch == ':':
                cx = cell_x + scw * 0.5
                dot_sz = max(6 * ss, st * 1.15)
                if ghost and not colon_on:
                    _draw_colon_shape(d, cx, oy, sh, dot_sz, colon_style,
                                      rgba(ghost_rgb, ghost_opacity), slant=slant)
                elif colon_on:
                    _draw_colon_shape(d, cx, oy, sh, dot_sz, colon_style,
                                      rgba(accent, 1.0), slant=slant)
            elif ch == ' ':
                pass
            elif style == 'matrix':
                _draw_matrix_char(d, cell_x, oy, scw, sh, ch, color, ghost,
                                  ghost_rgb, ghost_opacity, slant)
            elif style == 'rounded':
                caps = _seg_capsules(cell_x, oy, scw, sh, st, slant=slant)
                on = SEG_ON.get(ch, '')
                if ghost:
                    gfill = rgba(ghost_rgb, ghost_opacity)
                    for s in ALL_SEGS:
                        if s not in on:
                            _draw_capsule(d, caps[s][0], caps[s][1], st, gfill)
                cfill = rgba(color, 1.0)
                for s in on:
                    _draw_capsule(d, caps[s][0], caps[s][1], st, cfill)
            elif style == 'outline':
                polys = _seg_polygons(cell_x, oy, scw, sh, st, slant=slant)
                on = SEG_ON.get(ch, '')
                tube_w = max(2 * ss, int(round(st * 0.24)))
                core_w = max(1 * ss, int(round(tube_w * 0.36)))
                core_rgb = blend_rgb(color, (255, 255, 255), 0.68)
                if ghost:
                    gfill = rgba(ghost_rgb, ghost_opacity * 1.1)
                    for s in ALL_SEGS:
                        if s not in on:
                            _draw_outline_poly(d, polys[s], gfill, max(1 * ss, tube_w * 0.6))
                for s in on:
                    _draw_outline_poly(d, polys[s], rgba(color, 1.0), tube_w)
                    _draw_outline_poly(d, polys[s], rgba(core_rgb, 0.92), core_w)
            else:  # 'bevel'
                polys = _seg_polygons(cell_x, oy, scw, sh, st, slant=slant)
                on = SEG_ON.get(ch, '')
                if ghost:
                    gfill = rgba(ghost_rgb, ghost_opacity)
                    for s in ALL_SEGS:
                        if s not in on:
                            d.polygon(polys[s], fill=gfill)
                cfill = rgba(color, 1.0)
                for s in on:
                    d.polygon(polys[s], fill=cfill)

            cursor += (r - l) * ss + sgap

        if ss > 1:
            canvas = canvas.resize((layer_w, layer_h), Image.BILINEAR)
        if glow and glow > 0.01:
            canvas = _bake_glow(canvas, glow)
        _cache_put(_digits_cache, cache_key, canvas)

    _composite_layer(img, canvas, (left_x - pad, el['y'] - pad),
                     glow=0.0, opacity=opacity)


def _draw_matrix_char(draw, x, y, w, h, ch, color, ghost, ghost_rgb,
                      ghost_opacity, slant=0.0):
    grid = MATRIX_GLYPHS.get(ch)
    if not grid:
        return
    cols, rows = 5, 7
    step_x = w / float(cols)
    step_y = h / float(rows)
    dot_r = min(step_x, step_y) * 0.37
    mid = y + h * 0.5
    on_fill = rgba(color, 1.0)
    hi_fill = rgba(blend_rgb(color, (255, 255, 255), 0.45), 0.75)
    off_fill = rgba(ghost_rgb, ghost_opacity)

    for row_i, row_str in enumerate(grid):
        cy = y + (row_i + 0.5) * step_y
        for col_i, bit in enumerate(row_str):
            cx = x + (col_i + 0.5) * step_x + (mid - cy) * slant
            if bit == '1':
                draw.ellipse((cx - dot_r, cy - dot_r, cx + dot_r, cy + dot_r),
                             fill=on_fill)
                hr = dot_r * 0.38
                draw.ellipse((cx - hr, cy - hr, cx + hr, cy + hr), fill=hi_fill)
            elif ghost:
                gr = dot_r * 0.78
                draw.ellipse((cx - gr, cy - gr, cx + gr, cy + gr), fill=off_fill)


def _draw_flip_digits(img, el, value, maxw, color, accent, opacity, glow,
                      colon_style, colon_on):
    gap_ratio = float(el.get('gap_ratio', 0.11) or 0.11)
    items, total, gap, eff_h = _measure_flip(
        value, el.get('height', 500), maxw, gap_ratio=gap_ratio)
    align = el.get('align', 'center')
    if align == 'left':
        left_x = el['x']
    elif align == 'right':
        left_x = el['x'] - total
    else:
        left_x = el['x'] - total * 0.5

    card_rgb = hex_to_rgb(el.get('card_color'), (23, 27, 35))
    border_rgb = hex_to_rgb(el.get('border_color'), (42, 49, 64))
    top_rgb = blend_rgb(card_rgb, (255, 255, 255), 0.05)
    bot_rgb = blend_rgb(card_rgb, (0, 0, 0), 0.14)
    radius_ratio = max(0.02, min(0.28, float(el.get('radius', 0.12) or 0.12)))
    font_name = el.get('font', 'bold') or 'bold'

    pad = max(28, int(round(eff_h * 0.08)))
    layer_w = int(math.ceil(total)) + pad * 2
    layer_h = int(math.ceil(eff_h)) + pad * 2

    cache_key = (
        'flip', value, eff_h, round(total, 1), color, accent,
        card_rgb, border_rgb, round(radius_ratio, 3), font_name,
        colon_style, colon_on, pad
    )
    if cache_key in _digits_cache:
        _digits_cache.move_to_end(cache_key)
        canvas = _digits_cache[cache_key]
    else:
        canvas = Image.new('RGBA', (layer_w, layer_h), (0, 0, 0, 0))
        d = ImageDraw.Draw(canvas)

        cursor = pad
        y0 = pad
        cr = max(8, int(round(eff_h * radius_ratio)))
        seam_h = max(4, int(round(eff_h * 0.014)))
        mid_y = y0 + eff_h * 0.5

        for kind, val, cw in items:
            if kind == 'card':
                # Subtle drop shadow
                sh_off = max(4, int(round(eff_h * 0.018)))
                d.rounded_rectangle(
                    (cursor, y0 + sh_off, cursor + cw, y0 + eff_h + sh_off),
                    radius=cr, fill=(0, 0, 0, 120))

                # Main card body (bottom slightly darker, top slightly lighter)
                d.rounded_rectangle(
                    (cursor, y0, cursor + cw, y0 + eff_h),
                    radius=cr, fill=rgba(bot_rgb, 1.0))

                # Top flap half
                top_mask = Image.new('L', (cw, eff_h), 0)
                tm_d = ImageDraw.Draw(top_mask)
                tm_d.rounded_rectangle((0, 0, cw, eff_h), radius=cr, fill=255)
                tm_d.rectangle((0, eff_h // 2, cw, eff_h), fill=0)
                top_fill = Image.new('RGBA', (cw, eff_h), rgba(top_rgb, 1.0))
                canvas.paste(top_fill, (int(cursor), int(y0)), top_mask)

                # Crisp outer bezel border
                bw = max(2, int(round(eff_h * 0.005)))
                d.rounded_rectangle(
                    (cursor, y0, cursor + cw, y0 + eff_h),
                    radius=cr, outline=rgba(border_rgb, 0.95), width=bw)

                # Inner top highlight hairline
                d.line([(cursor + cr, y0 + bw), (cursor + cw - cr, y0 + bw)],
                       fill=rgba(blend_rgb(border_rgb, (255, 255, 255), 0.25), 0.55),
                       width=max(1, bw // 2))

                # Render crisp large digits inside card
                target_text_h = eff_h * 0.64
                f = _fit_font_to_cap_height(font_name, target_text_h, sample='8')
                bb = f.getbbox(val)
                tw = bb[2] - bb[0]
                max_tw = cw * 0.84
                if tw > max_tw:
                    scale = max_tw / float(tw)
                    f = _fit_font_to_cap_height(font_name, target_text_h * scale,
                                                sample='8')
                    bb = f.getbbox(val)
                    tw = bb[2] - bb[0]
                th = bb[3] - bb[1]
                tx = cursor + (cw - tw) * 0.5 - bb[0]
                ty = y0 + (eff_h - th) * 0.5 - bb[1]
                d.text((tx, ty), val, font=f, fill=rgba(color, 1.0))

                # Horizontal mechanical split seam
                d.rectangle(
                    (cursor + bw, mid_y - seam_h * 0.5,
                     cursor + cw - bw, mid_y + seam_h * 0.5),
                    fill=(4, 6, 10, 235))
                # Subtle specular bottom edge of seam
                d.line(
                    [(cursor + bw * 2, mid_y + seam_h * 0.5 + 1),
                     (cursor + cw - bw * 2, mid_y + seam_h * 0.5 + 1)],
                    fill=rgba(blend_rgb(card_rgb, (255, 255, 255), 0.14), 0.55),
                    width=1)

                # Left & right mechanical hinge pins
                hinge_w = max(8, int(round(cw * 0.028)))
                hinge_h = max(24, int(round(eff_h * 0.11)))
                hinge_c = rgba(blend_rgb(border_rgb, (160, 175, 200), 0.25), 0.9)
                d.rounded_rectangle(
                    (cursor - 1, mid_y - hinge_h * 0.5,
                     cursor + hinge_w, mid_y + hinge_h * 0.5),
                    radius=max(2, hinge_w // 3), fill=hinge_c)
                d.rounded_rectangle(
                    (cursor + cw - hinge_w, mid_y - hinge_h * 0.5,
                     cursor + cw + 1, mid_y + hinge_h * 0.5),
                    radius=max(2, hinge_w // 3), fill=hinge_c)

            elif kind == 'colon':
                cx = cursor + cw * 0.5
                dot_sz = max(10, eff_h * 0.055)
                if colon_on:
                    _draw_colon_shape(d, cx, y0, eff_h, dot_sz, colon_style,
                                      rgba(accent, 1.0))
                else:
                    _draw_colon_shape(d, cx, y0, eff_h, dot_sz, colon_style,
                                      rgba(border_rgb, 0.4))

            cursor += cw + gap
        _cache_put(_digits_cache, cache_key, canvas)

    _composite_layer(img, canvas, (left_x - pad, el['y'] - pad),
                     glow=glow, opacity=opacity)


def _draw_minimal_digits(img, el, value, maxw, color, accent, opacity, glow,
                         colon_on, gap_ratio):
    font_name = el.get('font', 'bold') or 'bold'
    f, glyphs, total, adv_gap, eff_h, ref_mid = _measure_minimal_digits(
        value, el.get('height', 400), font_name=font_name, max_width=maxw,
        gap_ratio=gap_ratio)
    align = el.get('align', 'center')
    if align == 'left':
        left_x = el['x']
    elif align == 'right':
        left_x = el['x'] - total
    else:
        left_x = el['x'] - total * 0.5

    pad = max(24, int(round(eff_h * (0.16 if glow > 0.01 else 0.05))))
    layer_w = int(math.ceil(total)) + pad * 2
    layer_h = int(math.ceil(eff_h)) + pad * 2
    canvas = Image.new('RGBA', (layer_w, layer_h), (0, 0, 0, 0))
    d = ImageDraw.Draw(canvas)

    ref_bb = f.getbbox('8')
    baseline_y = pad - ref_bb[1]
    colon_style = el.get('colon_style', 'dots')

    cursor = pad
    for ch, gw, bb, x_off in glyphs:
        if ch == ':':
            if colon_style == 'none':
                pass
            else:
                cx = cursor + gw * 0.5
                dot_sz = max(8, eff_h * 0.095)
                if colon_on:
                    _draw_colon_shape(d, cx, pad, eff_h, dot_sz, colon_style,
                                      rgba(accent, 1.0))
                else:
                    _draw_colon_shape(d, cx, pad, eff_h, dot_sz, colon_style,
                                      rgba(accent, 0.14))
        elif ch != ' ':
            d.text((cursor + x_off - bb[0], baseline_y), ch, font=f,
                   fill=rgba(color, 1.0))
        cursor += gw + adv_gap

    _composite_layer(img, canvas, (left_x - pad, el['y'] - pad),
                     glow=glow, opacity=opacity)


# ---------------------------------------------------------------------------
# Analog Clock (2x supersampled cached dial + anti-aliased hands)
# ---------------------------------------------------------------------------

def _analog_dial_plate(style, radius, color, accent, face_rgb, border_rgb,
                       tick_rgb, show_numbers):
    """Build or retrieve cached 2x-resolution static analog dial plate."""
    key = (style, radius, color, accent, face_rgb, border_rgb, tick_rgb,
           bool(show_numbers))
    if key in _dial_cache:
        _dial_cache.move_to_end(key)
        return _dial_cache[key]

    ss = 2
    pad = max(14, int(round(radius * 0.06)))
    size = (radius + pad) * 2
    S = size * ss
    R = radius * ss
    cx = cy = S * 0.5

    dial = Image.new('RGBA', (S, S), (0, 0, 0, 0))
    d = ImageDraw.Draw(dial)

    # Outer soft shadow
    if style != 'minimal':
        d.ellipse((cx - R - 4 * ss, cy - R - 2 * ss,
                   cx + R + 4 * ss, cy + R + 6 * ss),
                  fill=(0, 0, 0, 90))

    # Main dial face
    d.ellipse((cx - R, cy - R, cx + R, cy + R), fill=rgba(face_rgb, 1.0))

    # Subtle recessed inner ring for depth
    if style == 'chronograph':
        inner_r = R * 0.72
        inner_c = blend_rgb(face_rgb, (0, 0, 0), 0.22)
        d.ellipse((cx - inner_r, cy - inner_r, cx + inner_r, cy + inner_r),
                  fill=rgba(inner_c, 1.0),
                  outline=rgba(border_rgb, 0.45), width=max(2, ss))
        # Outer chapter ring hairline
        ch_r = R * 0.94
        d.ellipse((cx - ch_r, cy - ch_r, cx + ch_r, cy + ch_r),
                  outline=rgba(border_rgb, 0.55), width=max(2, ss))
    elif style in ('swiss', 'braun'):
        bezel_w = max(4, int(round(R * (0.016 if style == 'swiss' else 0.02))))
        d.ellipse((cx - R, cy - R, cx + R, cy + R),
                  outline=rgba(border_rgb, 0.95), width=bezel_w)
    elif style == 'minimal':
        d.ellipse((cx - R, cy - R, cx + R, cy + R),
                  outline=rgba(border_rgb, 0.55), width=max(2, int(R * 0.008)))

    if style == 'chronograph':
        bezel_w = max(5, int(round(R * 0.022)))
        d.ellipse((cx - R, cy - R, cx + R, cy + R),
                  outline=rgba(border_rgb, 1.0), width=bezel_w)

    # Tick marks
    for i in range(60):
        ang = math.radians(i * 6.0 - 90.0)
        ca, sa = math.cos(ang), math.sin(ang)
        is_hour = (i % 5 == 0)
        is_card = (i % 15 == 0)

        if style == 'swiss':
            if is_hour:
                r_out = R * 0.90
                r_in = R * (0.71 if is_card else 0.74)
                tw = R * (0.044 if is_card else 0.036)
                _draw_radial_bar(d, cx, cy, ang, r_in, r_out, tw,
                                 rgba(color, 0.98))
            else:
                r_out = R * 0.90
                r_in = R * 0.845
                tw = R * 0.013
                _draw_radial_bar(d, cx, cy, ang, r_in, r_out, tw,
                                 rgba(tick_rgb, 0.8))

        elif style == 'braun':
            r_out = R * 0.91
            r_in = R * (0.81 if is_hour else 0.855)
            tw = R * (0.019 if is_hour else 0.009)
            fill = rgba(color if is_hour else tick_rgb, 0.95 if is_hour else 0.6)
            _draw_radial_bar(d, cx, cy, ang, r_in, r_out, tw, fill)

        elif style == 'chronograph':
            if i == 0:
                # Iconic pilot triangle at 12 o'clock
                p_tip = (cx, cy - R * 0.74)
                p_l = (cx - R * 0.055, cy - R * 0.88)
                p_r = (cx + R * 0.055, cy - R * 0.88)
                d.polygon([p_tip, p_l, p_r], fill=rgba(accent, 1.0))
            elif is_hour:
                r_out = R * 0.88
                r_in = R * (0.76 if is_card else 0.785)
                tw = R * (0.032 if is_card else 0.022)
                _draw_radial_bar(d, cx, cy, ang, r_in, r_out, tw,
                                 rgba(color, 0.95))
            else:
                r_out = R * 0.90
                r_in = R * 0.855
                tw = R * 0.009
                _draw_radial_bar(d, cx, cy, ang, r_in, r_out, tw,
                                 rgba(tick_rgb, 0.55))

        else:  # minimal
            if is_hour:
                dist = R * 0.84
                dot_r = R * (0.024 if is_card else 0.013)
                px = cx + ca * dist
                py = cy + sa * dist
                fill = rgba(color if is_card else tick_rgb,
                            0.95 if is_card else 0.72)
                d.ellipse((px - dot_r, py - dot_r, px + dot_r, py + dot_r),
                          fill=fill)

    # Optional numbers
    if show_numbers:
        if style == 'chronograph':
            # Pilot 05..60 or 12/3/6/9
            num_r = R * 0.62
            fsize = max(14, int(round(R * 0.115)))
            f = load_font('mono_bold', fsize)
            for h_idx in (3, 6, 9):
                ang = math.radians(h_idx * 30.0 - 90.0)
                nx = cx + math.cos(ang) * num_r
                ny = cy + math.sin(ang) * num_r
                d.text((nx, ny), str(h_idx), font=f, fill=rgba(color, 0.85),
                       anchor='mm')
        else:
            num_r = R * (0.68 if style == 'braun' else 0.65)
            fsize = max(14, int(round(R * (0.11 if style == 'braun' else 0.12))))
            f = load_font('sans' if style == 'braun' else 'bold', fsize)
            hours = range(1, 13) if style == 'braun' else (12, 3, 6, 9)
            for h_idx in hours:
                ang = math.radians(h_idx * 30.0 - 90.0)
                nx = cx + math.cos(ang) * num_r
                ny = cy + math.sin(ang) * num_r
                d.text((nx, ny), str(h_idx), font=f, fill=rgba(color, 0.9),
                       anchor='mm')

    _cache_put(_dial_cache, key, (dial, pad, size))
    return dial, pad, size


def _draw_radial_bar(draw, cx, cy, angle_rad, r_in, r_out, width, fill):
    ca, sa = math.cos(angle_rad), math.sin(angle_rad)
    px, py = -sa * (width * 0.5), ca * (width * 0.5)
    x0, y0 = cx + ca * r_in, cy + sa * r_in
    x1, y1 = cx + ca * r_out, cy + sa * r_out
    draw.polygon([
        (x0 - px, y0 - py),
        (x0 + px, y0 + py),
        (x1 + px, y1 + py),
        (x1 - px, y1 - py),
    ], fill=fill)


def _draw_tapered_hand(draw, cx, cy, angle_rad, back_len, tip_len,
                       w_base, w_tip, fill):
    ca, sa = math.cos(angle_rad), math.sin(angle_rad)
    nx, ny = -sa, ca
    bx, by = cx - ca * back_len, cy - sa * back_len
    tx, ty = cx + ca * tip_len, cy + sa * tip_len
    hb = w_base * 0.5
    ht = w_tip * 0.5
    draw.polygon([
        (bx - nx * hb, by - ny * hb),
        (bx + nx * hb, by + ny * hb),
        (tx + nx * ht, ty + ny * ht),
        (tx - nx * ht, ty - ny * ht),
    ], fill=fill)


def _draw_analog_element(img, el, ctx):
    now = ctx.get('now') or datetime.datetime.now()
    radius = max(40, int(round(el.get('radius', 340))))
    style = el.get('style', 'swiss')
    color = hex_to_rgb(el.get('color'), (242, 245, 250))
    accent = hex_to_rgb(el.get('accent'), (230, 57, 70))
    face_rgb = hex_to_rgb(el.get('face_color'), (16, 21, 30))
    border_rgb = hex_to_rgb(el.get('border_color'), (44, 55, 73))
    tick_rgb = (hex_to_rgb(el['tick_color'], color)
                if el.get('tick_color') else blend_rgb(face_rgb, color, 0.58))
    show_seconds = bool(el.get('show_seconds', True))
    show_numbers = bool(el.get('show_numbers', False))
    smooth = bool(el.get('smooth_sweep', True))
    glow = float(el.get('glow', 0.0) or 0.0)
    opacity = float(el.get('opacity', 1.0))

    base_dial, pad, size = _analog_dial_plate(
        style, radius, color, accent, face_rgb, border_rgb, tick_rgb,
        show_numbers)

    # Copy cached 2x dial and draw hands
    ss = 2
    work = base_dial.copy()
    d = ImageDraw.Draw(work)
    S = size * ss
    R = radius * ss
    cx = cy = S * 0.5

    sec = now.second
    minute = now.minute + (sec / 60.0 if smooth else 0.0)
    hour = (now.hour % 12) + minute / 60.0

    ang_h = math.radians(hour * 30.0 - 90.0)
    ang_m = math.radians(minute * 6.0 - 90.0)
    ang_s = math.radians(sec * 6.0 - 90.0)

    # Subtle hand shadow offset
    sh_off = max(2, int(round(R * 0.008)))

    if style == 'swiss':
        # Hour hand (Mondaine bold tapered baton)
        _draw_tapered_hand(d, cx + sh_off, cy + sh_off, ang_h, R * 0.14, R * 0.55,
                           R * 0.056, R * 0.044, (0, 0, 0, 95))
        _draw_tapered_hand(d, cx, cy, ang_h, R * 0.14, R * 0.55,
                           R * 0.056, R * 0.044, rgba(color, 1.0))
        # Minute hand
        _draw_tapered_hand(d, cx + sh_off, cy + sh_off, ang_m, R * 0.16, R * 0.80,
                           R * 0.044, R * 0.032, (0, 0, 0, 95))
        _draw_tapered_hand(d, cx, cy, ang_m, R * 0.16, R * 0.80,
                           R * 0.044, R * 0.032, rgba(color, 1.0))
        if show_seconds:
            # Iconic red lollipop second hand
            _draw_tapered_hand(d, cx, cy, ang_s, R * 0.24, R * 0.65,
                               R * 0.018, R * 0.015, rgba(accent, 1.0))
            lx = cx + math.cos(ang_s) * (R * 0.66)
            ly = cy + math.sin(ang_s) * (R * 0.66)
            lr = R * 0.058
            d.ellipse((lx - lr, ly - lr, lx + lr, ly + lr),
                      fill=rgba(accent, 1.0))
            hub_r = R * 0.032
            d.ellipse((cx - hub_r, cy - hub_r, cx + hub_r, cy + hub_r),
                      fill=rgba(accent, 1.0))
            pin_r = R * 0.012
            d.ellipse((cx - pin_r, cy - pin_r, cx + pin_r, cy + pin_r),
                      fill=rgba(face_rgb, 1.0))
        else:
            hub_r = R * 0.032
            d.ellipse((cx - hub_r, cy - hub_r, cx + hub_r, cy + hub_r),
                      fill=rgba(color, 1.0))

    elif style == 'braun':
        # Braun clean geometric straight hands with subtle rounded tips
        _draw_tapered_hand(d, cx, cy, ang_h, R * 0.09, R * 0.54,
                           R * 0.038, R * 0.034, rgba(color, 1.0))
        _draw_tapered_hand(d, cx, cy, ang_m, R * 0.11, R * 0.81,
                           R * 0.028, R * 0.022, rgba(color, 1.0))
        if show_seconds:
            _draw_tapered_hand(d, cx, cy, ang_s, R * 0.18, R * 0.84,
                               R * 0.014, R * 0.010, rgba(accent, 1.0))
            hub_r = R * 0.028
            d.ellipse((cx - hub_r, cy - hub_r, cx + hub_r, cy + hub_r),
                      fill=rgba(accent, 1.0))
            pin_r = R * 0.011
            d.ellipse((cx - pin_r, cy - pin_r, cx + pin_r, cy + pin_r),
                      fill=rgba(face_rgb, 1.0))
        else:
            hub_r = R * 0.026
            d.ellipse((cx - hub_r, cy - hub_r, cx + hub_r, cy + hub_r),
                      fill=rgba(color, 1.0))

    elif style == 'chronograph':
        # Luminous sword hands
        core_c = blend_rgb(color, (255, 255, 255), 0.55)
        _draw_tapered_hand(d, cx, cy, ang_h, R * 0.12, R * 0.52,
                           R * 0.052, R * 0.020, rgba(color, 1.0))
        _draw_tapered_hand(d, cx, cy, ang_h, R * 0.02, R * 0.44,
                           R * 0.020, R * 0.010, rgba(core_c, 0.9))
        _draw_tapered_hand(d, cx, cy, ang_m, R * 0.14, R * 0.77,
                           R * 0.038, R * 0.014, rgba(color, 1.0))
        _draw_tapered_hand(d, cx, cy, ang_m, R * 0.02, R * 0.68,
                           R * 0.014, R * 0.007, rgba(core_c, 0.9))
        if show_seconds:
            _draw_tapered_hand(d, cx, cy, ang_s, R * 0.22, R * 0.84,
                               R * 0.014, R * 0.007, rgba(accent, 1.0))
            hub_r = R * 0.034
            d.ellipse((cx - hub_r, cy - hub_r, cx + hub_r, cy + hub_r),
                      fill=rgba(accent, 1.0))
            pin_r = R * 0.014
            d.ellipse((cx - pin_r, cy - pin_r, cx + pin_r, cy + pin_r),
                      fill=rgba(face_rgb, 1.0))
        else:
            hub_r = R * 0.030
            d.ellipse((cx - hub_r, cy - hub_r, cx + hub_r, cy + hub_r),
                      fill=rgba(color, 1.0))

    else:  # minimal
        _draw_tapered_hand(d, cx, cy, ang_h, R * 0.08, R * 0.52,
                           R * 0.032, R * 0.024, rgba(color, 1.0))
        _draw_tapered_hand(d, cx, cy, ang_m, R * 0.10, R * 0.78,
                           R * 0.022, R * 0.016, rgba(color, 1.0))
        if show_seconds:
            _draw_tapered_hand(d, cx, cy, ang_s, R * 0.16, R * 0.82,
                               R * 0.011, R * 0.008, rgba(accent, 1.0))
        hub_r = R * 0.024
        d.ellipse((cx - hub_r, cy - hub_r, cx + hub_r, cy + hub_r),
                  fill=rgba(accent if show_seconds else color, 1.0))

    out = work.resize((size, size), Image.BILINEAR)
    dest_x = el['x'] - size * 0.5
    dest_y = el['y'] - size * 0.5
    _composite_layer(img, out, (dest_x, dest_y), glow=glow, opacity=opacity)


# ---------------------------------------------------------------------------
# Progress Indicators (Bar / Dots / Ring)
# ---------------------------------------------------------------------------

def _progress_fraction(source, ctx):
    now = ctx.get('now') or datetime.datetime.now()
    if source == 'seconds':
        return now.second / 59.0 if now.second > 0 else 0.0
    if source == 'minutes':
        return (now.minute + now.second / 60.0) / 60.0
    if source == 'day':
        return (now.hour * 3600 + now.minute * 60 + now.second) / 86400.0
    if source == 'battery':
        b = ctx.get('battery')
        return max(0.0, min(1.0, (b if b is not None else 76) / 100.0))
    return 0.5


def _draw_progress_element(img, el, ctx):
    shape = el.get('shape', 'bar')
    source = el.get('source', 'seconds')
    frac = max(0.0, min(1.0, _progress_fraction(source, ctx)))
    color = hex_to_rgb(el.get('color'), (255, 176, 74))
    track = hex_to_rgb(el.get('track_color'), (28, 36, 50))
    glow = float(el.get('glow', 0.0) or 0.0)
    opacity = float(el.get('opacity', 1.0))
    align = el.get('align', 'center')

    if shape == 'ring':
        radius = max(24, int(round(el.get('radius', 180))))
        thick = max(2, int(round(el.get('thickness', 12))))
        pad = max(18, int(round(thick * 2.5 if glow > 0.01 else thick)))
        size = (radius + pad) * 2
        ss = 2
        S = size * ss
        R = radius * ss
        T = thick * ss
        cx = cy = S * 0.5

        layer = Image.new('RGBA', (S, S), (0, 0, 0, 0))
        d = ImageDraw.Draw(layer)
        bbox = (cx - R, cy - R, cx + R, cy + R)
        # Track ring
        d.ellipse(bbox, outline=rgba(track, 1.0), width=T)

        # Active arc starting at -90 deg (12 o'clock)
        if frac > 0.002:
            end_deg = -90.0 + frac * 360.0
            d.arc(bbox, start=-90.0, end=end_deg, fill=rgba(color, 1.0), width=T)
            # Round endcaps for crisp luxury polish
            cap_r = T * 0.5
            r_mid = R - cap_r
            for deg in (-90.0, end_deg):
                rad = math.radians(deg)
                px = cx + math.cos(rad) * r_mid
                py = cy + math.sin(rad) * r_mid
                d.ellipse((px - cap_r, py - cap_r, px + cap_r, py + cap_r),
                          fill=rgba(color, 1.0))

        out = layer.resize((size, size), Image.LANCZOS)
        _composite_layer(img, out, (el['x'] - size * 0.5, el['y'] - size * 0.5),
                         glow=glow, opacity=opacity)
        return

    w = max(20, int(round(el.get('w', 640))))
    h = max(4, int(round(el.get('h', 8))))
    if align == 'left':
        x0 = el['x']
    elif align == 'right':
        x0 = el['x'] - w
    else:
        x0 = el['x'] - w * 0.5
    y0 = el['y']

    pad = max(14, int(round(h * 2.5 if glow > 0.01 else 6)))
    lw = w + pad * 2
    lh = h + pad * 2

    if shape == 'dots':
        segs = max(6, min(60, int(round(el.get('segments', 60)))))
        ss = 2
        layer = Image.new('RGBA', (lw * ss, lh * ss), (0, 0, 0, 0))
        d = ImageDraw.Draw(layer)
        dot_d = min(h, (w / float(segs)) * 0.72) * ss
        dot_r = max(2.0, dot_d * 0.5)
        span = (w - dot_d / ss) * ss
        step = span / float(max(1, segs - 1))
        lit_count = int(round(frac * segs))
        cy = (pad + h * 0.5) * ss
        hi_color = blend_rgb(color, (255, 255, 255), 0.35)
        for i in range(segs):
            cx = (pad * ss) + dot_r + i * step
            if i < lit_count:
                r_use = dot_r * (1.22 if i == lit_count - 1 else 1.0)
                fill = rgba(hi_color if i == lit_count - 1 else color, 1.0)
            else:
                r_use = dot_r * 0.82
                fill = rgba(track, 1.0)
            d.ellipse((cx - r_use, cy - r_use, cx + r_use, cy + r_use),
                      fill=fill)
        out = layer.resize((lw, lh), Image.LANCZOS)
        _composite_layer(img, out, (x0 - pad, y0 - pad),
                         glow=glow, opacity=opacity)
        return

    # Bar shape
    layer = Image.new('RGBA', (lw, lh), (0, 0, 0, 0))
    d = ImageDraw.Draw(layer)
    rad = max(1, h // 2)
    d.rounded_rectangle((pad, pad, pad + w, pad + h), radius=rad,
                        fill=rgba(track, 1.0))
    fill_w = int(round(w * frac))
    if fill_w >= 2:
        fill_w = max(min(w, h), fill_w) if fill_w > 0 else 0
        d.rounded_rectangle((pad, pad, pad + fill_w, pad + h), radius=rad,
                            fill=rgba(color, 1.0))
    _composite_layer(img, layer, (x0 - pad, y0 - pad),
                     glow=glow, opacity=opacity)


# ---------------------------------------------------------------------------
# Text (with letter spacing & optional pill badge) & Rect (with rounded corners)
# ---------------------------------------------------------------------------

def _measure_text_run(f, text, letter_spacing=0):
    if not text:
        return 0, 0, (0, 0, 0, 0)
    if not letter_spacing:
        bb = f.getbbox(text)
        return bb[2] - bb[0], bb[3] - bb[1], bb
    # Measure per-character with tracking
    total_w = 0.0
    min_y = 10**9
    max_y = -10**9
    for i, ch in enumerate(text):
        adv = f.getlength(ch)
        bb = f.getbbox(ch)
        if bb:
            min_y = min(min_y, bb[1])
            max_y = max(max_y, bb[3])
        total_w += adv
        if i < len(text) - 1:
            total_w += letter_spacing
    if min_y > max_y:
        min_y, max_y = 0, 0
    return int(round(total_w)), int(round(max_y - min_y)), (0, min_y, int(round(total_w)), max_y)


def _draw_text_element(img, el, value):
    if not value:
        return
    if el.get('uppercase'):
        value = value.upper()
    size = max(8, int(round(el.get('size', 48))))
    f = load_font(el.get('font', 'sans'), size)
    ls = float(el.get('letter_spacing', 0) or 0)
    color = hex_to_rgb(el.get('color'), (232, 240, 255))
    opacity = float(el.get('opacity', 1.0))
    bg_hex = (el.get('bg_color') or '').strip()
    border_hex = (el.get('border_color') or '').strip()
    has_pill = bool(bg_hex or border_hex)
    pad_x = int(round(el.get('pad_x', 26))) if has_pill else 0
    pad_y = int(round(el.get('pad_y', 12))) if has_pill else 0

    tw, th, bb = _measure_text_run(f, value, ls)
    box_w = tw + pad_x * 2
    box_h = th + pad_y * 2

    align = el.get('align', 'center')
    if align == 'left':
        x0 = el['x']
    elif align == 'right':
        x0 = el['x'] - box_w
    else:
        x0 = el['x'] - box_w * 0.5
    y0 = el['y'] - box_h * 0.5

    margin = 4
    layer = Image.new('RGBA', (int(math.ceil(box_w)) + margin * 2,
                               int(math.ceil(box_h)) + margin * 2),
                      (0, 0, 0, 0))
    d = ImageDraw.Draw(layer)

    if has_pill:
        rad = min(box_h // 2, max(0, int(round(el.get('radius', 999)))))
        fill_c = rgba(hex_to_rgb(bg_hex), 1.0) if bg_hex else None
        out_c = rgba(hex_to_rgb(border_hex), 1.0) if border_hex else None
        d.rounded_rectangle(
            (margin, margin, margin + box_w, margin + box_h),
            radius=rad, fill=fill_c, outline=out_c, width=2 if out_c else 0)

    tx = margin + pad_x - (bb[0] if not ls else 0)
    ty = margin + pad_y - bb[1]
    if not ls:
        d.text((tx, ty), value, font=f, fill=rgba(color, 1.0))
    else:
        cx = tx
        for ch in value:
            d.text((cx, ty), ch, font=f, fill=rgba(color, 1.0))
            cx += f.getlength(ch) + ls

    _composite_layer(img, layer, (x0 - margin, y0 - margin),
                     glow=0.0, opacity=opacity)


def _draw_rect_element(img, el):
    w = max(1, int(round(el.get('w', 800))))
    h = max(1, int(round(el.get('h', 4))))
    color = hex_to_rgb(el.get('color'), (32, 42, 56))
    opacity = float(el.get('opacity', 1.0))
    rad = max(0, int(round(el.get('radius', 0) or 0)))
    border_hex = (el.get('border_color') or '').strip()
    bw = max(0, int(round(el.get('border_width', 0) or 0)))
    align = el.get('align', 'center')
    if align == 'left':
        x0 = el['x']
    elif align == 'right':
        x0 = el['x'] - w
    else:
        x0 = el['x'] - w * 0.5
    y0 = el['y']

    if opacity >= 0.999 and rad == 0 and not (border_hex and bw > 0):
        draw = ImageDraw.Draw(img)
        draw.rectangle([x0, y0, x0 + w, y0 + h], fill=color)
        return

    margin = max(2, bw)
    layer = Image.new('RGBA', (w + margin * 2, h + margin * 2), (0, 0, 0, 0))
    d = ImageDraw.Draw(layer)
    out_c = rgba(hex_to_rgb(border_hex), 1.0) if (border_hex and bw > 0) else None
    d.rounded_rectangle(
        (margin, margin, margin + w, margin + h),
        radius=min(rad, min(w, h) // 2),
        fill=rgba(color, 1.0),
        outline=out_c,
        width=bw if out_c else 0)
    _composite_layer(img, layer, (x0 - margin, y0 - margin),
                     glow=0.0, opacity=opacity)


# ---------------------------------------------------------------------------
# Calendar Widget (cached per day & style)
# ---------------------------------------------------------------------------

def _draw_calendar_element(img, el, ctx):
    now = ctx.get('now') or datetime.datetime.now()
    w = max(240, int(round(el.get('w', 920))))
    h = max(240, int(round(el.get('h', 960))))
    style = el.get('style', 'card')
    lang = el.get('lang', 'zh')
    week_start = el.get('week_start', 'mon')
    color = hex_to_rgb(el.get('color'), (228, 235, 245))
    accent = hex_to_rgb(el.get('accent'), (255, 176, 74))
    today_fg = hex_to_rgb(el.get('today_text_color'), (8, 10, 15))
    weekend_rgb = hex_to_rgb(el.get('weekend_color'), (255, 140, 107))
    muted_rgb = hex_to_rgb(el.get('muted_color'), (96, 112, 138))
    card_rgb = hex_to_rgb(el.get('card_color'), (16, 21, 31))
    border_rgb = hex_to_rgb(el.get('border_color'), (34, 45, 64))
    hi_style = el.get('highlight_style', 'circle')
    show_header = bool(el.get('show_header', True))
    show_other = bool(el.get('show_other_months', True))
    show_grid = bool(el.get('show_grid', False))
    radius = max(0, int(round(el.get('radius', 28) or 0)))
    opacity = float(el.get('opacity', 1.0))

    align = el.get('align', 'center')
    if align == 'left':
        x0 = el['x']
    elif align == 'right':
        x0 = el['x'] - w
    else:
        x0 = el['x'] - w * 0.5
    y0 = el['y']

    cache_key = (
        now.year, now.month, now.day, w, h, style, lang, week_start,
        color, accent, today_fg, weekend_rgb, muted_rgb, card_rgb,
        border_rgb, hi_style, show_header, show_other, show_grid, radius
    )
    if cache_key in _cal_cache:
        _cal_cache.move_to_end(cache_key)
        layer = _cal_cache[cache_key]
    else:
        layer = _render_calendar_layer(
            now, w, h, style, lang, week_start, color, accent, today_fg,
            weekend_rgb, muted_rgb, card_rgb, border_rgb, hi_style,
            show_header, show_other, show_grid, radius)
        _cache_put(_cal_cache, cache_key, layer)

    _composite_layer(img, layer, (x0, y0), glow=0.0, opacity=opacity)


def _render_calendar_layer(now, w, h, style, lang, week_start, color, accent,
                           today_fg, weekend_rgb, muted_rgb, card_rgb,
                           border_rgb, hi_style, show_header, show_other,
                           show_grid, radius):
    layer = Image.new('RGBA', (w, h), (0, 0, 0, 0))
    d = ImageDraw.Draw(layer)

    first_wd = 0 if week_start == 'mon' else 6
    cal = _pycal.Calendar(firstweekday=first_wd)
    weeks = cal.monthdatescalendar(now.year, now.month)
    # Keep consistent visual rhythm (5 or 6 rows)
    nrows = len(weeks)

    pad_x = int(round(w * (0.045 if style != 'minimal' else 0.02)))
    pad_y = int(round(h * (0.045 if style != 'minimal' else 0.02)))

    if style in ('card', 'editorial'):
        cr = min(radius, min(w, h) // 4)
        d.rounded_rectangle((1, 1, w - 2, h - 2), radius=cr,
                            fill=rgba(card_rgb, 0.96),
                            outline=rgba(border_rgb, 0.95), width=2)
        # Subtle top edge highlight
        if cr < w // 2:
            d.line([(cr, 2), (w - cr, 2)],
                   fill=rgba(blend_rgb(border_rgb, (255, 255, 255), 0.25), 0.45),
                   width=1)

    grid_x0 = pad_x
    grid_x1 = w - pad_x
    grid_y0 = pad_y
    grid_y1 = h - pad_y

    # Editorial wide split: left hero column + right calendar grid
    if style == 'editorial' and w >= h * 1.25:
        split_x = int(round(w * 0.30))
        d.line([(split_x, pad_y), (split_x, h - pad_y)],
               fill=rgba(border_rgb, 0.8), width=2)
        cx_l = split_x * 0.5
        f_mo = load_font('bold', max(48, int(round(h * 0.26))))
        f_yr = load_font('cjk' if lang == 'zh' else 'mono_bold',
                         max(24, int(round(h * 0.055))))
        f_sub = load_font('cjk' if lang == 'zh' else 'bold',
                          max(22, int(round(h * 0.05))))
        mo_txt = '%02d' % now.month
        d.text((cx_l, h * 0.30), mo_txt, font=f_mo, fill=rgba(accent, 1.0),
               anchor='mm')
        yr_label = '%d年' % now.year if lang == 'zh' else str(now.year)
        d.text((cx_l, h * 0.54), yr_label, font=f_yr, fill=rgba(color, 0.9),
               anchor='mm')
        sub_label = (('%d月%d日 · %s' % (now.month, now.day, WEEK_CN[now.weekday()]))
                     if lang == 'zh'
                     else ('%s %d · %s' % (MONTH_EN[now.month], now.day,
                                           WEEK_EN[now.weekday()])))
        d.text((cx_l, h * 0.65), sub_label, font=f_sub,
               fill=rgba(muted_rgb, 1.0), anchor='mm')
        wk_txt = ('第 %d 周' % now.isocalendar()[1]) if lang == 'zh' else ('WEEK %d' % now.isocalendar()[1])
        d.text((cx_l, h * 0.75), wk_txt, font=f_sub,
               fill=rgba(muted_rgb, 0.8), anchor='mm')
        grid_x0 = split_x + pad_x
        show_header = False

    # Optional top header inside the calendar widget
    if show_header:
        hdr_h = max(56, int(round(h * 0.13)))
        hdr_cy = grid_y0 + hdr_h * 0.48
        if lang == 'zh':
            title = '%d年 %d月' % (now.year, now.month)
            sub = '%s  ·  第%d周' % (MONTH_EN[now.month], now.isocalendar()[1])
            f_title = load_font('cjk', max(26, int(round(hdr_h * 0.46))))
            f_sub = load_font('cjk', max(18, int(round(hdr_h * 0.27))))
        else:
            title = '%s %d' % (MONTH_FULL_EN[now.month], now.year)
            sub = 'W%02d' % now.isocalendar()[1]
            f_title = load_font('bold', max(26, int(round(hdr_h * 0.44))))
            f_sub = load_font('mono_bold', max(18, int(round(hdr_h * 0.28))))
        d.text((grid_x0 + 8, hdr_cy), title, font=f_title,
               fill=rgba(color, 1.0), anchor='lm')
        d.text((grid_x1 - 8, hdr_cy), sub, font=f_sub,
               fill=rgba(accent, 0.9), anchor='rm')
        sep_y = grid_y0 + hdr_h
        d.line([(grid_x0, sep_y), (grid_x1, sep_y)],
               fill=rgba(border_rgb, 0.85), width=2)
        grid_y0 = sep_y + max(10, int(round(h * 0.02)))

    # Weekday header bar
    grid_w = grid_x1 - grid_x0
    col_w = grid_w / 7.0
    wk_h = max(36, int(round((grid_y1 - grid_y0) * 0.11)))
    wk_cy = grid_y0 + wk_h * 0.5
    if lang == 'zh':
        labels = list(WEEK_SHORT_CN)
        f_wk = load_font('cjk', max(20, int(round(min(col_w * 0.34, wk_h * 0.50)))))
    else:
        labels = list(WEEK_EN)
        f_wk = load_font('bold', max(16, int(round(min(col_w * 0.24, wk_h * 0.42)))))
    if week_start == 'sun':
        labels = [labels[-1]] + labels[:-1]

    for col_i, lbl in enumerate(labels):
        cx = grid_x0 + (col_i + 0.5) * col_w
        # Determine if column is Saturday/Sunday
        wd_num = (col_i + first_wd) % 7
        is_wknd = wd_num in (5, 6)
        c_lbl = weekend_rgb if is_wknd else muted_rgb
        d.text((cx, wk_cy), lbl, font=f_wk, fill=rgba(c_lbl, 0.95), anchor='mm')

    days_y0 = grid_y0 + wk_h + max(6, int(round(h * 0.01)))
    d.line([(grid_x0, days_y0), (grid_x1, days_y0)],
           fill=rgba(border_rgb, 0.55), width=1)

    days_h = max(60, grid_y1 - days_y0)
    row_h = days_h / float(nrows)
    day_font_sz = max(20, int(round(min(col_w * 0.36, row_h * 0.42))))
    f_day = load_font('sans', day_font_sz)
    f_today = load_font('bold', day_font_sz)

    for r_i, week in enumerate(weeks):
        ry_top = days_y0 + r_i * row_h
        cy = ry_top + row_h * 0.5
        if show_grid and r_i > 0:
            d.line([(grid_x0, ry_top), (grid_x1, ry_top)],
                   fill=rgba(border_rgb, 0.38), width=1)
        for c_i, dt in enumerate(week):
            cx = grid_x0 + (c_i + 0.5) * col_w
            in_month = (dt.month == now.month)
            if not in_month and not show_other:
                continue
            is_today = (dt.year == now.year and dt.month == now.month
                        and dt.day == now.day)
            is_wknd = (dt.weekday() in (5, 6))

            if is_today:
                badge_r = min(col_w, row_h) * 0.37
                if hi_style == 'circle':
                    d.ellipse((cx - badge_r, cy - badge_r,
                               cx + badge_r, cy + badge_r),
                              fill=rgba(accent, 1.0))
                    txt_c = today_fg
                elif hi_style == 'pill':
                    pw = col_w * 0.40
                    ph = row_h * 0.36
                    d.rounded_rectangle((cx - pw, cy - ph, cx + pw, cy + ph),
                                        radius=min(pw, ph) * 0.55,
                                        fill=rgba(accent, 1.0))
                    txt_c = today_fg
                else:  # ring
                    bw = max(3, int(round(badge_r * 0.14)))
                    d.ellipse((cx - badge_r, cy - badge_r,
                               cx + badge_r, cy + badge_r),
                              fill=rgba(accent, 0.14),
                              outline=rgba(accent, 1.0), width=bw)
                    txt_c = accent
                d.text((cx, cy), str(dt.day), font=f_today,
                       fill=rgba(txt_c, 1.0), anchor='mm')
            else:
                if not in_month:
                    txt_c = muted_rgb
                    alpha = 0.36
                elif is_wknd:
                    txt_c = weekend_rgb
                    alpha = 0.92
                else:
                    txt_c = color
                    alpha = 0.96
                d.text((cx, cy), str(dt.day), font=f_day,
                       fill=rgba(txt_c, alpha), anchor='mm')

    return layer


# ---------------------------------------------------------------------------
# Vector Weather Icons & Weather / 7-Day Forecast Widget (cached)
# ---------------------------------------------------------------------------

def _fmt_temp(val_c, unit='C'):
    v = float(val_c)
    if unit == 'F':
        v = v * 9.0 / 5.0 + 32.0
    return '%d°' % int(round(v))


def _draw_cloud_shape(d, cx, cy, scale, fill, shadow_fill=None):
    """Draw a sculpted modern cloud centred around (cx, cy)."""
    s = float(scale)
    # Optional subtle back/lower shadow lobe
    if shadow_fill:
        d.rounded_rectangle(
            (cx - 0.44 * s, cy - 0.02 * s, cx + 0.44 * s, cy + 0.30 * s),
            radius=0.16 * s, fill=shadow_fill)
    # Main cloud lobes
    lobes = [
        (cx - 0.20 * s, cy + 0.04 * s, 0.22 * s),
        (cx - 0.03 * s, cy - 0.11 * s, 0.27 * s),
        (cx + 0.21 * s, cy + 0.03 * s, 0.21 * s),
    ]
    for lx, ly, lr in lobes:
        d.ellipse((lx - lr, ly - lr, lx + lr, ly + lr), fill=fill)
    d.rounded_rectangle(
        (cx - 0.42 * s, cy - 0.02 * s, cx + 0.42 * s, cy + 0.26 * s),
        radius=0.14 * s, fill=fill)


def _weather_icon(icon_key, size):
    """Render a crisp 2x anti-aliased vector weather icon (cached)."""
    size = max(24, int(round(size)))
    key = (icon_key, size)
    if key in _icon_cache:
        _icon_cache.move_to_end(key)
        return _icon_cache[key]

    ss = 2
    S = size * ss
    im = Image.new('RGBA', (S, S), (0, 0, 0, 0))
    d = ImageDraw.Draw(im)
    cx = cy = S * 0.5

    sun_c = (255, 194, 68, 255)
    sun_hi = (255, 232, 148, 255)
    cloud_c = (218, 230, 246, 255)
    cloud_sh = (146, 168, 198, 220)
    storm_c = (156, 174, 202, 255)
    rain_c = (86, 186, 255, 255)
    snow_c = (216, 242, 255, 255)
    bolt_c = (255, 208, 72, 255)

    if icon_key == 'sun':
        r_core = S * 0.23
        r_in = S * 0.32
        r_out = S * 0.42
        ray_w = max(4, int(round(S * 0.055)))
        for i in range(8):
            ang = math.radians(i * 45.0)
            p0 = (cx + math.cos(ang) * r_in, cy + math.sin(ang) * r_in)
            p1 = (cx + math.cos(ang) * r_out, cy + math.sin(ang) * r_out)
            _draw_capsule(d, p0, p1, ray_w, sun_c)
        d.ellipse((cx - r_core, cy - r_core, cx + r_core, cy + r_core),
                  fill=sun_c)
        r_hi = r_core * 0.62
        d.ellipse((cx - r_hi * 1.15, cy - r_hi * 1.15,
                   cx + r_hi * 0.75, cy + r_hi * 0.75), fill=sun_hi)

    elif icon_key == 'moon':
        # Crescent moon carved via alpha mask
        moon_mask = Image.new('L', (S, S), 0)
        md = ImageDraw.Draw(moon_mask)
        mr = S * 0.32
        mcx, mcy = cx - S * 0.04, cy + S * 0.02
        md.ellipse((mcx - mr, mcy - mr, mcx + mr, mcy + mr), fill=255)
        cut_r = mr * 0.88
        md.ellipse((mcx + mr * 0.42 - cut_r, mcy - mr * 0.34 - cut_r,
                    mcx + mr * 0.42 + cut_r, mcy - mr * 0.34 + cut_r), fill=0)
        moon_fill = Image.new('RGBA', (S, S), (242, 226, 174, 255))
        im.paste(moon_fill, (0, 0), moon_mask)
        # Two tiny 4-point sparkles
        for sx, sy, sr in ((cx + S * 0.23, cy - S * 0.24, S * 0.075),
                           (cx + S * 0.32, cy - S * 0.06, S * 0.045)):
            d.polygon([
                (sx, sy - sr), (sx + sr * 0.35, sy - sr * 0.35),
                (sx + sr, sy), (sx + sr * 0.35, sy + sr * 0.35),
                (sx, sy + sr), (sx - sr * 0.35, sy + sr * 0.35),
                (sx - sr, sy), (sx - sr * 0.35, sy - sr * 0.35),
            ], fill=(255, 240, 196, 235))

    elif icon_key == 'partly_cloudy':
        scx, scy = cx + S * 0.14, cy - S * 0.15
        sr = S * 0.17
        ray_w = max(3, int(round(S * 0.042)))
        for i in range(8):
            ang = math.radians(i * 45.0)
            p0 = (scx + math.cos(ang) * (sr * 1.3), scy + math.sin(ang) * (sr * 1.3))
            p1 = (scx + math.cos(ang) * (sr * 1.72), scy + math.sin(ang) * (sr * 1.72))
            _draw_capsule(d, p0, p1, ray_w, sun_c)
        d.ellipse((scx - sr, scy - sr, scx + sr, scy + sr), fill=sun_c)
        _draw_cloud_shape(d, cx - S * 0.05, cy + S * 0.12, S * 0.86,
                          cloud_c, cloud_sh)

    elif icon_key == 'cloud':
        _draw_cloud_shape(d, cx, cy + S * 0.04, S * 0.94, cloud_c, cloud_sh)

    elif icon_key == 'fog':
        _draw_cloud_shape(d, cx, cy - S * 0.08, S * 0.86, cloud_c, cloud_sh)
        bar_w = max(4, int(round(S * 0.055)))
        for idx, (lx, rx, yy) in enumerate((
            (0.18, 0.82, 0.67),
            (0.24, 0.76, 0.79),
            (0.30, 0.70, 0.90),
        )):
            _draw_capsule(d, (S * lx, S * yy), (S * rx, S * yy), bar_w,
                          (168, 188, 214, 215 - idx * 35))

    elif icon_key in ('drizzle', 'rain', 'heavy_rain'):
        _draw_cloud_shape(d, cx, cy - S * 0.11, S * 0.86,
                          storm_c if icon_key == 'heavy_rain' else cloud_c,
                          cloud_sh)
        if icon_key == 'drizzle':
            drops = [(0.36, 0.66, 0.10), (0.56, 0.68, 0.10)]
        elif icon_key == 'rain':
            drops = [(0.31, 0.64, 0.14), (0.49, 0.68, 0.16), (0.67, 0.64, 0.14)]
        else:
            drops = [(0.26, 0.62, 0.18), (0.42, 0.66, 0.20),
                     (0.58, 0.62, 0.18), (0.74, 0.66, 0.18)]
        dw = max(4, int(round(S * 0.058)))
        for fx, fy, ln in drops:
            p0 = (S * fx, S * fy)
            p1 = (S * (fx - ln * 0.36), S * (fy + ln))
            _draw_capsule(d, p0, p1, dw, rain_c)

    elif icon_key == 'snow':
        _draw_cloud_shape(d, cx, cy - S * 0.12, S * 0.86, cloud_c, cloud_sh)
        for fx, fy, fr in (
            (0.31, 0.68, 0.048), (0.50, 0.72, 0.052), (0.69, 0.68, 0.048),
            (0.40, 0.84, 0.040), (0.60, 0.84, 0.040),
        ):
            r = S * fr
            d.ellipse((S * fx - r, S * fy - r, S * fx + r, S * fy + r),
                      fill=snow_c)

    else:  # thunder
        _draw_cloud_shape(d, cx, cy - S * 0.13, S * 0.88, storm_c,
                          (102, 118, 146, 230))
        # Sharp golden lightning bolt
        bolt = [
            (S * 0.52, S * 0.49),
            (S * 0.39, S * 0.71),
            (S * 0.50, S * 0.71),
            (S * 0.44, S * 0.92),
            (S * 0.65, S * 0.65),
            (S * 0.53, S * 0.65),
            (S * 0.61, S * 0.49),
        ]
        d.polygon(bolt, fill=bolt_c)
        dw = max(3, int(round(S * 0.045)))
        _draw_capsule(d, (S * 0.28, S * 0.66), (S * 0.23, S * 0.80), dw, rain_c)
        _draw_capsule(d, (S * 0.74, S * 0.66), (S * 0.69, S * 0.80), dw, rain_c)

    out = im.resize((size, size), Image.BILINEAR)
    _cache_put(_icon_cache, key, out)
    return out


def _draw_temp_range_bar(d, x0, y_mid, bar_w, bar_h, p0, p1, track_rgb,
                         low_rgb, high_rgb):
    r = max(2, bar_h // 2)
    y0 = y_mid - bar_h * 0.5
    y1 = y_mid + bar_h * 0.5
    d.rounded_rectangle((x0, y0, x0 + bar_w, y1), radius=r,
                        fill=rgba(track_rgb, 1.0))
    fx0 = x0 + max(0.0, min(1.0, p0)) * bar_w
    fx1 = x0 + max(0.0, min(1.0, p1)) * bar_w
    if fx1 - fx0 < bar_h:
        mid = (fx0 + fx1) * 0.5
        fx0 = max(x0, mid - bar_h * 0.5)
        fx1 = min(x0 + bar_w, fx0 + bar_h)
    # Render smooth multi-step thermal gradient capsule
    steps = max(4, min(16, int((fx1 - fx0) / 8) + 2))
    seg_w = (fx1 - fx0) / float(steps)
    for i in range(steps):
        t = (p0 + (p1 - p0) * ((i + 0.5) / float(steps)))
        col = blend_rgb(low_rgb, high_rgb, t)
        sx0 = fx0 + i * seg_w
        sx1 = sx0 + seg_w + 1.5
        if i == 0:
            d.rounded_rectangle((sx0, y0, min(fx1, sx1 + r), y1), radius=r,
                                fill=rgba(col, 1.0))
        elif i == steps - 1:
            d.rounded_rectangle((max(fx0, sx0 - r), y0, fx1, y1), radius=r,
                                fill=rgba(col, 1.0))
        else:
            d.rectangle((sx0, y0, sx1, y1), fill=rgba(col, 1.0))


def _draw_weather_card_bg(d, x0, y0, x1, y1, style, card_rgb, border_rgb, rad):
    if style == 'minimal':
        return
    cr = min(rad, int(min(x1 - x0, y1 - y0) // 4))
    alpha = 0.96 if style == 'card' else 0.78
    d.rounded_rectangle((x0, y0, x1, y1), radius=cr,
                        fill=rgba(card_rgb, alpha),
                        outline=rgba(border_rgb, 0.95), width=2)
    if cr < (x1 - x0) // 2:
        d.line([(x0 + cr, y0 + 1), (x1 - cr, y0 + 1)],
               fill=rgba(blend_rgb(border_rgb, (255, 255, 255), 0.25), 0.45),
               width=1)


def _draw_current_panel(layer, d, rect, wx, style, lang, unit, color, accent,
                        muted_rgb, card_rgb, border_rgb, rad):
    x0, y0, x1, y1 = rect
    pw, ph = x1 - x0, y1 - y0
    _draw_weather_card_bg(d, x0, y0, x1, y1, style, card_rgb, border_rgb, rad)

    pad_x = max(24, int(round(pw * 0.055)))
    pad_y = max(20, int(round(ph * 0.065)))
    cur = wx.get('current') or {}
    daily = wx.get('daily') or []
    city = wx.get('city') or '上海'
    cond_txt, icon_key = WAPI.weather_meta(
        cur.get('code', 0), cur.get('is_day', 1), lang=lang)

    # Top row: city + live/demo pill
    top_y = y0 + pad_y
    f_city = load_font('cjk' if lang == 'zh' else 'bold',
                       max(26, int(round(min(pw * 0.052, ph * 0.085)))))
    f_tag = load_font('cjk' if lang == 'zh' else 'mono',
                      max(18, int(round(min(pw * 0.028, ph * 0.044)))))
    # Small accent pin dot before city
    dot_r = max(5, int(round(min(pw, ph) * 0.011)))
    d.ellipse((x0 + pad_x, top_y + dot_r * 1.4,
               x0 + pad_x + dot_r * 2, top_y + dot_r * 3.4),
              fill=rgba(accent, 1.0))
    d.text((x0 + pad_x + dot_r * 3.5, top_y + dot_r * 2.4), city,
           font=f_city, fill=rgba(color, 1.0), anchor='lm')

    if wx.get('demo'):
        tag_txt = '离线预览' if lang == 'zh' else 'PREVIEW'
    else:
        ft = wx.get('fetched_at')
        if ft:
            tm = datetime.datetime.fromtimestamp(ft).strftime('%H:%M')
            tag_txt = ('更新 ' + tm) if lang == 'zh' else ('UPD ' + tm)
        else:
            tag_txt = '实时' if lang == 'zh' else 'LIVE'
    d.text((x1 - pad_x, top_y + dot_r * 2.4), tag_txt,
           font=f_tag, fill=rgba(muted_rgb, 0.9), anchor='rm')

    # Center Hero: Weather Icon + Giant Temp + Condition
    mid_top = top_y + max(52, int(round(ph * 0.13)))
    stat_h = max(78, int(round(ph * 0.21)))
    mid_bot = y1 - pad_y - stat_h
    mid_h = max(120, mid_bot - mid_top)
    mid_cy = mid_top + mid_h * 0.48

    icon_sz = max(72, int(round(min(pw * 0.25, mid_h * 0.72))))
    icon_im = _weather_icon(icon_key, icon_sz)
    icon_x = int(round(x0 + pad_x + pw * 0.02))
    icon_y = int(round(mid_cy - icon_sz * 0.52))
    layer.paste(icon_im, (icon_x, icon_y), icon_im)

    temp_str = _fmt_temp(cur.get('temp', 0), unit)
    temp_sz = max(56, int(round(min(pw * 0.20, mid_h * 0.56))))
    f_temp = load_font('bold', temp_sz)
    text_x = icon_x + icon_sz + max(20, int(round(pw * 0.045)))
    d.text((text_x, mid_cy - mid_h * 0.14), temp_str,
           font=f_temp, fill=rgba(color, 1.0), anchor='lm')

    f_cond = load_font('cjk' if lang == 'zh' else 'bold',
                       max(24, int(round(min(pw * 0.048, mid_h * 0.16)))))
    hi_lo = ''
    if daily:
        d0 = daily[0]
        if lang == 'zh':
            hi_lo = '  ·  %s ~ %s' % (_fmt_temp(d0['tmin'], unit),
                                      _fmt_temp(d0['tmax'], unit))
        else:
            hi_lo = '  ·  L:%s  H:%s' % (_fmt_temp(d0['tmin'], unit),
                                         _fmt_temp(d0['tmax'], unit))
    d.text((text_x + 4, mid_cy + mid_h * 0.26), cond_txt + hi_lo,
           font=f_cond, fill=rgba(accent, 0.96), anchor='lm')

    # Bottom 3 Telemetry Stat Tiles
    stat_y0 = y1 - pad_y - stat_h
    d.line([(x0 + pad_x, stat_y0), (x1 - pad_x, stat_y0)],
           fill=rgba(border_rgb, 0.75), width=1)

    precip0 = daily[0].get('precip', 0) if daily else 0
    if lang == 'zh':
        stats = [
            ('体感温度', _fmt_temp(cur.get('apparent', cur.get('temp', 0)), unit)),
            ('相对湿度', '%d%%' % int(cur.get('humidity', 0))),
            ('风速 / 降水', '%.0fkm/h · %d%%' % (float(cur.get('wind', 0)), precip0)),
        ]
    else:
        stats = [
            ('FEELS LIKE', _fmt_temp(cur.get('apparent', cur.get('temp', 0)), unit)),
            ('HUMIDITY', '%d%%' % int(cur.get('humidity', 0))),
            ('WIND / RAIN', '%.0fkm/h · %d%%' % (float(cur.get('wind', 0)), precip0)),
        ]

    col_w = (pw - pad_x * 2) / 3.0
    f_slbl = load_font('cjk' if lang == 'zh' else 'bold',
                       max(16, int(round(min(col_w * 0.11, stat_h * 0.24)))))
    f_sval = load_font('mono_bold',
                       max(20, int(round(min(col_w * 0.145, stat_h * 0.34)))))
    for i, (lbl, val) in enumerate(stats):
        scx = x0 + pad_x + (i + 0.5) * col_w
        if i > 0:
            sx = x0 + pad_x + i * col_w
            d.line([(sx, stat_y0 + 16), (sx, y1 - pad_y - 6)],
                   fill=rgba(border_rgb, 0.5), width=1)
        d.text((scx, stat_y0 + stat_h * 0.34), lbl, font=f_slbl,
               fill=rgba(muted_rgb, 0.95), anchor='mm')
        d.text((scx, stat_y0 + stat_h * 0.72), val, font=f_sval,
               fill=rgba(color, 0.96), anchor='mm')


def _draw_forecast_panel(layer, d, rect, wx, style, lang, unit, color, accent,
                         muted_rgb, card_rgb, border_rgb, low_rgb, high_rgb,
                         rad):
    x0, y0, x1, y1 = rect
    pw, ph = x1 - x0, y1 - y0
    _draw_weather_card_bg(d, x0, y0, x1, y1, style, card_rgb, border_rgb, rad)

    pad_x = max(24, int(round(pw * 0.045)))
    pad_y = max(20, int(round(ph * 0.04)))
    daily = (wx.get('daily') or [])[:7]
    if not daily:
        return

    # Header
    hdr_h = max(44, int(round(ph * 0.085)))
    hdr_cy = y0 + pad_y + hdr_h * 0.42
    f_hdr = load_font('cjk' if lang == 'zh' else 'bold',
                      max(20, int(round(min(pw * 0.036, hdr_h * 0.50)))))
    f_unit = load_font('mono_bold',
                       max(16, int(round(min(pw * 0.026, hdr_h * 0.40)))))
    hdr_title = '未来 7 天预报' if lang == 'zh' else '7-DAY FORECAST'
    d.text((x0 + pad_x, hdr_cy), hdr_title, font=f_hdr,
           fill=rgba(muted_rgb, 1.0), anchor='lm')
    d.text((x1 - pad_x, hdr_cy), '°' + unit, font=f_unit,
           fill=rgba(muted_rgb, 0.8), anchor='rm')

    list_y0 = y0 + pad_y + hdr_h
    d.line([(x0 + pad_x, list_y0), (x1 - pad_x, list_y0)],
           fill=rgba(border_rgb, 0.8), width=1)

    # Week global thermal min/max for proportional range bars
    w_min = min(item['tmin'] for item in daily)
    w_max = max(item['tmax'] for item in daily)
    w_span = max(1.0, w_max - w_min)

    rows_h = max(100, (y1 - pad_y) - list_y0)
    row_h = rows_h / float(len(daily))
    inner_w = pw - pad_x * 2

    f_day = load_font('cjk' if lang == 'zh' else 'bold',
                      max(20, int(round(min(row_h * 0.34, inner_w * 0.042)))))
    f_dt = load_font('mono',
                     max(15, int(round(min(row_h * 0.22, inner_w * 0.026)))))
    f_tmp = load_font('mono_bold',
                      max(20, int(round(min(row_h * 0.34, inner_w * 0.038)))))
    f_pr = load_font('mono_bold',
                     max(14, int(round(min(row_h * 0.22, inner_w * 0.025)))))

    icon_sz = max(32, int(round(min(row_h * 0.62, inner_w * 0.075))))
    track_rgb = blend_rgb(card_rgb, border_rgb, 0.72)
    bar_h = max(8, int(round(row_h * 0.13)))

    # Column anchors (fractions of inner_w)
    col_day = x0 + pad_x
    col_date = x0 + pad_x + inner_w * 0.145
    col_icon = x0 + pad_x + inner_w * 0.315
    col_prec = x0 + pad_x + inner_w * 0.425
    col_tmin = x0 + pad_x + inner_w * 0.565
    bar_x0 = x0 + pad_x + inner_w * 0.60
    bar_w = max(60, inner_w * 0.275)
    col_tmax = x1 - pad_x

    for i, item in enumerate(daily):
        ry0 = list_y0 + i * row_h
        cy = ry0 + row_h * 0.5
        if i > 0:
            d.line([(x0 + pad_x, ry0), (x1 - pad_x, ry0)],
                   fill=rgba(border_rgb, 0.42), width=1)

        # Parse date for weekday label
        try:
            dt = datetime.datetime.strptime(item['date'], '%Y-%m-%d').date()
            if i == 0:
                day_lbl = '今天' if lang == 'zh' else 'TODAY'
            else:
                day_lbl = WEEK_CN[dt.weekday()] if lang == 'zh' else WEEK_EN[dt.weekday()]
            dt_lbl = '%02d/%02d' % (dt.month, dt.day)
        except Exception:
            day_lbl = 'D+%d' % i
            dt_lbl = item.get('date', '')[-5:]

        # Highlight today row very subtly
        if i == 0 and style != 'minimal':
            d.rounded_rectangle(
                (x0 + pad_x - 10, ry0 + 6, x1 - pad_x + 10, ry0 + row_h - 6),
                radius=12, fill=rgba(accent, 0.08))

        d.text((col_day, cy), day_lbl, font=f_day,
               fill=rgba(accent if i == 0 else color, 1.0), anchor='lm')
        d.text((col_date, cy), dt_lbl, font=f_dt,
               fill=rgba(muted_rgb, 0.85), anchor='lm')

        _, icon_key = WAPI.weather_meta(item.get('code', 0), 1, lang=lang)
        ic = _weather_icon(icon_key, icon_sz)
        layer.paste(ic, (int(round(col_icon - icon_sz * 0.5)),
                         int(round(cy - icon_sz * 0.5))), ic)

        prec = int(item.get('precip', 0))
        if prec >= 15:
            d.text((col_prec, cy), '%d%%' % prec, font=f_pr,
                   fill=(96, 192, 255, 240), anchor='lm')

        d.text((col_tmin, cy), _fmt_temp(item['tmin'], unit), font=f_tmp,
               fill=rgba(muted_rgb, 0.95), anchor='rm')

        p0 = (item['tmin'] - w_min) / w_span
        p1 = (item['tmax'] - w_min) / w_span
        _draw_temp_range_bar(d, bar_x0, cy, bar_w, bar_h, p0, p1,
                             track_rgb, low_rgb, high_rgb)

        d.text((col_tmax, cy), _fmt_temp(item['tmax'], unit), font=f_tmp,
               fill=rgba(color, 1.0), anchor='rm')


def _draw_weather_element(img, el, ctx):
    now = ctx.get('now') or datetime.datetime.now()
    w = max(320, int(round(el.get('w', 940))))
    h = max(240, int(round(el.get('h', 1520))))
    mode = el.get('mode', 'full')
    style = el.get('style', 'card')
    lang = el.get('lang', 'zh')
    unit = el.get('unit', 'C')
    color = hex_to_rgb(el.get('color'), (237, 244, 255))
    accent = hex_to_rgb(el.get('accent'), (255, 176, 74))
    muted_rgb = hex_to_rgb(el.get('muted_color'), (124, 143, 168))
    card_rgb = hex_to_rgb(el.get('card_color'), (14, 21, 34))
    border_rgb = hex_to_rgb(el.get('border_color'), (32, 45, 66))
    low_rgb = hex_to_rgb(el.get('bar_low_color'), (78, 168, 255))
    high_rgb = hex_to_rgb(el.get('bar_high_color'), (255, 176, 74))
    rad = max(0, int(round(el.get('radius', 30) or 0)))
    opacity = float(el.get('opacity', 1.0))

    align = el.get('align', 'center')
    if align == 'left':
        x0 = el['x']
    elif align == 'right':
        x0 = el['x'] - w
    else:
        x0 = el['x'] - w * 0.5
    y0 = el['y']

    wx = ctx.get('weather_override') or WAPI.get_weather(
        el, now=now, blocking=bool(ctx.get('weather_blocking', False)))

    # Cache by rendered weather snapshot + visual params (zero per-second redraw)
    cur = wx.get('current') or {}
    daily = wx.get('daily') or []
    wx_sig = (
        wx.get('city'), wx.get('fetched_at'), wx.get('demo'),
        cur.get('temp'), cur.get('code'), cur.get('is_day'),
        cur.get('humidity'), cur.get('wind'),
        tuple((d.get('date'), d.get('code'), d.get('tmin'), d.get('tmax'),
               d.get('precip')) for d in daily[:7]),
    )
    cache_key = (
        wx_sig, w, h, mode, style, lang, unit, color, accent, muted_rgb,
        card_rgb, border_rgb, low_rgb, high_rgb, rad
    )
    if cache_key in _weather_cache:
        _weather_cache.move_to_end(cache_key)
        layer = _weather_cache[cache_key]
    else:
        layer = Image.new('RGBA', (w, h), (0, 0, 0, 0))
        d = ImageDraw.Draw(layer)
        if mode == 'current':
            _draw_current_panel(layer, d, (1, 1, w - 2, h - 2), wx, style,
                                lang, unit, color, accent, muted_rgb,
                                card_rgb, border_rgb, rad)
        elif mode == 'forecast':
            _draw_forecast_panel(layer, d, (1, 1, w - 2, h - 2), wx, style,
                                 lang, unit, color, accent, muted_rgb,
                                 card_rgb, border_rgb, low_rgb, high_rgb, rad)
        else:  # 'full'
            gap = max(20, int(round(min(w, h) * 0.032)))
            if w >= h * 1.15:
                # Landscape 2-column split
                left_w = int(round((w - gap) * 0.41))
                _draw_current_panel(
                    layer, d, (1, 1, left_w, h - 2), wx, style, lang, unit,
                    color, accent, muted_rgb, card_rgb, border_rgb, rad)
                _draw_forecast_panel(
                    layer, d, (left_w + gap, 1, w - 2, h - 2), wx, style,
                    lang, unit, color, accent, muted_rgb, card_rgb,
                    border_rgb, low_rgb, high_rgb, rad)
            else:
                # Portrait top current + bottom 7-day forecast
                top_h = int(round((h - gap) * 0.355))
                _draw_current_panel(
                    layer, d, (1, 1, w - 2, top_h), wx, style, lang, unit,
                    color, accent, muted_rgb, card_rgb, border_rgb, rad)
                _draw_forecast_panel(
                    layer, d, (1, top_h + gap, w - 2, h - 2), wx, style,
                    lang, unit, color, accent, muted_rgb, card_rgb,
                    border_rgb, low_rgb, high_rgb, rad)
        _cache_put(_weather_cache, cache_key, layer)

    _composite_layer(img, layer, (x0, y0), glow=0.0, opacity=opacity)


# ---------------------------------------------------------------------------
# Omarchy AI Agent Subscription & Balance Dashboard Widget (cached)
# ---------------------------------------------------------------------------

def _quota_bar_color(used_pct, brand_c, ok_rgb, warn_rgb, alert_rgb):
    if used_pct >= 0.80:
        return alert_rgb
    if used_pct >= 0.50:
        return warn_rgb
    return brand_c if brand_c else ok_rgb


def _draw_sub_card(d, rect, sub, style, lang, show_mode, now, color,
                   muted_rgb, card_rgb, border_rgb, ok_rgb, warn_rgb,
                   alert_rgb, rad):
    x0, y0, x1, y1 = rect
    pw, ph = x1 - x0, y1 - y0
    brand = AAPI.brand_rgb(sub.get('id'))
    if style != 'minimal':
        cr = min(rad, int(min(pw, ph) // 4))
        d.rounded_rectangle((x0, y0, x1, y1), radius=cr,
                            fill=rgba(card_rgb, 0.96),
                            outline=rgba(border_rgb, 0.95), width=2)
        # Subtle brand top accent strip
        strip_w = min(140, max(56, int(pw * 0.16)))
        d.rounded_rectangle((x0 + 24, y0, x0 + 24 + strip_w, y0 + 5),
                            radius=2, fill=rgba(brand, 0.95))

    pad_x = max(24, int(round(pw * 0.04)))
    pad_y = max(18, int(round(ph * 0.08)))
    limits = sub.get('limits') or []
    nlim = max(1, len(limits))

    # Card header row: brand dot + Name + Tier / Stale pill + Today tokens
    hdr_h = max(44, min(68, int(round(ph * (0.22 if nlim <= 2 else 0.17)))))
    hdr_cy = y0 + pad_y + hdr_h * 0.42
    dot_r = max(7, int(round(hdr_h * 0.16)))
    d.ellipse((x0 + pad_x, hdr_cy - dot_r,
               x0 + pad_x + dot_r * 2, hdr_cy + dot_r),
              fill=rgba(brand, 1.0))

    f_name = load_font('bold', max(24, int(round(hdr_h * 0.58))))
    f_badge = load_font('cjk' if lang == 'zh' else 'mono_bold',
                        max(16, int(round(hdr_h * 0.34))))
    name_txt = sub.get('name') or sub.get('id') or 'Agent'
    nx = x0 + pad_x + dot_r * 2 + 14
    d.text((nx, hdr_cy), name_txt, font=f_name, fill=rgba(color, 1.0), anchor='lm')

    # Tier / Status pill next to name
    name_w = f_name.getlength(name_txt)
    pill_x = nx + name_w + 16
    badges = []
    if sub.get('tier'):
        badges.append((sub['tier'], muted_rgb, blend_rgb(card_rgb, border_rgb, 0.6)))
    if sub.get('stale'):
        st_lbl = '已暂停' if lang == 'zh' else 'PAUSED'
        badges.append((st_lbl, warn_rgb, blend_rgb(card_rgb, warn_rgb, 0.16)))
    for btxt, bfg, bbg in badges:
        bw = int(f_badge.getlength(btxt)) + 22
        bh = max(26, int(round(hdr_h * 0.54)))
        if pill_x + bw < x1 - pad_x - 120:
            d.rounded_rectangle((pill_x, hdr_cy - bh * 0.5,
                                 pill_x + bw, hdr_cy + bh * 0.5),
                                radius=bh // 2, fill=rgba(bbg, 0.95))
            d.text((pill_x + bw * 0.5, hdr_cy), btxt, font=f_badge,
                   fill=rgba(bfg, 1.0), anchor='mm')
            pill_x += bw + 10

    # Right side of header: today's tokens / prompts if > 0
    tt = int(sub.get('today_tokens') or 0)
    tp = int(sub.get('today_prompts') or 0)
    if tt > 0 or tp > 0:
        right_str = '%s tok · %d%s' % (
            AAPI.format_tokens(tt), tp, '次' if lang == 'zh' else 'p')
        d.text((x1 - pad_x, hdr_cy), right_str, font=f_badge,
               fill=rgba(muted_rgb, 0.95), anchor='rm')

    # Limit rows
    rows_y0 = y0 + pad_y + hdr_h + 6
    rows_h = max(40, (y1 - pad_y) - rows_y0)
    row_h = rows_h / float(nlim)
    track_rgb = blend_rgb(card_rgb, border_rgb, 0.85)
    bar_h = max(10, min(18, int(round(row_h * 0.17))))

    f_lbl = load_font('cjk' if lang == 'zh' else 'sans',
                      max(18, min(32, int(round(row_h * 0.28)))))
    f_pct = load_font('mono_bold',
                      max(20, min(36, int(round(row_h * 0.32)))))
    f_rst = load_font('cjk' if lang == 'zh' else 'mono',
                      max(15, min(26, int(round(row_h * 0.23)))))

    for i, lim in enumerate(limits):
        ry0 = rows_y0 + i * row_h
        used = max(0.0, min(1.0, float(lim.get('percent', 0.0))))
        disp = (1.0 - used) if show_mode == 'remaining' else used
        pct_int = int(round(disp * 100))
        bar_col = _quota_bar_color(used, brand, ok_rgb, warn_rgb, alert_rgb)

        lbl_y = ry0 + row_h * 0.34
        bar_y0 = ry0 + row_h * 0.64
        bar_y1 = bar_y0 + bar_h

        lbl = AAPI._short_limit_label(lim, lang=lang)
        rst = AAPI.format_reset(lim.get('resets_at'), now=now, lang=lang)
        d.text((x0 + pad_x, lbl_y), lbl, font=f_lbl,
               fill=rgba(color, 0.94), anchor='lm')

        pct_num = '%d%%' % pct_int
        d.text((x1 - pad_x, lbl_y), pct_num, font=f_pct,
               fill=rgba(bar_col, 1.0), anchor='rm')
        pct_num_w = f_pct.getlength(pct_num)

        if show_mode == 'remaining':
            mode_tag = '剩' if lang == 'zh' else 'left'
        else:
            mode_tag = '已用' if lang == 'zh' else 'used'
        tag_x = x1 - pad_x - pct_num_w - 8
        d.text((tag_x, lbl_y), mode_tag, font=f_rst,
               fill=rgba(bar_col, 0.85), anchor='rm')
        tag_w = f_rst.getlength(mode_tag)

        if rst:
            d.text((tag_x - tag_w - 18, lbl_y), rst, font=f_rst,
                   fill=rgba(muted_rgb, 0.9), anchor='rm')

        # Crisp rounded progress bar
        bw = pw - pad_x * 2
        br = max(3, bar_h // 2)
        d.rounded_rectangle((x0 + pad_x, bar_y0, x0 + pad_x + bw, bar_y1),
                            radius=br, fill=rgba(track_rgb, 1.0))
        fill_w = int(round(bw * disp))
        if fill_w > 0:
            fill_w = max(bar_h, min(bw, fill_w))
            d.rounded_rectangle((x0 + pad_x, bar_y0, x0 + pad_x + fill_w, bar_y1),
                                radius=br, fill=rgba(bar_col, 1.0))


def _draw_balance_card(d, rect, bal, style, lang, color, muted_rgb, card_rgb,
                       border_rgb, rad):
    x0, y0, x1, y1 = rect
    pw, ph = x1 - x0, y1 - y0
    brand = AAPI.brand_rgb(bal.get('id'))
    if style != 'minimal':
        cr = min(rad, int(min(pw, ph) // 3))
        d.rounded_rectangle((x0, y0, x1, y1), radius=cr,
                            fill=rgba(card_rgb, 0.96),
                            outline=rgba(border_rgb, 0.95), width=2)
    pad_x = max(20, int(round(pw * 0.06)))
    pad_y = max(14, int(round(ph * 0.14)))

    f_name = load_font('bold', max(20, min(34, int(round(ph * 0.20)))))
    f_sub = load_font('mono', max(14, min(24, int(round(ph * 0.13)))))
    f_val = load_font('mono_bold', max(28, min(56, int(round(ph * 0.34)))))

    dot_r = max(5, int(round(ph * 0.05)))
    top_cy = y0 + pad_y + dot_r * 2
    d.ellipse((x0 + pad_x, top_cy - dot_r,
               x0 + pad_x + dot_r * 2, top_cy + dot_r),
              fill=rgba(brand, 1.0))
    d.text((x0 + pad_x + dot_r * 2 + 10, top_cy), bal.get('name', ''),
           font=f_name, fill=rgba(color, 0.96), anchor='lm')
    d.text((x1 - pad_x, top_cy), bal.get('currency', ''),
           font=f_sub, fill=rgba(muted_rgb, 0.9), anchor='rm')

    val_str = AAPI.format_currency(bal.get('remaining', 0.0), bal.get('currency', 'USD'))
    val_cy = y0 + ph * 0.62
    d.text((x0 + pad_x, val_cy), val_str, font=f_val,
           fill=rgba(brand, 1.0), anchor='lm')

    funded = float(bal.get('funded') or 0.0)
    if funded > 0:
        frac = max(0.0, min(1.0, float(bal.get('remaining', 0.0)) / funded))
        bar_y = y1 - pad_y - 8
        bw = pw - pad_x * 2
        track_rgb = blend_rgb(card_rgb, border_rgb, 0.85)
        d.rounded_rectangle((x0 + pad_x, bar_y, x0 + pad_x + bw, bar_y + 7),
                            radius=3, fill=rgba(track_rgb, 1.0))
        fw = max(7, int(round(bw * frac)))
        d.rounded_rectangle((x0 + pad_x, bar_y, x0 + pad_x + fw, bar_y + 7),
                            radius=3, fill=rgba(brand, 1.0))
    else:
        sub_lbl = '预付余额' if lang == 'zh' else 'PREPAID'
        d.text((x1 - pad_x, val_cy + 4), sub_lbl, font=load_font('cjk' if lang == 'zh' else 'mono', max(14, int(round(ph * 0.13)))),
               fill=rgba(muted_rgb, 0.85), anchor='rm')


def _draw_agents_element(img, el, ctx):
    now = ctx.get('now') or datetime.datetime.now()
    w = max(360, int(round(el.get('w', 950))))
    h = max(320, int(round(el.get('h', 1760))))
    style = el.get('style', 'card')
    show_mode = el.get('show_mode', 'used')
    lang = el.get('lang', 'zh')
    show_balances = bool(el.get('show_balances', True))
    show_stale = bool(el.get('show_stale', True))
    show_tokens = bool(el.get('show_tokens', True))
    color = hex_to_rgb(el.get('color'), (237, 243, 255))
    accent = hex_to_rgb(el.get('accent'), (79, 156, 249))
    muted_rgb = hex_to_rgb(el.get('muted_color'), (124, 143, 168))
    card_rgb = hex_to_rgb(el.get('card_color'), (14, 20, 32))
    border_rgb = hex_to_rgb(el.get('border_color'), (31, 44, 66))
    ok_rgb = hex_to_rgb(el.get('ok_color'), (79, 209, 165))
    warn_rgb = hex_to_rgb(el.get('warn_color'), (255, 176, 74))
    alert_rgb = hex_to_rgb(el.get('alert_color'), (255, 92, 108))
    rad = max(0, int(round(el.get('radius', 28) or 0)))
    opacity = float(el.get('opacity', 1.0))

    align = el.get('align', 'center')
    if align == 'left':
        x0 = el['x']
    elif align == 'right':
        x0 = el['x'] - w
    else:
        x0 = el['x'] - w * 0.5
    y0 = el['y']

    snap = ctx.get('agents_override') or AAPI.get_agents_data(now=now)
    # Cache per minute (for reset countdowns) + snapshot timestamp
    minute_bucket = (now.year, now.month, now.day, now.hour, now.minute)
    cache_key = (
        snap.get('synced_at'), snap.get('demo'), minute_bucket,
        len(snap.get('subscriptions') or []), len(snap.get('balances') or []),
        w, h, style, show_mode, lang, show_balances, show_stale, show_tokens,
        color, accent, muted_rgb, card_rgb, border_rgb, ok_rgb, warn_rgb,
        alert_rgb, rad,
    )
    if cache_key in _agents_cache:
        _agents_cache.move_to_end(cache_key)
        layer = _agents_cache[cache_key]
    else:
        layer = _render_agents_layer(
            snap, now, w, h, style, show_mode, lang, show_balances,
            show_stale, show_tokens, color, accent, muted_rgb, card_rgb,
            border_rgb, ok_rgb, warn_rgb, alert_rgb, rad)
        _cache_put(_agents_cache, cache_key, layer)

    _composite_layer(img, layer, (x0, y0), glow=0.0, opacity=opacity)


def _render_agents_layer(snap, now, w, h, style, show_mode, lang,
                         show_balances, show_stale, show_tokens, color,
                         accent, muted_rgb, card_rgb, border_rgb, ok_rgb,
                         warn_rgb, alert_rgb, rad):
    layer = Image.new('RGBA', (w, h), (0, 0, 0, 0))
    d = ImageDraw.Draw(layer)

    subs = list(snap.get('subscriptions') or [])
    if not show_stale:
        subs = [s for s in subs if not s.get('stale')]
    bals = list(snap.get('balances') or []) if show_balances else []

    # Top title bar
    hdr_h = max(62, min(92, int(round(h * 0.072))))
    hdr_cy = hdr_h * 0.45
    f_title = load_font('cjk' if lang == 'zh' else 'bold',
                        max(30, min(48, int(round(hdr_h * 0.56)))))
    f_meta = load_font('cjk' if lang == 'zh' else 'mono',
                       max(20, min(30, int(round(hdr_h * 0.34)))))
    title_txt = 'AI 订阅额度' if lang == 'zh' else 'OMARCHY AGENTS'
    d.text((8, hdr_cy), title_txt, font=f_title, fill=rgba(color, 1.0), anchor='lm')

    # Right summary pill: today tokens + synced time
    meta_parts = []
    if show_tokens:
        tt = int(snap.get('today_tokens') or 0)
        tp = int(snap.get('today_prompts') or 0)
        if tt > 0 or tp > 0:
            meta_parts.append(('今日 %s · %d次' % (AAPI.format_tokens(tt), tp))
                              if lang == 'zh'
                              else ('TODAY %s · %dp' % (AAPI.format_tokens(tt), tp)))
    if snap.get('demo'):
        meta_parts.append('预览数据' if lang == 'zh' else 'PREVIEW')
    elif snap.get('synced_at'):
        tm = datetime.datetime.fromtimestamp(snap['synced_at']).strftime('%H:%M')
        meta_parts.append(('同步 ' + tm) if lang == 'zh' else ('SYNC ' + tm))
    if meta_parts:
        d.text((w - 8, hdr_cy), '   ·   '.join(meta_parts), font=f_meta,
               fill=rgba(muted_rgb, 0.95), anchor='rm')

    body_y0 = hdr_h + 10
    body_h = max(120, h - body_y0)
    gap = max(18, int(round(min(w, h) * 0.024)))

    if not subs and not bals:
        f_emp = load_font('cjk' if lang == 'zh' else 'sans', 32)
        msg = '暂无已登录的 Agent 订阅额度' if lang == 'zh' else 'No active agent quotas'
        d.text((w * 0.5, body_y0 + body_h * 0.45), msg, font=f_emp,
               fill=rgba(muted_rgb, 0.9), anchor='mm')
        return layer

    is_landscape = w >= h * 1.25

    if not is_landscape:
        # Portrait vertical layout: subscription cards weighted by limit count + balances row at bottom
        bal_h = 0
        if bals:
            bal_h = max(140, min(200, int(round(body_h * 0.13))))
        subs_h = body_h - (bal_h + gap if bals else 0)
        if subs:
            weights = [max(1, len(s.get('limits') or [])) + 0.75 for s in subs]
            tot_w = sum(weights)
            avail = max(80, subs_h - gap * (len(subs) - 1))
            cy = body_y0
            for s, wt in zip(subs, weights):
                ch = int(round(avail * (wt / tot_w)))
                _draw_sub_card(d, (1, cy, w - 2, cy + ch), s, style, lang,
                               show_mode, now, color, muted_rgb, card_rgb,
                               border_rgb, ok_rgb, warn_rgb, alert_rgb, rad)
                cy += ch + gap
        if bals:
            by0 = body_y0 + body_h - bal_h
            ncols = len(bals)
            cw = (w - gap * (ncols - 1)) / float(ncols)
            for i, b in enumerate(bals):
                bx0 = int(round(i * (cw + gap)))
                bx1 = int(round(bx0 + cw))
                _draw_balance_card(d, (bx0 + 1, by0, bx1 - 1, h - 2), b,
                                   style, lang, color, muted_rgb, card_rgb,
                                   border_rgb, rad)
    else:
        # Landscape 2-column dashboard: balance weight cleanly across left & right columns
        left_w = int(round((w - gap) * 0.54))
        right_x0 = left_w + gap
        right_w = w - right_x0

        left_subs = []
        right_subs = []
        lw_sum = 0.0
        rw_sum = 1.6 if bals else 0.0
        for s in subs:
            wt = max(1, len(s.get('limits') or [])) + 0.8
            if lw_sum <= rw_sum or not left_subs:
                left_subs.append((s, wt))
                lw_sum += wt
            else:
                right_subs.append((s, wt))
                rw_sum += wt

        # Draw left column
        if left_subs:
            tot = sum(wt for _, wt in left_subs)
            avail = max(80, body_h - gap * (len(left_subs) - 1))
            cy = body_y0
            for s, wt in left_subs:
                ch = int(round(avail * (wt / tot)))
                _draw_sub_card(d, (1, cy, left_w - 1, cy + ch), s, style,
                               lang, show_mode, now, color, muted_rgb,
                               card_rgb, border_rgb, ok_rgb, warn_rgb,
                               alert_rgb, rad)
                cy += ch + gap

        # Draw right column (remaining subs + prepaid balance grid)
        bal_h = 0
        if bals:
            bal_h = max(155, min(230, int(round(body_h * (0.34 if right_subs else 0.45)))))
        r_subs_h = body_h - (bal_h + gap if bals else 0)
        if right_subs:
            tot = sum(wt for _, wt in right_subs)
            avail = max(80, r_subs_h - gap * (len(right_subs) - 1))
            cy = body_y0
            for s, wt in right_subs:
                ch = int(round(avail * (wt / tot)))
                _draw_sub_card(d, (right_x0, cy, w - 2, cy + ch), s, style,
                               lang, show_mode, now, color, muted_rgb,
                               card_rgb, border_rgb, ok_rgb, warn_rgb,
                               alert_rgb, rad)
                cy += ch + gap
        if bals:
            by0 = body_y0 + body_h - bal_h
            ncols = len(bals)
            cw = (right_w - gap * (ncols - 1)) / float(ncols)
            for i, b in enumerate(bals):
                bx0 = int(round(right_x0 + i * (cw + gap)))
                bx1 = int(round(bx0 + cw))
                _draw_balance_card(d, (bx0, by0, bx1 - 1, h - 2), b, style,
                                   lang, color, muted_rgb, card_rgb,
                                   border_rgb, rad)

    return layer


# ---------------------------------------------------------------------------
# Music player widget (ncm-cli + mpv) with shared touch hitboxes
# ---------------------------------------------------------------------------

def _truncate_text(font, text, max_w):
    if not text:
        return ''
    try:
        if font.getlength(text) <= max_w:
            return text
    except Exception:
        bb = font.getbbox(text)
        if (bb[2] - bb[0]) <= max_w:
            return text
    ell = '…'
    lo, hi = 0, len(text)
    while lo < hi:
        mid = (lo + hi + 1) // 2
        cand = text[:mid].rstrip() + ell
        try:
            w = font.getlength(cand)
        except Exception:
            bb = font.getbbox(cand)
            w = bb[2] - bb[0]
        if w <= max_w:
            lo = mid
        else:
            hi = mid - 1
    return (text[:lo].rstrip() + ell) if lo > 0 else ell


def _fit_cjk_font(text, max_w, sizes):
    for sz in sizes:
        f = load_font('cjk', sz)
        try:
            tw = f.getlength(text)
        except Exception:
            bb = f.getbbox(text)
            tw = bb[2] - bb[0]
        if tw <= max_w:
            return f, text
    f = load_font('cjk', sizes[-1])
    return f, _truncate_text(f, text, max_w)


def _music_geom(el):
    """Single source of truth for Music widget layout & touch hitboxes."""
    w = max(360, int(round(el.get('w', 950))))
    h = max(320, int(round(el.get('h', 1765))))
    align = el.get('align', 'center')
    if align == 'left':
        x0 = float(el['x'])
    elif align == 'right':
        x0 = float(el['x'] - w)
    else:
        x0 = float(el['x'] - w * 0.5)
    y0 = float(el['y'])

    style = el.get('style', 'vinyl')
    show_queue = bool(el.get('show_queue', True))
    show_volume = bool(el.get('show_volume', True))
    is_landscape = w >= h * 1.25

    hdr_h = max(56, min(80, int(round(h * 0.068))))
    body_y0 = hdr_h + 12
    body_h = max(200, h - body_y0)
    gap = max(20, int(round(min(w, h) * 0.028)))

    g = {
        'x0': x0, 'y0': y0, 'w': w, 'h': h,
        'is_landscape': is_landscape,
        'style': style,
        'show_queue': show_queue,
        'show_volume': show_volume,
        'hdr_h': hdr_h,
        'body_y0': body_y0,
        'body_h': body_h,
        'gap': gap,
    }

    if is_landscape:
        left_w = int(round((w - gap) * 0.39))
        right_x0 = left_w + gap
        right_w = w - right_x0
        g['left_box'] = (1, body_y0, left_w - 1, h - 2)
        g['right_box'] = (right_x0, body_y0, w - 2, h - 2)

        # Left column: vinyl / artwork + optional compact Up Next list
        q_area_h = int(round(body_h * 0.25)) if show_queue else 0
        art_h = body_h - q_area_h
        g['art_cx'] = left_w * 0.5
        g['art_cy'] = body_y0 + art_h * 0.50
        g['art_r'] = int(round(min(left_w * 0.37, art_h * 0.41)))
        if show_queue:
            g['queue_box'] = (1, body_y0 + art_h, left_w - 1, h - 2)

        # Right column: title/artist + progress scrubber + transport + volume
        pad_x = max(44, int(round(right_w * 0.06)))
        rx0 = right_x0 + pad_x
        rx1 = w - 2 - pad_x
        rcx = (rx0 + rx1) * 0.5
        rw = rx1 - rx0

        g['title_x'] = rx0
        g['title_max_w'] = rw
        g['title_align'] = 'lm'
        g['title_y'] = body_y0 + int(round(body_h * 0.145))
        g['artist_y'] = body_y0 + int(round(body_h * 0.255))

        g['prog_x0'] = rx0
        g['prog_x1'] = rx1
        g['prog_cy'] = body_y0 + int(round(body_h * 0.415))
        g['prog_h'] = max(10, int(round(body_h * 0.017)))

        btn_cy = body_y0 + int(round(body_h * (0.64 if show_volume else 0.72)))
        big_r = max(54, min(82, int(round(body_h * 0.098))))
        sm_r = max(42, min(62, int(round(big_r * 0.76))))
        btn_dx = max(big_r + sm_r + 54, min(250, int(round(rw * 0.23))))
        g['btn_cy'] = btn_cy
        g['btn_big_r'] = big_r
        g['btn_sm_r'] = sm_r
        g['btn_toggle'] = (rcx, btn_cy)
        g['btn_prev'] = (rcx - btn_dx, btn_cy)
        g['btn_next'] = (rcx + btn_dx, btn_cy)

        if show_volume:
            vol_cy = body_y0 + int(round(body_h * 0.875))
            vb_w = max(84, min(110, int(round(rw * 0.105))))
            vb_h = max(60, min(78, int(round(body_h * 0.092))))
            g['vol_cy'] = vol_cy
            g['vol_down'] = (rx0, vol_cy - vb_h * 0.5, rx0 + vb_w, vol_cy + vb_h * 0.5)
            g['vol_up'] = (rx1 - vb_w, vol_cy - vb_h * 0.5, rx1, vol_cy + vb_h * 0.5)
            g['vol_bar_x0'] = rx0 + vb_w + 30
            g['vol_bar_x1'] = rx1 - vb_w - 118
    else:
        # Portrait vertical layout: main player card + optional Up Next card below
        q_h = int(round(body_h * 0.235)) if show_queue else 0
        main_h = body_h - (q_h + gap if show_queue else 0)
        g['main_box'] = (1, body_y0, w - 2, body_y0 + main_h)
        if show_queue:
            g['queue_box'] = (1, body_y0 + main_h + gap, w - 2, h - 2)

        pad_x = max(44, int(round(w * 0.068)))
        px0 = pad_x
        px1 = w - pad_x
        cx = w * 0.5
        pw = px1 - px0

        if style == 'minimal':
            g['art_cx'] = cx
            g['art_cy'] = body_y0 + int(round(main_h * 0.12))
            g['art_r'] = int(round(min(w * 0.12, main_h * 0.08)))
            t_frac = 0.285
            a_frac = 0.365
            p_frac = 0.50
            b_frac = 0.70 if show_volume else 0.76
            v_frac = 0.895
        else:
            art_frac = 0.245
            g['art_cx'] = cx
            g['art_cy'] = body_y0 + int(round(main_h * art_frac))
            g['art_r'] = int(round(min(w * 0.26, main_h * 0.185)))
            t_frac = 0.495
            a_frac = 0.560
            p_frac = 0.655
            b_frac = 0.790 if show_volume else 0.835
            v_frac = 0.922

        g['title_x'] = cx
        g['title_max_w'] = pw
        g['title_align'] = 'mm'
        g['title_y'] = body_y0 + int(round(main_h * t_frac))
        g['artist_y'] = body_y0 + int(round(main_h * a_frac))

        g['prog_x0'] = px0
        g['prog_x1'] = px1
        g['prog_cy'] = body_y0 + int(round(main_h * p_frac))
        g['prog_h'] = max(10, int(round(main_h * 0.010)))

        btn_cy = body_y0 + int(round(main_h * b_frac))
        big_r = max(56, min(80, int(round(w * 0.082))))
        sm_r = max(44, min(60, int(round(big_r * 0.76))))
        btn_dx = max(big_r + sm_r + 56, min(250, int(round(pw * 0.285))))
        g['btn_cy'] = btn_cy
        g['btn_big_r'] = big_r
        g['btn_sm_r'] = sm_r
        g['btn_toggle'] = (cx, btn_cy)
        g['btn_prev'] = (cx - btn_dx, btn_cy)
        g['btn_next'] = (cx + btn_dx, btn_cy)

        if show_volume:
            vol_cy = body_y0 + int(round(main_h * v_frac))
            vb_w = max(84, min(108, int(round(pw * 0.12))))
            vb_h = max(62, min(78, int(round(main_h * 0.058))))
            g['vol_cy'] = vol_cy
            g['vol_down'] = (px0, vol_cy - vb_h * 0.5, px0 + vb_w, vol_cy + vb_h * 0.5)
            g['vol_up'] = (px1 - vb_w, vol_cy - vb_h * 0.5, px1, vol_cy + vb_h * 0.5)
            g['vol_bar_x0'] = px0 + vb_w + 26
            g['vol_bar_x1'] = px1 - vb_w - 110

    return g


def music_hit_zones(el, orientation=None):
    """Return logical-canvas touch hitboxes for a music widget.

    Keys: 'prev', 'toggle', 'next', 'seek', 'seek_track', and (if volume
    enabled) 'vol_down', 'vol_up'. Each rect is [x0, y0, x1, y1].
    """
    g = _music_geom(el)
    ox, oy = g['x0'], g['y0']
    pad = 16
    big_r = g['btn_big_r'] + pad
    sm_r = g['btn_sm_r'] + pad

    def _circle_box(center, r):
        return [ox + center[0] - r, oy + center[1] - r,
                ox + center[0] + r, oy + center[1] + r]

    zones = {
        'toggle': _circle_box(g['btn_toggle'], big_r),
        'prev': _circle_box(g['btn_prev'], sm_r),
        'next': _circle_box(g['btn_next'], sm_r),
        'seek': [
            ox + g['prog_x0'] - 16,
            oy + g['prog_cy'] - 44,
            ox + g['prog_x1'] + 16,
            oy + g['prog_cy'] + 44,
        ],
        'seek_track': [ox + g['prog_x0'], ox + g['prog_x1']],
    }
    if g['show_volume']:
        vd = g['vol_down']
        vu = g['vol_up']
        vp = 14
        zones['vol_down'] = [ox + vd[0] - vp, oy + vd[1] - vp,
                             ox + vd[2] + vp, oy + vd[3] + vp]
        zones['vol_up'] = [ox + vu[0] - vp, oy + vu[1] - vp,
                           ox + vu[2] + vp, oy + vu[3] + vp]
    return zones


def _get_vinyl_sprite(radius, accent_rgb, playing):
    """Render and cache a crisp 2x anti-aliased vinyl turntable disc."""
    r = max(48, int(round(radius)))
    key = (r, accent_rgb, bool(playing))
    if key in _vinyl_cache:
        _vinyl_cache.move_to_end(key)
        return _vinyl_cache[key]

    pad = max(24, int(round(r * 0.16)))
    dim = (r + pad) * 2
    ss = 2
    sdim = dim * ss
    sr = r * ss
    scx = sdim * 0.5
    scy = sdim * 0.5

    img = Image.new('RGBA', (sdim, sdim), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)

    # Soft ambient halo when playing
    if playing:
        halo = Image.new('RGBA', (sdim, sdim), (0, 0, 0, 0))
        hd = ImageDraw.Draw(halo)
        hr = sr * 1.04
        hd.ellipse((scx - hr, scy - hr, scx + hr, scy + hr),
                   fill=rgba(accent_rgb, 0.24))
        halo = halo.filter(ImageFilter.GaussianBlur(radius=max(6, sr * 0.08)))
        img = Image.alpha_composite(img, halo)
        d = ImageDraw.Draw(img)

    # Outer metallic rim + deep vinyl platter
    d.ellipse((scx - sr, scy - sr, scx + sr, scy + sr),
              fill=(13, 16, 23, 255),
              outline=rgba(accent_rgb if playing else (48, 60, 82),
                           0.72 if playing else 0.65),
              width=max(3, int(round(sr * 0.016))))

    inner_r = sr * 0.945
    d.ellipse((scx - inner_r, scy - inner_r, scx + inner_r, scy + inner_r),
              fill=(10, 12, 18, 255))

    # Concentric micro-grooves
    n_grooves = 15
    for i in range(n_grooves):
        frac = 0.42 + (i / float(n_grooves - 1)) * 0.49
        gr = sr * frac
        shade = 34 if (i % 3 == 0) else 22
        d.ellipse((scx - gr, scy - gr, scx + gr, scy + gr),
                  outline=(shade, shade + 6, shade + 14, 165),
                  width=max(1, int(round(sr * 0.0045))))

    # Subtle opposing vinyl specular light arcs
    for start_deg, end_deg in ((210, 248), (30, 68)):
        for frac, alpha in ((0.84, 0.14), (0.72, 0.11), (0.58, 0.09)):
            ar = sr * frac
            d.arc((scx - ar, scy - ar, scx + ar, scy + ar),
                  start=start_deg, end=end_deg,
                  fill=(235, 242, 255, int(255 * alpha)),
                  width=max(3, int(round(sr * 0.032))))

    # Center crimson/accent record label
    lbl_r = sr * 0.34
    lbl_rgb = accent_rgb if playing else blend_rgb(accent_rgb, (36, 44, 58), 0.55)
    d.ellipse((scx - lbl_r, scy - lbl_r, scx + lbl_r, scy + lbl_r),
              fill=rgba(lbl_rgb, 1.0),
              outline=(255, 255, 255, 65),
              width=max(2, int(round(sr * 0.010))))

    lbl_in = sr * 0.255
    d.ellipse((scx - lbl_in, scy - lbl_in, scx + lbl_in, scy + lbl_in),
              outline=(255, 255, 255, 90),
              width=max(2, int(round(sr * 0.006))))

    # White collar + dark spindle hole
    col_r = sr * 0.105
    d.ellipse((scx - col_r, scy - col_r, scx + col_r, scy + col_r),
              fill=(242, 246, 252, 235))
    hole_r = sr * 0.056
    d.ellipse((scx - hole_r, scy - hole_r, scx + hole_r, scy + hole_r),
              fill=(10, 12, 18, 255))

    # Sleek minimalist tonearm on top-right rim (engaged when playing, parked when paused)
    piv_x = scx + sr * 0.86
    piv_y = scy - sr * 0.82
    piv_r = sr * 0.095
    if playing:
        arm_x = scx + sr * 0.56
        arm_y = scy + sr * 0.22
        head_x = scx + sr * 0.45
        head_y = scy + sr * 0.35
    else:
        arm_x = scx + sr * 0.94
        arm_y = scy + sr * 0.18
        head_x = scx + sr * 0.92
        head_y = scy + sr * 0.34

    arm_w = max(4, int(round(sr * 0.026)))
    d.line([(piv_x, piv_y), (arm_x, arm_y), (head_x, head_y)],
           fill=(195, 206, 224, 225), width=arm_w, joint='curve')
    d.ellipse((piv_x - piv_r, piv_y - piv_r, piv_x + piv_r, piv_y + piv_r),
              fill=(34, 42, 56, 255),
              outline=(170, 184, 206, 210),
              width=max(2, int(round(sr * 0.012))))
    d.ellipse((piv_x - piv_r * 0.36, piv_y - piv_r * 0.36,
               piv_x + piv_r * 0.36, piv_y + piv_r * 0.36),
              fill=rgba(accent_rgb if playing else (110, 124, 148), 1.0))

    # Headshell tip
    hs_r = sr * 0.036
    d.ellipse((head_x - hs_r, head_y - hs_r, head_x + hs_r, head_y + hs_r),
              fill=rgba(accent_rgb if playing else (140, 154, 176), 1.0))

    out = img.resize((dim, dim), Image.LANCZOS)
    _cache_put(_vinyl_cache, key, out)
    return out


def _draw_play_icon(d, cx, cy, sz, fill):
    # Optical right shift for triangle center of mass
    ox = sz * 0.09
    pts = [
        (cx - sz * 0.36 + ox, cy - sz * 0.44),
        (cx + sz * 0.46 + ox, cy),
        (cx - sz * 0.36 + ox, cy + sz * 0.44),
    ]
    d.polygon(pts, fill=fill)


def _draw_pause_icon(d, cx, cy, sz, fill):
    bw = max(5, int(round(sz * 0.24)))
    bh = max(14, int(round(sz * 0.84)))
    gap = max(5, int(round(sz * 0.16)))
    rad = max(2, bw // 2)
    d.rounded_rectangle((cx - gap - bw, cy - bh * 0.5, cx - gap, cy + bh * 0.5),
                        radius=rad, fill=fill)
    d.rounded_rectangle((cx + gap, cy - bh * 0.5, cx + gap + bw, cy + bh * 0.5),
                        radius=rad, fill=fill)


def _draw_skip_icon(d, cx, cy, sz, fill, direction=1):
    # direction: -1 for prev (|<), +1 for next (>|)
    bar_w = max(4, int(round(sz * 0.14)))
    bh = sz * 0.72
    tri_w = sz * 0.48
    rad = max(2, bar_w // 2)
    if direction < 0:
        bx0 = cx - sz * 0.36
        d.rounded_rectangle((bx0, cy - bh * 0.5, bx0 + bar_w, cy + bh * 0.5),
                            radius=rad, fill=fill)
        tx_tip = bx0 + bar_w + 3
        tx_base = tx_tip + tri_w
        d.polygon([(tx_tip, cy), (tx_base, cy - bh * 0.5), (tx_base, cy + bh * 0.5)],
                  fill=fill)
    else:
        bx1 = cx + sz * 0.36
        bx0 = bx1 - bar_w
        d.rounded_rectangle((bx0, cy - bh * 0.5, bx1, cy + bh * 0.5),
                            radius=rad, fill=fill)
        tx_tip = bx0 - 3
        tx_base = tx_tip - tri_w
        d.polygon([(tx_tip, cy), (tx_base, cy - bh * 0.5), (tx_base, cy + bh * 0.5)],
                  fill=fill)


def _draw_plus_minus(d, cx, cy, sz, fill, is_plus=False):
    t = max(4, int(round(sz * 0.16)))
    half = sz * 0.44
    r = max(2, t // 2)
    d.rounded_rectangle((cx - half, cy - t * 0.5, cx + half, cy + t * 0.5),
                        radius=r, fill=fill)
    if is_plus:
        d.rounded_rectangle((cx - t * 0.5, cy - half, cx + t * 0.5, cy + half),
                            radius=r, fill=fill)


def _draw_speaker_icon(d, cx, cy, sz, fill, muted=False):
    # Left rectangle + flared cone
    s = sz * 0.5
    d.polygon([
        (cx - s * 0.85, cy - s * 0.34),
        (cx - s * 0.35, cy - s * 0.34),
        (cx + s * 0.18, cy - s * 0.82),
        (cx + s * 0.18, cy + s * 0.82),
        (cx - s * 0.35, cy + s * 0.34),
        (cx - s * 0.85, cy + s * 0.34),
    ], fill=fill)
    if muted:
        d.line([(cx + s * 0.38, cy - s * 0.34), (cx + s * 0.92, cy + s * 0.34)],
               fill=fill, width=max(2, int(round(sz * 0.10))))
        d.line([(cx + s * 0.92, cy - s * 0.34), (cx + s * 0.38, cy + s * 0.34)],
               fill=fill, width=max(2, int(round(sz * 0.10))))
    else:
        lw = max(2, int(round(sz * 0.09)))
        for k in (0.48, 0.85):
            ar = s * k
            d.arc((cx + s * 0.05 - ar, cy - ar, cx + s * 0.05 + ar, cy + ar),
                  start=-48, end=48, fill=fill, width=lw)


def _draw_music_note(d, cx, cy, sz, fill):
    # Crisp vector beamed eighth notes
    s = sz * 0.5
    rw = s * 0.34
    rh = s * 0.24
    lw = max(4, int(round(sz * 0.095)))
    # Two stems
    x1 = cx - s * 0.34
    x2 = cx + s * 0.42
    y_top1 = cy - s * 0.62
    y_top2 = cy - s * 0.82
    y_bot1 = cy + s * 0.52
    y_bot2 = cy + s * 0.34
    d.line([(x1 + rw * 0.7, y_bot1), (x1 + rw * 0.7, y_top1)], fill=fill, width=lw)
    d.line([(x2 + rw * 0.7, y_bot2), (x2 + rw * 0.7, y_top2)], fill=fill, width=lw)
    # Beam
    d.polygon([
        (x1 + rw * 0.7 - lw * 0.5, y_top1),
        (x2 + rw * 0.7 + lw * 0.5, y_top2),
        (x2 + rw * 0.7 + lw * 0.5, y_top2 + lw * 1.65),
        (x1 + rw * 0.7 - lw * 0.5, y_top1 + lw * 1.65),
    ], fill=fill)
    # Note heads
    d.ellipse((x1 - rw, y_bot1 - rh, x1 + rw, y_bot1 + rh), fill=fill)
    d.ellipse((x2 - rw, y_bot2 - rh, x2 + rw, y_bot2 + rh), fill=fill)


def _draw_soundwave(d, cx, cy, width, height, accent_rgb, muted_rgb, playing):
    bars = 15
    gap = max(6, int(round(width / (bars * 2.4))))
    bw = max(5, int(round((width - gap * (bars - 1)) / float(bars))))
    tot = bars * bw + (bars - 1) * gap
    sx = cx - tot * 0.5
    pattern = (0.28, 0.52, 0.82, 0.46, 0.94, 0.68, 0.38, 1.0,
               0.62, 0.86, 0.48, 0.76, 0.40, 0.56, 0.26)
    for i in range(bars):
        amp = pattern[i % len(pattern)] if playing else 0.20
        bh = max(bw, int(round(height * amp)))
        bx = sx + i * (bw + gap)
        col = rgba(accent_rgb, 0.92 if (i % 2 == 0) else 0.72) if playing else rgba(muted_rgb, 0.40)
        d.rounded_rectangle((bx, cy - bh * 0.5, bx + bw, cy + bh * 0.5),
                            radius=bw // 2, fill=col)


def _draw_music_element(img, el, ctx):
    g = _music_geom(el)
    w, h = g['w'], g['h']
    style = g['style']
    lang = el.get('lang', 'zh')
    color = hex_to_rgb(el.get('color'), (237, 243, 255))
    accent = hex_to_rgb(el.get('accent'), (230, 57, 70))
    muted_rgb = hex_to_rgb(el.get('muted_color'), (126, 144, 170))
    card_rgb = hex_to_rgb(el.get('card_color'), (14, 20, 32))
    border_rgb = hex_to_rgb(el.get('border_color'), (31, 44, 68))
    rad = max(0, int(round(el.get('radius', 30) or 0)))
    opacity = float(el.get('opacity', 1.0))

    st = ctx.get('music_override') or MAPI.get_music_state(
        allow_demo=bool(ctx.get('music_allow_demo', True)))
    status = st.get('status') or 'stopped'
    playing = (status == 'playing')
    track = (st.get('track') or '').strip()
    artist = (st.get('artist') or '').strip()
    if not track:
        track = '未在播放' if lang == 'zh' else 'Not Playing'
    if not artist:
        if status == 'stopped':
            artist = '点击播放键恢复网易云音乐' if lang == 'zh' else 'Tap play to resume'
        else:
            artist = '网易云音乐' if lang == 'zh' else 'NetEase Cloud Music'

    pos = float(st.get('position') or 0.0)
    dur = float(st.get('duration') or 0.0)
    frac = max(0.0, min(1.0, (pos / dur) if dur > 0 else 0.0))
    vol = max(0, min(100, int(st.get('volume') if st.get('volume') is not None else 70)))
    cur_idx = int(st.get('current_index', -1))
    q_len = int(st.get('queue_len', 0))
    up_next = list(st.get('up_next') or [])
    hint = (st.get('hint') or '').strip()

    layer = Image.new('RGBA', (w, h), (0, 0, 0, 0))
    d = ImageDraw.Draw(layer)

    # 1. Top header bar
    hdr_h = g['hdr_h']
    hdr_cy = hdr_h * 0.46
    f_hdr = load_font('cjk' if lang == 'zh' else 'bold',
                      max(28, min(42, int(round(hdr_h * 0.56)))))
    f_meta = load_font('cjk' if lang == 'zh' else 'mono',
                       max(20, min(28, int(round(hdr_h * 0.36)))))

    dot_r = 8
    dot_col = rgba(accent, 1.0) if playing else rgba(muted_rgb, 0.55)
    d.ellipse((10, hdr_cy - dot_r, 10 + dot_r * 2, hdr_cy + dot_r), fill=dot_col)

    if status == 'playing':
        hdr_txt = '正在播放' if lang == 'zh' else 'NOW PLAYING'
    elif status == 'paused':
        hdr_txt = '已暂停' if lang == 'zh' else 'PAUSED'
    else:
        hdr_txt = '音乐控制' if lang == 'zh' else 'MUSIC PLAYER'
    d.text((38, hdr_cy), hdr_txt, font=f_hdr, fill=rgba(color, 1.0), anchor='lm')

    meta_parts = []
    if hint:
        meta_parts.append(hint)
    if q_len > 0 and cur_idx >= 0:
        meta_parts.append('%d / %d' % (cur_idx + 1, q_len))
    if st.get('demo'):
        meta_parts.append('预览数据' if lang == 'zh' else 'PREVIEW')
    else:
        meta_parts.append('NCM · MPV')
    if meta_parts:
        m_col = rgba(accent, 0.96) if hint else rgba(muted_rgb, 0.92)
        d.text((w - 10, hdr_cy), '   ·   '.join(meta_parts), font=f_meta,
               fill=m_col, anchor='rm')

    # 2. Card frames
    def _draw_card(box):
        if style == 'minimal':
            d.rounded_rectangle(box, radius=rad,
                                outline=rgba(border_rgb, 0.55), width=2)
        else:
            d.rounded_rectangle(box, radius=rad,
                                fill=rgba(card_rgb, 0.96),
                                outline=rgba(border_rgb, 0.92), width=2)

    if g['is_landscape']:
        _draw_card(g['left_box'])
        _draw_card(g['right_box'])
    else:
        _draw_card(g['main_box'])
        if g['show_queue'] and 'queue_box' in g:
            _draw_card(g['queue_box'])

    # 3. Artwork / Vinyl / Soundwave
    acx, acy, ar = g['art_cx'], g['art_cy'], g['art_r']
    if style == 'vinyl':
        vinyl = _get_vinyl_sprite(ar, accent, playing)
        vw, vh = vinyl.size
        layer.alpha_composite(vinyl, (int(round(acx - vw * 0.5)),
                                      int(round(acy - vh * 0.5))))
    elif style == 'card':
        tile = (acx - ar, acy - ar, acx + ar, acy + ar)
        tile_bg = blend_rgb(card_rgb, accent, 0.16 if playing else 0.06)
        d.rounded_rectangle(tile, radius=max(18, int(round(ar * 0.18))),
                            fill=rgba(tile_bg, 1.0),
                            outline=rgba(accent if playing else border_rgb, 0.65),
                            width=3)
        _draw_music_note(d, acx, acy - ar * 0.10, ar * 0.85,
                         rgba(accent if playing else muted_rgb, 0.95))
        _draw_soundwave(d, acx, acy + ar * 0.58, ar * 1.15, ar * 0.26,
                        accent, muted_rgb, playing)
    else:
        # minimal style: sleek soundwave emblem
        sw_w = (g['left_box'][2] - g['left_box'][0]) * 0.72 if g['is_landscape'] else g['w'] * 0.62
        sw_h = max(48, min(110, ar * 1.2))
        _draw_soundwave(d, acx, acy, sw_w, sw_h, accent, muted_rgb, playing)

    # 4. Track Title & Artist
    t_sizes = (58, 50, 44, 38) if g['is_landscape'] else (54, 46, 40, 35)
    f_track, track_txt = _fit_cjk_font(track, g['title_max_w'], t_sizes)
    d.text((g['title_x'], g['title_y']), track_txt, font=f_track,
           fill=rgba(color, 1.0), anchor=g['title_align'])

    a_sz = 34 if g['is_landscape'] else 32
    f_artist = load_font('cjk', a_sz)
    artist_txt = _truncate_text(f_artist, artist, g['title_max_w'])
    d.text((g['title_x'], g['artist_y']), artist_txt, font=f_artist,
           fill=rgba(muted_rgb, 0.96), anchor=g['title_align'])

    # 5. Progress scrubber bar + timestamps
    px0, px1 = g['prog_x0'], g['prog_x1']
    pcy, ph = g['prog_cy'], g['prog_h']
    prad = max(4, ph // 2)
    track_col = blend_rgb(card_rgb, border_rgb, 0.9)
    d.rounded_rectangle((px0, pcy - ph * 0.5, px1, pcy + ph * 0.5),
                        radius=prad, fill=rgba(track_col, 1.0))

    fill_x = px0 + (px1 - px0) * frac
    if fill_x > px0 + prad:
        d.rounded_rectangle((px0, pcy - ph * 0.5, fill_x, pcy + ph * 0.5),
                            radius=prad, fill=rgba(accent, 1.0))
    thumb_r = max(11, int(round(ph * 1.05)))
    d.ellipse((fill_x - thumb_r, pcy - thumb_r, fill_x + thumb_r, pcy + thumb_r),
              fill=rgba(color, 1.0), outline=rgba(accent, 1.0), width=4)

    f_time = load_font('mono', 26 if g['is_landscape'] else 25)
    ty = pcy + thumb_r + 22
    d.text((px0, ty), MAPI.format_time(pos), font=f_time,
           fill=rgba(muted_rgb, 0.95), anchor='lm')
    d.text((px1, ty), MAPI.format_time(dur) if dur > 0 else '--:--',
           font=f_time, fill=rgba(muted_rgb, 0.95), anchor='rm')

    # 6. Transport buttons (Prev / Play-Pause / Next)
    btn_fill = blend_rgb(card_rgb, (255, 255, 255), 0.06)
    btn_border = blend_rgb(border_rgb, (255, 255, 255), 0.14)
    sm_r = g['btn_sm_r']
    big_r = g['btn_big_r']

    for key, direction in (('btn_prev', -1), ('btn_next', 1)):
        bx, by = g[key]
        d.ellipse((bx - sm_r, by - sm_r, bx + sm_r, by + sm_r),
                  fill=rgba(btn_fill, 1.0), outline=rgba(btn_border, 0.95), width=2)
        _draw_skip_icon(d, bx, by, sm_r * 0.92, rgba(color, 0.96), direction=direction)

    tcx, tcy = g['btn_toggle']
    # Soft accent outer ring on main Play/Pause button
    d.ellipse((tcx - big_r - 8, tcy - big_r - 8, tcx + big_r + 8, tcy + big_r + 8),
              fill=rgba(accent, 0.18 if playing else 0.10))
    d.ellipse((tcx - big_r, tcy - big_r, tcx + big_r, tcy + big_r),
              fill=rgba(accent, 1.0))
    # Choose crisp high-contrast glyph color against accent luminance
    lum = 0.299 * accent[0] + 0.587 * accent[1] + 0.114 * accent[2]
    glyph_col = (12, 16, 24, 255) if lum > 155 else (250, 252, 255, 255)
    if playing:
        _draw_pause_icon(d, tcx, tcy, big_r * 0.88, glyph_col)
    else:
        _draw_play_icon(d, tcx, tcy, big_r * 0.92, glyph_col)

    # 7. Volume controls
    if g['show_volume']:
        vcy = g['vol_cy']
        vd = g['vol_down']
        vu = g['vol_up']
        vrad = max(14, int(round((vd[3] - vd[1]) * 0.34)))
        d.rounded_rectangle(vd, radius=vrad, fill=rgba(btn_fill, 1.0),
                            outline=rgba(btn_border, 0.92), width=2)
        d.rounded_rectangle(vu, radius=vrad, fill=rgba(btn_fill, 1.0),
                            outline=rgba(btn_border, 0.92), width=2)
        _draw_plus_minus(d, (vd[0] + vd[2]) * 0.5, vcy, 30, rgba(color, 0.95), is_plus=False)
        _draw_plus_minus(d, (vu[0] + vu[2]) * 0.5, vcy, 30, rgba(color, 0.95), is_plus=True)

        # Speaker icon + volume bar + percentage
        spk_x = g['vol_bar_x0'] + 10
        _draw_speaker_icon(d, spk_x, vcy, 32, rgba(muted_rgb, 0.95), muted=(vol == 0))
        bx0 = spk_x + 34
        bx1 = g['vol_bar_x1']
        vh = 10
        if bx1 > bx0 + 20:
            d.rounded_rectangle((bx0, vcy - vh * 0.5, bx1, vcy + vh * 0.5),
                                radius=vh // 2, fill=rgba(track_col, 1.0))
            vfx = bx0 + (bx1 - bx0) * (vol / 100.0)
            if vfx > bx0 + 4:
                d.rounded_rectangle((bx0, vcy - vh * 0.5, vfx, vcy + vh * 0.5),
                                    radius=vh // 2, fill=rgba(color, 0.86))
        f_vol = load_font('mono_bold', 28)
        d.text((vu[0] - 22, vcy), '%d%%' % vol, font=f_vol,
               fill=rgba(color, 0.92), anchor='rm')

    # 8. Up Next queue list
    if g['show_queue'] and 'queue_box' in g:
        qb = g['queue_box']
        qx0, qy0, qx1, qy1 = qb
        q_pad = 36 if not g['is_landscape'] else 30
        qh = qy1 - qy0
        qw = qx1 - qx0

        if g['is_landscape']:
            # Subtle divider inside left column
            d.line([(qx0 + q_pad, qy0 + 4), (qx1 - q_pad, qy0 + 4)],
                   fill=rgba(border_rgb, 0.85), width=2)
            f_qlbl = load_font('cjk' if lang == 'zh' else 'bold', 22)
            lbl = '即将播放' if lang == 'zh' else 'UP NEXT'
            d.text((qx0 + q_pad, qy0 + 28), lbl, font=f_qlbl,
                   fill=rgba(muted_rgb, 0.9), anchor='lm')
            max_items = 2
            list_y0 = qy0 + 54
            row_h = max(36, (qy1 - list_y0 - 12) / float(max_items))
            f_qt = load_font('cjk', 25)
            f_qi = load_font('mono', 21)
        else:
            f_qlbl = load_font('cjk' if lang == 'zh' else 'bold', 26)
            lbl = '即将播放' if lang == 'zh' else 'UP NEXT'
            d.text((qx0 + q_pad, qy0 + 40), lbl, font=f_qlbl,
                   fill=rgba(muted_rgb, 0.92), anchor='lm')
            if q_len > 0:
                f_qcnt = load_font('mono', 23)
                d.text((qx1 - q_pad, qy0 + 40), '%d TRACKS' % q_len,
                       font=f_qcnt, fill=rgba(muted_rgb, 0.72), anchor='rm')
            d.line([(qx0 + q_pad, qy0 + 70), (qx1 - q_pad, qy0 + 70)],
                   fill=rgba(border_rgb, 0.65), width=2)
            max_items = 3
            list_y0 = qy0 + 82
            row_h = max(44, (qy1 - list_y0 - 18) / float(max_items))
            f_qt = load_font('cjk', 30)
            f_qi = load_font('mono', 24)

        if not up_next:
            f_emp = load_font('cjk' if lang == 'zh' else 'sans', 25)
            msg = '播放队列暂无更多曲目' if lang == 'zh' else 'Queue is empty'
            d.text(((qx0 + qx1) * 0.5, (list_y0 + qy1) * 0.5), msg,
                   font=f_emp, fill=rgba(muted_rgb, 0.7), anchor='mm')
        else:
            for idx, item in enumerate(up_next[:max_items]):
                ry = list_y0 + (idx + 0.5) * row_h
                nt = item.get('track') or ''
                na = item.get('artist') or ''
                d.text((qx0 + q_pad, ry), '%02d' % (idx + 1), font=f_qi,
                       fill=rgba(accent if idx == 0 else muted_rgb, 0.85),
                       anchor='lm')
                tx = qx0 + q_pad + 44
                if g['is_landscape']:
                    full_s = ('%s - %s' % (nt, na)) if na else nt
                    d.text((tx, ry),
                           _truncate_text(f_qt, full_s, qw - q_pad * 2 - 48),
                           font=f_qt, fill=rgba(color, 0.90 if idx == 0 else 0.74),
                           anchor='lm')
                else:
                    art_w = min(220, int(round(qw * 0.28))) if na else 0
                    trk_w = qw - q_pad * 2 - 52 - (art_w + 18 if art_w else 0)
                    d.text((tx, ry), _truncate_text(f_qt, nt, trk_w),
                           font=f_qt, fill=rgba(color, 0.92 if idx == 0 else 0.78),
                           anchor='lm')
                    if na:
                        f_qa = load_font('cjk', 25)
                        d.text((qx1 - q_pad, ry), _truncate_text(f_qa, na, art_w),
                               font=f_qa, fill=rgba(muted_rgb, 0.82), anchor='rm')

    _composite_layer(img, layer, (g['x0'], g['y0']), glow=0.0, opacity=opacity)


_NO_LINE_START = set('。，！？；：、）》」』.,!?;:)]}')


def _wrap_cjk_text(font, text, max_w, max_lines=3):
    """Wrap mixed Chinese/English text into up to max_lines fitting max_w,
    avoiding orphan leading punctuation."""
    s = str(text or '').replace('\r', '').replace('\n', ' ').strip()
    if not s:
        return []
    lines = []
    cur = ''
    idx = 0
    n = len(s)
    while idx < n:
        ch = s[idx]
        cand = cur + ch
        try:
            tw = font.getlength(cand)
        except Exception:
            bb = font.getbbox(cand)
            tw = bb[2] - bb[0]
        if tw <= max_w or not cur:
            cur = cand
            idx += 1
        elif ch in _NO_LINE_START and len(cur) >= 2:
            # Keep punctuation attached to end of previous line instead of orphan line
            cur += ch
            lines.append(cur.rstrip())
            cur = ''
            idx += 1
            if len(lines) >= max_lines - 1:
                break
        else:
            lines.append(cur.rstrip())
            cur = ch.lstrip()
            idx += 1
            if len(lines) >= max_lines - 1:
                break
    rest = (cur + s[idx:]).lstrip()
    if rest and len(lines) < max_lines:
        lines.append(_truncate_text(font, rest, max_w))
    elif rest and lines:
        lines[-1] = _truncate_text(font, lines[-1] + rest, max_w)
    return lines[:max_lines]


def _strip_emoji(text):
    """Remove non-BMP emoji characters that wqy-microhei renders as tofu boxes."""
    return ''.join(ch for ch in str(text or '') if ord(ch) < 0x1F000).strip()


def _get_nebula_panel(w, h, state, c1, c2, c3, rad=44, pad=36):
    """Build and cache a sci-fi cosmic nebula panel background (RGBA)
    with baked outer cosmic glow halo so every frame stays super fast."""
    key = (w, h, state, c1, c2, c3, rad, pad)
    if key in _nebula_cache:
        _nebula_cache.move_to_end(key)
        return _nebula_cache[key]

    import random
    rng = random.Random(hash((state, w, h)) & 0xFFFFFFFF)

    # Render smooth nebula clouds at 1/4 scale then upsample for high speed & velvet softness
    sw = max(64, w // 4)
    sh = max(64, h // 4)
    is_land = w > h

    base = Image.new('RGBA', (sw, sh), (4, 7, 16, 250))
    clouds = Image.new('RGBA', (sw, sh), (0, 0, 0, 0))
    cd = ImageDraw.Draw(clouds)

    # Core orbital glow behind the nebula sphere
    core_x = int(sw * (0.20 if is_land else 0.50))
    core_y = int(sh * (0.52 if is_land else 0.34))

    blobs = [
        (core_x, core_y, sw * 0.24, sh * 0.44, c1, 140),
        (core_x + sw * 0.14, core_y - sh * 0.16, sw * 0.22, sh * 0.34, c2, 115),
        (core_x - sw * 0.08, core_y + sh * 0.18, sw * 0.18, sh * 0.30, c3, 105),
        (sw * 0.62, sh * 0.26, sw * 0.32, sh * 0.38, c2, 68),
        (sw * 0.78, sh * 0.78, sw * 0.28, sh * 0.34, c1, 58),
        (sw * 0.45, sh * 0.85, sw * 0.26, sh * 0.30, c3, 52),
    ]
    for bx, by, rx, ry, col, alpha in blobs:
        cd.ellipse(
            (bx - rx, by - ry, bx + rx, by + ry),
            fill=(col[0], col[1], col[2], alpha),
        )

    # Soft sweeping cosmic filament arcs
    for i in range(3):
        fx0 = rng.randint(0, sw // 3)
        fy0 = rng.randint(sh // 5, sh - sh // 5)
        fx1 = rng.randint(sw // 2, sw)
        fy1 = rng.randint(sh // 6, sh - sh // 6)
        col = (c1, c2, c3)[i % 3]
        cd.line([(fx0, fy0), (core_x, core_y), (fx1, fy1)],
                fill=(col[0], col[1], col[2], 78), width=max(4, sh // 9))

    clouds = clouds.filter(ImageFilter.GaussianBlur(radius=max(10, min(sw, sh) // 6)))
    comp = Image.alpha_composite(base, clouds)

    # Upsample to full panel size
    panel = comp.resize((w, h), Image.BILINEAR)

    # Rounded mask so nebula stays strictly inside card corners
    mask = Image.new('L', (w, h), 0)
    md = ImageDraw.Draw(mask)
    md.rounded_rectangle((0, 0, w - 1, h - 1), radius=rad, fill=255)
    out = Image.new('RGBA', (w, h), (0, 0, 0, 0))
    out.paste(panel, (0, 0), mask)

    d = ImageDraw.Draw(out)

    # Subtle cosmic starfield dust & 4-point sparkles
    n_stars = 95 if is_land else 110
    for _ in range(n_stars):
        sx = rng.randint(rad // 2, w - rad // 2)
        sy = rng.randint(rad // 2, h - rad // 2)
        # Keep stars slightly denser near the nebula core
        r_pick = rng.random()
        if r_pick > 0.94:
            # 4-point sparkle star
            arm = rng.randint(5, 9)
            sc = blend_rgb((245, 248, 255), c1 if rng.random() < 0.5 else c2, 0.35)
            sa = rng.randint(155, 235)
            d.line([(sx - arm, sy), (sx + arm, sy)], fill=rgba(sc, sa / 255.0), width=1)
            d.line([(sx, sy - arm), (sx, sy + arm)], fill=rgba(sc, sa / 255.0), width=1)
            d.ellipse((sx - 2, sy - 2, sx + 2, sy + 2), fill=(255, 255, 255, 240))
        else:
            sr = 1 if r_pick < 0.72 else 2
            sa = rng.randint(60, 195)
            sc = blend_rgb((235, 242, 255), c2, rng.random() * 0.45)
            d.ellipse((sx - sr, sy - sr, sx + sr, sy + sr),
                      fill=(sc[0], sc[1], sc[2], sa))

    # Crisp futuristic inner border + subtle top sheen
    d.rounded_rectangle(
        (1, 1, w - 2, h - 2), radius=rad,
        outline=rgba(c1, 0.72), width=3,
    )
    d.rounded_rectangle(
        (8, 8, w - 9, h - 9), radius=max(8, rad - 7),
        outline=rgba(c2, 0.22), width=1,
    )

    # Corner sci-fi HUD targeting brackets tucked neatly inside rounded corners
    bl = 28
    bt = 3
    bo = 30
    bcol = rgba(blend_rgb(c1, (255, 255, 255), 0.35), 0.85)
    # Top-left
    d.line([(bo, bo + bl), (bo, bo), (bo + bl, bo)], fill=bcol, width=bt)
    # Top-right
    d.line([(w - bo - bl, bo), (w - bo, bo), (w - bo, bo + bl)], fill=bcol, width=bt)
    # Bottom-left
    d.line([(bo, h - bo - bl), (bo, h - bo), (bo + bl, h - bo)], fill=bcol, width=bt)
    # Bottom-right
    d.line([(w - bo - bl, h - bo), (w - bo, h - bo), (w - bo, h - bo - bl)], fill=bcol, width=bt)

    # Bake outer cosmic glow halo directly into cached sprite for fast per-frame blitting
    full_w = w + pad * 2
    full_h = h + pad * 2
    gw = max(32, full_w // 4)
    gh = max(32, full_h // 4)
    gs = Image.new('RGBA', (gw, gh), (0, 0, 0, 0))
    gd = ImageDraw.Draw(gs)
    gd.rounded_rectangle(
        ((pad - 6) // 4, (pad - 6) // 4, (pad + w + 6) // 4, (pad + h + 6) // 4),
        radius=max(4, (rad + 6) // 4), outline=rgba(c1, 0.50), width=4,
    )
    gs = gs.filter(ImageFilter.GaussianBlur(radius=4))
    baked = gs.resize((full_w, full_h), Image.BILINEAR)
    baked.alpha_composite(out, (pad, pad))

    _cache_put(_nebula_cache, key, baked)
    return baked


def _draw_nebula_orb(d, layer, cx, cy, r, c1, c2, c3, state, phase_t):
    """Draw a glowing sci-fi orbital nebula energy core with soundwaves."""
    # Soft radial halo behind orb
    halo_r = int(r * 1.48)
    halo = Image.new('RGBA', (halo_r * 2, halo_r * 2), (0, 0, 0, 0))
    hd = ImageDraw.Draw(halo)
    hd.ellipse((halo_r - r * 1.10, halo_r - r * 1.10,
                halo_r + r * 1.10, halo_r + r * 1.10),
               fill=rgba(c1, 0.32))
    hd.ellipse((halo_r - r * 0.78, halo_r - r * 0.78,
                halo_r + r * 0.78, halo_r + r * 0.78),
               fill=rgba(c2, 0.38))
    halo = halo.filter(ImageFilter.GaussianBlur(radius=max(10, int(r * 0.24))))
    layer.alpha_composite(halo, (int(cx - halo_r), int(cy - halo_r)))

    # Outer concentric orbital arcs (slight phase shift for living feel)
    ang = (phase_t * 36.0) % 360.0
    arc_specs = (
        (r * 1.24, ang, ang + 115, c1, 3, 0.78),
        (r * 1.24, ang + 180, ang + 275, c2, 2, 0.55),
        (r * 1.08, -ang * 1.4, -ang * 1.4 + 140, c3, 2, 0.70),
        (r * 1.08, -ang * 1.4 + 195, -ang * 1.4 + 315, c1, 2, 0.45),
    )
    for ar, a0, a1, col, lw, al in arc_specs:
        d.arc((cx - ar, cy - ar, cx + ar, cy + ar),
              start=a0, end=a1, fill=rgba(col, al), width=lw)

    # Orbiting luminous nodes on outer ring
    for off_deg, col, nr in ((ang + 115, c1, 6), (ang + 275, c2, 5), (-ang * 1.4 + 140, c3, 4)):
        rad_a = math.radians(off_deg)
        nx = cx + math.cos(rad_a) * r * 1.24
        ny = cy + math.sin(rad_a) * r * 1.24
        d.ellipse((nx - nr - 3, ny - nr - 3, nx + nr + 3, ny + nr + 3),
                  fill=rgba(col, 0.32))
        d.ellipse((nx - nr, ny - nr, nx + nr, ny + nr),
                  fill=(245, 250, 255, 245))

    # Deep glass inner orb body
    d.ellipse((cx - r * 0.90, cy - r * 0.90, cx + r * 0.90, cy + r * 0.90),
              fill=(8, 13, 28, 222),
              outline=rgba(c1, 0.88), width=3)

    # Inner nebula vortex rings
    d.ellipse((cx - r * 0.72, cy - r * 0.72, cx + r * 0.72, cy + r * 0.72),
              outline=rgba(c2, 0.42), width=2)
    d.ellipse((cx - r * 0.56, cy - r * 0.56, cx + r * 0.56, cy + r * 0.56),
              fill=rgba(blend_rgb(c1, c2, 0.45), 0.22),
              outline=rgba(c3, 0.32), width=1)

    # Central sci-fi equalizer waveform bars
    n_bars = 7
    gap = max(6, int(r * 0.085))
    bw = max(6, int(r * 0.078))
    tot_w = n_bars * bw + (n_bars - 1) * gap
    sx = cx - tot_w * 0.5
    if state == 'speaking':
        base_pat = (0.34, 0.66, 0.92, 1.0, 0.84, 0.58, 0.36)
    elif state == 'listening':
        base_pat = (0.28, 0.48, 0.72, 0.86, 0.68, 0.44, 0.26)
    elif state == 'tool':
        base_pat = (0.30, 0.55, 0.42, 0.78, 0.46, 0.60, 0.32)
    else:
        base_pat = (0.22, 0.32, 0.40, 0.48, 0.38, 0.30, 0.22)

    for i in range(n_bars):
        wave = 0.84 + 0.16 * math.sin(phase_t * 3.1 + i * 0.95)
        bh = max(bw * 1.4, r * 0.86 * base_pat[i] * wave)
        bx = sx + i * (bw + gap)
        t = i / float(max(1, n_bars - 1))
        col = blend_rgb(c1, c2, t)
        bright_col = blend_rgb(col, (255, 255, 255), 0.40)
        d.rounded_rectangle(
            (bx, cy - bh * 0.5, bx + bw, cy + bh * 0.5),
            radius=bw // 2, fill=rgba(bright_col, 0.96),
        )


def _draw_voice_hud(img, vstate):
    """Draw a large futuristic Gemini Live nebula voice overlay."""
    if not isinstance(vstate, dict) or not vstate.get('active'):
        return
    W, H = img.size
    is_land = W > H
    st = str(vstate.get('state') or 'listening')
    palettes = {
        'listening': ((29, 233, 182), (0, 180, 216), (58, 134, 255), '正在聆听'),
        'speaking': ((92, 141, 255), (155, 93, 229), (0, 212, 255), '正在回复'),
        'tool': ((255, 176, 74), (255, 107, 107), (56, 189, 248), '执行指令'),
        'connecting': ((59, 130, 246), (34, 211, 238), (99, 102, 241), '连接星云'),
        'error': ((255, 92, 108), (255, 143, 163), (127, 29, 29), '语音提示'),
    }
    c1, c2, c3, title = palettes.get(
        st, ((92, 141, 255), (155, 93, 229), (0, 212, 255), '语音助手')
    )

    user_t = _strip_emoji(vstate.get('user_text') or '')
    asst_t = _strip_emoji(vstate.get('assistant_text') or '')
    err_t = _strip_emoji(vstate.get('error') or '')

    if st == 'error' and err_t:
        primary = err_t
        secondary = '按音量键关闭'
    elif st in ('speaking', 'tool', 'connecting') and asst_t:
        primary = asst_t
        secondary = ('你：' + user_t) if user_t else '按音量键结束对话 · 随时可打断'
    elif user_t:
        primary = user_t
        secondary = '松口自动回复 · 按音量键结束'
    else:
        primary = '我在听，请说…' if st == 'listening' else title
        secondary = '音乐 · 闹钟 · 天气 · 联网搜索 · 豆包 Agent · 长期记忆'

    # Gently dim the background screen so the nebula window feels immersive
    scrim = Image.new('RGBA', (W, H), (2, 4, 10, 198))
    img.paste(scrim, (0, 0), scrim)

    # Large, commanding floating nebula stage panel
    bar_w = min(W - 100, 1780 if is_land else 960)
    bar_h = 560 if is_land else 940
    rad = 46
    pad = 36

    panel_bg = _get_nebula_panel(bar_w, bar_h, st, c1, c2, c3, rad=rad, pad=pad)
    layer = panel_bg.copy()

    d = ImageDraw.Draw(layer)
    phase_t = float(vstate.get('ts') or 0.0)

    # Header row inside card
    hdr_y = pad + 56
    f_sub = load_font('cjk', 22)
    d.ellipse((pad + 54, hdr_y - 6, pad + 66, hdr_y + 6), fill=rgba(c1, 1.0))
    d.text((pad + 82, hdr_y), 'GEMINI LIVE  ·  小豆', font=f_sub,
           fill=(206, 222, 248, 225), anchor='lm')

    # Glowing right-side status badge
    f_badge = load_font('cjk', 24)
    bw = int(round(f_badge.getlength(title))) + 52
    bx1 = pad + bar_w - 52
    bx0 = bx1 - bw
    by0 = hdr_y - 22
    by1 = hdr_y + 22
    d.rounded_rectangle((bx0, by0, bx1, by1), radius=22,
                        fill=rgba(c1, 0.18), outline=rgba(c1, 0.72), width=2)
    d.ellipse((bx0 + 18, hdr_y - 5, bx0 + 28, hdr_y + 5), fill=rgba(c1, 1.0))
    d.text((bx0 + 38, hdr_y), title, font=f_badge,
           fill=rgba(blend_rgb(c1, (255, 255, 255), 0.35), 1.0), anchor='lm')

    # Thin luminous header divider
    d.line([(pad + 46, pad + 92), (pad + bar_w - 46, pad + 92)],
           fill=rgba(c2, 0.28), width=2)

    if is_land:
        # Left orbital nebula core, right generous transcript stage
        orb_cx = pad + int(bar_w * 0.20)
        orb_cy = pad + int(bar_h * 0.56)
        orb_r = 128
        _draw_nebula_orb(d, layer, orb_cx, orb_cy, orb_r, c1, c2, c3, st, phase_t)

        # Subtle vertical glass separator
        sep_x = pad + int(bar_w * 0.38)
        d.line([(sep_x, pad + 126), (sep_x, pad + bar_h - 48)],
               fill=rgba(c2, 0.20), width=2)

        tx0 = sep_x + 56
        max_tw = (pad + bar_w - 58) - tx0
        f_pri = load_font('cjk', 46)
        lines = _wrap_cjk_text(f_pri, primary, max_tw, max_lines=3)
        line_h = 66
        block_h = len(lines) * line_h
        ty = pad + int(bar_h * 0.48) - block_h * 0.5 + line_h * 0.5
        for ln in lines:
            d.text((tx0, ty), ln, font=f_pri, fill=(244, 248, 255, 255), anchor='lm')
            ty += line_h

        # Bottom user echo / hint
        f_sec = load_font('cjk', 28)
        d.text((tx0, pad + bar_h - 86), _truncate_text(f_sec, secondary, max_tw),
               font=f_sec, fill=(154, 174, 208, 232), anchor='lm')
    else:
        # Portrait vertical stage: large centered nebula core above wrapped text
        orb_cx = pad + bar_w * 0.5
        orb_cy = pad + int(bar_h * 0.36)
        orb_r = 148
        _draw_nebula_orb(d, layer, orb_cx, orb_cy, orb_r, c1, c2, c3, st, phase_t)

        max_tw = bar_w - 112
        f_pri = load_font('cjk', 44)
        lines = _wrap_cjk_text(f_pri, primary, max_tw, max_lines=4)
        line_h = 64
        block_h = len(lines) * line_h
        ty = pad + int(bar_h * 0.69) - block_h * 0.5 + line_h * 0.5
        for ln in lines:
            d.text((pad + bar_w * 0.5, ty), ln, font=f_pri,
                   fill=(244, 248, 255, 255), anchor='mm')
            ty += line_h

        f_sec = load_font('cjk', 26)
        d.text((pad + bar_w * 0.5, pad + bar_h - 68),
               _truncate_text(f_sec, secondary, max_tw),
               font=f_sec, fill=(154, 174, 208, 232), anchor='mm')

    dest_x = int((W - bar_w) * 0.5) - pad
    dest_y = int((H - bar_h) * (0.50 if is_land else 0.52)) - pad
    _paste_rgba(img, layer, dest_x, dest_y)


def _draw_page_indicator(img, count, active_idx):
    """Draw subtle minimalist screen-indicator dots near bottom center."""
    if count <= 1:
        return
    W, H = img.size
    dot_d = 9
    active_w = 30
    gap = 14
    total_w = (count - 1) * dot_d + active_w + (count - 1) * gap
    pad = 12
    layer = Image.new('RGBA', (total_w + pad * 2, dot_d + pad * 2), (0, 0, 0, 0))
    d = ImageDraw.Draw(layer)
    x = pad
    y = pad
    for i in range(count):
        if i == active_idx:
            d.rounded_rectangle((x, y, x + active_w, y + dot_d),
                                radius=dot_d // 2, fill=(235, 242, 255, 205))
            x += active_w + gap
        else:
            d.ellipse((x, y, x + dot_d, y + dot_d), fill=(180, 195, 220, 72))
            x += dot_d + gap
    _paste_rgba(img, layer, int((W - total_w) / 2) - pad, H - 46 - pad)


# ---------------------------------------------------------------------------
# Unified element bounding box computation (shared by editor & check_layout)
# ---------------------------------------------------------------------------

def element_box(el, orientation, ctx=None):
    """Return [x0, y0, w, h] for an element in logical canvas coordinates."""
    W, H = L.canvas_size(orientation)
    ctx = dict(ctx or {})
    etype = el.get('type')

    if etype == 'digits':
        text = resolve_tokens(el.get('value', ''), ctx)
        if not text:
            return None
        style = el.get('style', 'bevel')
        maxw = el.get('max_width') or int(W * 0.90)
        align = el.get('align', 'center')
        gap_ratio = float(el.get('gap_ratio', 0.11) or 0.11)

        if style == 'flip':
            _, total, _, eff_h = _measure_flip(
                text, el.get('height', 500), maxw, gap_ratio=gap_ratio)
        elif style == 'minimal':
            _, _, total, _, eff_h, _ = _measure_minimal_digits(
                text, el.get('height', 400),
                font_name=el.get('font', 'bold') or 'bold',
                max_width=maxw, gap_ratio=gap_ratio)
        else:
            _, total, _, _, _, _, eff_h = digits_metrics(
                text, el.get('height', 460), el.get('weight', 700), maxw,
                style=style, gap_ratio=gap_ratio,
                slant=float(el.get('slant', 0.0) or 0.0),
                ghost=bool(el.get('ghost', True)))

        if align == 'left':
            x0 = el['x']
        elif align == 'right':
            x0 = el['x'] - total
        else:
            x0 = el['x'] - total * 0.5
        return [float(x0), float(el['y']), float(total), float(eff_h)]

    if etype == 'analog':
        r = float(max(40, int(round(el.get('radius', 340)))))
        return [float(el['x'] - r), float(el['y'] - r), r * 2.0, r * 2.0]

    if etype == 'progress':
        shape = el.get('shape', 'bar')
        if shape == 'ring':
            r = float(max(24, int(round(el.get('radius', 180)))))
            return [float(el['x'] - r), float(el['y'] - r), r * 2.0, r * 2.0]
        w = float(max(20, int(round(el.get('w', 640)))))
        h = float(max(4, int(round(el.get('h', 8)))))
        align = el.get('align', 'center')
        if align == 'left':
            x0 = el['x']
        elif align == 'right':
            x0 = el['x'] - w
        else:
            x0 = el['x'] - w * 0.5
        return [float(x0), float(el['y']), w, h]

    if etype == 'calendar':
        w = float(max(240, int(round(el.get('w', 920)))))
        h = float(max(240, int(round(el.get('h', 960)))))
        align = el.get('align', 'center')
        if align == 'left':
            x0 = el['x']
        elif align == 'right':
            x0 = el['x'] - w
        else:
            x0 = el['x'] - w * 0.5
        return [float(x0), float(el['y']), w, h]

    if etype == 'weather':
        w = float(max(320, int(round(el.get('w', 940)))))
        h = float(max(240, int(round(el.get('h', 1520)))))
        align = el.get('align', 'center')
        if align == 'left':
            x0 = el['x']
        elif align == 'right':
            x0 = el['x'] - w
        else:
            x0 = el['x'] - w * 0.5
        return [float(x0), float(el['y']), w, h]

    if etype == 'agents':
        w = float(max(360, int(round(el.get('w', 950)))))
        h = float(max(320, int(round(el.get('h', 1760)))))
        align = el.get('align', 'center')
        if align == 'left':
            x0 = el['x']
        elif align == 'right':
            x0 = el['x'] - w
        else:
            x0 = el['x'] - w * 0.5
        return [float(x0), float(el['y']), w, h]

    if etype == 'music':
        w = float(max(360, int(round(el.get('w', 950)))))
        h = float(max(320, int(round(el.get('h', 1765)))))
        align = el.get('align', 'center')
        if align == 'left':
            x0 = el['x']
        elif align == 'right':
            x0 = el['x'] - w
        else:
            x0 = el['x'] - w * 0.5
        return [float(x0), float(el['y']), w, h]

    if etype == 'text':
        text = resolve_tokens(el.get('value', ''), ctx)
        if not text:
            return None
        if el.get('uppercase'):
            text = text.upper()
        size = max(8, int(round(el.get('size', 48))))
        f = load_font(el.get('font', 'sans'), size)
        ls = float(el.get('letter_spacing', 0) or 0)
        tw, th, _ = _measure_text_run(f, text, ls)
        has_pill = bool((el.get('bg_color') or '').strip()
                        or (el.get('border_color') or '').strip())
        pad_x = int(round(el.get('pad_x', 26))) if has_pill else 0
        pad_y = int(round(el.get('pad_y', 12))) if has_pill else 0
        bw = tw + pad_x * 2
        bh = th + pad_y * 2
        align = el.get('align', 'center')
        if align == 'left':
            x0 = el['x']
        elif align == 'right':
            x0 = el['x'] - bw
        else:
            x0 = el['x'] - bw * 0.5
        return [float(x0), float(el['y'] - bh * 0.5), float(bw), float(bh)]

    if etype == 'rect':
        w = float(max(1, int(round(el.get('w', 800)))))
        h = float(max(1, int(round(el.get('h', 4)))))
        align = el.get('align', 'center')
        if align == 'left':
            x0 = el['x']
        elif align == 'right':
            x0 = el['x'] - w
        else:
            x0 = el['x'] - w * 0.5
        return [float(x0), float(el['y']), w, h]

    return None


def element_boxes(orientation, layout, ctx=None, screen_index=None):
    """Compute bounding boxes for all visible elements in a screen section."""
    _, scr, _ = L.get_screen(layout, screen_index)
    sec = scr.get(orientation) or {}
    out = []
    for el in sec.get('elements', []):
        if not el.get('visible', True):
            continue
        box = element_box(el, orientation, ctx)
        if box:
            out.append({'id': el.get('id'), 'type': el.get('type'), 'box': box})
    return out


# ---------------------------------------------------------------------------
# Main render entry point & framebuffer helpers
# ---------------------------------------------------------------------------

def render(orientation, layout, ctx=None, screen_index=None):
    """Render one orientation of one screen into a PIL RGB image."""
    lay, scr, idx = L.get_screen(layout, screen_index)
    sec = scr.get(orientation) or {}
    ctx = dict(ctx or {})
    W, H = L.canvas_size(orientation)

    bg_hex = sec.get('background', L.BG_DEFAULT)
    bg_rgb = hex_to_rgb(bg_hex, (7, 9, 12))
    img = render_background(
        W, H, bg_hex,
        style=sec.get('background_style', 'solid'),
        bg_end_hex=sec.get('background_end'))

    for el in sec.get('elements', []):
        if not el.get('visible', True):
            continue
        etype = el.get('type')
        if etype == 'digits':
            value = resolve_tokens(el.get('value', ''), ctx)
            _draw_digits_element(img, el, value, W, ctx, bg_rgb)
        elif etype == 'analog':
            _draw_analog_element(img, el, ctx)
        elif etype == 'progress':
            _draw_progress_element(img, el, ctx)
        elif etype == 'calendar':
            _draw_calendar_element(img, el, ctx)
        elif etype == 'weather':
            _draw_weather_element(img, el, ctx)
        elif etype == 'agents':
            _draw_agents_element(img, el, ctx)
        elif etype == 'music':
            _draw_music_element(img, el, ctx)
        elif etype == 'text':
            value = resolve_tokens(el.get('value', ''), ctx)
            _draw_text_element(img, el, value)
        elif etype == 'rect':
            _draw_rect_element(img, el)

    if lay.get('page_indicator', True) and len(lay['screens']) > 1:
        _draw_page_indicator(img, len(lay['screens']), idx)

    if ctx.get('voice'):
        _draw_voice_hud(img, ctx['voice'])

    return img


def to_panel(img, rotation):
    """Rotate a logical image into the portrait panel framebuffer.

    The panel is physically always 1080x2160 (portrait). Landscape content
    is authored in a 2160x1080 logical space and must be rotated into the
    panel so it reads upright when the phone is held sideways.

    The mapping matches the original vince-clock draw code exactly:

        ROT=1 -> panel = (W-1-ly, lx)      == PIL ROTATE_270
        ROT=3 -> panel = (ly, H-1-lx)      == PIL ROTATE_90

    rotation 0 = portrait, 1 = landscape, 2 = portrait reversed,
    3 = landscape reversed.
    """
    landscape = img.size[0] > img.size[1]
    if landscape:
        if rotation == 1:
            return img.transpose(Image.ROTATE_270)
        if rotation == 3:
            return img.transpose(Image.ROTATE_90)
        base = img.transpose(Image.ROTATE_270)
        return base.transpose(Image.ROTATE_180) if rotation == 2 else base
    if rotation == 2:
        return img.transpose(Image.ROTATE_180)
    if rotation == 1:
        return img.transpose(Image.ROTATE_270)
    if rotation == 3:
        return img.transpose(Image.ROTATE_90)
    return img


def to_framebuffer_bytes(img, stride=4352):
    """Pack an RGB image into the panel's 32bpp BGRX layout with stride."""
    if img.size != (PANEL_W, PANEL_H):
        img = img.resize((PANEL_W, PANEL_H))
    raw = img.tobytes('raw', 'BGRX')
    rowlen = PANEL_W * 4
    if stride == rowlen:
        return raw
    pad = b'\x00' * (stride - rowlen)
    rows = []
    for y in range(PANEL_H):
        rows.append(raw[y * rowlen:(y + 1) * rowlen])
        rows.append(pad)
    return b''.join(rows)


def render_to_framebuffer(orientation, layout, ctx=None, rotation=0,
                          fb='/dev/fb0', stride=4352):
    """Render and push to the framebuffer. Returns bytes written."""
    img = to_panel(render(orientation, layout, ctx), rotation)
    raw = to_framebuffer_bytes(img, stride)
    fd = os.open(fb, os.O_RDWR)
    try:
        os.lseek(fd, 0, os.SEEK_SET)
        written = 0
        while written < len(raw):
            written += os.write(fd, raw[written:])
    finally:
        os.close(fd)
    return len(raw)
