#!/usr/bin/env python3
"""Verify that to_panel matches the rotation mapping of the original
vince-clock.py, for all four orientations.

The original drew straight into the framebuffer with this mapping
(logical space is 2160x1080 for rotations 1 and 3, else 1080x2160):

    ROT=0 -> panel = (lx, ly)
    ROT=1 -> panel = (W-1-ly, lx)
    ROT=2 -> panel = (W-1-lx, H-1-ly)
    ROT=3 -> panel = (ly, H-1-lx)

Run: python3 tools/test_rotation.py
"""

import os
import sys

import numpy as np
from PIL import Image

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from renderer import daemon as D  # noqa: E402
from renderer import render as R  # noqa: E402

W, H = 1080, 2160


def orig_panel(rot, lx, ly):
    if rot == 0:
        return (lx, ly)
    if rot == 1:
        return (W - 1 - ly, lx)
    if rot == 2:
        return (W - 1 - lx, H - 1 - ly)
    return (ly, H - 1 - lx)


def logical_size(rot):
    return (2160, 1080) if rot in (1, 3) else (1080, 2160)


def main():
    failures = 0
    for rot in (0, 1, 2, 3):
        LX, LY = logical_size(rot)
        pts = [(0, 0), (LX - 1, 0), (0, LY - 1), (LX - 1, LY - 1),
               (LX // 2, LY // 2), (100, 200), (LX - 100, LY - 200)]
        a = np.zeros((LY, LX, 3), np.uint8)
        for i, (lx, ly) in enumerate(pts):
            a[ly, lx] = (i + 1, i + 1, i + 1)
        out = R.to_panel(Image.fromarray(a), rot)
        if out.size != (W, H):
            print('ROT=%d  !! wrong output size %s' % (rot, out.size))
            failures += 1
            continue
        res = np.array(out)
        bad = 0
        for i, (lx, ly) in enumerate(pts):
            px, py = orig_panel(rot, lx, ly)
            if tuple(res[py, px][:3]) != (i + 1,) * 3:
                bad += 1
            inv_lx, inv_ly, inv_lw, inv_lh = D.panel_to_logical_xy(px, py, rot)
            if inv_lx != lx or inv_ly != ly or inv_lw != LX or inv_lh != LY:
                bad += 1
            inv_x2, inv_w2 = D.panel_to_logical_x(px, py, rot)
            if inv_x2 != lx or inv_w2 != LX:
                bad += 1
        status = 'OK' if bad == 0 else '%d MISMATCH' % bad
        print('ROT=%d  size=%s  mapping %s' % (rot, out.size, status))
        failures += bad
    print()
    print('OK' if failures == 0 else '%d failure(s)' % failures)
    return 0 if failures == 0 else 1


if __name__ == '__main__':
    sys.exit(main())
