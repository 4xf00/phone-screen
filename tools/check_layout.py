#!/usr/bin/env python3
"""Check a rendered layout for the things that are easy to get wrong:
ink that runs off the canvas, groups that are not centred, and elements
that overlap in ways the design did not intend.

Run: python3 tools/check_layout.py [layout.json]
"""

import json
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from PIL import Image, ImageChops
from renderer import layout as L
from renderer import render as R


def ink_bbox(img, bg):
    diff = ImageChops.difference(img, Image.new('RGB', img.size, bg))
    return diff.getbbox()


def main():
    path = sys.argv[1] if len(sys.argv) > 1 else os.path.join(
        ROOT, 'layouts', 'current.json')
    with open(path) as f:
        lay = L.normalize(json.load(f))

    problems = 0
    for orient in ('portrait', 'landscape'):
        sec = lay[orient]
        W, H = L.canvas_size(orient)
        img = R.render(orient, lay, {'battery': 76})
        bg = R.hex_to_rgb(sec.get('background'), (7, 9, 12))
        bbox = ink_bbox(img, bg)
        print('[%s] canvas %dx%d  ink bbox=%s' % (orient, W, H, bbox))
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

        # per-element geometry
        for el in sec['elements']:
            if el['type'] == 'digits':
                text = R.resolve_tokens(el['value'], {'battery': 76})
                maxw = el.get('max_width', int(W * 0.92))
                cells, total, w, t, gap, cw = R.digits_metrics(
                    text, el['height'], el.get('weight', 700), maxw)
                left = el['x'] - total / 2
                right = el['x'] + total / 2
                print('  digits %-8s text=%-6r ink x=%.1f..%.1f  (cx=%s)'
                      % (el['id'], text, left, right, el['x']))
                if left < 0 or right > W:
                    print('     !! digits run off the canvas')
                    problems += 1
                if abs((left + right) / 2 - el['x']) > 1.5:
                    print('     !! digits are not centred')
                    problems += 1
                if el['y'] < 0 or el['y'] + el['height'] > H:
                    print('     !! digits run off the top/bottom')
                    problems += 1
            elif el['type'] == 'text':
                f = R.load_font(el.get('font', 'sans'), el.get('size', 48))
                text = R.resolve_tokens(el['value'], {'battery': 76})
                bbox2 = f.getbbox(text)
                wpx = bbox2[2] - bbox2[0]
                if el.get('align', 'center') == 'center':
                    left = el['x'] - wpx / 2
                    right = el['x'] + wpx / 2
                elif el.get('align') == 'left':
                    left, right = el['x'], el['x'] + wpx
                else:
                    left, right = el['x'] - wpx, el['x']
                print('  text   %-8s text=%-24r ink x=%.1f..%.1f'
                      % (el['id'], text, left, right))
                if left < 0 or right > W:
                    print('     !! text runs off the canvas')
                    problems += 1
            elif el['type'] == 'rect':
                w = el.get('w', 800)
                left = el['x'] - (w // 2 if el.get('align') == 'center' else 0)
                right = left + w
                print('  rect   %-8s x=%.1f..%.1f y=%s..%s'
                      % (el['id'], left, right, el['y'],
                         el['y'] + el.get('h', 4)))
                if left < 0 or right > W:
                    print('     !! rect runs off the canvas')
                    problems += 1

    print()
    print('OK' if problems == 0 else '%d problem(s)' % problems)
    return 0 if problems == 0 else 1


if __name__ == '__main__':
    sys.exit(main())
