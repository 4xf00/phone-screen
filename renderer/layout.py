"""Layout model for phoen-screen.

A layout is plain JSON so it can be edited in the browser, stored on the
device and rendered identically by both sides.

Layouts support multiple screens (1屏 / 2屏 / 3屏 ...), switched by tapping
the device touchscreen. Each screen has its own portrait (1080x2160) and
landscape (2160x1080) sections. Legacy single-screen layouts with top-level
``portrait`` / ``landscape`` keys are transparently normalized into a
one-element ``screens`` list.
"""

BG_DEFAULT = '#07090c'
BG_END_DEFAULT = '#0e1522'

PORTRAIT = (1080, 2160)
LANDSCAPE = (2160, 1080)

# Placeholders resolved at render time.
TOKENS = (
    '{HH}', '{MM}', '{SS}', '{H12}', '{AMPM}',
    '{DATE}', '{DATE_CN}', '{YEAR}', '{MONTH}', '{MONTH_EN}', '{DAY}',
    '{TIME}', '{WEEK}', '{WEEK_EN}', '{WEEK_NUM}',
    '{BATT}', '{BATT_NUM}', '{BATT_ICON}', '{UPTIME}',
    '{TEMP}', '{WEATHER}', '{CITY}', '{HUMIDITY}', '{WIND}',
)

DIGIT_STYLES = ('bevel', 'rounded', 'flip', 'matrix', 'minimal', 'outline')
COLON_STYLES = ('dots', 'bars', 'diamonds', 'none')
ANALOG_STYLES = ('swiss', 'braun', 'chronograph', 'minimal')
PROGRESS_SHAPES = ('bar', 'ring', 'dots')
PROGRESS_SOURCES = ('seconds', 'minutes', 'day', 'battery')
CALENDAR_STYLES = ('card', 'minimal', 'editorial')
CALENDAR_HIGHLIGHTS = ('circle', 'pill', 'ring')
WEATHER_MODES = ('full', 'current', 'forecast')
WEATHER_STYLES = ('card', 'minimal', 'glass')
AGENTS_STYLES = ('card', 'minimal')
AGENTS_SHOW_MODES = ('used', 'remaining')
MUSIC_STYLES = ('vinyl', 'card', 'minimal')
BG_STYLES = ('solid', 'linear', 'radial', 'vignette')

# font hint -> ordered list of file names to try inside the font directory
FONT_CANDIDATES = {
    'sans': ['DejaVuSans.ttf', 'DejaVuSans-Bold.ttf', 'wqy-microhei.ttc'],
    'bold': ['DejaVuSans-Bold.ttf', 'DejaVuSans.ttf', 'wqy-microhei.ttc'],
    'mono': ['DejaVuSansMono.ttf', 'DejaVuSansMono-Bold.ttf',
             'DejaVuSans.ttf', 'wqy-microhei.ttc'],
    'mono_bold': ['DejaVuSansMono-Bold.ttf', 'DejaVuSansMono.ttf',
                  'DejaVuSans-Bold.ttf', 'wqy-microhei.ttc'],
    'cjk': ['wqy-microhei.ttc', 'DejaVuSans.ttf'],
}

DEFAULT_CURVE = [
    [0.0, 0.0],
    [1.0, 0.10],
    [3.0, 0.25],
    [6.0, 0.45],
    [10.0, 0.70],
    [18.0, 1.0],
]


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
    el.setdefault('visible', True)

    etype = el['type']
    if etype == 'digits':
        el.setdefault('style', 'bevel')
        if el['style'] not in DIGIT_STYLES:
            el['style'] = 'bevel'
        el.setdefault('height', 460)
        el.setdefault('accent', '#ffb04a')
        el.setdefault('weight', 700)
        el.setdefault('colon_style', 'dots')
        if el['colon_style'] not in COLON_STYLES:
            el['colon_style'] = 'dots'
        el.setdefault('colon_blink', False)
        el.setdefault('ghost', True)
        el.setdefault('ghost_color', '')
        el.setdefault('ghost_opacity', 0.09)
        el.setdefault('glow', 0.0)
        el.setdefault('slant', 0.0)
        el.setdefault('gap_ratio', 0.11)
        el.setdefault('card_color', '#151b26')
        el.setdefault('border_color', '#273244')
        el.setdefault('radius', 0.12)
    elif etype == 'analog':
        el.setdefault('style', 'swiss')
        if el['style'] not in ANALOG_STYLES:
            el['style'] = 'swiss'
        el.setdefault('radius', 340)
        el.setdefault('accent', '#e63946')
        el.setdefault('face_color', '#10151e')
        el.setdefault('border_color', '#2c3749')
        el.setdefault('tick_color', '')
        el.setdefault('show_seconds', True)
        el.setdefault('show_numbers', False)
        el.setdefault('smooth_sweep', True)
        el.setdefault('glow', 0.0)
    elif etype == 'progress':
        el.setdefault('shape', 'bar')
        if el['shape'] not in PROGRESS_SHAPES:
            el['shape'] = 'bar'
        el.setdefault('source', 'seconds')
        if el['source'] not in PROGRESS_SOURCES:
            el['source'] = 'seconds'
        el.setdefault('w', 640)
        el.setdefault('h', 8)
        el.setdefault('radius', 180)
        el.setdefault('thickness', 12)
        el.setdefault('segments', 60)
        el.setdefault('track_color', '#1c2432')
        el.setdefault('glow', 0.0)
    elif etype == 'calendar':
        el.setdefault('style', 'card')
        if el['style'] not in CALENDAR_STYLES:
            el['style'] = 'card'
        el.setdefault('w', 920)
        el.setdefault('h', 960)
        el.setdefault('lang', 'zh')
        el.setdefault('week_start', 'mon')
        el.setdefault('accent', '#ffb04a')
        el.setdefault('today_text_color', '#07090d')
        el.setdefault('weekend_color', '#ff8c6b')
        el.setdefault('muted_color', '#60708a')
        el.setdefault('card_color', '#10151f')
        el.setdefault('border_color', '#222d40')
        el.setdefault('highlight_style', 'circle')
        if el['highlight_style'] not in CALENDAR_HIGHLIGHTS:
            el['highlight_style'] = 'circle'
        el.setdefault('show_header', True)
        el.setdefault('show_other_months', True)
        el.setdefault('show_grid', False)
        el.setdefault('radius', 28)
    elif etype == 'weather':
        el.setdefault('mode', 'full')
        if el['mode'] not in WEATHER_MODES:
            el['mode'] = 'full'
        el.setdefault('style', 'card')
        if el['style'] not in WEATHER_STYLES:
            el['style'] = 'card'
        el.setdefault('w', 940)
        el.setdefault('h', 1520)
        el.setdefault('city', '自动定位')
        el.setdefault('lat', 31.2304)
        el.setdefault('lon', 121.4737)
        el.setdefault('auto_location', True)
        el.setdefault('unit', 'C')
        el.setdefault('lang', 'zh')
        el.setdefault('accent', '#ffb04a')
        el.setdefault('muted_color', '#7c8da8')
        el.setdefault('card_color', '#0e1522')
        el.setdefault('border_color', '#202d42')
        el.setdefault('bar_low_color', '#4ea8ff')
        el.setdefault('bar_high_color', '#ffb04a')
        el.setdefault('radius', 30)
    elif etype == 'agents':
        el.setdefault('style', 'card')
        if el['style'] not in AGENTS_STYLES:
            el['style'] = 'card'
        el.setdefault('show_mode', 'used')
        if el['show_mode'] not in AGENTS_SHOW_MODES:
            el['show_mode'] = 'used'
        el.setdefault('w', 950)
        el.setdefault('h', 1760)
        el.setdefault('lang', 'zh')
        el.setdefault('show_balances', True)
        el.setdefault('show_stale', True)
        el.setdefault('show_tokens', True)
        el.setdefault('accent', '#4f9cf9')
        el.setdefault('muted_color', '#7c8fa8')
        el.setdefault('card_color', '#0e1420')
        el.setdefault('border_color', '#1f2c42')
        el.setdefault('ok_color', '#4fd1a5')
        el.setdefault('warn_color', '#ffb04a')
        el.setdefault('alert_color', '#ff5c6c')
        el.setdefault('radius', 28)
    elif etype == 'music':
        el.setdefault('style', 'vinyl')
        if el['style'] not in MUSIC_STYLES:
            el['style'] = 'vinyl'
        el.setdefault('w', 950)
        el.setdefault('h', 1765)
        el.setdefault('lang', 'zh')
        el.setdefault('show_queue', True)
        el.setdefault('show_volume', True)
        el.setdefault('color', '#edf3ff')
        el.setdefault('accent', '#e63946')
        el.setdefault('muted_color', '#7e90aa')
        el.setdefault('card_color', '#0e1420')
        el.setdefault('border_color', '#1f2c44')
        el.setdefault('radius', 30)
    elif etype == 'text':
        el.setdefault('size', 48)
        el.setdefault('letter_spacing', 0)
        el.setdefault('uppercase', False)
        el.setdefault('bg_color', '')
        el.setdefault('border_color', '')
        el.setdefault('pad_x', 26)
        el.setdefault('pad_y', 12)
        el.setdefault('radius', 999)
    elif etype == 'rect':
        el.setdefault('w', 800)
        el.setdefault('h', 4)
        el.setdefault('radius', 0)
        el.setdefault('border_color', '')
        el.setdefault('border_width', 0)
    return el


def _norm_section(sec, fallback_bg=BG_DEFAULT):
    sec = dict(sec or {})
    sec.setdefault('background', fallback_bg)
    sec.setdefault('background_style', 'solid')
    if sec['background_style'] not in BG_STYLES:
        sec['background_style'] = 'solid'
    sec.setdefault('background_end', BG_END_DEFAULT)
    sec.setdefault('elements', [])
    sec['elements'] = [_norm_element(el, i)
                       for i, el in enumerate(sec['elements'])]
    return sec


def _norm_screen(scr, index, fallback_bg=BG_DEFAULT):
    scr = dict(scr or {})
    scr.setdefault('id', 'screen%d' % (index + 1))
    scr.setdefault('name', '主时钟' if index == 0 else ('第 %d 屏' % (index + 1)))
    raw_ref = scr.get('refresh_seconds', 0)
    try:
        scr['refresh_seconds'] = max(0, int(raw_ref))
    except Exception:
        scr['refresh_seconds'] = 0
    bg = scr.get('background', fallback_bg)
    scr['portrait'] = _norm_section(scr.get('portrait'), bg)
    scr['landscape'] = _norm_section(scr.get('landscape'), bg)
    return scr


def normalize(layout):
    """Fill in defaults and normalize into the canonical multi-screen schema."""
    raw = dict(layout or {})
    fallback_bg = raw.get('background', BG_DEFAULT)

    raw_screens = raw.get('screens')
    if isinstance(raw_screens, list) and len(raw_screens) > 0:
        screens = [_norm_screen(s, i, fallback_bg)
                   for i, s in enumerate(raw_screens)]
    else:
        # Backward compatibility: wrap legacy top-level portrait/landscape
        screens = [_norm_screen({
            'id': 'clock',
            'name': '主时钟',
            'portrait': raw.get('portrait'),
            'landscape': raw.get('landscape'),
        }, 0, fallback_bg)]

    active = raw.get('active_screen', 0)
    try:
        active = int(active)
    except Exception:
        active = 0
    active = max(0, min(len(screens) - 1, active))

    b = dict(raw.get('brightness') or {})
    b.setdefault('auto', True)
    b.setdefault('min_ratio', 0.0)
    b.setdefault('curve', DEFAULT_CURVE)
    b.setdefault('touch_boost_ratio', 0.70)
    b.setdefault('touch_boost_seconds', 120)

    auto_home = raw.get('auto_home_seconds', 300)
    try:
        auto_home = max(0, int(auto_home))
    except Exception:
        auto_home = 300

    out = {
        'screens': screens,
        'active_screen': active,
        'page_indicator': bool(raw.get('page_indicator', True)),
        'auto_home_seconds': auto_home,
        'brightness': b,
    }
    return out


def get_screen(layout, screen_index=None):
    """Return (normalized_layout, screen_dict, resolved_index)."""
    lay = normalize(layout)
    screens = lay['screens']
    idx = lay['active_screen'] if screen_index is None else int(screen_index)
    idx = idx % len(screens)
    return lay, screens[idx], idx


def screen_refresh_seconds(scr, orientation):
    """Return effective refresh cadence in seconds for a screen.

    Explicit ``refresh_seconds > 0`` wins. Otherwise (0 / auto) infer from
    the elements present in the active orientation:
      * 1s     if seconds ({SS}, analog show_seconds, colon_blink, seconds progress)
      * 60s    if minutes/time/battery tokens or minutes/day/battery progress
      * 3600s  if Omarchy agents widget
      * 86400s if purely daily (calendar / weather / static text)
    """
    explicit = int((scr or {}).get('refresh_seconds', 0) or 0)
    if explicit > 0:
        return explicit
    sec = (scr or {}).get(orientation) or {}
    els = [e for e in (sec.get('elements') or []) if e.get('visible', True)]
    has_min = False
    has_agents = False
    has_music = False
    for e in els:
        et = e.get('type')
        val = str(e.get('value') or '')
        if '{SS}' in val:
            return 1
        if et == 'analog' and e.get('show_seconds', True):
            return 1
        if et == 'digits' and e.get('colon_blink', False):
            return 1
        if et == 'progress' and e.get('source') == 'seconds':
            return 1
        if et == 'music':
            has_music = True
        if any(tok in val for tok in ('{HH}', '{MM}', '{H12}', '{TIME}',
                                      '{BATT}', '{BATT_NUM}', '{BATT_ICON}',
                                      '{UPTIME}')):
            has_min = True
        if et in ('digits', 'analog'):
            has_min = True
        if et == 'progress' and e.get('source') in ('minutes', 'day', 'battery'):
            has_min = True
        if et == 'agents':
            has_agents = True
    if has_music:
        return 5
    if has_min:
        return 60
    if has_agents:
        return 3600
    return 86400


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
