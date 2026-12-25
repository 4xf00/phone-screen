"""Zero-dependency weather fetcher & cache for phone-screen.

Uses Open-Meteo (no API key required) with in-memory + disk caching and
non-blocking background refresh so the device's 1Hz framebuffer loop never
stalls on network I/O.
"""

import datetime
import json
import os
import threading
import time
import urllib.parse
import urllib.request

CACHE_TTL = 900          # 15 minutes
FAIL_BACKOFF = 120       # 2 minutes before retrying after a failure
GEO_TTL = 86400          # 24 hours for IP geolocation cache
CACHE_FILE = '/tmp/phone-weather-cache.json'
GEO_FILE = '/tmp/phone-weather-geo.json'

DEFAULT_LOC = {'city': '上海', 'lat': 31.2304, 'lon': 121.4737}

# WMO weather interpretation codes -> (zh_label, en_label, icon_key)
WMO_INFO = {
    0: ('晴', 'Clear', 'sun'),
    1: ('大部晴朗', 'Mostly Clear', 'sun'),
    2: ('多云', 'Partly Cloudy', 'partly_cloudy'),
    3: ('阴', 'Overcast', 'cloud'),
    45: ('雾', 'Fog', 'fog'),
    48: ('冻雾', 'Rime Fog', 'fog'),
    51: ('毛毛雨', 'Light Drizzle', 'drizzle'),
    53: ('小毛毛雨', 'Drizzle', 'drizzle'),
    55: ('浓毛毛雨', 'Dense Drizzle', 'drizzle'),
    56: ('冻毛毛雨', 'Freezing Drizzle', 'drizzle'),
    57: ('强冻毛毛雨', 'Freezing Drizzle', 'drizzle'),
    61: ('小雨', 'Light Rain', 'rain'),
    63: ('中雨', 'Rain', 'rain'),
    65: ('大雨', 'Heavy Rain', 'heavy_rain'),
    66: ('冻雨', 'Freezing Rain', 'rain'),
    67: ('强冻雨', 'Heavy Freezing Rain', 'heavy_rain'),
    71: ('小雪', 'Light Snow', 'snow'),
    73: ('中雪', 'Snow', 'snow'),
    75: ('大雪', 'Heavy Snow', 'snow'),
    77: ('米雪', 'Snow Grains', 'snow'),
    80: ('小阵雨', 'Rain Showers', 'rain'),
    81: ('阵雨', 'Showers', 'rain'),
    82: ('强阵雨', 'Heavy Showers', 'heavy_rain'),
    85: ('阵雪', 'Snow Showers', 'snow'),
    86: ('强阵雪', 'Heavy Snow Showers', 'snow'),
    95: ('雷阵雨', 'Thunderstorm', 'thunder'),
    96: ('雷暴冰雹', 'T-Storm Hail', 'thunder'),
    99: ('强雷暴冰雹', 'Severe T-Storm', 'thunder'),
}

_lock = threading.Lock()
_mem_cache = {}          # key -> weather dict
_inflight = set()        # keys currently fetching in background
_last_fail = {}          # key -> timestamp
_geo_mem = None
_fetch_version = 0


def version():
    return _fetch_version


def weather_meta(code, is_day=1, lang='zh'):
    zh, en, icon = WMO_INFO.get(int(code or 0), ('多云', 'Cloudy', 'cloud'))
    if icon == 'sun' and not is_day:
        icon = 'moon'
    return (zh if lang == 'zh' else en), icon


def _http_json(url, timeout=6.0):
    req = urllib.request.Request(
        url, headers={'User-Agent': 'phone-screen/1.0'})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode('utf-8'))


def resolve_auto_location(timeout=4.0):
    """Best-effort IP geolocation cached for 24h."""
    global _geo_mem
    now = time.time()
    if _geo_mem and (now - _geo_mem.get('ts', 0)) < GEO_TTL:
        return _geo_mem

    if os.path.exists(GEO_FILE):
        try:
            data = json.load(open(GEO_FILE))
            if (now - data.get('ts', 0)) < GEO_TTL and 'lat' in data:
                _geo_mem = data
                return data
        except Exception:
            pass

    for url in (
        'https://get.geojs.io/v1/ip/geo.json',
        'https://ipwho.is/',
    ):
        try:
            j = _http_json(url, timeout=timeout)
            lat = float(j.get('latitude'))
            lon = float(j.get('longitude'))
            city = (j.get('city') or j.get('region') or '').strip()
            if not city:
                city = DEFAULT_LOC['city']
            out = {'city': city, 'lat': lat, 'lon': lon, 'ts': now}
            _geo_mem = out
            try:
                with open(GEO_FILE, 'w') as f:
                    json.dump(out, f, ensure_ascii=False)
            except Exception:
                pass
            return out
        except Exception:
            continue

    return dict(DEFAULT_LOC, ts=0)


def fetch_open_meteo(lat, lon, city='', timeout=6.0):
    qs = urllib.parse.urlencode({
        'latitude': '%.4f' % float(lat),
        'longitude': '%.4f' % float(lon),
        'current': ('temperature_2m,relative_humidity_2m,apparent_temperature,'
                    'weather_code,wind_speed_10m,is_day'),
        'daily': ('weather_code,temperature_2m_max,temperature_2m_min,'
                  'precipitation_probability_max'),
        'forecast_days': 7,
        'timezone': 'auto',
    })
    url = 'https://api.open-meteo.com/v1/forecast?' + qs
    j = _http_json(url, timeout=timeout)
    cur = j.get('current') or {}
    daily_raw = j.get('daily') or {}
    dates = daily_raw.get('time') or []
    codes = daily_raw.get('weather_code') or []
    tmaxs = daily_raw.get('temperature_2m_max') or []
    tmins = daily_raw.get('temperature_2m_min') or []
    precs = daily_raw.get('precipitation_probability_max') or []

    days = []
    for i in range(min(7, len(dates))):
        days.append({
            'date': dates[i],
            'code': int(codes[i]) if i < len(codes) and codes[i] is not None else 0,
            'tmax': float(tmaxs[i]) if i < len(tmaxs) and tmaxs[i] is not None else 0.0,
            'tmin': float(tmins[i]) if i < len(tmins) and tmins[i] is not None else 0.0,
            'precip': int(precs[i]) if i < len(precs) and precs[i] is not None else 0,
        })

    return {
        'city': city or DEFAULT_LOC['city'],
        'lat': float(lat),
        'lon': float(lon),
        'fetched_at': time.time(),
        'demo': False,
        'current': {
            'temp': float(cur.get('temperature_2m', 0.0)),
            'apparent': float(cur.get('apparent_temperature', cur.get('temperature_2m', 0.0))),
            'humidity': int(round(float(cur.get('relative_humidity_2m', 0)))),
            'wind': float(cur.get('wind_speed_10m', 0.0)),
            'code': int(cur.get('weather_code', 0)),
            'is_day': int(cur.get('is_day', 1)),
        },
        'daily': days,
    }


def sample_weather(city='上海', now=None):
    """Realistic offline fallback preview data."""
    base = (now or datetime.datetime.now()).date()
    pattern = [
        (2, 7.0, 15.0, 10),
        (0, 5.0, 16.0, 0),
        (1, 6.0, 17.0, 5),
        (61, 8.0, 13.0, 75),
        (63, 7.0, 12.0, 85),
        (2, 4.0, 13.0, 20),
        (0, 3.0, 14.0, 5),
    ]
    days = []
    for i, (code, tmin, tmax, precip) in enumerate(pattern):
        d = base + datetime.timedelta(days=i)
        days.append({
            'date': d.strftime('%Y-%m-%d'),
            'code': code,
            'tmin': tmin,
            'tmax': tmax,
            'precip': precip,
        })
    return {
        'city': city or DEFAULT_LOC['city'],
        'lat': DEFAULT_LOC['lat'],
        'lon': DEFAULT_LOC['lon'],
        'fetched_at': 0,
        'demo': True,
        'current': {
            'temp': 13.4,
            'apparent': 12.1,
            'humidity': 56,
            'wind': 10.8,
            'code': 2,
            'is_day': 1 if 6 <= (now.hour if now else 12) < 18 else 0,
        },
        'daily': days,
    }


def _load_disk_cache():
    if not os.path.exists(CACHE_FILE):
        return {}
    try:
        data = json.load(open(CACHE_FILE))
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def _save_disk_cache(store):
    try:
        tmp = CACHE_FILE + '.tmp'
        with open(tmp, 'w') as f:
            json.dump(store, f, ensure_ascii=False)
        os.replace(tmp, CACHE_FILE)
    except Exception:
        pass


def _cache_key(lat, lon, auto_loc):
    if auto_loc:
        return 'auto'
    return '%.3f,%.3f' % (float(lat), float(lon))


def _do_fetch(key, lat, lon, city, auto_loc, timeout=6.0):
    global _fetch_version
    try:
        if auto_loc:
            loc = resolve_auto_location(timeout=min(4.0, timeout))
            lat = loc['lat']
            lon = loc['lon']
            if not city or city in ('自动定位', 'Auto'):
                city = loc['city']
        data = fetch_open_meteo(lat, lon, city=city, timeout=timeout)
        with _lock:
            _mem_cache[key] = data
            _last_fail.pop(key, None)
            _fetch_version += 1
            store = _load_disk_cache()
            store[key] = data
            _save_disk_cache(store)
        return data
    except Exception:
        with _lock:
            _last_fail[key] = time.time()
        return None
    finally:
        with _lock:
            _inflight.discard(key)


def get_weather(cfg=None, now=None, blocking=False, allow_demo=True):
    """Return weather dict for a widget config or default location."""
    cfg = cfg or {}
    auto_loc = bool(cfg.get('auto_location', False))
    lat = cfg.get('lat')
    lon = cfg.get('lon')
    city = (cfg.get('city') or '').strip()
    if lat is None or lon is None:
        auto_loc = True
        lat = DEFAULT_LOC['lat']
        lon = DEFAULT_LOC['lon']
    key = _cache_key(lat, lon, auto_loc)

    t_now = time.time()
    cached = None
    need_fetch = False

    with _lock:
        cached = _mem_cache.get(key)
        if cached is None:
            disk = _load_disk_cache()
            if key in disk:
                cached = disk[key]
                _mem_cache[key] = cached
        if cached is None or (t_now - cached.get('fetched_at', 0)) >= CACHE_TTL:
            failed_at = _last_fail.get(key, 0)
            if (t_now - failed_at) >= FAIL_BACKOFF and key not in _inflight:
                need_fetch = True
                _inflight.add(key)

    if need_fetch:
        if blocking:
            fresh = _do_fetch(key, lat, lon, city, auto_loc, timeout=4.5)
            if fresh:
                cached = fresh
        else:
            th = threading.Thread(
                target=_do_fetch,
                args=(key, lat, lon, city, auto_loc, 6.0),
                daemon=True)
            th.start()

    if cached:
        # Respect explicit display city name if user typed a custom label
        if city and city not in ('自动定位', 'Auto') and cached.get('city') != city:
            out = dict(cached)
            out['city'] = city
            return out
        return cached

    if allow_demo:
        return sample_weather(city if city and city not in ('自动定位', 'Auto') else DEFAULT_LOC['city'], now=now)
    return None


def geocode_city(query, lang='zh', count=6):
    """Search cities via Open-Meteo Geocoding API (no API key needed)."""
    q = (query or '').strip()
    if not q:
        return []
    url = 'https://geocoding-api.open-meteo.com/v1/search?' + urllib.parse.urlencode({
        'name': q,
        'count': count,
        'language': 'zh' if lang == 'zh' else 'en',
        'format': 'json',
    })
    try:
        j = _http_json(url, timeout=6.0)
        out = []
        for item in (j.get('results') or []):
            out.append({
                'name': item.get('name', ''),
                'admin': item.get('admin1') or item.get('admin2') or '',
                'country': item.get('country') or '',
                'lat': round(float(item.get('latitude', 0.0)), 4),
                'lon': round(float(item.get('longitude', 0.0)), 4),
            })
        return out
    except Exception:
        return []
