"""The picture area: zoom, pan, eyedropper, rectangle crop and 4-point (perspective) crop."""
import math
import time

import numpy as np
from PySide6.QtCore import QPointF, QRect, QRectF, Qt, QTimer, Signal
from PySide6.QtGui import QBrush, QColor, QFont, QImage, QPainter, QPainterPath, QPen, QPolygonF, QTransform
from PySide6.QtWidgets import QAbstractSpinBox, QApplication, QComboBox, QLineEdit, QPlainTextEdit, QTextEdit, QWidget

import core
import nodecurve
import strokefix
from feedback import Effects, rotate_cursor
from jobs import run_background
from theme import copy_cursor, dropper_cursor, move_selection_cursor


def QApplication_shift():
    return bool(QApplication.keyboardModifiers() & Qt.KeyboardModifier.ShiftModifier)


def snap_straight(dx, dy):
    """Shift while dragging: the movement goes dead straight - sideways, up / down or exactly diagonal (whichever is closest)."""
    if not dx and not dy:
        return dx, dy
    a = round(math.atan2(dy, dx) / (math.pi / 4)) * (math.pi / 4)
    ux, uy = math.cos(a), math.sin(a)
    t = dx * ux + dy * uy
    return t * ux, t * uy


def np_to_qimage(arr):
    """uint8 (h, w, 3) -> QImage in the format the painter draws fastest (RGB32).  Safe to call in a worker thread."""
    arr = np.ascontiguousarray(arr)
    h, w = arr.shape[:2]
    return QImage(arr.data, w, h, w * 3, QImage.Format.Format_RGB888).convertToFormat(QImage.Format.Format_RGB32)


class ImageCanvas(QWidget):
    pickRequested = Signal(int, int)      # click position in picture pixels (eyedropper)
    zoomChanged = Signal(float)
    applyRequested = Signal()             # Enter while cropping
    cancelRequested = Signal()            # Esc while cropping / erasing
    eraseFinished = Signal(str, object)   # ('brush'|'rect'|'ellipse'|'lasso', points) in picture pixels
    sourcePicked = Signal(float, float)   # Alt + click: spot to copy from (clone)
    selectFinished = Signal(str, object, str)   # ('quick'|'rect'|'lasso'|'color', data, ''|'add'|'sub') preview pixels
    tfCopyChanged = Signal(bool)                 # Alt + drag inside Transform: True = a copy will be placed
    selectionMoved = Signal(int, int)           # the selection outline was dragged (dx, dy in preview pixels); the picture stays
    moveFinished = Signal(int, int, bool)       # dx, dy (preview pixels), True = copy (original stays)
    viewClicked = Signal(float, float)          # a plain click with the hand tool (select a picture layer there)
    tfCommitted = Signal()                      # a picture layer was moved / resized / rotated (mouse released)
    layerOutside = Signal(float, float)         # click outside the box of the selected picture layer
    layerEditRequested = Signal()               # double click on the selected picture layer
    layerCopyRequested = Signal()               # Alt + drag on the selected picture layer: a copy stays where it is
    contextRequested = Signal(float, float, object)   # plain right click (no drag): x, y in preview pixels, global screen point
    layerPressed = Signal(int, float, float, bool)   # press on a picture / text box with the Hand or Move tool (Ctrl + click in other tools): id, x, y, Alt held
    paintFinished = Signal(object)              # colour brush stroke: list of (x, y) in preview pixels

    VIEW, PICK, CROP, PERSP, ERASE, SELECT, MOVESEL, TRANSFORM, PAINT = 0, 1, 2, 3, 4, 5, 6, 7, 8
    HIT = 11
    MIN_CROP = 8.0

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setMouseTracking(True)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setMinimumSize(240, 240)
        self._img = None
        self.page_no_fn = None                              # () -> this picture's page number (set by the Card)
        self._bare = None                     # the page WITHOUT the layers (shown instead of _img while layers are drawn live)
        self._grp, self._grp_ref = [], None    # the other selected layers (move / resize / rotate together with the open box)
        self._live_on = False                 # show the bare page even when no layer is drawn live (all layers hidden / being moved)
        self._live = []                       # layers drawn live over it, at screen resolution: dicts img / pts / n
        self._live_small = {}
        self._src = None
        self._iw = 0
        self._ih = 0
        self.zoom = 1.0
        self.off = QPointF(0, 0)
        self._autofit = True
        self.mode = self.VIEW
        self._crop = QRectF()
        self._quad = []
        self._drag = None
        self._pan_last = None
        self._rc_press = None                 # right button went down here: a click without a drag opens the menu
        self._shift_flag = False              # Shift as seen by the last mouse / key event (more reliable than polling)
        self._snap_a = None                   # the straight direction chosen while Shift is held (stays steady, no flicker)
        self._view_press = None
        self.layer_probe = None                  # card gives a function (x, y, ctrl) -> id of the picture / text box there, or None
        self._hover = None
        self._erase = None                    # stroke / shape being drawn
        self.erase_shape = "brush"
        self.brush_prev = 20.0                # brush size in preview pixels
        self.clone_src = None                 # QPointF, spot to copy from
        self.paint_rgb = (255, 0, 0)          # colour brush: colour and opacity (only for the live preview of the stroke)
        self.paint_opacity = 1.0
        self.paint_smooth = 50                # 0..100: how much the stroke is smoothed
        self._hold_timer = QTimer(self)               # Color Brush: mouse held still 0.3 s -> show the cleaned result
        self._hold_timer.setSingleShot(True)
        self._hold_timer.setInterval(300)                # was 1 s: the shape now appears after a short pause
        self._hold_timer.timeout.connect(self._hold_fire)
        self._hold_pts = None                 # the cleaned stroke shown after the hold (None = not yet)
        self.paint_erase = False              # Color brush: the stroke brings the picture back (eraser of the paint)
        self.node_edit = False                # Color / Erase brush: after the stroke its nodes can be dragged before it is applied
        self._nodes = None                    # pending stroke: {'kind': 'paint'|'erase', 'nodes': [...], 'closed': bool}
        self._node_drag = None                # index of the node being dragged
        self._hold_anchor = None
        self.paint_snap = True                # a stroke close to a line / circle / triangle / rectangle becomes that shape
        self.clone_delta = None               # QPointF, offset source - destination
        self._msg = "Loading..."
        self._masks = {"sel": None, "hl": None}      # float masks (preview size): the selection / the hovered colour
        self._mver = {"sel": 0, "hl": 0}
        self._edge_cache = {}
        self.sel_visible = True
        self.sel_preview = False              # Color range preview: the selection shown as a white (selected) / black picture
        self._pv = None                       # (mask version, QImage) cache of that preview
        self._fillprev = None                 # Color tab: (rgb, opacity) = live preview of 'Fill selection', None = off
        self._fp_cache = None                 # (key, buffer, QImage) of that preview
        self._ring = None                     # Color range 'Near the click': (x, y, radius) in picture pixels, drawn as a circle
        self.select_shape = "quick"
        self.copy_mode = False
        self.quick_prev = 20.0                # quick-select brush size in preview pixels
        self._float = None                    # lifted pixels while moving a selection: (QImage, x, y)
        self._float_start = None
        self._float_d = (0, 0)
        self._phase = 0
        self._space = False
        self._tf = None                       # transform: dict(img, w, h, cx, cy, sx, sy, ang)
        self._tf_drag = None
        self.crop_shape = "rect"              # 'rect' | 'circle' | 'oval' | 'round': the shape the crop box will keep
        self.crop_radius = 0.22               # crop: how round the corners are (fraction of the shorter side, 0 = square)
        self.box_radius = 0.0                 # Box select / Box erase: the same for the box that is drawn (0 = square)
        self._scaled = None                   # (key, QImage): the picture shrunk with a proper filter (crisp text when zoomed out)
        self._scale_timer = QTimer(self)
        self._scale_timer.setSingleShot(True)
        self._scale_timer.setInterval(60)
        self._scale_timer.timeout.connect(self._make_scaled)
        self._scale_busy = False              # the crisp zoomed-out copy is being made in a worker thread
        self._selmove = None                  # dragging the selection outline: {'start': QPointF, 'd': (dx, dy)}
        self.sel_mode_name = "add"            # set by the card: the outline can be dragged in the modes 'new' and 'add'
        self._move_sel_cursor = move_selection_cursor()
        self._copy_cursor = copy_cursor()           # Alt held: arrow with a green '+'
        self._ants_timer = QTimer(self)
        self._ants_timer.setInterval(200)
        self._ants_timer.timeout.connect(self._tick)
        self._pick_cursor = dropper_cursor()
        self._rot_cursor = rotate_cursor()
        self.unit = 1.0                       # real picture pixels per preview pixel (set by the card): sizes in the HUD are real
        self._hud_on = False
        self.fx = Effects(self)               # toast, key chip, pulses, drag HUD, zoom badge (feedback.py)
        self.setCursor(Qt.CursorShape.OpenHandCursor)

    # ------------------------------------------------------------ content
    def set_message(self, text):
        self._img = None
        self._bare, self._live, self._live_on = None, [], False
        self._src = None
        self._iw = self._ih = 0
        self._msg = text
        self.update()

    def set_images(self, qimg, src):
        """New picture (or new size): show it fitted to the window."""
        self._img = qimg
        self._bare, self._live, self._live_on = None, [], False
        self._src = src
        self._iw, self._ih = qimg.width(), qimg.height()
        self._drag = None
        if self.mode in (self.CROP, self.PERSP, self.TRANSFORM):
            self.mode = self.VIEW
        self._tf = None
        self._autofit = True
        self._fit()
        self._update_cursor()

    def set_display(self, qimg, src=None, bare=None):
        """Same size, new pixels (slider moved): keep zoom and position.  bare = the page without its layers (the layers
        are then drawn live, see set_live); without it the picture is shown as it is."""
        self._img = qimg
        self._bare = bare
        if bare is None:
            self._live, self._live_on = [], False
        if src is not None:
            self._src = src
        self.update()

    # ------------------------------------------------------ marching ants
    def set_selection(self, mask):
        """The selection (persistent outline). None = nothing selected."""
        self._masks["sel"] = mask
        self._mver["sel"] += 1
        self._sync_ants()
        self.update()

    def set_highlight(self, mask):
        """Outline of the colour the mouse points at in the colour list."""
        self._masks["hl"] = mask
        self._mver["hl"] += 1
        self._sync_ants()
        self.update()

    def set_ring(self, ring):
        """The reach of 'Near the click' as a circle around the click, so moving its slider can be seen.  None = hide."""
        self._ring = ring
        self.update()

    def set_sel_preview(self, on):
        self.sel_preview = bool(on)
        self.update()

    def set_fill_preview(self, rgb, opacity):
        """Shows what 'Fill selection' would do (colour + opacity) over the selection, live.  rgb None = off."""
        new = None if rgb is None else (tuple(int(v) for v in rgb), max(0.0, min(1.0, float(opacity))))
        if new != self._fillprev:
            self._fillprev = new
            self.update()

    def _fill_preview_image(self):
        fp, m = self._fillprev, self._masks["sel"]
        if fp is None or m is None or m.shape[0] != self._ih or m.shape[1] != self._iw:
            return None
        key = (self._mver["sel"], self._iw, self._ih, fp)
        if self._fp_cache is None or self._fp_cache[0] != key:
            buf = np.empty((m.shape[0], m.shape[1], 4), dtype=np.uint8)
            buf[..., 0], buf[..., 1], buf[..., 2] = fp[0]
            buf[..., 3] = np.clip(m * (fp[1] * 255.0) + 0.5, 0, 255).astype(np.uint8)
            q = QImage(buf.data, buf.shape[1], buf.shape[0], buf.shape[1] * 4, QImage.Format.Format_RGBA8888)
            self._fp_cache = (key, buf, q)           # buf must live as long as q
        return self._fp_cache[2]

    def _preview_image(self):
        """The selection as a grey picture: white = selected, black = not, grey = partly.  None if there is no selection."""
        m = self._masks["sel"]
        if m is None or m.shape[0] != self._ih or m.shape[1] != self._iw:
            return None
        key = (self._mver["sel"], self._iw, self._ih)
        if self._pv is None or self._pv[0] != key:
            g = np.ascontiguousarray(np.clip(m * 255.0 + 0.5, 0, 255).astype(np.uint8))
            q = QImage(g.data, g.shape[1], g.shape[0], g.shape[1], QImage.Format.Format_Grayscale8).convertToFormat(
                QImage.Format.Format_RGB32)
            self._pv = (key, q)
        return self._pv[1]

    def selection_mask(self):
        return self._masks["sel"]

    def set_selection_visible(self, on):
        self.sel_visible = bool(on)
        self._sync_ants()
        self.update()

    def _sync_ants(self):
        if (self._masks["sel"] is not None or self._masks["hl"] is not None) and self.sel_visible:
            if not self._ants_timer.isActive():
                self._ants_timer.start()
        else:
            self._ants_timer.stop()

    def _tick(self):
        self._phase = (self._phase + 1) % 8
        r = None                                      # repaint only where the outline is, not the whole picture
        for name in ("sel", "hl"):
            hit = self._edge_cache.get(name)
            if self._masks[name] is not None and hit is not None and hit[1].size:
                b = QRect(int(hit[2].min()) - 2, int(hit[1].min()) - 2, int(hit[2].max() - hit[2].min()) + 5,
                          int(hit[1].max() - hit[1].min()) + 5)
                r = b if r is None else r.united(b)
        if self.mode in (self.CROP, self.PERSP, self.TRANSFORM) or r is None:
            self.update()
        else:
            self.update(r)

    def _edges(self, name):
        """Boundary pixels (in widget pixels) of a mask, recomputed only when the view or the mask changed."""
        m = self._masks[name]
        key = (self._mver[name], round(self.zoom, 4), round(self.off.x()), round(self.off.y()),
               self.width(), self.height())
        hit = self._edge_cache.get(name)
        if hit is not None and hit[0] == key:
            return hit[1], hit[2]
        w, h = self.width(), self.height()
        H, W = m.shape
        ix = ((np.arange(w) - self.off.x()) / self.zoom).astype(np.int64)
        iy = ((np.arange(h) - self.off.y()) / self.zoom).astype(np.int64)
        okx, oky = (ix >= 0) & (ix < W), (iy >= 0) & (iy < H)
        mm = np.zeros((h, w), dtype=bool)
        if okx.any() and oky.any():
            sub = m[np.clip(iy, 0, H - 1)][:, np.clip(ix, 0, W - 1)] > 0.5
            mm = sub & oky[:, None] & okx[None, :]
        inner = mm.copy()
        inner[1:-1, 1:-1] &= mm[:-2, 1:-1] & mm[2:, 1:-1] & mm[1:-1, :-2] & mm[1:-1, 2:]
        inner[0, :] = False
        inner[-1, :] = False
        inner[:, 0] = False
        inner[:, -1] = False
        ys, xs = np.nonzero(mm & ~inner)
        self._edge_cache[name] = (key, ys, xs)
        return ys, xs

    def _inside_selection(self, ip):
        m = self._masks.get("sel")
        if m is None:
            return False
        x, y = int(ip.x()), int(ip.y())
        return 0 <= y < m.shape[0] and 0 <= x < m.shape[1] and float(m[y, x]) > 0.5

    def _can_move_selection(self, mods, ip):
        """Photoshop: with a marquee / lasso tool, a press INSIDE the selection drags the outline (not the picture).
        Shift / Alt still start a new shape that is added / subtracted."""
        return (self.mode == self.SELECT and self.select_shape in ("rect", "ellipse", "lasso")
                and self.sel_mode_name in ("new", "add")
                and not (mods & (Qt.KeyboardModifier.ShiftModifier | Qt.KeyboardModifier.AltModifier))
                and self._inside_selection(ip))

    def _paint_ants(self, p, name, dark, light):
        if self._masks[name] is None:
            return
        ys, xs = self._edges(name)
        if ys.size == 0:
            return
        y0, y1, x0, x1 = int(ys.min()), int(ys.max()) + 1, int(xs.min()), int(xs.max()) + 1
        buf = np.zeros((y1 - y0, x1 - x0, 4), dtype=np.uint8)
        on = ((xs + ys + self._phase) // 4) % 2 == 0
        buf[ys - y0, xs - x0] = np.where(on[:, None], np.array(dark, np.uint8), np.array(light, np.uint8))
        img = QImage(buf.data, buf.shape[1], buf.shape[0], buf.shape[1] * 4, QImage.Format.Format_RGBA8888)
        if name == "sel" and self._selmove is not None:                  # the outline follows the mouse while it is dragged
            x0 += int(round(self._selmove["d"][0] * self.zoom))
            y0 += int(round(self._selmove["d"][1] * self.zoom))
        p.drawImage(x0, y0, img)                          # buf lives until this returns: no copy per frame

    def has_image(self):
        return self._img is not None

    # --------------------------------------------------------------- view
    def to_img(self, p):
        return QPointF((p.x() - self.off.x()) / self.zoom, (p.y() - self.off.y()) / self.zoom)

    def to_wid(self, p):
        return QPointF(p.x() * self.zoom + self.off.x(), p.y() * self.zoom + self.off.y())

    def _clamp(self):
        w, h = self.width(), self.height()
        iw, ih = self._iw * self.zoom, self._ih * self.zoom
        m = 60.0
        x, y = self.off.x(), self.off.y()
        x = (w - iw) / 2 if iw <= w else min(m, max(w - iw - m, x))
        y = (h - ih) / 2 if ih <= h else min(m, max(h - ih - m, y))
        self.off = QPointF(x, y)

    def _fit(self):
        if self._iw <= 0:
            self.update()
            return
        w, h = max(1, self.width()), max(1, self.height())
        z = min((w - 30) / self._iw, (h - 30) / self._ih)
        self.zoom = max(0.02, min(z, 4.0))
        self.off = QPointF((w - self._iw * self.zoom) / 2, (h - self._ih * self.zoom) / 2)
        self.zoomChanged.emit(self.zoom)
        self.update()

    def fit(self):
        self._autofit = True
        self._fit()
        if self._img is not None:
            self.fx.zoom_badge("Fit  %d%%" % round(self.zoom / max(self.unit, 1e-6) * 100.0))

    def _set_zoom(self, z, anchor=None):
        if self._iw <= 0:
            return
        z = max(0.02, min(z, 32.0))
        if anchor is None:
            anchor = QPointF(self.width() / 2, self.height() / 2)
        ip = self.to_img(anchor)
        self.zoom = z
        self.off = QPointF(anchor.x() - ip.x() * z, anchor.y() - ip.y() * z)
        self._autofit = False
        self._clamp()
        self.zoomChanged.emit(self.zoom)
        self.update()
        self.fx.zoom_badge("%d%%" % round(self.zoom / max(self.unit, 1e-6) * 100.0))

    def zoom_by(self, factor):
        self._set_zoom(self.zoom * factor)

    def zoom_to(self, z):
        self._set_zoom(z)

    def resizeEvent(self, e):
        super().resizeEvent(e)
        if self._autofit:
            self._fit()
        else:
            self._clamp()

    # --------------------------------------------------------------- mode
    def set_mode(self, m, shape=None):
        self._node_commit()                           # a stroke waiting for its nodes is applied first
        self.mode = m
        if shape is not None:
            self.select_shape = shape
        self._drag = None
        self._erase = None
        iw, ih = self._iw, self._ih
        if m != self.MOVESEL:
            self._float = None
        if m != self.TRANSFORM:
            self._tf = None
        if m == self.CROP and iw:
            self._crop = QRectF(iw * 0.05, ih * 0.05, iw * 0.9, ih * 0.9)
        if m == self.PERSP and iw:
            mx, my = iw * 0.08, ih * 0.08
            self._quad = [QPointF(mx, my), QPointF(iw - mx, my), QPointF(iw - mx, ih - my), QPointF(mx, ih - my)]
        self._update_cursor()
        self.setFocus()
        self.update()

    # ------------------------------------------------------------ transform
    # The transformed part is a net of points: 2x2 (the four corners) or, for Warp, 5x5 (corners, the middle of every
    # side AND the middle of the picture, so the middle can be bent too).
    WARP_N = 4
    def start_transform(self, img, x0, y0):
        """img = QImage (RGBA) of the selected pixels, placed at (x0, y0) in preview pixels."""
        w, h = img.width(), img.height()
        self._tf = {"img": img, "w": float(w), "h": float(h), "n": 1, "mode": "free",
                    "pts": [QPointF(x0, y0), QPointF(x0 + w, y0), QPointF(x0, y0 + h), QPointF(x0 + w, y0 + h)]}
        self._tf_drag = None
        self.mode = self.TRANSFORM
        self._update_cursor()
        self.setFocus()
        self.update()

    def start_layer_transform(self, img, pts, n):
        """Move / resize / rotate / bend a picture layer: img = QImage (RGBA), pts = its net in preview pixels."""
        self._tf = {"img": img, "w": float(img.width()), "h": float(img.height()), "n": n,
                    "mode": "warp" if n > 1 else "free", "layer": True, "pts": [QPointF(x, y) for x, y in pts]}
        self._tf_drag = None
        self.mode = self.TRANSFORM
        self._update_cursor()
        self.setFocus()
        self.update()

    def update_layer_transform(self, img, pts, n):
        """The open layer box got a new picture and new corners (a text box was edited): it stays open, no focus change."""
        if self._tf is None or not self._tf.get("layer"):
            return
        self._tf.update({"img": img, "w": float(img.width()), "h": float(img.height()), "n": n,
                         "mode": "warp" if n > 1 else "free", "pts": [QPointF(x, y) for x, y in pts]})
        self._tf_drag = None
        self.update()

    def set_tf_image(self, img):
        """A new picture for the box that is open (the background of a layer was changed)."""
        if self._tf is not None:
            self._tf["img"] = img
            self._tf["w"], self._tf["h"] = float(img.width()), float(img.height())
            self.update()

    # ---- Shift = dead straight, the same everywhere (layers, selection outline, selected pixels, crop box)
    def _note_mods(self, mods):
        self._shift_flag = bool(mods & Qt.KeyboardModifier.ShiftModifier)

    def _shift_on(self):
        return self._shift_flag or QApplication_shift()

    def _snap(self, dx, dy):
        """Shift held: the movement is forced to sideways / up-down / exact diagonal.  The direction is kept until the
        pointer clearly goes to another one, so the object does not jump between directions near the start point."""
        if not self._shift_on():
            self._snap_a = None
            return dx, dy
        if not dx and not dy:
            return dx, dy
        step = math.pi / 4
        ang = math.atan2(dy, dx)
        cur = self._snap_a
        if cur is not None and abs((ang - cur + math.pi) % (2 * math.pi) - math.pi) < step / 2 + 0.2:
            a = cur
        else:
            a = round(ang / step) * step
        self._snap_a = a
        ux, uy = math.cos(a), math.sin(a)
        t = dx * ux + dy * uy
        return t * ux, t * uy

    def _drag_to(self, pos):
        """Carries on a drag that moves something.  True = there was such a drag.  Also called when Shift is pressed or
        let go in the middle of a drag, so the picture follows at once (and the result is right when the mouse is released)."""
        if self._selmove is not None:
            ip = self.to_img(pos)
            a = self._selmove["start"]
            dx, dy = self._snap(ip.x() - a.x(), ip.y() - a.y())
            self._selmove["d"] = (int(round(dx)), int(round(dy)))
            self.update()
            return True
        if self._tf_drag is not None:
            self._tf_do(pos)
            return True
        if self._drag is not None:
            self._do_drag(pos)
            return True
        if self._float_start is not None:
            ip = self.to_img(pos)
            a = self._float_start[0]
            dx, dy = self._snap(ip.x() - a.x(), ip.y() - a.y())
            self._float_d = (int(round(dx)), int(round(dy)))
            self.update()
            return True
        return False

    def begin_layer_drag(self, x, y, alt=False):
        """The mouse is still down on a picture layer that was just selected: carry on as a drag (Alt = a copy stays)."""
        if self.mode != self.TRANSFORM or self._tf is None or not self._tf.get("layer"):
            return
        self._tf_push()
        if alt:
            self.layerCopyRequested.emit()
        self._tf_drag = self._tf_start("move", QPointF(x, y))

    def mouseDoubleClickEvent(self, e):
        if self.mode == self.TRANSFORM and self._tf is not None and self._tf.get("layer") \
                and e.button() == Qt.MouseButton.LeftButton and self._tf_hit(e.position()) == "move":
            self._tf_drag = None
            self.layerEditRequested.emit()
            return
        super().mouseDoubleClickEvent(e)

    def selection_pixels(self):
        """(QImage RGBA of the selected pixels, x0, y0) in preview pixels, or None."""
        m = self._masks["sel"]
        if m is None or self._src is None:
            return None
        ys, xs = np.nonzero(m > 0.5)
        if ys.size == 0:
            return None
        y0, y1, x0, x1 = int(ys.min()), int(ys.max()) + 1, int(xs.min()), int(xs.max()) + 1
        rgba = np.empty((y1 - y0, x1 - x0, 4), np.uint8)
        rgba[..., :3] = self._src[y0:y1, x0:x1]
        rgba[..., 3] = np.clip(m[y0:y1, x0:x1] * 255, 0, 255).astype(np.uint8)
        img = QImage(rgba.data, rgba.shape[1], rgba.shape[0], rgba.shape[1] * 4, QImage.Format.Format_RGBA8888).copy()
        return img, x0, y0

    def transform_copy(self):
        """True when the transform was started with Alt + drag: apply makes a copy (the old place is not erased)."""
        return bool(self._tf is not None and self._tf.get("copy"))

    def set_transform_copy(self, on):
        if self._tf is not None and not self._tf.get("layer"):
            self._tf["copy"] = bool(on)
            self.tfCopyChanged.emit(bool(on))

    def transform_params(self):
        """(points [(x, y) ...] row by row, n) in preview pixels."""
        t = self._tf
        return None if t is None else ([(p.x(), p.y()) for p in t["pts"]], t["n"])

    # --- the net: pts[i*(n+1)+j]
    def _corners(self):
        t = self._tf
        n = t["n"]
        p = t["pts"]
        return [p[0], p[n], p[(n + 1) * (n + 1) - 1], p[n * (n + 1)]]          # TL TR BR BL

    def _set_corners(self, c):
        t = self._tf
        t["pts"] = [QPointF(q) for q in (c[0], c[1], c[3], c[2])]
        t["n"] = 1

    def _tf_center(self):
        c = self._corners()
        return QPointF(sum(q.x() for q in c) / 4.0, sum(q.y() for q in c) / 4.0)

    def in_transform(self):
        return self.mode == self.TRANSFORM and self._tf is not None

    def _tf_push(self, coalesce=0.0):
        """Remember the net of points so Undo can go back step by step (coalesce: merge quick repeated changes)."""
        t = self._tf
        if t is None:
            return
        now = time.monotonic()
        if coalesce and now - t.get("hist_t", 0.0) < coalesce:
            t["hist_t"] = now
            return
        t["hist_t"] = now
        h = t.setdefault("hist", [])
        h.append(([QPointF(p) for p in t["pts"]], t["n"], t["mode"]))
        del h[:-80]

    def tf_undo(self):
        """One step back inside the running transform.  False = nothing left (the caller cancels the transform)."""
        t = self._tf
        if t is None or not t.get("hist"):
            return False
        pts, n, mode = t["hist"].pop()
        t["pts"], t["n"], t["mode"] = pts, n, mode
        self.update()
        return True

    def tf_mode_name(self):
        return None if self._tf is None else self._tf["mode"]

    def set_tf_mode(self, m):
        """'free' | 'skew' | 'distort' | 'perspective' | 'warp'"""
        t = self._tf
        if t is None:
            return
        if t["mode"] != m:
            self._tf_push()
        t["mode"] = m
        c = self._corners()
        if m == "warp" and t["n"] == 1:
            pts = []
            N = self.WARP_N
            for i in range(N + 1):
                v = i / float(N)
                l = QPointF(c[0].x() * (1 - v) + c[3].x() * v, c[0].y() * (1 - v) + c[3].y() * v)
                r = QPointF(c[1].x() * (1 - v) + c[2].x() * v, c[1].y() * (1 - v) + c[2].y() * v)
                for j in range(N + 1):
                    u = j / float(N)
                    pts.append(QPointF(l.x() * (1 - u) + r.x() * u, l.y() * (1 - u) + r.y() * u))
            t["pts"], t["n"] = pts, N
        elif m != "warp" and t["n"] > 1:
            self._set_corners(c)
        self.update()

    def tf_rotate(self, deg):
        t = self._tf
        if t is None:
            return
        self._tf_push()
        c = self._tf_center()
        a = math.radians(deg)
        ca, sa = math.cos(a), math.sin(a)
        t["pts"] = [QPointF(c.x() + (p.x() - c.x()) * ca - (p.y() - c.y()) * sa,
                            c.y() + (p.x() - c.x()) * sa + (p.y() - c.y()) * ca) for p in t["pts"]]
        self.update()
        self.fx.pulse("rotate", self._tf_bbox(), "pulse", 0.45)
        self.fx.info("rotate", "Rotated %g\u00b0" % abs(deg), "clockwise" if deg > 0 else "counter-clockwise")

    def tf_flip(self, horizontal):
        t = self._tf
        if t is None:
            return
        self._tf_push()
        n, c = t["n"], self._tf_center()
        old = t["pts"]
        new = []
        for i in range(n + 1):
            for j in range(n + 1):
                q = old[i * (n + 1) + (n - j)] if horizontal else old[(n - i) * (n + 1) + j]
                new.append(QPointF(q))
        # keep the picture itself in place: only the pixels are mirrored, so mirror the points' content
        t["pts"] = new
        self.update()
        self.fx.pulse("resize", self._tf_bbox(), "pulse", 0.45)
        self.fx.info("resize", "Flipped", "left \u2194 right" if horizontal else "top \u2195 bottom")

    def _tf_bbox(self):
        pts = self._tf["pts"]
        xs, ys = [q.x() for q in pts], [q.y() for q in pts]
        return QRectF(QPointF(min(xs), min(ys)), QPointF(max(xs), max(ys)))

    def tf_nudge(self, dx, dy):
        t = self._tf
        if t is None:
            return
        self._tf_push(coalesce=0.6)
        t["pts"] = [QPointF(p.x() + dx, p.y() + dy) for p in t["pts"]]
        self.update()

    def _tf_handles(self):
        """[(name, image point)] ; names: 'c0'..'c3' corners, 'e0'..'e3' edges (top, right, bottom, left),
        'p<index>' net points (warp), 'rot'."""
        t = self._tf
        out = []
        if t["n"] == 1:
            c = self._corners()
            for i in range(4):
                out.append(("c%d" % i, c[i]))
            for i in range(4):
                a, b = c[i], c[(i + 1) % 4]
                out.append(("e%d" % i, QPointF((a.x() + b.x()) / 2, (a.y() + b.y()) / 2)))
        else:
            for k, p in enumerate(t["pts"]):
                out.append(("p%d" % k, p))
        c = self._corners()
        mid = QPointF((c[0].x() + c[1].x()) / 2, (c[0].y() + c[1].y()) / 2)
        ctr = self._tf_center()
        wm = self.to_wid(mid)
        wc = self.to_wid(ctr)
        dx, dy = wm.x() - wc.x(), wm.y() - wc.y()
        d = math.hypot(dx, dy) or 1.0
        out.append(("rot", self.to_img(QPointF(wm.x() + dx / d * 34.0, wm.y() + dy / d * 34.0))))
        return out

    def _paint_warp_remap(self, p, t, wp, n):
        """Warp preview as one picture: cv2.remap through a smooth surface (the same code the final Apply uses), so the
        lines stay whole.  Returns False when it cannot (then the old piece-by-piece drawing is used)."""
        try:
            import cv2  # noqa: F401
            from PIL import Image as _PI
            dpr = self._dpr()
            xs = [q.x() for q in wp]; ys = [q.y() for q in wp]
            ext = max(max(xs) - min(xs), max(ys) - min(ys)) * dpr
            if not (ext > 4.0) or ext > 20000:
                return False
            img = t["img"]
            key = (img.cacheKey(), int(ext) // 16)
            pc = t.get("_pcache")
            if pc is None or pc[0] != key:
                qi = img.convertToFormat(QImage.Format.Format_RGBA8888)
                pil = _PI.frombuffer("RGBA", (qi.width(), qi.height()), bytes(qi.constBits()), "raw", "RGBA", qi.bytesPerLine(), 1)
                want = max(8, int(ext))
                if pil.width > want * 1.3:
                    pil = pil.resize((want, max(1, int(round(pil.height * want / pil.width)))), _PI.Resampling.LANCZOS)
                pc = (key, pil)
                t["_pcache"] = pc
            Wd, Hd = max(1, int(self.width() * dpr)), max(1, int(self.height() * dpr))
            grid = [(q.x() * dpr, q.y() * dpr) for q in wp]
            gk = (pc[0], Wd, Hd, tuple(grid))
            vc = t.get("_vcache")
            if vc is None or vc[0] != gk:
                layer = core.warp_layer(pc[1], (Wd, Hd), grid, n, 6)
                qimg = QImage(layer.tobytes(), Wd, Hd, Wd * 4, QImage.Format.Format_RGBA8888).copy()
                qimg.setDevicePixelRatio(dpr)
                vc = (gk, qimg)
                t["_vcache"] = vc
            p.drawImage(QPointF(0, 0), vc[1])
            return True
        except Exception:
            return False

    def _paint_transform(self, p):
        t = self._tf
        if t is None:
            return
        n = t["n"]
        w, h = t["w"], t["h"]
        wp = [self.to_wid(q) for q in t["pts"]]
        sh = getattr(t["img"], "_shadow", None)
        if sh and t.get("layer"):
            p.save()
            p.setRenderHint(QPainter.RenderHint.Antialiasing, False)
            self._paint_shadow(p, sh, wp[0], wp[n], wp[n * (n + 1)], wp[-1])
            p.restore()
        if n > 1 and self._paint_warp_remap(p, t, wp, n):
            pass                                          # Warp drawn as ONE picture (like Photoshop): no pieces, no seams
        else:
            dp, dn, ov = wp, n, 0.0
            if n > 1:                                         # Warp: smooth surface through the points (no broken lines)
                xs = [q.x() for q in wp]; ys = [q.y() for q in wp]
                cell = max(max(xs) - min(xs), max(ys) - min(ys)) / float(n)
                sub = int(min(6, max(2, math.ceil(cell / 24.0))))
                S = core.smooth_net([(q.x(), q.y()) for q in wp], n, sub)
                dp = [QPointF(float(x), float(y)) for row in S for x, y in row]
                dn, ov = n * sub, 0.5
            for i in range(dn):
                for j in range(dn):
                    sq = [QPointF(j * w / dn, i * h / dn), QPointF((j + 1) * w / dn, i * h / dn),
                          QPointF((j + 1) * w / dn, (i + 1) * h / dn), QPointF(j * w / dn, (i + 1) * h / dn)]
                    dq = [dp[i * (dn + 1) + j], dp[i * (dn + 1) + j + 1], dp[(i + 1) * (dn + 1) + j + 1], dp[(i + 1) * (dn + 1) + j]]
                    r = QRectF(QPointF(max(0.0, sq[0].x() - ov), max(0.0, sq[0].y() - ov)),
                               QPointF(min(w, sq[2].x() + ov), min(h, sq[2].y() + ov)))
                    p.save()
                    if n > 1:
                        # tiny piece: a plain affine fit through its 4 corners (no perspective divide, so a pulled
                        # point can never make a piece blow up or vanish)
                        A = np.array([[q.x(), q.y(), 1.0] for q in sq], np.float64)
                        try:
                            cx = np.linalg.lstsq(A, np.array([q.x() for q in dq], np.float64), rcond=None)[0]
                            cy = np.linalg.lstsq(A, np.array([q.y() for q in dq], np.float64), rcond=None)[0]
                        except np.linalg.LinAlgError:
                            p.restore()
                            continue
                        p.setTransform(QTransform(cx[0], cy[0], cx[1], cy[1], cx[2], cy[2]))
                    else:
                        try:
                            H = core.homography([(q.x(), q.y()) for q in sq], [(q.x(), q.y()) for q in dq])
                        except Exception:
                            p.restore()
                            continue
                        p.setTransform(QTransform(H[0, 0], H[1, 0], H[2, 0], H[0, 1], H[1, 1], H[2, 1], H[0, 2], H[1, 2], H[2, 2]))
                    p.drawImage(r, t["img"], r)
                    p.restore()
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.setPen(QPen(QColor(255, 255, 255), 1.4))
        if n > 1:                                         # the net
            for i in range(n + 1):
                p.drawPolyline(QPolygonF([wp[i * (n + 1) + j] for j in range(n + 1)]))
                p.drawPolyline(QPolygonF([wp[j * (n + 1) + i] for j in range(n + 1)]))
        else:
            p.drawPolygon(QPolygonF([self.to_wid(q) for q in self._corners()]))
        hs = self._tf_handles()
        wtop = self.to_wid(hs[-1][1])
        for name, ip in hs:
            w_ = self.to_wid(ip)
            if name == "rot":
                top = self.to_wid(QPointF((self._corners()[0].x() + self._corners()[1].x()) / 2,
                                          (self._corners()[0].y() + self._corners()[1].y()) / 2))
                p.setPen(QPen(QColor(255, 255, 255), 1.4))
                p.drawLine(top, w_)
                p.setPen(QPen(QColor("#4f46e5"), 1.5))
                p.setBrush(QBrush(QColor("white")))
                p.drawEllipse(w_, 7.0, 7.0)
            else:
                p.setPen(QPen(QColor("#4f46e5"), 1.5))
                p.setBrush(QBrush(QColor("#ffd24a") if name[0] == "p" else QColor("white")))
                p.drawRect(QRectF(w_.x() - 5, w_.y() - 5, 10, 10))

    def _tf_hit(self, pos):
        for name, ip in reversed(self._tf_handles()):
            w = self.to_wid(ip)
            if abs(pos.x() - w.x()) <= 10 and abs(pos.y() - w.y()) <= 10:
                return "rotate" if name == "rot" else name
        poly = QPolygonF(self._corners())
        if poly.containsPoint(self.to_img(pos), Qt.FillRule.OddEvenFill):
            return "move"
        return "outside" if self._tf.get("layer") else "rotate"

    def _tf_start(self, hit, ip):
        t = self._tf
        t["start"] = [QPointF(q) for q in t["pts"]]
        t["sc"] = self._tf_center()
        return ("move" if hit == "move" else "rotate" if hit == "rotate" else "handle", hit, QPointF(ip),
                math.degrees(math.atan2(ip.y() - t["sc"].y(), ip.x() - t["sc"].x())))

    def _tf_do(self, pos):
        t, d = self._tf, self._tf_drag
        ip = self.to_img(pos)
        st, c0 = t["start"], t["sc"]
        dx, dy = ip.x() - d[2].x(), ip.y() - d[2].y()
        n = t["n"]
        if d[0] == "move":
            dx, dy = self._snap(dx, dy)                      # Shift: the object moves dead straight
            t["pts"] = [QPointF(q.x() + dx, q.y() + dy) for q in st]
        elif d[0] == "rotate":
            a = math.radians(math.degrees(math.atan2(ip.y() - c0.y(), ip.x() - c0.x())) - d[3])
            ca, sa = math.cos(a), math.sin(a)
            t["pts"] = [QPointF(c0.x() + (q.x() - c0.x()) * ca - (q.y() - c0.y()) * sa,
                                c0.y() + (q.x() - c0.x()) * sa + (q.y() - c0.y()) * ca) for q in st]
        else:
            name, mode = d[1], t["mode"]
            if name[0] == "p":                                    # warp: one point of the net
                k = int(name[1:])
                t["pts"] = [QPointF(q) for q in st]
                t["pts"][k] = QPointF(st[k].x() + dx, st[k].y() + dy)
            else:
                self._tf_corner_edge(name, mode, st, c0, ip, dx, dy)
        self.update()

    def _tf_corner_edge(self, name, mode, st, c0, ip, dx, dy):
        t = self._tf
        S = [QPointF(q) for q in (st[0], st[1], st[3], st[2])]       # TL TR BR BL
        u = QPointF(S[1].x() - S[0].x(), S[1].y() - S[0].y())
        v = QPointF(S[3].x() - S[0].x(), S[3].y() - S[0].y())
        lu, lv = math.hypot(u.x(), u.y()) or 1.0, math.hypot(v.x(), v.y()) or 1.0
        u, v = QPointF(u.x() / lu, u.y() / lu), QPointF(v.x() / lv, v.y() / lv)
        N = [QPointF(q) for q in S]
        idx = int(name[1])
        if name[0] == "c":
            if mode in ("free", "skew"):                         # scale around the centre (Shift = keep the original ratio)
                r0 = math.hypot(S[idx].x() - c0.x(), S[idx].y() - c0.y()) or 1.0
                if not self._shift_on():
                    gx = (S[idx].x() - c0.x()) * u.x() + (S[idx].y() - c0.y()) * u.y()
                    gy = (S[idx].x() - c0.x()) * v.x() + (S[idx].y() - c0.y()) * v.y()
                    px = (ip.x() - c0.x()) * u.x() + (ip.y() - c0.y()) * u.y()
                    py = (ip.x() - c0.x()) * v.x() + (ip.y() - c0.y()) * v.y()
                    kx = max(0.02, px / gx) if abs(gx) > 1e-6 else 1.0
                    ky = max(0.02, py / gy) if abs(gy) > 1e-6 else 1.0
                    N = []
                    for q in S:
                        qx = (q.x() - c0.x()) * u.x() + (q.y() - c0.y()) * u.y()
                        qy = (q.x() - c0.x()) * v.x() + (q.y() - c0.y()) * v.y()
                        N.append(QPointF(c0.x() + u.x() * qx * kx + v.x() * qy * ky,
                                         c0.y() + u.y() * qx * kx + v.y() * qy * ky))
                else:
                    k = max(0.02, math.hypot(ip.x() - c0.x(), ip.y() - c0.y()) / r0)
                    N = [QPointF(c0.x() + (q.x() - c0.x()) * k, c0.y() + (q.y() - c0.y()) * k) for q in S]
            elif mode == "perspective":
                hn = {0: 1, 1: 0, 2: 3, 3: 2}[idx]               # same top / bottom edge
                vn = {0: 3, 3: 0, 1: 2, 2: 1}[idx]               # same left / right edge
                du = dx * u.x() + dy * u.y()
                dv = dx * v.x() + dy * v.y()
                N[idx] = QPointF(S[idx].x() + dx, S[idx].y() + dy)
                N[hn] = QPointF(S[hn].x() - du * u.x(), S[hn].y() - du * u.y())
                N[vn] = QPointF(S[vn].x() - dv * v.x(), S[vn].y() - dv * v.y())
            else:                                                # distort
                N[idx] = QPointF(S[idx].x() + dx, S[idx].y() + dy)
        else:                                                    # edge: 0 top, 1 right, 2 bottom, 3 left
            a, b = idx, (idx + 1) % 4
            horiz = idx in (0, 2)
            if mode == "skew":                                   # slide the edge along its own direction
                d = u if horiz else v
                k = dx * d.x() + dy * d.y()
                for i in (a, b):
                    N[i] = QPointF(S[i].x() + k * d.x(), S[i].y() + k * d.y())
            elif mode in ("distort", "perspective"):
                for i in (a, b):
                    N[i] = QPointF(S[i].x() + dx, S[i].y() + dy)
            else:                                                # free: stretch this side only
                nrm = v if horiz else u
                k = dx * nrm.x() + dy * nrm.y()
                for i in (a, b):
                    N[i] = QPointF(S[i].x() + k * nrm.x(), S[i].y() + k * nrm.y())
        t["pts"] = [N[0], N[1], N[3], N[2]]

    def set_crop_shape(self, shape):
        self.crop_shape = shape
        self.update()

    def set_crop_radius(self, r):
        self.crop_radius = max(0.0, min(0.5, float(r)))
        self.update()

    def set_box_radius(self, r):
        self.box_radius = max(0.0, min(0.5, float(r)))
        self.update()

    def _crop_shape_path(self, wr):
        """Outline (widget coordinates) of what the crop keeps: the box, or a circle / oval / rounded box inside it."""
        path = QPainterPath()
        sh = self.crop_shape
        if sh == "circle":
            side = min(wr.width(), wr.height())
            path.addEllipse(QRectF(wr.center().x() - side / 2, wr.center().y() - side / 2, side, side))
        elif sh == "oval":
            path.addEllipse(wr)
        elif sh == "round":
            r = self.crop_radius * min(wr.width(), wr.height())
            if r > 0.5:
                path.addRoundedRect(wr, r, r)
            else:
                path.addRect(wr)
        else:
            r = self.crop_radius * min(wr.width(), wr.height())
            if r > 0.5:                                        # a plain box with round corners (Crop, corners switched on)
                path.addRoundedRect(wr, r, r)
            else:
                path.addRect(wr)
        return path

    def crop_rect_img(self):
        r = self._crop
        return r.left(), r.top(), r.right(), r.bottom()

    def quad_img(self):
        return [(q.x(), q.y()) for q in self._quad]

    def set_quad(self, pts):
        """Put the 4 corner points of the Straighten tool somewhere (picture pixels of the on-screen copy)."""
        if len(pts) == 4:
            self._quad = [QPointF(float(x), float(y)) for x, y in pts]
            self.update()

    def set_quick_brush(self, size_prev):
        self.quick_prev = max(1.0, float(size_prev))
        self.update()

    def set_erase(self, shape):
        self.erase_shape = shape
        self._erase = None
        self.update()

    def set_brush(self, size_prev):
        self.brush_prev = max(1.0, float(size_prev))
        self.update()

    def set_paint(self, rgb, opacity, smooth=None, snap=None):
        self.paint_rgb = tuple(int(v) for v in rgb)
        self.paint_opacity = max(0.05, min(1.0, float(opacity)))
        if smooth is not None:
            self.paint_smooth = max(0, min(100, int(smooth)))
        if snap is not None:
            self.paint_snap = bool(snap)
        self.update()

    def set_clone(self, src, delta):
        self.clone_src = None if src is None else QPointF(src[0], src[1])
        self.clone_delta = None if delta is None else QPointF(delta[0], delta[1])
        self.update()

    # ------------------------------------------------ layers drawn live (sharp at any zoom)
    def set_bare(self, bare):
        """The page without its layers (None: the shown picture already has them baked in)."""
        self._bare = bare
        if bare is None:
            self._live, self._live_on = [], False
        self.update()

    def set_live(self, layers, active=False):
        """Layers to draw over the page at screen resolution: [{'img': QImage, 'pts': [(x, y) ...] in picture pixels, 'n': n}].
        Only used while the page without layers (set_bare) is known - else the baked picture is shown as before."""
        self._live = list(layers) if (self._bare is not None and layers) else []
        # active: every layer is hidden / is being moved by the Transform box -> `layers` is empty, but the page must still
        # be drawn WITHOUT its layers, else the baked picture shows them again at their old place (a ghost while dragging)
        self._live_on = self._bare is not None and (bool(layers) or bool(active))
        keep = {L["img"].cacheKey() for L in self._live}
        self._live_small = {k: v for k, v in self._live_small.items() if k[0] in keep}
        self.update()

    # ---- several selected layers (like pictures in Word): they all follow the box that is dragged
    def set_group(self, entries):
        """entries = [{'id', 'img' QImage, 'pts' [(x, y)] in preview pixels, 'n'}]: the selected layers besides the open box."""
        if self._tf_drag is not None:
            return
        self._grp = list(entries)
        t = self._tf
        self._grp_ref = [QPointF(q) for q in self._corners()] if (self._grp and t is not None and t.get("layer")) else None
        self.update()

    def _grp_mapped(self):
        if not self._grp or self._grp_ref is None or self._tf is None or not self._tf.get("layer"):
            return []
        try:
            H = core.homography([(q.x(), q.y()) for q in self._grp_ref], [(q.x(), q.y()) for q in self._corners()])
        except Exception:
            return []
        out = []
        for e in self._grp:
            pts = []
            for x, y in e["pts"]:
                d = H[2, 0] * x + H[2, 1] * y + H[2, 2]
                d = d if abs(d) > 1e-9 else 1e-9
                pts.append(QPointF((H[0, 0] * x + H[0, 1] * y + H[0, 2]) / d, (H[1, 0] * x + H[1, 1] * y + H[1, 2]) / d))
            out.append((e, pts))
        return out

    def group_params(self):
        """[(layer id, [(x, y) ...])] where the other selected layers are now (preview pixels)."""
        return [(e["id"], [(q.x(), q.y()) for q in pts]) for e, pts in self._grp_mapped()]

    def _paint_group(self, p):
        gm = self._grp_mapped()
        if not gm:
            return
        self._paint_live(p, [{"img": e["img"], "pts": [(q.x(), q.y()) for q in pts], "n": e["n"]} for e, pts in gm])

    def _paint_group_boxes(self, p):
        for e, pts in self._grp_mapped():
            n = e["n"]
            c = [self.to_wid(pts[0]), self.to_wid(pts[n]), self.to_wid(pts[-1]), self.to_wid(pts[n * (n + 1)])]
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.setPen(QPen(QColor(255, 255, 255), 1.4))
            p.drawPolygon(QPolygonF(c))
            p.setPen(QPen(QColor("#4f46e5"), 1.5))
            p.setBrush(QBrush(QColor("white")))
            marks = list(c) + [QPointF((c[i].x() + c[(i + 1) % 4].x()) / 2, (c[i].y() + c[(i + 1) % 4].y()) / 2) for i in range(4)]
            for m in marks:
                p.drawRect(QRectF(m.x() - 4, m.y() - 4, 8, 8))

    def _disp(self):
        return self._bare if (self._live_on and self._bare is not None) else self._img

    def _small(self, img, want):
        """The layer picture shrunk (area filter) to about the size it is shown at: thin strokes stay sharp."""
        key = (img.cacheKey(), int(want) // 6 * 6)
        hit = self._live_small.get(key)
        if hit is None:
            hit = img.scaledToWidth(max(1, key[1]), Qt.TransformationMode.SmoothTransformation)
            self._live_small[key] = hit
        return hit

    def _paint_shadow(self, p, sh, a, b, c, d):
        """Drop shadow of a layer, drawn BEFORE the layer.  sh = {img: blurred picture, pad, dist (fraction of the long
        side), ang (degrees)}.  a, b, c, d = the layer's corners on the widget (top-left, top-right, bottom-left, bottom-right)."""
        try:
            img, pad = sh["img"], int(sh["pad"])
            w, h = float(img.width()), float(img.height())
            ref = max(math.hypot(a.x() - b.x(), a.y() - b.y()), math.hypot(a.x() - c.x(), a.y() - c.y()),
                      math.hypot(c.x() - d.x(), c.y() - d.y()), math.hypot(b.x() - d.x(), b.y() - d.y()))
            off = float(sh["dist"]) * ref
            dx, dy = math.cos(math.radians(sh["ang"])) * off, math.sin(math.radians(sh["ang"])) * off
            sq = [(pad, pad), (w - pad, pad), (w - pad, h - pad), (pad, h - pad)]
            dq = [(a.x() + dx, a.y() + dy), (b.x() + dx, b.y() + dy), (d.x() + dx, d.y() + dy), (c.x() + dx, c.y() + dy)]
            H = core.homography(sq, dq)
            p.save()
            p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
            p.setTransform(QTransform(H[0, 0], H[1, 0], H[2, 0], H[0, 1], H[1, 1], H[2, 1], H[0, 2], H[1, 2], H[2, 2]))
            p.drawImage(QRectF(0, 0, w, h), img, QRectF(0, 0, w, h))
            p.restore()
        except Exception:
            pass

    def _paint_live(self, p, layers=None):
        p.save()
        p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, False)
        dpr = self._dpr()
        for L in (self._live if layers is None else layers):
            img, n = L["img"], L["n"]
            wp = [self.to_wid(QPointF(x, y)) for x, y in L["pts"]]
            a, b, c, d = wp[0], wp[n], wp[n * (n + 1)], wp[-1]
            sh = L.get("shadow") or getattr(img, "_shadow", None)
            if sh:
                self._paint_shadow(p, sh, a, b, c, d)
            tw = max(math.hypot(a.x() - b.x(), a.y() - b.y()), math.hypot(c.x() - d.x(), c.y() - d.y()))
            want = int(tw * dpr)
            if want >= 8 and img.width() > want * 1.3:
                img = self._small(img, want)
            w, h = float(img.width()), float(img.height())
            ov = 0.0
            if n > 1:                                    # Warp: a smooth surface through the points, drawn in many small pieces
                xs = [q.x() for q in wp]; ys = [q.y() for q in wp]
                cell = max(max(xs) - min(xs), max(ys) - min(ys)) / float(n)
                sub = int(min(6, max(2, math.ceil(cell / 24.0))))
                S = core.smooth_net([(q.x(), q.y()) for q in wp], n, sub)
                wp = [QPointF(float(x), float(y)) for row in S for x, y in row]
                n *= sub
                ov = 0.5                                  # pieces overlap by half a pixel: no hairline gaps
            for i in range(n):
                for j in range(n):
                    sq = [QPointF(j * w / n, i * h / n), QPointF((j + 1) * w / n, i * h / n),
                          QPointF((j + 1) * w / n, (i + 1) * h / n), QPointF(j * w / n, (i + 1) * h / n)]
                    dq = [wp[i * (n + 1) + j], wp[i * (n + 1) + j + 1], wp[(i + 1) * (n + 1) + j + 1], wp[(i + 1) * (n + 1) + j]]
                    try:
                        H = core.homography([(q.x(), q.y()) for q in sq], [(q.x(), q.y()) for q in dq])
                    except Exception:
                        continue
                    r = QRectF(QPointF(max(0.0, sq[0].x() - ov), max(0.0, sq[0].y() - ov)),
                               QPointF(min(w, sq[2].x() + ov), min(h, sq[2].y() + ov)))
                    p.save()
                    p.setTransform(QTransform(H[0, 0], H[1, 0], H[2, 0], H[0, 1], H[1, 1], H[2, 1], H[0, 2], H[1, 2], H[2, 2]))
                    p.drawImage(r, img, r)
                    p.restore()
        p.restore()

    # -------------------------------------------------------------- crisp zoom-out
    def _dpr(self):
        return max(1.0, float(self.devicePixelRatioF()))

    def _scaled_key(self):
        return (self._disp().cacheKey(), round(self.zoom, 4), round(self._dpr(), 2))

    def _scaled_ready(self):
        """The shrunk copy for the current zoom, or None (then the normal drawing is used and a better copy is made
        a moment later, in a worker thread, so the window never waits for it)."""
        if self._img is None or self.zoom >= 0.98:
            return None
        if self._scaled is not None and self._scaled[0] == self._scaled_key():
            return self._scaled[1]
        # NOT start() on every repaint: that restarted the timer again and again, so while anything animated
        # (zoom badge, toast, resize) the good copy was never made and every frame was a slow big-picture downscale.
        if not self._scale_timer.isActive() and not self._scale_busy:
            self._scale_timer.start()
        return None

    def _make_scaled(self):
        if self._img is None or self.zoom >= 0.98:
            self._scaled = None
            return
        if self._scale_busy:
            return
        dpr = self._dpr()
        w = max(1, int(round(self._iw * self.zoom * dpr)))
        h = max(1, int(round(self._ih * self.zoom * dpr)))
        key = self._scaled_key()
        if self._scaled is not None and self._scaled[0] == key:
            return
        src = self._disp()
        self._scale_busy = True

        def work(progress):                            # QImage.scaled is thread safe; the picture is only read
            s = src.scaled(w, h, Qt.AspectRatioMode.IgnoreAspectRatio, Qt.TransformationMode.SmoothTransformation)
            s.setDevicePixelRatio(dpr)
            return s

        def done(s):
            try:
                self._scale_busy = False
                if self._img is None:
                    return
                self._scaled = (key, s)
                self.update()
                if self.zoom < 0.98 and self._scaled_key() != key:      # the view moved meanwhile: make the next one
                    self._scale_timer.start()
            except RuntimeError:                       # the widget was deleted while the copy was being made
                pass

        def fail(msg):
            try:
                self._scale_busy = False
            except RuntimeError:
                pass
        run_background(work, done, fail)

    # -------------------------------------------------------------- paint
    def paintEvent(self, e):
        self._paint_main(e)
        if self._img is not None and self.page_no_fn is not None:
            p = QPainter(self)
            try:
                self._paint_page_number(p)
            finally:
                p.end()

    def _paint_page_number(self, p):
        """The page number of this picture (its place among the thumbnails), where it will be printed.
        The same setting as the Numbers tab / print screen. Only a preview: the picture itself is not changed."""
        try:
            n = self.page_no_fn()
            if not n:
                return
            from numpanel import NumStore
            spec = NumStore.get().spec()
            if not spec.on:
                return
            iw, ih = self._img.width(), self._img.height()
            if iw < 1 or ih < 1:
                return
            ppmm = iw / (297.0 if iw >= ih else 210.0)               # as printed on A4
            k = self.zoom * ppmm                                       # screen pixels per mm
            font = QFont()
            font.setFamilies(["Times New Roman", "Liberation Serif", "DejaVu Serif"])   # always Times New Roman (as printed)
            font.setStyleHint(QFont.StyleHint.Serif)
            font.setBold(spec.bold)
            font.setPixelSize(max(12, int(round(spec.size * 25.4 / 72 * k))))   # at least 12 px: still readable when zoomed out
            p.setFont(font)
            p.setRenderHint(QPainter.RenderHint.TextAntialiasing, True)
            text = str(spec.start - 1 + n)
            fm = p.fontMetrics()
            tr = fm.tightBoundingRect(text)
            x0, y0 = self.off.x(), self.off.y()
            W, H = iw * self.zoom, ih * self.zoom
            m = spec.margin * k
            if spec.align == "left":
                x = x0 + m
            elif spec.align == "right":
                x = x0 + W - m - tr.width()
            else:
                x = x0 + (W - tr.width()) / 2
            y = y0 + (m if spec.pos == "top" else H - m - tr.height())
            # a round badge behind the number (only on the screen; the print and the saved picture have the plain number)
            cx, cy = x + tr.width() / 2.0, y + tr.height() / 2.0
            r = max(tr.width(), tr.height()) / 2.0 + max(5.0, font.pixelSize() * 0.55)
            p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
            p.setBrush(QColor(255, 255, 255, 235))
            p.setPen(QPen(QColor(30, 41, 59, 200), 1.3))
            p.drawEllipse(QPointF(cx, cy), r, r)
            p.setPen(QColor(0, 0, 0))                                   # the number: plain black Times New Roman
            p.drawText(QPointF(x - tr.left(), y - tr.top()), text)
        except Exception:
            if not getattr(self, "_pn_logged", False):             # tell the log once, never break the drawing
                self._pn_logged = True
                try:
                    import traceback
                    from app import log_error
                    log_error("Page number preview failed:\n" + traceback.format_exc())
                except Exception:
                    pass

    def _paint_main(self, e):
        p = QPainter(self)
        p.fillRect(self.rect(), QColor("#0b0e13"))
        if self._img is None:
            p.setPen(QColor("#8d95a8"))
            p.drawText(QRectF(self.rect()), int(Qt.AlignmentFlag.AlignCenter), self._msg)
            return
        p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, self.zoom < 3.0)
        sm = self._scaled_ready()
        if sm is not None:                                  # zoomed out: the area-filtered copy, pixel-aligned = sharp text
            dpr = self._dpr()
            p.drawImage(QPointF(round(self.off.x() * dpr) / dpr, round(self.off.y() * dpr) / dpr), sm)
        else:
            p.save()
            p.translate(self.off)
            p.scale(self.zoom, self.zoom)
            p.drawImage(0, 0, self._disp())
            p.restore()
        if self._live:
            self._paint_live(p)
        if self._grp and self.mode == self.TRANSFORM:
            self._paint_group(p)
        pv = self._preview_image() if (self.sel_preview and self.mode == self.SELECT) else None
        if pv is not None:                                  # Color range preview: white = selected, black = not
            p.save()
            p.translate(self.off)
            p.scale(self.zoom, self.zoom)
            p.drawImage(0, 0, pv)
            p.restore()
        fpi = self._fill_preview_image() if (pv is None and self._float is None) else None
        if fpi is not None:                                 # live preview of the fill (colour + opacity) over the selection
            p.save()
            p.translate(self.off)
            p.scale(self.zoom, self.zoom)
            if self._selmove is not None:                   # the outline is being dragged: the colour goes with it
                p.translate(self._selmove["d"][0], self._selmove["d"][1])
            p.drawImage(0, 0, fpi)
            p.restore()
        if self._float is not None:
            self._paint_float(p)
        if pv is None and self.sel_visible and self.mode not in (self.CROP, self.PERSP, self.TRANSFORM):
            self._paint_ants(p, "sel", (0, 0, 0, 255), (255, 255, 255, 255))
            self._paint_ants(p, "hl", (20, 30, 120, 255), (160, 190, 255, 255))
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        if self.mode == self.TRANSFORM:
            self._paint_group_boxes(p)
            self._paint_transform(p)
        elif self.mode == self.CROP:
            self._paint_crop(p)
        elif self.mode == self.PERSP:
            self._paint_persp(p)
        elif self.mode == self.PICK:
            self._paint_loupe(p)
        elif self.mode == self.ERASE:
            self._paint_erase(p)
        elif self.mode == self.SELECT:
            self._paint_select(p)
            if self._ring is not None:
                self._paint_ring(p)
        elif self.mode == self.PAINT:
            self._paint_colorbrush(p)
        if self._nodes is not None:
            self._paint_nodes(p)
        self.fx.paint(p)
        self._paint_hud(p)

    # ---------------------------------------------------- live feedback while dragging
    def _hud_info(self):
        """(kind, text) for the chip that follows the mouse, or None.  Shows what the drag does, in real pixels."""
        u = self.unit
        mods = QApplication.keyboardModifiers()
        shift = bool(mods & Qt.KeyboardModifier.ShiftModifier)
        alt = bool(mods & Qt.KeyboardModifier.AltModifier)
        if self._selmove is not None:
            dx, dy = self._selmove["d"]
            return "move", "Move outline  %+d, %+d px" % (round(dx * u), round(dy * u))
        if self._float_start is not None:
            dx, dy = self._float_d
            copy = bool(self._float_start[1])
            return ("copy" if copy else "move"), "%s  %+d, %+d px" % ("Copy" if copy else "Move", round(dx * u), round(dy * u))
        if self._tf_drag is not None and self._tf is not None:
            return self._tf_hud()
        if self._drag is not None and self.mode == self.CROP and self._drag[0] in ("new", "move", "h") \
                and not self._crop.isNull():
            return "crop", "%d \u00d7 %d px" % (round(self._crop.width() * u), round(self._crop.height() * u))
        er = self._erase
        if er is not None and er["kind"] in ("rect", "ellipse") and len(er["pts"]) == 2:
            w = abs(er["pts"][0].x() - er["pts"][1].x()) * u
            h = abs(er["pts"][0].y() - er["pts"][1].y()) * u
            txt = "%d \u00d7 %d px" % (round(w), round(h))
            if self.mode == self.SELECT:
                mod = getattr(self, "_sel_mod", "")
                return "select", ("Add  " if mod == "add" else "Subtract  " if mod == "sub" else "") + txt
            return "erase", txt
        if self._hover is None or self._img is None:
            return None
        if self.mode == self.SELECT and shift:
            return "select", "Add to selection"
        if self.mode == self.SELECT and alt:
            return "select", "Take out of selection"
        if self.mode == self.MOVESEL and (alt or self.copy_mode):
            return "copy", "Copy: the original stays"
        if self.mode == self.ERASE and alt:
            return "copy", "Click the spot to copy from"
        if self.mode == self.TRANSFORM and alt:
            return "copy", "Drag to place a copy"
        if shift and self.mode in (self.MOVESEL, self.TRANSFORM):
            return "move", "Dead straight"
        return None

    def _tf_hud(self):
        t, d, u = self._tf, self._tf_drag, self.unit
        pre = "Copy  " if t.get("copy") else ""
        c = self._corners()
        if d[0] == "move":
            ctr, s0 = self._tf_center(), t["sc"]
            return ("copy" if t.get("copy") else "move"), "%sMove  %+d, %+d px" % (
                pre, round((ctr.x() - s0.x()) * u), round((ctr.y() - s0.y()) * u))
        if d[0] == "rotate":
            st, n = t["start"], t["n"]
            a0 = math.atan2(st[n].y() - st[0].y(), st[n].x() - st[0].x())
            a1 = math.atan2(c[1].y() - c[0].y(), c[1].x() - c[0].x())
            deg = (math.degrees(a1 - a0) + 180.0) % 360.0 - 180.0
            return "rotate", "%sRotate  %+.1f\u00b0" % (pre, deg)
        mode = t.get("mode")
        if mode == "warp":
            return "resize", "Bend"
        if mode in ("skew", "distort", "perspective"):
            return "resize", mode.capitalize()
        w = math.hypot(c[1].x() - c[0].x(), c[1].y() - c[0].y())
        h = math.hypot(c[3].x() - c[0].x(), c[3].y() - c[0].y())
        sx, sy = w / max(t["w"], 1e-6) * 100.0, h / max(t["h"], 1e-6) * 100.0
        pct = "  (%d%%)" % round(sx) if abs(sx - sy) < 1.0 else ""
        return "resize", "%sResize  %d \u00d7 %d px%s" % (pre, round(w * u), round(h * u), pct)

    def _paint_hud(self, p):
        info = self._hud_info() if self._hover is not None else None
        self._hud_on = info is not None
        if info is None:
            self.fx.hud_off()
            return
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        self.fx.hud(p, self._hover, info[0], info[1], QRectF(self.rect()))

    def _pulse_tf(self, kind):
        t = self._tf
        if t is None or not t.get("start"):
            return
        moved = any(abs(a.x() - b.x()) + abs(a.y() - b.y()) > 0.5 for a, b in zip(t["pts"], t["start"]))
        if moved:
            self.fx.pulse({"move": "move", "rotate": "rotate"}.get(kind, "resize"), self._tf_bbox(), "pulse", 0.5)

    def _tf_cursor(self, pos):
        C = Qt.CursorShape
        if self._tf is None:
            return C.SizeAllCursor
        if self._tf_drag is not None:
            hit = self._tf_drag[1]
        elif pos is not None and self._img is not None:
            hit = self._tf_hit(pos)
        else:
            return C.SizeAllCursor
        if hit in ("rotate", "rot"):
            return self._rot_cursor
        if hit == "outside":
            return C.ArrowCursor
        if hit == "move":
            alt = bool(QApplication.keyboardModifiers() & Qt.KeyboardModifier.AltModifier)
            return self._copy_cursor if (alt or self._tf.get("copy")) else C.SizeAllCursor
        return {"c0": C.SizeFDiagCursor, "c2": C.SizeFDiagCursor, "c1": C.SizeBDiagCursor, "c3": C.SizeBDiagCursor,
                "e0": C.SizeVerCursor, "e2": C.SizeVerCursor, "e1": C.SizeHorCursor,
                "e3": C.SizeHorCursor}.get(hit, C.PointingHandCursor)

    def _paint_float(self, p):
        img, x, y = self._float
        dx, dy = self._float_d
        copy = bool(self._float_start and self._float_start[1])
        col = QColor("#a78bfa") if copy else QColor("#60a5fa")
        w, h = img.width() * self.zoom, img.height() * self.zoom
        tl, o = self.to_wid(QPointF(x + dx, y + dy)), self.to_wid(QPointF(x, y))
        dest, orig = QRectF(tl.x(), tl.y(), w, h), QRectF(o.x(), o.y(), w, h)
        p.save()
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        # where it comes from: a ghost outline (a move leaves a hole there, a copy leaves the original)
        p.setPen(QPen(QColor(col.red(), col.green(), col.blue(), 210), 1.4, Qt.PenStyle.DashLine))
        p.setBrush(QColor(col.red(), col.green(), col.blue(), 30))
        p.drawRect(orig)
        if dx or dy:                                                  # a thread from the old place to the new one
            p.setPen(QPen(QColor(col.red(), col.green(), col.blue(), 170), 1.4, Qt.PenStyle.DotLine))
            p.drawLine(orig.center(), dest.center())
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(col)
            p.drawEllipse(orig.center(), 3.2, 3.2)
        # the lifted piece floats: soft shadow underneath
        p.setPen(Qt.PenStyle.NoPen)
        for i in range(1, 6):
            p.setBrush(QColor(0, 0, 0, 30 - i * 5))
            p.drawRoundedRect(dest.adjusted(-i, -i + 4, i, i + 4), 2 + i, 2 + i)
        p.setOpacity(0.92)
        p.drawImage(dest, img)
        p.setOpacity(1.0)
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.setPen(QPen(col, 2.2))
        p.drawRect(dest)
        p.setPen(QPen(QColor(255, 255, 255), 1.1, Qt.PenStyle.DashLine))
        p.drawRect(dest)
        if copy:                                                      # '+' badge: this is a copy
            c = QPointF(dest.right(), dest.top())
            p.setPen(QPen(QColor("#151a26"), 2.0))
            p.setBrush(col)
            p.drawEllipse(c, 10, 10)
            p.setPen(QPen(QColor("white"), 2.2, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
            p.drawLine(QPointF(c.x() - 4.5, c.y()), QPointF(c.x() + 4.5, c.y()))
            p.drawLine(QPointF(c.x(), c.y() - 4.5), QPointF(c.x(), c.y() + 4.5))
        p.restore()

    def _paint_ring(self, p):
        cx, cy, R = self._ring
        c = self.to_wid(QPointF(cx, cy))
        r = R * self.zoom
        p.save()
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.setPen(QPen(QColor(0, 0, 0, 220), 3.4))
        p.drawEllipse(c, r, r)
        p.setPen(QPen(QColor(255, 214, 10), 1.8, Qt.PenStyle.DashLine))
        p.drawEllipse(c, r, r)
        p.setPen(QPen(QColor(255, 214, 10), 1.8))
        p.drawLine(QPointF(c.x() - 6, c.y()), QPointF(c.x() + 6, c.y()))
        p.drawLine(QPointF(c.x(), c.y() - 6), QPointF(c.x(), c.y() + 6))
        p.restore()

    def _paint_select(self, p):
        """Shape being drawn: only an outline (no coloured overlay), so the picture stays visible."""
        z = self.zoom
        er = self._erase
        if er is not None:
            pts = [self.to_wid(q) for q in er["pts"]]
            kind = er["kind"]
            for width, col in ((3.0, QColor(0, 0, 0, 200)), (1.4, QColor(255, 255, 255, 255))):
                pen = QPen(col, width, Qt.PenStyle.DashLine if kind not in ("quick", "brush") else Qt.PenStyle.SolidLine)
                p.setPen(pen)
                p.setBrush(Qt.BrushStyle.NoBrush)
                if kind in ("quick", "brush"):
                    p.setPen(QPen(QColor(255, 255, 255, 110) if width > 2 else QColor(99, 102, 241, 170),
                                  max(1.0, self.quick_prev * z) if width > 2 else 1.4,
                                  Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
                    if len(pts) > 1:
                        p.drawPolyline(QPolygonF(pts))
                elif kind == "lasso":                      # free pen line; it closes by itself when you let go
                    p.setPen(QPen(QColor(0, 0, 0, 200) if width > 2 else QColor(255, 255, 255, 255), width,
                                  Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
                    if len(pts) > 1:
                        p.drawPolyline(QPolygonF(pts))
                else:
                    r = QRectF(pts[0], pts[-1]).normalized()
                    if kind == "ellipse":
                        p.drawEllipse(r)
                    else:
                        p.drawRect(r)
        if self.select_shape in ("quick", "brush") and self._hover is not None:
            r = max(2.0, self.quick_prev * z / 2)
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.setPen(QPen(QColor(20, 24, 34), 3))
            p.drawEllipse(self._hover, r, r)
            p.setPen(QPen(QColor(255, 255, 255), 1.4))
            p.drawEllipse(self._hover, r, r)
        if self.select_shape == "color" and self._hover is not None and self._float is None:
            self._paint_loupe(p)                       # Color range: magnifier + hex of the colour under the mouse

    # ---------------------------------------------------- nodes of a finished brush stroke
    NODE_R = 7.0                                  # screen pixels: the grab radius of a node

    def set_node_edit(self, on):
        self.node_edit = bool(on)
        if not on:
            self._node_commit()

    def _node_begin(self, kind, pts):
        """The stroke waits as a few draggable nodes.  False = not possible (the stroke is applied as it is)."""
        try:
            nodes, closed = nodecurve.fit_nodes(pts, 12)
        except Exception:
            return False
        if len(nodes) < 2:
            return False
        self._nodes = {"kind": kind, "nodes": nodes, "closed": closed}
        self._node_drag = None
        self._hold_pts = None
        self.update()
        return True

    def _node_step(self):
        return max(1.0, 2.0 / self.zoom)

    def _node_commit(self):
        n, self._nodes, self._node_drag = self._nodes, None, None
        if n is None:
            return
        pts = nodecurve.sample(n["nodes"], self._node_step(), n["closed"])
        if len(pts) >= 2:
            if n["kind"] == "paint":
                self.paintFinished.emit(pts)
            else:
                self.eraseFinished.emit("brush", pts)
        self.update()

    def _node_cancel(self):
        self._nodes = None
        self._node_drag = None
        self.update()

    def has_node_stroke(self):
        return self._nodes is not None

    def take_node_stroke(self):
        """Ctrl+J while a stroke waits for its nodes: hands the stroke over as (kind, points) WITHOUT painting it on the page
        (the caller turns it into a layer).  None = no stroke is waiting."""
        n = self._nodes
        if n is None:
            return None
        pts = nodecurve.sample(n["nodes"], self._node_step(), n["closed"])
        self._nodes = None
        self._node_drag = None
        self.update()
        if len(pts) < 2:
            return None
        return n["kind"], pts

    def _node_press(self, e):
        """A click while nodes are shown: grab a node, add one on the curve, remove one (right click), or - anywhere else -
        apply the stroke (that click is only used for this).  True = the click is used up."""
        n = self._nodes
        ip = self.to_img(e.position())
        r = self.NODE_R / max(1e-6, self.zoom)
        i = nodecurve.hit_node(n["nodes"], (ip.x(), ip.y()), r)
        if e.button() == Qt.MouseButton.RightButton:
            if i is None:
                return False                                  # right click elsewhere: the usual pan
            n["nodes"] = nodecurve.remove_node(n["nodes"], i, n["closed"])
            self.update()
            return True
        if e.button() != Qt.MouseButton.LeftButton:
            return False
        if i is not None:
            self._node_drag = i
            return True
        hit = nodecurve.hit_curve(n["nodes"], (ip.x(), ip.y()), r, n["closed"], self._node_step())
        if hit is not None:
            n["nodes"] = nodecurve.insert_node(n["nodes"], hit[0], hit[1])
            self._node_drag = hit[0] + 1
            self.update()
            return True
        self._node_commit()
        return True

    def _paint_nodes(self, p):
        n = self._nodes
        z = self.zoom
        pts = [self.to_wid(QPointF(x, y)) for x, y in nodecurve.sample(n["nodes"], self._node_step(), n["closed"])]
        w = max(1.0, self.brush_prev * z)
        if n["kind"] == "paint" and not self.paint_erase:
            col = QColor(*self.paint_rgb)
            col.setAlphaF(max(0.35, self.paint_opacity))
        else:
            col = QColor(239, 68, 68, 140)
        p.setBrush(Qt.BrushStyle.NoBrush)
        if len(pts) > 1:
            p.setPen(QPen(col, w, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
            p.drawPolyline(QPolygonF(pts))
            p.setPen(QPen(QColor(20, 24, 34), 2.6))
            p.drawPolyline(QPolygonF(pts))
            p.setPen(QPen(QColor(255, 255, 255), 1.2))
            p.drawPolyline(QPolygonF(pts))
        for k, (x, y) in enumerate(n["nodes"]):
            c = self.to_wid(QPointF(x, y))
            p.setPen(QPen(QColor(20, 24, 34), 2.2))
            p.setBrush(QBrush(QColor(255, 255, 255) if k != self._node_drag else QColor(255, 196, 0)))
            p.drawEllipse(c, 5.0, 5.0)

    def _hold_fire(self):
        """The mouse has been still for 0.3 s with the button down: show what the stroke will become (snapped shape or smooth)."""
        er = self._erase
        if er is None or er["kind"] != "paint" or self.mode != self.PAINT or len(er["pts"]) < 2 or er.get("line"):
            return
        raw = [(q.x(), q.y()) for q in er["pts"]]
        self._hold_pts = strokefix.clean(raw, self.paint_smooth, self.paint_snap, scale=1.0 / self.zoom)
        self.update()

    def _paint_colorbrush(self, p):
        """Colour brush: the stroke is shown in the real colour while drawing, plus the size circle under the mouse."""
        z = self.zoom
        er = self._erase
        if er is not None and er["kind"] == "paint":
            raw = [(q.x(), q.y()) for q in er["pts"]]
            shown = self._hold_pts if self._hold_pts is not None else strokefix.smooth(raw, self.paint_smooth, scale=1.0 / self.zoom)
            pts = [self.to_wid(QPointF(x, y)) for x, y in shown]        # live preview is smoothed too (after a short stop: the final shape)
            col = QColor(239, 68, 68, 140) if self.paint_erase else QColor(*self.paint_rgb)
            if not self.paint_erase:
                col.setAlphaF(self.paint_opacity)
            w = max(1.0, self.brush_prev * z)
            if len(pts) > 1:
                p.setPen(QPen(col, w, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
                p.setBrush(Qt.BrushStyle.NoBrush)
                p.drawPolyline(QPolygonF(pts))
            else:
                p.setPen(Qt.PenStyle.NoPen)
                p.setBrush(QBrush(col))
                p.drawEllipse(pts[0], w / 2.0, w / 2.0)
        if self._hover is not None:
            r = max(2.0, self.brush_prev * z / 2)
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.setPen(QPen(QColor(20, 24, 34), 3))
            p.drawEllipse(self._hover, r, r)
            p.setPen(QPen(QColor(255, 255, 255), 1.4))
            p.drawEllipse(self._hover, r, r)

    def _paint_erase(self, p):
        z = self.zoom
        red = QColor(239, 68, 68, 140)
        er = self._erase
        # what is being drawn.  Every outline is drawn twice (dark below, white on top) so it is visible on white paper too,
        # and the area that will be erased is tinted red, so you can see exactly how much is selected.
        if er is not None:
            pts = [self.to_wid(q) for q in er["pts"]]
            kind = er["kind"]
            rnd = (Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin)
            if kind == "brush":
                w = max(1.0, self.brush_prev * z)
                if len(pts) > 1:
                    p.setBrush(Qt.BrushStyle.NoBrush)
                    p.setPen(QPen(red, w, Qt.PenStyle.SolidLine, *rnd))
                    p.drawPolyline(QPolygonF(pts))
                else:
                    p.setPen(Qt.PenStyle.NoPen)
                    p.setBrush(QBrush(red))
                    p.drawEllipse(pts[0], w / 2.0, w / 2.0)
            else:
                shape = QPainterPath()
                if kind == "lasso":
                    if len(pts) > 1:
                        shape.addPolygon(QPolygonF(pts))
                        shape.closeSubpath()                   # it closes by itself when you let go: show that area
                else:
                    rect = QRectF(pts[0], pts[-1]).normalized()
                    if kind == "rect":
                        rr = self.box_radius * min(rect.width(), rect.height())
                        if rr > 0.5:
                            shape.addRoundedRect(rect, rr, rr)
                        else:
                            shape.addRect(rect)
                    else:
                        shape.addEllipse(rect)
                if not shape.isEmpty():
                    p.setPen(Qt.PenStyle.NoPen)
                    p.setBrush(QBrush(red))
                    p.drawPath(shape)                          # red area = what will be erased
                    p.setBrush(Qt.BrushStyle.NoBrush)
                    p.setPen(QPen(QColor(0, 0, 0, 230), 3.4, Qt.PenStyle.SolidLine, *rnd))
                    p.drawPath(shape)
                    p.setPen(QPen(QColor(255, 255, 255), 1.6, Qt.PenStyle.DashLine, *rnd))
                    p.drawPath(shape)
                if kind == "lasso" and len(pts) > 1:           # the free line itself, dark + white, always visible
                    p.setBrush(Qt.BrushStyle.NoBrush)
                    p.setPen(QPen(QColor(0, 0, 0, 230), 3.4, Qt.PenStyle.SolidLine, *rnd))
                    p.drawPolyline(QPolygonF(pts))
                    p.setPen(QPen(QColor(255, 255, 255), 1.6, Qt.PenStyle.SolidLine, *rnd))
                    p.drawPolyline(QPolygonF(pts))
        # where the clone comes from
        if self.clone_src is not None:
            pos = self.clone_src
            if er is not None and er["kind"] == "brush":
                start, cur = er["pts"][0], er["pts"][-1]
                d = self.clone_delta or QPointF(self.clone_src.x() - start.x(), self.clone_src.y() - start.y())
                pos = QPointF(cur.x() + d.x(), cur.y() + d.y())
            elif self.clone_delta is not None and self._hover is not None:
                h = self.to_img(self._hover)
                pos = QPointF(h.x() + self.clone_delta.x(), h.y() + self.clone_delta.y())
            w = self.to_wid(pos)
            p.setBrush(Qt.BrushStyle.NoBrush)
            for width, col in ((3.0, "#1b2030"), (1.4, "#facc15")):
                p.setPen(QPen(QColor(col), width))
                p.drawEllipse(w, 9.0, 9.0)
                p.drawLine(QPointF(w.x() - 14, w.y()), QPointF(w.x() + 14, w.y()))
                p.drawLine(QPointF(w.x(), w.y() - 14), QPointF(w.x(), w.y() + 14))
        # brush size circle under the mouse
        if self.erase_shape == "brush" and self._hover is not None:
            r = max(2.0, self.brush_prev * z / 2)
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.setPen(QPen(QColor(20, 24, 34), 3))
            p.drawEllipse(self._hover, r, r)
            p.setPen(QPen(QColor(255, 255, 255), 1.4))
            p.drawEllipse(self._hover, r, r)

    def _full_rect_w(self):
        return QRectF(self.to_wid(QPointF(0, 0)), self.to_wid(QPointF(self._iw, self._ih)))

    def _crop_handles(self, wr):
        x0, y0, x1, y1 = wr.left(), wr.top(), wr.right(), wr.bottom()
        xm, ym = (x0 + x1) / 2, (y0 + y1) / 2
        return [("tl", x0, y0), ("tr", x1, y0), ("br", x1, y1), ("bl", x0, y1),
                ("t", xm, y0), ("r", x1, ym), ("b", xm, y1), ("l", x0, ym)]

    def _paint_crop(self, p):
        wr = QRectF(self.to_wid(self._crop.topLeft()), self.to_wid(self._crop.bottomRight()))
        shaped = self.crop_shape != "rect" or self.crop_radius > 0.0
        keep = self._crop_shape_path(wr)
        path = QPainterPath()
        path.addRect(self._full_rect_w())
        path.addPath(keep)
        path.setFillRule(Qt.FillRule.OddEvenFill)
        p.fillPath(path, QBrush(QColor(0, 0, 0, 150)))
        p.setBrush(Qt.BrushStyle.NoBrush)
        if shaped:                                               # the shape that is kept, drawn on top of the box
            p.setPen(QPen(QColor(0, 0, 0, 170), 3.4))
            p.drawPath(keep)
            p.setPen(QPen(QColor(255, 255, 255), 1.8))
            p.drawPath(keep)
        p.setPen(QPen(QColor(255, 255, 255, 80), 1))
        for i in (1, 2):
            x = wr.left() + wr.width() * i / 3
            y = wr.top() + wr.height() * i / 3
            p.drawLine(QPointF(x, wr.top()), QPointF(x, wr.bottom()))
            p.drawLine(QPointF(wr.left(), y), QPointF(wr.right(), y))
        p.setPen(QPen(QColor(255, 255, 255, 150 if shaped else 255), 1.6, Qt.PenStyle.DashLine if shaped else Qt.PenStyle.SolidLine))
        p.drawRect(wr)
        p.setPen(QPen(QColor("#1b2030"), 1))
        p.setBrush(QBrush(QColor("white")))
        for _, x, y in self._crop_handles(wr):
            p.drawRect(QRectF(x - 5, y - 5, 10, 10))

    def _paint_persp(self, p):
        if len(self._quad) != 4:
            return
        order = core.order_quad([(q.x(), q.y()) for q in self._quad])
        o = [self.to_wid(QPointF(x, y)) for x, y in order]
        path = QPainterPath()
        path.addRect(self._full_rect_w())
        path.addPolygon(QPolygonF(o))
        path.closeSubpath()
        path.setFillRule(Qt.FillRule.OddEvenFill)
        p.fillPath(path, QBrush(QColor(0, 0, 0, 140)))

        def lerp(a, b, t):
            return QPointF(a.x() + (b.x() - a.x()) * t, a.y() + (b.y() - a.y()) * t)

        tl, tr, br, bl = o
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.setPen(QPen(QColor(165, 180, 252, 110), 1))
        for i in (1, 2):
            t = i / 3.0
            p.drawLine(lerp(tl, tr, t), lerp(bl, br, t))
            p.drawLine(lerp(tl, bl, t), lerp(tr, br, t))
        p.setPen(QPen(QColor("#a5b4fc"), 1.8))
        p.drawPolygon(QPolygonF(o))
        p.setPen(QPen(QColor("#4f46e5"), 2))
        p.setBrush(QBrush(QColor("white")))
        for q in self._quad:
            w = self.to_wid(q)
            p.drawEllipse(w, 8.0, 8.0)
        for k in range(4):                                    # a square in the middle of every side: drag it to move the whole side
            m = lerp(o[k], o[(k + 1) % 4], 0.5)
            p.drawRect(QRectF(m.x() - 6.0, m.y() - 6.0, 12.0, 12.0))

    def _paint_loupe(self, p):
        if self._hover is None or self._src is None:
            return
        ip = self.to_img(self._hover)
        x, y = int(math.floor(ip.x())), int(math.floor(ip.y()))
        H, W = self._src.shape[:2]
        if not (0 <= x < W and 0 <= y < H):
            return
        n = 5
        ys = np.clip(np.arange(y - n, y + n + 1), 0, H - 1)
        xs = np.clip(np.arange(x - n, x + n + 1), 0, W - 1)
        patch = np.ascontiguousarray(self._src[np.ix_(ys, xs)])
        q = QImage(patch.data, 2 * n + 1, 2 * n + 1, (2 * n + 1) * 3, QImage.Format.Format_RGB888).copy()
        R = 46.0
        cx, cy = self._hover.x() + R + 20, self._hover.y() - R - 20
        if cx + R > self.width() - 4:
            cx = self._hover.x() - R - 20
        if cy - R < 4:
            cy = self._hover.y() + R + 20
        clip = QPainterPath()
        clip.addEllipse(QPointF(cx, cy), R, R)
        p.save()
        p.setClipPath(clip)
        p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, False)
        p.drawImage(QRectF(cx - R, cy - R, 2 * R, 2 * R), q)
        cell = 2 * R / (2 * n + 1)
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.setPen(QPen(QColor(0, 0, 0), 2))
        p.drawRect(QRectF(cx - cell / 2, cy - cell / 2, cell, cell))
        p.setPen(QPen(QColor(255, 255, 255), 1))
        p.drawRect(QRectF(cx - cell / 2 + 1, cy - cell / 2 + 1, cell - 2, cell - 2))
        p.restore()
        p.setPen(QPen(QColor(255, 255, 255), 3))
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawEllipse(QPointF(cx, cy), R, R)
        p.setPen(QPen(QColor(20, 24, 34), 1))
        p.drawEllipse(QPointF(cx, cy), R + 1.5, R + 1.5)
        r, g, b = [int(v) for v in self._src[y, x]]
        label = "#%02x%02x%02x" % (r, g, b)
        box = QRectF(cx - 36, cy + R + 6, 72, 20)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QBrush(QColor(20, 24, 34, 230)))
        p.drawRoundedRect(box, 6, 6)
        p.setPen(QColor("white"))
        p.drawText(box, int(Qt.AlignmentFlag.AlignCenter), label)

    # ------------------------------------------------------------- mouse
    def _crop_hit(self, pos):
        wr = QRectF(self.to_wid(self._crop.topLeft()), self.to_wid(self._crop.bottomRight()))
        for name, x, y in self._crop_handles(wr):
            if abs(pos.x() - x) <= self.HIT and abs(pos.y() - y) <= self.HIT:
                return name
        if wr.contains(pos):
            return "move"
        return None

    def _persp_hit(self, pos):
        for i, q in enumerate(self._quad):
            w = self.to_wid(q)
            if math.hypot(pos.x() - w.x(), pos.y() - w.y()) <= 16:
                return i
        if len(self._quad) == 4:
            o = [self.to_wid(self._quad[i]) for i in self._persp_order()]
            for k in range(4):
                a, b = o[k], o[(k + 1) % 4]
                if math.hypot(pos.x() - (a.x() + b.x()) / 2, pos.y() - (a.y() + b.y()) / 2) <= 14:
                    return 4 + k
        return None

    def _persp_order(self):
        """Indices of self._quad in the order top-left, top-right, bottom-right, bottom-left (same rule as core.order_quad)."""
        s = [q.x() + q.y() for q in self._quad]
        d = [q.x() - q.y() for q in self._quad]
        return [s.index(min(s)), d.index(max(d)), s.index(max(s)), d.index(min(d))]

    def mousePressEvent(self, e):
        self.setFocus()
        self._note_mods(e.modifiers())
        self._snap_a = None
        if self._img is None:
            return
        pos = e.position()
        btn = e.button()
        if self._nodes is not None and self._node_press(e):
            return
        self._rc_press = pos if btn == Qt.MouseButton.RightButton else None
        if btn == Qt.MouseButton.LeftButton and not self._space and self.layer_probe is not None \
                and self.mode != self.TRANSFORM:
            ipp = self.to_img(pos)
            mods = e.modifiers()
            lid = self.layer_probe(ipp.x(), ipp.y(), bool(mods & Qt.KeyboardModifier.ControlModifier))
            if lid is not None:                  # a picture / text box is under the pointer: select it and drag it at once
                self.layerPressed.emit(int(lid), ipp.x(), ipp.y(), bool(mods & Qt.KeyboardModifier.AltModifier))
                return
        if btn in (Qt.MouseButton.MiddleButton, Qt.MouseButton.RightButton) or \
                (btn == Qt.MouseButton.LeftButton and (self.mode == self.VIEW or self._space)):
            self._pan_last = pos
            if btn == Qt.MouseButton.LeftButton and self.mode == self.VIEW and not self._space:
                self._view_press = pos
            self.setCursor(Qt.CursorShape.ClosedHandCursor)
            return
        if btn != Qt.MouseButton.LeftButton:
            return
        ip = self.to_img(pos)
        if self.mode == self.TRANSFORM and self._tf is not None:
            hit = self._tf_hit(pos)
            if hit == "outside":
                self.layerOutside.emit(ip.x(), ip.y())
                return
            self._tf_push()
            if self._tf.get("layer") and hit == "move" and (e.modifiers() & Qt.KeyboardModifier.AltModifier):
                self.layerCopyRequested.emit()             # the copy is made first, then the original is dragged away
            if not self._tf.get("layer") and (e.modifiers() & Qt.KeyboardModifier.AltModifier):
                if not self._tf.get("copy"):                  # Alt + drag: the original stays, a copy is placed
                    self._tf["copy"] = True
                    self.tfCopyChanged.emit(True)
            self._tf_drag = self._tf_start(hit, ip)
            return
        if self.mode == self.PICK:
            if 0 <= ip.x() < self._iw and 0 <= ip.y() < self._ih:
                self.pickRequested.emit(int(ip.x()), int(ip.y()))
        elif self.mode == self.CROP:
            hit = self._crop_hit(pos)
            if hit == "move":
                self._drag = ("move", ip, QRectF(self._crop))
            elif hit:
                self._drag = ("h", hit, QRectF(self._crop))
            else:
                self._drag = ("new", ip, None)
        elif self.mode == self.PERSP:
            i = self._persp_hit(pos)
            if i is not None and i >= 4:
                idx = self._persp_order()
                k = i - 4
                a, b = idx[k], idx[(k + 1) % 4]
                self._drag = ("side", (a, b), [QPointF(self._quad[a]), QPointF(self._quad[b])], ip)
            elif i is not None:
                self._drag = ("pt", i)
        elif self.mode == self.SELECT:
            mods = e.modifiers()
            if self._can_move_selection(mods, ip):
                self._selmove = {"start": ip, "d": (0, 0)}
                self.setCursor(self._move_sel_cursor)
                self.update()
                return
            self._sel_mod = "add" if mods & Qt.KeyboardModifier.ShiftModifier else \
                ("sub" if mods & Qt.KeyboardModifier.AltModifier else "")
            if self.select_shape == "color":
                if 0 <= ip.x() < self._iw and 0 <= ip.y() < self._ih:
                    self.selectFinished.emit("color", (int(ip.x()), int(ip.y())), self._sel_mod)
            else:
                ip = self._inside(ip)
                self._erase = {"kind": self.select_shape, "pts": [ip]}
                self.update()
        elif self.mode == self.PAINT:
            self._erase = {"kind": "paint", "pts": [self._inside(ip)]}
            self._hold_pts = None
            self._hold_anchor = pos
            self._hold_timer.start()
            self.update()
        elif self.mode == self.MOVESEL:
            self._start_float(ip, bool(e.modifiers() & Qt.KeyboardModifier.AltModifier) or self.copy_mode)
        elif self.mode == self.ERASE:
            if e.modifiers() & Qt.KeyboardModifier.AltModifier:
                self.sourcePicked.emit(ip.x(), ip.y())
            else:
                ip = self._inside(ip)
                self._erase = {"kind": self.erase_shape, "pts": [ip]}
                self.update()

    def _start_float(self, ip, copy):
        m = self._masks["sel"]
        if m is None or self._src is None:
            return
        H, W = m.shape
        x, y = int(ip.x()), int(ip.y())
        if not (0 <= x < W and 0 <= y < H) or m[y, x] <= 0.5:
            return
        ys, xs = np.nonzero(m > 0.5)
        y0, y1, x0, x1 = int(ys.min()), int(ys.max()) + 1, int(xs.min()), int(xs.max()) + 1
        rgba = np.empty((y1 - y0, x1 - x0, 4), np.uint8)
        rgba[..., :3] = self._src[y0:y1, x0:x1]
        rgba[..., 3] = np.clip(m[y0:y1, x0:x1] * 255, 0, 255).astype(np.uint8)
        img = QImage(rgba.data, rgba.shape[1], rgba.shape[0], rgba.shape[1] * 4, QImage.Format.Format_RGBA8888).copy()
        self._float = (img, x0, y0)
        self._float_start = (QPointF(ip), copy)
        self._float_d = (0, 0)
        self.update()

    def _cl(self, v, lo, hi):
        return max(lo, min(hi, v))

    def _inside(self, ip):
        return QPointF(self._cl(ip.x(), 0, float(self._iw)), self._cl(ip.y(), 0, float(self._ih)))

    def _do_drag(self, pos):
        ip = self.to_img(pos)
        iw, ih = float(self._iw), float(self._ih)
        kind = self._drag[0]
        if kind == "pt":
            self._quad[self._drag[1]] = QPointF(self._cl(ip.x(), 0, iw), self._cl(ip.y(), 0, ih))
        elif kind == "side":                                   # the whole side moves sideways (along its normal), the corners follow
            (ia, ib), (pa, pb), p0 = self._drag[1], self._drag[2], self._drag[3]
            ux, uy = pb.x() - pa.x(), pb.y() - pa.y()
            L = math.hypot(ux, uy) or 1.0
            nx, ny = -uy / L, ux / L
            t = (ip.x() - p0.x()) * nx + (ip.y() - p0.y()) * ny
            self._quad[ia] = QPointF(self._cl(pa.x() + nx * t, 0, iw), self._cl(pa.y() + ny * t, 0, ih))
            self._quad[ib] = QPointF(self._cl(pb.x() + nx * t, 0, iw), self._cl(pb.y() + ny * t, 0, ih))
        elif kind == "new":
            a = self._drag[1]
            x0, y0 = self._cl(a.x(), 0, iw), self._cl(a.y(), 0, ih)
            x1, y1 = self._cl(ip.x(), 0, iw), self._cl(ip.y(), 0, ih)
            self._crop = QRectF(QPointF(min(x0, x1), min(y0, y1)), QPointF(max(x0, x1), max(y0, y1)))
        elif kind == "move":
            a, r0 = self._drag[1], self._drag[2]
            dx, dy = self._snap(ip.x() - a.x(), ip.y() - a.y())
            dx = self._cl(dx, -r0.left(), iw - r0.right())
            dy = self._cl(dy, -r0.top(), ih - r0.bottom())
            self._crop = r0.translated(dx, dy)
        elif kind == "h":
            name, r0 = self._drag[1], self._drag[2]
            l, t, r, b = r0.left(), r0.top(), r0.right(), r0.bottom()
            m = self.MIN_CROP
            if len(name) == 2 and self._shift_on() and r0.width() > 0 and r0.height() > 0:
                # Shift + corner: the box keeps its original ratio, the opposite corner stays where it is
                sx = -1.0 if "l" in name else 1.0
                sy = -1.0 if "t" in name else 1.0
                ax = r0.right() if "l" in name else r0.left()
                ay = r0.bottom() if "t" in name else r0.top()
                w0, h0 = r0.width(), r0.height()
                s = max(max(m, (ip.x() - ax) * sx) / w0, max(m, (ip.y() - ay) * sy) / h0)
                s = max(s, m / w0, m / h0)
                s = min(s, (ax if sx < 0 else iw - ax) / w0, (ay if sy < 0 else ih - ay) / h0)
                bx, by = ax + sx * w0 * s, ay + sy * h0 * s
                self._crop = QRectF(QPointF(min(ax, bx), min(ay, by)), QPointF(max(ax, bx), max(ay, by)))
                self.update()
                return
            if "l" in name:
                l = self._cl(ip.x(), 0, r - m)
            if "r" in name:
                r = self._cl(ip.x(), l + m, iw)
            if "t" in name:
                t = self._cl(ip.y(), 0, b - m)
            if "b" in name:
                b = self._cl(ip.y(), t + m, ih)
            self._crop = QRectF(QPointF(l, t), QPointF(r, b))
        self.update()

    def mouseMoveEvent(self, e):
        pos = e.position()
        self._hover = pos
        self._note_mods(e.modifiers())
        if self._node_drag is not None and self._nodes is not None:
            ip = self._inside(self.to_img(pos))
            self._nodes["nodes"][self._node_drag] = (ip.x(), ip.y())
            self.update()
            return
        if self._pan_last is not None:
            d = pos - self._pan_last
            self._pan_last = pos
            self.off = QPointF(self.off.x() + d.x(), self.off.y() + d.y())
            self._autofit = False
            self._clamp()
            self.update()
            return
        if self._drag_to(pos):
            return
        if self._erase is not None and self._erase["kind"] == "paint" and self._hold_anchor is not None:
            if math.hypot(pos.x() - self._hold_anchor.x(), pos.y() - self._hold_anchor.y()) <= 6.0:
                if self._hold_pts is not None:          # result is showing and the hand only trembles: keep it steady
                    return
            else:                                       # really moving again: draw on, wait for the next short stop
                self._hold_anchor = pos
                self._hold_pts = None
                self._hold_timer.start()
        er0 = self._erase
        if er0 is not None and er0["kind"] in ("paint", "brush") and self.mode in (self.PAINT, self.ERASE) \
                and (e.modifiers() & Qt.KeyboardModifier.ShiftModifier) and er0["pts"]:
            a0 = er0["pts"][0]                         # Shift: a dead straight line from where the stroke began
            ip = self._inside(self.to_img(pos))
            dx, dy = ip.x() - a0.x(), ip.y() - a0.y()
            dist = math.hypot(dx, dy)
            ang = math.atan2(dy, dx)
            q = round(ang / (math.pi / 4.0)) * (math.pi / 4.0)
            if abs(ang - q) < math.radians(5.0):       # close to sideways / up-down / diagonal: exactly that
                ang = q
            er0["pts"] = [a0, self._inside(QPointF(a0.x() + dist * math.cos(ang), a0.y() + dist * math.sin(ang)))]
            er0["line"] = True
            self._hold_pts = None
            self._hold_timer.stop()
            self.update()
            return
        if er0 is not None and er0.get("line"):        # Shift let go: the stroke goes on from the end of the line
            er0["line"] = False
        if self._erase is not None:
            ip = self._inside(self.to_img(pos))
            pts = self._erase["pts"]
            if self._erase["kind"] in ("brush", "lasso", "quick", "paint"):
                last = pts[-1]
                if math.hypot(ip.x() - last.x(), ip.y() - last.y()) >= max(1.0, 2.0 / self.zoom):
                    pts.append(ip)
            else:
                self._erase["pts"] = [pts[0], ip]
            self.update()
            return
        if self.mode == self.SELECT:
            self._update_cursor(pos)
        if self.mode in (self.PICK, self.ERASE, self.SELECT, self.PAINT):
            self.update()
        elif self.mode in (self.CROP, self.PERSP):
            self._update_cursor(pos)
        elif self.mode in (self.MOVESEL, self.TRANSFORM):
            self._update_cursor(pos)
            if self._hud_on or (QApplication.keyboardModifiers() & (
                    Qt.KeyboardModifier.ShiftModifier | Qt.KeyboardModifier.AltModifier)):
                self.update()

    def mouseReleaseEvent(self, e):
        self._note_mods(e.modifiers())
        if self._node_drag is not None:
            self._node_drag = None
            self.update()
            return
        if e.button() == Qt.MouseButton.RightButton and self._rc_press is not None:
            moved = (e.position() - self._rc_press).manhattanLength()
            self._rc_press = None
            self._pan_last = None
            self._update_cursor(e.position())
            if moved < 5 and self._img is not None:            # a click, not a drag of the picture: the menu
                ip = self.to_img(e.position())
                self.contextRequested.emit(ip.x(), ip.y(), e.globalPosition().toPoint())
            return
        if self._selmove is not None and e.button() == Qt.MouseButton.LeftButton:
            dx, dy = self._selmove["d"]
            self._selmove = None
            self.update()
            self._update_cursor(e.position())
            if dx or dy:
                self.selectionMoved.emit(int(dx), int(dy))
            return
        if self._view_press is not None and e.button() == Qt.MouseButton.LeftButton:
            moved = (e.position() - self._view_press).manhattanLength()
            ip = self.to_img(e.position())
            self._view_press = None
            if moved < 5:                                    # a click, not a drag of the picture
                self.viewClicked.emit(ip.x(), ip.y())
        if self._tf_drag is not None:
            drag_kind = self._tf_drag[0]
            self._tf_drag = None
            self._pan_last = None
            self._update_cursor(e.position())
            self._pulse_tf(drag_kind)
            if self._tf is not None and self._tf.get("layer"):
                self.tfCommitted.emit()
            return
        if self._float_start is not None and e.button() == Qt.MouseButton.LeftButton:
            copy = self._float_start[1]
            dx, dy = self._float_d
            self._float_start = None
            self._float = None
            self._float_d = (0, 0)
            self.update()
            if abs(dx) + abs(dy) >= 2:
                self.moveFinished.emit(dx, dy, copy)
            self._pan_last = None
            return
        er, self._erase = self._erase, None
        self._hold_timer.stop()
        if er is not None and self.mode == self.PAINT:
            if e.button() == Qt.MouseButton.LeftButton and er["kind"] == "paint":
                raw = [(q.x(), q.y()) for q in er["pts"]]
                final = raw if er.get("line") else (self._hold_pts if self._hold_pts is not None else
                                                   strokefix.clean(raw, self.paint_smooth, self.paint_snap, scale=1.0 / self.zoom))
                if not (self.node_edit and not self.paint_erase and len(final) >= 2 and self._node_begin("paint", final)):
                    self.paintFinished.emit(final)
            self._hold_pts = None
            self.update()
            er = None
        if er is not None and self.mode == self.SELECT and e.button() == Qt.MouseButton.LeftButton:
            pts, kind = er["pts"], er["kind"]
            mod = getattr(self, "_sel_mod", "")
            if kind in ("quick", "brush"):
                self.selectFinished.emit(kind, [(q.x(), q.y()) for q in pts], mod)
            elif kind == "lasso":
                if len(pts) >= 3:
                    self.selectFinished.emit("lasso", [(q.x(), q.y()) for q in pts], mod)
            elif len(pts) == 2 and abs(pts[0].x() - pts[1].x()) >= 2 and abs(pts[0].y() - pts[1].y()) >= 2:
                self.selectFinished.emit(kind, (pts[0].x(), pts[0].y(), pts[1].x(), pts[1].y()), mod)
            self.update()
            er = None
        if er is not None and e.button() == Qt.MouseButton.LeftButton:
            pts, kind = er["pts"], er["kind"]
            if kind in ("brush", "lasso"):
                if kind == "brush" or len(pts) >= 3:
                    self.eraseFinished.emit(kind, [(q.x(), q.y()) for q in pts])
            elif len(pts) == 2 and abs(pts[0].x() - pts[1].x()) >= 3 and abs(pts[0].y() - pts[1].y()) >= 3:
                self.eraseFinished.emit(kind, (pts[0].x(), pts[0].y(), pts[1].x(), pts[1].y()))
            self.update()
        self._pan_last = None
        self._drag = None
        self._snap_a = None
        self._update_cursor(e.position())

    def enterEvent(self, e):
        """The keys (Alt = copy cursor, Shift = straight) only reach the picture area when it has the keyboard:
        take it when the mouse comes in, unless the person is typing in a box."""
        fw = QApplication.focusWidget()
        typing = isinstance(fw, (QLineEdit, QTextEdit, QPlainTextEdit, QAbstractSpinBox, QComboBox)) and fw is not self
        if not typing and self._img is not None:
            self.setFocus()
        self._update_cursor(self.mapFromGlobal(self.cursor().pos()))
        super().enterEvent(e)

    def leaveEvent(self, e):
        self._hover = None
        self.update()
        super().leaveEvent(e)

    def _update_cursor(self, pos=None):
        C = Qt.CursorShape
        if self.mode == self.VIEW or (self._space and self._pan_last is None):
            self.setCursor(C.OpenHandCursor)
        elif self.mode == self.PICK:
            self.setCursor(self._pick_cursor)
        elif self.mode == self.SELECT and pos is not None and self._img is not None and (
                self._selmove is not None or self._can_move_selection(QApplication.keyboardModifiers(), self.to_img(pos))):
            self.setCursor(self._move_sel_cursor)                  # inside the selection: 'move the outline'
        elif self.mode == self.SELECT and self.select_shape == "color":
            self.setCursor(self._pick_cursor)                      # Color range: dropper, not a plain '+'
        elif self.mode in (self.ERASE, self.SELECT, self.PAINT):
            self.setCursor(C.CrossCursor)
        elif self.mode == self.MOVESEL:
            copy = self.copy_mode or bool(QApplication.keyboardModifiers() & Qt.KeyboardModifier.AltModifier) \
                or (self._float_start is not None and bool(self._float_start[1]))
            self.setCursor(self._copy_cursor if copy else C.SizeAllCursor)        # arrow with a green '+': this will be a copy
        elif self.mode == self.TRANSFORM:
            self.setCursor(self._tf_cursor(pos))
        elif self.mode == self.CROP:
            hit = self._crop_hit(pos) if pos is not None and self._img is not None else None
            shape = {"tl": C.SizeFDiagCursor, "br": C.SizeFDiagCursor, "tr": C.SizeBDiagCursor,
                     "bl": C.SizeBDiagCursor, "t": C.SizeVerCursor, "b": C.SizeVerCursor,
                     "l": C.SizeHorCursor, "r": C.SizeHorCursor, "move": C.SizeAllCursor}.get(hit, C.CrossCursor)
            self.setCursor(shape)
        else:
            hit = self._persp_hit(pos) if pos is not None and self._img is not None else None
            self.setCursor(C.SizeAllCursor if hit is not None else C.CrossCursor)

    # -------------------------------------------------------- wheel / keys
    def wheelEvent(self, e):
        if self._img is None:
            e.ignore()
            return
        mods = e.modifiers()
        dy, dx = e.angleDelta().y(), e.angleDelta().x()
        if mods & Qt.KeyboardModifier.ControlModifier:
            self._set_zoom(self.zoom * (1.12 ** ((dy or dx) / 120.0)), e.position())
            e.accept()
            return
        if mods & Qt.KeyboardModifier.ShiftModifier or (dx and not dy):
            # Shift + wheel (or a sideways wheel / touchpad swipe): the picture moves left / right
            if self._iw * self.zoom > self.width():
                self.off = QPointF(self.off.x() + (dy or dx) * 0.5, self.off.y())
                self._autofit = False
                self._clamp()
                self.update()
                e.accept()
            else:
                e.ignore()
            return
        if self._ih * self.zoom > self.height():
            self.off = QPointF(self.off.x(), self.off.y() + dy * 0.5)
            self._autofit = False
            self._clamp()
            self.update()
            e.accept()
        else:
            e.ignore()

    def keyReleaseEvent(self, e):
        if e.key() in (Qt.Key.Key_Shift, Qt.Key.Key_Alt, Qt.Key.Key_Control):
            self._shift_flag = bool(e.modifiers() & Qt.KeyboardModifier.ShiftModifier) and e.key() != Qt.Key.Key_Shift
            if e.key() == Qt.Key.Key_Shift and self._hover is not None:
                self._snap_a = None
                self._drag_to(self._hover)                       # Shift let go in the middle of a drag: free again
            self._update_cursor(self._hover)
            self.update()
        if e.key() == Qt.Key.Key_Space and not e.isAutoRepeat():
            self._space = False
            self._update_cursor()
            return
        super().keyReleaseEvent(e)

    def keyPressEvent(self, e):
        if e.key() in (Qt.Key.Key_Shift, Qt.Key.Key_Alt, Qt.Key.Key_Control):   # the chip at the mouse shows what the key does
            if e.key() == Qt.Key.Key_Shift:
                self._shift_flag = True
                if self._hover is not None and not e.isAutoRepeat():
                    self._snap_a = None
                    self._drag_to(self._hover)                   # Shift pressed in the middle of a drag: straight at once
            self._update_cursor(self._hover)
            self.update()
        if e.key() == Qt.Key.Key_Space:
            if not e.isAutoRepeat():
                self._space = True
                self._update_cursor()
            return
        if self._nodes is not None and e.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            self._node_commit()
            return
        if self._nodes is not None and e.key() == Qt.Key.Key_Escape:
            self._node_cancel()
            return
        if self.mode in (self.CROP, self.PERSP, self.TRANSFORM) and e.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            self.applyRequested.emit()
            return
        if self.mode in (self.SELECT, self.PAINT) and e.key() == Qt.Key.Key_Escape:
            self._erase = None
            self.update()
            return
        if self.mode in (self.CROP, self.PERSP, self.ERASE, self.TRANSFORM) and e.key() == Qt.Key.Key_Escape:
            self.cancelRequested.emit()
            return
        super().keyPressEvent(e)
