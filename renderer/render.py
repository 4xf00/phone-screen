"""Shared renderer: layout dict -> PIL image.

This module is imported by BOTH sides of the project:

  * the editor (on the workstation) to draw the live preview
  * the device daemon (on vince) to draw the real screen

One implementation is what makes the preview trustworthy: what you see in
the browser is produced by the same code that paints /dev/fb0.
"""

import datetime
import os

from PIL import Image, ImageDraw, ImageFont

from . import layout as L

FONT_DIR = os.environ.get(
    'PHOEN_FONT_DIR',
    os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                 'assets', 'fonts'))

_font_cache = {}

# 7-segment bitmaps, matching the face of the original vince-clock.
SEG_ON = {
    '0': 'abcdef', '1': 'bc', '2': 'abged', '3': 'abgcd',
    '4': 'fgbc', '5': 'afgcd', '6': 'afgecd', '7': 'abc',
    '8': 'abcdefg', '9': 'abcdfg',
}

# Panel is always the native portrait 1080x2160 framebuffer.
PANEL_W, PANEL_H = 1080, 2160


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


def resolve_tokens(value, ctx):
    """Replace {TOKEN} placeholders with live values."""
    if not isinstance(value, str):
        return ''
    now = ctx.get('now') or datetime.datetime.now()
    batt = ctx.get('battery')
    out = value
    out = out.replace('{HH}', now.strftime('%H'))
    out = out.replace('{MM}', now.strftime('%M'))
    out = out.replace('{SS}', now.strftime('%S'))
    out = out.replace('{DATE}', now.strftime('%Y-%m-%d'))
    out = out.replace('{TIME}', now.strftime('%H:%M'))
    out = out.replace('{WEEK}', '周' + '一二三四五六日'[now.weekday()])
    if batt is not None:
        out = out.replace('{BATT}', '%d%%' % batt)
        out = out.replace('{BATT_ICON}', _batt_icon(batt))
    else:
        out = out.replace('{BATT}', '--')
        out = out.replace('{BATT_ICON}', '')
    up = ctx.get('uptime')
    out = out.replace('{UPTIME}', up if up else '')
    return out


def _batt_icon(pct):
    if pct >= 90:
        return '\u25a0\u25a0\u25a0\u25a0'
    if pct >= 60:
        return '\u25a0\u25a0\u25a0\u25a1'
    if pct >= 30:
        return '\u25a0\u25a0\u25a1\u25a1'
    return '\u25a0\u25a1\u25a1\u25a1'


def _seg_boxes(x, y, w, h, t):
    mid = y + h // 2
    return {
        'a': (x + t, y, x + w - t, y + t),
        'b': (x + w - t, y + t, x + w, mid - t // 4),
        'c': (x + w - t, mid + t // 4, x + w, y + h - t),
        'd': (x + t, y + h - t, x + w - t, y + h),
        'e': (x, mid + t // 4, x + t, y + h - t),
        'f': (x, y + t, x + t, mid - t // 4),
        'g': (x + t, y + h // 2 - t // 2, x + w - t, y + h // 2 + t // 2),
    }


def draw_digit(draw, x, y, w, h, t, ch, color):
    segs = SEG_ON.get(ch)
    if not segs:
        return
    boxes = _seg_boxes(x, y, w, h, t)
    for s in segs:
        draw.rectangle(boxes[s], fill=color)


def _digit_ink(ch, w, t):
    """Ink extent of a digit inside its cell, as (left, right) offsets.

    The cell is w wide and the stroke thickness is t. A digit's ink starts
    at 0 when it owns a left column (e/f), at t when it only owns
    horizontal bars (a/d/g), and at w-t when it is a bare right-hand bar
    ('1'). The right edge mirrors that.
    """
    segs = SEG_ON.get(ch, '')
    if not segs:
        return 0, 0
    if 'e' in segs or 'f' in segs:
        left = 0
    elif 'a' in segs or 'd' in segs or 'g' in segs:
        left = t
    else:
        left = w - t            # '1': only segments b and c
    if 'b' in segs or 'c' in segs:
        right = w
    else:
        right = w - t
    return left, right


def digits_metrics(text, height, weight=700, max_width=None):
    """Geometry of a segmented string.

    Returns (cells, total_ink, ...) where each cell is
    (char, cell_width, ink_left, ink_right). Layout is driven by ink, not
    by cell boxes, so a '1' does not push the group off centre.

    When max_width is given, the height is scaled down until the ink fits,
    so a large height can never push the group off the canvas.
    """
    ratio = 0.56
    gap_ratio = 0.08
    colon_ratio = 0.16
    stroke = 0.11 * (weight / 700.0)

    def build(h):
        w = int(h * ratio)
        t = max(4, int(h * stroke))
        gap = max(4, int(h * gap_ratio))
        colon_w = int(h * colon_ratio)
        cells = []
        for ch in text:
            if ch == ':':
                cells.append((':', colon_w, colon_w // 3, colon_w - colon_w // 3))
            else:
                l, r = _digit_ink(ch, w, t)
                cells.append((ch, w, l, r))
        total = sum(r - l for _, _, l, r in cells)
        if cells:
            total += gap * (len(cells) - 1)
        return cells, total, w, t, gap, colon_w

    cells, total, w, t, gap, colon_w = build(height)
    if max_width and total > max_width:
        scale = max_width / float(total)
        height = max(24, int(height * scale))
        cells, total, w, t, gap, colon_w = build(height)
    return cells, total, w, t, gap, colon_w


def draw_digits(draw, text, cx, y, height, color, accent, weight=700,
                max_width=None):
    """Draw a segmented time string centred on cx, top edge at y."""
    if not text:
        return
    cells, total, w, t, gap, colon_w = digits_metrics(text, height, weight,
                                                       max_width)
    cursor = int(cx - total / 2)
    for i, (ch, cw, l, r) in enumerate(cells):
        cell_x = cursor - l
        if ch == ':':
            for frac in (0.34, 0.66):
                cy = int(y + height * frac)
                draw.rectangle((cell_x + cw // 3, cy - t,
                                cell_x + cw * 2 // 3, cy + t), fill=accent)
        else:
            draw_digit(draw, cell_x, y, cw, height, t, ch, color)
        cursor += (r - l) + gap


def draw_text(draw, text, x, y, size, color, align='center', font='sans',
              anchor='mm'):
    if not text:
        return
    f = load_font(font, size)
    draw.text((x, y), text, font=f, fill=color, anchor=anchor)


def render(orientation, layout, ctx=None):
    """Render one orientation of a layout into a PIL RGB image."""
    lay = L.normalize(layout)
    sec = lay.get(orientation) or {}
    ctx = dict(ctx or {})
    W, H = L.canvas_size(orientation)
    img = Image.new('RGB', (W, H),
                    hex_to_rgb(sec.get('background'), (7, 9, 12)))
    draw = ImageDraw.Draw(img)

    for el in sec.get('elements', []):
        color = hex_to_rgb(el.get('color'), (232, 240, 255))
        value = resolve_tokens(el.get('value', ''), ctx)
        etype = el.get('type')
        if etype == 'digits':
            accent = hex_to_rgb(el.get('accent'), (255, 176, 74))
            maxw = el.get('max_width', int(W * 0.92))
            draw_digits(draw, value, el['x'], el['y'], el.get('height', 700),
                        color, accent, el.get('weight', 700), maxw)
        elif etype == 'text':
            align = el.get('align', 'center')
            if align == 'center':
                ax, anchor = el['x'], 'mm'
            elif align == 'left':
                ax, anchor = el['x'], 'lm'
            else:
                ax, anchor = el['x'], 'rm'
            draw_text(draw, value, ax, el['y'], el.get('size', 48), color,
                      align, el.get('font', 'sans'), anchor)
        elif etype == 'rect':
            w = el.get('w', 800)
            h = el.get('h', 4)
            x0 = el['x'] - (w // 2 if el.get('align', 'center') == 'center' else 0)
            draw.rectangle([x0, el['y'], x0 + w, el['y'] + h], fill=color)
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
        # portrait rotation applied to a landscape image: rotate it into the
        # panel shape first, then flip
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
