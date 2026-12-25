"""phoen-screen editor server.

Runs on the workstation. Serves the editor UI and APIs:

  POST /api/preview      -> PNG (plus optional JSON bounding-box trailer)
  GET  /api/preview      -> PNG (legacy query-string preview)
  GET  /api/presets      -> curated clock face preset definitions
  GET  /api/preset-thumb -> cached thumbnail PNG of a preset
  GET  /api/layout       -> current layouts/current.json
  POST /api/save         -> write layouts/current.json locally
  POST /api/sync         -> save locally, push to vince over ssh, restart
  GET  /api/status       -> device service / brightness / lux

The preview path deliberately reuses renderer/render.py, so the PNG in the
browser is produced by exactly the code that paints /dev/fb0.
"""

import datetime
from io import BytesIO
import json
import os
import subprocess
import sys
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from PIL import Image

ROOT = os.path.dirname(os.path.abspath(__file__))
PROJECT = os.path.dirname(ROOT)
EDITOR_DIR = os.path.join(PROJECT, 'editor')
sys.path.insert(0, PROJECT)

from renderer import agents as AAPI     # noqa: E402
from renderer import layout as L          # noqa: E402
from renderer import presets as P         # noqa: E402
from renderer import render as R          # noqa: E402
from renderer import weather as WAPI      # noqa: E402

DEVICE = os.environ.get('PHOEN_DEVICE', 'vince')
REMOTE_LAYOUT = os.environ.get('PHOEN_REMOTE_LAYOUT',
                               '/etc/phoen-screen/layout.json')
REMOTE_AGENTS = os.environ.get('PHOEN_REMOTE_AGENTS',
                               '/etc/phoen-screen/agents.json')
REMOTE_SERVICE = os.environ.get('PHOEN_REMOTE_SERVICE', 'phoen-screen')
LOCAL_LAYOUT = os.path.join(PROJECT, 'layouts', 'current.json')

_thumb_cache = {}


def _run(cmd, timeout=30):
    try:
        p = subprocess.run(cmd, shell=True, capture_output=True, text=True,
                           timeout=timeout)
        return p.returncode, p.stdout.strip(), p.stderr.strip()
    except subprocess.TimeoutExpired:
        return 124, '', 'timeout'


def ssh_push_agents():
    """Push latest Omarchy agent quota snapshot to vince."""
    snap = AAPI.collect_local()
    if not snap:
        return 1, '', 'no local Omarchy agent usage'
    tmp = '/tmp/phoen-agents-push.json'
    with open(tmp, 'w') as f:
        json.dump(snap, f, ensure_ascii=False, indent=2)
    rc, out, err = _run(
        'scp -q %s %s:%s && ssh %s "mkdir -p $(dirname %s) && mv %s %s"'
        % (tmp, DEVICE, tmp, DEVICE, REMOTE_AGENTS, tmp, REMOTE_AGENTS),
        timeout=30)
    try:
        os.unlink(tmp)
    except OSError:
        pass
    return rc, out, err


def ssh_push(layout):
    """Send the layout JSON (and latest agent snapshot) to the device."""
    ssh_push_agents()
    payload = json.dumps(layout, ensure_ascii=False, indent=2)
    tmp = '/tmp/phoen-layout.json'
    with open(tmp, 'w') as f:
        f.write(payload)
    rc, out, err = _run(
        'scp -q %s %s:%s && ssh %s "mkdir -p $(dirname %s) && '
        'cat %s > %s && systemctl restart %s && '
        'systemctl is-active %s"' % (tmp, DEVICE, tmp, DEVICE, REMOTE_LAYOUT,
                                     tmp, REMOTE_LAYOUT, REMOTE_SERVICE,
                                     REMOTE_SERVICE),
        timeout=60)
    try:
        os.unlink(tmp)
    except OSError:
        pass
    return rc, out, err


def ssh_status():
    rc, out, err = _run(
        'ssh %s "systemctl is-active %s; cat /sys/class/backlight/backlight/'
        'brightness 2>/dev/null; cat /sys/bus/iio/devices/iio:device0/'
        'in_illuminance_input 2>/dev/null"' % (DEVICE, REMOTE_SERVICE),
        timeout=15)
    return {'ok': rc == 0, 'raw': out, 'error': err}


def _parse_preview_ctx(time_str=None, battery=None):
    now = datetime.datetime.now()
    if isinstance(time_str, str) and time_str.strip():
        s = time_str.strip()
        try:
            parts = [int(p) for p in s.split(':')]
            hh = max(0, min(23, parts[0]))
            mm = max(0, min(59, parts[1])) if len(parts) > 1 else 0
            ss = max(0, min(59, parts[2])) if len(parts) > 2 else 0
            now = now.replace(hour=hh, minute=mm, second=ss)
        except Exception:
            pass
    try:
        batt = int(battery) if battery is not None else 82
        batt = max(0, min(100, batt))
    except Exception:
        batt = 82
    return {'now': now, 'battery': batt, 'uptime': '4d 6h',
            'weather_blocking': True}


def _render_preview_response(orientation, lay, ctx, with_boxes, screen_index=None):
    img = R.render(orientation, lay, ctx, screen_index=screen_index)
    buf = BytesIO()
    img.save(buf, format='PNG', compress_level=1)
    payload = buf.getvalue()
    if with_boxes:
        boxes = R.element_boxes(orientation, lay, ctx, screen_index=screen_index)
        meta = json.dumps({'boxes': boxes}).encode()
        return payload + b'\n' + meta, 'application/octet-stream'
    return payload, 'image/png'


def _preset_thumb(preset_id, orientation):
    key = ('preset', preset_id, orientation)
    if key in _thumb_cache:
        return _thumb_cache[key]
    p = P.get_preset(preset_id)
    if not p:
        return None
    ctx = {
        'now': datetime.datetime(2026, 12, 25, 18, 8, 42),
        'battery': 82,
        'uptime': '4d 6h',
    }
    img = R.render(orientation, p['layout'], ctx, screen_index=0)
    target = (180, 360) if orientation == 'portrait' else (360, 180)
    thumb = img.resize(target, Image.LANCZOS)
    buf = BytesIO()
    thumb.save(buf, format='PNG', optimize=True)
    data = buf.getvalue()
    _thumb_cache[key] = data
    return data


def _template_thumb(tpl_id, orientation):
    key = ('tpl', tpl_id, orientation)
    if key in _thumb_cache:
        return _thumb_cache[key]
    t = P.get_screen_template(tpl_id)
    if not t:
        return None
    ctx = {
        'now': datetime.datetime(2026, 12, 25, 18, 40, 24),
        'battery': 82,
        'uptime': '4d 6h',
    }
    lay = {'screens': [t['screen']], 'active_screen': 0, 'page_indicator': False}
    img = R.render(orientation, lay, ctx, screen_index=0)
    target = (180, 360) if orientation == 'portrait' else (360, 180)
    thumb = img.resize(target, Image.LANCZOS)
    buf = BytesIO()
    thumb.save(buf, format='PNG', optimize=True)
    data = buf.getvalue()
    _thumb_cache[key] = data
    return data


def element_boxes(orientation, layout, ctx=None, screen_index=None):
    return R.element_boxes(orientation, layout, ctx, screen_index=screen_index)


class Handler(BaseHTTPRequestHandler):
    server_version = 'phoen-screen'

    def log_message(self, fmt, *args):
        sys.stderr.write('%s - %s\n' % (self.address_string(), fmt % args))

    def _send(self, code, body, ctype='application/json', cache='no-store'):
        if isinstance(body, str):
            body = body.encode()
        self.send_response(code)
        self.send_header('Content-Type', ctype)
        self.send_header('Content-Length', str(len(body)))
        self.send_header('Cache-Control', cache)
        self.end_headers()
        self.wfile.write(body)

    def _serve_static(self, path):
        rel = path.lstrip('/') or 'index.html'
        full = os.path.join(EDITOR_DIR, rel)
        if not os.path.abspath(full).startswith(EDITOR_DIR):
            return self._send(403, 'forbidden')
        if not os.path.exists(full) or os.path.isdir(full):
            return self._send(404, 'not found')
        ctype = 'text/html; charset=utf-8'
        if full.endswith('.js'):
            ctype = 'application/javascript; charset=utf-8'
        elif full.endswith('.css'):
            ctype = 'text/css; charset=utf-8'
        elif full.endswith('.svg'):
            ctype = 'image/svg+xml'
        with open(full, 'rb') as f:
            self._send(200, f.read(), ctype)

    def do_GET(self):
        parsed = urllib.parse.urlparse(self.path)
        if parsed.path == '/api/preview':
            q = urllib.parse.parse_qs(parsed.query)
            orientation = (q.get('orientation') or ['portrait'])[0]
            raw = (q.get('layout') or ['{}'])[0]
            scr = (q.get('screen') or [None])[0]
            try:
                lay = L.normalize(json.loads(raw))
                scr_idx = int(scr) if scr is not None else None
            except Exception as e:
                return self._send(400, json.dumps({'error': str(e)}))
            ctx = _parse_preview_ctx(
                (q.get('time') or [None])[0],
                (q.get('battery') or [None])[0])
            with_boxes = (q.get('with_boxes') or [''])[0] in ('1', 'true')
            body, ctype = _render_preview_response(
                orientation, lay, ctx, with_boxes, screen_index=scr_idx)
            return self._send(200, body, ctype)

        if parsed.path == '/api/presets':
            return self._send(200, json.dumps(P.PRESETS, ensure_ascii=False))

        if parsed.path == '/api/screen-templates':
            return self._send(200, json.dumps(P.SCREEN_TEMPLATES, ensure_ascii=False))

        if parsed.path == '/api/agents':
            snap = AAPI.get_agents_data()
            return self._send(200, json.dumps(snap, ensure_ascii=False))

        if parsed.path == '/api/geocode':
            q = urllib.parse.parse_qs(parsed.query)
            name = (q.get('q') or [''])[0]
            lang = (q.get('lang') or ['zh'])[0]
            res = WAPI.geocode_city(name, lang=lang)
            return self._send(200, json.dumps(res, ensure_ascii=False))

        if parsed.path == '/api/preset-thumb':
            q = urllib.parse.parse_qs(parsed.query)
            pid = (q.get('id') or [''])[0]
            orient = (q.get('orientation') or ['portrait'])[0]
            if orient not in ('portrait', 'landscape'):
                orient = 'portrait'
            data = _preset_thumb(pid, orient)
            if data is None:
                return self._send(404, json.dumps({'error': 'preset not found'}))
            return self._send(200, data, 'image/png', cache='max-age=3600')

        if parsed.path == '/api/template-thumb':
            q = urllib.parse.parse_qs(parsed.query)
            tid = (q.get('id') or [''])[0]
            orient = (q.get('orientation') or ['portrait'])[0]
            if orient not in ('portrait', 'landscape'):
                orient = 'portrait'
            data = _template_thumb(tid, orient)
            if data is None:
                return self._send(404, json.dumps({'error': 'template not found'}))
            return self._send(200, data, 'image/png', cache='max-age=3600')

        if parsed.path == '/api/status':
            return self._send(200, json.dumps(ssh_status()))

        if parsed.path == '/api/layout':
            if os.path.exists(LOCAL_LAYOUT):
                with open(LOCAL_LAYOUT) as f:
                    try:
                        return self._send(
                            200, json.dumps(L.normalize(json.load(f)),
                                            ensure_ascii=False))
                    except Exception:
                        pass
            return self._send(
                200, json.dumps(P.default_layout(), ensure_ascii=False))

        self._serve_static(parsed.path)

    def do_POST(self):
        length = int(self.headers.get('Content-Length') or 0)
        raw = self.rfile.read(length).decode('utf-8')

        if self.path == '/api/preview':
            try:
                req = json.loads(raw)
                orientation = req.get('orientation', 'portrait')
                lay = L.normalize(req.get('layout') or {})
                scr_idx = req.get('screen_index')
                if scr_idx is not None:
                    scr_idx = int(scr_idx)
                ctx = _parse_preview_ctx(req.get('time'), req.get('battery'))
                with_boxes = bool(req.get('with_boxes', True))
            except Exception as e:
                return self._send(400, json.dumps({'error': str(e)}))
            body, ctype = _render_preview_response(
                orientation, lay, ctx, with_boxes, screen_index=scr_idx)
            return self._send(200, body, ctype)

        if self.path == '/api/save':
            try:
                lay = L.normalize(json.loads(raw))
            except Exception as e:
                return self._send(400, json.dumps({'error': str(e)}))
            os.makedirs(os.path.dirname(LOCAL_LAYOUT), exist_ok=True)
            with open(LOCAL_LAYOUT, 'w') as f:
                json.dump(lay, f, ensure_ascii=False, indent=2)
            return self._send(200, json.dumps({'ok': True}))

        if self.path == '/api/sync-agents':
            rc, out, err = ssh_push_agents()
            return self._send(200 if rc == 0 else 500,
                              json.dumps({'ok': rc == 0, 'stderr': err}))

        if self.path == '/api/sync':
            try:
                lay = L.normalize(json.loads(raw))
            except Exception as e:
                return self._send(400, json.dumps({'error': str(e)}))
            os.makedirs(os.path.dirname(LOCAL_LAYOUT), exist_ok=True)
            with open(LOCAL_LAYOUT, 'w') as f:
                json.dump(lay, f, ensure_ascii=False, indent=2)
            rc, out, err = ssh_push(lay)
            return self._send(200 if rc == 0 else 500,
                              json.dumps({'ok': rc == 0, 'stdout': out,
                                          'stderr': err}))

        return self._send(404, 'not found')


def main():
    port = int(os.environ.get('PHOEN_PORT', '8787'))
    srv = ThreadingHTTPServer(('127.0.0.1', port), Handler)
    print('phoen-screen editor on http://127.0.0.1:%d' % port, flush=True)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == '__main__':
    main()
