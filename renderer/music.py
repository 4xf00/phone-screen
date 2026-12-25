"""NetEase Cloud Music (ncm-cli + mpv) local IPC client for phoen-screen.

Zero external dependencies (stdlib only). Communicates directly with the
Unix domain sockets managed by ``ncm-cli`` and ``mpv`` so state reads and
play/pause/volume/seek controls finish in ~1-2 ms instead of paying the
~3 s Node.js CLI startup cost.

Slow track-switching commands (``next`` / ``prev``, which need API URL
resolution) run asynchronously in a background thread and increment
``version()`` when done so the display daemon refreshes immediately.
"""

import json
import os
import socket
import subprocess
import threading
import time

NCM_DIR = os.environ.get('PHOEN_NCM_DIR', '/root/.config/ncm-cli')
DAEMON_SOCK = os.path.join(NCM_DIR, 'player-daemon.sock')
MPV_SOCK = os.path.join(NCM_DIR, 'mpv.sock')
QUEUE_PATH = os.path.join(NCM_DIR, 'queue.json')
NCM_BIN = os.environ.get('PHOEN_NCM_BIN', '/usr/local/bin/ncm-cli')

_lock = threading.Lock()
_version = 0
_req_seq = 1
_optimistic = {}  # key -> (value, expire_ts)
_last_live = None


def version():
    """Monotonic counter bumped when async track actions complete."""
    with _lock:
        return _version


def _bump_version():
    global _version
    with _lock:
        _version += 1


def _next_req_id():
    global _req_seq
    with _lock:
        _req_seq += 1
        return _req_seq


def _set_opt(key, value, ttl=1.8):
    with _lock:
        _optimistic[key] = (value, time.time() + ttl)


def _clear_opt(*keys):
    with _lock:
        if not keys:
            _optimistic.clear()
        else:
            for k in keys:
                _optimistic.pop(k, None)


def _get_opt():
    now = time.time()
    out = {}
    with _lock:
        expired = []
        for k, (v, exp) in _optimistic.items():
            if now < exp:
                out[k] = v
            else:
                expired.append(k)
        for k in expired:
            _optimistic.pop(k, None)
    return out


def _daemon_rpc(payload, timeout=0.25):
    """Send one JSON-line request to ncm-cli player-daemon.sock."""
    if not os.path.exists(DAEMON_SOCK):
        return None
    s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    try:
        s.settimeout(timeout)
        s.connect(DAEMON_SOCK)
        s.sendall((json.dumps(payload, ensure_ascii=False) + '\n').encode('utf-8'))
        buf = b''
        deadline = time.time() + timeout
        while time.time() < deadline:
            chunk = s.recv(8192)
            if not chunk:
                break
            buf += chunk
            if b'\n' in buf:
                line = buf.split(b'\n', 1)[0].decode('utf-8', errors='replace').strip()
                if line:
                    try:
                        return json.loads(line)
                    except Exception:
                        return None
        if buf.strip():
            try:
                return json.loads(buf.decode('utf-8', errors='replace').strip())
            except Exception:
                return None
    except Exception:
        return None
    finally:
        try:
            s.close()
        except Exception:
            pass
    return None


def _mpv_pipeline(commands, timeout=0.22):
    """Send multiple mpv IPC commands over one Unix socket connection.

    ``commands`` is a list of command lists, e.g. ``[['get_property', 'pause']]``.
    Returns a list of decoded response dicts aligned with ``commands`` (or None
    per failed item). Ignores asynchronous mpv event notifications cleanly.
    """
    if not commands or not os.path.exists(MPV_SOCK):
        return [None] * len(commands)
    s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    ids = [_next_req_id() for _ in commands]
    results = {}
    try:
        s.settimeout(timeout)
        s.connect(MPV_SOCK)
        wire = ''.join(
            json.dumps({'command': cmd, 'request_id': rid}) + '\n'
            for cmd, rid in zip(commands, ids)
        ).encode('utf-8')
        s.sendall(wire)
        buf = b''
        deadline = time.time() + timeout
        while len(results) < len(ids) and time.time() < deadline:
            rem = max(0.02, deadline - time.time())
            s.settimeout(rem)
            try:
                chunk = s.recv(8192)
            except socket.timeout:
                break
            if not chunk:
                break
            buf += chunk
            while b'\n' in buf:
                raw_line, buf = buf.split(b'\n', 1)
                line = raw_line.decode('utf-8', errors='replace').strip()
                if not line:
                    continue
                try:
                    msg = json.loads(line)
                except Exception:
                    continue
                rid = msg.get('request_id')
                if rid in ids:
                    results[rid] = msg
    except Exception:
        pass
    finally:
        try:
            s.close()
        except Exception:
            pass
    return [results.get(rid) for rid in ids]


def _mpv_cmd(*args, timeout=0.22):
    res = _mpv_pipeline([list(args)], timeout=timeout)
    return res[0] if res else None


def _split_title(raw):
    """Split 'Song Title - Artist Name' into (track, artist)."""
    if not isinstance(raw, str):
        return '', ''
    txt = raw.strip()
    if not txt:
        return '', ''
    if ' - ' in txt:
        track, artist = txt.rsplit(' - ', 1)
        return track.strip(), artist.strip()
    return txt, ''


def _clean_queue_title(item, fallback_idx):
    if not isinstance(item, dict):
        return ''
    t = str(item.get('title') or '').strip()
    if not t:
        return 'Track #%d' % (fallback_idx + 1)
    # Ignore raw URLs or long opaque IDs
    if t.startswith('http://') or t.startswith('https://'):
        return 'Track #%d' % (fallback_idx + 1)
    return t


def _read_queue_file():
    try:
        with open(QUEUE_PATH) as f:
            data = json.load(f)
        if isinstance(data, dict):
            return data
    except Exception:
        pass
    return None


def sample_state():
    """Realistic preview state used on workstation when ncm-cli is not running."""
    return {
        'available': False,
        'demo': True,
        'status': 'playing',
        'track': '你知道我最害怕一个人天黑',
        'artist': '金海心',
        'title': '你知道我最害怕一个人天黑 - 金海心',
        'position': 96.0,
        'duration': 201.0,
        'volume': 78,
        'current_index': 2,
        'queue_len': 8,
        'mode': 'sequential',
        'up_next': [
            {'track': '晴天', 'artist': '周杰伦'},
            {'track': '红豆', 'artist': '王菲'},
            {'track': '后来', 'artist': '刘若英'},
        ],
        'hint': '',
    }


def is_available():
    return os.path.exists(DAEMON_SOCK) or os.path.exists(MPV_SOCK)


def get_music_state(allow_demo=True):
    """Return normalized playback state dict from ncm-cli + mpv sockets."""
    global _last_live
    if not is_available():
        if allow_demo:
            return sample_state()
        return {
            'available': False,
            'demo': False,
            'status': 'stopped',
            'track': '',
            'artist': '',
            'title': '',
            'position': 0.0,
            'duration': 0.0,
            'volume': 70,
            'current_index': -1,
            'queue_len': 0,
            'mode': 'sequential',
            'up_next': [],
            'hint': '',
        }

    # 1. Query player-daemon state & queue
    d_state_resp = _daemon_rpc({'command': 'getState'}, timeout=0.22)
    d_state = (d_state_resp or {}).get('state') if (d_state_resp or {}).get('ok') else None

    d_queue_resp = _daemon_rpc({'command': 'getQueue'}, timeout=0.22)
    d_queue = (d_queue_resp or {}).get('queue') if (d_queue_resp or {}).get('ok') else None
    if d_queue is None:
        d_queue = _read_queue_file()

    # 2. Pipeline mpv properties in a single <1ms socket call
    mpv_res = _mpv_pipeline([
        ['get_property', 'pause'],
        ['get_property', 'time-pos'],
        ['get_property', 'duration'],
        ['get_property', 'volume'],
        ['get_property', 'idle-active'],
    ], timeout=0.20)

    def _mval(idx):
        r = mpv_res[idx] if idx < len(mpv_res) else None
        if isinstance(r, dict) and r.get('error') == 'success':
            return r.get('data')
        return None

    m_pause = _mval(0)
    m_pos = _mval(1)
    m_dur = _mval(2)
    m_vol = _mval(3)
    m_idle = _mval(4)

    # 3. Queue items & up_next
    items = list((d_queue or {}).get('items') or [])
    cur_idx = int((d_queue or {}).get('currentIndex', -1) or -1)
    q_mode = str((d_queue or {}).get('mode') or 'sequential')
    q_len = len(items)

    raw_title = str((d_state or {}).get('title') or '').strip()
    if not raw_title and 0 <= cur_idx < q_len:
        raw_title = _clean_queue_title(items[cur_idx], cur_idx)
    track, artist = _split_title(raw_title)

    up_next = []
    if q_len > 0:
        start = cur_idx + 1 if cur_idx >= 0 else 0
        for off in range(3):
            idx = start + off
            if idx >= q_len:
                break
            t_str = _clean_queue_title(items[idx], idx)
            nt, na = _split_title(t_str)
            if nt:
                up_next.append({'track': nt, 'artist': na})

    # 4. Timing & volume
    pos = m_pos if m_pos is not None else (d_state or {}).get('timePos')
    dur = m_dur if m_dur is not None else (d_state or {}).get('duration')
    try:
        pos = max(0.0, float(pos or 0.0))
    except Exception:
        pos = 0.0
    try:
        dur = max(0.0, float(dur or 0.0))
    except Exception:
        dur = 0.0
    if dur > 0 and pos > dur:
        pos = dur

    try:
        vol = int(round(float(m_vol))) if m_vol is not None else 70
    except Exception:
        vol = 70
    vol = max(0, min(100, vol))

    # 5. Status resolution
    if m_idle is True and not (d_state or {}).get('isPlaying'):
        status = 'stopped'
    elif m_pause is True or (d_state or {}).get('isPaused'):
        status = 'paused'
    elif m_pause is False and m_idle is False:
        status = 'playing'
    elif (d_state or {}).get('isPlaying'):
        status = 'playing'
    else:
        status = 'stopped'

    state = {
        'available': True,
        'demo': False,
        'status': status,
        'track': track,
        'artist': artist,
        'title': raw_title,
        'position': pos,
        'duration': dur,
        'volume': vol,
        'current_index': cur_idx,
        'queue_len': q_len,
        'mode': q_mode,
        'up_next': up_next,
        'hint': '',
    }

    # Merge any active optimistic values from recent taps
    opt = _get_opt()
    if 'status' in opt:
        state['status'] = opt['status']
    if 'volume' in opt:
        state['volume'] = opt['volume']
    if 'position' in opt:
        state['position'] = opt['position']
    if 'hint' in opt:
        state['hint'] = opt['hint']

    _last_live = state
    return state


def _run_async_track_cmd(action):
    """Run next/prev/play in a background thread so UI never stalls."""
    try:
        # Try fast daemon socket first (if ncm-cli daemon supports it)
        resp = _daemon_rpc({'command': action}, timeout=3.0)
        if not (isinstance(resp, dict) and resp.get('ok')):
            # Fallback to ncm-cli CLI (handles NetEase URL fetch + queue advance)
            if os.path.exists(NCM_BIN):
                subprocess.run(
                    [NCM_BIN, action],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    timeout=15,
                )
    except Exception:
        pass
    finally:
        _clear_opt('hint', 'status', 'position')
        _bump_version()


def send_action(action, value=None):
    """Execute a touchscreen music control action without blocking the UI.

    Supported actions:
      * 'toggle'   - Play / Pause (instant via mpv IPC; resumes via daemon if idle)
      * 'next'     - Next track (async thread)
      * 'prev'     - Previous track (async thread)
      * 'vol_up'   - Volume +10 (instant via mpv IPC)
      * 'vol_down' - Volume -10 (instant via mpv IPC)
      * 'seek'     - Seek to fraction 0.0..1.0 (instant via mpv IPC)
    """
    if not is_available():
        return False

    if action == 'toggle':
        mpv_res = _mpv_pipeline([
            ['get_property', 'pause'],
            ['get_property', 'idle-active'],
        ], timeout=0.18)
        m_pause = (mpv_res[0] or {}).get('data') if (mpv_res[0] or {}).get('error') == 'success' else None
        m_idle = (mpv_res[1] or {}).get('data') if (mpv_res[1] or {}).get('error') == 'success' else None

        if m_idle is False and m_pause is not None:
            new_pause = not bool(m_pause)
            _mpv_cmd('set_property', 'pause', new_pause, timeout=0.18)
            _set_opt('status', 'paused' if new_pause else 'playing', ttl=1.6)
            return True

        # If mpv is idle/stopped, try resuming via daemon or CLI asynchronously
        _set_opt('hint', '正在恢复播放…', ttl=3.0)
        t = threading.Thread(target=_run_async_track_cmd, args=('resume',), daemon=True)
        t.start()
        return True

    if action in ('vol_up', 'vol_down'):
        step = 10 if action == 'vol_up' else -10
        cur_r = _mpv_cmd('get_property', 'volume', timeout=0.18)
        cur_v = None
        if isinstance(cur_r, dict) and cur_r.get('error') == 'success':
            try:
                cur_v = int(round(float(cur_r.get('data'))))
            except Exception:
                cur_v = None
        if cur_v is None:
            cur_v = (_last_live or {}).get('volume', 70)
        target = max(0, min(100, cur_v + step))
        _mpv_cmd('set_property', 'volume', target, timeout=0.18)
        _set_opt('volume', target, ttl=1.6)
        return True

    if action == 'seek':
        try:
            frac = max(0.0, min(1.0, float(value)))
        except Exception:
            return False
        _mpv_cmd('set_property', 'percent-pos', round(frac * 100.0, 2), timeout=0.18)
        dur = float((_last_live or {}).get('duration') or 0.0)
        if dur > 0:
            _set_opt('position', dur * frac, ttl=1.5)
        return True

    if action in ('next', 'prev'):
        hint = '切换下一首…' if action == 'next' else '切换上一首…'
        _set_opt('hint', hint, ttl=4.0)
        t = threading.Thread(target=_run_async_track_cmd, args=(action,), daemon=True)
        t.start()
        return True

    return False


def format_time(sec):
    try:
        s = max(0, int(round(float(sec or 0))))
    except Exception:
        s = 0
    m, s = divmod(s, 60)
    if m >= 60:
        h, m = divmod(m, 60)
        return '%d:%02d:%02d' % (h, m, s)
    return '%d:%02d' % (m, s)
