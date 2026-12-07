"""Text enhance - make soft / jagged / faint writing clearer and darker, WITHOUT inventing anything.

No AI model: it only works with what is in the picture.
  1. a light clean of JPEG blocks / mosquito noise around the writing
  2. a bigger copy of the picture (Lanczos), so the strokes have room
  3. every stroke is stretched between its own local paper level and ink level ("local levels"), so faint or grey
     writing gets dark and the paper around it gets white; flat areas (photos, grain) are left alone
  4. a smooth S-curve makes the edge steep but keeps its soft anti-aliased pixels (this is what stops the letters
     from breaking up when they are printed)
  5. a gentle sharpen
Colour stays: red numbers stay red, blue ink stays blue.

Same-size mode (factor 1, or a selection): the work is done 2x bigger inside and then shrunk back, so the edges
come out smooth instead of stair-stepped.
"""
import os
import threading
from concurrent.futures import ThreadPoolExecutor

import cv2
import numpy as np
from PIL import Image

MAX_SIDE = 16000

# (local-levels strength, S-curve strength, sharpen amount, denoise strength, black point, ink deepening, ink contrast) per level
#   black point: how much of the dark end counts as "full ink" (blur never reaches the real ink level)
#   ink deepening: how much darker than its darkest pixel the writing may get (faint writing becomes dark)
#   ink contrast: strokes with less contrast than this (ghost writing showing through the paper) are NOT deepened
LEVELS = {
    1: (0.55, 0.35, 0.35, 0.0, 0.08, 0.10, 60.0),     # Light
    2: (0.80, 0.60, 0.60, 0.5, 0.16, 0.30, 42.0),     # Normal
    3: (1.00, 0.85, 0.90, 0.8, 0.24, 0.50, 26.0),     # Strong
}
LEVEL_NAMES = {1: "Light", 2: "Normal", 3: "Strong"}


_LUMA_M = np.array([[0.299, 0.587, 0.114]], np.float32)


def _luma(f):
    if f.dtype == np.float32 and f.ndim == 3 and f.flags.c_contiguous:
        return cv2.transform(f, _LUMA_M)                 # one fast pass instead of 5 numpy passes
    return f[..., 0] * 0.299 + f[..., 1] * 0.587 + f[..., 2] * 0.114


def _smooth(x):
    y = np.clip(x, 0.0, 1.0)
    z = y * -2.0
    z += 3.0
    z *= y
    z *= y
    return z                                             # y*y*(3-2y), without the big temporary arrays


def _denoise(rgb, k):
    """Removes JPEG blocking around letters; k 0..1. Edges are kept (bilateral)."""
    if k <= 0.0:
        return rgb
    d = 5 if k < 0.7 else 7
    return cv2.bilateralFilter(rgb, d, 14.0 + 20.0 * k, 3.0)


def _noise_level(lum):
    """Typical grain of the picture (0..255): detail below this is not writing."""
    sm = cv2.GaussianBlur(lum, (0, 0), 1.2)
    diff = np.abs(lum - sm)
    return float(np.median(diff)) * 1.4826 + 0.5


def _lowres(a, d):
    h, w = a.shape[:2]
    return cv2.resize(a, (max(1, w // d), max(1, h // d)), interpolation=cv2.INTER_AREA)


def _up(a, shape):
    return cv2.resize(a, (shape[1], shape[0]), interpolation=cv2.INTER_LINEAR)


def _local_levels(f, lum, win, strength, noise, ink_thr=40.0):
    """Stretch every stroke between the local paper level and the local ink level.
    Paper level = a SMOOTH background estimate (so no white halo appears around the letters);
    ink level = the darkest value near the pixel.  The smooth parts are computed on a small copy (fast)."""
    H, W = lum.shape
    k = max(3, int(win) | 1)
    rect = cv2.getStructuringElement(cv2.MORPH_RECT, (k, k))
    lo = _blur_far(cv2.erode(lum, rect), max(1.0, k * 0.35))
    lmax = cv2.dilate(lum, rect)
    local = lmax - lo
    # paper level: biggest values over a wide window, smoothed -> follows the light, ignores single letters
    d = max(1, k // 4)
    kb = max(3, (k * 3 // d) | 1)
    sm = _lowres(lum, d)
    hi = cv2.dilate(sm, cv2.getStructuringElement(cv2.MORPH_RECT, (kb, kb)))
    hi = _up(cv2.GaussianBlur(hi, (0, 0), kb * 0.5), (H, W))
    hi = np.maximum(hi, lo + 1.0)
    # only where there is real contrast (writing / lines): flat paper, photo and grain get weight 0
    w = _smooth((local - noise * 5.0) / (noise * 10.0 + 25.0))
    wi = _smooth((local - ink_thr) / (ink_thr * 0.8 + 10.0))      # 1 only where the stroke is real ink, not ghost writing
    ks = max(3, (k // d) | 1)
    krect = cv2.getStructuringElement(cv2.MORPH_RECT, (ks, ks))

    def spread(x):                                                  # the change fades out slowly (no visible ring)
        xs = cv2.GaussianBlur(cv2.dilate(_lowres(x, d), krect), (0, 0), max(1.0, k * 1.2 / d))
        return np.clip(_up(xs, (H, W)), 0.0, 1.0)
    w = spread(w) * strength
    wi = np.minimum(spread(wi), 1.0)
    span = np.maximum(hi - lo, 8.0)
    t = np.clip((lum - lo) / span, 0.0, 1.0)
    return t, lo, hi, w, wi, lmax


TILE = 1100                 # source pixels per tile side (big pictures are done in pieces: little memory, no freeze)
WORK_LIMIT = 14_000_000     # working pixels above which a picture is cut into tiles


def _tile_params(w0, h0, work_f):
    """Numbers that must be the SAME for every tile (so there are no seams): stroke size and window."""
    short = min(w0, h0) * work_f
    stroke = float(np.clip(short / 220.0, 2.0, 10.0))
    win = max(5, int(round(stroke * 5.0)))
    return stroke, win


def _blur_far(a, sigma):
    """Gaussian blur of a big sigma: done on a smaller copy (a wide blur has no fine detail to lose), then enlarged."""
    ds = int(np.clip(int(sigma / 2.5), 1, 4))
    if ds == 1:
        return cv2.GaussianBlur(a, (0, 0), sigma)
    h, w = a.shape[:2]
    small = cv2.resize(a, (max(1, w // ds), max(1, h // ds)), interpolation=cv2.INTER_AREA)
    small = cv2.GaussianBlur(small, (0, 0), sigma / ds)
    return cv2.resize(small, (w, h), interpolation=cv2.INTER_LINEAR)


def _enhance_tile(tile, work_f, out_size, level, stroke, win, noise):
    """One piece (uint8 RGB array) -> uint8 RGB array of out_size = (w, h)."""
    s_lv, s_curve, s_sharp, s_dn, s_bp, s_dk, s_thr = LEVELS.get(int(level), LEVELS[2])
    th, tw = tile.shape[:2]
    ww, wh = max(1, int(round(tw * work_f))), max(1, int(round(th * work_f)))
    den = _denoise(tile, s_dn)

    # a piece with nothing in it (blank paper, margin): the weight is 0 everywhere, so the picture does not change
    l0 = _luma(np.ascontiguousarray(den, dtype=np.float32))
    if float(l0.max() - l0.min()) <= noise * 4.0:
        if (tw, th) == tuple(out_size):
            return den
        return cv2.resize(den, tuple(out_size), interpolation=cv2.INTER_AREA if out_size[0] < tw else cv2.INTER_LANCZOS4)

    big = cv2.resize(den, (ww, wh), interpolation=cv2.INTER_LANCZOS4) if (ww, wh) != (tw, th) else den
    f = big.astype(np.float32)
    lum = _luma(f)

    t, lo, hi, w, wi, lmax = _local_levels(f, lum, win, s_lv, noise, s_thr)
    bp = s_bp * wi                                               # black point of real ink only
    t -= bp
    t /= (0.96 - bp)
    np.clip(t, 0.0, 1.0, out=t)
    # S-curve on the normalised value: steeper edge, still anti-aliased
    t2 = t + (_smooth(t) - t) * s_curve
    t2 += (_smooth(t2) - t2) * (s_curve * 0.5)
    ink = lo * (1.0 - s_dk * w * wi)                                # faint writing may get darker than it ever was
    new_lum = t2
    new_lum *= (hi - ink)
    new_lum += ink
    new_lum -= lum
    new_lum *= w
    new_lum += lum                                      # blend by the contrast weight

    # the same gain on every channel keeps the colour (red numbers stay red, blue ink stays blue)
    gain = np.where(lum > 1.0, new_lum / np.maximum(lum, 1.0), np.float32(1.0)).astype(np.float32)
    out = f * gain[..., None]
    np.clip(out, 0.0, 255.0, out=out)

    if s_sharp > 0:                                    # gentle sharpen, never of tiny grain
        d = out - _blur_far(out, max(0.8, stroke * 0.9))
        keep = _smooth((np.abs(_luma(d)) - noise * 0.8) / (noise * 2.0 + 4.0))
        d *= (keep * (0.9 * s_sharp))[..., None]
        out += d
        np.clip(out, 0.0, 255.0, out=out)

    # PAPER IS NEVER TOUCHED: a pixel that is (nearly) as light as the paper around it keeps its own value, and
    # nothing gets lighter than the local paper.  This is what stops white "brush" blobs / grey patches around writing.
    # paper level = the MEDIAN of the neighbourhood (paper is most of the area; JPEG ringing spikes and letters do not count)
    d = max(1, (win | 1) // 4)
    mk = max(3, (win * 2 // d) | 1)
    sm8 = np.clip(_lowres(lum, d), 0, 255).astype(np.uint8)
    pl = _up(cv2.medianBlur(sm8, mk).astype(np.float32), lum.shape)
    dv = np.maximum(pl - lum, 0.0)
    keep = (1.0 - _smooth((dv - (2.0 * noise + 3.0)) / (4.0 * noise + 8.0)))[..., None]
    out = f * keep + out * (1.0 - keep)
    ol = _luma(out)
    cap = np.maximum(pl, lum)
    out *= np.minimum(1.0, cap / np.maximum(ol, 1.0))[..., None]

    ow, oh = out_size
    if (out.shape[1], out.shape[0]) != (ow, oh):
        out = cv2.resize(out, (ow, oh), interpolation=cv2.INTER_AREA if ow < out.shape[1] else cv2.INTER_LANCZOS4)
    out += 0.5
    return np.clip(out, 0, 255).astype(np.uint8)


def _enhance_array(src, factor, level, progress=None):
    h0, w0 = src.shape[:2]
    nw, nh = int(round(w0 * factor)), int(round(h0 * factor))
    work_f = factor if factor > 1.0 else 2.0           # same size: 2x inside, shrunk back after
    if w0 * h0 * work_f * work_f > WORK_LIMIT * 4:     # huge: no 2x inside, still tiled
        work_f = max(1.0, factor)
    stroke, win = _tile_params(w0, h0, work_f)
    noise = _noise_level(_luma(src.astype(np.float32)))
    pad = int(np.ceil(win * 7 / work_f)) + 4           # overlap, in source pixels: the windows never see a tile edge
    G = max(1, (win | 1) // 4) * 4                     # tile starts sit on the grid of the small copies -> identical to one piece

    if w0 * h0 * work_f * work_f <= WORK_LIMIT:
        return _enhance_tile(src, work_f, (nw, nh), level, stroke, win, noise)

    out = np.zeros((nh, nw, 3), np.uint8)
    xs = list(range(0, w0, TILE))
    ys = list(range(0, h0, TILE))
    total = len(xs) * len(ys)
    R = lambda v: int(round(v * factor))
    lock = threading.Lock()
    done_n = [0]

    def one(y0, x0):
        y1, x1 = min(h0, y0 + TILE), min(w0, x0 + TILE)
        yp0, yp1 = max(0, (y0 - pad) // G * G), min(h0, y1 + pad)
        xp0, xp1 = max(0, (x0 - pad) // G * G), min(w0, x1 + pad)
        tile = src[yp0:yp1, xp0:xp1]
        osz = (R(xp1) - R(xp0), R(yp1) - R(yp0))
        res = _enhance_tile(tile, work_f, osz, level, stroke, win, noise)
        out[R(y0):R(y1), R(x0):R(x1)] = res[R(y0) - R(yp0):R(y1) - R(yp0), R(x0) - R(xp0):R(x1) - R(xp0)]
        with lock:
            done_n[0] += 1
            if progress:
                progress(0.1 + 0.8 * done_n[0] / total, "")

    # tiles do not depend on each other, so several run at once (numpy / OpenCV release the GIL).  2 - 3 at a time:
    # every tile needs a few hundred MB, so more would only fill the memory.
    cpu = os.cpu_count() or 1
    workers = 1 if cpu < 2 else (2 if cpu < 6 else 3)
    jobs = [(y0, x0) for y0 in ys for x0 in xs]
    if workers == 1 or len(jobs) == 1:
        for y0, x0 in jobs:
            one(y0, x0)
    else:
        cv2.setNumThreads(max(1, cpu // workers))        # do not let every tile start a full set of OpenCV threads
        try:
            with ThreadPoolExecutor(max_workers=workers) as ex:
                for fut in [ex.submit(one, y0, x0) for y0, x0 in jobs]:
                    fut.result()
        finally:
            cv2.setNumThreads(cpu)
    return out


def enhance(img, factor=1.0, level=2, mask=None, progress=None):
    """img: PIL RGB.  factor >= 1: new size (1 = same size).  level: 1 Light, 2 Normal, 3 Strong.
    mask: optional PIL 'L' mask (same size as img): only inside it the picture changes, size stays (factor is ignored).
    Returns a PIL RGB picture."""
    if img.mode != "RGB":
        img = img.convert("RGB")
    w0, h0 = img.size
    factor = max(1.0, float(factor))
    if mask is not None:
        factor = 1.0
    if enhance_size(img.size, factor) is None:
        raise ValueError("The picture would become too big (more than %d px on the long side)" % MAX_SIDE)
    src = np.asarray(img)

    if mask is not None:
        m = np.asarray(mask.convert("L"), dtype=np.float32) / 255.0
        ys, xs = np.nonzero(m > 0.01)
        if ys.size == 0:
            return img.copy()
        pad = 96                                       # context around the selection: the levels need to see paper
        y0, y1 = max(0, int(ys[0]) - pad), min(h0, int(ys[-1]) + 1 + pad)
        x0, x1 = max(0, int(xs.min()) - pad), min(w0, int(xs.max()) + 1 + pad)
        part = _enhance_array(np.ascontiguousarray(src[y0:y1, x0:x1]), 1.0, level, progress)
        mm = m[y0:y1, x0:x1, None]
        res = src.copy()
        res[y0:y1, x0:x1] = np.clip(src[y0:y1, x0:x1] * (1.0 - mm) + part * mm + 0.5, 0, 255).astype(np.uint8)
        return Image.fromarray(res, "RGB")

    return Image.fromarray(_enhance_array(src, factor, level, progress), "RGB")


def enhance_size(size, factor):
    """New size for a factor, or None when it would be too big."""
    w, h = size
    nw, nh = max(1, int(round(w * factor))), max(1, int(round(h * factor)))
    if max(nw, nh) > MAX_SIDE or nw * nh > Image.MAX_IMAGE_PIXELS * 0.8:
        return None
    return nw, nh
