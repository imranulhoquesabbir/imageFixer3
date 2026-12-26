"""One picture = one card.
Top: dropdown tool menus (Select / Move / Erase / Crop) + eyedropper.   Middle: the picture.
Right: tabs  Adjust | Color | Shadow | Text | Picture  (Save is in the top bar).   Every change acts ONLY inside the selection (if there is one)."""
import copy
import math
import os
import tempfile
import uuid

import numpy as np
from PIL import Image, ImageChops, ImageFilter, ImageOps
from PySide6.QtCore import QEvent, QMimeData, QObject, QPointF, QRectF, QSize, Qt, QTimer, QUrl, Signal
from PySide6.QtCore import QRect
from PySide6.QtWidgets import QGridLayout, QWidgetAction
from PySide6.QtGui import QColor, QDrag, QIcon, QImage, QPainter, QPainterPath, QPen, QPixmap
from PySide6.QtWidgets import (QSplitter, QApplication, QButtonGroup, QCheckBox, QColorDialog, QFileDialog, QFrame, QHBoxLayout, QLabel, QLineEdit, QListWidget, QListWidgetItem, QMenu,
                               QAbstractItemView, QAbstractButton, QAbstractSlider, QAbstractSpinBox, QComboBox, QPushButton, QScrollArea, QSizePolicy, QSlider, QStackedWidget, QStyle, QStyledItemDelegate, QToolButton,
                               QVBoxLayout, QWidget)

import core
import idscan
import spill
import textenhance
from idpreview import CornerSample
import textbox
import valuedit
from canvas import ImageCanvas, np_to_qimage
from compare import CompareOverlay
from fullview import FullViewOverlay
import scanner
from flow import ElidedLabel, FlowLayout
from icons import icon as _ico, style_button as _style_btn, color_of as _ico_color, label_button as _label_btn
from jobs import _log, run_background

EXPORT_DIR = os.path.join(tempfile.gettempdir(), "imagefixer_export")
CLIP_FILES = set()      # files the clipboard points to right now: never deleted while another program may still paste them
EXPORT_LOCK = __import__("threading").Lock()

# ---- remembered options: every option the person changes is kept for the next start of the program
_PREFS = None


def _prefs():
    """One shared settings object (writes are collected and flushed by Qt itself - no write on every slider tick)."""
    global _PREFS
    if _PREFS is None:
        from PySide6.QtCore import QSettings
        _PREFS = QSettings("ImageFixer", "ImageFixer")
    return _PREFS


def _pref_get(key, default, typ):
    try:
        return _prefs().value("opt/" + key, default, type=typ)
    except Exception:
        return default


def _pref_set(key, value):
    try:
        _prefs().setValue("opt/" + key, value)
    except Exception:
        pass




def export_path(stem, ext):
    """A new free file name in the export folder. The name is reserved at once (empty file), so two background jobs
    (hover-prepare and Copy) can never pick the same name and write into the same file."""
    ext = ".png" if ext.lower() in (".jpg", ".jpeg", ".webp") else ext      # drag / copy files are lossless: no quality lost, any program opens them
    os.makedirs(EXPORT_DIR, exist_ok=True)
    with EXPORT_LOCK:
        p = core.unique_path(EXPORT_DIR, stem, ext)
        try:
            open(p, "ab").close()
        except OSError:
            pass
        return p


def _drop_export(path):
    """Deletes one temporary export file, unless the clipboard still needs it."""
    try:
        ap = os.path.abspath(path)
        if ap in CLIP_FILES:
            return
        if os.path.dirname(ap) == os.path.abspath(EXPORT_DIR):
            os.remove(ap)
    except OSError:
        pass

# tool key -> (canvas mode, shape)
TOOL_MODE = {
    "view": (ImageCanvas.VIEW, None), "pick": (ImageCanvas.PICK, None), "paint": (ImageCanvas.PAINT, None),
    "quick": (ImageCanvas.SELECT, "quick"), "brush": (ImageCanvas.SELECT, "brush"), "deselect": (ImageCanvas.SELECT, "brush"),
    "rect": (ImageCanvas.SELECT, "rect"), "ellipse": (ImageCanvas.SELECT, "ellipse"),
    "lasso": (ImageCanvas.SELECT, "lasso"), "color": (ImageCanvas.SELECT, "color"),
    "move": (ImageCanvas.MOVESEL, None), "copy": (ImageCanvas.MOVESEL, None),
    "transform": (ImageCanvas.TRANSFORM, None),
    "crop": (ImageCanvas.CROP, None), "persp": (ImageCanvas.PERSP, None),
    "crop_circle": (ImageCanvas.CROP, None), "crop_oval": (ImageCanvas.CROP, None), "crop_round": (ImageCanvas.CROP, None),
    "erase_brush": (ImageCanvas.ERASE, "brush"), "erase_rect": (ImageCanvas.ERASE, "rect"),
    "erase_ellipse": (ImageCanvas.ERASE, "ellipse"), "erase_lasso": (ImageCanvas.ERASE, "lasso"),
}
SELECT_KEYS = ("quick", "brush", "rect", "ellipse", "lasso", "color", "deselect")
MOVE_KEYS = ("move", "copy", "transform")
ERASE_KEYS = ("erase_brush", "erase_rect", "erase_ellipse", "erase_lasso")
CROP_KEYS = ("crop", "persp", "crop_circle", "crop_oval", "crop_round")
CROP_SHAPE = {"crop_circle": "circle", "crop_oval": "oval", "crop_round": "round"}     # canvas shape of the crop box
NAMES = {"quick": "Quick select", "brush": "Brush select", "deselect": "Deselect brush", "rect": "Box", "ellipse": "Ellipse", "lasso": "Freehand",
         "color": "Color range", "move": "Move", "copy": "Copy", "transform": "Transform",
         "erase_brush": "Brush", "erase_rect": "Box", "erase_ellipse": "Ellipse", "erase_lasso": "Freehand",
         "crop": "Crop", "persp": "Straighten", "crop_circle": "Circle", "crop_oval": "Oval", "crop_round": "Rounded box"}
HINTS = {
    "paint": "Paint with the fill color (swatch on the right; also in the Color tab).  With a selection the color goes ONLY inside it, "
             "without a selection you can paint anywhere on the page.  Size / Opacity / Softness like a paint brush.",
    "view": "Hand: drag the picture.  (Hold Space and drag in any tool, or Ctrl + wheel to zoom)",
    "pick": "Click a spot in the picture: its color becomes the fill color.",
    "quick": "Brush over an object: the selection grows to its edges.  Shift = add,  Alt = subtract.",
    "brush": "Paint the area to select.  Shift = add,  Alt = subtract.",
    "deselect": "Paint over a part that was selected by mistake: it is taken out of the selection, but only what looks like "
                "what you paint over - the edge stays exact.  (Tolerance = how alike.  'Snap' off = plain eraser.)",
    "rect": "Drag a box.  Shift = add,  Alt = subtract.  Drag INSIDE the selection = move only the outline.",
    "ellipse": "Drag an ellipse.  Shift = add,  Alt = subtract.  Drag INSIDE the selection = move only the outline.",
    "lasso": "Draw freely around an area like with a pen. When you let go it closes by itself.  Shift = add,  Alt = subtract.  Drag INSIDE the selection = move only the outline.",
    "color": "Click a color: every place with that color is selected.  Fuzziness = how wide (move it after the click, it updates).  "
             "Shift+click = add a color,  Alt+click = take a color out. ",
    "move": "Drag inside the selection to move it (old place is filled from around).  Alt + drag = copy.",
    "copy": "Drag the selection: a copy is placed there, the original stays.",
    "transform": "Scale / Rotate, Skew, Distort, Perspective, Warp (buttons).  Drag inside = move (Alt + drag = place a copy, the original stays), round handle = rotate.  Ctrl+J = make it a layer.  Keys: [ ] rotate 1°, Ctrl+[ ] 15°, arrows move.  "
                 "Enter = apply,  Esc = cancel.",
    "crop": "Drag the box or its handles, then Apply (Enter).",
    "persp": "Drag the 4 corner points onto the 4 corners of the page, then Apply (Enter).",
    "crop_circle": "Drag the box: a circle fits in its shorter side.  Apply (Enter).  A picture (signature, stamp ...) becomes transparent outside the circle.",
    "crop_oval": "Drag the box: an oval (ellipse) fits in it.  Apply (Enter).  A picture becomes transparent outside the oval.",
    "crop_round": "Drag the box: its corners will be rounded (switch the corners on / off and choose how round in the bar above).  Apply (Enter).  The outside becomes transparent.",
    "erase_brush": "Paint over what you want to remove: it is filled with what surrounds it.  Alt + click = copy from there.",
    "erase_rect": "Drag a box over what you want to remove.",
    "erase_ellipse": "Drag an ellipse over what you want to remove.",
    "erase_lasso": "Draw around what you want to remove.",
}
COLOR_HINT = ("Eyedropper: click a color in the picture.\n"
              "Lower than 100%: it fades into the paper.  Higher: stronger.  'Change to' recolors it.")
LOOK_TITLES = {"bright": "Brightness", "contrast": "Contrast", "sat": "Saturation", "hue": "Hue", "warm": "Warmth",
               "vib": "Vibrance", "flat": "Fix uneven light", "flat_size": "Shadow size (manual)", "shlift": "Lighten shaded parts",
               "white": "Whiten paper", "black": "Darken text",
               "sharp": "Text sharpness", "objs": "Line & shape sharpness", "detail": "Faint strokes",
               "dark": "Text darkness (whole picture)", "clear": "Clean specks",
               "ink": "Black text", "ink_keep": "Protect photos"}
# 'Apply this tab to all pictures': the settings each tab owns (the whole tab is copied, not only the last slider)
TAB_LOOK_KEYS = {"adjust": ("ink", "ink_keep", "bright", "contrast", "sat", "vib", "hue", "warm"),
                 "text": ("sharp", "objs", "detail", "dark", "clear"),
                 "shadow": ("flat", "flat_size", "shlift", "white", "black", "news", "news_keep")}
TAB_TITLES = {"adjust": "Adjust", "color": "Color", "shadow": "Shadow", "text": "Text"}
SHAPES = {"erase_brush": "brush", "erase_rect": "rect", "erase_ellipse": "ellipse", "erase_lasso": "lasso"}
ROUND_KEYS = ("crop_round", "crop", "rect", "erase_rect")      # tools whose box can have round corners (on / off + roundness)

# what the toast says for each kind of work (label given to _edit_base -> icon, text when finished)
ACTIONS = {
    "Copying": ("copy", "Copied"), "Moving": ("move", "Moved"), "Erasing": ("erase", "Erased"),
    "Deleting": ("delete", "Deleted"), "Filling": ("fill", "Filled"), "Painting": ("paint", "Painted"),
    "Cropping": ("crop", "Cropped"), "Cropping to the shape": ("crop", "Cropped"),
    "Rotating": ("rotate", "Rotated"), "Transforming": ("resize", "Transformed"), "Upscaling": ("resize", "Upscaled"), "Enhancing text": ("resize", "Text enhanced"), "Resizing": ("resize", "Resized"),
    "Removing shadows": ("shadow", "Shadows removed"),
}
TOOL_TITLE = {"view": "Hand", "pick": "Eyedropper", "paint": "Color Brush", "move": "Move", "copy": "Copy",
              "transform": "Transform"}
# The key of every tool (the window registers them from this table; Settings > Keyboard shortcuts lists them).
TOOL_KEYS = {"brush": "B", "rect": "M", "ellipse": "Shift+M", "lasso": "L", "color": "W", "deselect": "Shift+D",
             "move": "V", "copy": "Shift+V", "transform": "Ctrl+T",
             "erase_brush": "E", "erase_rect": "Shift+E", "erase_ellipse": "Ctrl+E", "erase_lasso": "Alt+E",
             "crop": "C", "persp": "S", "crop_circle": "Shift+C", "crop_oval": "Ctrl+Shift+C", "crop_round": "Alt+C",
             "paint": "P", "view": "H"}
# Auto crop: always shows the 4 corners on the page it found (drag one if needed, Enter = crop). 'Sure' only changes the message.
AUTO_OK_SCORE = 0.6
AUTO_OK_EDGE = 0.6


def action_for(label):
    if label in ACTIONS:
        return ACTIONS[label]
    if label.startswith("Applying"):
        return "adjust", "Applied"
    if label.startswith("Resetting"):
        return "undo", "Reset to the original"
    return "info", label


def tool_kind(key):
    if key in SELECT_KEYS:
        return "select"
    if key in ERASE_KEYS:
        return "erase"
    if key in CROP_KEYS:
        return "crop"
    return {"move": "move", "copy": "copy", "transform": "resize", "pick": "pick", "paint": "paint",
            "view": "view"}.get(key, "tool")


def tool_title(key):
    if key in TOOL_TITLE:
        return TOOL_TITLE[key]
    name = NAMES.get(key, key)
    if key in SELECT_KEYS:
        return "Select: " + name
    if key in ERASE_KEYS:
        return "Erase: " + name
    return name


def dir_words(dx, dy):
    parts = []
    if dx:
        parts.append("%d px %s" % (abs(dx), "right" if dx > 0 else "left"))
    if dy:
        parts.append("%d px %s" % (abs(dy), "down" if dy > 0 else "up"))
    return ", ".join(parts)


class NoWheelSlider(QSlider):
    def wheelEvent(self, e):
        e.ignore()


class CornerPreview(QWidget):
    """A tiny sample box that shows the corners as they are now (round on / off + roundness), so the slider can be
    watched while it moves.  pct = roundness in percent of the shorter side (0 = square corners)."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self._pct = 0
        self.setFixedSize(60, 42)
        self.setToolTip("Preview of the corners")

    def set_corners(self, on, pct):
        self._pct = int(pct) if on else 0
        self.update()

    def paintEvent(self, e):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        frame = QRectF(0.5, 0.5, self.width() - 1.0, self.height() - 1.0)
        p.setPen(QPen(QColor(74, 82, 104), 1.0, Qt.PenStyle.DashLine))            # the "page" the sample box sits on
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawRoundedRect(frame, 4, 4)
        box = frame.adjusted(7, 6, -7, -6)
        r = min(box.width(), box.height()) * max(0, min(50, self._pct)) / 100.0
        path = QPainterPath()
        if r > 0.4:
            path.addRoundedRect(box, r, r)
        else:
            path.addRect(box)
        p.setPen(QPen(QColor(165, 180, 252), 1.6))
        p.setBrush(QColor(99, 102, 241, 150))
        p.drawPath(path)
        p.end()


_TEXT_SCALES = (1.0, 1.5, 2.0, 3.0, 4.0)          # Text tab > Text upscale > Bigger by
GROUP_ICONS = (("Text upscale", "textfix"), ("Color & light", "adjust"), ("Color range", "color"), ("Remove a stamp", "erase"), ("Picked colors", "dropper"),
               ("Auto shadow", "shadow"), ("Manual shadow", "brush"), ("Text & line", "textfix"),
               ("Newspaper", "picture"), ("Background of", "picture"), ("Border", "border"), ("Drop shadow", "shadow"), ("Card corners", "crop"),
               ("Layers", "layers"), ("Pictures on this page", "layers"))


class SliderRow(QWidget):
    """title + value + slider (+ small captions under it)."""
    changed = Signal(int)

    def __init__(self, title, lo, hi, value, caps=None, tip="", unit="%", parent=None):
        super().__init__(parent)
        self._default = value
        self._unit = unit
        v = QVBoxLayout(self)
        v.setContentsMargins(0, 0, 0, 2)
        v.setSpacing(1)
        top = QHBoxLayout()
        top.setSpacing(8)
        self.title = QLabel(title)
        self.title.setObjectName("sub")
        self.val = QLabel("%d%s" % (value, unit))
        self.val.setObjectName("muted")
        self.val.setStyleSheet("background: #1e2436; border-radius: 9px; padding: 1px 8px; color: #c7d2fe; font-weight: 600;")
        self.val.setMinimumWidth(46)
        self.val.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        self.btnReset = QPushButton()
        self.btnReset.setIcon(_ico("reset", 14))
        self.btnReset.setIconSize(QSize(14, 14))
        self.btnReset.setProperty("flat", True)
        self.btnReset.setToolTip("Back to %d%s" % (value, unit))
        self.btnReset.setFixedWidth(30)
        top.addWidget(self.title, 1)
        top.addWidget(self.val)
        top.addWidget(self.btnReset)
        v.addLayout(top)
        self.sl = NoWheelSlider(Qt.Orientation.Horizontal)
        self.sl.setRange(lo, hi)
        self.sl.setValue(value)
        self.sl.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        valuedit.attach(self.val, self.sl)                  # click the number, type a value, Enter
        if tip:
            self.sl.setToolTip(tip)
            self.title.setToolTip(tip)
        v.addWidget(self.sl)
        if caps:
            cap = QHBoxLayout()
            for i, text in enumerate(caps):
                lab = QLabel(text)
                lab.setObjectName("hint")
                lab.setStyleSheet("font-size: 10px;")
                if i == 1:
                    lab.setAlignment(Qt.AlignmentFlag.AlignCenter)
                elif i == 2:
                    lab.setAlignment(Qt.AlignmentFlag.AlignRight)
                cap.addWidget(lab, 1)
            v.addLayout(cap)
        self.sl.valueChanged.connect(self._on)
        self.btnReset.clicked.connect(lambda: self.sl.setValue(self._default))

    def _on(self, v):
        self.val.setText("%d%s" % (v, self._unit))
        self.changed.emit(int(v))

    def value(self):
        return self.sl.value()

    def set_value(self, v):
        self.sl.blockSignals(True)
        self.sl.setValue(int(v))
        self.sl.blockSignals(False)
        self.val.setText("%d%s" % (int(v), self._unit))


class AdjRow(QFrame):
    """swatch + name + slider (100% = original, 0% = removed, 200% = stronger / darker)."""
    changed = Signal()
    removed = Signal(str)
    activated = Signal(str)
    deactivated = Signal()
    selectRequested = Signal(str)

    def __init__(self, adj, removable=True, parent=None):
        super().__init__(parent)
        self.setObjectName("adjRow")
        self.adj = adj
        self._down = False
        v = QVBoxLayout(self)
        v.setContentsMargins(12, 10, 12, 10)
        v.setSpacing(7)
        top = QHBoxLayout()
        top.setSpacing(9)
        sw = QFrame()
        sw.setFixedSize(24, 24)
        r, g, b = adj["rgb"]
        sw.setStyleSheet("background: rgb(%d,%d,%d); border-radius: 7px; border: 1px solid #4a5268;" % (r, g, b))
        self.name = QLabel(adj["label"])
        self.name.setObjectName("sub")
        self.val = QLabel("%d%%" % adj["k"])
        self.val.setObjectName("muted")
        self.val.setMinimumWidth(40)
        self.val.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        self.btnReset = QPushButton("↺")
        self.btnReset.setProperty("flat", True)
        self.btnReset.setToolTip("Back to 100%")
        self.btnReset.setFixedWidth(30)
        top.addWidget(sw)
        top.addWidget(self.name, 1)
        top.addWidget(self.val)
        top.addWidget(self.btnReset)
        if removable:
            self.btnDel = QPushButton("✕")
            self.btnDel.setProperty("flat", True)
            self.btnDel.setToolTip("Remove this color")
            self.btnDel.setFixedWidth(30)
            self.btnDel.clicked.connect(lambda: self.removed.emit(self.adj["id"]))
            top.addWidget(self.btnDel)
        v.addLayout(top)

        self.sl = NoWheelSlider(Qt.Orientation.Horizontal)
        self.sl.setRange(0, 200)
        self.sl.setValue(int(adj["k"]))
        self.sl.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.sl.setToolTip("0 = this color fades into the paper around it.\n"
                           "100 = unchanged.   200 = " + ("stronger and clearer." if adj["type"] == "color" else "darker."))
        self.sl.valueChanged.connect(self._on_k)
        self.sl.sliderPressed.connect(self._press)
        self.sl.sliderReleased.connect(self._release)
        valuedit.attach(self.val, self.sl)                  # click the number, type a value, Enter
        v.addWidget(self.sl)
        cap = QHBoxLayout()
        for i, text in enumerate(("removed", "original", "stronger" if adj["type"] == "color" else "darker")):
            lab = QLabel(text)
            lab.setObjectName("hint")
            lab.setStyleSheet("font-size: 10px;")
            if i == 1:
                lab.setAlignment(Qt.AlignmentFlag.AlignCenter)
            elif i == 2:
                lab.setAlignment(Qt.AlignmentFlag.AlignRight)
            cap.addWidget(lab, 1)
        v.addLayout(cap)

        self.rs = None
        if adj["type"] == "color":
            rr = QHBoxLayout()
            lab = QLabel("Range")
            lab.setObjectName("hint")
            self.rs = NoWheelSlider(Qt.Orientation.Horizontal)
            self.rs.setRange(8, 90)
            self.rs.setValue(int(adj["tol"]))
            self.rs.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            self.rs.setToolTip("How wide the color match is. Raise it to also catch lighter / blurry edges.")
            self.rs.valueChanged.connect(self._on_tol)
            self.rs.sliderPressed.connect(self._press)
            self.rs.sliderReleased.connect(self._release)
            self.lblRs = QLabel("%d" % int(adj["tol"]))
            self.lblRs.setObjectName("muted")
            self.lblRs.setMinimumWidth(30)
            self.lblRs.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
            valuedit.attach(self.lblRs, self.rs)
            rr.addWidget(lab)
            rr.addWidget(self.rs, 1)
            rr.addWidget(self.lblRs)
            v.addLayout(rr)
        sr = QHBoxLayout()
        self.btnSelect = QPushButton("Select this color" if adj["type"] == "color" else "Select this shade")
        self.btnSelect.setToolTip("Make every place with this color the selection. Then Delete, Fill, Hue ... act only there.")
        self.btnSelect.clicked.connect(lambda: self.selectRequested.emit(self.adj["id"]))
        sr.addWidget(self.btnSelect)
        v.addLayout(sr)
        if adj["type"] == "color":
            to = QHBoxLayout()
            to.setSpacing(8)
            self.btnTo = QPushButton("Change to...")
            self.btnTo.setToolTip("Turn this color into another one (red text -> green ...). Shading stays.")
            self.swTo = QFrame()
            self.swTo.setFixedSize(22, 22)
            self.btnToClear = QPushButton("\u2715")
            self.btnToClear.setProperty("flat", True)
            self.btnToClear.setFixedWidth(30)
            self.btnToClear.setToolTip("Do not change the color")
            to.addWidget(self.btnTo)
            to.addWidget(self.swTo)
            to.addStretch(1)
            to.addWidget(self.btnToClear)
            v.addLayout(to)
            self.btnTo.clicked.connect(self._pick_to)
            self.btnToClear.clicked.connect(self._clear_to)
            self._paint_to()
        self.btnReset.clicked.connect(lambda: self.sl.setValue(100))

    def _paint_to(self):
        to = self.adj.get("to")
        if to:
            self.swTo.setStyleSheet("background: rgb(%d,%d,%d); border-radius: 6px; border: 1px solid #4a5268;" % tuple(to))
        else:
            self.swTo.setStyleSheet("background: transparent; border-radius: 6px; border: 1px dashed #4a5268;")
        self.btnToClear.setVisible(bool(to))

    def _pick_to(self):
        from PySide6.QtGui import QColor as _QC
        cur = self.adj.get("to") or self.adj["rgb"]
        c = QColorDialog.getColor(_QC(*cur), self, "Change this color to")
        if c.isValid():
            self.adj["to"] = [c.red(), c.green(), c.blue()]
            self._paint_to()
            self.changed.emit()

    def _clear_to(self):
        self.adj["to"] = None
        self._paint_to()
        self.changed.emit()

    def _on_k(self, v):
        self.adj["k"] = int(v)
        self.val.setText("%d%%" % v)
        self.changed.emit()

    def _on_tol(self, v):
        self.adj["tol"] = float(v)
        self.lblRs.setText("%d" % v)
        self.changed.emit()

    def _press(self):
        self._down = True
        self.activated.emit(self.adj["id"])

    def _release(self):
        self._down = False
        if not self.underMouse():
            self.deactivated.emit()

    def enterEvent(self, e):
        self.activated.emit(self.adj["id"])
        super().enterEvent(e)

    def leaveEvent(self, e):
        if not self._down:
            self.deactivated.emit()
        super().leaveEvent(e)

    def set_highlight(self, on):
        self.setProperty("hl", bool(on))
        self.style().unpolish(self)
        self.style().polish(self)


class ColorList(QWidget):
    """Eyedropper results: one row per clicked colour (+ one group for black / gray shades)."""
    changed = Signal()
    removeAdj = Signal(str)
    removeBands = Signal()
    clearAll = Signal()
    activated = Signal(str)
    deactivated = Signal()
    selectAdj = Signal(str)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.hover_id = None
        self.scroll = None
        self.lay = QVBoxLayout(self)
        self.lay.setContentsMargins(0, 0, 0, 0)
        self.lay.setSpacing(8)
        head = QHBoxLayout()
        t = QLabel("Picked colors")
        t.setObjectName("sub")
        self.btnClear = QPushButton("Clear")
        self.btnClear.setProperty("flat", True)
        self.btnClear.clicked.connect(self.clearAll.emit)
        head.addWidget(t, 1)
        head.addWidget(self.btnClear)
        self.lay.addLayout(head)
        self.hint = QLabel(COLOR_HINT)
        self.hint.setObjectName("hint")
        self.hint.setWordWrap(True)
        self.lay.addWidget(self.hint)
        self.lay.addStretch(1)
        self._rows = {}
        self._group = None
        self._group_lay = None
        self._band_rows = []
        self._refresh()

    def _refresh(self):
        empty = not self._rows and self._group is None
        self.hint.setVisible(empty)
        self.btnClear.setVisible(not empty)

    def _insert(self, w):
        self.lay.insertWidget(self.lay.count() - 1, w)

    def _see(self, w):
        sc = self.scroll
        if sc is not None:
            sc.ensureWidgetVisible(w)

    def _wire(self, row):
        row.changed.connect(self.changed.emit)
        row.activated.connect(self._act)
        row.selectRequested.connect(self.selectAdj.emit)
        row.deactivated.connect(self._deact)

    def _act(self, aid):
        self.hover_id = aid
        self.activated.emit(aid)

    def _deact(self):
        self.hover_id = None
        self.deactivated.emit()

    def add_color(self, adj):
        row = AdjRow(adj, removable=True)
        self._wire(row)
        row.removed.connect(self.removeAdj.emit)
        self._rows[adj["id"]] = row
        self._insert(row)
        self._refresh()
        self.flash(adj["id"])
        return row

    def remove_color(self, aid):
        row = self._rows.pop(aid, None)
        if row is not None:
            row.setParent(None)
            row.deleteLater()
        self._refresh()

    # black / gray shades: one group, one slider per shade the user clicked
    def _ensure_group(self):
        if self._group is not None:
            return
        g = QFrame()
        g.setObjectName("group")
        gl = QVBoxLayout(g)
        gl.setContentsMargins(10, 10, 10, 10)
        gl.setSpacing(8)
        head = QHBoxLayout()
        lab = QLabel("Black & gray shades")
        lab.setObjectName("sub")
        btn = QPushButton("✕")
        btn.setProperty("flat", True)
        btn.setToolTip("Remove these shades")
        btn.setFixedWidth(30)
        btn.clicked.connect(self.removeBands.emit)
        head.addWidget(lab, 1)
        head.addWidget(btn)
        gl.addLayout(head)
        note = QLabel("Click another shade in the picture to add its slider.")
        note.setObjectName("info")
        note.setWordWrap(True)
        gl.addWidget(note)
        self._group = g
        self._group_lay = gl
        self._band_rows = []
        self._insert(g)

    def add_band(self, band, hl=False):
        self._ensure_group()
        row = AdjRow(band, removable=False)
        self._wire(row)
        self._group_lay.addWidget(row)
        self._band_rows.append(row)
        self._refresh()
        if hl:
            self.highlight_band(len(self._band_rows) - 1)
        return row

    def remove_bands(self):
        if self._group is not None:
            self._group.setParent(None)
            self._group.deleteLater()
        self._group = None
        self._group_lay = None
        self._band_rows = []
        self._refresh()

    def has_bands(self):
        return self._group is not None

    def highlight_band(self, i):
        for j, r in enumerate(self._band_rows):
            r.set_highlight(j == i)
        if 0 <= i < len(self._band_rows):
            self.scroll.ensureWidgetVisible(self._band_rows[i])
            QTimer.singleShot(1800, self._unhighlight_bands)

    def _unhighlight_bands(self):
        for r in self._band_rows:
            try:
                r.set_highlight(False)
            except RuntimeError:
                pass

    def flash(self, aid):
        row = self._rows.get(aid)
        if row is None:
            return
        row.set_highlight(True)
        self.scroll.ensureWidgetVisible(row)

        def off():
            try:
                row.set_highlight(False)
            except RuntimeError:
                pass
        QTimer.singleShot(1500, off)

    def rebuild(self, adjs):
        for aid in list(self._rows):
            self.remove_color(aid)
        self.remove_bands()
        self.hover_id = None
        for a in adjs:
            if a["type"] == "color":
                self.add_color(a)
        for a in adjs:
            if a["type"] == "band":
                self.add_band(a)
        self._refresh()


class DragHandle(QPushButton):
    """Press and drag from here: the picture (with your edits) goes to Explorer, WhatsApp Web, Paint ..."""

    def __init__(self, card):
        super().__init__("Drag out")
        self.card = card
        self._press = None
        self.setToolTip("Press and drag to take this picture (with your edits) to Explorer, "
                        "WhatsApp Web, Paint, a folder ...")
        self.setCursor(Qt.CursorShape.OpenHandCursor)

    def enterEvent(self, e):
        self.card.prepare_export()          # the file is made while the mouse is still on its way
        super().enterEvent(e)

    def mousePressEvent(self, e):
        self._press = e.position().toPoint()
        self.card.prepare_export()
        super().mousePressEvent(e)

    def mouseMoveEvent(self, e):
        if self._press is not None and (e.buttons() & Qt.MouseButton.LeftButton) and \
                (e.position().toPoint() - self._press).manhattanLength() >= QApplication.startDragDistance():
            self._press = None
            self.card.begin_drag(self)
            self.setDown(False)
            return
        super().mouseMoveEvent(e)

    def mouseReleaseEvent(self, e):
        self._press = None
        super().mouseReleaseEvent(e)




class _SideSync(QObject):
    moved = Signal(int)
    panelChanged = Signal(bool)                # the Panel button (show / hide the side panel) was pressed on one picture


_SIDE_SYNC = None


def side_sync():
    """One object all pictures listen to: drag the panel bar on one picture and the others follow."""
    global _SIDE_SYNC
    if _SIDE_SYNC is None:
        _SIDE_SYNC = _SideSync()
    return _SIDE_SYNC


EYE_ROLE = Qt.ItemDataRole.UserRole + 1
MAIN_ROW = -1                                   # id of the fixed "Main page" row at the bottom of the layers list
EYE_W = 40


def eye_rect(row_rect):
    """The eye button at the right end of a layer row."""
    return QRect(row_rect.right() - EYE_W + 1, row_rect.top(), EYE_W, row_rect.height())


class _EyeDelegate(QStyledItemDelegate):
    """Draws the normal row, then an eye on the right: open eye = layer shown, eye with a slash = hidden (like Photoshop)."""

    def paint(self, p, opt, idx):
        super().paint(p, opt, idx)
        if idx.data(Qt.ItemDataRole.UserRole) == MAIN_ROW:
            return                                          # the page itself cannot be hidden
        shown = bool(idx.data(EYE_ROLE))
        r = eye_rect(opt.rect)
        c = r.center()
        col = opt.palette.color(opt.palette.ColorRole.HighlightedText if opt.state & QStyle.StateFlag.State_Selected
                                else opt.palette.ColorRole.Text)
        p.save()
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        if not shown:
            col.setAlpha(110)
        pen = QPen(col, 1.8)
        pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        p.setPen(pen)
        w, h = 11.0, 7.0
        path = QPainterPath()
        path.moveTo(c.x() - w, c.y())
        path.quadTo(c.x(), c.y() - h * 2.0, c.x() + w, c.y())
        path.quadTo(c.x(), c.y() + h * 2.0, c.x() - w, c.y())
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawPath(path)
        if shown:
            p.setBrush(col)
            p.drawEllipse(QPointF(c.x(), c.y()), 3.4, 3.4)
        else:
            p.drawLine(QPointF(c.x() - w, c.y() + h + 1), QPointF(c.x() + w, c.y() - h - 1))
        p.restore()

    def sizeHint(self, opt, idx):
        sz = super().sizeHint(opt, idx)
        sz.setWidth(sz.width() + EYE_W)
        return sz


class LayerList(QListWidget):
    """The layers list: drag a row up or down to change which layer is in front (top of the list = front).
    The eye at the right of a row shows / hides the layer (Alt + click = show only this layer)."""
    reordered = Signal()
    eyeClicked = Signal(int, bool)                  # layer id, Alt held

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setDragDropMode(QAbstractItemView.DragDropMode.InternalMove)
        self.setDefaultDropAction(Qt.DropAction.MoveAction)
        self.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)      # Ctrl + click = several layers
        self.setVerticalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
        self.setSpacing(2)
        self.setItemDelegate(_EyeDelegate(self))

    def _eye_hit(self, e):
        it = self.itemAt(e.position().toPoint())
        if it is not None and it.data(Qt.ItemDataRole.UserRole) != MAIN_ROW and eye_rect(self.visualItemRect(it)).contains(e.position().toPoint()):
            return it
        return None

    def mousePressEvent(self, e):
        it = self._eye_hit(e)
        if it is not None and e.button() == Qt.MouseButton.LeftButton:
            self.eyeClicked.emit(int(it.data(Qt.ItemDataRole.UserRole)),
                                 bool(e.modifiers() & Qt.KeyboardModifier.AltModifier))
            e.accept()
            return
        super().mousePressEvent(e)

    def mouseDoubleClickEvent(self, e):
        if self._eye_hit(e) is not None:
            e.accept()
            return
        super().mouseDoubleClickEvent(e)

    def mouseMoveEvent(self, e):
        self.viewport().setCursor(Qt.CursorShape.PointingHandCursor if self._eye_hit(e) is not None
                                  else Qt.CursorShape.ArrowCursor)
        super().mouseMoveEvent(e)

    def dropEvent(self, e):
        super().dropEvent(e)
        self.reordered.emit()


class Card(QWidget):
    TAB_ADJUST, TAB_COLOR, TAB_SHADOW, TAB_TEXT, TAB_PICTURE, TAB_TEXTBOX, TAB_LAYERS, TAB_BORDER, TAB_NUMBERS = range(9)   # order of the side tabs
    SIDE_W = 350                                                                     # width of the side panel (shared, drag to change)
    NARROW_W = 720                                                                   # a narrower picture card: the panel goes UNDER the picture
    SHORT_H = 520                                                                    # a lower card: the hint line is hidden (warnings still show)
    PANEL_USER = None                                                                # None = automatic; True / False = chosen with the Panel button (all pictures)
    editedChanged = Signal(object)
    removeRequested = Signal(object)
    copyRequested = Signal(object)
    printRequested = Signal(object)
    pasteRequested = Signal()
    saveRequested = Signal(object)
    saveAsRequested = Signal(object)
    saveAllRequested = Signal()
    pdfAllRequested = Signal()
    applyAllRequested = Signal(object)
    applyTabRequested = Signal(object, str)          # (card, "adjust" | "color" | "shadow" | "text")
    message = Signal(str)
    exportReady = Signal()

    def __init__(self, path, name=None, parent=None):
        super().__init__(parent)
        self.uid = uuid.uuid4().hex
        self.path = path
        self.name = name or os.path.basename(path)
        self.runner = None                         # set by the window: slow work shows a progress bar
        self.base = None
        self.prev = None
        self.scale = 1.0
        self.adjs = []
        self.look = core.new_look()
        self.shadow_opts = dict(core.SHADOW_DEFAULTS)
        self.fill_rgb = (255, 255, 255)
        self.sel = None                            # selection mask at preview size (or None)
        self._last_box = None                      # the Box selection made last (rounded corners can still be changed)
        self.sel_mode = "add"
        self._sel_ver = 0
        self.undo = []
        self.redo = []
        self._cur_snap = None
        self._gest = False
        self.ops = 0
        self._shadow_done = False
        self._shadow_busy = False
        self._shadow_again = False
        self.layers = []                           # pictures placed on the page (signature, stamp ...), each its own layer
        self.ctx = None                            # id of the picture layer that is being edited (None = the page)
        self.alpha = None                          # transparency of that layer ('L'); self.base is then the layer's colours
        self.palpha = None                         # transparency of the PAGE after a crop to a shape ('L', None = fully solid)
        self._stash = None                         # the page's own state while a layer is edited
        self._hide_layer = None                    # a layer that is being moved is not drawn twice
        self._place_id = None
        self.sel_layer = None
        self.sel_group = set()                 # Ctrl + click: several layers that are edited together
        self._layer_seq = 0
        self._bg_busy = False
        self._bg_again = False
        self.shadow_src = None                     # picture before shadow removal: lets the shadow options be changed later
        self.last_action = None                    # the last setting changed: what 'apply to all' copies
        self.keep_ink = True
        self._cr = None                            # the last Color range click (so Fuzziness can redo it)
        self._cr_timer = QTimer(self)
        self._cr_timer.setSingleShot(True)
        self._cr_timer.setInterval(70)
        self._cr_timer.timeout.connect(self._recompute_color_range)
        self._pending = None
        self._auto_back = False                    # a picture was opened only to crop it: go back to the page afterwards
        self._focus_id = None
        self._hl_key = None
        self._pick_pending = False                  # an Eyedropper pick is being turned into a selection
        self.clone_src = None
        self.clone_off = None
        self._size_init = False
        self._export = None
        self._exporting = False
        self._drag_wait = None
        self._lab = None
        self._cache = {}
        self._loaded = False
        self._failed = False
        self._loading = False
        self.origin = "file"                      # 'file' = opened from the disk, 'phone' / 'paste' = has no file of its own to replace
        self.orig_path = None                      # backup of the original file once 'Save' has replaced it
        self._orig_q = None                        # the original picture (QImage) for the comparison, made once
        self._dead = False                         # removed from the window: late results of background work are dropped
        self._tool = "view"
        self._ver = 0
        self._saved_ver = -1
        self._view_gen = 0
        self._rendering = False
        self._again = False
        self.saved_path = None
        self._lcache = {}                          # per-layer warped patches: moving / typing in one layer re-makes only that layer
        self._base_cache = None                    # (key, refs, picture before the layers): layer work never redoes the page maths
        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.setInterval(25)
        self._timer.timeout.connect(self._render_now)
        self._focus_timer = QTimer(self)           # pointing at colour rows: wait a moment before redrawing
        self._focus_timer.setSingleShot(True)
        self._focus_timer.setInterval(110)
        self._focus_timer.timeout.connect(self._render_now)
        self._gest_timer = QTimer(self)            # a slider drag = ONE undo step
        self._gest_timer.setSingleShot(True)
        self._gest_timer.setInterval(700)
        self._gest_timer.timeout.connect(self._end_gesture)
        self.sel_main = False                      # Ctrl + click on the empty page: the page is edited together with the layers
        self._tgt_busy = self._tgt_again = False
        self._tgt_timer = QTimer(self)             # sliders on selected layers: made a moment after the last move
        self._tgt_timer.setSingleShot(True)
        self._tgt_timer.setInterval(130)
        self._tgt_timer.timeout.connect(self._target_apply)
        self._bg_timer = QTimer(self)              # background-removal sliders: re-cut a moment after the last move
        self._bg_timer.setSingleShot(True)
        self._bg_timer.setInterval(160)
        self._bg_timer.timeout.connect(self._bg_apply)
        self._shadow_timer = QTimer(self)          # shadow sliders: re-apply live, a moment after the last move
        self._shadow_timer.setSingleShot(True)
        self._shadow_timer.setInterval(450)
        self._shadow_timer.timeout.connect(lambda: self._auto_shadow(live=True))
        self._type_timer = QTimer(self)            # typing in a text box: make the picture of the text a moment after the last key
        self._type_timer.setSingleShot(True)
        self._type_timer.setInterval(180)
        self._type_timer.timeout.connect(self._inline_flush)
        self._vertical = None                      # panel under (True) / beside (False) the picture; None = not placed yet
        self._panel_shown = None
        self._short = False
        self._hint_warn = False
        self._build()
        self._load_prefs()

    # ------------------------------------------------------------------ ui helpers
    def _segmented(self, items, current, on_pick):
        """A row of checkable buttons where exactly one is on (like Original | Black | Blue).  -> (QButtonGroup, layout)"""
        grp = QButtonGroup(self)
        grp.setExclusive(True)
        row = QHBoxLayout()
        row.setSpacing(4)
        for i, (text, tip) in enumerate(items):
            b = QPushButton(text)
            b.setCheckable(True)
            b.setToolTip(tip)
            grp.addButton(b, i)
            row.addWidget(b, 1)
        grp.button(max(0, min(len(items) - 1, int(current)))).setChecked(True)
        grp.idClicked.connect(on_pick)
        return grp, row

    @staticmethod
    def _label(text, obj="muted"):
        lab = QLabel(text)
        lab.setObjectName(obj)
        return lab

    @staticmethod
    def _sep():
        f = QFrame()
        f.setObjectName("vsep")
        f.setFixedSize(1, 22)
        return f

    def _menu_button(self, text, entries, tip="", ico=None, keys=""):
        b = QToolButton()
        b.setText(text + "  ▾")
        b.setToolTip(tip)
        b.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        b.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextOnly)
        m = QMenu(b)
        for e in entries:
            if e is None:
                m.addSeparator()
                continue
            label, cb = e
            act = m.addAction(label)
            act.triggered.connect(lambda _=False, cb=cb: cb())
        b.setMenu(m)
        b.base_text = text
        b.base_tip = tip
        if ico:                                   # icon only (a tiny arrow shows it opens a menu); name + keys in the tooltip
            b.setIcon(_ico(ico, 20, caret=True))
            b.setIconSize(QSize(22, 22))
            b.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
            b.setText(text)
            b.setProperty("lbl", True)
            b.iconmenu = True
            b.setToolTip(text + ("   " + keys if keys else "") + ("\n" + tip if tip else ""))
            b.base_tip = b.toolTip()
        return b

    def _icon_pass(self):
        """Icon-driven top rows: every button gets an icon; names, keys and the old long help live in the tooltip."""
        def S(btn, name, text, keys="", label=None):
            old = btn.toolTip()
            _style_btn(btn, name, text, keys, label=label, extra_tip=old if len(old) > 60 else "")
        S(self.btnUndo, "undo", "Undo", "Ctrl+Z")
        S(self.btnRedo, "redo", "Redo", "Ctrl+Y")
        S(self.btnReset, "reset", "Reset to the original")
        S(self.btnCompare, "compare", "Compare with the original", "Q")
        S(self.btnPreview, "eye", "Real-quality preview", "F")
        S(self.btnUpscale, "upscale", "Upscale", "U")
        S(self.btnResize, "resize", "Resize: type the size in px / mm / cm / inch", "Ctrl+Alt+I")
        S(self.btnRemove, "trash", "Remove from the list", "Del")
        S(self.btnPanel, "panel", "Show / hide the side panel", "Ctrl+B")
        S(self.btnHand, "hand", "Hand: drag the picture", "H")
        S(self.btnPaint, "brush", "Color brush", "P")
        S(self.btnLayerTop, "layer", "New layer from the selection", "Ctrl+J")
        S(self.btnText, "text", "Text box", "T")
        S(self.btnLayerDone, "prev", "Back to the page", "Esc", label="Back")
        S(self.btnApply, "check", "Apply", "Enter", label="Apply")
        S(self.btnCancel, "close", "Cancel", "Esc", label="Cancel")
        for b_, word in ((self.btnHand, "Hand"), (self.btnPaint, "Paint"),
                         (self.btnLayerTop, "Layer"), (self.btnText, "Text")):
            _label_btn(b_, word)
        for b in (self.btnLayerDone, self.btnApply, self.btnCancel):
            b.setProperty("ico", False)
            b.style().unpolish(b)
            b.style().polish(b)

    def _mark(self, w, on):
        w.setProperty("active", bool(on))
        w.style().unpolish(w)
        w.style().polish(w)

    def _page(self):
        """A scrollable tab page. Returns (scroll area, layout to fill)."""
        sc = QScrollArea()
        sc.setWidgetResizable(True)
        sc.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        host = QWidget()
        lay = QVBoxLayout(host)
        lay.setContentsMargins(0, 2, 4, 4)
        lay.setSpacing(6)
        sc.setWidget(host)
        return sc, lay

    def _group_box(self, title=None, collapsed=False, collapsible=True):
        """A framed group.  With a title it is a drop-down: click the title to fold / unfold it.  Returns (frame, layout)."""
        f = QFrame()
        f.setObjectName("group")
        outer = QVBoxLayout(f)
        outer.setContentsMargins(8, 3, 8, 7)
        outer.setSpacing(2)
        _gi = next((v for k, v in GROUP_ICONS if title and title.startswith(k)), None)
        if _gi:
            f.setStyleSheet("QFrame#group { border-left: 3px solid %s; }" % _ico_color(_gi))
        body = QWidget()
        l = QVBoxLayout(body)
        l.setContentsMargins(0, 0, 0, 0)
        l.setSpacing(5)
        if title and collapsible:
            hdr = QPushButton(("\u25b8  " if collapsed else "\u25be  ") + title)
            hdr.setProperty("gh", True)
            if _gi:
                hdr.setIcon(_ico(_gi, 16))
                hdr.setIconSize(QSize(16, 16))
            hdr.setCursor(Qt.CursorShape.PointingHandCursor)
            hdr.setToolTip("Click to fold / unfold")

            def toggle(_=False, hdr=hdr, body=body, title=title):
                show = not body.isVisible()
                body.setVisible(show)
                hdr.setText(("\u25be  " if show else "\u25b8  ") + title)
            hdr.clicked.connect(toggle)
            outer.addWidget(hdr)
            body.setVisible(not collapsed)
            f.expand = lambda body=body, hdr=hdr, title=title: (body.setVisible(True), hdr.setText("\u25be  " + title))
        elif title:
            t = QLabel(title)
            t.setObjectName("sub")
            outer.addWidget(t)
        outer.addWidget(body)
        return f, l

    def _tab_apply_btn(self, tab, text):
        """The 'apply this tab to all pictures' button at the bottom of a tab."""
        btn = QPushButton(text)
        btn.setIcon(_ico("apply", 16, normal="#ffffff"))
        btn.setMinimumHeight(34)
        btn.setToolTip("Copies ALL the settings of this tab (every slider on it) from this picture to all the other pictures.\n"
                       "Crop, erase, move ... and the other tabs are never touched.")
        btn.clicked.connect(lambda _c=False, t=tab: self.applyTabRequested.emit(self, t))
        if not hasattr(self, "_tab_apply_btns"):
            self._tab_apply_btns = []
        self._tab_apply_btns.append(btn)
        return btn

    def _scope_label(self):
        box = QWidget()
        bl = QVBoxLayout(box)
        bl.setContentsMargins(0, 0, 0, 0)
        bl.setSpacing(4)
        lab = QLabel("")
        lab.setObjectName("info")
        lab.setWordWrap(True)
        self._scope_labels.append(lab)
        btn = QPushButton("Apply to the selection")
        btn.setProperty("accent", True)
        btn.setIcon(_ico("check", 16, normal="#ffffff"))
        btn.setToolTip("Makes these changes part of the picture. They stay when you deselect (undo with Ctrl+Z).\n"
                       "If you deselect without pressing this, it is applied automatically.")
        btn.clicked.connect(lambda: self._bake(None, True))
        self._bake_btns.append(btn)
        bl.addWidget(lab)
        bl.addWidget(btn)
        return box

    def _pending_settings(self):
        return core.active_adjs(self.adjs) or core.look_edited(self.look)

    def _bake(self, then=None, manual=False):
        """Settings made with a selection active are written into the picture (inside the selection) before the
        selection goes away / changes, so they never spill over to the whole picture.  Returns True when it
        started (then() is called when finished)."""
        if not self._loaded or not self._pending_settings() or (manual and self.sel is None):
            if manual:
                self._warn("Nothing to apply: select something and change a setting first.")
            return False
        # Settings made with NO selection belong to the whole picture: they are written into it now (whole picture),
        # otherwise the new selection would take them over and the rest of the picture would go back to how it was.
        whole = self.sel is None
        a0, l0, sel0, base0 = copy.deepcopy(self.adjs), dict(self.look), self.sel, self.base
        self._checkpoint()                           # one undo step brings the settings back
        self.adjs = []
        self.look = core.new_look()
        self.colors.rebuild(self.adjs)
        self._sync_sliders()

        def make(progress):
            return core.render_full(base0, a0, l0, sel0), sel0
        self._edit_base("Applying your changes to the whole picture" if whole else "Applying to the selection", make,
                        after=then, checkpoint=False,
                        msg=("Applied to the selection." if manual else
                             ("Your changes so far are part of the picture now. New changes go only to the selection."
                              if whole else None)))
        return True

    def _look_row(self, key, title, lo, hi, caps, tip, unit="%"):
        row = SliderRow(title, lo, hi, self.look[key], caps, tip, unit)
        row.changed.connect(lambda v, k=key: self._set_look(k, v))
        self.lookRows[key] = row
        return row

    # ------------------------------------------------------------------ build
    def _build(self):
        self.lookRows = {}
        self._scope_labels = []
        self._bake_btns = []
        root = QVBoxLayout(self)
        root.setContentsMargins(10, 6, 8, 4)
        root.setSpacing(4)
        self._root = root
        self._r1 = None

        # --- row 1: name + history
        r1 = QHBoxLayout()
        r1.setSpacing(8)
        self.lblName = ElidedLabel(self.name)
        self.lblName.setObjectName("title")
        self.lblInfo = self._label("")
        self.lblState = self._label("")
        self.btnUndo = QPushButton("↶ Undo")
        self.btnUndo.setToolTip("Undo one step (Ctrl+Z)")
        self.btnRedo = QPushButton("Redo ↷")
        self.btnRedo.setToolTip("Redo one step (Ctrl+Y or Ctrl+Shift+Z)")
        self.btnReset = QPushButton("Reset")
        self.btnReset.setToolTip("Back to the original picture")
        self.btnCompare = QPushButton("Compare")
        self.btnCompare.setCheckable(True)
        self.btnCompare.setToolTip("Show the original on the left and the edited picture on the right, in the picture itself.\n"
                                   "Click again to switch it off.   Key: Q  (Shift+Q = slider / side by side)")
        self.btnCompare.hide()                      # only a picture that was changed has something to compare
        self.btnCmpMode = QPushButton("Slider")
        self.btnCmpMode.setToolTip("Slider (drag the line)  /  Side by side   (Shift+Q)")
        self.btnCmpMode.hide()
        self._cmp = None                            # the overlay while comparing
        self.btnPreview = QPushButton("Preview")
        self.btnPreview.setCheckable(True)
        self.btnPreview.setToolTip("Real quality: shows the picture with every real pixel, exactly as Save, Copy and drag-out will give it.\n"
                                   "(While you edit, a big picture is shown a little smaller to stay fast.)  Zoom in with Ctrl+1 = 100%.\n"
                                   "Click again to switch it off.   Key: F")
        self.btnPreview.hide()
        self._fq = None                             # the overlay while the real-quality preview is on
        self.btnUpscale = QPushButton("Upscale")
        self.btnUpscale.setToolTip("Make the picture bigger and keep it sharp. Every click = one more step "
                                   "(set the step in Settings > Upscale step).   Key: U   (Ctrl+Z undoes it)")
        self.btnUpscale.hide()
        self.btnResize = QPushButton("Resize")
        self.btnResize.setToolTip("Set an exact size in px, mm, cm or inch (the unit is in Settings > Units).   Key: Ctrl+Alt+I   (Ctrl+Z undoes it)")
        self.btnResize.hide()
        self.btnRemove = QPushButton("Remove")
        self.btnRemove.setProperty("danger", True)
        self.btnRemove.setToolTip("Remove this picture from the list (the file on the disk is not touched)")
        self.btnPanel = QPushButton("Panel")
        self.btnPanel.setCheckable(True)
        self.btnPanel.setChecked(True)
        self.btnPanel.setToolTip("Show / hide the side panel (Adjust, Color, Shadow ...) to give the picture more room")
        self._r1 = r1
        r1.addWidget(self.lblName)
        r1.addWidget(self.lblInfo)
        r1.addWidget(self.lblState)
        r1.addStretch(1)
        for b in (self.btnPanel, self.btnCompare, self.btnCmpMode, self.btnPreview, self.btnUpscale, self.btnResize, self.btnUndo, self.btnRedo, self.btnReset, self.btnRemove):
            r1.addWidget(b)
        root.addLayout(r1)

        # --- row 2: tool menus
        r2 = FlowLayout(hspacing=6, vspacing=6)
        self.btnHand = QPushButton("Hand")
        self.btnHand.setCheckable(True)
        self.btnHand.setChecked(True)
        self.btnHand.setToolTip("Drag the picture (H).  Space + drag works in every tool.")
        self.btnPaint = QPushButton("Color Brush")
        self.btnPaint.setCheckable(True)
        self.btnPaint.setToolTip("Paint with a color (P). Inside the selection only - or anywhere if nothing is selected.")
        T = self.choose_tool
        self.menuSelect = self._menu_button("Select", [
            ("Brush select\tB", lambda: T("brush")),
            ("Box\tM", lambda: T("rect")), ("Ellipse\tShift+M", lambda: T("ellipse")),
            ("Freehand\tL", lambda: T("lasso")), ("Color range\tW", lambda: T("color")),
            ("Deselect brush\tShift+D", lambda: T("deselect")),
            None, ("Select all\tCtrl+A", self.select_all), ("Deselect\tCtrl+D", self.deselect),
            ("Inverse\tCtrl+Shift+I", self.invert_selection), None,
            ("New layer from selection\tCtrl+J", lambda: self.layer_from_selection(False)),
            ("Cut selection to a layer\tCtrl+Shift+J", lambda: self.layer_from_selection(True))], "Ways to select a part of the picture", "select", "B / M / L / W")
        self.menuMove = self._menu_button("Move", [
            ("Move\tV", lambda: T("move")), ("Copy\tShift+V", lambda: T("copy")),
            ("Transform\tCtrl+T", self.start_transform)], "Move, copy or resize the selection", "move", "V")
        self.menuErase = self._menu_button("Erase", [
            ("Brush\tE", lambda: T("erase_brush")), ("Box\tShift+E", lambda: T("erase_rect")),
            ("Ellipse\tCtrl+E", lambda: T("erase_ellipse")), ("Freehand\tAlt+E", lambda: T("erase_lasso")), None,
            ("Delete selection\tDel", self.delete_selection),
            ("Fill with color", self.fill_selection)], "Remove things; the place is filled from around it", "erase", "E")
        self.menuCrop = self._menu_button("Crop", [
            ("Auto crop (find the page, then fix the corners)\tA", lambda: self.auto_crop()), None,
            ("Crop\tC", lambda: T("crop")), ("Straighten (4 corners)\tS", lambda: T("persp")), None,
            ("To circle\tShift+C", lambda: T("crop_circle")), ("To oval\tCtrl+Shift+C", lambda: T("crop_oval")),
            ("To rounded box\tAlt+C", lambda: T("crop_round")), ("To selection shape\tAlt+X", self.crop_to_selection), None,
            ("Rotate left\tShift+R", lambda: self.rotate(90.0)), ("Rotate right\tR", lambda: self.rotate(-90.0))],
            "Crop (also a picture you placed: signature, stamp ...) to a box, circle, oval, rounded box or any selected shape; "
            "straighten a photographed page; rotate", "crop", "A auto / C crop")
        self.menus = {"select": self.menuSelect, "move": self.menuMove, "erase": self.menuErase, "crop": self.menuCrop}
        self.btnLayerDone = QPushButton("◀  Back to the page")
        self.btnLayerDone.setProperty("accent", True)
        self.btnLayerDone.setToolTip("You are editing one picture on its own. Click to go back to the whole page.")
        self.btnLayerDone.hide()
        self.btnApply = QPushButton("Apply  (Enter)")
        self.btnApply.setProperty("accent", True)
        self.btnCancel = QPushButton("Cancel  (Esc)")
        self.btnApply.hide()
        self.btnCancel.hide()
        self.lblZoom = QLabel("100%")
        self.lblZoom.setObjectName("muted")
        self.lblZoom.setMinimumWidth(48)
        self.lblZoom.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        self.lblZoom.setToolTip("Zoom: Ctrl + mouse wheel,  Ctrl +/-,  Ctrl+0 = fit,  Ctrl+1 = 100%")
        r2.addWidget(self.btnHand)
        r2.addWidget(self._sep())
        for w in (self.menuSelect, self.menuMove, self.btnPaint, self.menuErase, self.menuCrop):
            r2.addWidget(w)
        self.btnLayerTop = QPushButton("\u29c9  Layer")
        self.btnLayerTop.setToolTip("Selected area becomes a layer (Ctrl+J).  Then click it in the Layers tab to work on it alone.")
        self.btnLayerTop.clicked.connect(lambda: self.layer_from_selection(False))
        r2.addWidget(self.btnLayerTop)
        self.btnText = QPushButton("T  Text box")
        self.btnText.setToolTip("Text box (T): write Bangla / English on the page. Click it any time to move, resize, rotate, Alt + drag = copy, double click = edit.")
        r2.addWidget(self.btnText)
        r2.addSpacing(10)
        r2.addWidget(self.btnLayerDone)
        r2.addWidget(self.btnApply)
        r2.addWidget(self.btnCancel)
        r2.addStretch(1)
        r2.addWidget(self.lblZoom)
        root.addLayout(r2)
        self._icon_pass()

        # --- row 3: options of the chosen tool
        self.optsA = QWidget()
        a = FlowLayout(self.optsA, hspacing=8, vspacing=6)
        self.modeBox = QWidget()
        mb = QHBoxLayout(self.modeBox)
        mb.setContentsMargins(0, 0, 0, 0)
        mb.setSpacing(4)
        self.modeGroup = QButtonGroup(self)
        self.modeGroup.setExclusive(True)
        self.modeBtns = []
        for i, (text, tip) in enumerate((("New", "A new shape replaces the selection"),
                                         ("Add", "New shapes are added to the selection (Shift)"),
                                         ("Subtract", "New shapes are taken OUT of the selection (Alt)"),
                                         ("Intersect", "Keep only where the old and the new shape overlap"))):
            b = QPushButton(text)
            b.setCheckable(True)
            b.setToolTip(tip)
            self.modeGroup.addButton(b, i)
            self.modeBtns.append(b)
            mb.addWidget(b)
        self.modeBtns[1].setChecked(True)
        a.addWidget(self.modeBox)
        self.tfBox = QWidget()
        tfl = FlowLayout(self.tfBox, hspacing=4, vspacing=4)
        self.tfGroup = QButtonGroup(self)
        self.tfGroup.setExclusive(True)
        self.tfBtns = {}
        for key, text, tip in (("free", "Scale / Rotate", "Resize, rotate, move (Shift + corner handle keeps the original ratio)"),
                               ("skew", "Skew", "Slide a side along itself to slant the part"),
                               ("distort", "Distort", "Drag any corner or side anywhere - makes a crooked part straight"),
                               ("perspective", "Perspective", "Drag a corner: the neighbouring corners move the opposite way"),
                               ("warp", "Warp", "A net of 25 points (corners, middle of each side and the middle of the picture): pull points to bend it")):
            b = QPushButton(text)
            b.setCheckable(True)
            b.setToolTip(tip)
            b.clicked.connect(lambda _=False, k=key: self.set_tf_mode(k))
            self.tfGroup.addButton(b)
            self.tfBtns[key] = b
            tfl.addWidget(b)
        self.tfBtns["free"].setChecked(True)
        for text, tip, fn in (("⟲ 90°", "Rotate 90° left (Ctrl+Alt+Left)", lambda: self.tf_rotate(-90)),
                              ("⟳ 90°", "Rotate 90° right (Ctrl+Alt+Right)", lambda: self.tf_rotate(90)),
                              ("⇋ Flip", "Mirror left-right", lambda: self.canvas.tf_flip(True)),
                              ("⇵ Flip", "Mirror top-bottom", lambda: self.canvas.tf_flip(False))):
            b = QPushButton(text)
            b.setToolTip(tip)
            b.clicked.connect(lambda _=False, f=fn: f())
            tfl.addWidget(b)
        a.addWidget(self.tfBox)
        self.cropBox = QWidget()
        cbl = QHBoxLayout(self.cropBox)
        cbl.setContentsMargins(0, 0, 0, 0)
        cbl.setSpacing(6)
        self.btnFindPage = QPushButton("Find the page automatically  (A)")
        self.btnFindPage.setToolTip("Looks for the paper / card / page in the picture and puts the 4 corners on it. Then drag a corner if needed, Enter = apply.")
        self.btnFindPage.clicked.connect(lambda: self.auto_crop())
        cbl.addWidget(self.btnFindPage)
        a.addWidget(self.cropBox)
        # Corners of every box-like tool: Crop to rounded box, plain Crop, Box select, Box erase.  On / off + how round.
        # "round" = Crop to rounded box (starts ON), "box" = the other box tools (start OFF: square, like before).
        self.roundBox = QWidget()
        rbl = QHBoxLayout(self.roundBox)
        rbl.setContentsMargins(0, 0, 0, 0)
        rbl.setSpacing(6)
        self.chkCropRound = QCheckBox("Round corners")
        self.chkCropRound.setToolTip("On = the corners of the box are round.  Off = square corners (no rounding at all).")
        self.sldCropRound = NoWheelSlider(Qt.Orientation.Horizontal)
        self.sldCropRound.setRange(1, 50)
        self.sldCropRound.setFixedWidth(130)
        self.sldCropRound.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.sldCropRound.setToolTip("How round the corners are (percent of the shorter side of the box): small = a little round, 50 = a pill / circle end")
        self.lblCropRound = self._label("22%")
        self.lblCropRound.setMinimumWidth(40)
        self._rstate = {"round": [True, 22], "box": [False, 22]}
        try:
            p_ = _prefs()
            for g_, dflt in (("round", True), ("box", False)):
                key_ = "crop" if g_ == "round" else "box"
                self._rstate[g_] = [p_.value(key_ + "/round_on", dflt, type=bool),
                                    max(1, min(50, int(p_.value(key_ + "/round_pct", 22) or 22)))]
        except Exception:
            pass
        self._rsync = False
        self.chkCropRound.toggled.connect(lambda _=False: self._crop_round_changed())
        self.sldCropRound.valueChanged.connect(lambda _=0: self._crop_round_changed())
        rbl.addWidget(self.chkCropRound)
        rbl.addWidget(self._label("Roundness"))
        rbl.addWidget(self.sldCropRound)
        rbl.addWidget(self.lblCropRound)
        self.cornerPreview = CornerPreview()
        rbl.addWidget(self.cornerPreview)
        a.addWidget(self.roundBox)
        self.sizeBox = QWidget()
        sb = QHBoxLayout(self.sizeBox)
        sb.setContentsMargins(0, 0, 0, 0)
        sb.setSpacing(6)
        self.sizeSlider = NoWheelSlider(Qt.Orientation.Horizontal)
        self.sizeSlider.setRange(2, 600)
        self.sizeSlider.setValue(30)
        self.sizeSlider.setFixedWidth(150)
        self.sizeSlider.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.lblSize = self._label("30 px")
        self.lblSize.setMinimumWidth(48)
        sb.addWidget(self._label("Size"))
        sb.addWidget(self.sizeSlider)
        sb.addWidget(self.lblSize)
        self.chkNodes = QCheckBox("Nodes")
        self.chkNodes.setChecked(False)
        self.chkNodes.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.chkNodes.setToolTip("Color brush: after the stroke you can drag its nodes to reshape it.\n"
                                 "Click the line = add a node, right click a node = remove it.\n"
                                 "Enter or a click elsewhere applies it, Esc cancels.")
        self.chkNodes.toggled.connect(lambda on: (self.canvas.set_node_edit(bool(on)), _pref_set("edit_nodes", bool(on))))
        sb.addWidget(self.chkNodes)
        a.addWidget(self.sizeBox)
        self.paintBox = QWidget()                       # Color Brush: opacity, softness, color
        pb = QHBoxLayout(self.paintBox)
        pb.setContentsMargins(0, 0, 0, 0)
        pb.setSpacing(6)
        self.opSlider = NoWheelSlider(Qt.Orientation.Horizontal)
        self.opSlider.setRange(1, 100)
        self.opSlider.setValue(100)
        self.opSlider.setFixedWidth(100)
        self.opSlider.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.opSlider.setToolTip("How strong the color is (100% = fully covers, lower = see-through)")
        self.lblOp = self._label("100%")
        self.lblOp.setMinimumWidth(40)
        self.softSlider = NoWheelSlider(Qt.Orientation.Horizontal)
        self.softSlider.setRange(0, 100)
        self.softSlider.setValue(0)
        self.softSlider.setFixedWidth(100)
        self.softSlider.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.softSlider.setToolTip("Edge of the brush: 0 = sharp, 100 = very soft")
        self.lblSoft = self._label("0%")
        self.lblSoft.setMinimumWidth(36)
        self.smoothSlider = NoWheelSlider(Qt.Orientation.Horizontal)
        self.smoothSlider.setRange(0, 100)
        self.smoothSlider.setValue(50)
        self.smoothSlider.setFixedWidth(100)
        self.smoothSlider.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.smoothSlider.setToolTip("Smooths shaky lines. 0 = exactly as you draw, 100 = very smooth. The shape stays as you drew it.")
        self.lblSmooth = self._label("50%")
        self.lblSmooth.setMinimumWidth(40)
        self.snapCheck = QCheckBox("Snap to shape")
        self.snapCheck.setChecked(True)
        self.snapCheck.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.snapCheck.setToolTip("If a stroke is close to a straight line, circle, oval, triangle or rectangle, it becomes a clean one.")
        self.chkPaintErase = QCheckBox("Erase paint")
        self.chkPaintErase.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.chkPaintErase.setToolTip("The brush brings back the picture as it was before you painted: it removes only the paint you made\n"
                                      "(Size, Softness and Opacity work the same).  Hold Shift while drawing = a straight line.")
        self.brushSwatch = QPushButton()
        self.brushSwatch.setFixedSize(34, 24)
        self.brushSwatch.setToolTip("Brush color. Click to choose another color.")
        for w in (self._label("Opacity"), self.opSlider, self.lblOp, self._label("Softness"), self.softSlider,
                  self.lblSoft, self._label("Smooth"), self.smoothSlider, self.lblSmooth, self.snapCheck, self.chkPaintErase,
                  self._label("Color"), self.brushSwatch):
            pb.addWidget(w)
        a.addWidget(self.paintBox)
        self.tolBox = QWidget()
        tb = QHBoxLayout(self.tolBox)
        tb.setContentsMargins(0, 0, 0, 0)
        tb.setSpacing(6)
        self.tolSlider = NoWheelSlider(Qt.Orientation.Horizontal)
        self.tolSlider.setRange(5, 80)
        self.tolSlider.setValue(28)
        self.tolSlider.setFixedWidth(130)
        self.tolSlider.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.tolSlider.setToolTip("How different a color may be to still count as the same object")
        self.lblTol = self._label("Tolerance")
        self.lblTolV = self._label("28")
        self.lblTolV.setMinimumWidth(30)
        self._tolv, self._fuzz = 28, 30                  # tolerance (quick / deselect) and fuzziness (color range) are kept apart
        self.chkLocal = QCheckBox("Near the click")
        self.chkLocal.setToolTip("Color range: only the colors around the place you click (not the same color far away)")
        self.localSlider = NoWheelSlider(Qt.Orientation.Horizontal)
        self.localSlider.setRange(3, 80)
        self.localSlider.setValue(22)
        self.localSlider.setFixedWidth(120)
        self.lblLocalV = self._label("22%")
        self.lblLocalV.setMinimumWidth(34)
        self.localSlider.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.localSlider.setToolTip("How far around the click (percent of the picture). The yellow circle on the picture shows it.")
        self.chkPrev = QCheckBox("Preview")
        self.chkPrev.setToolTip("Show the selection as black and white (white = selected, grey = partly, black = not selected),\n"
                                "like the preview in Photoshop's Color Range. Move Fuzziness to see what changes.")
        self.chkSnap = QCheckBox("Snap to edges")
        self.chkSnap.setChecked(True)
        self.chkSnap.setToolTip("Deselect brush: take out only what looks like what you paint over (exact edges).\nOff = a plain eraser for the selection.")
        tb.addWidget(self.lblTol)
        tb.addWidget(self.tolSlider)
        tb.addWidget(self.lblTolV)
        tb.addWidget(self.chkLocal)
        tb.addWidget(self.localSlider)
        tb.addWidget(self.lblLocalV)
        tb.addWidget(self.chkSnap)
        tb.addWidget(self.chkPrev)
        self.chkPrev.toggled.connect(lambda _on: self._sync_preview())
        self.tolSlider.valueChanged.connect(self._tol_changed)
        self.chkLocal.toggled.connect(lambda _on: self._recompute_color_range())
        self.localSlider.valueChanged.connect(lambda v: (self.lblLocalV.setText("%d%%" % v), self._recompute_color_range()))
        a.addWidget(self.tolBox)
        self.btnClone = QPushButton("Clear copy spot")
        self.btnClone.setToolTip("Go back to filling from the surroundings")
        self.btnClone.hide()
        a.addWidget(self.btnClone)
        a.addStretch(1)
        root.addWidget(self.optsA)

        self.optsB = QWidget()
        b_ = FlowLayout(self.optsB, hspacing=6, vspacing=6)
        self.btnSelAll = QPushButton("All")
        self.btnSelAll.setToolTip("Select the whole picture (Ctrl+A)")
        self.btnDeselect = QPushButton("None")
        self.btnDeselect.setToolTip("Remove the selection (Ctrl+D)")
        self.btnInvert = QPushButton("Inverse")
        self.btnInvert.setToolTip("Select everything that is NOT selected now (Ctrl+Shift+I)")
        self.btnGrow = QPushButton("Grow +")
        self.btnGrow.setToolTip("Make the selection bigger by the amount on the right")
        self.btnShrink = QPushButton("Shrink −")
        self.btnShrink.setToolTip("Make the selection smaller by the amount on the right")
        self.growSlider = NoWheelSlider(Qt.Orientation.Horizontal)
        self.growSlider.setRange(1, 40)
        self.growSlider.setValue(4)
        self.growSlider.setFixedWidth(100)
        self.growSlider.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.lblGrow = self._label("4 px")
        self.lblGrow.setMinimumWidth(40)
        self.btnSelVis = QPushButton("Outline: on")
        self.btnSelVis.setCheckable(True)
        self.btnSelVis.setChecked(True)
        self.btnSelVis.setToolTip("Show / hide the moving dashed outline of the selection")
        self.lblSel = self._label("")
        for w in (self.btnSelAll, self.btnDeselect, self.btnInvert, self._sep(), self.btnGrow, self.btnShrink,
                  self.growSlider, self.lblGrow, self._sep(), self.btnSelVis):
            b_.addWidget(w)
        b_.addStretch(1)
        b_.addWidget(self.lblSel)
        root.addWidget(self.optsB)

        self.lblHint = QLabel(HINTS["view"])
        self.lblHint.setObjectName("hint")
        self.lblHint.setWordWrap(True)
        root.addWidget(self.lblHint)

        # --- body: picture + tabs
        self.canvas = ImageCanvas()
        self.canvas.page_no_fn = self._page_no
        try:
            from numpanel import NumStore
            NumStore.get().changed.connect(lambda *_: self.canvas.update())     # Numbers tab / print screen changed
        except Exception:
            pass
        self.canvas.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        self.canvas.setMinimumSize(120, 100)             # a small window must still be possible
        self.split = QSplitter(Qt.Orientation.Horizontal)          # drag the bar between picture and panel to resize
        self.split.setChildrenCollapsible(False)
        self.split.setHandleWidth(8)
        self.split.addWidget(self.canvas)
        self.split.addWidget(self._build_side())
        self.split.setStretchFactor(0, 1)
        self.split.setStretchFactor(1, 0)
        self.split.handle(1).setCursor(Qt.CursorShape.SplitHCursor)
        self.split.handle(1).setToolTip("Drag to make the panel wider or narrower")
        self.split.splitterMoved.connect(self._side_moved)
        side_sync().moved.connect(self._side_set)
        root.addWidget(self.split, 1)

        # --- wiring
        self.btnHand.clicked.connect(lambda: self.choose_tool("view"))
        self.btnPaint.clicked.connect(lambda: self.choose_tool("paint"))
        self.opSlider.valueChanged.connect(self._sync_paint)
        self.softSlider.valueChanged.connect(self._sync_paint)
        self.smoothSlider.valueChanged.connect(self._sync_paint)
        self.snapCheck.toggled.connect(self._sync_paint)
        self.chkPaintErase.toggled.connect(self._sync_paint)
        self.brushSwatch.clicked.connect(self._pick_fill)
        self.modeGroup.idClicked.connect(lambda i: self._set_sel_mode(("new", "add", "sub", "int")[i]))
        self.btnSelAll.clicked.connect(self.select_all)
        self.btnDeselect.clicked.connect(self.deselect)
        self.btnInvert.clicked.connect(self.invert_selection)
        self.btnGrow.clicked.connect(lambda: self.grow_selection(self.growSlider.value()))
        self.btnShrink.clicked.connect(lambda: self.grow_selection(-self.growSlider.value()))
        self.growSlider.valueChanged.connect(lambda v: self.lblGrow.setText("%d px" % v))
        self.sizeSlider.valueChanged.connect(self._sync_brush)
        for lab_, sl_ in ((self.lblCropRound, self.sldCropRound), (self.lblSize, self.sizeSlider), (self.lblOp, self.opSlider),
                          (self.lblSoft, self.softSlider), (self.lblSmooth, self.smoothSlider), (self.lblTolV, self.tolSlider),
                          (self.lblLocalV, self.localSlider), (self.lblGrow, self.growSlider)):
            valuedit.attach(lab_, sl_)                      # click the number next to the slider, type a value, Enter
        self.btnClone.clicked.connect(self._clear_clone)
        self.canvas.pickRequested.connect(self._on_pick)
        self.canvas.zoomChanged.connect(lambda z: self.lblZoom.setText("%d%%" % round(z * self.scale * 100)))
        self.canvas.zoomChanged.connect(lambda z: self._inline_place())
        self.canvas.applyRequested.connect(self.apply_pending)
        self.canvas.cancelRequested.connect(self.cancel_pending)
        self.canvas.eraseFinished.connect(self._on_erase)
        self.canvas.paintFinished.connect(self._on_paint)
        self.canvas.sourcePicked.connect(self._on_source)
        self.canvas.selectFinished.connect(self._on_select)
        self.canvas.selectionMoved.connect(self._move_selection)
        self.canvas.sel_mode_name = self.sel_mode
        self.canvas.moveFinished.connect(self._on_move)
        self.canvas.viewClicked.connect(self._on_view_click)
        self.canvas.tfCommitted.connect(self._commit_layer_pts)
        self.canvas.tfCopyChanged.connect(self._on_tf_copy)
        self.canvas.layerOutside.connect(self._on_layer_outside)
        self.canvas.layerEditRequested.connect(self._layer_double)
        self.canvas.layerCopyRequested.connect(self._copy_layer_drag)
        self.canvas.layer_probe = self._layer_probe
        self.canvas.layerPressed.connect(self._on_layer_pressed)
        self.canvas.contextRequested.connect(self._on_canvas_context)
        self.btnApply.clicked.connect(self.apply_pending)
        self.btnCancel.clicked.connect(self.cancel_pending)
        self.btnUndo.clicked.connect(self.undo_step)
        self.btnRedo.clicked.connect(self.redo_step)
        self.btnReset.clicked.connect(self.reset_image)
        self.btnCompare.clicked.connect(self.compare)
        self.btnPreview.clicked.connect(self.preview_full)
        self.btnUpscale.clicked.connect(self.upscale)
        self.btnResize.clicked.connect(self.resize_dialog)
        self.btnCmpMode.clicked.connect(self._cmp_mode)
        self.btnRemove.clicked.connect(lambda: self.removeRequested.emit(self))
        self.btnPanel.clicked.connect(self._panel_clicked)
        side_sync().panelChanged.connect(self._on_panel_sync)       # bound method: disconnects itself when the card is deleted
        self.btnSelVis.toggled.connect(self._toggle_sel_vis)
        self.colors.changed.connect(self._on_adj_changed)
        self.colors.removeAdj.connect(self._remove_adj)
        self.colors.removeBands.connect(self._remove_bands)
        self.colors.clearAll.connect(self._clear_adjs)
        self.colors.activated.connect(self._set_focus)
        self.colors.selectAdj.connect(self._select_adj)
        self.exportReady.connect(self._on_export_ready)
        self._tool_widgets = [self.btnHand, self.btnPaint, self.btnApply, self.btnCancel, self.btnSelAll,
                              self.btnDeselect, self.btnInvert, self.btnGrow, self.btnShrink, self.btnSave,
                              self.btnSaveAs, self.btnPdfAll, self.btnPrint, self.btnApplyAll, self.btnCopy, self.btnDrag,
                              self.btnShadow, self.btnFill, self.btnDelete, self.btnPickFill] \
            + list(self.menus.values()) + self.modeBtns
        self._enable_tools(False)
        self._set_tool("view")
        self._sel_label()
        self._update_buttons()

    def resizeEvent(self, e):
        super().resizeEvent(e)
        self._fit_card()

    def _fit_card(self):
        """The card follows its own size: narrow = the panel goes under the picture, low = the hint line is hidden,
        very small = the panel is hidden (the Panel button brings it back).  Nothing is cut off."""
        if not hasattr(self, "split") or not hasattr(self, "_side") or self._dead:
            return
        w, h = self.width(), self.height()
        if w < 120 or h < 120:
            return
        vertical = w < self.NARROW_W
        tiny = (vertical and h < 560) or h < 340
        short = h < self.SHORT_H
        compact = w < 640
        narrow = w < 560
        # --- text of the top row
        self.lblInfo.setVisible(not narrow)
        self.lblState.setVisible(w >= 520)
        wide = w >= 880
        for b_, word in ((self.btnCompare, "Compare"), (self.btnPreview, "Preview"), (self.btnUpscale, "Upscale"), (self.btnResize, "Resize"),
                         (self.btnReset, "Reset"), (self.btnPanel, "Panel")):
            _label_btn(b_, word if wide else "")
        self._r1.setSpacing(4 if compact else 8)
        self._root.setContentsMargins(*((6, 4, 4, 2) if compact or short else (10, 6, 8, 4)))
        self._root.setSpacing(3 if short else 4)
        self._short = short
        self._sync_hint()
        # --- panel: beside or under the picture, shown or hidden
        user = Card.PANEL_USER
        show = (not tiny) if user is None else bool(user)
        self.btnPanel.blockSignals(True)
        self.btnPanel.setChecked(show)
        self.btnPanel.blockSignals(False)
        replace = False
        if vertical != self._vertical:
            self._vertical = vertical
            self.split.setOrientation(Qt.Orientation.Vertical if vertical else Qt.Orientation.Horizontal)
            self.split.setStretchFactor(0, 3 if vertical else 1)
            self.split.setStretchFactor(1, 2 if vertical else 0)
            self._side.setMinimumWidth(0 if vertical else 290)
            self._side.setMinimumHeight(110 if vertical else 0)
            self.split.handle(1).setToolTip("Drag to make the panel %s" % ("higher or lower" if vertical else "wider or narrower"))
            replace = True
        if show != self._panel_shown:
            self._panel_shown = show
            self._side.setVisible(show)
            replace = show
        if replace or (show and not vertical and self._side.width() > w * 0.55):
            QTimer.singleShot(0, self._place_split)

    def _place_split(self):
        """Sizes of picture and panel (the panel width is the shared, remembered one)."""
        if self._dead or self._side.isHidden():
            return
        self.split.blockSignals(True)
        if self._vertical:
            total = max(1, self.split.height())
            ph = max(110, int(total * 0.42))
            self.split.setSizes([max(60, total - ph), ph])
        else:
            total = max(1, self.split.width())
            sw = max(290, min(Card.SIDE_W, int(total * 0.5)))
            self.split.setSizes([max(60, total - sw), sw])
        self.split.blockSignals(False)

    def _on_panel_sync(self, _on=False):
        if not self._dead:
            self._fit_card()

    def _panel_clicked(self, on):
        Card.PANEL_USER = bool(on)
        side_sync().panelChanged.emit(bool(on))

    def toggle_panel(self):
        """Ctrl+B: show / hide the side panel (same as the Panel button)."""
        on = not self.btnPanel.isChecked()
        self.btnPanel.setChecked(on)
        self._panel_clicked(on)

    def _sync_hint(self):
        self.lblHint.setVisible((not self._short) or self._hint_warn)

    def _side_moved(self, _pos=0, _idx=0):
        if self._vertical:
            return                                             # under the picture: the height is not the shared width
        w = self.split.sizes()[1]
        if w >= 200:
            Card.SIDE_W = w                                    # every picture's panel follows
            side_sync().moved.emit(w)

    def _side_set(self, w):
        if self._vertical or self._side.isHidden():
            return
        sz = self.split.sizes()
        total = sum(sz)
        if total <= 0 or abs(sz[1] - w) < 3:
            return
        self.split.blockSignals(True)
        self.split.setSizes([total - w, w])
        self.split.blockSignals(False)

    def _build_side(self):
        side = QWidget()
        side.setObjectName("panel")
        side.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        side.setMinimumWidth(290)
        side.setMaximumWidth(900)
        self._side = side
        v = QVBoxLayout(side)
        v.setContentsMargins(12, 8, 6, 8)
        v.setSpacing(6)
        tabs = QGridLayout()
        tabs.setHorizontalSpacing(0)
        tabs.setVerticalSpacing(0)
        self.tabGroup = QButtonGroup(self)
        self.tabGroup.setExclusive(True)
        self.stackPages = QStackedWidget()
        names = ("Adjust", "Color", "Shadow", "Text", "Picture", "Aa", "Layers", "Style", "Numbers")
        for i, n in enumerate(names):
            b = QPushButton(n)
            b.setCheckable(True)
            b.setProperty("tab", True)
            if n == "Color":
                b.setToolTip("Remove a stamp or mark, Color range & fill")
            elif n == "Aa":
                b.setToolTip("Text box: write Bangla / English text on the page (font, size, color, bold ...)")
            elif n == "Layers":
                b.setToolTip("All pictures and text boxes on the page: drag up / down to change which one is in front")
            elif n == "Numbers":
                b.setToolTip("Page numbers for Print and \"All pages as one PDF\" (same setting as in the print screen)")
            elif n == "Style":
                b.setToolTip("Look of the selected layer(s): border, drop shadow (so it pops out of the page) and round corners.\n"
                             "Only this tab changes them: brightness, sharpness, shadow removal ... never touch them.")
            _style_btn(b, ("adjust", "color", "shadow", "textfix", "picture", "aa", "layers", "border", "hash")[i], n,
                       "", label=("Textbox" if n == "Aa" else n), size=18, extra_tip=b.toolTip())
            b.setProperty("tab", True)
            _tc = _ico_color(("adjust", "color", "shadow", "textfix", "picture", "aa", "layers", "border", "hash")[i])
            b.setStyleSheet("QPushButton:checked { border-bottom: 3px solid %s; background: #1a1f2e; }" % _tc)
            self.tabGroup.addButton(b, i)
            tabs.addWidget(b, i // 3, i % 3)
        self.tabGroup.button(0).setChecked(True)
        v.addLayout(tabs)

        # ---------------- Adjust
        pg, lay = self._page()
        lay.addWidget(self._scope_label())
        g, gl = self._group_box("Black text")
        self.btnBlackText = QPushButton("\u2713  Make all text black")
        self.btnBlackText.setProperty("accent", True)
        self.btnBlackText.setMinimumHeight(36)
        self.btnBlackText.setToolTip("One click: every printed letter and number (Bangla or English, any faded colour) becomes pure black.\n"
                                     "Paper, photos and faces are not changed.  Then use the slider to take it down or up.")
        self.btnBlackText.clicked.connect(self._black_text_click)
        gl.addWidget(self.btnBlackText)
        gl.addWidget(self._look_row("ink", "Black text amount", 0, 100, ("off", "", "also faint text"),
                                    "How much text becomes pure black.\n"
                                    "Low = only the clearly dark text.  High = also pale, faded and coloured text.\n"
                                    "Works on any picture (NID, scan, document ...). Only thin printed strokes change."))
        gl.addWidget(self._look_row("ink_keep", "Protect photos / faces", 0, 100, ("off", "", "full"),
                                    "Keeps a face or photo on the page exactly as it is.\n"
                                    "Turn it down to 0 only if some text inside a picture does not turn black."))
        lay.addWidget(g)
        g, gl = self._group_box("Color & light")
        gl.addWidget(self._look_row("bright", "Brightness", -100, 100, ("darker", "", "brighter"),
                                    "Lighter or darker. White paper stays white-ish when you go up.", ""))
        gl.addWidget(self._look_row("contrast", "Contrast", -100, 100, ("flatter", "", "stronger"),
                                    "Difference between light and dark parts.", ""))
        gl.addWidget(self._look_row("sat", "Saturation", 0, 200, ("gray", "original", "very vivid"),
                                    "How strong all colors are.  100 = as it is, 0 = a gray picture, 200 = twice as strong.\n"
                                    "Brightness and hue stay the same; black, white and gray never change; strong colors\n"
                                    "are eased in so they do not burn out."))
        gl.addWidget(self._look_row("vib", "Vibrance", -100, 100, ("muted", "", "punchy"),
                                    "Like saturation, but weak colors change more than colors that are already strong\n"
                                    "(skin and strong inks are protected).", ""))
        gl.addWidget(self._look_row("hue", "Hue (turn the colors)", -180, 180, ("", "", ""),
                                    "Turns every color around the color wheel. Select only the red part, then +120 "
                                    "makes red into green.", "°"))
        gl.addWidget(self._look_row("warm", "Warmth", -100, 100, ("cooler", "", "warmer"),
                                    "Cooler = bluer, warmer = more yellow / red.", ""))
        lay.addWidget(g)
        lay.addWidget(self._tab_apply_btn("adjust", "Apply Adjust to all pictures"))
        lay.addStretch(1)
        self.stackPages.addWidget(pg)

        # ---------------- Color tab: ONE compact group for the everyday work (pick a color -> fill / remove), picked colors below
        pg, lay = self._page()
        lay.addWidget(self._scope_label())
        g2, gl2 = self._group_box("Color range & fill")
        hc = QLabel("Pick a color with Color range (W): it is selected.  Then Fill or Remove.   Ctrl+D = deselect.")
        hc.setObjectName("hint")
        hc.setWordWrap(True)
        hc.setStyleSheet("font-size: 11px;")
        hc.setToolTip("Color range (W): click a color in the picture - every place with that color is selected.\n"
                      "Ctrl+D removes the selection, Shift = add, Alt = subtract.  Fuzziness: bar above the picture.")
        gl2.addWidget(hc)
        fr = FlowLayout(hspacing=4, vspacing=4)
        self.swatch = QPushButton()
        self.swatch.setFixedSize(36, 26)
        self.swatch.setToolTip("The fill color. Click to choose another color.")
        self.edHex = QLineEdit()
        self.edHex.setFixedWidth(78)
        self.edHex.setMaxLength(7)
        self.edHex.setToolTip("Color as #RRGGBB")
        self.btnPickFill = QPushButton("From picture")
        self.btnPickFill.setToolTip("Click a spot in the picture: its color becomes the fill color   (Alt+I)")
        self.btnPaper = QPushButton("Paper")
        self.btnPaper.setToolTip("The color of the paper (picture border)   (Alt+1)")
        self.btnWhite = QPushButton("White")
        self.btnWhite.setToolTip("White   (Alt+2)")
        self.btnBlack = QPushButton("Black")
        self.btnBlack.setToolTip("Black   (Alt+3)")
        for w in (self.swatch, self.edHex, self.btnPickFill, self.btnPaper, self.btnWhite, self.btnBlack):
            fr.addWidget(w)
        fw = QWidget()
        fw.setLayout(fr)
        gl2.addWidget(fw)
        self.fillOpacity = SliderRow("Fill opacity", 1, 100, 100, None,
                                     "How strongly the color covers: 100% = solid, less = see-through.\n"
                                     "First press Fill (or Alt+Backspace). After that, moving this slider shows the new opacity live.", "%")
        gl2.addWidget(self.fillOpacity)
        self.chkFillPrev = QCheckBox("Live opacity after Fill")
        self.chkFillPrev.setChecked(True)
        self.chkFillPrev.setToolTip("Nothing is previewed before you press 'Fill'.  After Fill, moving the opacity slider\n"
                                    "changes the fill you just made, live (it stays one Undo step).")
        gl2.addWidget(self.chkFillPrev)
        self._fill_sess = None                       # the fill that was just made (the slider can still change its opacity)
        self._fill_busy = False
        self._fill_again = False
        self._fill_tick = QTimer(self)               # small pause while the slider moves: one re-render, not hundreds
        self._fill_tick.setSingleShot(True)
        self._fill_tick.setInterval(90)
        self._fill_tick.timeout.connect(self._fill_tweak)
        brow = QHBoxLayout()
        brow.setSpacing(6)
        self.btnFill = QPushButton("Fill  (Alt+\u232b)")
        self.btnFill.setProperty("accent", True)
        self.btnFill.setToolTip("Fill the selection with this color and opacity   (Alt+Backspace)")
        self.btnRemoveStamp = QPushButton("Remove  (Del)")
        self.btnRemoveStamp.setToolTip("Remove what is selected (a stamp, a mark ...): the place is filled from what is around it   (Del)")
        self.btnDelete = self.btnRemoveStamp                 # same button (older code still talks about btnDelete)
        brow.addWidget(self.btnFill, 1)
        brow.addWidget(self.btnRemoveStamp, 1)
        gl2.addLayout(brow)
        self.chkInk = QCheckBox("Keep the dark writing under a stamp")
        self.chkInk.setChecked(True)
        self.chkInk.setToolTip("A coloured stamp on top of a black signature or text: the writing is kept (drawn from what is\n"
                               "still visible) instead of leaving a white gap.  Switch it off to remove everything.")
        self.chkInk.toggled.connect(lambda on: setattr(self, "keep_ink", bool(on)))
        gl2.addWidget(self.chkInk)
        self._paint_swatch()
        lay.addWidget(g2)
        self.colors = ColorList()                    # no longer shown (the Eyedropper tool is gone); the old colour sliders of a saved step still need it
        self.colors.scroll = pg
        lay.addStretch(1)
        self.stackPages.addWidget(pg)
        self.btnFill.clicked.connect(self.fill_selection)
        self.fillOpacity.changed.connect(self._fill_opacity_moved)
        self.btnRemoveStamp.clicked.connect(self.delete_selection)
        self.swatch.clicked.connect(self._pick_fill)
        self.btnPickFill.clicked.connect(self._eyedrop_fill)
        self.btnWhite.clicked.connect(lambda: self._set_fill((255, 255, 255)))
        self.btnBlack.clicked.connect(lambda: self._set_fill((0, 0, 0)))
        self.btnPaper.clicked.connect(self._paper_fill)
        self.edHex.editingFinished.connect(self._hex_fill)

        # ---------------- Shadow
        pg, lay = self._page()
        lay.addWidget(self._scope_label())
        self.btnCopy = QPushButton("Photocopy look  (one click)")
        self.btnCopy.setProperty("accent", True)
        self.btnCopy.setMinimumHeight(40)
        self.btnCopy.setToolTip("Any colour page: white paper, dark writing. Ctrl+Z to undo.")
        self.btnCopy.clicked.connect(self._photocopy_click)
        lay.addWidget(self.btnCopy)
        shparts = {}
        gn, gln = self._group_box("Newspaper / Book page", collapsible=False)
        hn = QLabel("For a photo of a newspaper or a book page: the text and the shapes stay as they are, the page turns white. "
                    "One click - then slide the strength down or up. The slider works before and after the click.")
        hn.setObjectName("info")
        hn.setWordWrap(True)
        gln.addWidget(hn)
        self.btnNews = QPushButton("Make the page white  (one click)")
        self.btnNews.setProperty("accent", True)
        self.btnNews.setMinimumHeight(40)
        gln.addWidget(self.btnNews)
        gln.addWidget(self._look_row("news", "Page whiteness", 0, 100, ("off", "", "very white"),
                                     "How strongly the page is made white.  Down = more of the page and its grey tones stay,\n"
                                     "up = cleaner white.  Works with or without the one-click button.", ""))
        gln.addWidget(self._look_row("news_keep", "Protect light writing", 0, 100, ("less", "", "more"),
                                     "Up = pale writing, thin lines and light shapes are kept (a little grey may stay).\n"
                                     "Down = a cleaner page, but pale details can fade.", ""))
        shparts["white"] = gn
        self.btnNews.clicked.connect(self._news_click)
        g, gl = self._group_box("Auto shadow remove", collapsible=False)
        self.btnShadow = QPushButton("Remove shadow  (one click)")
        self.btnShadow.setProperty("accent", True)
        self.btnShadow.setMinimumHeight(40)
        self.btnShadow.setToolTip("Turns shadows and grey paper white, like a scanner. Text and lines stay.\n"
                                  "Not happy? Undo, change the options below and click again.")
        gl.addWidget(self.btnShadow)
        self.shadowRows = {}
        for key, title, caps, tip in (
                ("strength", "Strength", ("light", "", "full"), "How strongly the paper is pushed to white."),
                ("white", "Paper whiteness", ("greyer", "", "whiter"), "How white the paper gets."),
                ("ink", "Text darkness", ("lighter", "", "darker"), "How dark the writing gets."),
                ("scale", "Shadow size", ("small", "", "large"),
                 "Small = follows small shadows (a pen, folds). Large = only wide, soft shadows."),
                ("even", "Even out the light", ("a little", "", "fully"),
                 "How much of the uneven light is evened out.  Lower keeps some of the natural light and shade."),
                ("depth", "Shadow depth", ("light only", "", "very dark too"),
                 "How dark a shadow may be and still be lifted.  Raise it for deep shadows (a hand, a fold).\\n"
                 "Lower it if dark parts of the picture (a black box) start to turn grey."),
                ("tint", "Keep paper color", ("white", "", "keep tint"),
                 "0 = the paper becomes neutral white.  Higher keeps its own color (cream, blue-ish ...)."),
                ("clean", "Clean the paper", ("off", "", "strong"),
                 "Almost-white paper (grain, faint stains, noise) becomes clean white.  Text is not touched.")):
            row = SliderRow(title, 0, 100, self.shadow_opts[key], caps, tip)
            row.changed.connect(lambda v, k=key: self._shadow_opt(k, int(v)))
            self.shadowRows[key] = row
            gl.addWidget(row)
        mrow = QHBoxLayout()
        mrow.setSpacing(4)
        self.modeOut = QButtonGroup(self)
        self.modeOut.setExclusive(True)
        for i, (text, tip) in enumerate((("Color", "Keep the colors"), ("Gray", "Grayscale scan"),
                                         ("Black && white", "Pure black text on white paper"))):
            b = QPushButton(text)
            b.setCheckable(True)
            b.setToolTip(tip)
            self.modeOut.addButton(b, i)
            mrow.addWidget(b)
        self.modeOut.button(0).setChecked(True)
        self.modeOut.idClicked.connect(lambda i: self._shadow_opt("mode", ("color", "gray", "bw")[i]))
        gl.addWidget(self._label("Result"))
        gl.addLayout(mrow)
        shparts["one"] = g
        g2, gl2 = self._group_box("Manual shadow fix", collapsible=False)
        info = QLabel("Works at once - no click needed.  Select a part of the picture first (Select menu) to fix only "
                      "that part, for example a shadow in one corner.  After the one-click button it fine-tunes the result.")
        info.setObjectName("info")
        info.setWordWrap(True)
        gl2.addWidget(info)
        gl2.addWidget(self._look_row("flat", "Fix uneven light", 0, 100, ("off", "", "full"),
                                     "Measures how light the paper is everywhere and brightens the dark parts to match.\n"
                                     "Best for uneven light: one side darker, a window shadow, a curved page.", ""))
        gl2.addWidget(self._look_row("flat_size", "Shadow size", 0, 100, ("small", "", "wide"),
                                     "Small = follows small shadows (a finger, a fold).  Wide = only large soft shadows.\n"
                                     "Used by 'Fix uneven light'.", ""))
        gl2.addWidget(self._look_row("shlift", "Lighten shaded parts", 0, 100, ("off", "", "strong"),
                                     "Dull, shaded paper gets lighter.  Real black writing stays dark.\n"
                                     "Use it for what is left after 'Fix uneven light'.", ""))
        gl2.addWidget(self._look_row("white", "Whiten paper", 0, 100, ("off", "", "whiter"),
                                     "Light grey paper becomes white.  Raise it until the paper is clean white.", ""))
        gl2.addWidget(self._look_row("black", "Darken text", 0, 100, ("off", "", "darker"),
                                     "Makes writing and lines darker (use it after 'Whiten paper').", ""))
        self.btnShadowReset = QPushButton("Reset manual shadow")
        self.btnShadowReset.setToolTip("Sets the five sliders above back to 'off'")
        self.btnShadowReset.clicked.connect(self._reset_manual_shadow)
        gl2.addWidget(self.btnShadowReset)
        shparts["manual"] = g2
        # the three ways side by side: pick one, only that one is shown (faster than scrolling past all of them)
        shorder = []
        seg = QVBoxLayout()
        seg.setSpacing(4)
        self.shSeg = QButtonGroup(self)
        self.shSeg.setExclusive(True)
        for k, (key, text, tip) in enumerate((("one", "Auto shadow remove", "Phone photo or scan with shadows or grey paper: one click"),
                                              ("manual", "Manual shadow fix", "Fix one dark side / corner, or fine-tune after Auto (sliders work at once)"),
                                              ("white", "Newspaper / Book page", "Newspaper, book or old yellow page: the text stays, the page turns white"))):
            b = QPushButton(text)
            b.setCheckable(True)
            b.setToolTip(tip)
            b.setMinimumHeight(32)
            self.shSeg.addButton(b, k)
            seg.addWidget(b, 1)
            shorder.append(shparts[key])
        self.shSeg.button(0).setChecked(True)

        def sh_page(k):
            for n, w_ in enumerate(shorder):                       # hidden groups take no room: the chosen one sits right under the buttons
                w_.setVisible(n == k)
        lay.addLayout(seg)
        for w_ in shorder:
            lay.addWidget(w_)
        self.shSeg.idClicked.connect(sh_page)
        sh_page(0)
        lay.addWidget(self._tab_apply_btn("shadow", "Apply Shadow to all pictures"))
        lay.addStretch(1)
        self.stackPages.addWidget(pg)


        # ---------------- Text clarity
        pg, lay = self._page()
        lay.addWidget(self._scope_label())
        g, gl = self._group_box("Text upscale (clearer, bigger)")
        self.btnTextUp = QPushButton("\u2713  Improve text")
        self.btnTextUp.setProperty("accent", True)
        self.btnTextUp.setMinimumHeight(36)
        self.btnTextUp.setToolTip("One click: blurry, faint or jagged writing becomes clearer and smoother, so it does not break up when printed.\n"
                                  "Nothing is invented and the paper is not changed.\n"
                                  "Nothing selected: the whole page (or the layer you are editing).  Selection: only that part, same size.\n"
                                  "Ctrl+Z undoes it.")
        self.btnTextUp.clicked.connect(self.enhance_text)
        gl.addWidget(self.btnTextUp)
        gl.addWidget(self._label("Bigger by", "sub"))
        sc = float(_pref_get("textup_scale", 2.0, float))
        self.textScaleGroup, row = self._segmented(
            (("Same", "Same size: only cleaner, the picture does not get bigger"), ("\u00d71.5", "1.5 times bigger"),
             ("\u00d72", "2 times bigger"), ("\u00d73", "3 times bigger"), ("\u00d74", "4 times bigger")),
            _TEXT_SCALES.index(sc) if sc in _TEXT_SCALES else 2,
            lambda i: _pref_set("textup_scale", float(_TEXT_SCALES[i])))
        gl.addLayout(row)
        gl.addWidget(self._label("Strength", "sub"))
        self.textLevelGroup, row = self._segmented(
            (("Light", "A soft touch"), ("Normal", "Good for most pictures"), ("Strong", "Very faint or very blurry writing")),
            min(2, max(0, int(_pref_get("textup_level", 2, int)) - 1)),
            lambda i: _pref_set("textup_level", int(i) + 1))
        gl.addLayout(row)
        self.lblTextUpNote = QLabel("")
        self.lblTextUpNote.setObjectName("hint")
        self.lblTextUpNote.setWordWrap(True)
        gl.addWidget(self.lblTextUpNote)
        self._text_up_scope()
        lay.addWidget(g)

        g, gl = self._group_box("Text & line clarity")
        gl.addWidget(self._look_row("sharp", "Text sharpness", 0, 100, ("off", "", "max"),
                                    "Makes small text and thin lines crisp. Shapes are never moved or bent."))
        gl.addWidget(self._look_row("objs", "Line & shape sharpness", 0, 100, ("off", "", "max"),
                                    "Makes thicker lines, boxes, drawings and objects crisp."))
        gl.addWidget(self._look_row("detail", "Faint strokes", 0, 100, ("off", "", "max"),
                                    "Makes faint writing and thin pencil lines clearer."))
        gl.addWidget(self._look_row("dark", "Text darkness (whole picture)", 0, 100, ("off", "", "max"),
                                    "Makes writing darker; the paper stays as it is.\n"
                                    "It works on the whole picture, so a photo / face gets a little darker too. For text only, use 'Black text' in the Adjust tab."))
        gl.addWidget(self._look_row("clear", "Clean specks", 0, 100, ("off", "", "max"),
                                    "Removes tiny dots and grain (use little: very high can soften thin text)."))
        self.btnClarityReset = QPushButton("Reset text clarity")
        self.btnClarityReset.clicked.connect(self._reset_clarity)
        gl.addWidget(self.btnClarityReset)
        lay.addWidget(g)

        lay.addWidget(self._tab_apply_btn("text", "Apply Text to all pictures"))
        lay.addStretch(1)
        self.stackPages.addWidget(pg)

        # ---------------- Picture (signature, stamp ... placed on the page)
        pg, lay = self._page()
        g, gl = self._group_box("Pictures on this page")
        self.btnAddPic = QPushButton("＋  Add picture")
        self.btnAddPic.setProperty("accent", True)
        self.btnAddPic.setMinimumHeight(38)
        self.btnAddPic.setToolTip("Put another picture on this page. Its background is removed.\n"
                                  "Every picture is its own layer: select it, then use Adjust / Shadow / Text / Select / Erase / Crop on it alone.")
        gl.addWidget(self.btnAddPic)
        self.lblLayerHint = QLabel("")
        self.lblLayerHint.setObjectName("hint")
        self.lblLayerHint.setWordWrap(True)
        gl.addWidget(self.lblLayerHint)
        lay.addWidget(g)
        g, gl = self._group_box("Background of the selected picture", collapsed=True)
        self.chkBg = QCheckBox("Remove background")
        self.chkBg.setChecked(True)
        self.chkBg.toggled.connect(lambda _=False: self._bg_changed())
        gl.addWidget(self.chkBg)
        self.bgRows = {}
        for key, title, caps, tip, val in (
                ("strength", "Remove more", ("less", "", "more"),
                 "Higher = paper that is a bit grey / dirty also disappears. Lower = keeps faint strokes.", 50),
                ("fine", "Keep faint strokes", ("less", "", "more"),
                 "Higher = pale, thin strokes stay (a little more paper noise may come with them - 'Remove specks' takes it out).", 70),
                ("specks", "Remove specks", ("off", "", "more"),
                 "Takes dust, paper grain and tiny dots out of the cut picture. Strokes are never touched.", 50),
                ("soft", "Edge softness", ("sharp", "", "soft"), "How smooth the edge of the ink / stamp is.", 30),
                ("opacity", "Opacity", ("faint", "", "solid"), "How strongly the picture shows on the page.", 100)):
            row = SliderRow(title, 0, 100, val, caps, tip)
            row.changed.connect(lambda v, k=key: self._bg_changed(k))
            self.bgRows[key] = row
            gl.addWidget(row)
        self.chkUneven = QCheckBox("Uneven / grey print paper")
        self.chkUneven.setToolTip("Turn on when the paper behind the signature / stamp is not one flat colour (shading, grey print).")
        self.chkUneven.toggled.connect(lambda _=False: self._bg_changed())
        gl.addWidget(self.chkUneven)
        gl.addWidget(self._label("Ink color"))
        trow = QHBoxLayout()
        trow.setSpacing(4)
        self.tintGroup = QButtonGroup(self)
        self.tintGroup.setExclusive(True)
        for i, (text, tip) in enumerate((("Original", "Keep the colors of the picture"), ("Black", "Make it black ink"),
                                         ("Blue", "Make it blue ink (a blue stamp / pen)"))):
            b = QPushButton(text)
            b.setCheckable(True)
            b.setToolTip(tip)
            self.tintGroup.addButton(b, i)
            trow.addWidget(b)
        self.tintGroup.button(0).setChecked(True)
        self.tintGroup.idClicked.connect(lambda _=0: self._bg_changed())
        gl.addLayout(trow)
        self.lblBgNote = QLabel("Changing the background starts the picture again from the original (edits made inside "
                                "the picture are lost).")
        self.lblBgNote.setObjectName("hint")
        self.lblBgNote.setWordWrap(True)
        gl.addWidget(self.lblBgNote)
        self.bgGroup = g
        lay.addWidget(g)
        lay.addStretch(1)
        self.stackPages.addWidget(pg)

        # ---------------- Aa: text boxes (Bangla / English)
        pg, lay = self._page()
        self.textPanel = textbox.TextPanel(SliderRow, self._group_box)
        lay.addWidget(self.textPanel)
        lay.addStretch(1)
        self.stackPages.addWidget(pg)

        # ---------------- Layers: every picture and text box on the page, drag to change the order
        pg, lay = self._page()
        g, gl = self._group_box("Layers", collapsible=False)
        hint = QLabel("Select an area, then press Ctrl+J (copy) or Ctrl+Shift+J (cut) = it becomes a layer.  "
                      "Click a layer = work on it alone.  Drag a row up / down = change the order.  The tick shows / hides it.")
        hint.setObjectName("info")
        hint.setWordWrap(True)
        gl.addWidget(hint)
        nrow = QHBoxLayout()
        nrow.setSpacing(4)
        self.btnNewLayer = QPushButton("\uff0b  New layer  (Ctrl+J)")
        self.btnNewLayer.setProperty("accent", True)
        self.btnNewLayer.setToolTip("The selected area becomes a layer (the page stays as it is).  Nothing selected = copy of the selected layer.")
        self.btnCutLayer = QPushButton("\u2702  Cut to layer")
        self.btnCutLayer.setToolTip("The selected area becomes a layer and is removed from the page  (Ctrl+Shift+J)")
        for b_ in (self.btnNewLayer, self.btnCutLayer):
            b_.setMinimumWidth(0)
            nrow.addWidget(b_, 1)
        gl.addLayout(nrow)
        self.btnNewLayer.clicked.connect(lambda: self.layer_from_selection(False))
        self.btnCutLayer.clicked.connect(lambda: self.layer_from_selection(True))
        self.layerList = LayerList()
        self.layerList.setObjectName("layers")
        self.layerList.setIconSize(QSize(52, 52))
        self.layerList.setMinimumHeight(260)
        gl.addWidget(self.layerList)
        self.btnMainPic = QPushButton("\u25bc  Main picture  (always at the bottom) - click to work on it")
        self.btnMainPic.setToolTip("Go back to the whole page: all tools work on the main picture again")
        self.btnMainPic.clicked.connect(self._select_main)
        self.btnMainPic.setVisible(False)                          # replaced by the "Main page" row in the list
        gl.addWidget(self.btnMainPic)
        lrow = QHBoxLayout()
        lrow.setSpacing(4)
        self.btnLayerEdit = QPushButton("Edit")
        self.btnLayerMove = QPushButton("\u2725  Move")
        self.btnLayerCopy = QPushButton("\u29c9  Copy")
        self.btnLayerDel = QPushButton("\u2715  Remove")
        self.btnLayerMove.setToolTip("Move / resize / rotate the selected layer on the page")
        self.btnLayerCopy.setToolTip("Duplicate the selected layer  (Alt + drag on the page copies too)")
        self.btnLayerDel.setToolTip("Remove the selected layer  (Delete key)")
        for b_ in (self.btnLayerEdit, self.btnLayerMove, self.btnLayerCopy, self.btnLayerDel):
            b_.setMinimumWidth(0)
            lrow.addWidget(b_, 1)
        gl.addLayout(lrow)
        grow = QHBoxLayout()
        grow.setSpacing(4)
        self.btnGroup = QPushButton()
        self.btnUngroup = QPushButton()
        _style_btn(self.btnGroup, "group", "Group the selected layers", "Ctrl+G", label="Group",
                   extra_tip="Ctrl + click two or more layers first.  A group is selected, moved, resized and rotated as one.")
        _style_btn(self.btnUngroup, "ungroup", "Ungroup", "Ctrl+Shift+G", label="Ungroup",
                   extra_tip="Frees the layers of the group again.")
        self.btnGroup.clicked.connect(self.group_layers)
        self.btnUngroup.clicked.connect(self.ungroup_layers)
        self.btnGroup.setEnabled(False)
        self.btnUngroup.setEnabled(False)
        grow.addWidget(self.btnGroup, 1)
        grow.addWidget(self.btnUngroup, 1)
        gl.addLayout(grow)
        self.layerOpacity = SliderRow("Opacity of the selected layer", 0, 100, 100, ("see-through", "", "solid"),
                                      "How strongly the selected layer(s) show on the page (picture, ID card, text box).\n"
                                      "Ctrl + click several layers to change them together.  The border keeps its full color.", "%")
        self.layerOpacity.setEnabled(False)
        self._opacity_sync = False
        self.layerOpacity.changed.connect(self._layer_opacity_changed)
        gl.addWidget(self.layerOpacity)
        self.btnLayerEdit.clicked.connect(lambda: self.sel_layer is not None and self.edit_layer(self.sel_layer))
        self.btnLayerMove.clicked.connect(lambda: self.sel_layer is not None and self.place_layer_tool(self.sel_layer))
        self.btnLayerCopy.clicked.connect(lambda: self.sel_layer is not None and self.duplicate_layer(self.sel_layer))
        self.btnLayerDel.clicked.connect(lambda: self._delete_selected_layers())
        self.layerList.itemClicked.connect(self._layer_list_clicked)
        self.layerList.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.layerList.customContextMenuRequested.connect(self._layer_list_menu)
        self.layerList.itemDoubleClicked.connect(lambda it: it.data(Qt.ItemDataRole.UserRole) != MAIN_ROW and QTimer.singleShot(0, lambda: self.edit_layer(it.data(Qt.ItemDataRole.UserRole))))
        self.layerList.eyeClicked.connect(self._layer_eye_clicked)
        self.layerList.reordered.connect(self._layer_list_reordered)
        lay.addWidget(g)
        lay.addStretch(1)
        self.stackPages.addWidget(pg)

        # ---------------- Border: a frame around the selected layer(s); colour + thickness; only changed HERE
        pg, lay = self._page()
        g, gl = self._group_box("Border", collapsible=False)
        self._border_sync = False
        self._border_hex = idscan.BORDER_COLOR
        self.lblBorderFor = QLabel("")
        self.lblBorderFor.setObjectName("hint")
        self.lblBorderFor.setWordWrap(True)
        gl.addWidget(self.lblBorderFor)
        self.chkBorderOn = QCheckBox("Show a border  (switch off = remove the border)")
        gl.addWidget(self.chkBorderOn)
        crow = QHBoxLayout()
        crow.setSpacing(6)
        self.btnBorderColor = QPushButton()
        self.btnBorderColor.setFixedSize(40, 30)
        self.btnBorderColor.setToolTip("Border colour. Click to choose another colour.")
        self.edBorderHex = QLineEdit()
        self.edBorderHex.setFixedWidth(84)
        self.edBorderHex.setMaxLength(7)
        self.edBorderHex.setToolTip("Colour as #RRGGBB")
        crow.addWidget(QLabel("Colour"))
        crow.addWidget(self.btnBorderColor)
        crow.addWidget(self.edBorderHex)
        crow.addStretch(1)
        gl.addLayout(crow)
        self.borderRow = SliderRow("Thickness", 1, 40, idscan.BORDER_W, ("thin", "", "thick"),
                                   "How thick the border is (relative to the size of the picture).", "")
        gl.addWidget(self.borderRow)
        self.btnBorderAll = QPushButton("Use this border on ALL layers")
        self.btnBorderAll.setToolTip("Puts the border you see here on every picture / text box of the page\n"
                                     "(with 'Show a border' switched off it removes the border from all of them).")
        gl.addWidget(self.btnBorderAll)
        hb = QLabel("Select one layer (or Ctrl + click several) in the Layers tab or on the page, then change its border here. "
                    "The border is drawn on the finished layer, so brightness, sharpness, shadow removal, colours and "
                    "opacity never change its colour: only this tab does.")
        hb.setObjectName("info")
        hb.setWordWrap(True)
        gl.addWidget(hb)
        lay.addWidget(g)
        # ---- drop shadow of the selected layer(s): picture, QR, ID card, text box
        gs, gsl = self._group_box("Drop shadow", collapsible=False)
        self._shadow_sync = False
        self._sh_hex = core.LAYER_SHADOW_DEFAULTS["color"]
        self.lblShadowFor = QLabel("")
        self.lblShadowFor.setObjectName("hint")
        self.lblShadowFor.setWordWrap(True)
        gsl.addWidget(self.lblShadowFor)
        self.chkShadowOn = QCheckBox("Show a shadow  (switch off = remove the shadow)")
        gsl.addWidget(self.chkShadowOn)
        srow2 = QHBoxLayout()
        srow2.setSpacing(6)
        self.btnShColor = QPushButton()
        self.btnShColor.setFixedSize(40, 30)
        self.btnShColor.setToolTip("Shadow colour. Click to choose another colour.")
        self.edShHex = QLineEdit()
        self.edShHex.setFixedWidth(84)
        self.edShHex.setMaxLength(7)
        self.edShHex.setToolTip("Colour as #RRGGBB")
        srow2.addWidget(QLabel("Colour"))
        srow2.addWidget(self.btnShColor)
        srow2.addWidget(self.edShHex)
        srow2.addStretch(1)
        gsl.addLayout(srow2)
        self.shOpRow = SliderRow("Strength", 0, 100, core.LAYER_SHADOW_DEFAULTS["opacity"], ("faint", "", "dark"),
                                 "How dark the shadow is.", "")
        self.shBlurRow = SliderRow("Softness", 0, 100, core.LAYER_SHADOW_DEFAULTS["blur"], ("sharp", "", "soft"),
                                   "How blurry the edge of the shadow is (relative to the size of the layer).", "")
        self.shDistRow = SliderRow("Distance", 0, 100, core.LAYER_SHADOW_DEFAULTS["dist"], ("near", "", "far"),
                                   "How far the shadow is pushed away from the layer (relative to the size of the layer).", "")
        self.shAngRow = SliderRow("Direction", 0, 360, core.LAYER_SHADOW_DEFAULTS["angle"], ("right", "down", "left"),
                                  "Where the shadow falls: 0 = right, 90 = down, 180 = left, 270 = up.\n"
                                  "It stays the same on the page when the layer is turned.", "")
        for w_ in (self.shOpRow, self.shBlurRow, self.shDistRow, self.shAngRow):
            gsl.addWidget(w_)
        self.btnShadowAll = QPushButton("Use this shadow on ALL layers")
        self.btnShadowAll.setToolTip("Puts the shadow you see here on every picture / text box of the page\n"
                                     "(with 'Show a shadow' switched off it removes the shadow from all of them).")
        gsl.addWidget(self.btnShadowAll)
        hs = QLabel("Works on pictures, QR codes, ID cards and text boxes (the shadow follows the shape of the layer, "
                    "also its round corners and see-through parts). Select a layer, then switch the shadow on.")
        hs.setObjectName("info")
        hs.setWordWrap(True)
        gsl.addWidget(hs)
        lay.addWidget(gs)
        # ---- corners of an ID card layer: round on / off + how round
        g2, g2l = self._group_box("Card corners", collapsible=False)
        self._round_sync = False
        self.lblRoundFor = QLabel("")
        self.lblRoundFor.setObjectName("hint")
        self.lblRoundFor.setWordWrap(True)
        g2l.addWidget(self.lblRoundFor)
        self.chkRoundOn = QCheckBox("Round the corners  (switch off = square corners)")
        g2l.addWidget(self.chkRoundOn)
        self.roundRow = SliderRow("Roundness", 5, idscan.ROUND_MAX, idscan.ROUND_PCT, ("sharper", "real card", "rounder"),
                                  "How round the corners are. 100% = the corner of a real ID card, less = sharper, more = rounder.", "%")
        g2l.addWidget(self.roundRow)
        self.cornerSample = CornerSample()                 # a small card: the corners as they are now, moves with the slider
        srow = QHBoxLayout()
        srow.addStretch(1)
        srow.addWidget(self.cornerSample)
        srow.addStretch(1)
        g2l.addLayout(srow)
        hr = QLabel("Works on the selected layer(s): pictures, QR codes, text boxes, ID cards. With no layer selected it changes the "
                    "ID card of this page and is also used for the next ID card scan. The border follows the round corners.")
        hr.setObjectName("info")
        hr.setWordWrap(True)
        g2l.addWidget(hr)
        lay.addWidget(g2)
        lay.addStretch(1)
        self.stackPages.addWidget(pg)
        self.chkRoundOn.toggled.connect(lambda _=False: self._round_changed("on"))
        self.roundRow.changed.connect(lambda v: self._round_changed("pct"))
        self._border_icon_timer = QTimer(self)
        self._border_icon_timer.setSingleShot(True)
        self._border_icon_timer.setInterval(250)
        self._border_icon_timer.timeout.connect(self._fill_layer_list)
        self.chkBorderOn.toggled.connect(lambda _=False: self._border_changed("on"))
        self.btnBorderColor.clicked.connect(self._pick_border_color)
        self.edBorderHex.editingFinished.connect(self._border_hex_edited)
        self.borderRow.changed.connect(lambda v: self._border_changed("width"))
        self.btnBorderAll.clicked.connect(self._border_all)
        self._paint_border_swatch()
        self.chkShadowOn.toggled.connect(lambda _=False: self._shadow_changed("on"))
        self.btnShColor.clicked.connect(self._pick_shadow_color)
        self.edShHex.editingFinished.connect(self._shadow_hex_edited)
        for r_ in (self.shOpRow, self.shBlurRow, self.shDistRow, self.shAngRow):
            r_.changed.connect(lambda v: self._shadow_changed("val"))
        self.btnShadowAll.clicked.connect(self._shadow_all)
        self._paint_shadow_swatch()
        self._shadow_enable_ui()

        # ---------------- Numbers tab: page numbers (one setting, shared with the print screen)
        pg, lay = self._page()
        from numpanel import NumberTab
        lay.addWidget(NumberTab())
        lay.addStretch(1)
        self.stackPages.addWidget(pg)

        # ---------------- Save / share: no tab any more - the window's top bar (Save v) calls the same actions.
        # These buttons are kept (not shown) so the existing enable / disable and signals keep working.
        self.btnSave = QPushButton("Save")
        self.btnSave.setProperty("accent", True)
        self.btnSave.setMinimumHeight(38)
        self.btnSave.setToolTip("Replaces the original file with the edited picture (Ctrl+S).\nA picture from the phone / clipboard goes to the save folder.")
        self.btnSaveAs = QPushButton("Save as...  (JPG, PNG, PDF)")
        self.btnSaveAll = QPushButton("Save all")
        self.btnSaveAll.setToolTip("Every picture: replace the originals (edited ones) or save into a folder you choose, in any format (Ctrl+Shift+S)")
        self.btnPrint = QPushButton("Print...")
        self.btnPrint.setToolTip("Print this picture (Ctrl+P)")
        self.btnPrint.clicked.connect(lambda: self.printRequested.emit(self))
        self.btnPdfAll = QPushButton("All pages as one PDF")
        self.btnPdfAll.setToolTip("One PDF with every open picture, one page each, in the order of the thumbnails")
        self.btnApplyAll = QPushButton("Apply last setting to all pictures")
        self.btnApplyAll.setToolTip("Copies ONLY the setting you changed last (one slider, the shadow removal, or the picked colors) "
                                   "to the other pictures. Crop, erase, move ... are never copied.")
        self.btnCopy = QPushButton("Copy picture  (Ctrl+C)")
        self.btnCopy.setToolTip("Copy this picture (with your edits) - then paste it anywhere")
        self.btnDrag = DragHandle(self)
        v.addWidget(self.stackPages, 1)
        self.tabGroup.idClicked.connect(self.stackPages.setCurrentIndex)
        self.btnShadow.clicked.connect(self._auto_shadow)
        self.btnSave.clicked.connect(lambda: self.saveRequested.emit(self))
        self.btnSaveAs.clicked.connect(lambda: self.saveAsRequested.emit(self))
        self.btnSaveAll.clicked.connect(self.saveAllRequested.emit)
        self.btnPdfAll.clicked.connect(self.pdfAllRequested.emit)
        self.btnApplyAll.clicked.connect(lambda: self.applyAllRequested.emit(self))
        self.btnAddPic.clicked.connect(lambda: self.add_picture())
        self.textPanel.newRequested.connect(self.add_text_layer)
        self.textPanel.duplicateRequested.connect(lambda: self.duplicate_layer())
        self.textPanel.changed.connect(self._text_changed)
        self.textPanel.opacityChanged.connect(self._text_opacity)
        self.btnText.clicked.connect(self.add_text_layer)
        self.btnLayerDone.clicked.connect(lambda: self.leave_layer())
        self.btnCopy.clicked.connect(self.copy_image)
        for name, ic in (("btnNews", "picture"), ("btnShadow", "shadow")):
            b_ = getattr(self, name, None)
            if b_ is not None:
                b_.setIcon(_ico(ic, 18, normal="#ffffff"))
                b_.setIconSize(QSize(18, 18))
        for name, ic in (("btnRemoveStamp", "erase"), ("btnFill", "brush"), ("btnDelete", "trash"), ("btnPickFill", "dropper")):
            b_ = getattr(self, name, None)
            if b_ is not None:
                b_.setIcon(_ico(ic, 16))
                b_.setIconSize(QSize(16, 16))
        return side

    def show_tab(self, i):
        self.tabGroup.button(i).setChecked(True)
        self.stackPages.setCurrentIndex(i)

    # ------------------------------------------------ remembered options
    def _load_prefs(self):
        """Put the options back the way the person left them last time (checkboxes, sliders, fill color, Picture tab)."""
        def blocked(w, fn):
            w.blockSignals(True)
            try:
                fn()
            finally:
                w.blockSignals(False)
        for key, w in (("keep_ink", self.chkInk), ("near_click", self.chkLocal), ("snap_edges", self.chkSnap), ("edit_nodes", self.chkNodes)):
            v = _pref_get(key, w.isChecked(), bool)
            blocked(w, lambda w=w, v=v: w.setChecked(bool(v)))
        self.keep_ink = self.chkInk.isChecked()
        self.canvas.set_node_edit(self.chkNodes.isChecked())
        v = int(_pref_get("near_pct", self.localSlider.value(), int))
        blocked(self.localSlider, lambda: self.localSlider.setValue(v))
        self.lblLocalV.setText("%d%%" % self.localSlider.value())
        self._tolv = int(_pref_get("tolerance", self._tolv, int))
        self._fuzz = int(_pref_get("fuzziness", self._fuzz, int))
        hx = str(_pref_get("fill_hex", "", str)).lstrip("#")
        if len(hx) == 6:
            try:
                self.fill_rgb = (int(hx[0:2], 16), int(hx[2:4], 16), int(hx[4:6], 16))
                self._paint_swatch()
            except ValueError:
                pass
        # Picture tab: these are the start values of every new picture, and what the panel shows
        bg = dict(self.BG_DEFAULT)
        for k in ("strength", "soft", "fine", "specks", "opacity"):
            bg[k] = int(_pref_get("bg_" + k, bg[k], int))
        for k in ("uneven", "remove"):
            bg[k] = bool(_pref_get("bg_" + k, bg[k], bool))
        t = str(_pref_get("bg_tint", bg["tint"], str))
        bg["tint"] = t if t in ("orig", "black", "blue") else "orig"
        self.BG_DEFAULT = bg
        for k in ("strength", "soft", "fine", "specks", "opacity"):
            r = self.bgRows[k]
            blocked(r.sl, lambda r=r, k=k: r.sl.setValue(int(bg[k])))
            r.val.setText("%d%%" % int(bg[k]))
        blocked(self.chkUneven, lambda: self.chkUneven.setChecked(bg["uneven"]))
        blocked(self.chkBg, lambda: self.chkBg.setChecked(bg["remove"]))
        blocked(self.tintGroup, lambda: self.tintGroup.button(("orig", "black", "blue").index(bg["tint"])).setChecked(True))
        # save from now on, whenever one of them changes
        self.chkInk.toggled.connect(lambda on: _pref_set("keep_ink", bool(on)))
        self.chkLocal.toggled.connect(lambda on: _pref_set("near_click", bool(on)))
        self.chkSnap.toggled.connect(lambda on: _pref_set("snap_edges", bool(on)))
        self.localSlider.valueChanged.connect(lambda v: _pref_set("near_pct", int(v)))
        self.tolSlider.valueChanged.connect(self._save_tol_pref)
        self._prefs_ready = True                         # from now on every change of the fill color is saved too
        for r in self.bgRows.values():
            r.changed.connect(lambda _v=0: self._save_bg_prefs())
        self.chkUneven.toggled.connect(lambda _=False: self._save_bg_prefs())
        self.chkBg.toggled.connect(lambda _=False: self._save_bg_prefs())
        self.tintGroup.idClicked.connect(lambda _=0: self._save_bg_prefs())

    def _save_tol_pref(self, _v=0):
        _pref_set("tolerance", int(self._tolv))
        _pref_set("fuzziness", int(self._fuzz))

    def _save_fill_pref(self):
        r, g, b = self.fill_rgb
        _pref_set("fill_hex", "%02X%02X%02X" % (r, g, b))

    def _save_bg_prefs(self):
        p = self._bg_params()
        for k in ("strength", "soft", "fine", "specks", "uneven", "tint", "remove"):
            _pref_set("bg_" + k, p[k])
        _pref_set("bg_opacity", int(self.bgRows["opacity"].sl.value()))
        self.BG_DEFAULT = dict(self.BG_DEFAULT, **{k: p[k] for k in ("strength", "soft", "fine", "specks", "uneven", "tint", "remove")},
                               opacity=int(self.bgRows["opacity"].sl.value()))

    def _paint_swatch(self):
        r, g, b = self.fill_rgb
        self.swatch.setStyleSheet("background: rgb(%d,%d,%d); border-radius: 7px; border: 1px solid #4a5268;" % (r, g, b))
        if hasattr(self, "brushSwatch"):                 # the Color Brush uses the same color
            self.brushSwatch.setStyleSheet("background: rgb(%d,%d,%d); border-radius: 5px; border: 1px solid #4a5268;" % (r, g, b))
            self.canvas.set_paint(self.fill_rgb, self.opSlider.value() / 100.0,
                                  self.smoothSlider.value(), self.snapCheck.isChecked())
        if hasattr(self, "edHex") and not self.edHex.hasFocus():
            self.edHex.setText("#%02X%02X%02X" % (r, g, b))
        if getattr(self, "_prefs_ready", False):
            self._save_fill_pref()

    # ---- Fill: nothing is shown before the click.  After Fill the opacity slider re-makes that same fill live.
    def _fill_sess_ok(self):
        s = self._fill_sess
        return (s is not None and self._loaded and self.chkFillPrev.isChecked()
                and self.base is s["cur"] and self.sel is s["sel"] and self.ctx == s["ctx"])

    def _fill_begin_session(self, base0, alpha0, sel, rgb, ctx):
        """Called when a Fill is in the picture: remember the picture from BEFORE it, so the slider can redo it."""
        self._fill_sess = {"base0": base0, "alpha0": alpha0, "sel": sel, "rgb": tuple(rgb), "ctx": ctx, "cur": self.base}

    def _fill_opacity_moved(self, _v=0):
        if self._fill_sess_ok():
            self._fill_tick.start()

    def _fill_tweak(self):
        if not self._fill_sess_ok():
            return
        if self._fill_busy:                          # still drawing the last one: do the newest value right after it
            self._fill_again = True
            return
        s = self._fill_sess
        make, alpha_fill = self._fill_makers(s["base0"], s["alpha0"], s["sel"], s["rgb"], self.fillOpacity.value() / 100.0)
        self._fill_busy = True

        def after():
            self._fill_busy = False
            s["cur"] = self.base
            if self._fill_again:
                self._fill_again = False
                self._fill_tick.start()

        def fail(_m=None):
            self._fill_busy = False
            self._fill_again = False
        # checkpoint=False: the undo step made by 'Fill' is reused, so Undo goes back to BEFORE the fill
        self._edit_base("Filling", make, alpha_make=alpha_fill if s["alpha0"] is not None else None,
                        checkpoint=False, merge=True, after=after, fail=fail)

    def _fill_makers(self, base, alpha, sel, rgb, fop):
        def make(progress):
            return core.fill_region(base, self._mask_img(sel, base.size), rgb, fop)

        def alpha_fill(progress):
            m = self._mask_img(sel, alpha.size)
            if fop < 0.999:
                m = m.point(lambda v, f=fop: int(v * f + 0.5))
            return ImageChops.lighter(alpha, m)
        return make, alpha_fill

    def _set_fill(self, rgb):
        self.fill_rgb = tuple(int(v) for v in rgb)
        self._paint_swatch()

    def _hex_fill(self):
        t = self.edHex.text().strip().lstrip("#")
        if len(t) == 6:
            try:
                self._set_fill((int(t[0:2], 16), int(t[2:4], 16), int(t[4:6], 16)))
                return
            except ValueError:
                pass
        self._paint_swatch()

    def _paper_fill(self):
        if self._loaded and self.base is not None:
            self._set_fill(core.border_color(self.base))

    def _eyedrop_fill(self):
        """'From picture': the next click in the picture gives the fill color."""
        if not self._loaded:
            return
        self._fill_drop = True
        self.choose_tool("pick")
        self.message.emit("Click a spot in the picture: its color becomes the fill color.")

    def _tol_mode(self, key):
        """The same slider is 'Fuzziness' (0..200) for Color range and 'Tolerance' for the brushes."""
        color = key == "color"
        self.tolSlider.blockSignals(True)
        if color:
            self.tolSlider.setRange(0, 200)
            self.tolSlider.setValue(self._fuzz)
            self.lblTol.setText("Fuzziness")
            self.tolSlider.setToolTip("Color range: how far from the clicked color a color may be and still be taken (like Photoshop)")
        else:
            self.tolSlider.setRange(5, 80)
            self.tolSlider.setValue(self._tolv)
            self.lblTol.setText("Tolerance")
            self.tolSlider.setToolTip("How different a color may be to still count as the same object")
        self.tolSlider.blockSignals(False)
        self.lblTolV.setText(str(self.tolSlider.value()))
        self.chkLocal.setVisible(color)
        self.localSlider.setVisible(color and self.chkLocal.isChecked())
        self.lblLocalV.setVisible(color and self.chkLocal.isChecked())
        self._update_ring()
        self.chkSnap.setVisible(key == "deselect")
        self.chkPrev.setVisible(color)
        self._sync_preview()

    def _sync_preview(self):
        """The black / white preview only exists for the Color range tool."""
        self.canvas.set_sel_preview(self._tool == "color" and self.chkPrev.isChecked())

    def _tol_changed(self, v):
        self.lblTolV.setText(str(v))
        if self._tool == "color":
            self._fuzz = v
            self._cr_timer.start()
        else:
            self._tolv = v

    def _alpha_prev(self):
        """Inside a picture layer: its transparency at preview size (float 0..1), so Color range never selects the see-through part."""
        a = self.alpha
        if self.ctx is None or a is None or self.prev is None:
            return None
        try:
            H, W = self.prev.shape[:2]
            arr = np.asarray(a, dtype=np.float32)
            if arr.ndim == 3:
                arr = arr[..., -1]
            if arr.max() > 1.5:
                arr = arr / 255.0
            if arr.shape != (H, W):
                arr = np.asarray(Image.fromarray(np.clip(arr * 255.0 + 0.5, 0, 255).astype(np.uint8)).resize(
                    (W, H), Image.Resampling.BILINEAR), dtype=np.float32) / 255.0
            return arr
        except Exception:
            return None

    def _recompute_color_range(self):
        """Fuzziness / 'near the click' changed after a click: the same selection, redone (no new undo step)."""
        on = self._tool == "color" and self.chkLocal.isChecked()
        self.localSlider.setVisible(on)
        self.lblLocalV.setVisible(on)
        self._update_ring()
        cr = self._cr
        if cr is None or not self._loaded or self.sel is not cr["sel"]:
            return                                          # the selection was changed by something else since the click
        lab = cr["lab"]
        if self.prev is None or lab.shape[:2] != self.prev.shape[:2]:
            return
        fuzz, local = self._fuzz, (self.localSlider.value() / 100.0 if self.chkLocal.isChecked() else 0.0)
        token = cr["token"] = cr.get("token", 0) + 1
        rgb, center, base, mode = cr["rgb"], cr["center"], cr["base"], cr["mode"]
        alpha = self._alpha_prev()

        def work(progress):
            return core.color_range_fuzzy(lab, rgb, fuzz, center, local, alpha)

        def done(mask):
            if self._dead or cr.get("token") != token or self._cr is not cr or self.sel is not cr["sel"]:
                return
            self.sel = core.sel_combine(base, mask, mode)
            self._sel_changed()
            cr["sel"] = self.sel
            self._update_ring()
        run_background(work, done, lambda msg: None)

    def _update_ring(self):
        """'Near the click' on: a yellow circle around the click shows how far it reaches (moves live with the slider)."""
        cr = getattr(self, "_cr", None)
        if not hasattr(self, "chkLocal") or not hasattr(self, "canvas"):
            return
        ok = (self._tool == "color" and self.chkLocal.isChecked() and cr is not None and self.prev is not None
              and self.sel is cr["sel"])
        if not ok:
            self.canvas.set_ring(None)
            return
        H, W = self.prev.shape[:2]
        R = max(8.0, self.localSlider.value() / 100.0 * max(H, W))
        self.canvas.set_ring((cr["center"][0], cr["center"][1], R))

    def _pick_fill(self):
        c = QColorDialog.getColor(QColor(*self.fill_rgb), self, "Fill color")
        if c.isValid():
            self.fill_rgb = (c.red(), c.green(), c.blue())
            self._paint_swatch()

    def _black_text_click(self):
        """One click: text turns black (a good middle value); the slider then takes it down or up."""
        if not self._loaded:
            return
        v = 60 if self.look.get("ink", 0) < 60 else self.look["ink"]
        self._set_look("ink", v)
        self.lookRows["ink"].set_value(v)
        self.message.emit("Text is black now. Move 'Black text amount' to take it down or up.")

    def _reset_clarity(self):
        self._begin_change()
        for k in ("sharp", "objs", "detail", "dark", "clear"):
            self.look[k] = 0
            self.lookRows[k].set_value(0)
        self._on_look_done()

    def _enable_tools(self, on):
        for b in self._tool_widgets:
            b.setEnabled(on)
        for r in list(self.lookRows.values()) + list(self.shadowRows.values()):
            r.setEnabled(on)
        self.btnClarityReset.setEnabled(on)
        self.btnBlackText.setEnabled(on)

    def _update_buttons(self):
        self.btnUndo.setEnabled(bool(self.undo))
        self.btnRedo.setEnabled(bool(self.redo))
        self.btnReset.setEnabled(self._loaded and self.is_edited())
        can_cmp = self._loaded and self.is_edited()
        self.btnCompare.setVisible(can_cmp)
        self.btnPreview.setVisible(self._loaded)
        self.btnUpscale.setVisible(self._loaded)
        self.btnResize.setVisible(self._loaded)
        if not can_cmp and self._cmp is not None:          # back to the original: nothing left to compare
            self._compare_off()
        self.btnCmpMode.setVisible(can_cmp and self._cmp is not None)
        if self.is_edited():
            self.lblState.setText("edited" if self.is_unsaved() else "saved")
        else:
            self.lblState.setText("")

    def _toggle_sel_vis(self, on):
        self.btnSelVis.setText("Outline: on" if on else "Outline: off")
        self.canvas.set_selection_visible(on)

    def _sel_label(self):
        if self.sel is None:
            scope = "Nothing selected: changes apply to the WHOLE picture."
            short = ""
        else:
            pct = core.sel_coverage(self.sel) * 100.0
            scope = "Selection active (%.0f%% of the picture): changes apply ONLY inside it. " \
                    "Ctrl+D to deselect." % pct
            short = "Selected: %.0f%%" % pct
        for lab in self._scope_labels:
            lab.setText(scope)
        for b in self._bake_btns:
            b.setVisible(self.sel is not None)
        self.lblSel.setText(short)
        self._text_up_scope()

    def _text_up_scope(self):
        """Text upscale: with a selection only that part is improved and the size cannot change, so 'Bigger by' is greyed out."""
        g = getattr(self, "textScaleGroup", None)
        if g is None:
            return
        part = self.sel is not None
        for b in g.buttons():
            b.setEnabled(not part)
        self.lblTextUpNote.setText("Only the selected part is improved. Its size stays the same." if part else
                                   "The whole picture (or the layer you are editing) is made clearer and bigger.")

    # ------------------------------------------------------------ slow work
    def _job(self, label, work, done, fail=None):
        """Slow work: in a worker thread with a progress bar. Without a window (tests) it simply runs."""
        def failed(msg):
            _log(msg)
            self.message.emit("Could not finish: " + msg.splitlines()[0])
            if fail is not None:
                fail(msg)
        if self.runner is None:
            try:
                res = work(lambda *a, **k: None)
            except Exception as ex:
                failed("%s" % ex)
                return
            done(res)
            return
        self.runner.run(label, work, done, failed)

    def compare(self):
        """The Compare button: on = the original shows in the picture itself (slider / side by side); click again = off."""
        if self._cmp is not None:
            self._compare_off()
            return
        if not self._loaded or not self.is_edited() or self.canvas._img is None:
            self.btnCompare.setChecked(False)
            if self._loaded:
                self.message.emit("Nothing to compare yet: the picture has not been changed.")
            return
        if self._fq is not None:
            self._fq_off()
        self._go_move()                                    # the hand: wheel and drag move the picture while comparing

        def show(orig):
            if self._dead or self._cmp is not None:
                return
            self._cmp = CompareOverlay(self.canvas, orig)
            self.btnCompare.setChecked(True)
            self.btnCmpMode.setText("Slider")
            self.btnCmpMode.setVisible(True)
            self._notify("compare", "Compare is on", "drag the line; wheel = zoom, drag = move; click Compare again to switch it off")
        if self._orig_q is not None:
            show(self._orig_q)
            return
        path = self.src_path()

        def work(progress):
            progress(0.2, "reading the original")
            prev, _sc = core.make_preview(core.load_image(path))
            return np_to_qimage(prev)

        def done(q):
            self._orig_q = q
            show(q)

        def fail(msg):
            self.btnCompare.setChecked(False)
            self.message.emit("Could not read the original: " + msg.splitlines()[0])
        self.btnCompare.setChecked(True)
        self._job("Preparing the comparison", work, done, fail)

    def _compare_off(self):
        if self._cmp is not None:
            self._cmp.close_overlay()
            self._cmp = None
        self.btnCompare.setChecked(False)
        self.btnCmpMode.setVisible(False)

    # ------------------------------------------------ real-quality preview
    def preview_full(self):
        """The Preview button: on = the picture is shown with all its real pixels, exactly what Save / Copy / drag gives
        (the editing copy of a big picture is smaller).  Click again = off."""
        if self._fq is not None:
            self._fq_off()
            return
        if not self._loaded or self.canvas._img is None:
            self.btnPreview.setChecked(False)
            return
        if self.ctx is not None:
            self.btnPreview.setChecked(False)
            self._warn("Preview shows the whole page. Click 'Back to the page' first.")
            return
        if self._cmp is not None:
            self._compare_off()
        self._go_move()                                    # the hand: wheel and drag move the picture
        args = self.render_args()
        ver = self._ver

        def work(progress):
            progress(0.1, "making the real-quality picture")
            out = core.render_full(*args)
            progress(0.8, "showing it")
            rgb = out.convert("RGB")
            arr = np.asarray(rgb)
            if out.mode == "RGBA":                                   # a shaped page: the outside is shown as a chess-board
                arr = core.show_alpha(arr, out.getchannel("A"))
            return np_to_qimage(arr), rgb.size

        def done(r):
            q, size = r
            if self._dead or self._fq is not None or ver != self._ver or not self.btnPreview.isChecked():
                self.btnPreview.setChecked(self._fq is not None)
                return
            self._fq = FullViewOverlay(self.canvas, q, size)
            self.btnPreview.setChecked(True)
            self._notify("compare", "Real quality is on",
                         "%d \u00d7 %d px, as Save / Copy give it. Ctrl+1 = 100%%. Click Preview (F) again to switch it off" % size)

        def fail(msg):
            self.btnPreview.setChecked(False)
        self.btnPreview.setChecked(True)
        self._job("Making the real-quality picture", work, done, fail)

    def _fq_off(self):
        if self._fq is not None:
            self._fq.close_overlay()
            self._fq = None
        self.btnPreview.setChecked(False)

    # ------------------------------------------------ upscale
    UPSCALE_STEP = 1.5                                     # set from Settings > Upscale step

    def resize_dialog(self):
        """The Resize button: type an exact size in px / mm / cm / inch.  The page (or the picture layer being edited) is
        scaled to it, sharp, as ONE undo step.  The dpi is kept in the picture, so Save writes a file of that real size."""
        if not self._loaded:
            return
        if self._fq is not None:
            self._fq_off()
        if self._tool in CROP_KEYS or self._tool == "transform" or self._place_id is not None:
            self._place_id = None
            self._hide_layer = None
            self._go_move()
        import resizedlg
        base, alpha = self.base, self.alpha
        dlg = resizedlg.ResizeDialog(base.size, self.window(), image=base, render=self.render_source(), src=self.path,
                                     name=self.name)
        got = dlg.run()
        if got is None:
            return
        w, h, dpi = got
        if dlg.save_path:                      # "Save as..." in the box: a file at this size / format, the page stays as it is
            self._save_resized_copy(dlg.save_path, (w, h), dpi, dlg.save_quality)
            return
        if (w, h) == tuple(base.size):
            if dpi and base.info.get("dpi", (0,))[0] != dpi:       # only the dpi changed: the pixels stay as they are
                base.info["dpi"] = (float(dpi), float(dpi))
                self.say("Resolution set to %d dpi (the pixels are the same)." % dpi)
            return
        size = (w, h)
        am = (lambda progress: core.resize_to(alpha, size, mask=True)) if self.ctx is not None and alpha is not None else None
        pm = lambda progress, pa: core.resize_to(pa, size, mask=True)
        self._fx_hint = {"title": "Resized", "detail": lambda: "%d \u00d7 %d px  (%d dpi)" % (self.base.size[0], self.base.size[1], dpi)}
        self._edit_base("Resizing", lambda progress: core.resize_to(base, size, dpi=dpi), keep_sel=False, refit=True,
                        alpha_make=am, palpha_make=pm)

    def _save_resized_copy(self, path, size, dpi, quality=None):
        """Resize box > Save as...: writes the picture (all edits) at this size in the format of the file name.  The same
        functions the box used to measure the file size are used here, so the size shown is the size of this file."""
        make, src_path = self.render_source(), self.path

        def work(progress):
            progress(0.2, "resizing")
            img = core.resized_for_save(make(), size, dpi)
            progress(0.7, "writing the file")
            core.save_image(img, path, src=src_path, quality=quality)
            return os.path.getsize(path)

        def done(n):
            self.message.emit("Saved: %s  (%d x %d px, %.2f KB)" % (path, size[0], size[1], n / 1024.0))
        self._job("Saving " + os.path.basename(path), work, done)

    def upscale(self):
        """The Upscale button: the picture (the page, or the picture layer being edited) gets UPSCALE_STEP times bigger and
        stays sharp. One click = one undo step; click again for more."""
        if not self._loaded:
            return
        if self._fq is not None:
            self._fq_off()
        if self._tool in CROP_KEYS or self._tool == "transform" or self._place_id is not None:
            self._place_id = None
            self._hide_layer = None
            self._go_move()
        f = float(self.UPSCALE_STEP)
        base, alpha = self.base, self.alpha
        if core.upscale_size(base.size, f) is None:
            self._warn("Already as big as it can get. The limit is %d px on the long side." % core.MAX_UPSCALE_SIDE)
            return
        am = (lambda progress: core.upscale_image(alpha, f, mask=True)) if self.ctx is not None and alpha is not None else None
        pm = lambda progress, pa: core.upscale_image(pa, f, mask=True)
        self._fx_hint = {"title": "Upscaled", "detail": lambda: "%d \u00d7 %d px  (\u00d7%g)" % (self.base.size[0], self.base.size[1], f)}
        self._edit_base("Upscaling", lambda progress: core.upscale_image(base, f), keep_sel=False, refit=True, alpha_make=am,
                        palpha_make=pm)

    def enhance_text(self):
        """Text tab > Improve text.  No selection: the whole page / the layer being edited gets clearer (and bigger by the
        chosen factor).  With a selection: only inside it, same size.  One click = one undo step."""
        if not self._loaded:
            return
        if self._fq is not None:
            self._fq_off()
        if self._tool in CROP_KEYS or self._tool == "transform" or self._place_id is not None:
            self._place_id = None
            self._hide_layer = None
            self._go_move()
        f = float(_TEXT_SCALES[max(0, self.textScaleGroup.checkedId())])
        level = max(0, self.textLevelGroup.checkedId()) + 1
        base, alpha, sel = self.base, self.alpha, self.sel
        part = sel is not None
        if part:
            f = 1.0                                          # a part cannot change the size of the page
        elif f > 1.0 and textenhance.enhance_size(base.size, f) is None:
            self._warn("Already as big as it can get. The limit is %d px on the long side." % textenhance.MAX_SIDE)
            return
        bb = self._sel_bbox() if part else None
        grow = f > 1.0
        mask = self._mask_img(sel, base.size) if part else None
        has_alpha = base.mode == "RGBA"

        def make(progress):
            rgb = base.convert("RGB")
            progress(0.1, "")
            out = textenhance.enhance(rgb, f, level, mask=mask)
            if has_alpha:
                a = base.getchannel("A")
                out = out.convert("RGBA")
                out.putalpha(a.resize(out.size, Image.Resampling.BICUBIC) if out.size != a.size else a)
            return out

        am = (lambda progress: alpha.resize(textenhance.enhance_size(alpha.size, f), Image.Resampling.BICUBIC)) \
            if (grow and self.ctx is not None and alpha is not None) else None
        pm = (lambda progress, pa: pa.resize(textenhance.enhance_size(pa.size, f), Image.Resampling.BICUBIC)) if grow else None
        self._fx_hint = {"title": "Text improved", "rect": bb,
                         "detail": (lambda: "%d \u00d7 %d px  (\u00d7%g)" % (self.base.size[0], self.base.size[1], f)) if grow
                         else ("only the selected part" if part else "same size")}
        self._edit_base("Enhancing text", make, keep_sel=True, refit=grow, alpha_make=am, palpha_make=pm)

    # ------------------------------------------------ auto crop
    @staticmethod
    def _inset_quad(quad, k=0.005):
        """The 4 corners moved a hair towards the middle, so no dark sliver of the table is left at the edge."""
        cx = sum(p[0] for p in quad) / 4.0
        cy = sum(p[1] for p in quad) / 4.0
        return [(cx + (x - cx) * (1.0 - k), cy + (y - cy) * (1.0 - k)) for x, y in quad]

    def auto_crop(self, adjust=True):
        """Finds the paper / card / book page in the picture and puts the 4 corners on it (one option: find + fix corners).
        Drag a corner if it is not exact, then Enter = cut it out and make it straight and rectangular (Ctrl+Z undoes it)."""
        if not self._loaded:
            return
        if self._fq is not None:
            self._fq_off()
        if self._tool in CROP_KEYS or self._tool == "transform" or self._place_id is not None:
            self._place_id = None
            self._hide_layer = None
            self._go_move()
        base = self.base

        def work(progress):
            progress(0.15, "looking for the page")
            return scanner.detect_document(base, return_score=True)

        def done(r):
            if self._dead or self.base is not base:
                return
            quad, found, info = r
            W, H = base.size
            area = abs(sum(quad[i][0] * quad[(i + 1) % 4][1] - quad[(i + 1) % 4][0] * quad[i][1] for i in range(4))) / 2.0
            sure = found and info["score"] >= AUTO_OK_SCORE and info["edge"] >= AUTO_OK_EDGE and area >= 0.08 * W * H
            self._set_tool("persp")                       # the 4 corners, on the page, ready to drag
            s = self.scale
            self.canvas.set_quad([(x * s, y * s) for x, y in quad])
            if found and sure:
                self._notify("crop", "Page found", "Drag a corner if it is not exact, then press Enter")
            elif found:
                self._notify("crop", "Not sure about the page", "Check the 4 corners, drag them onto the page corners, then press Enter")
            else:
                self._notify("crop", "No page found clearly", "Drag the 4 corners onto the page corners, then press Enter")
        self._job("Looking for the page", work, done)

    def _warp_apply(self, quad, title="Straightened"):
        """Cut the area inside 4 corners (picture pixels) out and make it a straight rectangle with the page's real proportions."""
        base, alpha = self.base, self.alpha
        inlayer = self.ctx is not None
        back = self._auto_back

        def make(progress):
            return scanner.straighten(base, quad)
        am = (lambda progress: scanner.straighten(alpha.convert("RGB"), quad).convert("L")) if inlayer else None
        pm = lambda progress, pa: scanner.straighten(pa.convert("RGB"), quad).convert("L")

        def after():
            self._clear_clone()
            self._go_move()
            if back:
                self._auto_back = False
                self.leave_layer()
        self._fx_hint = {"title": title, "detail": lambda: "%d \u00d7 %d px" % self.base.size}
        self._edit_base("Cropping", make, keep_sel=False, refit=True, after=after, alpha_make=am, palpha_make=pm)

    def _cmp_mode(self):
        if self._cmp is None:
            return
        side = self._cmp.mode == "slider"
        self._cmp.set_mode("side" if side else "slider")
        self.btnCmpMode.setText("Side by side" if side else "Slider")

    def picture_tab_active(self):
        """True while the 'Picture' tab (overlay pictures: signature, stamp ...) is the open tab."""
        return self._loaded and self.stackPages.currentIndex() == self.TAB_PICTURE

    def src_path(self):
        """The picture's original file: the saved-over file is backed up when 'Save' replaces it."""
        return getattr(self, "orig_path", None) or self.path

    def _drop_temp_files(self):
        """The temporary files of this picture (edited copy for drag / copy / print, backup of a replaced original)."""
        paths = []
        if self._export is not None:
            paths.append(self._export[1])
            self._export = None
        if self.orig_path and os.path.dirname(self.orig_path) == core.ORIG_DIR:
            paths.append(self.orig_path)
        for p in paths:
            try:
                if os.path.abspath(p) in CLIP_FILES:
                    continue                          # copied to the clipboard: still pasteable after this picture is removed
                if os.path.dirname(os.path.abspath(p)) in (os.path.abspath(EXPORT_DIR), os.path.abspath(core.ORIG_DIR)):
                    os.remove(p)
            except OSError:
                pass

    def hibernate(self):
        """The window goes to sleep (tray): the undo / redo pictures move to the temporary disk file and the render cache is
        dropped.  Nothing of the work is lost: Undo / Redo read the pictures back, the cache is made again when needed."""
        if self._dead:
            return
        if spill.can_write():
            for steps in (self.undo, self.redo):
                for i in range(len(steps)):
                    try:
                        if not spill.is_demoted(steps[i]):
                            steps[i] = spill.demote(steps[i])
                    except Exception:
                        pass
        self._cache = {}

    def dispose(self):
        """The picture is being removed: stop timers, ignore everything that is still being computed for it."""
        self._dead = True
        self._drop_temp_files()
        if self._cmp is not None:
            self._compare_off()
        if self._fq is not None:
            self._fq_off()
        for t in ("_timer", "_focus_timer", "_gest_timer", "_bg_timer", "_shadow_timer", "_type_timer"):
            tm = getattr(self, t, None)
            if tm is not None:
                tm.stop()
        self.base = self.prev = self._lab = self._orig_q = None
        self.undo = []
        self.redo = []
        self._cache = {}

    # ------------------------------------------------------------- loading
    def _page_no(self):
        """1-based place of this picture among the thumbnails (the carousel order), 0 when unknown."""
        par = self.parentWidget()
        cards = getattr(par, "cards", None)
        try:
            return cards.index(self) + 1 if cards else 0
        except ValueError:
            return 0

    def load_async(self, foreground=False):
        """Open the picture in a worker thread (reading + preview), so sliding to it never freezes the window.
        foreground = the picture the user is looking at: shows the progress bar.  Otherwise it is a quiet pre-load."""
        if self._dead or self._loaded or self._failed or self._loading:
            return
        self._loading = True
        self.canvas.set_message("Opening %s ..." % self.name)
        path, adjs, look = self.path, copy.deepcopy(self.adjs), dict(self.look)

        def work(progress):
            progress(0.15, "reading")
            base = core.load_image(path)
            progress(0.7, "preparing the view")
            return base, self._build_view(base, adjs, look, None, None)

        def done(r):
            self._loading = False
            if self._dead or self._loaded or self._failed:
                return
            base, v = r
            self.base = base
            self._loaded = True
            self._enable_tools(True)
            self._adopt_view(v, True)
            self._cur_snap = self._snap()
            self._sel_label()
            if self._pending is not None:             # settings copied from another picture while this one was not open
                st, self._pending = self._pending, None
                self._apply_now(st, rebuild=True)

        def fail(msg):
            self._loading = False
            if self._dead:
                return
            self._failed = True
            self.canvas.set_message("This picture cannot be opened\n%s" % msg.splitlines()[0])
        if foreground and self.runner is not None:
            self.runner.run("Opening " + self.name, work, done, fail, light=True)
        else:
            run_background(work, done, fail)

    def ensure_loaded(self):
        if self._loaded or self._failed:
            return
        QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
        try:
            self.base = core.load_image(self.path)
            self._loaded = True
            self._enable_tools(True)
            if self._pending is not None:
                st, self._pending = self._pending, None
                self._apply_now(st, rebuild=False)
            self._rebuild_preview(refit=True)
            self._cur_snap = self._snap()
            self._sel_label()
        except Exception as ex:
            self._failed = True
            self.canvas.set_message("This picture cannot be opened\n%s" % ex)
        finally:
            QApplication.restoreOverrideCursor()

    @staticmethod
    def _build_view(base, adjs, look, sel, deco=None, palpha=None):
        """Everything slow about showing a picture (preview, colour maths, first render). Runs in a worker thread.
        deco(out) puts the picture layers on the page (or the chess-board behind a layer).
        palpha = the transparency of a page that was cropped to a shape: the outside is shown as a chess-board."""
        prev, scale = core.make_preview(base)
        cache = {}
        lab = core.rgb_to_lab(prev) if core.active_adjs(adjs) else None
        out = core.render(prev, adjs, look, lab=lab, cache=cache,
                          sel=sel if (sel is not None and sel.shape == prev.shape[:2]) else None)
        if palpha is not None:
            out = core.show_alpha(out, palpha)
        bare = np_to_qimage(out) if deco is not None else None       # the page without its layers (they are drawn live)
        if deco is not None:
            out = deco(out)
        return {"prev": prev, "scale": scale, "lab": lab, "cache": cache, "out": out, "qimg": np_to_qimage(out),
                "bare": bare}

    @staticmethod
    def _deco_from(ctx, alpha, layers, hide=None, cache=None):
        if ctx is not None and alpha is not None:
            return lambda out: core.show_alpha(out, alpha)
        if layers:
            return lambda out: np.asarray(core.composite_layers_fast(Image.fromarray(out), layers, hide, cache))
        return None

    def _deco(self):
        return self._deco_from(self.ctx, self.alpha, self.layers, self._hide_layer, self._lcache)

    @staticmethod
    def _fp(v):
        """A hashable fingerprint of settings (numbers, text, lists, dicts; anything else by identity)."""
        if v is None or isinstance(v, (int, float, str, bool)):
            return v
        if isinstance(v, (list, tuple)):
            return tuple(Card._fp(x) for x in v)
        if isinstance(v, dict):
            return tuple(sorted((str(k), Card._fp(x)) for k, x in v.items()))
        return ("id", id(v))

    def _base_key(self):
        """Everything that makes the picture BEFORE the layers.  Same key = no need to redo the colour maths."""
        return (self._view_gen, id(self.prev), id(self.base), id(self.sel), self._sel_ver, self.ctx,
                self._fp(self.look), self._fp([a for a in self.adjs if core.adj_active(a)]))

    def _adopt_view(self, v, refit=True):
        self._view_gen += 1
        self.prev, self.scale = v["prev"], v["scale"]
        self.canvas.unit = 1.0 / max(self.scale, 1e-6)          # the drag HUD shows real picture pixels
        self._lab = v["lab"]
        self._cache = v["cache"]
        if self.sel is not None and self.sel.shape != self.prev.shape[:2]:
            self.sel = None
        w, h = self.base.size
        self.lblInfo.setText("%d × %d px" % (w, h))
        if not self._size_init:
            self._size_init = True
            size = max(8, min(200, int(round(max(w, h) / 60.0))))
            self.sizeSlider.blockSignals(True)
            self.sizeSlider.setValue(size)
            self.sizeSlider.blockSignals(False)
        self._sync_brush()
        qimg = v.get("qimg") or np_to_qimage(v["out"])
        if refit:
            self.canvas.set_images(qimg, self.prev)
            self.canvas.set_bare(v.get("bare"))
        else:
            self.canvas.set_display(qimg, self.prev, v.get("bare"))
        self._sync_live()
        self.canvas.set_selection(self.sel)
        self._hl_key = None
        self._sel_label()
        self._update_buttons()

    def _rebuild_preview(self, refit=True):
        v = self._build_view(self.base, self.adjs, self.look, self.sel, self._deco(),
                             self.palpha if self.ctx is None else None)
        self._adopt_view(v, refit)

    def _get_lab(self):
        if self._lab is None:
            self._lab = core.rgb_to_lab(self.prev)
        return self._lab

    def _focus_adj(self):
        if self._focus_id is None:
            return None
        for a in self.adjs:
            if a["id"] == self._focus_id:
                return a
        return None

    _live_cache = None

    def _live_image(self, l):
        """The layer's picture for drawing on screen: big (sharp when zoomed in), kept until the layer changes."""
        if self._live_cache is None:
            self._live_cache = {}
        sig = (id(l["rgb"]), id(l["a"]), l.get("opacity", 100), l.get("border"), l.get("shadow"), l.get("rnd", 0))
        hit = self._live_cache.get(l["id"])
        if hit is not None and hit[0] == sig:
            return hit[2]
        rgba = core.layer_rgba(l, pend=False)
        f = min(1.0, 2400.0 / max(rgba.size))
        if f < 1.0:
            rgba = rgba.resize((max(1, int(rgba.width * f)), max(1, int(rgba.height * f))), Image.Resampling.LANCZOS)
        arr = np.ascontiguousarray(np.asarray(rgba))
        qi = QImage(arr.data, arr.shape[1], arr.shape[0], arr.shape[1] * 4, QImage.Format.Format_RGBA8888).copy()
        self._attach_shadow(qi, l, rgba)
        self._live_cache[l["id"]] = (sig, (l["rgb"], l["a"]), qi)     # (the objects are kept so their ids stay unique)
        return qi

    def _sync_live(self):
        """Draw every visible layer on the screen at full sharpness (the one being moved is drawn by the Transform box,
        the other selected ones by the canvas group, so they all move together).
        The page itself comes without layers; saving / printing never use this (they are made at full size)."""
        cv = getattr(self, "canvas", None)
        if cv is None or self.prev is None:
            return
        if self.ctx is not None or cv._bare is None:
            cv.set_live([])
            cv.set_group([])
            return
        PH, PW = self.prev.shape[:2]
        hid = set()
        if self._tool == "transform" and self._place_id is not None and len(self.sel_group) > 1:
            hid = set(self.sel_group) - {self._place_id}
        live, ents = [], []
        for l in self.layers:
            if not l.get("visible", True) or l["id"] == self._hide_layer:
                continue
            try:
                d = {"img": self._live_image(l), "pts": [(x * PW, y * PH) for x, y in l["grid"]], "n": l["n"]}
                if l["id"] in hid:
                    ents.append(dict(d, id=l["id"]))
                else:
                    live.append(d)
            except Exception:
                _log("live layer")
                cv.set_live([])
                return
        if self._live_cache:
            self._live_cache = {k: v for k, v in self._live_cache.items() if any(x["id"] == k for x in self.layers)}
        cv.set_live(live, active=bool(self.layers))
        cv.set_group(ents)

    def _compute(self):
        """Render on the spot (tests, small jobs)."""
        focus = self._focus_adj()
        lab = self._get_lab() if (core.active_adjs(self.adjs) or focus is not None) else None
        out = core.render(self.prev, self.adjs, self.look, lab=lab, cache=self._cache, sel=self.sel)
        self._show_highlight(focus, None if focus is None else core.get_mask(self.prev, focus, lab, self._cache))
        deco = self._deco()
        return deco(out) if deco is not None else out

    def _show_highlight(self, focus, mask):
        if focus is not None and (self._pick_pending or (self.sel is not None and self.sel is getattr(self, "_pick_sel_ref", None))):
            focus, mask = None, None                 # a picked color IS the selection now: no second (blue) outline on top of it
            if self._hl_key != "pick-selected":
                self._hl_key = "pick-selected"
                self.canvas.set_highlight(None)
            return
        key = None if focus is None else (focus["id"], core.adj_key(focus), self._sel_ver)
        if key == self._hl_key:
            return
        self._hl_key = key
        if mask is not None and self.sel is not None:
            mask = mask * self.sel
        self.canvas.set_highlight(mask)

    def _render_now(self):
        """Live preview in a worker thread; if more slider moves arrive meanwhile, one more pass follows."""
        if not self._loaded or self.prev is None:
            return
        if self._rendering:
            self._again = True
            return
        self._rendering = True
        self._again = False
        gen = self._view_gen
        prev, cache, lab0 = self.prev, self._cache, self._lab
        adjs = copy.deepcopy(self.adjs)
        look, sel = dict(self.look), self.sel
        focus = copy.deepcopy(self._focus_adj())
        deco = self._deco()
        bkey = None if focus is not None else self._base_key()
        bc = self._base_cache
        cached = bc[2] if (bkey is not None and bc is not None and bc[0] == bkey) else None

        def work(progress):
            lab = lab0
            if cached is not None:                       # only the layers changed: the page itself is already made
                out0 = cached
            else:
                if lab is None and (core.active_adjs(adjs) or focus is not None):
                    lab = core.rgb_to_lab(prev)
                out0 = core.render(prev, adjs, look, lab=lab, cache=cache, sel=sel)
            out = deco(out0) if deco is not None else out0
            hl = None if focus is None else core.get_mask(prev, focus, lab, cache)
            return np_to_qimage(out), hl, lab, out0, (np_to_qimage(out0) if deco is not None else None)

        def done(res):
            self._rendering = False
            if self._dead:
                return
            if gen == self._view_gen:
                out, hl, lab, out0, bare = res
                if bkey is not None:
                    self._base_cache = (bkey, (prev, sel, self.base), out0)
                if self._lab is None and lab is not None:
                    self._lab = lab
                self.canvas.set_display(out, None, bare)
                self._sync_live()
                self._show_highlight(focus, hl)
            if self._again:
                self._again = False
                self._render_now()

        def fail(msg):
            self._rendering = False
            if self._dead:
                return
            self.message.emit("Preview problem: " + msg.splitlines()[0])
        run_background(work, done, fail)

    def render_sync(self):
        """For the self test: draw the picture now, without a worker thread."""
        self.canvas.set_display(np_to_qimage(self._compute()))

    # --------------------------------------------------------------- state
    def is_edited(self):
        return (self.ops > 0 or bool(self.layers) or self._pending is not None or core.look_edited(self.look)
                or bool(core.active_adjs(self.adjs)))

    def is_unsaved(self):
        return self.is_edited() and self._ver != self._saved_ver

    def _touch(self):
        self._ver += 1
        if self._fq is not None:                       # the picture changed: the real-quality preview is out of date
            self._fq_off()
        if not self._gest:
            self._cur_snap = self._snap()
        self._update_buttons()
        self.editedChanged.emit(self)

    def mark_saved(self, path):
        self._saved_ver = self._ver
        self.saved_path = path
        self._update_buttons()
        self.editedChanged.emit(self)

    def render_args(self):
        """A snapshot of everything needed to produce the final picture (safe to use in a worker thread)."""
        self._inline_flush()                                   # text typed a moment ago is in the picture
        self.ensure_loaded()
        layers = self._layers_now()
        if self.ctx is not None and self._stash is not None:          # a layer is open: the result is still the whole page
            st = self._stash
            return (st["base"], copy.deepcopy(st["adjs"]), dict(st["look"]), st["sel"], layers, st.get("palpha"))
        return (self.base, copy.deepcopy(self.adjs), dict(self.look), self.sel, layers, self.palpha)

    def _layers_now(self):
        """The layers as they are right now (the one being edited with its unfinished settings)."""
        if self.ctx is None:
            return list(self.layers)
        pend = None
        if core.active_adjs(self.adjs) or core.look_edited(self.look):
            pend = (copy.deepcopy(self.adjs), dict(self.look), self.sel)
        grp = self._group_ids()
        out = []
        for l in self.layers:
            if l["id"] == self.ctx:
                out.append(dict(l, rgb=self.base, a=self.alpha, pend=pend))
            elif pend is not None and l["id"] in grp and l.get("text") is None:
                out.append(dict(l, pend=pend))           # the other layers of the group get the same settings
            else:
                out.append(l)
        return out

    def _group_ids(self):
        """Layers edited together with the open one (Ctrl + click selected several)."""
        if self.ctx is None or self.ctx not in self.sel_group or len(self.sel_group) < 2:
            return set()
        return set(self.sel_group) - {self.ctx}

    def result_image(self):
        return core.render_full(*self.render_args())

    def render_source(self):
        """A function that makes the final picture; call it in a worker thread.  A picture that was never opened is read
        there too (with the settings copied to it), so saving many pictures does not freeze the window."""
        if self._loaded or self._failed:
            args = self.render_args()
            return lambda: core.render_full(*args)
        path, st = self.src_path(), copy.deepcopy(self._pending)

        def make():
            base = core.load_image(path)
            if st is None:
                return base
            look = core.new_look(**st["look"])
            if st.get("shadow"):
                opts = dict(core.SHADOW_DEFAULTS)
                opts.update(st.get("shadow_opts") or {})
                base = core.remove_shadow(base, opts["strength"] / 100.0, None, opts)
            return core.render_full(base, copy.deepcopy(st["adjs"]), look, None, [])
        return make

    def can_replace(self):
        """Save can replace the original file: opened from the disk (not phone / clipboard) and writable."""
        if self._has_transparency() and os.path.splitext(self.path)[1].lower() in (".jpg", ".jpeg", ".bmp"):
            return False                                   # the transparent outside would be lost: save a new PNG instead
        return (self.origin == "file" and os.path.isfile(self.path) and os.access(self.path, os.W_OK)
                and os.access(os.path.dirname(self.path) or ".", os.W_OK))

    def out_name(self):
        stem = os.path.splitext(self.name)[0]
        ext = core.out_ext(self.name)
        if self._has_transparency() and ext in (".jpg", ".jpeg", ".bmp"):
            ext = ".png"                                  # a shaped page keeps its transparent outside only in PNG / WEBP / TIF
        return stem + "_edited", ext

    def _has_transparency(self):
        """The page was cropped to a shape (its outside is transparent)."""
        pa = self.palpha if self.ctx is None else (self._stash or {}).get("palpha")
        return pa is not None

    # ------------------------------------------------- history (undo / redo)
    def _snap(self):
        return {"base": self.base, "adjs": copy.deepcopy(self.adjs), "look": dict(self.look),
                "shadow": self._shadow_done, "sel": self.sel, "ops": self.ops, "shadow_src": self.shadow_src,
                "ctx": self.ctx, "alpha": self.alpha, "palpha": self.palpha, "stash": self._stash, "layers": list(self.layers)}

    KEEP_RESIDENT = 2          # the newest steps stay in memory (instant undo); older ones live on the disk, lossless

    def _spill_old(self, steps):
        """Old steps: their big pictures go to a temporary file (raw pixels, no quality loss, read back by Undo / Redo)."""
        if not spill.can_write():
            return
        for i in range(len(steps) - self.KEEP_RESIDENT):
            if not spill.is_demoted(steps[i]):
                steps[i] = spill.demote(steps[i])

    def _history_too_big(self, disk):
        n, nbytes = spill.cost(self.undo)
        if disk:
            return n > spill.MAX_PICTURES or nbytes > spill.MAX_BYTES
        return n > 12                                # no room on the disk: the old memory limit

    def _push_undo(self, st):
        self.undo.append(st)
        self.redo = []
        self._spill_old(self.undo)
        disk = spill.can_write()
        while len(self.undo) > 80 or (len(self.undo) > 1 and self._history_too_big(disk)):
            self.undo.pop(0)
        self._update_buttons()

    def _checkpoint(self, label=None):
        """Call BEFORE changing anything that must be one undo step (a selection, an erase, a crop ...)."""
        if self._gest:
            self._gest_timer.stop()
            self._gest = False
        st = self._snap()
        if label:
            st["label"] = label                      # the toast of Undo / Redo says what is undone
        self._push_undo(st)

    def _begin_change(self):
        """Slider / colour row moved: the first move of a drag stores the 'before' state, the rest is one step."""
        if not self._gest:
            self._gest = True
            st = dict(self._cur_snap if self._cur_snap is not None else self._snap())
            st["label"] = "Adjustment"
            self._push_undo(st)
        self._gest_timer.start(700)

    def _end_gesture(self):
        self._gest = False
        self._cur_snap = self._snap()

    def _sync_sliders(self):
        for k, row in self.lookRows.items():
            row.set_value(self.look[k])
        for k, row in self.shadowRows.items():
            row.set_value(self.shadow_opts[k])
        i = ("color", "gray", "bw").index(self.shadow_opts.get("mode", "color"))
        self.modeOut.button(i).setChecked(True)

    def _set_fields(self, st):
        self.base = st["base"]
        self.adjs = copy.deepcopy(st["adjs"])
        self.look = core.new_look(**st["look"])
        self._shadow_done = st["shadow"]
        self.sel = st.get("sel")
        self.ops = st["ops"]
        self.shadow_src = st.get("shadow_src")
        self.ctx, self.alpha, self._stash = st.get("ctx"), st.get("alpha"), st.get("stash")
        self.palpha = st.get("palpha")
        self.layers = list(st.get("layers", []))
        if self.sel_layer is not None and not any(l["id"] == self.sel_layer for l in self.layers):
            self.sel_layer = None
        self._sel_ver += 1
        self.colors.rebuild(self.adjs)
        self._sync_sliders()
        self._refresh_layers_ui()

    def _goto(self, st):
        """Show a stored state (undo / redo)."""
        if self._tool in CROP_KEYS or self._tool == "transform":
            self._go_move()
        self._clear_clone()
        if st["base"] is self.base and st.get("ctx") == self.ctx and st.get("alpha") is self.alpha \
                and st.get("palpha") is self.palpha:   # same picture: only values / selection changed
            self._set_fields(st)
            self.canvas.set_selection(self.sel)
            self._hl_key = None
            self._sel_label()
            self._timer.start()
            self._touch()
            return

        def work(progress):
            return self._build_view(st["base"], st["adjs"], core.new_look(**st["look"]), st.get("sel"),
                                    self._deco_from(st.get("ctx"), st.get("alpha"), st.get("layers", [])),
                                    st.get("palpha") if st.get("ctx") is None else None)

        def done(v):
            self._set_fields(st)
            self._adopt_view(v, True)
            self._touch()
        self._job("Undo / redo", work, done)

    def undo_step(self):
        self._inline_end()
        if not self._loaded:
            return
        if self._tool == "transform" and self.canvas.in_transform():       # a transform is running: undo goes back inside it
            if not self.canvas.tf_undo():
                self.cancel_pending()                                        # nothing left to step back: untransform
                self.message.emit("Transform cancelled: everything is as it was before.")
            else:
                mode = self.canvas.tf_mode_name()
                if mode in self.tfBtns:
                    self.tfBtns[mode].setChecked(True)
            return
        if self._gest:
            self._gest_timer.stop()
            self._end_gesture()
        fx = self.canvas.fx
        if not self.undo:
            fx.info("undo", "Nothing to undo", "this is how it was opened")
            return
        st = self.undo.pop()
        try:
            st = spill.promote(st)
        except Exception as ex:                      # the temporary file was removed by something else
            _log("undo: %s" % ex)
            self.undo = []
            self._update_buttons()
            fx.info("undo", "Cannot undo further", "the temporary undo file is gone")
            return
        lab = st.get("label") or "last change"
        snap = self._snap()
        snap["label"] = lab
        self.redo.append(snap)
        self._spill_old(self.redo)
        self._goto(st)
        fx.info("undo", "Undo", lab + (", %d more to undo" % len(self.undo) if self.undo else ", back to the start"))
        fx.pulse("undo")

    def redo_step(self):
        self._inline_end()
        if not self._loaded:
            return
        if self._gest:
            self._gest_timer.stop()
            self._end_gesture()
        fx = self.canvas.fx
        if not self.redo:
            fx.info("redo", "Nothing to redo")
            return
        st = self.redo.pop()
        try:
            st = spill.promote(st)
        except Exception as ex:
            _log("redo: %s" % ex)
            self.redo = []
            self._update_buttons()
            fx.info("redo", "Cannot redo", "the temporary undo file is gone")
            return
        lab = st.get("label") or "change"
        snap = self._snap()
        snap["label"] = lab
        self.undo.append(snap)
        self._spill_old(self.undo)
        self._goto(st)
        fx.info("redo", "Redo", lab + (", %d more to redo" % len(self.redo) if self.redo else ""))
        fx.pulse("redo")

    def _edit_base(self, label, make, keep_sel=True, refit=False, after=None, msg=None, shadow_src=None, merge=False,
                   checkpoint=True, fail=None, alpha_make=None, palpha_make=None, clear_palpha=False,
                   palpha_start=False):
        """Change the picture itself (erase, crop, rotate, move ...) in a worker thread, then show it.
        make(progress) -> new PIL image, or (new image, new selection)."""
        hint, self._fx_hint = (getattr(self, "_fx_hint", None) or {}), None
        fx = self.canvas.fx
        kind, title = action_for(label)
        quiet = merge                                  # a live slider drag: no toast for every little step
        if not quiet:
            fx.busy(kind, label + "\u2026")
        adjs = copy.deepcopy(self.adjs)
        look, sel_in = dict(self.look), self.sel
        ctx_in, alpha_in, layers_in, hide_in = self.ctx, self.alpha, self.layers, self._hide_layer
        pa_in = self.palpha if ctx_in is None else None           # the page's own transparency (a shaped page)

        def work(progress):
            res = make(progress)
            if isinstance(res, tuple):
                new, sel_out = res
            else:
                new, sel_out = res, (sel_in if keep_sel else None)
            na = alpha_make(progress) if (alpha_make is not None and ctx_in is not None) else alpha_in
            if clear_palpha:
                npa = None
            elif palpha_make is not None and ctx_in is None and (pa_in is not None or palpha_start):
                npa = palpha_make(progress, pa_in)
            else:
                npa = pa_in
            progress(0.9, "Showing")
            return (new, sel_out, self._build_view(new, adjs, look, sel_out, self._deco_from(ctx_in, na, layers_in, hide_in), npa),
                    na, npa)

        def done(r):
            new, sel_out, v, na, npa = r
            if not checkpoint:
                self.ops += 1
            elif merge and self._gest:               # a live shadow slider drag is ONE undo step
                self._gest_timer.start(2500)
            else:
                self._checkpoint()
                self.ops += 1
                if merge:
                    self._gest = True
                    self._gest_timer.start(2500)
            self.shadow_src = shadow_src
            if ctx_in is not None and self.ctx == ctx_in:         # (after the undo step above: it keeps the picture as it was)
                self.alpha = na
            if ctx_in is None and self.ctx is None:
                self.palpha = npa
            self.base = new
            self.sel = sel_out
            self._sel_ver += 1
            self._adopt_view(v, refit)
            self._touch()
            if after is not None:
                after()
            if checkpoint and self.undo:
                self.undo[-1].setdefault("label", hint.get("title") or title)
            if not quiet:
                detail = hint.get("detail")
                if callable(detail):
                    detail = detail()
                fx.done(kind, hint.get("title") or title, detail or "")
                fx.pulse(kind, hint.get("rect"), hint.get("effect", "pulse"))
            if msg:
                self.message.emit(msg)

        def on_fail(m):
            fx.fail("Could not finish", (m or "").splitlines()[0] if m else "")
            if fail is not None:
                fail(m)
        self._job(label, work, done, on_fail)

    # ------------------------------------------------ picture layers (signature, stamp ...)
    BG_DEFAULT = {"strength": 50, "soft": 30, "uneven": False, "tint": "orig", "opacity": 100, "remove": True,
                  "fine": 70, "specks": 50}

    def _layer(self, lid):
        for l in self.layers:
            if l["id"] == lid:
                return l
        return None

    def _replace_layer(self, lid, **kw):
        self.layers = [dict(l, **kw) if l["id"] == lid else l for l in self.layers]

    # ------------------------------------------------ groups: layers that stay together (click one = all are selected)
    def _linked_ids(self, lid):
        """Ids of every layer that is in the same group as this one (just [lid] if it is not grouped)."""
        l = self._layer(lid)
        g = None if l is None else l.get("group")
        if not g:
            return [lid]
        return [x["id"] for x in self.layers if x.get("group") == g] or [lid]

    def _pick_group(self, lid):
        """The layer was clicked: when it belongs to a group, the whole group becomes the selection."""
        m = self._linked_ids(lid)
        if len(m) > 1:
            self.sel_group = set(m)
            self.sel_main = False
        return len(m) > 1

    def group_layers(self):
        """Group (Ctrl+G): the selected layers (Ctrl + click several) are tied together: they select, move, resize,
        rotate and fade as ONE.  The pixels are not changed; Ungroup (Ctrl+Shift+G) frees them again."""
        if not self._loaded or self.ctx is not None:
            return
        ids = set(self.sel_group)
        cur = self._place_id if self._place_id is not None else self.sel_layer
        if cur is not None:
            ids.add(cur)
        ids = {i for i in ids if self._layer(i) is not None}
        if len(ids) < 2:
            self.message.emit("Select two or more layers first (Ctrl + click them), then Group.")
            return
        if self._tool == "transform" and self._place_id is not None:
            self._commit_layer_pts()
        self._layer_seq += 1
        gid = "g%d_%s" % (self._layer_seq, uuid.uuid4().hex[:6])
        self._checkpoint("Group")
        self.layers = [dict(l, group=gid) if l["id"] in ids else l for l in self.layers]
        self.sel_group = set(ids)
        self.ops += 1
        self._touch()
        self._refresh_layers_ui()
        self._notify("ok", "Grouped", "%d layers move together" % len(ids))

    def ungroup_layers(self):
        """Ungroup (Ctrl+Shift+G): the group of the selected layer is dissolved; every layer is free again."""
        if not self._loaded or self.ctx is not None:
            return
        ids = set(self.sel_group)
        cur = self._place_id if self._place_id is not None else self.sel_layer
        if cur is not None:
            ids.add(cur)
        gids = {l.get("group") for l in self.layers if l["id"] in ids and l.get("group")}
        if not gids:
            self.message.emit("The selected layer is not in a group.")
            return
        self._checkpoint("Ungroup")
        self.layers = [{k: v for k, v in l.items() if k != "group"} if l.get("group") in gids else l for l in self.layers]
        self.ops += 1
        self._touch()
        self._refresh_layers_ui()
        self._notify("ok", "Ungrouped", "the layers are free again")

    def _selection_has_group(self):
        ids = set(self.sel_group)
        cur = self._place_id if self._place_id is not None else self.sel_layer
        if cur is not None:
            ids.add(cur)
        return any(l.get("group") for l in self.layers if l["id"] in ids)

    # ------------------------------------------------ text boxes (Bangla / English)
    def _text_layer(self):
        """The selected text box layer, or None."""
        l = None if self.sel_layer is None else self._layer(self.sel_layer)
        return l if (l is not None and l.get("text") is not None and self.ctx is None) else None

    def _show_text_tab_if_text(self, lid):
        l = self._layer(lid)
        if l is not None and l.get("text") is not None:
            self.show_tab(self.TAB_TEXTBOX)

    def add_text_layer(self):
        """A new text box in the middle of the page: it is a picture layer, so it moves / resizes / rotates like one."""
        self.ensure_loaded()
        if not self._loaded:
            return
        if self.ctx is not None:
            self.leave_layer(self.add_text_layer)
            return
        self._layer_seq += 1
        nums = [int(l["name"][9:]) for l in self.layers
                if l.get("text") is not None and l["name"].startswith("Text box ") and l["name"][9:].isdigit()]
        layer = textbox.new_layer(self._layer_seq, textbox.new_style(), self.base.size,
                                  name="Text box %d" % (max(nums, default=0) + 1))
        self._checkpoint("Text box")
        self.layers = self.layers + [layer]
        self.ops += 1
        self.sel_layer = layer["id"]
        self._touch()
        self.show_tab(self.TAB_TEXTBOX)
        self.place_layer_tool(layer["id"])
        self._inline_start(layer["id"])
        self._notify("layer", "Text box added", "type on the page, click outside when done.  Click it again any time: drag = move, Alt + drag = copy, double click = edit")

    def _put_text_layer(self, nl):
        lid = nl["id"]
        self.layers = [nl if x["id"] == lid else x for x in self.layers]
        self.ops += 1
        self._touch()
        if self._tool == "transform" and self._place_id == lid:     # the box on the page follows the typing
            PH, PW = self.prev.shape[:2]
            img = self._layer_qimage(nl)
            if self._inline_lid == lid:
                img.fill(Qt.GlobalColor.transparent)               # the editor on the page shows the text meanwhile
            self.canvas.update_layer_transform(img, [(x * PW, y * PH) for x, y in nl["grid"]], nl["n"])
            self._inline_place()
        else:
            self._timer.start()
        self._refresh_layers_ui()

    def _text_changed(self, patch):
        if self._text_pending and "text" not in patch:
            self._inline_flush()                                     # typing that is still waiting: make it first
        l = self._text_layer()
        if l is None:
            return
        fw = QApplication.focusWidget()
        if "text" not in patch and self._inline_lid == l["id"]:
            # A style (color, size, font, shadow ...) was changed in the side panel while the editor on the page is open:
            # the editor can only show plain text, so close it and show the real picture of the text at once.
            self._inline_end()
            if fw is not None:
                fw.setFocus()
        if not (self._tool == "transform" and self._place_id == l["id"]):
            self.place_layer_tool(l["id"])                           # show the box again (it was put down)
            if fw is not None:
                fw.setFocus()                                        # ... but the typing stays where it was
            l = self._layer(l["id"])
        self._begin_change()                                         # a burst of typing / slider moves = one undo step
        nl = textbox.restyle(l, patch, self.base.size)
        if self._inline_lid == nl["id"] and self._inline.toPlainText() != nl["text"]["text"]:
            self._inline.blockSignals(True)                          # text typed in the side box: show it on the page too
            self._inline.setPlainText(nl["text"]["text"])
            self._inline.blockSignals(False)
        self._put_text_layer(nl)
        textbox.remember_style(nl["text"])

    def _text_opacity(self, v):
        l = self._text_layer()
        if l is None:
            return
        self._begin_change()
        self._replace_layer(l["id"], opacity=int(v))
        self.ops += 1
        self._touch()
        if self._tool == "transform" and self._place_id == l["id"]:
            self.canvas.set_tf_image(self._layer_qimage(self._layer(l["id"])))
        else:
            self._timer.start()

    def duplicate_layer(self, lid=None, offset=0.03):
        """A copy of a picture / text box, a little to the side; the copy is selected."""
        if not self._loaded:
            return
        lid = self.sel_layer if lid is None else lid
        if self.ctx is not None:
            self.leave_layer(lambda: self.duplicate_layer(lid, offset))
            return
        if self._tool == "transform" and self._place_id is not None:
            self._commit_layer_pts()
        l = None if lid is None else self._layer(lid)
        if l is None:
            return
        self._layer_seq += 1
        nl = textbox.duplicate(l, self._layer_seq, offset)
        nl.pop("group", None)
        self._checkpoint("Copy")
        i = next(k for k, x in enumerate(self.layers) if x["id"] == lid)
        self.layers = self.layers[:i + 1] + [nl] + self.layers[i + 1:]
        self.ops += 1
        self.sel_layer = nl["id"]
        self._touch()
        self.place_layer_tool(nl["id"])
        self._notify("copy", "Copy made", "drag it where you want it")

    def _copy_layer_drag(self):
        """Alt + drag on a picture / text box: a copy stays where it is, the original is dragged away."""
        lid = self._place_id
        l = None if lid is None else self._layer(lid)
        if l is None or self.ctx is not None:
            return
        self._checkpoint("Copy")
        ids = [lid] + [g for g in sorted(self.sel_group) if g != lid and self._layer(g) is not None]
        for gid in ids:                          # every selected layer leaves a copy behind (just under it)
            src = self._layer(gid)
            self._layer_seq += 1
            nl = textbox.duplicate(src, self._layer_seq, 0.0)
            nl.pop("group", None)
            i = next(k for k, x in enumerate(self.layers) if x["id"] == gid)
            self.layers = self.layers[:i] + [nl] + self.layers[i:]
        self.ops += 1
        self._touch()
        self._timer.start()
        self._refresh_layers_ui()

    # ---------------------------------------------------------- edit the selected layers right on the page
    def _targets(self):
        """Picture layers that the sliders work on now: the selected one, or all Ctrl-selected ones (page view, no zoom)."""
        if self.ctx is not None:
            return []
        ids = set(self.sel_group)
        if self._place_id is not None:
            ids.add(self._place_id)
        return [l["id"] for l in self.layers if l["id"] in ids and l.get("text") is None]

    @staticmethod
    def _ed_render(src, ed):
        img = src
        sh = ed.get("shadow")
        if sh:
            img = core.remove_shadow(img, sh["strength"] / 100.0, None, sh)
        return core.render_full(img, copy.deepcopy(ed["adjs"]), ed["look"], None)

    def _target_set(self, ids, look=None, shadow=None):
        self._begin_change()
        for lid in ids:
            l = self._layer(lid)
            if l is None:
                continue
            ed = dict(l.get("ed") or {"adjs": [], "look": core.new_look(), "shadow": None})
            ed["look"] = dict(ed["look"])
            if look is not None:
                ed["look"][look[0]] = look[1]
            if shadow == "on":
                ed["shadow"] = dict(self.shadow_opts)
            elif shadow == "live" and ed.get("shadow"):
                ed["shadow"] = dict(self.shadow_opts)
            elif shadow == "live":
                continue
            ed["dirty"] = True
            src = l.get("ed_src")
            self._replace_layer(lid, ed=ed, ed_src=l["rgb"] if src is None else src)
        self._tgt_timer.start()

    def _target_apply(self):
        if self._tgt_busy:
            self._tgt_again = True
            return
        jobs = [(l["id"], l["ed_src"], copy.deepcopy(l["ed"])) for l in self.layers
                if l.get("ed") is not None and l.get("ed_src") is not None and l["ed"].get("dirty")]
        if not jobs:
            return
        self._tgt_busy = True

        def work(progress):
            return [(lid, self._ed_render(src, ed).convert("RGB")) for lid, src, ed in jobs]

        def done(res):
            self._tgt_busy = False
            sent = {lid: ed for lid, _s, ed in jobs}
            for lid, img in res:
                l = self._layer(lid)
                if l is None or l.get("ed") is None:
                    continue
                ed, o = dict(l["ed"]), sent[lid]
                if ed["look"] == o["look"] and ed["adjs"] == o["adjs"] and ed.get("shadow") == o.get("shadow"):
                    ed["dirty"] = False
                else:
                    self._tgt_again = True
                self._replace_layer(lid, rgb=img, ed=ed)
                if self._place_id == lid:
                    self.canvas.set_tf_image(self._layer_qimage(self._layer(lid)))
            self._touch()
            self._timer.start()
            self._sync_live()
            self._fill_layer_list()
            if self._tgt_again:
                self._tgt_again = False
                self._tgt_timer.start()

        def fail(msg):
            self._tgt_busy = False
            self.message.emit("Could not change the layer: " + msg.splitlines()[0])
        run_background(work, done, fail)

    def _sync_target_sliders(self):
        """The sliders show the values of the selected layer (or of the page when no layer is selected)."""
        if self.ctx is not None or not hasattr(self, "lookRows"):
            return
        ids = self._targets()
        look = self.look
        if ids:
            pid = self._place_id if self._place_id in ids else ids[0]
            ed = self._layer(pid).get("ed")
            look = ed["look"] if ed else core.new_look()
        for k, row in self.lookRows.items():
            if k in look:
                row.set_value(look[k])

    def _auto_layer_edit(self):
        """A picture layer is selected (its transform border is shown): the first slider / tool touched works on this
        layer alone - no double click needed.  Text boxes keep their own Aa tab."""
        lid = self._place_id
        l = None if lid is None else self._layer(lid)
        if l is None or self.ctx is not None or l.get("text") is not None:
            return False
        self._commit_layer_pts()
        self.sel_group = set(self.sel_group) | {lid} if self.sel_group else set()
        self.edit_layer(lid)
        return True

    def _layer_double(self):
        lid = self._place_id
        if lid is not None:
            self.edit_layer(lid)

    # typing right on the page (like a Word text box)
    _inline_lid = None
    _inline = None

    def _inline_start(self, lid):
        l = self._layer(lid)
        if l is None or l.get("text") is None or self.ctx is not None:
            return
        if not (self._tool == "transform" and self._place_id == lid):
            self.place_layer_tool(lid)
        if self._inline is None:
            self._inline = textbox.InlineEdit(self.canvas)
            self._inline.textChanged.connect(self._inline_typed)
            self._inline.finished.connect(self._end_layer_session)
        self._inline_lid = lid
        ed = self._inline
        ed.blockSignals(True)
        ed.setPlainText(l["text"]["text"])
        ed.blockSignals(False)
        img = self._layer_qimage(l)
        img.fill(Qt.GlobalColor.transparent)
        PH, PW = self.prev.shape[:2]
        self.canvas.update_layer_transform(img, [(x * PW, y * PH) for x, y in l["grid"]], l["n"])
        self._inline_place()
        ed.show()
        ed.raise_()
        ed.setFocus()
        ed.selectAll()

    def _inline_place(self):
        """Put the editor exactly over the text box (same size, font and color as the text on the page)."""
        lid, ed = self._inline_lid, self._inline
        l = None if lid is None else self._layer(lid)
        if l is None or ed is None or self.ctx is not None:
            return
        PH, PW = self.prev.shape[:2]
        p = [self.canvas.to_wid(QPointF(x * PW, y * PH)) for x, y in l["grid"][:4]]    # TL TR BL BR
        w = math.hypot(p[1].x() - p[0].x(), p[1].y() - p[0].y())
        h = math.hypot(p[2].x() - p[0].x(), p[2].y() - p[0].y())
        cx, cy = sum(q.x() for q in p) / 4.0, sum(q.y() for q in p) / 4.0      # (a turned box is edited upright)
        lw = max(l["tl"][0], 1e-6)
        ed.look(l["text"], w / lw)
        ed.setGeometry(int(cx - w / 2), int(cy - h / 2), max(24, int(w) + 2), max(24, int(h) + 2))

    _text_pending = False

    def _inline_typed(self):
        """A key was typed on the page.  The picture of the text is heavy to make (font shaping, 2x bitmap, effects), so it
        is made once, a moment after the last key - not for every key (that made the program hang while typing)."""
        if self._inline_lid is None or self._inline is None:
            return
        self._text_pending = True
        self._type_timer.start()

    def _inline_flush(self):
        """Make the picture of the typed text now, if some typing is waiting for it."""
        self._type_timer.stop()
        if not self._text_pending:
            return
        self._text_pending = False
        l = self._layer(self._inline_lid) if self._inline_lid is not None and self._inline is not None else None
        if l is not None:
            self._text_changed({"text": self._inline.toPlainText()})

    def _inline_end(self):
        lid, ed = self._inline_lid, self._inline
        if lid is None:
            return
        self._inline_flush()                                              # the last keys are not lost
        self._inline_lid = None
        if ed is not None:
            ed.hide()
        l = self._layer(lid)
        if l is not None and self._tool == "transform" and self._place_id == lid:
            self.canvas.set_tf_image(self._layer_qimage(l))                # the finished picture of the text
            self.canvas.setFocus()

    def add_fixed_layers(self, items, border=None, round_pct=None):
        """Pictures that are put on the page exactly where they belong (the scanned ID card: front and back).
        items = [(name, PIL picture, (x0, y0, x1, y1) as fractions of the page)].  Nothing is cut away from them.
        border = ((r, g, b), thickness) chosen in the Scan window, or None = no border (the Border tab changes it later).
        round_pct = corner roundness used in the Scan window (0 = square, 100 = real card, None = not known: 100); the
        Border tab can change it later (the layer keeps its full rectangular picture, only the transparency is redrawn)."""
        self.ensure_loaded()
        if not self._loaded or self.ctx is not None:
            return
        bg = dict(self.BG_DEFAULT, remove=False, opacity=100)
        rp = idscan.ROUND_PCT if round_pct is None else max(0, int(round_pct))
        self._checkpoint("ID card")
        new = []
        for name, im, (x0, y0, x1, y1) in items:
            self._layer_seq += 1
            rgb = im.convert("RGB")
            alpha = im.getchannel("A") if im.mode == "RGBA" else Image.new("L", rgb.size, 255)      # round card corners = transparent
            new.append({"id": self._layer_seq, "name": name, "rgb": rgb, "a": alpha, "src": rgb,
                        "sa": None, "bg": bg, "grid": [(x0, y0), (x1, y0), (x0, y1), (x1, y1)], "n": 1,
                        "opacity": 100, "visible": True,
                        "border": border, "idcard": True,
                        "round_on": rp > 0, "round_pct": rp if rp > 0 else self._round_pref()[1]})
        self.layers = self.layers + new
        self.ops += 1
        self.sel_layer = None
        self._touch()
        self.show_tab(self.TAB_LAYERS)
        self._refresh_layers_ui()
        self._timer.start()

    def page_pixel_size(self):
        """(width, height) in pixels of the PAGE (also while a picture layer is opened alone)."""
        base = self._stash["base"] if (self.ctx is not None and self._stash) else self.base
        return tuple(base.size)

    def add_picture(self, path=None, image=None, name=None, keep_background=False, fill_page=False):
        """A picture (signature, stamp ...) becomes a new layer: background removed, then placed on the page.
        image = a PIL picture that is already in memory (another picture of the carousel, as it looks now) instead of a
        file; keep_background = put it as it is, do not take its paper / background away."""
        self.ensure_loaded()
        if not self._loaded:
            return
        if self.ctx is not None:
            self.leave_layer(lambda: self.add_picture(path, image, name, keep_background, fill_page))
            return
        if path is None and image is None:
            path, _ = QFileDialog.getOpenFileName(self, "Add picture (signature, stamp ...)", "",
                                                  "Pictures (*.png *.jpg *.jpeg *.bmp *.webp *.tif *.tiff)")
            if not path:
                return
        bg = dict(self.BG_DEFAULT)
        if keep_background:
            bg["remove"] = False
        label = name or os.path.basename(path or "")

        def work(progress):
            im = image.copy() if image is not None else ImageOps.exif_transpose(Image.open(path))
            rgba = im.convert("RGBA")
            a = rgba.split()[3]
            sa = a if a.getextrema()[0] < 250 else None          # a PNG that is already transparent keeps its holes
            rgb = rgba.convert("RGB")
            if max(rgb.size) > 4800:                                # only a really huge picture is made smaller
                f = 4800.0 / max(rgb.size)
                size = (max(1, int(rgb.width * f)), max(1, int(rgb.height * f)))
                rgb = rgb.resize(size, Image.Resampling.LANCZOS)
                sa = sa.resize(size, Image.Resampling.LANCZOS) if sa is not None else None
            cut = core.remove_background(rgb, sa, **bg)
            box = core.content_box(cut.split()[3])
            if box is not None:                                    # trim the empty margins
                rgb = rgb.crop(box)
                sa = sa.crop(box) if sa is not None else None
                cut = cut.crop(box)
            return rgb, sa, cut

        def done(r):
            rgb, sa, cut = r
            self._layer_seq += 1
            W, H = self.base.size
            wn = 0.35
            hn = wn * (rgb.height / rgb.width) * (W / H)
            if hn > 0.6:
                wn, hn = wn * 0.6 / hn, 0.6
            x0, y0 = 0.5 - wn / 2, 0.5 - hn / 2
            if fill_page:                                           # a color that covers the whole page
                x0, y0, wn, hn = 0.0, 0.0, 1.0, 1.0
            layer = {"id": self._layer_seq, "name": label or "Picture %d" % self._layer_seq,
                     "rgb": cut.convert("RGB"), "a": cut.split()[3], "src": rgb, "sa": sa, "bg": bg,
                     "grid": [(x0, y0), (x0 + wn, y0), (x0, y0 + hn), (x0 + wn, y0 + hn)], "n": 1,
                     "opacity": 100, "visible": True}
            self._checkpoint()
            self.layers = self.layers + [layer]
            self.ops += 1
            self.sel_layer = layer["id"]
            self._touch()
            self.show_tab(self.TAB_PICTURE)
            self._refresh_layers_ui()
            self.place_layer_tool(layer["id"])
            self.message.emit("Picture added. Drag it, corner handles resize, the round handle rotates. "
                              "Click outside it when done; click it again any time to change it.")
            self.canvas.fx.done("layer", "Picture added", "drag to move, corners resize, round handle rotates")
        self._job("Adding picture", work, done)

    def _select_main(self):
        """The 'Main picture' button: leave the layer, all tools work on the page again."""
        def done():
            self.sel_layer = None
            self.sel_group = set()
            self.sel_main = False
            self._refresh_layers_ui()
            self.message.emit("Working on the main page. Every tool changes the page now.")
        if self._tool == "transform" and self._place_id is not None:
            self._end_layer_session()
        self.leave_layer(done)

    def layer_from_selection(self, cut=False, place=True, stroke=None):
        """Ctrl+J: the selected area becomes a layer of its own (Ctrl+Shift+J = cut it out of the page as well).
        A brush stroke that still waits for its nodes (Color brush / Erase brush) becomes a layer by itself.
        Nothing selected = a copy of the selected layer; no layer selected either = a copy of the whole picture.
        The new layer opens at once: every tool works on it alone."""
        if not self._loaded:
            return
        if stroke is None and self.canvas.has_node_stroke():
            taken = self.canvas.take_node_stroke()          # the stroke is NOT painted on the page, it goes into the layer
            if taken is not None:
                kind, spts = taken
                s = self.scale
                stroke = {"kind": kind, "payload": [(x / s, y / s) for x, y in spts], "size": self.sizeSlider.value(),
                          "rgb": tuple(self.fill_rgb), "opacity": self.opSlider.value() / 100.0,
                          "soft": self.softSlider.value()}
                if kind == "paint":
                    cut = False                                 # a paint stroke is not on the page yet: there is nothing to cut out
        if self._tool == "transform" and self._place_id is not None:
            self._end_layer_session()
        tf_pts = None
        if self._tool == "transform" and self._place_id is None and self.ctx is None and self.canvas.in_transform():
            tf_pts = self.canvas.transform_params()          # Ctrl+T was running: the layer gets the transformed shape,
            self._go_move()                                  # the main picture stays exactly as it was (nothing is applied to it)
        whole = False
        if self.sel is None and stroke is None:
            if self.sel_layer is not None and self._layer(self.sel_layer) is not None and not cut:
                self.duplicate_layer(self.sel_layer)
                return
            if cut:
                self._warn("Nothing is selected. Select an area first (Select menu), then press Ctrl+Shift+J to cut it to a layer.")
                return
            whole = True                                     # nothing selected, no layer chosen: the whole picture is copied to a layer
        inlayer = self.ctx is not None
        parent = self._layer(self.ctx) if inlayer else None
        if inlayer and (parent is None or parent["n"] != 1):
            self._warn("This layer is bent (Warp). Go back to the main picture, then make the layer.")
            return
        sel, base, adjs, look, ink = self.sel, self.base, copy.deepcopy(self.adjs), dict(self.look), self.keep_ink
        alpha = self.alpha
        W, H = base.size
        label = "Cutting to a layer" if cut else "Making a layer"

        def work(progress):
            if stroke is not None and stroke["kind"] == "paint":
                # the stroke alone: painted white on black, the red channel is its soft-edged shape (inside the selection only)
                mask = core.paint_brush(Image.new("RGB", base.size, (0, 0, 0)), stroke["payload"], stroke["size"],
                                        (255, 255, 255), 1.0, stroke["soft"], sel, None).getchannel("R")
            elif stroke is not None:                                   # an erase stroke: its area is what goes into the layer
                mask = core.make_mask(base.size, "brush", stroke["payload"], brush=stroke["size"])
                if sel is not None:
                    m = np.asarray(mask, dtype=np.float32) * core.resize_mask(sel, base.size)
                    mask = Image.fromarray(np.clip(m, 0, 255).astype(np.uint8))
            elif whole:
                mask = Image.new("L", base.size, 255)
            else:
                mask = self._mask_img(sel, base.size)
            bb = mask.point(lambda v: 255 if v > 8 else 0).getbbox()
            if bb is None:
                return None
            progress(0.2, "")
            a = mask.crop(bb)
            if stroke is not None and stroke["kind"] == "paint":
                rgb = Image.new("RGB", (bb[2] - bb[0], bb[3] - bb[1]), stroke["rgb"])
                a = a.point(lambda v, f=max(0.0, min(1.0, stroke["opacity"])): int(v * f + 0.5))
            else:
                shown = core.render_full(base, adjs, look, sel)        # what you SEE is what the layer gets
                rgb = shown.crop(bb)
            if alpha is not None:
                a = ImageChops.multiply(a, alpha.crop(bb))
            if a.getextrema()[1] < 8:
                return None
            newbase = None
            if cut and not inlayer:
                newbase = core.erase_region(base, mask, None, 2.0, ink)
            progress(0.8, "")
            return rgb, a, bb, mask, newbase

        def done(r):
            if r is None:
                self._warn("The selected area is empty (or fully transparent).")
                return
            rgb, a, bb, mask, newbase = r
            x0, y0, x1, y1 = bb
            if inlayer:                                   # the corners follow the parent layer on the page
                tl, tr, bl, br = parent["grid"]

                def pt(u, v):
                    top = (tl[0] + (tr[0] - tl[0]) * u, tl[1] + (tr[1] - tl[1]) * u)
                    bot = (bl[0] + (br[0] - bl[0]) * u, bl[1] + (br[1] - bl[1]) * u)
                    return (top[0] + (bot[0] - top[0]) * v, top[1] + (bot[1] - top[1]) * v)
                grid = [pt(x0 / W, y0 / H), pt(x1 / W, y0 / H), pt(x0 / W, y1 / H), pt(x1 / W, y1 / H)]
            else:
                grid = [(x0 / W, y0 / H), (x1 / W, y0 / H), (x0 / W, y1 / H), (x1 / W, y1 / H)]
            ln = 1
            if tf_pts is not None and not inlayer:           # moved / resized / rotated with Ctrl+T before Ctrl+J
                PH, PW = self.prev.shape[:2]
                grid = [(x / PW, y / PH) for x, y in tf_pts[0]]
                ln = tf_pts[1]
            self._layer_seq += 1
            nums = [int(l["name"][6:]) for l in self.layers if l["name"].startswith("Layer ") and l["name"][6:].isdigit()]
            bg = dict(self.BG_DEFAULT, remove=False, opacity=100)
            layer = {"id": self._layer_seq, "name": "Layer %d" % (max(nums, default=0) + 1),
                     "rgb": rgb, "a": a, "src": rgb, "sa": a, "bg": bg, "grid": grid, "n": ln,
                     "opacity": 100, "visible": True}
            lid = layer["id"]
            self._checkpoint("Layer")
            i = len(self.layers)
            if inlayer:
                i = next((k for k, l in enumerate(self.layers) if l["id"] == self.ctx), len(self.layers) - 1) + 1
            self.layers = self.layers[:i] + [layer] + self.layers[i:]
            self.ops += 1
            self.sel_layer = lid

            def open_it():
                self.show_tab(self.TAB_LAYERS)
                self._refresh_layers_ui()
                if place and not inlayer:
                    if stroke is None:
                        self.sel = None                   # the part is a layer now: no selection left on the page
                        self._sel_ver += 1
                        self.canvas.set_selection(None)
                    self.place_layer_tool(lid)            # border at once: move / resize / rotate, sliders work on it
                else:
                    self.edit_layer(lid)
            if cut:
                if inlayer:
                    pa = self.alpha
                    self._edit_base("Cutting", lambda progress: self.base, checkpoint=False, after=open_it,
                                    alpha_make=lambda progress: self._alpha_minus(pa, mask))
                else:
                    self._edit_base("Cutting", lambda progress: newbase, checkpoint=False, after=open_it)
            else:
                self._touch()
                self._timer.start()
                open_it()
            self.canvas.fx.done("layer", "Layer made", "click a layer in the Layers tab to work on it alone")
        self._job(label, work, done)

    def select_layer(self, lid):
        self.sel_layer = lid
        self._refresh_layers_ui()

    def _delete_selected_layers(self):
        lid = self.sel_layer if self.sel_layer is not None else self._place_id
        if lid is None and self.sel_group:
            lid = sorted(self.sel_group)[0]
        if lid is not None:
            self.delete_layer(lid)

    def delete_layer(self, lid):
        """Removes the layer; when it is one of several selected layers, all the selected layers are removed."""
        self._inline_end()
        if self._layer(lid) is None:
            return
        if self.ctx == lid:
            self.leave_layer(lambda: self.delete_layer(lid))
            return
        gone = {lid}
        if lid in self.sel_group and len(self.sel_group) > 1:
            gone |= {g for g in self.sel_group if self._layer(g) is not None}
        if self._tool == "transform" and self._place_id is not None and self._place_id in gone:
            self._place_id = None
            self._hide_layer = None
            self._go_move()
        self._checkpoint()
        self.layers = [l for l in self.layers if l["id"] not in gone]
        if self.sel_layer in gone:
            self.sel_layer = None
        self.sel_group = set()
        self.sel_main = False
        self.ops += 1
        self._touch()
        self._timer.start()
        self._refresh_layers_ui()
        self.canvas.fx.done("delete", "Picture removed" if len(gone) == 1 else "%d pictures removed" % len(gone),
                            "Ctrl+Z brings it back")

    def move_layer_order(self, lid, d):
        i = next((k for k, l in enumerate(self.layers) if l["id"] == lid), None)
        j = None if i is None else i + d
        if i is None or not (0 <= j < len(self.layers)):
            return
        self._checkpoint()
        ls = list(self.layers)
        ls[i], ls[j] = ls[j], ls[i]
        self.layers = ls
        self._touch()
        self._timer.start()
        self._refresh_layers_ui()

    def move_layer_to(self, lid, front):
        """Bring a layer to the very top (front=True) or send it to the bottom, just above the main picture."""
        i = next((k for k, l in enumerate(self.layers) if l["id"] == lid), None)
        if i is None or (front and i == len(self.layers) - 1) or (not front and i == 0):
            return
        self._checkpoint()
        ls = list(self.layers)
        l = ls.pop(i)
        ls = ls + [l] if front else [l] + ls
        self.layers = ls
        self._touch()
        self._timer.start()
        self._refresh_layers_ui()

    def order_selected(self, d, extreme=False):
        """Keyboard: move the selected layer up (d > 0) / down (d < 0); extreme = all the way."""
        lid = self.sel_layer
        if lid is None or self._layer(lid) is None or self.ctx is not None:
            return
        if extreme:
            self.move_layer_to(lid, d > 0)
        else:
            self.move_layer_order(lid, 1 if d > 0 else -1)

    def toggle_layer(self, lid, visible):
        self._checkpoint()
        self._replace_layer(lid, visible=bool(visible))
        self._sync_live()
        self._touch()
        self._timer.start()

    def place_layer_tool(self, lid):
        """Move / resize / rotate / bend one picture on the page."""
        l = self._layer(lid)
        if l is None or not self._loaded:
            return
        if self.ctx is not None:
            self.leave_layer(lambda: self.place_layer_tool(lid))
            return
        if self._tool == "transform":
            if self._place_id is not None:
                self._commit_layer_pts()
            self._place_id = None
            self._hide_layer = None
            self._go_move()
        PH, PW = self.prev.shape[:2]
        n = l["n"]
        pts = [(x * PW, y * PH) for x, y in l["grid"]]
        qimg = self._layer_qimage(l)
        self.sel_layer = lid
        self._hide_layer = lid
        self._timer.start()
        self._set_tool("transform")
        self._place_id = lid                           # (_set_tool clears it, so it is set after)
        self.canvas.start_layer_transform(qimg, pts, n)
        self.tfBtns["warp" if n > 1 else "free"].setChecked(True)
        self._refresh_layers_ui()

    def _commit_layer_pts(self):
        """The picture was moved / resized / rotated with the mouse: it is kept at once (one undo step)."""
        lid, p = self._place_id, self.canvas.transform_params()
        if lid is None or p is None or self._layer(lid) is None:
            return
        pts, n = p
        PH, PW = self.prev.shape[:2]
        grid = [(x / PW, y / PH) for x, y in pts]
        l = self._layer(lid)
        if l["n"] == n and all(abs(a[0] - b[0]) + abs(a[1] - b[1]) < 1e-6 for a, b in zip(grid, l["grid"])):
            return
        self._checkpoint()
        self._replace_layer(lid, grid=grid, n=n)
        for gid, gp in self.canvas.group_params():
            if self._layer(gid) is not None:
                self._replace_layer(gid, grid=[(x / PW, y / PH) for x, y in gp])
        self.ops += 1
        self._touch()
        if self.sel_group:
            self._sync_live()
        l2 = self._layer(lid)
        if l2.get("text") is not None and self.ctx is None:          # a text box: the font size follows the new size
            l3 = textbox.refit(l2, self.base.size)
            if l3 is not l2:
                self.layers = [l3 if x["id"] == lid else x for x in self.layers]
                self.canvas.set_tf_image(self._layer_qimage(l3))
                textbox.remember_style(l3["text"])
                self._refresh_layers_ui()

    def _end_layer_session(self):
        self._inline_end()
        self._commit_layer_pts()
        self._place_id = None
        self._hide_layer = None
        self._go_move()
        self._sync_live()
        self._timer.start()

    def _layer_at(self, x, y, skip=None):
        """The picture layer on top at this preview position (or None)."""
        PH, PW = self.prev.shape[:2]
        for l in reversed(self.layers):
            if not l.get("visible", True) or l["id"] == skip:
                continue
            g, n = l["grid"], l["n"]
            quad = [g[0], g[n], g[-1], g[n * (n + 1)]]
            inside = False
            j = len(quad) - 1
            for i in range(len(quad)):
                xi, yi = quad[i][0] * PW, quad[i][1] * PH
                xj, yj = quad[j][0] * PW, quad[j][1] * PH
                if (yi > y) != (yj > y) and x < (xj - xi) * (y - yi) / ((yj - yi) or 1e-9) + xi:
                    inside = not inside
                j = i
            if inside:
                return l["id"]
        return None

    def _on_view_click(self, x, y):
        if self.ctx is not None or not self.layers or self._tool != "view":
            return
        lid = self._layer_at(x, y)
        if lid is not None:
            if lid not in self.sel_group:
                self._pick_group(lid)
            self.place_layer_tool(lid)
            self._show_text_tab_if_text(lid)

    def _layer_probe(self, x, y, ctrl=False):
        """Canvas asks on every press: is there a picture / text box here that should be picked up?
        Hand and Move tools: always.  Every other tool: only with Ctrl held (so selecting / erasing still works)."""
        if self.ctx is not None or not self.layers or not self._loaded or self._tool == "transform":
            return None
        if not (ctrl or self._tool in ("view", "move", "copy")):
            return None
        lid = self._layer_at(x, y)
        if lid is None:
            return None
        if self._tool in ("move", "copy") and not ctrl and self.sel is not None:      # moving selected page pixels wins there
            H, W = self.sel.shape[:2]
            PH, PW = self.prev.shape[:2]
            ix, iy = int(x * W / max(PW, 1)), int(y * H / max(PH, 1))
            if 0 <= ix < W and 0 <= iy < H and self.sel[iy, ix] > 0.5:
                return None
        return lid

    def _ctrl_toggle(self, lid):
        """Ctrl + click: add / remove a layer of the group that is edited together."""
        cur = self._place_id if self._place_id is not None else self.sel_layer
        grp = set(self.sel_group)
        if not grp and cur is not None:
            grp.add(cur)
        if lid in grp and len(grp) > 1:
            grp.discard(lid)
        else:
            grp.add(lid)
        self.sel_group = grp if len(grp) > 1 else set()
        if self.ctx is None and cur is None:
            self.place_layer_tool(lid)
        self._refresh_layers_ui()
        n = len(self.sel_group)
        self.message.emit("%d layers selected: Adjust / Color changes go to all of them." % n if n > 1
                          else "One layer selected.")

    def _on_layer_pressed(self, lid, x, y, alt):
        if QApplication.keyboardModifiers() & Qt.KeyboardModifier.ControlModifier:
            self._ctrl_toggle(lid)
            return
        if not (lid in self.sel_group and len(self.sel_group) > 1):
            self.sel_group = set()
            self.sel_main = False
            self._pick_group(lid)
        self.place_layer_tool(lid)
        self._show_text_tab_if_text(lid)
        self.canvas.begin_layer_drag(x, y, alt)                 # drag starts right away: click = select, drag = move, Alt + drag = copy

    # ------------------------------------------------------------ right click menus
    def _has_selection(self):
        try:
            return self.sel is not None and bool(np.max(self.sel) > 0.5)
        except Exception:
            return False

    def _clipboard_has_picture(self):
        try:
            md = QApplication.clipboard().mimeData()
            return md is not None and (md.hasUrls() or md.hasImage() or md.hasFormat("application/pdf"))
        except Exception:
            return False

    def copy_layer_image(self, lid):
        """The picture of one layer (with its transparent parts) goes to the clipboard."""
        l = self._layer(lid)
        if l is None:
            return
        try:
            rgba = core.layer_rgba(l, pend=True)
            arr = np.ascontiguousarray(np.asarray(rgba))
            qimg = QImage(arr.data, arr.shape[1], arr.shape[0], arr.shape[1] * 4, QImage.Format.Format_RGBA8888).copy()
            QApplication.clipboard().setImage(qimg)
            self.message.emit("Layer copied. Paste it in another program, or use Duplicate to make a copy here.")
        except Exception:
            _log("copy layer")

    def _flip_layer(self, lid, horizontal):
        self.place_layer_tool(lid)
        if self._tool == "transform" and self._place_id == lid:
            self.canvas.tf_flip(horizontal)
            self._commit_layer_pts()

    def _turn_layer(self, lid, deg_ccw):
        self.place_layer_tool(lid)
        self.rotate_key(deg_ccw)

    def _layer_menu(self, lid, gpos):
        l = self._layer(lid)
        if l is None:
            return
        is_text = l.get("text") is not None
        idx = next((k for k, x in enumerate(self.layers) if x["id"] == lid), 0)
        top, bottom = idx >= len(self.layers) - 1, idx <= 0
        m = QMenu(self)
        # opacity of this layer (or of all Ctrl-selected layers when this one is one of them): a slider inside the menu
        ids = {lid} | (set(self.sel_group) if (lid in self.sel_group and len(self.sel_group) > 1) else set())
        op_w = QWidget()
        op_l = QHBoxLayout(op_w)
        op_l.setContentsMargins(14, 4, 14, 4)
        op_l.setSpacing(8)
        op_name = QLabel("Opacity")
        op_sl = QSlider(Qt.Orientation.Horizontal)
        op_sl.setRange(0, 100)
        op_sl.setFixedWidth(130)
        op_sl.setValue(int(l.get("opacity", 100)))
        op_val = QLabel("%d%%" % op_sl.value())
        op_val.setMinimumWidth(36)
        op_sl.setToolTip("How strongly this layer shows on the page: 100% = solid, 0% = invisible.")
        valuedit.attach(op_val, op_sl)

        def op_moved(v):
            op_val.setText("%d%%" % v)
            self._apply_layer_opacity(ids, v)
        op_sl.valueChanged.connect(op_moved)
        for w_ in (op_name, op_sl, op_val):
            op_l.addWidget(w_)
        op_act = QWidgetAction(m)
        op_act.setDefaultWidget(op_w)
        items = [
            ("Move / resize / rotate", lambda: self.place_layer_tool(lid), True),
            ("Edit the text" if is_text else "Edit this picture alone\tdouble click", lambda: self.edit_layer(lid), True),
            None,
            ("Duplicate", lambda: self.duplicate_layer(lid), True),
            ("Copy picture", lambda: self.copy_layer_image(lid), not is_text),
            None,
            ("Group layers\tCtrl+G", self.group_layers, len(self.sel_group) > 1),
            ("Ungroup\tCtrl+Shift+G", self.ungroup_layers, bool(l.get("group"))),
            None,
            ("Bring to front\tCtrl+Alt+Shift+Up", lambda: self.move_layer_to(lid, True), not top),
            ("Bring forward", lambda: self.move_layer_order(lid, 1), not top),
            ("Send backward", lambda: self.move_layer_order(lid, -1), not bottom),
            ("Send to back\tCtrl+Alt+Shift+Down", lambda: self.move_layer_to(lid, False), not bottom),
            None,
            ("Turn right\tR", lambda: self._turn_layer(lid, -90.0), True),
            ("Turn left\tShift+R", lambda: self._turn_layer(lid, 90.0), True),
            ("Flip left-right", lambda: self._flip_layer(lid, True), True),
            ("Flip top-bottom", lambda: self._flip_layer(lid, False), True),
            None,
            ("Hide" if l.get("visible", True) else "Show", lambda: (self.toggle_layer(lid, not l.get("visible", True)), self._refresh_layers_ui()), True),
            ("Delete\tDel", lambda: self.delete_layer(lid), True),
        ]
        items.insert(9, "opacity")                    # its own block, after Duplicate / Copy picture
        acts = {}
        for it in items:
            if it is None:
                m.addSeparator()
                continue
            if it == "opacity":
                m.addAction(op_act)
                m.addSeparator()
                continue
            a = m.addAction(it[0])
            a.setEnabled(bool(it[2]))
            acts[a] = it[1]
        a = m.exec(gpos)
        fn = acts.get(a)
        if fn is not None:
            QTimer.singleShot(0, fn)                  # after the menu has closed

    def _page_menu(self, gpos):
        m = QMenu(self)
        acts = {}

        def add(text, fn, on=True):
            a = m.addAction(text)
            a.setEnabled(bool(on))
            acts[a] = fn
        if self._tool in CROP_KEYS or (self._tool == "transform" and self._place_id is None):
            add("Apply\tEnter", lambda: self.canvas.applyRequested.emit())
            add("Cancel\tEsc", lambda: self.canvas.cancelRequested.emit())
            m.addSeparator()
        add("Undo\tCtrl+Z", self.undo_step, self.btnUndo.isEnabled())
        add("Redo\tCtrl+Y", self.redo_step, self.btnRedo.isEnabled())
        m.addSeparator()
        if self._has_selection():
            add("Copy the selection to a new layer\tCtrl+J", lambda: self.layer_from_selection(False))
            add("Cut the selection to a new layer\tCtrl+Shift+J", lambda: self.layer_from_selection(True))
            add("Delete what is selected\tDel", self.delete_selection)
            m.addSeparator()
            add("Inverse selection\tCtrl+Shift+I", self.invert_selection)
            add("Deselect\tCtrl+D", self.deselect)
        else:
            add("Select all\tCtrl+A", self.select_all)
        m.addSeparator()
        add("Copy picture\tCtrl+C", self.copy_image, self._loaded)
        add("Paste\tCtrl+V", lambda: self.pasteRequested.emit(), self._clipboard_has_picture())
        add("Transform\tCtrl+T", self.start_transform, self._loaded)
        m.addSeparator()
        add("Turn right\tR", lambda: self.rotate(-90.0), self._loaded)
        add("Turn left\tShift+R", lambda: self.rotate(90.0), self._loaded)
        m.addSeparator()
        add("Save\tCtrl+S", lambda: self.saveRequested.emit(self), self._loaded)
        add("Print\tCtrl+P", lambda: self.printRequested.emit(self), self._loaded)
        a = m.exec(gpos)
        fn = acts.get(a)
        if fn is not None:
            QTimer.singleShot(0, fn)

    def _on_canvas_context(self, x, y, gpos):
        """Right click on the picture: a menu for the layer under the pointer, else for the page."""
        if not self._loaded:
            return
        lid = None
        if self.ctx is None and self.layers:
            lid = self._layer_at(x, y)
        if lid is not None:
            self.sel_layer = lid                       # the layer under the pointer is the one the menu works on
            self._refresh_layers_ui()
            self._layer_menu(lid, gpos)
        else:
            self._page_menu(gpos)

    def _layer_list_menu(self, pos):
        it = self.layerList.itemAt(pos)
        if it is None:
            return
        lid = it.data(Qt.ItemDataRole.UserRole)
        if lid == MAIN_ROW:
            return
        self.sel_layer = lid
        self._layer_menu(lid, self.layerList.viewport().mapToGlobal(pos))

    def _on_layer_outside(self, x, y):
        lid = self._layer_at(x, y, skip=self._place_id)
        if lid is not None and QApplication.keyboardModifiers() & Qt.KeyboardModifier.ControlModifier:
            self._ctrl_toggle(lid)                     # Ctrl + click: one more layer in the group
            return
        if lid is None and QApplication.keyboardModifiers() & Qt.KeyboardModifier.ControlModifier:
            self.sel_main = not self.sel_main          # Ctrl + click on the empty page: the page is edited too
            self.message.emit("The page is edited together with the selected layers." if self.sel_main
                              else "Only the selected layers are edited.")
            return
        if lid is not None and lid not in self.sel_group:
            self._pick_group(lid)
        if lid is not None and lid in self.sel_group and len(self.sel_group) > 1:
            self.place_layer_tool(lid)                 # one of the selected pictures: they all stay selected, drag moves all
            self.canvas.begin_layer_drag(x, y, False)
            return
        if lid is not None:
            self.sel_group = set()
            self.sel_main = False
            self.place_layer_tool(lid)                 # another picture: select that one
            self._show_text_tab_if_text(lid)
        else:
            self.sel_group = set()
            self.sel_main = False
            self._end_layer_session()                  # empty place: the picture is deselected
            self._refresh_layers_ui()

    @staticmethod
    def _attach_shadow(qi, l, rgba):
        """The layer's drop shadow goes with its picture (qi._shadow): the canvas draws it behind the layer, on the page
        and while the layer is being moved / resized / turned."""
        sh = l.get("shadow")
        if not sh:
            return
        try:
            small = rgba
            f = min(1.0, 900.0 / max(rgba.size))
            if f < 1.0:                                   # the blur is made on a smaller copy (same relative look)
                small = rgba.resize((max(1, int(rgba.width * f)), max(1, int(rgba.height * f))), Image.Resampling.BILINEAR)
            glow, pad = core.shadow_glow(small, sh)
            arr = np.ascontiguousarray(np.asarray(glow))
            gq = QImage(arr.data, arr.shape[1], arr.shape[0], arr.shape[1] * 4, QImage.Format.Format_RGBA8888).copy()
            qi._shadow = {"img": gq, "pad": pad, "dist": sh[3] * core.SH_DIST_K, "ang": sh[4]}
        except Exception:
            _log("layer shadow")

    def _layer_qimage(self, l):
        rgba = core.layer_rgba(l, pend=False)
        f = min(1.0, 900.0 / max(rgba.size))
        if f < 1.0:
            rgba = rgba.resize((max(1, int(rgba.width * f)), max(1, int(rgba.height * f))), Image.Resampling.LANCZOS)
        arr = np.ascontiguousarray(np.asarray(rgba))
        qi = QImage(arr.data, arr.shape[1], arr.shape[0], arr.shape[1] * 4, QImage.Format.Format_RGBA8888).copy()
        self._attach_shadow(qi, l, rgba)
        return qi

    def rotate_key(self, deg_ccw):
        """R: the selected picture turns 90° (right), with nothing selected the whole page does."""
        if self._tool == "transform" and self._place_id is not None:
            self.canvas.tf_rotate(-deg_ccw)
            self._commit_layer_pts()
        else:
            self.rotate(deg_ccw)

    def edit_layer(self, lid, then=None):
        """Work on ONE picture alone: Adjust / Shadow / Text / Select / Erase / Crop then change only this picture."""
        l = self._layer(lid)
        if l is None or not self._loaded:
            return
        if l.get("text") is not None:                  # a text box is changed in the Aa tab, not pixel by pixel
            self.place_layer_tool(lid)
            self.show_tab(self.TAB_TEXTBOX)
            self._inline_start(lid)
            return
        if self.ctx == lid:
            if then:
                then()
            return
        if self.ctx is not None:
            self.leave_layer(lambda: self.edit_layer(lid, then))
            return
        if self._tool in CROP_KEYS or self._tool == "transform":
            self._place_id = None
            self._hide_layer = None
            self._go_move()
        self._clear_clone()
        self._checkpoint()
        self._stash = {"base": self.base, "adjs": self.adjs, "look": dict(self.look), "sel": self.sel,
                       "shadow_src": self.shadow_src, "shadow": self._shadow_done, "palpha": self.palpha}
        self.ctx, self.alpha, self.sel_layer = lid, l["a"], lid
        self.palpha = None                                  # the page's own transparency waits in the stash
        self.base, self.adjs, self.look, self.sel = l["rgb"], [], core.new_look(), None
        self.shadow_src, self._shadow_done = None, False
        self._view_gen += 1
        self._timer.stop()
        self.colors.rebuild(self.adjs)
        self._sync_sliders()
        self._sel_ver += 1
        deco = self._deco()
        base = self.base

        def work(progress):
            return self._build_view(base, [], core.new_look(), None, deco)

        def done(v):
            self._adopt_view(v, True)
            self._touch()
            self._refresh_layers_ui()
            if then:
                then()
            else:
                self._notify("layer", "Editing this picture alone", "all tools work on it only; click 'Back to the page' when done")
        self._job("Opening picture", work, done)

    def _regrid(self, l, old_size):
        """A layer whose pixel size changed (crop, auto crop, straighten, rotate) keeps its real scale and its centre on the
        page; without this the new picture would be stretched into the old frame."""
        try:
            new_size = l["rgb"].size
            if l.get("n", 1) != 1 or tuple(new_size) == tuple(old_size) or not self.base_size_ok():
                return l
            (tl, tr, bl, br) = l["grid"][:4]
            PW, PH = self._page_size()
            fx, fy = new_size[0] / float(old_size[0]), new_size[1] / float(old_size[1])
            ux, uy = (tr[0] - tl[0]) * PW, (tr[1] - tl[1]) * PH        # frame axes in page pixels
            vx, vy = (bl[0] - tl[0]) * PW, (bl[1] - tl[1]) * PH
            cx, cy = tl[0] * PW + ux / 2 + vx / 2, tl[1] * PH + uy / 2 + vy / 2
            ux, uy, vx, vy = ux * fx, uy * fx, vx * fy, vy * fy
            p0 = (cx - ux / 2 - vx / 2, cy - uy / 2 - vy / 2)
            g = [p0, (p0[0] + ux, p0[1] + uy), (p0[0] + vx, p0[1] + vy), (p0[0] + ux + vx, p0[1] + uy + vy)]
            return dict(l, grid=[(x / PW, y / PH) for x, y in g])
        except Exception:
            _log("regrid layer")
            return l

    def base_size_ok(self):
        return self._stash is not None and self._stash.get("base") is not None

    def _page_size(self):
        return self._stash["base"].size

    def leave_layer(self, then=None):
        if self.ctx is None:
            if then:
                then()
            return
        lid, st = self.ctx, self._stash
        adjs, look, sel, base, alpha = copy.deepcopy(self.adjs), dict(self.look), self.sel, self.base, self.alpha
        layers0 = list(self.layers)
        self._checkpoint()
        pending = core.active_adjs(adjs) or core.look_edited(look)
        grp = self._group_ids()

        def work(progress):
            rgb = core.render_full(base, adjs, look, sel) if pending else base
            layers = []
            for l in layers0:
                if l["id"] == lid:
                    layers.append(self._regrid(dict(l, rgb=rgb, a=alpha, pend=None, ed=None, ed_src=None), l["rgb"].size))
                elif pending and l["id"] in grp and l.get("text") is None:
                    layers.append(dict(l, rgb=core.render_full(l["rgb"], copy.deepcopy(adjs), look, sel), pend=None, ed=None, ed_src=None))
                else:
                    layers.append(l)
            v = self._build_view(st["base"], st["adjs"], core.new_look(**st["look"]), st["sel"],
                                 self._deco_from(None, None, layers, None), st.get("palpha"))
            return layers, v

        def done(r):
            layers, v = r
            self.layers = layers
            self.base, self.adjs, self.look, self.sel = st["base"], copy.deepcopy(st["adjs"]), core.new_look(**st["look"]), st["sel"]
            self.shadow_src, self._shadow_done = st["shadow_src"], st["shadow"]
            self.ctx = self.alpha = self._stash = None
            self.palpha = st.get("palpha")
            self.sel_group = set()
            self._go_move()
            self._clear_clone()
            self.colors.rebuild(self.adjs)
            self._sync_sliders()
            self._sel_ver += 1
            self._adopt_view(v, True)
            self._touch()
            self._refresh_layers_ui()
            if then:
                then()
        self._job("Back to the page", work, done)

    # --- background of the selected picture
    def _bg_changed(self, key=None):
        lid = self.sel_layer
        l = None if lid is None else self._layer(lid)
        if l is None or self.ctx is not None or l.get("text") is not None:
            return
        self._begin_change()
        if key == "opacity":                       # no new cut needed
            self._replace_layer(lid, opacity=int(self.bgRows["opacity"].sl.value()))
            self._timer.start()
            self._touch()
            if self._place_id == lid:
                self.canvas.set_tf_image(self._layer_qimage(self._layer(lid)))
            return
        self._bg_timer.start()

    def _bg_params(self):
        tint = ("orig", "black", "blue")[max(0, self.tintGroup.checkedId())]
        return {"strength": int(self.bgRows["strength"].sl.value()), "soft": int(self.bgRows["soft"].sl.value()),
                "fine": int(self.bgRows["fine"].sl.value()), "specks": int(self.bgRows["specks"].sl.value()),
                "uneven": self.chkUneven.isChecked(), "tint": tint, "opacity": 100, "remove": self.chkBg.isChecked()}

    def _bg_apply(self):
        lid = self.sel_layer
        l = None if lid is None else self._layer(lid)
        if l is None or self.ctx is not None or l.get("text") is not None:
            return
        if self._bg_busy:
            self._bg_again = True
            return
        self._bg_busy = True
        bg = self._bg_params()
        src, sa = l["src"], l["sa"]

        def work(progress):
            return core.remove_background(src, sa, **bg)

        def done(cut):
            self._bg_busy = False
            if self._layer(lid) is not None and self.ctx is None:
                self._replace_layer(lid, rgb=cut.convert("RGB"), a=cut.split()[3], bg=bg, ed=None, ed_src=None)
                self._touch()
                self._timer.start()
                if self._place_id == lid:
                    self.canvas.set_tf_image(self._layer_qimage(self._layer(lid)))
            if self._bg_again:
                self._bg_again = False
                self._bg_timer.start()

        def fail(msg):
            self._bg_busy = False
            self.message.emit("Background problem: " + msg.splitlines()[0])
        run_background(work, done, fail)

    # ---- the Border tab
    def _border_targets(self):
        """The layers the Border tab works on: the selected one, or all Ctrl-selected ones (text boxes too)."""
        ids = set(self.sel_group)
        if self.sel_layer is not None:
            ids.add(self.sel_layer)
        if self._place_id is not None:
            ids.add(self._place_id)
        return [l["id"] for l in self.layers if l["id"] in ids]

    def _border_state(self):
        return idscan.make_border(self.chkBorderOn.isChecked(), self._border_hex, self.borderRow.value())

    def _paint_border_swatch(self):
        self.btnBorderColor.setStyleSheet("background: %s; border-radius: 7px; border: 1px solid #4a5268;" % self._border_hex)
        self.edBorderHex.setText(self._border_hex)

    def _border_enable_ui(self):
        on = self.chkBorderOn.isChecked()
        for w in (self.btnBorderColor, self.edBorderHex, self.borderRow):
            w.setEnabled(on)

    def _pick_border_color(self):
        c = QColorDialog.getColor(QColor(self._border_hex), self, "Border colour")
        if c.isValid():
            self._border_hex = c.name()
            self._paint_border_swatch()
            self.chkBorderOn.blockSignals(True)
            self.chkBorderOn.setChecked(True)          # choosing a colour means: I want the border
            self.chkBorderOn.blockSignals(False)
            self._border_changed("color")

    def _border_hex_edited(self):
        t = self.edBorderHex.text().strip()
        if not t.startswith("#"):
            t = "#" + t
        if len(t) == 7 and all(ch in "0123456789abcdefABCDEF" for ch in t[1:]):
            self._border_hex = t.lower()
            self._paint_border_swatch()
            self._border_changed("color")
        else:
            self.edBorderHex.setText(self._border_hex)

    def _border_changed(self, what):
        """what = "on" | "color" | "width".  With a layer selected its border changes (one Undo step; a drag of the
        thickness slider is one step); with no layer selected these are the settings of the NEXT ID card scan."""
        if self._border_sync:
            return
        self._border_enable_ui()
        ids = self._border_ids()
        b = self._border_state()
        if not self._border_targets():                     # nothing selected: also the settings of the next scan (shared with the Scan window)
            try:
                p = _prefs()
                p.setValue("scan/border_on", self.chkBorderOn.isChecked())
                p.setValue("scan/border_color", self._border_hex)
                p.setValue("scan/border_w", int(self.borderRow.value()))
            except Exception:
                pass
        if not ids or not self._loaded:
            return
        if what == "width":
            self._begin_change()
        else:
            self._checkpoint("Border")
        self._set_border(ids, b)

    def _set_border(self, ids, b):
        ids = set(ids)
        self.layers = [dict(l, border=b) if l["id"] in ids else l for l in self.layers]
        self.ops += 1
        self._touch()
        self._sync_live()
        self._timer.start()
        pid = self._place_id
        if self._tool == "transform" and pid in ids and self._layer(pid) is not None:
            self.canvas.set_tf_image(self._layer_qimage(self._layer(pid)))
        self._border_icon_timer.start()                    # the small pictures in the Layers tab follow a moment later

    def _border_all(self):
        if not self.layers or not self._loaded:
            return
        self._checkpoint("Border")
        self._set_border([l["id"] for l in self.layers], self._border_state())
        self._notify("border", "Border on every layer" if self.chkBorderOn.isChecked() else "Border removed from every layer", "")

    # ---- drop shadow of layers (Style tab)
    def _shadow_state(self):
        return core.make_shadow(self.chkShadowOn.isChecked(), self._sh_hex, self.shOpRow.value(), self.shBlurRow.value(),
                                self.shDistRow.value(), self.shAngRow.value())

    def _paint_shadow_swatch(self):
        self.btnShColor.setStyleSheet("background: %s; border-radius: 7px; border: 1px solid #4a5268;" % self._sh_hex)
        self.edShHex.setText(self._sh_hex)

    def _shadow_enable_ui(self):
        on = self.chkShadowOn.isChecked()
        for w in (self.btnShColor, self.edShHex, self.shOpRow, self.shBlurRow, self.shDistRow, self.shAngRow):
            w.setEnabled(on)

    def _pick_shadow_color(self):
        c = QColorDialog.getColor(QColor(self._sh_hex), self, "Shadow colour")
        if c.isValid():
            self._sh_hex = c.name()
            self._paint_shadow_swatch()
            self.chkShadowOn.blockSignals(True)
            self.chkShadowOn.setChecked(True)
            self.chkShadowOn.blockSignals(False)
            self._shadow_changed("color")

    def _shadow_hex_edited(self):
        t = self.edShHex.text().strip()
        if not t.startswith("#"):
            t = "#" + t
        if len(t) == 7 and all(ch in "0123456789abcdefABCDEF" for ch in t[1:]):
            self._sh_hex = t.lower()
            self._paint_shadow_swatch()
            self._shadow_changed("color")
        else:
            self.edShHex.setText(self._sh_hex)

    def _shadow_changed(self, what):
        """what = "on" | "color" | "val".  The shadow of the selected layer(s) changes (one Undo step; a slider drag is one step)."""
        if self._shadow_sync:
            return
        self._shadow_enable_ui()
        ids = self._border_targets()
        if not ids or not self._loaded:
            return
        if what == "val":
            self._begin_change()
        else:
            self._checkpoint("Shadow")
        self._set_shadow(ids, self._shadow_state())

    def _set_shadow(self, ids, sh):
        ids = set(ids)
        self.layers = [dict(l, shadow=sh) if l["id"] in ids else l for l in self.layers]
        self.ops += 1
        self._touch()
        self._sync_live()
        self._timer.start()
        pid = self._place_id
        if self._tool == "transform" and pid in ids and self._layer(pid) is not None:
            self.canvas.set_tf_image(self._layer_qimage(self._layer(pid)))

    def _shadow_all(self):
        if not self.layers or not self._loaded:
            return
        self._checkpoint("Shadow")
        self._set_shadow([l["id"] for l in self.layers], self._shadow_state())
        self._notify("shadow", "Shadow on every layer" if self.chkShadowOn.isChecked() else "Shadow removed from every layer", "")

    def _sync_shadow_ui(self):
        """The Drop shadow controls show the shadow of the selected layer (the first one)."""
        ids = self._border_targets()
        self._shadow_sync = True
        try:
            ls = [self._layer(i) for i in ids]
            sh = ls[0].get("shadow") if ls else None
            if sh:
                (r, g, bl), op, blur, dist, ang = sh
                self._sh_hex = "#%02x%02x%02x" % (r, g, bl)
                self.shOpRow.set_value(int(round(op * 100)))
                self.shBlurRow.set_value(int(round(blur * 100)))
                self.shDistRow.set_value(int(round(dist * 100)))
                self.shAngRow.set_value(int(round(ang)) % 361)
            self.chkShadowOn.setChecked(bool(sh))
            if ls:
                names = ", ".join(l["name"] for l in ls[:3]) + (" +%d more" % (len(ls) - 3) if len(ls) > 3 else "")
                self.lblShadowFor.setText("Shadow of:  %s%s" % (names, "  (shows the first one)" if len(ls) > 1 else ""))
            else:
                self.lblShadowFor.setText("No layer is selected: click a picture or text box (Layers tab or on the page) to give it a shadow.")
            self._paint_shadow_swatch()
        finally:
            self._shadow_sync = False
        self._shadow_enable_ui()
        self.chkShadowOn.setEnabled(bool(ids))
        self.btnShadowAll.setEnabled(bool(self.layers))

    # ---- corner roundness of ID card layers (Style tab)
    @staticmethod
    def _round_pref():
        """(on, percent) the next ID card scan will use (shared with the Scan window)."""
        try:
            p = _prefs()
            return (bool(p.value("scan/round_on", True, type=bool)),
                    max(5, min(idscan.ROUND_MAX, int(p.value("scan/round_pct", idscan.ROUND_PCT) or idscan.ROUND_PCT))))
        except Exception:
            return True, idscan.ROUND_PCT

    @staticmethod
    def _is_idcard(l):
        """A Front / Back layer made by the ID card scan."""
        return bool(l) and l.get("text") is None and (bool(l.get("idcard")) or l.get("name") in ("Front", "Back"))

    def _card_ids(self):
        return [l["id"] for l in self.layers if self._is_idcard(l)]

    def _border_ids(self):
        """What the Border tab changes: the selected layer(s); with nothing selected the ID card layers (Front + Back) of this page."""
        return self._border_targets() or self._card_ids()

    def _round_targets(self):
        sel = self._border_targets()
        if sel:
            return list(sel)                                # ANY selected layer (picture, QR, text box, ID card ...)
        return self._card_ids()

    def _round_enable_ui(self):
        self.roundRow.setEnabled(self.chkRoundOn.isChecked())
        if hasattr(self, "cornerSample"):
            self.cornerSample.set_pct(int(self.roundRow.value()) if self.chkRoundOn.isChecked() else 0)

    def _round_changed(self, what):
        """what = "on" | "pct".  With ID card layer(s) selected their corners change (one Undo step; a drag of the
        slider is one step); with none selected these are the settings of the NEXT ID card scan."""
        if self._round_sync:
            return
        self._round_enable_ui()
        on, pct = self.chkRoundOn.isChecked(), int(self.roundRow.value())
        ids = self._round_targets()
        if not self._border_targets():                     # nothing selected: also the settings of the next scan (shared with the Scan window)
            try:
                p = _prefs()
                p.setValue("scan/round_on", on)
                p.setValue("scan/round_pct", pct)
            except Exception:
                pass
        if not ids or not self._loaded:
            return
        if what == "pct":
            self._begin_change()
        else:
            self._checkpoint("Corners")
        self._set_round(ids, on, pct)

    def _set_round(self, ids, on, pct):
        """The corners of these layers are cut again from their full rectangular picture (nothing is lost when going back)."""
        ids = set(ids)
        new = []
        for l in self.layers:
            if l["id"] in ids:
                if self._is_idcard(l):                      # ID card: the corners are cut into its own alpha (real card shape)
                    a = idscan.round_alpha(l["rgb"].size, pct if on else 0)
                    l = dict(l, a=a, round_on=bool(on), round_pct=int(pct), idcard=True)
                else:                                       # any other layer: a look that is drawn on top, nothing is lost
                    l = dict(l, rnd=int(pct) if on else 0, round_on=bool(on), round_pct=int(pct))
            new.append(l)
        self.layers = new
        self.ops += 1
        self._touch()
        self._sync_live()
        self._timer.start()
        pid = self._place_id
        if self._tool == "transform" and pid in ids and self._layer(pid) is not None:
            self.canvas.set_tf_image(self._layer_qimage(self._layer(pid)))
        self._border_icon_timer.start()

    def _sync_round_ui(self):
        if not hasattr(self, "roundRow"):
            return
        ids = self._round_targets()
        self._round_sync = True
        try:
            if ids:
                l = self._layer(ids[0])
                idc = self._is_idcard(l)
                self.chkRoundOn.setChecked(bool(l.get("round_on", True)) if idc else bool(l.get("rnd", 0)))
                self.roundRow.set_value(max(5, min(idscan.ROUND_MAX, int(l.get("round_pct", idscan.ROUND_PCT if idc else 60)))))
                names = ", ".join(self._layer(i)["name"] for i in ids[:3]) + (" +%d more" % (len(ids) - 3) if len(ids) > 3 else "")
                if self._border_targets():
                    self.lblRoundFor.setText("Corners of:  %s%s" % (names, "  (shows the first one)" if len(ids) > 1 else ""))
                else:
                    self.lblRoundFor.setText("No layer is selected: the corners change on the ID card of this page (%s) "
                                             "and are used for the next ID card scan, too." % names)
            else:
                on, pct = self._round_pref()
                self.chkRoundOn.setChecked(on)
                self.roundRow.set_value(pct)
                self.lblRoundFor.setText("No layer is selected and this page has no ID card: select a layer to round its corners. "
                                         "These are the corners the next ID card scan will use.")
        finally:
            self._round_sync = False
        self._round_enable_ui()

    def _layer_opacity_changed(self, v):
        if self._opacity_sync or not self._loaded:
            return
        self._apply_layer_opacity(set(self._border_targets()), v)

    def _apply_layer_opacity(self, ids, v):
        """Opacity of the given layers (the Layers tab slider and the right-click menu use this)."""
        if not ids:
            return
        self._begin_change()                               # a drag of the slider is one Undo step
        self.layers = [dict(l, opacity=int(v)) if l["id"] in ids else l for l in self.layers]
        self.ops += 1
        self._touch()
        self._sync_live()
        self._timer.start()
        pid = self._place_id
        if self._tool == "transform" and pid in ids and self._layer(pid) is not None:
            self.canvas.set_tf_image(self._layer_qimage(self._layer(pid)))
        self._border_icon_timer.start()
        self._sync_layer_opacity_ui()

    def _sync_layer_opacity_ui(self):
        if not hasattr(self, "layerOpacity"):
            return
        ids = self._border_targets()
        self._opacity_sync = True
        try:
            if ids:
                self.layerOpacity.set_value(int(self._layer(ids[0]).get("opacity", 100)))
            self.layerOpacity.setEnabled(bool(ids) and self.ctx is None)
        finally:
            self._opacity_sync = False

    def _sync_border_ui(self):
        """The Border tab shows the border of the selected layer(s) - or, with nothing selected, the settings that the
        next ID card scan will use."""
        if not hasattr(self, "borderRow"):
            return
        explicit = bool(self._border_targets())
        ids = self._border_ids()
        self._border_sync = True
        try:
            if ids:
                ls = [self._layer(i) for i in ids]
                b = ls[0].get("border")
                if b:
                    (r, g, bl), frac = b
                    self._border_hex = "#%02x%02x%02x" % (r, g, bl)
                    self.borderRow.set_value(max(1, min(40, int(round(frac * 1000)))))
                self.chkBorderOn.setChecked(bool(b))
                names = ", ".join(l["name"] for l in ls[:3]) + (" +%d more" % (len(ls) - 3) if len(ls) > 3 else "")
                if explicit:
                    self.lblBorderFor.setText("Border of:  %s%s" % (names, "  (shows the first one)" if len(ls) > 1 else ""))
                else:
                    self.lblBorderFor.setText("No layer is selected: the border changes on the ID card of this page (%s) "
                                              "and is used for the next ID card scan, too." % names)
            else:
                p = _prefs()
                self.chkBorderOn.setChecked(p.value("scan/border_on", True, type=bool))
                self._border_hex = str(p.value("scan/border_color", idscan.BORDER_COLOR, type=str) or idscan.BORDER_COLOR)
                try:
                    self.borderRow.set_value(max(1, min(40, int(p.value("scan/border_w", idscan.BORDER_W) or idscan.BORDER_W))))
                except Exception:
                    self.borderRow.set_value(idscan.BORDER_W)
                self.lblBorderFor.setText("No layer is selected: this is the border the next ID card scan will use. "
                                          "Click a layer (Layers tab or on the page) to change its own border.")
            self._paint_border_swatch()
        finally:
            self._border_sync = False
        self._border_enable_ui()
        self.btnBorderAll.setEnabled(bool(self.layers))
        self._sync_shadow_ui()
        self._sync_round_ui()
        self._sync_layer_opacity_ui()

    _skip_click = False
    _icon_cache = None

    def _layer_icon(self, l):
        """A small picture of the layer for the list (kept until the layer changes)."""
        if self._icon_cache is None:
            self._icon_cache = {}
        key = (l["id"], id(l["rgb"]), id(l["a"]), l.get("opacity", 100), l.get("border"), l.get("rnd", 0))
        hit = self._icon_cache.get(key)
        if hit is not None:
            return hit[2]
        rgba = core.layer_rgba(l, pend=False)
        rgba.thumbnail((80, 80))
        bg = Image.new("RGBA", rgba.size, (205, 209, 219, 255))
        bg.alpha_composite(rgba.convert("RGBA"))
        arr = np.ascontiguousarray(np.asarray(bg))
        qi = QImage(arr.data, arr.shape[1], arr.shape[0], arr.shape[1] * 4, QImage.Format.Format_RGBA8888).copy()
        icon = QIcon(QPixmap.fromImage(qi))
        self._icon_cache[key] = (l["rgb"], l["a"], icon)
        return icon

    _page_icon_key = None
    _page_icon_val = None

    def _page_row_icon(self):
        """Small picture of the page for the 'Main page' row (while a layer is open the last page picture is kept)."""
        try:
            if self.ctx is None and self.prev is not None and self._page_icon_key != id(self.prev):
                im = Image.fromarray(np.ascontiguousarray(self.prev)).convert("RGB")
                im.thumbnail((80, 80))
                arr = np.ascontiguousarray(np.asarray(im.convert("RGBA")))
                qi = QImage(arr.data, arr.shape[1], arr.shape[0], arr.shape[1] * 4, QImage.Format.Format_RGBA8888).copy()
                self._page_icon_val = QIcon(QPixmap.fromImage(qi))
                self._page_icon_key = id(self.prev)
        except Exception:
            _log("page row icon")
        return self._page_icon_val if self._page_icon_val is not None else QIcon()

    def _fill_layer_list(self):
        lw = self.layerList
        lw.blockSignals(True)
        lw.clear()
        keep = {}
        flags = Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable | Qt.ItemFlag.ItemIsDragEnabled
        for l in reversed(self.layers):                          # top layer first
            icon = self._layer_icon(l)
            keep[(l["id"], id(l["rgb"]), id(l["a"]), l.get("opacity", 100), l.get("border"), l.get("rnd", 0))] = self._icon_cache[
                (l["id"], id(l["rgb"]), id(l["a"]), l.get("opacity", 100), l.get("border"), l.get("rnd", 0))]
            it = QListWidgetItem(icon, ("\u26d3 " if l.get("group") else "") + l["name"])
            it.setData(Qt.ItemDataRole.UserRole, l["id"])
            it.setFlags(flags)
            it.setData(EYE_ROLE, bool(l.get("visible", True)))
            it.setToolTip(l["name"] + "\nClick = select and work on this layer.  Eye = show / hide "
                          "(Alt + eye = only this one).  Drag = change the order.  Double click = edit.")
            lw.addItem(it)
            if l["id"] == self.sel_layer:
                lw.setCurrentItem(it)
            if l["id"] in self.sel_group:
                it.setSelected(True)
        self._icon_cache = keep
        main_on = self.ctx is None and (self.sel_layer is None or self._layer(self.sel_layer) is None)
        mit = QListWidgetItem(self._page_row_icon(), "Main page" + ("   \u2714 working here" if main_on else ""))
        mit.setData(Qt.ItemDataRole.UserRole, MAIN_ROW)
        mit.setFlags(Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable)          # not draggable: always at the bottom
        mit.setToolTip("The page itself (always at the bottom).  Click = deselect every layer, all tools work on the page.")
        lw.addItem(mit)
        if self.sel_layer is None or self._layer(self.sel_layer) is None:
            lw.clearSelection()
            if main_on:
                lw.setCurrentItem(mit)
                mit.setSelected(True)
        lw.setEnabled(True)
        lw.blockSignals(False)
        l = None if self.sel_layer is None else self._layer(self.sel_layer)
        on = l is not None
        is_text = l is not None and l.get("text") is not None
        self.btnLayerEdit.setText("Aa  Edit text" if is_text else "Edit picture")
        for b_ in (self.btnLayerEdit, self.btnLayerMove, self.btnLayerCopy, self.btnLayerDel):
            b_.setEnabled(on)
        self.btnGroup.setEnabled(on and len(self.sel_group) > 1)
        self.btnUngroup.setEnabled(on and self._selection_has_group())
        main_on = self.ctx is None and not on
        self.btnMainPic.setProperty("accent", bool(main_on))
        self.btnMainPic.style().unpolish(self.btnMainPic)
        self.btnMainPic.style().polish(self.btnMainPic)
        self.btnMainPic.setText(("\u25bc  Main picture  \u2714  (working here)" if main_on
                                 else "\u25bc  Main picture  (always at the bottom) - click to work on it"))

    def _layer_list_clicked(self, it):
        if self._skip_click:                                      # it was a click on the tick box: only show / hide
            self._skip_click = False
            return
        lid = it.data(Qt.ItemDataRole.UserRole)
        if lid == MAIN_ROW:
            self._select_main()                                   # Main page row: every layer is deselected, tools work on the page
            return
        if QApplication.keyboardModifiers() & Qt.KeyboardModifier.ControlModifier:
            ids = {x.data(Qt.ItemDataRole.UserRole) for x in self.layerList.selectedItems()} - {MAIN_ROW}
            self.sel_group = ids if len(ids) > 1 else set()
            n = len(self.sel_group)
            self.message.emit("%d layers selected: every change goes to all of them." % n if n > 1
                              else "One layer selected.")
            keep = ids or {lid}
            act = self._place_id if self._place_id in keep else (lid if lid in keep else sorted(keep)[0])

            def show():
                if self._place_id == act and self._tool == "transform" and self.ctx is None:
                    self._refresh_layers_ui()          # same open box: the other boxes appear
                else:
                    self.place_layer_tool(act)         # the open box + the boxes of the others
            QTimer.singleShot(0, show)
            return
        self.sel_group = set()
        self.sel_main = False
        self._pick_group(lid)

        def go():
            l = self._layer(lid)
            if l is None:
                return
            self.place_layer_tool(lid)                   # border appears; the first edit works on this layer alone
        QTimer.singleShot(0, go)

    def _layer_eye_clicked(self, lid, solo):
        """The eye of a row: show / hide that layer.  Alt + click = show only this layer (click again = show all)."""
        l = self._layer(lid)
        if l is None:
            return
        if solo:
            others = [x for x in self.layers if x["id"] != lid]
            only_me = l.get("visible", True) and not any(x.get("visible", True) for x in others)
            self._checkpoint()
            self.layers = [dict(x, visible=True) if (only_me or x["id"] == lid) else dict(x, visible=False)
                           for x in self.layers]
            self._sync_live()
            self._touch()
            self._timer.start()
        else:
            self.toggle_layer(lid, not l.get("visible", True))
        self._refresh_layers_ui()

    def _layer_list_reordered(self):
        lw = self.layerList
        ids = [lw.item(i).data(Qt.ItemDataRole.UserRole) for i in range(lw.count())]       # top first
        ids = [i for i in ids if i != MAIN_ROW]                                           # the Main page row is not a layer
        by = {l["id"]: l for l in self.layers}
        new = [by[i] for i in reversed(ids) if i in by]
        if len(new) == len(self.layers) and [l["id"] for l in new] != [l["id"] for l in self.layers]:
            self._checkpoint()
            self.layers = new
            self.ops += 1
            self._touch()
            self._timer.start()
        QTimer.singleShot(0, self._refresh_layers_ui)

    def _refresh_layers_ui(self):
        if not hasattr(self, "layerList"):
            return
        self._skip_click = False
        self._fill_layer_list()
        if not self.layers:
            self.lblLayerHint.setText("No pictures yet. Add a signature or a stamp: its background is removed and you can "
                                      "place it anywhere on the page.")
        elif self.ctx is not None:
            self.lblLayerHint.setText("Editing one picture alone. Everything you do now changes only this picture.")
        else:
            self.lblLayerHint.setText("Click a picture on the page to select it: drag = move, handles = resize / rotate / bend, "
                                      "R = turn 90°, Delete = remove, click outside = done.  To change which one is in front "
                                      "use the Layers tab.")
        self.btnLayerDone.setVisible(self.ctx is not None)
        self._sync_target_sliders()
        self._sync_border_ui()
        self._sync_live()
        l = None if self.sel_layer is None else self._layer(self.sel_layer)
        self.bgGroup.setEnabled(self.ctx is None and l is not None and l.get("text") is None)
        tp = getattr(self, "textPanel", None)
        if tp is not None:
            tp.load(l["text"] if (l is not None and self.ctx is None and l.get("text") is not None) else None,
                    0 if l is None else l.get("opacity", 100))
        if l is not None and self.ctx is None and l.get("text") is None:
            bg = l.get("bg", self.BG_DEFAULT)
            for k, dflt in (("strength", 50), ("soft", 30), ("fine", 70), ("specks", 50)):
                self.bgRows[k].sl.blockSignals(True)
                self.bgRows[k].sl.setValue(int(bg.get(k, dflt)))
                self.bgRows[k].val.setText("%d%%" % int(bg.get(k, dflt)))
                self.bgRows[k].sl.blockSignals(False)
            self.bgRows["opacity"].sl.blockSignals(True)
            self.bgRows["opacity"].sl.setValue(int(l.get("opacity", 100)))
            self.bgRows["opacity"].val.setText("%d%%" % int(l.get("opacity", 100)))
            self.bgRows["opacity"].sl.blockSignals(False)
            for w, v in ((self.chkUneven, bg.get("uneven", False)), (self.chkBg, bg.get("remove", True))):
                w.blockSignals(True)
                w.setChecked(bool(v))
                w.blockSignals(False)
            i = ("orig", "black", "blue").index(bg.get("tint", "orig"))
            self.tintGroup.blockSignals(True)
            self.tintGroup.button(i).setChecked(True)
            self.tintGroup.blockSignals(False)

    # ------------------------------------------- settings shared by all pictures
    def tab_action(self, tab):
        """Everything one tab (adjust / color / shadow / text) holds, as one 'apply to all' action."""
        if tab == "color":
            return {"kind": "adjs", "adjs": copy.deepcopy(self.adjs), "label": "colors"}
        vals = {k: int(self.look[k]) for k in TAB_LOOK_KEYS[tab]}
        if tab == "shadow":
            return {"kind": "tab_shadow", "values": vals, "opts": dict(self.shadow_opts),
                    "shadow": bool(self._shadow_done), "label": "Shadow"}
        return {"kind": "tab_look", "values": vals, "label": TAB_TITLES[tab]}

    def apply_action(self, act):
        """'Apply last setting to all': copies only the LAST changed setting from another picture (never crop, erase ...)."""
        k = act["kind"]
        if not self._loaded:                          # not opened yet: remember it, it is applied when the picture opens
            st = self._pending or {"adjs": [], "look": dict(self.look), "shadow_opts": dict(self.shadow_opts), "shadow": False}
            if k == "look":
                st["look"][act["key"]] = act["value"]
            elif k == "adjs":
                st["adjs"] = copy.deepcopy(act["adjs"])
            elif k == "shadow":
                st["shadow_opts"] = dict(act["opts"])
                st["shadow"] = True
            elif k == "tab_look":
                st["look"].update(act["values"])
            elif k == "tab_shadow":
                st["look"].update(act["values"])
                st["shadow_opts"] = dict(act["opts"])
                if act["shadow"]:
                    st["shadow"] = True
            self._pending = st
            self._touch()
            return
        if k == "look":
            self._checkpoint()
            self.look[act["key"]] = act["value"]
            self._sync_sliders()
            self._timer.start()
            self._touch()
        elif k == "adjs":
            self._checkpoint()
            self.adjs = copy.deepcopy(act["adjs"])
            self.colors.rebuild(self.adjs)
            self._timer.start()
            self._touch()
        elif k == "shadow":
            self.shadow_opts = dict(act["opts"])
            self._sync_sliders()
            self._auto_shadow()
        elif k == "tab_look":
            self._checkpoint()
            self.look.update(act["values"])
            self._sync_sliders()
            self._timer.start()
            self._touch()
        elif k == "tab_shadow":
            self._checkpoint()
            self.look.update(act["values"])
            self.shadow_opts = dict(act["opts"])
            self._sync_sliders()
            self._timer.start()
            self._touch()
            if act["shadow"]:                          # the one-click shadow removal was used: do it here too
                self._auto_shadow()

    def settings(self):
        return {"adjs": copy.deepcopy(self.adjs), "look": dict(self.look), "shadow_opts": dict(self.shadow_opts),
                "shadow": self._shadow_done}

    def apply_settings(self, st):
        """Same colors / light / clarity / shadow as another picture (from 'Same settings for all')."""
        st = copy.deepcopy(st)
        if not self._loaded:
            self._pending = st
            self._touch()
            return
        self._apply_now(st, rebuild=True)

    def _apply_now(self, st, rebuild=True):
        base = self.base
        need_shadow = bool(st.get("shadow")) and not self._shadow_done
        opts = dict(core.SHADOW_DEFAULTS)
        opts.update(st.get("shadow_opts") or {})
        look = core.new_look(**st["look"])

        def after_state():
            self.adjs = copy.deepcopy(st["adjs"])
            self.look = dict(look)
            self.shadow_opts = dict(opts)
            self.colors.rebuild(self.adjs)
            self._sync_sliders()
        if not rebuild:                              # while loading: no preview yet, just take the values
            self._checkpoint()
            after_state()
            if need_shadow:
                self.base = core.remove_shadow(self.base, opts["strength"] / 100.0, None, opts)
                self._shadow_done = True
                self.ops += 1
            self._touch()
            return
        adjs = copy.deepcopy(st["adjs"])
        sel = self.sel

        def work(progress):
            new = core.remove_shadow(base, opts["strength"] / 100.0, progress, opts) if need_shadow else base
            return new, self._build_view(new, adjs, look, sel, None, self.palpha if self.ctx is None else None)

        def done(r):
            new, v = r
            self._checkpoint()
            self.base = new
            after_state()
            if need_shadow:
                self._shadow_done = True
                self.ops += 1
            self._adopt_view(v, False)
            self._touch()
        self._job("Applying settings to " + self.name, work, done)

    # -------------------------------------------------------------- look / colours
    def _set_last(self, act):
        self.last_action = act
        self.btnApplyAll.setText("Apply last setting to all  (%s)" % act["label"])

    def _on_adj_changed(self):
        self._set_last({"kind": "adjs", "adjs": copy.deepcopy(self.adjs), "label": "colors"})
        self._begin_change()
        self._timer.start()
        self._touch()

    def _set_look(self, key, v):
        ids = self._targets()
        if ids:
            self._target_set(ids, look=(key, int(v)))
            if not self.sel_main:
                return                                     # only the selected layers change, the page stays
        self._begin_change()
        self.look[key] = int(v)
        self._set_last({"kind": "look", "key": key, "value": int(v), "label": LOOK_TITLES.get(key, key)})
        self._timer.start()
        self._touch()

    def _on_look_done(self):
        self._timer.start()
        self._touch()

    def _set_focus(self, aid):
        self._focus_id = aid
        self._focus_timer.start()

    def _clear_focus(self):
        if self._focus_id is not None:
            self._focus_id = None
            self._focus_timer.start()

    def _on_pick(self, x, y):
        if not self._loaded:
            return
        H, W = self.prev.shape[:2]
        x, y = min(max(x, 0), W - 1), min(max(y, 0), H - 1)
        patch = self.prev[max(0, y - 1):y + 2, max(0, x - 1):x + 2].reshape(-1, 3).mean(0)
        rgb = tuple(int(round(float(v))) for v in patch)
        if not getattr(self, "_fill_drop", False):           # the only eyedropper left is the one of the fill color ("From picture")
            return
        if True:
            self.canvas.fx.ring("pick", x, y)
            self._fill_drop = False
            self._set_fill(rgb)
            self._go_move()
            self._notify("pick", "Fill color  #%02X%02X%02X" % rgb, "the Color Brush and Fill use it now")
            return

    def _remove_adj(self, aid):
        self._checkpoint()
        self.adjs = [a for a in self.adjs if a["id"] != aid]
        self.colors.remove_color(aid)
        self._clear_focus()
        self._timer.start()
        self._touch()

    def _remove_bands(self):
        self._checkpoint()
        self.adjs = [a for a in self.adjs if a["type"] != "band"]
        self.colors.remove_bands()
        self._clear_focus()
        self._timer.start()
        self._touch()

    def _clear_adjs(self):
        self._checkpoint()
        self.adjs = []
        self.colors.rebuild(self.adjs)
        self._clear_focus()
        self._timer.start()
        self._touch()

    # ------------------------------------------------------------ selection
    def _set_sel_mode(self, mode):
        self.sel_mode = mode
        self.canvas.sel_mode_name = mode

    def _move_selection(self, dx, dy):
        """The selection outline was dragged with Box / Ellipse / Freehand: only the outline moves, not the picture."""
        if not self._loaded or self.sel is None:
            return
        if self._bake(lambda: self._move_selection(dx, dy)):          # settings made in the old place stay there
            return
        moved = core.shift_mask(self.sel, int(dx), int(dy))
        if float(moved.max()) <= 0.01:                    # pushed completely out of the picture: nothing is selected
            moved = None
        self._checkpoint("Selection move")
        self.sel = moved
        self._sel_changed()
        self.canvas.fx.info("move", "Outline moved", dir_words(int(round(dx / self.scale)), int(round(dy / self.scale))))
        self.canvas.fx.pulse("move", self._sel_bbox())

    def _sel_changed(self):
        self._sel_ver += 1
        self.canvas.set_selection(self.sel)
        self._update_ring()
        self._hl_key = None
        self._sel_label()
        self._timer.start()                          # every edit is limited to the selection
        self._touch()

    def _reround_box(self, rad):
        """Round corners on / off or Roundness changed while a Box selection is there: ONLY the box selected last changes
        (the parts selected before it, with Shift / Add, stay as they are).  Works only while that selection is still the
        current one; any other selection step ends it."""
        lb = getattr(self, "_last_box", None)
        if lb is None or not self._loaded or self.sel is None or self.sel is not lb["sel"]:
            return
        H, W = self.prev.shape[:2]
        if lb["size"] != (W, H):
            return
        mask = core.shape_mask((W, H), "rect", lb["data"], radius=rad)
        new = core.sel_combine(lb["base"], mask, lb["mode"])
        if new is None:
            return
        if not self._gest:
            self._cur_snap = self._snap()                     # the 'before' of this drag = the box with its old corners
        self._begin_change()                                  # the whole slider drag is ONE undo step
        self.sel = new
        lb["sel"] = new
        self._sel_changed()

    def _set_selection(self, mask, mode=None, after=None):
        """after(base_selection) is called once the selection is really in place (also when the settings had to be
        written into the picture first) - the Color range click uses it to remember itself for the live sliders."""
        if self._bake(lambda: self._set_selection(mask, mode, after)):
            return
        base = self.sel
        new = core.sel_combine(base, mask, mode or self.sel_mode)
        if new is None and base is None:
            if after is not None:
                after(base)
            return
        self._checkpoint("Selection")
        self.sel = new
        self._sel_changed()
        self._sel_feedback(mode or self.sel_mode, base)
        if after is not None:
            after(base)

    def select_all(self):
        if not self._loaded:
            return
        if self._bake(self.select_all):
            return
        self._checkpoint("Select all")
        self.sel = np.ones(self.prev.shape[:2], np.float32)
        self._sel_changed()
        self.canvas.fx.info("select", "Selected everything", "Ctrl+D removes the selection")
        self.canvas.fx.pulse("select")

    def deselect(self):
        if self._loaded and self.sel is None and self.adjs:      # picked colors without a selection: Ctrl+D removes them too
            self._clear_adjs()
            self.canvas.fx.info("select", "Picked colors removed", "Ctrl+Z brings them back")
            return
        if not self._loaded or self.sel is None:
            return
        if self._bake(self.deselect):
            return
        self._checkpoint("Deselect")
        was_pick = self.sel is getattr(self, "_pick_sel_ref", None)
        self.sel = None
        self._pick_sel_ref = None
        if was_pick:
            self._clear_focus()                      # no outline of the picked color stays behind
        if was_pick and self.adjs and not core.active_adjs(self.adjs):     # picked colors nobody moved a slider of: gone with the selection
            self.adjs = []
            self.colors.rebuild(self.adjs)
            self._clear_focus()
        self._sel_changed()
        self.canvas.fx.info("select", "Selection removed", "everything can be changed again")

    def _notify(self, kind, title, detail=""):
        """Status bar text + a toast on the picture."""
        self.message.emit(title + (". " + detail if detail else ""))
        self.canvas.fx.info(kind, title, detail)

    @staticmethod
    def _bbox_rect(points, pad=0.0):
        xs, ys = [q[0] for q in points], [q[1] for q in points]
        return QRectF(QPointF(min(xs) - pad, min(ys) - pad), QPointF(max(xs) + pad, max(ys) + pad))

    def _sel_bbox(self):
        """The selection's bounding box in preview pixels (QRectF), or None."""
        m = self.sel
        if m is None:
            return None
        cols = np.nonzero(m.max(axis=0) > 0.5)[0]
        rows = np.nonzero(m.max(axis=1) > 0.5)[0]
        if cols.size == 0 or rows.size == 0:
            return None
        return QRectF(float(cols[0]), float(rows[0]), float(cols[-1] - cols[0] + 1), float(rows[-1] - rows[0] + 1))

    def _sel_feedback(self, mode, base):
        fx = self.canvas.fx
        if self.sel is None:
            fx.info("select", "Selection cleared")
            return
        r = self._sel_bbox()
        if r is None:
            return
        eff = mode if base is not None else "new"
        title = {"add": "Added to the selection", "sub": "Taken out of the selection",
                 "int": "Selection narrowed"}.get(eff, "Selected")
        u = 1.0 / max(self.scale, 1e-6)
        share = float(np.mean(self.sel > 0.5)) * 100.0
        fx.info("select", title, "%d \u00d7 %d px, %d%% of the picture" % (round(r.width() * u), round(r.height() * u), round(share)))
        fx.pulse("select", r)

    def _warn(self, text):
        """Short message right where the user looks (the hint line), also in the status bar."""
        head, _, rest = text.partition(". ")
        self.canvas.fx.warn(head.rstrip("."), rest)
        self.message.emit(text)
        self.lblHint.setText("\u26a0  " + text)
        self._hint_warn = True
        self._sync_hint()
        QTimer.singleShot(5000, self._end_warn)

    def _end_warn(self):
        self._hint_warn = False
        self.lblHint.setText(HINTS.get(self._tool, ""))
        self._sync_hint()

    def _select_adj(self, aid):
        """'Select this color': the places of a picked color become the selection."""
        if not self._loaded:
            return
        for a in self.adjs:
            if a["id"] == aid:
                prev, lab0, cache, a0 = self.prev, self._lab, self._cache, copy.deepcopy(a)

                def work(progress):
                    lab = lab0 if lab0 is not None else core.rgb_to_lab(prev)
                    return core.get_mask(prev, a0, lab, cache), lab

                def done(r):
                    mask, lab = r
                    if self.prev is not prev:
                        return
                    if self._lab is None:
                        self._lab = lab
                    self._set_selection(mask, self.sel_mode)
                    if self.sel is None:
                        self._warn("Nothing found for this color.")
                self._job("Selecting this color", work, done)
                return

    def invert_selection(self):
        if not self._loaded:
            return
        if self._bake(self.invert_selection):
            return
        new = core.sel_invert(self.sel, self.prev.shape[:2])
        self._checkpoint("Invert selection")
        self.sel = new
        self._sel_changed()
        self.canvas.fx.info("select", "Selection inverted", "now the other part is selected")
        self.canvas.fx.pulse("select", self._sel_bbox())

    def grow_selection(self, px):
        if not self._loaded:
            return
        if self.sel is None:
            self._warn("Select something first.")
            return
        if self._bake(lambda: self.grow_selection(px)):
            return
        new = core.sel_grow(self.sel, px)
        self._checkpoint("Selection size")
        self.sel = new
        self._sel_changed()
        self.canvas.fx.info("select", "Selection %s" % ("grown" if px > 0 else "shrunk"), "%d px" % abs(px))
        self.canvas.fx.pulse("select", self._sel_bbox())

    @staticmethod
    def _mask_img(sel, size):
        """Selection (preview size) -> PIL 'L' mask at the real picture size."""
        return Image.fromarray(np.clip(core.resize_mask(sel, size) * 255, 0, 255).astype(np.uint8))

    def _on_select(self, kind, data, mod):
        if not self._loaded:
            return
        mode = mod or self.sel_mode
        H, W = self.prev.shape[:2]
        size_prev = self.sizeSlider.value() * self.scale
        if kind in ("rect", "ellipse", "lasso"):
            rad = self._radius_of("rect") if kind == "rect" else 0.0
            after = None
            if kind == "rect":
                def after(base, data=data, mode=mode, size=(W, H)):          # remembered once the selection is really in place
                    self._last_box = {"data": tuple(data), "base": base, "mode": mode, "size": size, "sel": self.sel}
            self._set_selection(core.shape_mask((W, H), kind, data, radius=rad), mode, after=after)
            return
        if kind == "brush" and self._tool == "deselect":
            self._deselect_brush(data, size_prev)
            return
        if kind == "brush":
            self._set_selection(core.shape_mask((W, H), "brush", data, size_prev), mode)
            return
        if kind == "color" and self.ctx is not None:
            al = self._alpha_prev()
            try:
                if al is not None and al[min(max(int(data[1]), 0), H - 1), min(max(int(data[0]), 0), W - 1)] < 0.05:
                    self.message.emit("That part of the picture is see-through, nothing to select. To work on the page click "
                                      "'Main page' (bottom of the Layers list).")
                    return
            except Exception:
                _log("color range transparent click")
        if kind == "color":
            self.canvas.fx.ring("select", data[0], data[1])
        tol = float(self._tolv)
        prev = self.prev
        fuzz = self._fuzz
        local = self.localSlider.value() / 100.0 if self.chkLocal.isChecked() else 0.0
        base_sel = self.sel
        alpha = self._alpha_prev() if kind == "color" else None

        def work(progress):
            lab = self._lab if self._lab is not None else core.rgb_to_lab(prev)
            info = None
            if kind == "color":
                x, y = data
                x, y = min(max(x, 0), W - 1), min(max(y, 0), H - 1)
                patch = prev[max(0, y - 1):y + 2, max(0, x - 1):x + 2].reshape(-1, 3).mean(0)
                rgb = tuple(int(round(float(v))) for v in patch)
                mask = core.color_range_fuzzy(lab, rgb, fuzz, (x, y), local, alpha)
                info = (rgb, (x, y))
            else:
                stroke = core.shape_mask((W, H), "brush", data, size_prev)
                mask = core.quick_select(lab, stroke, tol)
            return mask, lab, info

        def done(r):
            mask, lab, info = r
            if self._lab is None and self.prev is prev:
                self._lab = lab
            if self.prev is prev:
                def remember(base):
                    # the click is remembered only NOW, when the selection is really in place, so that Fuzziness /
                    # 'Near the click' can redo it live (before, it was remembered too early and the sliders did nothing)
                    if info is not None:
                        self._cr = {"lab": lab, "rgb": info[0], "center": info[1], "base": base, "mode": mode,
                                    "sel": self.sel}
                        self._update_ring()
                self._set_selection(mask, mode, after=remember)
        self._job("Selecting", work, done)

    def _deselect_brush(self, data, size_prev):
        """Take a painted part out of the selection - accurately (only what looks like what was painted over)."""
        if self.sel is None:
            self.message.emit("Nothing is selected yet. Select something first, then paint over what should NOT be selected.")
            return
        H, W = self.prev.shape[:2]
        prev, sel = self.prev, self.sel
        stroke = core.shape_mask((W, H), "brush", data, size_prev)
        snap, tol = self.chkSnap.isChecked(), float(self._tolv)

        def work(progress):
            lab = self._lab if self._lab is not None else core.rgb_to_lab(prev)
            m = core.smart_deselect(sel, lab, stroke, tol, size_prev) if snap else stroke
            return m, lab

        def done(r):
            m, lab = r
            if self._lab is None and self.prev is prev:
                self._lab = lab
            if self.prev is prev:
                self._set_selection(m, "sub")
        if snap:
            self._job("Taking it out of the selection", work, done)
        else:
            self._set_selection(stroke, "sub")

    def _on_move(self, dx, dy, copy_flag):
        if self.ctx is not None:
            self._warn("Move / copy of a part is not possible inside a layer. To move the whole layer on the page use the 'Move' button in the Layers tab.")
            return
        if not self._loaded or self.sel is None:
            self._warn("Make a selection first.")
            return
        s = self.scale
        sel, base = self.sel, self.base
        mdx, mdy = int(round(dx / s)), int(round(dy / s))
        bb = self._sel_bbox()
        words = dir_words(mdx, mdy) + ("; the original stays" if copy_flag else "")
        self._fx_hint = {"rect": bb.translated(dx, dy) if bb is not None else None, "detail": words}

        def make(progress):
            mask = self._mask_img(sel, base.size)
            progress(0.2, "")
            return core.move_region(base, mask, mdx, mdy, copy=copy_flag), core.shift_mask(sel, dx, dy)
        self._edit_base("Copying" if copy_flag else "Moving", make)

    def delete_selection(self):
        """Delete key: what is selected disappears, the place is filled from its surroundings."""
        if not self._loaded:
            return
        if self._tool == "transform" and self._place_id is not None:   # a picture is being placed: Delete removes it
            self.delete_layer(self._place_id)
            return
        if self._tool == "transform":                # Delete while transforming: the object goes away
            self._go_move()
        if self.sel is None:
            self._warn("Nothing is selected. Select something first (Select menu), or pick a color and press 'Select this color'.")
            return
        sel, base, ink = self.sel, self.base, self.keep_ink
        bb = self._sel_bbox()
        self._fx_hint = {"rect": bb, "effect": "sweep", "detail": "filled from the paper around it" if self.ctx is None else ""}
        if self.ctx is not None:                     # inside a picture layer: deleted = transparent
            alpha = self.alpha
            self._edit_base("Deleting", lambda progress: base, msg="Deleted. Ctrl+Z brings it back.",
                            alpha_make=lambda progress: self._alpha_minus(alpha, self._mask_img(sel, alpha.size)))
            return

        def make(progress):
            return core.erase_region(base, self._mask_img(sel, base.size), None, 2.0, ink)
        self._edit_base("Deleting", make, msg="Deleted. Ctrl+Z brings it back.")

    @staticmethod
    def _alpha_minus(alpha, mask):
        return ImageChops.multiply(alpha, ImageChops.invert(mask))

    def fill_selection(self):
        if not self._loaded:
            return
        if self.sel is None:
            self._warn("Nothing is selected. Select something first.")
            return
        sel, base, rgb, alpha, ctx0 = self.sel, self.base, self.fill_rgb, self.alpha, self.ctx
        self._fill_sess = None                       # a new Fill starts a new live-opacity session
        self._fill_tick.stop()
        self._fx_hint = {"rect": self._sel_bbox(), "detail": "#%02X%02X%02X" % tuple(rgb)}
        make, alpha_fill = self._fill_makers(base, alpha, sel, rgb, self.fillOpacity.value() / 100.0)

        def after():
            self._fill_begin_session(base, alpha, sel, rgb, ctx0)
        self._edit_base("Filling", make, alpha_make=alpha_fill if alpha is not None else None, after=after)

    # ---------------------------------------------------------------- tools
    def choose_tool(self, key):
        """From a menu, a button or a key. Transform needs a selection, so it has its own start."""
        if key == "transform":
            self.start_transform()
        elif key in CROP_KEYS and self.ctx is None and self._place_id is not None and self._layer(self._place_id) is not None:
            # a picture (signature, stamp ...) is selected on the page: crop THAT picture, then go back to the page
            lid = self._place_id

            def start():
                self._auto_back = True                       # set only now: opening the picture resets it
                self._set_tool(key)
                self.message.emit("Cropping the selected picture. (Click outside the picture first to crop the page instead.)")
            self.edit_layer(lid, then=start)
        else:
            self._set_tool(key)

    def _go_move(self):
        self._set_tool("view")

    def _set_tool(self, key):
        if not self._loaded and key != "view":
            return
        self._inline_end()
        if key not in ("view", "transform", "move", "copy") and self._place_id is not None and self.ctx is None:
            self._auto_layer_edit()                              # a layer is selected: the tool works on it alone
        if key not in CROP_KEYS:
            self._auto_back = False
        if self.ctx is not None and key in ("transform", "copy"):
            self._warn("Move / copy of a part is not possible inside a layer. To move the whole layer on the page use the 'Move' button in the Layers tab.")
            return
        if key != "transform" and self._place_id is not None:      # a picture was not placed: it stays where it was
            self._place_id = None
            self._hide_layer = None
            self._timer.start()
        if key != "view" and self._fq is not None:                   # a tool needs the editing copy, not the preview
            self._fq_off()
        mode, shape = TOOL_MODE[key]
        old_tool = self._tool
        self._tool = key
        self.canvas.copy_mode = key == "copy"
        self.canvas.set_mode(mode, shape)
        self.canvas.set_crop_shape(CROP_SHAPE.get(key, "rect"))
        self._load_round_widgets(key)
        if key in ERASE_KEYS:
            self.canvas.set_erase(SHAPES[key])
        self.btnHand.setChecked(key == "view")
        self.btnPaint.setChecked(key == "paint")
        for fam, keys in (("select", SELECT_KEYS), ("move", MOVE_KEYS), ("erase", ERASE_KEYS), ("crop", CROP_KEYS)):
            b = self.menus[fam]
            on = key in keys
            if getattr(b, "iconmenu", False):
                b.setToolTip(b.base_tip + (("\n\u25cf Active: " + NAMES[key]) if on else ""))
            else:
                b.setText((b.base_text + ": " + NAMES[key] if on else b.base_text) + "  ▾")
            self._mark(b, on)
        sel_t, er = key in SELECT_KEYS, key in ERASE_KEYS
        pend = key in CROP_KEYS or key == "transform"
        self.btnApply.setVisible(pend)
        self.btnCancel.setVisible(pend)
        self.optsA.setVisible(sel_t or er or key in ("transform", "paint", "crop", "persp", "crop_round"))
        self.roundBox.setVisible(key in ROUND_KEYS)
        self.tfBox.setVisible(key == "transform")
        self.cropBox.setVisible(key in ("crop", "persp"))
        self.optsB.setVisible(sel_t or key in MOVE_KEYS or key == "pick")   # Eyedropper: its picked color is a selection too,
                                                                           # so Deselect / Outline on-off must be there
        self.modeBox.setVisible(sel_t)
        self.sizeBox.setVisible(key in ("quick", "brush", "erase_brush", "deselect", "paint"))
        self.chkNodes.setVisible(key == "paint")
        self.paintBox.setVisible(key == "paint")
        self.tolBox.setVisible(key in ("quick", "color", "deselect"))
        self._tol_mode(key)
        self.btnClone.setVisible(er and self.clone_src is not None)
        self._sync_brush()
        self._sync_paint()
        self.lblHint.setText(HINTS[key])
        if key != old_tool and self._loaded and self.canvas.has_image():
            first = HINTS[key].split("  ")[0]
            kb = TOOL_KEYS.get(key)
            self.canvas.fx.info(tool_kind(key), tool_title(key), first + ("   Key: " + kb if kb else ""))

    def set_tf_mode(self, k):
        if self._tool == "transform":
            self.canvas.set_tf_mode(k)
            self.tfBtns[k].setChecked(True)

    def tf_rotate(self, deg):
        if self._tool == "transform":
            self.canvas.tf_rotate(deg)

    def tf_nudge(self, dx, dy):
        if self._tool == "transform":
            self.canvas.tf_nudge(dx, dy)

    def start_transform(self):
        """Ctrl+T: resize / rotate / move the selected part (or the selected picture layer)."""
        if not self._loaded:
            return
        if self.ctx is None and self.sel is None and self.sel_layer is not None:
            self.place_layer_tool(self.sel_layer)
            return
        px = self.canvas.selection_pixels() if self.sel is not None else None
        if px is None:
            self._warn("Select something first, then press Ctrl+T.")
            return
        if self.ctx is not None:
            self._warn("Move / copy of a part is not possible inside a layer. To move the whole layer on the page use the 'Move' button in the Layers tab.")
            return
        self._set_tool("transform")                              # Ctrl+T only transforms; Ctrl+J afterwards makes it a layer
        self.canvas.start_transform(*px)
        self.tfBtns["free"].setChecked(True)

    def apply_pending(self):
        if self._tool in CROP_KEYS:
            self._apply_crop()
        elif self._tool == "transform" and self._place_id is not None:
            self._end_layer_session()
        elif self._tool == "transform":
            self._apply_transform()

    def cancel_pending(self):
        if self._tool in ERASE_KEYS:
            self._clear_clone()
        elif self._tool in CROP_KEYS or self._tool == "transform":
            back = self._auto_back
            self._go_move()
            self.canvas.fx.info("undo", "Cancelled", "nothing was changed")
            if back and self.ctx is not None:                  # the picture was opened only for this crop
                self._auto_back = False
                self.leave_layer()

    def _sync_brush(self):
        size = self.sizeSlider.value()
        self.lblSize.setText("%d px" % size)
        self.canvas.set_brush(size * self.scale)
        self.canvas.set_quick_brush(size * self.scale)

    def _sync_paint(self, *_):
        self.lblOp.setText("%d%%" % self.opSlider.value())
        self.lblSoft.setText("%d%%" % self.softSlider.value())
        self.lblSmooth.setText("%d%%" % self.smoothSlider.value())
        self.canvas.set_paint(self.fill_rgb, self.opSlider.value() / 100.0,
                              self.smoothSlider.value(), self.snapCheck.isChecked())
        self.canvas.paint_erase = self.chkPaintErase.isChecked()
        self.chkNodes.setEnabled(not self.chkPaintErase.isChecked())      # an eraser never has nodes
        self.canvas.update()

    _paint_snaps = None                          # [(picture, picture before the painting began)] : what the paint eraser brings back

    def _paint_snap_for(self, base):
        for b, snap in reversed(self._paint_snaps or []):
            if b is base:
                return snap
        return None

    def _paint_track(self, snap):
        """After a stroke: the picture now showing remembers what it looked like before the painting began."""
        self._paint_snaps = (self._paint_snaps or []) + [(self.base, snap)]
        self._paint_snaps = self._paint_snaps[-6:]

    def _on_paint(self, pts):
        """A Color Brush stroke: paint it with the fill color - inside the selection only, or anywhere without one."""
        if not self._loaded or not pts:
            return
        s = self.scale
        payload = [(x / s, y / s) for x, y in pts]
        size, rgb = self.sizeSlider.value(), self.fill_rgb
        opacity, soft = self.opSlider.value() / 100.0, self.softSlider.value()
        base, sel, alpha = self.base, self.sel, self.alpha
        if self.ctx is None:
            alpha = None
        before = self._paint_snap_for(base)                     # the picture before this painting began (None = no paint yet)
        if self.chkPaintErase.isChecked():
            if before is None:
                self.message.emit("There is no paint to erase here. (Use the Erase tool to remove something from the picture itself.)")
                return
            self._fx_hint = {"rect": self._bbox_rect(pts, size * s / 2.0 + 2), "effect": "pulse", "detail": "paint erased"}
            self._edit_base("Painting", lambda progress: core.paint_brush(base, payload, size, rgb, 1.0, soft, sel, alpha, restore=before),
                            after=lambda: self._paint_track(before), msg="Paint erased. Ctrl+Z undoes the stroke.")
            return
        keep = before if before is not None else base
        self._fx_hint = {"rect": self._bbox_rect(pts, size * s / 2.0 + 2), "effect": "pulse",
                         "detail": "%d%% opacity, #%02X%02X%02X" % (round(opacity * 100), rgb[0], rgb[1], rgb[2])}
        self._edit_base("Painting", lambda progress: core.paint_brush(base, payload, size, rgb, opacity, soft, sel, alpha),
                        after=lambda: self._paint_track(keep), msg="Painted. Ctrl+Z undoes the stroke.")

    def _on_source(self, x, y):
        self.clone_src = (x, y)
        self.clone_off = None
        self.canvas.set_clone(self.clone_src, None)
        self.btnClone.show()
        self.canvas.fx.ring("copy", x, y)
        self._notify("copy", "Copy spot chosen", "now paint where the copy should go; Esc clears the spot")

    def _clear_clone(self):
        self.clone_src = None
        self.clone_off = None
        self.canvas.set_clone(None, None)
        self.btnClone.hide()

    def _on_erase(self, kind, data):
        if not self._loaded:
            return
        s = self.scale
        if kind in ("brush", "lasso"):
            payload = [(x / s, y / s) for x, y in data]
            start = payload[0]
        else:
            x0, y0, x1, y1 = [v / s for v in data]
            payload = (x0, y0, x1, y1)
            start = (min(x0, x1), min(y0, y1))
        offset = None
        if self.clone_src is not None:
            if self.clone_off is None:
                self.clone_off = (self.clone_src[0] / s - start[0], self.clone_src[1] / s - start[1])
                self.canvas.set_clone(self.clone_src, (self.clone_off[0] * s, self.clone_off[1] * s))
            offset = self.clone_off
        size = self.sizeSlider.value()
        base, sel = self.base, self.sel
        ink = False        # the eraser removes EVERYTHING it covers (handwriting too); 'keep writing under a stamp' is only for stamp removal
        if kind in ("brush", "lasso"):
            er_rect = self._bbox_rect(data, size * s / 2.0 + 2 if kind == "brush" else 0.0)
        else:
            er_rect = self._bbox_rect([(data[0], data[1]), (data[2], data[3])])
        self._fx_hint = {"rect": er_rect, "effect": "sweep",
                         "detail": "%d \u00d7 %d px, filled from around" % (round(er_rect.width() / s), round(er_rect.height() / s))}

        er_rad = self._radius_of("erase_rect")

        def get_mask():
            mask = core.make_mask(base.size, kind, payload, brush=size, radius=er_rad if kind == "rect" else 0.0)
            if sel is not None:                      # with a selection, erasing only works inside it
                m = np.asarray(mask, dtype=np.float32) * core.resize_mask(sel, base.size)
                mask = Image.fromarray(np.clip(m, 0, 255).astype(np.uint8))
            return mask

        def make(progress):
            feather = max(1.5, 0.08 * size) if kind == "brush" else 2.0
            clipm = None
            if sel is not None:                      # selection = hard wall: not one pixel outside it may change
                clipm = Image.fromarray(np.clip(core.resize_mask(sel, base.size) * 255.0, 0, 255).astype(np.uint8))
            return core.erase_region(base, get_mask(), offset, feather, ink, clipm)
        if self.ctx is not None:                     # inside a picture layer: erased = transparent
            alpha = self.alpha
            self._edit_base("Erasing", lambda progress: base,
                            alpha_make=lambda progress: self._alpha_minus(alpha, get_mask().filter(ImageFilter.GaussianBlur(0.8))))
            return
        self._edit_base("Erasing", make)

    @staticmethod
    def _rgroup(key):
        return "round" if key == "crop_round" else "box"

    def _radius_of(self, key):
        """Corner roundness of a tool as a fraction of the shorter side of its box (0 = switched off / no box tool)."""
        if key not in ROUND_KEYS or not hasattr(self, "_rstate"):
            return 0.0
        on, pct = self._rstate[self._rgroup(key)]
        return pct / 100.0 if on else 0.0

    def _crop_radius(self):
        return self._radius_of(self._tool)

    def _load_round_widgets(self, key):
        """A box tool was chosen: the controls show ITS setting, and the picture shows the box with these corners."""
        if hasattr(self, "chkCropRound") and key in ROUND_KEYS:
            on, pct = self._rstate[self._rgroup(key)]
            self._rsync = True
            try:
                self.chkCropRound.setChecked(bool(on))
                self.sldCropRound.setValue(int(pct))
            finally:
                self._rsync = False
            self.sldCropRound.setEnabled(bool(on))
            self.lblCropRound.setText("%d%%" % pct)
            self.cornerPreview.set_corners(on, pct)
        r = self._radius_of(key)
        self.canvas.set_crop_radius(r if key in ("crop", "crop_round") else 0.0)
        self.canvas.set_box_radius(r if key in ("rect", "erase_rect") else 0.0)

    def _crop_round_changed(self):
        if self._rsync or self._tool not in ROUND_KEYS:
            return
        g = self._rgroup(self._tool)
        self._rstate[g] = [self.chkCropRound.isChecked(), int(self.sldCropRound.value())]
        self.sldCropRound.setEnabled(self.chkCropRound.isChecked())
        self.lblCropRound.setText("%d%%" % self.sldCropRound.value())
        self.cornerPreview.set_corners(self.chkCropRound.isChecked(), self.sldCropRound.value())
        r = self._radius_of(self._tool)
        self.canvas.set_crop_radius(r if self._tool in ("crop", "crop_round") else 0.0)    # the outline follows at once
        self.canvas.set_box_radius(r if self._tool in ("rect", "erase_rect") else 0.0)
        if self._tool == "rect":
            self._reround_box(r)                                                          # the box that is already selected follows too
        try:
            p = _prefs()
            key = "crop" if g == "round" else "box"
            p.setValue(key + "/round_on", self._rstate[g][0])
            p.setValue(key + "/round_pct", self._rstate[g][1])
        except Exception:
            pass

    def _apply_crop(self):
        """Crop / straighten / crop to a shape.  A shape (circle, oval, rounded box, round corners) leaves NOTHING behind it:
        the outside is transparent (a picture layer and a page alike), saved as PNG / WEBP / TIF."""
        if not self._loaded:
            return
        c = self.canvas
        s = self.scale
        base = self.base
        alpha = self.alpha
        palpha = self.palpha if self.ctx is None else None
        inlayer = self.ctx is not None
        back = self._auto_back
        alpha_make = None
        palpha_make = None
        grow = False                                          # True = the page gets transparent corners / outside
        if self._tool == "crop":
            l, t, r, b = c.crop_rect_img()
            box = (l / s, t / s, r / s, b / s)
            rad = self._radius_of("crop")
            if rad > 0:                                        # plain crop with round corners (Corners switched on)
                cache = {}

                def shaped():
                    if "v" not in cache:
                        cache["v"] = core.crop_to_shape(base, alpha if inlayer else palpha, box, "round", radius=rad)
                    return cache["v"]

                def make(progress):
                    return shaped()[0]
                if inlayer:
                    alpha_make = lambda progress: shaped()[1]
                else:
                    palpha_make = lambda progress, pa: shaped()[1]
                    grow = True                               # the page now has transparent corners
            else:
                def make(progress):
                    return core.crop_box(base, box)
                if inlayer:
                    alpha_make = lambda progress: core.crop_box(alpha.convert("RGB"), box).convert("L")
                palpha_make = lambda progress, pa: core.crop_box(pa.convert("RGB"), box).convert("L")
        elif self._tool == "persp":
            quad = [(x / s, y / s) for x, y in c.quad_img()]

            def make(progress):
                # the page keeps the real proportions of the sheet; a picture layer and its transparency must stay the same size
                return scanner.straighten(base, quad)
            if inlayer:                                       # the transparency is straightened the same way (same size)
                alpha_make = lambda progress: scanner.straighten(alpha.convert("RGB"), quad).convert("L")
            palpha_make = lambda progress, pa: scanner.straighten(pa.convert("RGB"), quad).convert("L")
        elif self._tool in CROP_SHAPE:                        # circle / oval / rounded box
            l, t, r, b = [v / s for v in c.crop_rect_img()]
            shape = "round" if self._tool == "crop_round" else "oval"
            if self._tool == "crop_circle":                   # a circle fits in the shorter side, centred in the box
                side = min(r - l, b - t)
                cx, cy = (l + r) / 2.0, (t + b) / 2.0
                l, t, r, b = cx - side / 2.0, cy - side / 2.0, cx + side / 2.0, cy + side / 2.0
            box = (l, t, r, b)
            cache = {}
            rad = self._radius_of("crop_round")

            def shaped():
                if "v" not in cache:
                    cache["v"] = core.crop_to_shape(base, alpha if inlayer else palpha, box, shape, radius=rad)
                return cache["v"]

            def make(progress):
                return shaped()[0]
            if inlayer:
                alpha_make = lambda progress: shaped()[1]
            else:
                palpha_make = lambda progress, pa: shaped()[1]
                grow = True
        else:
            return
        palpha_start = grow and not inlayer                   # the page had no transparency yet: it starts as the shape

        def after():
            self._clear_clone()
            self._go_move()
            if back:                                          # a picture was opened only for this crop
                self._auto_back = False
                self.leave_layer()
        self._fx_hint = {"title": "Straightened" if self._tool == "persp" else "Cropped",
                         "detail": lambda: "%d \u00d7 %d px" % self.base.size}
        self._edit_base("Cropping", make, keep_sel=False, refit=True, after=after, alpha_make=alpha_make,
                        palpha_make=palpha_make, palpha_start=palpha_start)

    def crop_to_selection(self):
        """Keeps only what is inside the current selection (any shape: box, ellipse, freehand, color range).
        Everything outside the shape becomes transparent (a picture layer and the page alike): no background is left."""
        if not self._loaded:
            return
        if self.ctx is None and self._place_id is not None and self._layer(self._place_id) is not None:
            lid = self._place_id                              # a picture is selected: draw the shape on that picture
            self.edit_layer(lid, then=lambda: self.message.emit(
                "Now select the shape you want to keep (Select menu: Box, Ellipse, Freehand ...), then choose "
                "Crop > Crop to the selection shape again."))
            return
        if self.sel is None:
            self._warn("First select the shape you want to keep (Select menu: Box, Ellipse, Freehand, Color range), "
                       "then choose this again.")
            return
        bb = core.sel_bbox(self.sel, pad=0)
        if bb is None:
            self._warn("The selection is empty.")
            return
        y0, y1, x0, x1 = bb
        s = self.scale
        box = (x0 / s, y0 / s, x1 / s, y1 / s)
        base, alpha, inlayer = self.base, self.alpha, self.ctx is not None
        palpha = self.palpha if not inlayer else None
        mask = self._mask_img(self.sel, base.size)
        cache = {}

        def shaped():
            if "v" not in cache:
                cache["v"] = core.crop_to_shape(base, alpha if inlayer else palpha, box, None, mask=mask)
            return cache["v"]
        self._fx_hint = {"detail": lambda: "%d \u00d7 %d px" % self.base.size}
        self._edit_base("Cropping to the shape", lambda progress: shaped()[0], keep_sel=False, refit=True,
                        alpha_make=(lambda progress: shaped()[1]) if inlayer else None,
                        palpha_make=None if inlayer else (lambda progress, pa: shaped()[1]), palpha_start=not inlayer,
                        msg="Cropped to the selected shape. Nothing is left behind it (transparent: save as PNG).")

    def _on_tf_copy(self, on):
        if on:
            self._notify("copy", "Copy mode", "the original stays where it is; Enter places the copy")

    def _apply_transform(self):
        p = self.canvas.transform_params()
        if p is None or self.sel is None or not self._loaded:
            return
        pts, n = p
        copy_flag = self.canvas.transform_copy()
        s = self.scale
        grid = [(x / s, y / s) for x, y in pts]
        sel, base = self.sel, self.base
        H, W = self.prev.shape[:2]

        def make(progress):
            mask = self._mask_img(sel, base.size)
            new, nm = core.warp_region(base, mask, grid, n, copy=copy_flag)
            nsel = core.resize_mask(np.asarray(nm, dtype=np.float32) / 255.0, (W, H))
            return new, (nsel if float(nsel.max()) > 0.02 else None)
        self._fx_hint = {"rect": self._bbox_rect([(x, y) for x, y in pts]),
                         "title": "Copy placed" if copy_flag else "Transformed",
                         "detail": "the original stays" if copy_flag else ""}
        self._edit_base("Copying" if copy_flag else "Transforming", make, after=self._go_move)

    def rotate(self, deg_ccw):
        """Turn the whole picture (the page, or the picture layer being edited) by deg_ccw; pictures placed on the
        page turn with it."""
        if not self._loaded:
            return
        if self._tool in CROP_KEYS or self._tool == "transform":
            self._place_id = None
            self._hide_layer = None
            self._go_move()
        base, alpha = self.base, self.alpha
        am = (lambda progress: core.rotate_image(alpha.convert("RGB"), deg_ccw).convert("L")) if self.ctx is not None else None
        pm = lambda progress, pa: core.rotate_mask(pa, deg_ccw)
        quarter = int(round(deg_ccw / 90.0)) % 4 if abs(deg_ccw / 90.0 - round(deg_ccw / 90.0)) < 1e-6 else None
        layers_in = self.layers if (self.ctx is None and quarter) else None

        def turn(p):                                   # one quarter turn counter-clockwise in normalised page coordinates
            return (p[1], 1.0 - p[0])

        def after():
            if layers_in:
                ls = []
                for l in layers_in:
                    g = l["grid"]
                    for _ in range(quarter):
                        g = [turn(p) for p in g]
                    ls.append(dict(l, grid=g))
                self.layers = ls
                self._timer.start()
        self._fx_hint = {"detail": "%g\u00b0 %s" % (abs(deg_ccw), "to the left" if deg_ccw > 0 else "to the right")}
        self._edit_base("Rotating", lambda progress: core.rotate_image(base, deg_ccw), keep_sel=False, refit=True,
                        alpha_make=am, after=after, palpha_make=pm)

    def _auto_shadow(self, live=False):
        """Shadow removal. It always starts from the picture BEFORE the first shadow removal, so the options
        (strength, whiteness ...) can be changed afterwards and the result follows - nothing is applied twice."""
        if not self._loaded:
            return
        ids = self._targets()
        if ids and not live:
            self._target_set(ids, shadow="on")
            if not self.sel_main:
                return
        if live and self.shadow_src is None:
            return
        if live and self._shadow_busy:               # still working: one more pass follows, with the latest values
            self._shadow_again = True
            return
        self._shadow_busy = True
        src = self.shadow_src if self.shadow_src is not None else self.base
        sel = self.sel
        opts = dict(self.shadow_opts)

        def make(progress):
            new = core.remove_shadow(src, opts["strength"] / 100.0, progress, opts)
            if sel is not None:                      # only the selected part
                new = Image.composite(new, src, self._mask_img(sel, src.size))
            return new

        def finish():
            self._shadow_busy = False
            if self._shadow_again:
                self._shadow_again = False
                self._shadow_timer.start()

        def after():
            self._shadow_done = sel is None
            finish()
        self._set_last({"kind": "shadow", "opts": opts, "label": "shadow removal"})
        self._edit_base("Removing shadows", make, after=after, shadow_src=src, merge=live, fail=lambda m: finish(),
                        msg=None if live else "Shadow removed. Move the sliders to change it, Ctrl+Z to undo.")

    MANUAL_SHADOW = ("flat", "flat_size", "shlift", "white", "black")

    def _photocopy_click(self):
        if not self._loaded:
            return
        src, sel = self.base, self.sel

        def make(progress):
            new = core.photocopy(src)
            if sel is not None:                      # only the selected part
                new = Image.composite(new, src, self._mask_img(sel, src.size))
            return new

        self._edit_base("Making a photocopy", make, msg="Photocopy look applied. Ctrl+Z to undo.")

    def _news_click(self):
        """One click: the strength is found from the picture, then the slider can take it up or down."""
        if not self._loaded:
            return
        prev = self.prev

        def work(progress):
            return core.auto_news_strength(prev)

        def done(s):
            if self.prev is not prev:
                return
            self._set_look("news", s)
            self.lookRows["news"].set_value(s)
            self.message.emit("Page whitened (%d). Move 'Page whiteness' to take it down or up." % s)
        self._job("Making the page white", work, done)

    def _reset_manual_shadow(self):
        if not self._loaded:
            return
        self._begin_change()
        for k in self.MANUAL_SHADOW:
            self.look[k] = core.DEFAULT_LOOK[k]
        self._sync_sliders()
        self._timer.start()
        self._touch()

    def _shadow_opt(self, key, v):
        self.shadow_opts[key] = v
        ids = self._targets()
        if ids:
            self._target_set(ids, shadow="live")
            if not self.sel_main:
                return
        if self.shadow_src is not None:              # shadow already applied: follow the slider live
            self._shadow_timer.start()

    def reset_image(self):
        if not self._loaded:
            return
        path = self.src_path()
        self._checkpoint()                           # Reset can be undone too
        self.adjs = []
        self.look = core.new_look()
        self.shadow_opts = dict(core.SHADOW_DEFAULTS)
        self._shadow_done = False
        self.shadow_src = None
        self._pending = None
        self.colors.rebuild(self.adjs)
        self._sync_sliders()
        self._clear_clone()
        self._go_move()

        def make(progress):
            progress(0.2, "reading the original")
            return core.load_image(path)

        def after():
            self.ops = 0
            self.sel = None
            self._sel_ver += 1
            self._touch()
        self._edit_base("Resetting " + self.name, make, keep_sel=False, refit=True, checkpoint=False, after=after,
                        clear_palpha=True,
                        fail=lambda msg: self.message.emit("Cannot reload: " + msg.splitlines()[0]))

    # ------------------------------------------------------ copy / drag out
    def export_ready(self):
        """Path of the picture-with-edits file if it is ready now (an untouched picture is its own file)."""
        if not self.is_edited():
            return self.path
        if self._export is not None and self._export[0] == self._ver and os.path.exists(self._export[1]):
            return self._export[1]
        return None

    def prepare_export(self):
        """Makes the edited file in the background, so a drag can start the moment the mouse moves."""
        if not self._loaded or self._exporting or self.export_ready() is not None:
            return
        self._exporting = True
        ver, args = self._ver, self.render_args()
        stem, ext = self.out_name()
        src_path = self.path

        def work(progress):
            path = export_path(stem, ext)
            core.save_image(core.render_full(*args), path, src=src_path, fast=True)
            return path

        def done(path):
            self._exporting = False
            if self._dead:
                _drop_export(path)
                return
            if self._export is not None and self._export[0] == ver and os.path.exists(self._export[1]) \
                    and self._export[1] != path:
                _drop_export(path)                    # Copy made this version's file meanwhile: keep that one (the clipboard may use it)
            else:
                self.set_export(ver, path)
            self.exportReady.emit()

        def fail(msg):
            self._exporting = False
            self._drag_wait = None
            if self._dead:
                return
            self.message.emit("Could not prepare the picture: " + msg.splitlines()[0])
        run_background(work, done, fail)

    def set_export(self, ver, path):
        """Remembers the edited copy made for drag / copy / print; the one of an older version is deleted."""
        old = self._export
        self._export = (ver, path)
        if old is not None and old[1] != path:
            _drop_export(old[1])

    def export_file(self):
        """The picture with all edits as a file (made now if it is not ready)."""
        self.ensure_loaded()
        ready = self.export_ready()
        if ready is not None:
            return ready
        stem, ext = self.out_name()
        path = export_path(stem, ext)
        core.save_image(self.result_image(), path, src=self.path, fast=True)
        self.set_export(self._ver, path)
        return path

    def make_mime(self, with_image=True):
        path = self.export_file()
        md = QMimeData()
        md.setUrls([QUrl.fromLocalFile(path)])
        if with_image:
            img = QImage(path)
            if not img.isNull():
                md.setImageData(img)
        return md, path

    def copy_image(self):
        """Ctrl+C / the Copy button: the window makes the file in a worker thread and fills the clipboard."""
        if not self._loaded:
            return
        self.copyRequested.emit(self)

    def begin_drag(self, source):
        """Starts the drag. If the file is not ready yet, waits for it while the mouse button stays down."""
        if not self._loaded:
            return
        if self.export_ready() is not None:
            self.start_drag(source)
            return
        self._drag_wait = source
        self.message.emit("Preparing the picture - keep the mouse button pressed...")
        self.prepare_export()

    def _on_export_ready(self):
        src, self._drag_wait = self._drag_wait, None
        if src is None:
            return
        if QApplication.mouseButtons() & Qt.MouseButton.LeftButton:
            self.start_drag(src)
        else:
            self.message.emit("The picture is ready now - press and drag it again.")

    def start_drag(self, source):
        path = self.export_ready()
        if path is None:
            return
        md = QMimeData()
        md.setUrls([QUrl.fromLocalFile(path)])         # files only: every program accepts a dropped file
        d = QDrag(source)
        d.setMimeData(md)
        try:
            pm = QPixmap.fromImage(self.canvas._img).scaled(150, 150, Qt.AspectRatioMode.KeepAspectRatio,
                                                           Qt.TransformationMode.SmoothTransformation)
            d.setPixmap(pm)
        except Exception:
            pass
        d.exec(Qt.DropAction.CopyAction, Qt.DropAction.CopyAction)     # copy only: never moves the original file
