"""Omarchy AI agent subscription & prepaid balance collector for phone-screen.

Data flow:
  * On the Omarchy workstation: reads ~/.local/state/omarchy/agents/usage/*.json
    directly (updated automatically by Omarchy's Agents plugin).
  * On the phone (vince): reads the compact snapshot synced to
    /etc/phone-screen/agents.json (cached in memory by file mtime).

Zero external Python dependencies; safe offline fallback included.
"""

import datetime
import glob
import json
import os
import time

SNAPSHOT_PATH = os.environ.get(
    'PHONE_AGENTS_SNAPSHOT', '/etc/phone-screen/agents.json')

USAGE_DIR = os.environ.get(
    'PHONE_AGENTS_USAGE_DIR',
    os.path.join(
        os.environ.get('XDG_STATE_HOME', os.path.expanduser('~/.local/state')),
        'omarchy', 'agents', 'usage'))

# Preferred display order for well-known agents
AGENT_ORDER = (
    'agy', 'claude', 'codex', 'minimax', 'cursor', 'copilot',
    'grok', 'deepseek', 'openrouter', 'kimi', 'qwen', 'zai',
    'devin', 'fireworks', 'vibe', 'synthetic', 'opencode', 'hermes',
)

# Tasteful brand accent colors (RGB tuples)
AGENT_COLORS = {
    'agy': (79, 156, 249),         # Gemini electric blue
    'claude': (232, 145, 90),      # Claude terracotta
    'codex': (79, 209, 165),       # Codex emerald
    'minimax': (255, 107, 139),    # MiniMax coral rose
    'grok': (212, 222, 236),       # Grok titanium
    'cursor': (126, 206, 255),     # Cursor ice blue
    'copilot': (142, 166, 255),    # Copilot indigo
    'deepseek': (94, 168, 255),    # DeepSeek sky
    'openrouter': (168, 139, 250), # OpenRouter violet
    'kimi': (100, 210, 230),
    'qwen': (138, 128, 255),
    'zai': (112, 224, 178),
    'fireworks': (255, 148, 82),
    'devin': (92, 225, 198),
}

CURRENCY_SYM = {
    'CNY': '¥',
    'RMB': '¥',
    'USD': '$',
    'EUR': '€',
    'GBP': '£',
    'JPY': '¥',
}

_snap_cache = {'path': None, 'mtime': -1.0, 'data': None}
_local_cache = {'ts': 0.0, 'data': None}


def brand_rgb(agent_id, fallback=(79, 156, 249)):
    return AGENT_COLORS.get(str(agent_id or '').lower(), fallback)


def _sort_key(item):
    aid = str(item.get('id') or '').lower()
    try:
        idx = AGENT_ORDER.index(aid)
    except ValueError:
        idx = 999
    # Put non-stale ahead of stale when priorities tie
    stale_pen = 1 if item.get('stale') else 0
    return (stale_pen, idx, item.get('name', ''))


def _short_limit_label(lim, lang='zh'):
    raw = str(lim.get('label') or lim.get('title') or '').strip()
    if lang != 'zh':
        return raw or 'Limit'
    low = raw.lower()
    if low in ('session (5-hour)', 'session (5h)', '5-hour', 'session'):
        return '5小时额度'
    if low in ('weekly (7-day)', 'weekly (7d)', '7-day', 'weekly'):
        return '周额度 (7天)'
    if 'claude/gpt' in low and 'week' in low:
        return 'Claude/GPT 周额度'
    if 'monthly' in low:
        return '月额度'
    if 'daily' in low:
        return '日额度'
    return raw or '额度'


def format_tokens(n):
    n = int(n or 0)
    if n >= 1_000_000_000:
        return '%.1fB' % (n / 1_000_000_000.0)
    if n >= 1_000_000:
        return '%.1fM' % (n / 1_000_000.0)
    if n >= 1_000:
        return '%.1fK' % (n / 1_000.0)
    return str(n)


def format_currency(val, currency='USD'):
    sym = CURRENCY_SYM.get(str(currency or 'USD').upper(), '')
    v = float(val or 0.0)
    if v >= 1000:
        return '%s%.0f' % (sym, v)
    return '%s%.2f' % (sym, v)


def format_reset(resets_at, now=None, lang='zh'):
    """Format ISO-8601 resetsAt timestamp into a compact countdown string."""
    if not resets_at or not isinstance(resets_at, str):
        return ''
    try:
        s = resets_at.strip()
        if s.endswith('Z'):
            s = s[:-1] + '+00:00'
        target = datetime.datetime.fromisoformat(s)
        if target.tzinfo is not None:
            ref = datetime.datetime.now(datetime.timezone.utc)
        else:
            ref = now or datetime.datetime.now()
        delta = int((target - ref).total_seconds())
    except Exception:
        return ''
    if delta <= 0:
        return '即将重置' if lang == 'zh' else 'resetting'
    days, rem = divmod(delta, 86400)
    hrs, rem = divmod(rem, 3600)
    mins = rem // 60
    if days > 0:
        span = '%dd %dh' % (days, hrs)
    elif hrs > 0:
        span = '%dh %dm' % (hrs, mins)
    else:
        span = '%dm' % max(1, mins)
    return (span + ' 后重置') if lang == 'zh' else ('in ' + span)


def collect_local(usage_dir=None):
    """Collect active subscription & prepaid records from Omarchy state dir."""
    udir = usage_dir or USAGE_DIR
    if not os.path.isdir(udir):
        return None
    files = sorted(glob.glob(os.path.join(udir, '*.json')))
    if not files:
        return None

    subs = []
    bals = []
    total_prompts = 0
    total_tokens = 0
    latest_ts = 0.0

    for path in files:
        try:
            with open(path) as f:
                rec = json.load(f)
        except Exception:
            continue
        if not isinstance(rec, dict):
            continue
        if not rec.get('ready'):
            continue

        aid = str(rec.get('id') or os.path.splitext(os.path.basename(path))[0])
        name = str(rec.get('name') or aid)
        tier = str(rec.get('tierLabel') or '').strip()
        stale = bool(rec.get('limitsStale', False))
        status = str(rec.get('usageStatusText') or '').strip()
        tp = int(rec.get('todayPrompts') or 0)
        tt = int(rec.get('todayTotalTokens') or 0)
        total_prompts += tp
        total_tokens += tt

        try:
            mt = os.path.getmtime(path)
            if mt > latest_ts:
                latest_ts = mt
        except OSError:
            pass

        raw_limits = rec.get('limits') or []
        clean_limits = []
        for lim in raw_limits:
            if not isinstance(lim, dict):
                continue
            try:
                pct = float(lim.get('percent', 0.0))
            except Exception:
                pct = 0.0
            pct = max(0.0, min(1.0, pct))
            clean_limits.append({
                'label': str(lim.get('label') or lim.get('title') or ''),
                'title': str(lim.get('title') or lim.get('label') or ''),
                'percent': round(pct, 4),
                'resets_at': str(lim.get('resetsAt') or ''),
            })

        raw_bal = rec.get('balance')
        bal_obj = None
        if isinstance(raw_bal, dict) and raw_bal.get('remaining') is not None:
            try:
                rem = float(raw_bal.get('remaining'))
                if rem >= 0:
                    bal_obj = {
                        'id': aid,
                        'name': name,
                        'tier': tier or 'Prepaid',
                        'remaining': round(rem, 4),
                        'funded': round(float(raw_bal.get('funded') or 0.0), 4),
                        'spent': round(float(raw_bal.get('spent') or 0.0), 4),
                        'currency': str(raw_bal.get('currency') or 'USD'),
                        'today_prompts': tp,
                        'today_tokens': tt,
                    }
            except Exception:
                bal_obj = None

        if clean_limits:
            subs.append({
                'id': aid,
                'name': name,
                'tier': tier,
                'stale': stale,
                'status': status,
                'limits': clean_limits,
                'today_prompts': tp,
                'today_tokens': tt,
            })
        elif bal_obj is not None:
            bals.append(bal_obj)

    subs.sort(key=_sort_key)
    bals.sort(key=_sort_key)

    return {
        'synced_at': int(latest_ts or time.time()),
        'demo': False,
        'today_prompts': total_prompts,
        'today_tokens': total_tokens,
        'subscriptions': subs,
        'balances': bals,
    }


def sample_snapshot(now=None):
    """Realistic fallback snapshot for offline/sandbox testing."""
    ref = now or datetime.datetime.now(datetime.timezone.utc)
    if ref.tzinfo is None:
        ref = ref.replace(tzinfo=datetime.timezone.utc)
    r5 = (ref + datetime.timedelta(hours=3, minutes=48)).isoformat()
    r7 = (ref + datetime.timedelta(days=5, hours=7)).isoformat()
    r3 = (ref + datetime.timedelta(days=3, hours=9)).isoformat()
    return {
        'synced_at': int(time.time()),
        'demo': True,
        'today_prompts': 17,
        'today_tokens': 28698432,
        'subscriptions': [
            {
                'id': 'agy', 'name': 'Gemini', 'tier': '', 'stale': False,
                'status': '', 'today_prompts': 17, 'today_tokens': 28698432,
                'limits': [
                    {'label': 'Session (5-hour)', 'title': 'Session', 'percent': 0.1807, 'resets_at': r5},
                    {'label': 'Weekly (7-day)', 'title': 'Weekly', 'percent': 0.1147, 'resets_at': r7},
                    {'label': 'Claude/GPT Weekly', 'title': 'Claude/GPT Weekly', 'percent': 0.50, 'resets_at': r3},
                ],
            },
            {
                'id': 'minimax', 'name': 'MiniMax', 'tier': 'Token Plan', 'stale': False,
                'status': '', 'today_prompts': 0, 'today_tokens': 0,
                'limits': [
                    {'label': 'Session (5-hour)', 'title': 'Session', 'percent': 0.67, 'resets_at': r5},
                    {'label': 'Weekly (7-day)', 'title': 'Weekly', 'percent': 0.36, 'resets_at': r7},
                ],
            },
            {
                'id': 'grok', 'name': 'Grok', 'tier': 'X Premium', 'stale': True,
                'status': 'Limits paused', 'today_prompts': 0, 'today_tokens': 0,
                'limits': [
                    {'label': 'Weekly', 'title': 'Weekly', 'percent': 0.0, 'resets_at': r5},
                ],
            },
        ],
        'balances': [
            {'id': 'deepseek', 'name': 'DeepSeek', 'tier': 'Prepaid',
             'remaining': 25.45, 'funded': 0.0, 'spent': 0.0, 'currency': 'CNY'},
            {'id': 'openrouter', 'name': 'OpenRouter', 'tier': 'Prepaid',
             'remaining': 9.99, 'funded': 10.0, 'spent': 0.01, 'currency': 'USD'},
        ],
    }


def _load_snapshot_file(path=None):
    p = path or SNAPSHOT_PATH
    if not os.path.exists(p):
        return None
    try:
        mt = os.path.getmtime(p)
        if _snap_cache['path'] == p and _snap_cache['mtime'] == mt and _snap_cache['data']:
            return _snap_cache['data']
        with open(p) as f:
            data = json.load(f)
        if isinstance(data, dict) and ('subscriptions' in data or 'balances' in data):
            _snap_cache['path'] = p
            _snap_cache['mtime'] = mt
            _snap_cache['data'] = data
            return data
    except Exception:
        return None
    return None


def get_agents_data(allow_demo=True, now=None):
    """Return latest Omarchy agent usage snapshot.

    Prefers live local Omarchy state dir (on workstation), falls back to
    synced snapshot file (on vince), then optional demo sample.
    """
    t = time.time()
    if os.path.isdir(USAGE_DIR):
        if _local_cache['data'] is not None and (t - _local_cache['ts']) < 15.0:
            return _local_cache['data']
        data = collect_local(USAGE_DIR)
        if data is not None:
            _local_cache['ts'] = t
            _local_cache['data'] = data
            return data

    snap = _load_snapshot_file(SNAPSHOT_PATH)
    if snap is not None:
        return snap

    if allow_demo:
        return sample_snapshot(now=now)
    return {
        'synced_at': 0, 'demo': False,
        'today_prompts': 0, 'today_tokens': 0,
        'subscriptions': [], 'balances': [],
    }
