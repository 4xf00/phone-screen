"""Layout model for phoen-screen.

A layout is plain JSON so it can be edited in the browser, stored on the
device and rendered identically by both sides.

    {
      "portrait": {
        "background": "#07090c",
        "elements": [
          {"id": "clock", "type": "digits", "value": "{HH}:{MM}",
           "x": 540, "y": 700, "height": 760, "color": "#e8f0ff",
           "accent": "#ffb04a", "align": "center", "weight": 700},
          {"id": "foot", "type": "text", "value": "{SS}  {DATE}  {BATT}",
           "x": 540, "y": 1845, "size": 48, "color": "#a8b8ce",
           "align": "center", "font": "sans"}
        ]
      },
      "landscape": { "background": "#07090c", "elements": [] },
      "brightness": {"auto": true, "min_ratio": 0.0, "curve": [...]}
    }

Geometry is always expressed in the logical space of the orientation it
belongs to: portrait is 1080x2160, landscape is 2160x1080. The framebuffer
itself is always the portrait 1080x2160 panel; landscape content is rotated
into it when the phone is held sideways.
"""

BG_DEFAULT = '#07090c'

PORTRAIT = (1080, 2160)
LANDSCAPE = (2160, 1080)

# Placeholders resolved at render time.
TOKENS = ('{HH}', '{MM}', '{SS}', '{DATE}', '{TIME}', '{WEEK}', '{BATT}',
          '{BATT_ICON}', '{UPTIME}')

# font hint -> ordered list of file names to try inside the font directory
FONT_CANDIDATES = {
    'sans': ['DejaVuSans.ttf', 'DejaVuSans-Bold.ttf', 'wqy-microhei.ttc'],
    'bold': ['DejaVuSans-Bold.ttf', 'DejaVuSans.ttf', 'wqy-microhei.ttc'],
    'mono': ['DejaVuSansMono.ttf', 'DejaVuSansMono-Bold.ttf',
             'DejaVuSans.ttf', 'wqy-microhei.ttc'],
    'cjk': ['wqy-microhei.ttc', 'DejaVuSans.ttf'],
}

DEFAULT_CURVE = [[0.0, 0.0], [1.0, 0.10], [3.0, 0.25], [6.0, 0.45],
                 [10.0, 0.70], [18.0, 1.0]]


def canvas_size(orientation):
    return LANDSCAPE if orientation == 'landscape' else PORTRAIT


def _norm_element(el, index):
    el = dict(el or {})
    el.setdefault('id', 'el%d' % index)
    el.setdefault('type', 'text')
    el.setdefault('value', '')
    el.setdefault('x', 0)
    el.setdefault('y', 0)
    el.setdefault('color', '#e8f0ff')
    el.setdefault('align', 'center')
    el.setdefault('font', 'sans')
    el.setdefault('opacity', 1.0)
    if el['type'] == 'digits':
        el.setdefault('height', 700)
        el.setdefault('accent', '#ffb04a')
        el.setdefault('weight', 700)
    elif el['type'] == 'text':
        el.setdefault('size', 48)
    elif el['type'] == 'rect':
        el.setdefault('w', 800)
        el.setdefault('h', 4)
    return el


def normalize(layout):
    """Fill in defaults so downstream code can assume every key exists."""
    out = dict(layout or {})
    for orient in ('portrait', 'landscape'):
        sec = dict(out.get(orient) or {})
        sec.setdefault('background', out.get('background', BG_DEFAULT))
        sec.setdefault('elements', [])
        sec['elements'] = [_norm_element(el, i)
                           for i, el in enumerate(sec['elements'])]
        out[orient] = sec
    out.setdefault('brightness', {})
    b = dict(out['brightness'])
    b.setdefault('auto', True)
    b.setdefault('min_ratio', 0.0)
    b.setdefault('curve', DEFAULT_CURVE)
    out['brightness'] = b
    return out


def lux_to_ratio(lux, curve):
    """Map a lux reading to a 0..1 brightness fraction via a piecewise curve."""
    if lux is None:
        return None
    curve = curve or DEFAULT_CURVE
    if lux <= curve[0][0]:
        return curve[0][1]
    if lux >= curve[-1][0]:
        return curve[-1][1]
    for (x0, y0), (x1, y1) in zip(curve, curve[1:]):
        if lux <= x1:
            if x1 == x0:
                return y1
            return y0 + (y1 - y0) * (lux - x0) / (x1 - x0)
    return curve[-1][1]
