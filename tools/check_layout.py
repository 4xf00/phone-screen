#!/usr/bin/env python3
"""Check a rendered layout (or all built-in presets & screen templates) for
geometry issues: ink outside the canvas, bad centring, and element overlaps.

Run:
  python3 tools/check_layout.py [layout.json]
  python3 tools/check_layout.py --presets
"""

import datetime
import json
import math
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from PIL import ImageChops
from renderer import layout as L
from renderer import presets as P
from renderer import render as R


def ink_bbox(img, bg_img):
    diff = ImageChops.difference(img, bg_img)
    return diff.getbbox()


def overlaps(a, b):
    """Return intersection area in px^2 when two rects overlap > 2px."""
    ax0, ay0, aw, ah = a
    bx0, by0, bw, bh = b
    ax1, ay1 = ax0 + aw, ay0 + ah
    bx1, by1 = bx0 + bw, by0 + bh
    ox = min(ax1, bx1) - max(ax0, bx0)
    oy = min(ay1, by1) - max(ay0, by0)
    if ox <= 2 or oy <= 2:
        return 0
    return int(ox * oy)


def rect_inside_ring(rect, ring_el):
    """True if all 4 corners of rect sit cleanly inside a ring's inner hole."""
    rx0, ry0, rw, rh = rect
    cx, cy = ring_el['x'], ring_el['y']
    inner_r = max(0.0, float(ring_el.get('radius', 180))
                  - float(ring_el.get('thickness', 12)) - 4.0)
    for px, py in ((rx0, ry0), (rx0 + rw, ry0),
                   (rx0, ry0 + rh), (rx0 + rw, ry0 + rh)):
        if math.hypot(px - cx, py - cy) > inner_r:
            return False
    return True


def check_layout(name, lay, ctx):
    lay = L.normalize(lay)
    problems = 0
    for s_idx, scr in enumerate(lay['screens']):
        scr_tag = '%s#%d:%s' % (name, s_idx + 1, scr.get('name', ''))
        for orient in ('portrait', 'landscape'):
            sec = scr[orient]
            W, H = L.canvas_size(orient)
            img = R.render(orient, lay, ctx, screen_index=s_idx)
            bg_img = R.render_background(
                W, H, sec.get('background', L.BG_DEFAULT),
                style=sec.get('background_style', 'solid'),
                bg_end_hex=sec.get('background_end'))
            bbox = ink_bbox(img, bg_img)
            print('[%s / %s] canvas %dx%d  ink bbox=%s'
                  % (scr_tag, orient, W, H, bbox))
            if bbox is None:
                print('  (nothing drawn)')
                continue
            x0, y0, x1, y1 = bbox
            if x0 < 0 or y0 < 0 or x1 > W or y1 > H:
                print('  !! ink outside the canvas')
                problems += 1
            if x1 - x0 >= W:
                print('  !! ink spans the full width')
                problems += 1

            boxes = R.element_boxes(orient, lay, ctx, screen_index=s_idx)
            by_id = {el['id']: el for el in sec['elements']}
            for b in boxes:
                el = by_id[b['id']]
                bx, by, bw, bh = b['box']
                print('  %-8s %-14s box=(%.1f, %.1f, %.1fx%.1f)'
                      % (b['type'], b['id'], bx, by, bw, bh))
                if bx < 0 or by < 0 or bx + bw > W or by + bh > H:
                    print('     !! element runs off the canvas')
                    problems += 1
                if (el.get('align', 'center') == 'center'
                        and b['type'] in ('digits', 'analog')):
                    if abs((bx + bw * 0.5) - el['x']) > 2.0:
                        print('     !! element is not centred on x=%s' % el['x'])
                        problems += 1

            for i in range(len(boxes)):
                for j in range(i + 1, len(boxes)):
                    bi, bj = boxes[i], boxes[j]
                    ei, ej = by_id[bi['id']], by_id[bj['id']]
                    if ei['type'] == 'progress' and ei.get('shape') == 'ring':
                        if rect_inside_ring(bj['box'], ei):
                            continue
                    if ej['type'] == 'progress' and ej.get('shape') == 'ring':
                        if rect_inside_ring(bi['box'], ej):
                            continue
                    area = overlaps(bi['box'], bj['box'])
                    if area:
                        print('  !! "%s" and "%s" overlap by %d px^2'
                              % (bi['id'], bj['id'], area))
                        problems += 1
    return problems


def main():
    ctx = {'now': datetime.datetime(2026, 12, 25, 18, 40, 24), 'battery': 82}
    total_problems = 0
    if len(sys.argv) > 1 and sys.argv[1] == '--presets':
        for p in P.PRESETS:
            total_problems += check_layout(p['id'], p['layout'], ctx)
        for t in P.SCREEN_TEMPLATES:
            if t['id'] == 'blank':
                continue
            total_problems += check_layout(
                'tpl-' + t['id'], {'screens': [t['screen']]}, ctx)
    else:
        path = sys.argv[1] if len(sys.argv) > 1 else os.path.join(
            ROOT, 'layouts', 'current.json')
        with open(path) as f:
            lay = json.load(f)
        total_problems += check_layout(os.path.basename(path), lay, ctx)

    print()
    print('OK' if total_problems == 0 else '%d problem(s)' % total_problems)
    return 0 if total_problems == 0 else 1


if __name__ == '__main__':
    sys.exit(main())
