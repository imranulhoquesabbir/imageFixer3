"""Standalone checks for textenhance.py (no GUI).  Run: python test_textenhance.py"""
import numpy as np
from PIL import Image, ImageDraw, ImageFilter

import textenhance as te


def _doc(size=(700, 400)):
    im = Image.new("RGB", size, (236, 236, 230))
    d = ImageDraw.Draw(im)
    for i in range(8):
        d.text((30, 20 + i * 42), "Sample text line %d  hello world" % i, fill=(70, 70, 80))
    d.text((30, 360), "AB+ 1234", fill=(200, 30, 30))
    return im.filter(ImageFilter.GaussianBlur(1.1))


def main():
    im = _doc()
    # 1. size
    assert te.enhance(im, 1, 2).size == im.size
    o = te.enhance(im, 2, 2)
    assert o.size == (im.size[0] * 2, im.size[1] * 2), o.size
    assert te.enhance(im, 1.5, 3).size == (1050, 600)
    # 2. writing gets darker, paper is not darkened, colour stays
    a = np.asarray(im.convert("L")).astype(float)
    b = np.asarray(te.enhance(im, 1, 2).convert("L")).astype(float)
    assert b.min() < a.min() - 15, (a.min(), b.min())
    assert abs(np.median(b) - np.median(a)) < 12, "paper must stay about the same"
    ca = np.asarray(im).astype(int)[355:385, 30:140]
    cb = np.asarray(te.enhance(im, 1, 2)).astype(int)[355:385, 30:140]
    ra, rb = (ca[..., 0] - ca[..., 1]).max(), (cb[..., 0] - cb[..., 1]).max()
    assert rb >= ra * 0.85 and rb > 60, ("red ink stays red", ra, rb)
    # 3. a selection changes only inside itself, and keeps the size
    m = Image.new("L", im.size, 0)
    ImageDraw.Draw(m).rectangle((20, 10, 330, 120), fill=255)
    s = te.enhance(im, 3, 3, mask=m)
    assert s.size == im.size
    diff = (np.abs(np.asarray(s).astype(int) - np.asarray(im).astype(int)).sum(2) > 0)
    ys, xs = np.nonzero(diff)
    assert xs.min() >= 20 and xs.max() <= 330 and ys.min() >= 10 and ys.max() <= 120, "outside the selection nothing changes"
    assert diff[10:120, 20:330].any()
    # 4. empty selection = unchanged
    z = te.enhance(im, 1, 2, mask=Image.new("L", im.size, 0))
    assert (np.asarray(z) == np.asarray(im)).all()
    # 5. tiles give the same picture as one piece
    one = np.asarray(te.enhance(im, 2, 2)).astype(int)
    old = (te.TILE, te.WORK_LIMIT)
    te.TILE, te.WORK_LIMIT = 200, 100_000
    try:
        tiled = np.asarray(te.enhance(im, 2, 2)).astype(int)
    finally:
        te.TILE, te.WORK_LIMIT = old
    dd = np.abs(one - tiled).max(2)
    assert dd.max() <= 16 and (dd > 6).mean() < 5e-4, "no seams between tiles (only tiny rounding differences allowed)"
    # 6. too big
    assert te.enhance_size((9000, 9000), 4) is None
    print("textenhance: all checks passed")


if __name__ == "__main__":
    main()
