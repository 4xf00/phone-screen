"""phoen-screen editor server.

Runs on the workstation. Serves the editor UI and two APIs:

  GET  /api/preview?orientation=portrait&layout=<urlencoded json>
       -> PNG rendered by the shared renderer (same code the device uses)
  POST /api/sync
       -> push the layout to vince over ssh and restart the service

The preview path deliberately reuses renderer/render.py, so the PNG in the
browser is produced by exactly the code that paints /dev/fb0.
"""

import json
import os
import subprocess
import sys
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

ROOT = os.path.dirname(os.path.abspath(__file__))
PROJECT = os.path.dirname(ROOT)
EDITOR_DIR = os.path.join(PROJECT, 'editor')
sys.path.insert(0, PROJECT)

from renderer import layout as L          # noqa: E402
from renderer import render as R          # noqa: E402

DEVICE = os.environ.get('PHOEN_DEVICE', 'vince')
REMOTE_LAYOUT = os.environ.get('PHOEN_REMOTE_LAYOUT',
                                '/etc/phoen-screen/layout.json')
REMOTE_SERVICE = os.environ.get('PHOEN_REMOTE_SERVICE', 'phoen-screen')
LOCAL_LAYOUT = os.path.join(PROJECT, 'layouts', 'current.json')


def _run(cmd, timeout=30):
    try:
        p = subprocess.run(cmd, shell=True, capture_output=True, text=True,
                           timeout=timeout)
        return p.returncode, p.stdout.strip(), p.stderr.strip()
    except subprocess.TimeoutExpired:
        return 124, '', 'timeout'


def ssh_push(layout):
    """Send the layout JSON to the device and restart its service."""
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
        timeout=30)
    return {'ok': rc == 0, 'raw': out, 'error': err}


def element_boxes(orientation, layout, ctx=None):
    """Bounding box of every element, computed with the renderer's own
    metrics so the editor overlay lines up with the artwork."""
    lay = L.normalize(layout)
    sec = lay.get(orientation) or {}
    W, H = L.canvas_size(orientation)
    ctx = dict(ctx or {})
    out = []
    for el in sec.get('elements', []):
        etype = el.get('type')
        box = None
        if etype == 'digits':
            text = R.resolve_tokens(el.get('value', ''), ctx)
            maxw = el.get('max_width', int(W * 0.92))
            cells, total, w, t, gap, cw = R.digits_metrics(
                text, el.get('height', 700), el.get('weight', 700), maxw)
            height = el.get('height', 700)
            if total > maxw:
                height = max(24, int(height * (maxw / float(total))))
            box = [el['x'] - total / 2, el['y'], total, height]
        elif etype == 'text':
            f = R.load_font(el.get('font', 'sans'), el.get('size', 48))
            bbox = f.getbbox(R.resolve_tokens(el.get('value', ''), ctx))
            wpx = bbox[2] - bbox[0]
            align = el.get('align', 'center')
            if align == 'center':
                x0 = el['x'] - wpx / 2
            elif align == 'left':
                x0 = el['x']
            else:
                x0 = el['x'] - wpx
            box = [x0, el['y'] - (bbox[3] - bbox[1]) / 2 - bbox[1], wpx,
                   bbox[3] - bbox[1]]
        elif etype == 'rect':
            w = el.get('w', 800)
            h = el.get('h', 4)
            x0 = el['x'] - (w // 2 if el.get('align', 'center') == 'center'
                            else 0)
            box = [x0, el['y'], w, h]
        if box:
            out.append({'id': el.get('id'), 'type': etype, 'box': box})
    return out


class Handler(BaseHTTPRequestHandler):
    server_version = 'phoen-screen'

    def log_message(self, fmt, *args):
        sys.stderr.write('%s - %s\n' % (self.address_string(), fmt % args))

    def _send(self, code, body, ctype='application/json'):
        if isinstance(body, str):
            body = body.encode()
        self.send_response(code)
        self.send_header('Content-Type', ctype)
        self.send_header('Content-Length', str(len(body)))
        self.send_header('Cache-Control', 'no-store')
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
        with open(full, 'rb') as f:
            self._send(200, f.read(), ctype)

    def do_GET(self):
        parsed = urllib.parse.urlparse(self.path)
        if parsed.path == '/api/preview':
            q = urllib.parse.parse_qs(parsed.query)
            orientation = (q.get('orientation') or ['portrait'])[0]
            raw = (q.get('layout') or ['{}'])[0]
            try:
                lay = L.normalize(json.loads(raw))
            except Exception as e:
                return self._send(400, json.dumps({'error': str(e)}))
            ctx = {'battery': 76}
            img = R.render(orientation, lay, ctx)
            from io import BytesIO
            buf = BytesIO()
            img.save(buf, format='PNG')
            payload = buf.getvalue()
            if (q.get('with_boxes') or [''])[0] in ('1', 'true'):
                # multipart-ish: PNG bytes then a JSON trailer
                boxes = element_boxes(orientation, lay, ctx)
                meta = json.dumps({'boxes': boxes}).encode()
                body = payload + b'\n' + meta
                ctype = 'application/octet-stream'
                return self._send(200, body, ctype)
            return self._send(200, payload, 'image/png')
        if parsed.path == '/api/status':
            return self._send(200, json.dumps(ssh_status()))
        if parsed.path == '/api/layout':
            if os.path.exists(LOCAL_LAYOUT):
                with open(LOCAL_LAYOUT) as f:
                    return self._send(200, f.read())
            return self._send(200, json.dumps(L.normalize({})))
        self._serve_static(parsed.path)

    def do_POST(self):
        length = int(self.headers.get('Content-Length') or 0)
        raw = self.rfile.read(length).decode('utf-8')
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
