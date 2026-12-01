"""Resize the picture: type the size in px, mm, cm or inch (the unit is the program-wide one, see units.py).

  * Width and height follow each other (lock = the shape stays); untick the lock to stretch.
  * mm / cm / inch need a dpi (how many pixels make one inch).  Default = the global dpi (Settings > Units).
  * "Percent" buttons for the quick jobs (50 %, 200 % ...), a "Paper" list (A0-A8, B, Letter, Legal, photo, ID ...).
  * a Format list (JPG / PNG / WEBP / TIFF / BMP / PDF): the EXACT file size of that format is shown.  The picture is really
    resized and encoded in the background (the same code Save uses), so the number is the size of the file you get.
  * "Save as..." writes the picture at the chosen size, in the chosen format, straight from this box (the page itself
    is not changed - use "Resize" for that).
Returns (width px, height px, dpi) through run(), or None when cancelled.  After run(), save_path (or None) is the file the
person asked to write with "Save as...".
"""
import os
import threading

from PySide6.QtCore import QSettings, QTimer, Signal
from PySide6.QtCore import Qt
from PySide6.QtWidgets import (QCheckBox, QComboBox, QDialog, QDoubleSpinBox, QFileDialog, QGridLayout, QHBoxLayout, QLabel,
                               QPushButton, QSlider, QSpinBox, QVBoxLayout, QWidget)

import core
import units

PERCENTS = (25, 50, 75, 150, 200)
# (label, long mm, short mm).  Groups are separated by None.
PAPERS = (
    ("A0", 1189.0, 841.0), ("A1", 841.0, 594.0), ("A2", 594.0, 420.0), ("A3", 420.0, 297.0), ("A4", 297.0, 210.0),
    ("A5", 210.0, 148.0), ("A6", 148.0, 105.0), ("A7", 105.0, 74.0), ("A8", 74.0, 52.0),
    None,
    ("B3", 500.0, 353.0), ("B4", 353.0, 250.0), ("B5", 250.0, 176.0), ("B6", 176.0, 125.0),
    None,
    ("Letter", 279.4, 215.9), ("Legal", 355.6, 215.9), ("Tabloid / Ledger", 431.8, 279.4), ("Executive", 266.7, 184.2),
    ("Half letter", 215.9, 139.7),
    None,
    ("Photo 3R  (3.5 x 5 in)", 127.0, 89.0), ("Photo 4R  (4 x 6 in)", 152.4, 101.6), ("Photo 5R  (5 x 7 in)", 177.8, 127.0),
    ("Photo 6R  (6 x 8 in)", 203.2, 152.4), ("Photo 8R  (8 x 10 in)", 254.0, 203.2), ("Photo 10R  (10 x 12 in)", 304.8, 254.0),
    None,
    ("ID card", 85.6, 54.0), ("Passport photo  (45 x 35 mm)", 45.0, 35.0), ("US passport  (2 x 2 in)", 50.8, 50.8),
    ("Stamp photo  (40 x 30 mm)", 40.0, 30.0), ("Visa photo  (50 x 40 mm)", 50.0, 40.0), ("Business card", 90.0, 50.0),
)


# (label, extension, file dialog filter)
FORMATS = (("JPG", ".jpg", "JPG picture (*.jpg)"), ("PNG", ".png", "PNG picture (*.png)"),
           ("WEBP", ".webp", "WEBP picture (*.webp)"), ("TIFF", ".tif", "TIFF picture (*.tif)"),
           ("BMP", ".bmp", "BMP picture (*.bmp)"), ("PDF", ".pdf", "PDF document (*.pdf)"))
LOSSY = (".jpg", ".webp", ".pdf")          # formats with a quality setting (a PDF holds a JPEG)
Q_DEFAULT = 98                             # what the normal Save uses
Q_FLOOR = 75                               # "Fit to size" lowers the quality down to this before it shrinks the pixels


def fmt_bytes(n):
    """12.34 KB / 2.41 MB, and the exact byte count: 2,527,331 bytes."""
    n = int(n)
    if n < 1024 * 1024:
        human = "%.2f KB" % (n / 1024.0)
    elif n < 1024 ** 3:
        human = "%.2f MB" % (n / 1024.0 / 1024.0)
    else:
        human = "%.2f GB" % (n / 1024.0 ** 3)
    return "%s  (%s bytes)" % (human, format(n, ","))


class ResizeDialog(QDialog):
    _sized = Signal(int, object)               # (request number, bytes | error text) - from the measuring thread
    _fitted = Signal(object)                   # result of 'Fit to size' - from its thread

    def __init__(self, size, parent=None, dpi=None, image=None, render=None, src=None, name="picture"):
        """image = the page (only its size matters when render is given).  render = a function that makes the FINAL picture
        (all edits applied); it is called in a worker thread.  src = the original file (its colour profile is kept)."""
        super().__init__(parent)
        self.setWindowTitle("Resize picture")
        self._w0, self._h0 = int(size[0]), int(size[1])
        self._ratio = self._w0 / float(self._h0)
        self._dpi = int(dpi or units.get_dpi())
        self._busy = False
        self.result_value = None
        self._image, self._render, self._src, self._name = image, render, src, name
        self._full = None                      # the final picture, made once (in the worker) and reused
        self._lock = threading.Lock()          # one measurement at a time
        self._req = 0                          # number of the newest measurement; older answers are dropped
        self._cache = {}                       # (w, h, dpi, ext) -> bytes
        self._closed = False
        self.save_path = None
        self.save_quality = None
        self._fitting = False
        self._prefs = QSettings("ImageFixer", "ImageFixer")
        root = QVBoxLayout(self)
        root.setSpacing(10)
        self.lblNow = QLabel("")
        self.lblNow.setWordWrap(True)
        root.addWidget(self.lblNow)

        grid = QGridLayout()
        grid.setHorizontalSpacing(10)
        grid.setVerticalSpacing(8)
        mx = units.px_to_mm(core.MAX_UPSCALE_SIDE, self._dpi)
        mn = units.px_to_mm(1, self._dpi)
        self.spW = units.UnitSpin(0, mn, mx, own_dpi=self._dpi)
        self.spH = units.UnitSpin(0, mn, mx, own_dpi=self._dpi)
        self.spW.setMinimumWidth(130)
        self.spH.setMinimumWidth(130)
        self.spW.set_px(self._w0)
        self.spH.set_px(self._h0)
        self.cmbUnit = units.UnitPicker()
        self.cmbUnit.setMinimumWidth(84)
        self.chkLock = QCheckBox("Keep the shape (no stretching)")
        self.chkLock.setChecked(True)
        grid.addWidget(QLabel("Width"), 0, 0)
        grid.addWidget(self.spW, 0, 1)
        grid.addWidget(self.cmbUnit, 0, 2)
        grid.addWidget(QLabel("Height"), 1, 0)
        grid.addWidget(self.spH, 1, 1)
        grid.addWidget(self.chkLock, 2, 1, 1, 2)
        self.spDpi = QSpinBox()
        self.spDpi.setRange(units.MIN_DPI, units.MAX_DPI)
        self.spDpi.setValue(self._dpi)
        self.spDpi.setSuffix(" dpi")
        self.spDpi.setKeyboardTracking(False)
        self.spDpi.setMinimumWidth(120)
        self.spDpi.setToolTip("Pixels per inch. It decides how many pixels a size in mm / cm / inch makes, and it is written into the saved file.")
        grid.addWidget(QLabel("Resolution"), 3, 0)
        grid.addWidget(self.spDpi, 3, 1)
        root.addLayout(grid)

        row = QHBoxLayout()
        row.addWidget(QLabel("Quick"))
        for p in PERCENTS:
            b = QPushButton("%d%%" % p)
            b.clicked.connect(lambda _=False, p=p: self._percent(p))
            row.addWidget(b)
        row.addStretch(1)
        root.addLayout(row)
        rs = QHBoxLayout()
        rs.addWidget(QLabel("Scale"))
        self.slScale = QSlider(Qt.Orientation.Horizontal)
        self.slScale.setRange(1, 300)
        self.slScale.setToolTip("Drag for any percent (1 - 300 %). The width and height follow.")
        self.spPct = QSpinBox()
        self.spPct.setRange(1, 1000)
        self.spPct.setSuffix(" %")
        self.spPct.setKeyboardTracking(False)
        self.spPct.setMinimumWidth(96)
        rs.addWidget(self.slScale, 1)
        rs.addWidget(self.spPct)
        root.addLayout(rs)
        row2 = QHBoxLayout()
        row2.addWidget(QLabel("Paper"))
        self.cmbPaper = QComboBox()
        self.cmbPaper.addItem("Choose a paper size...", None)
        for p in PAPERS:
            if p is None:
                self.cmbPaper.insertSeparator(self.cmbPaper.count())
                continue
            label, lo, sh = p
            self.cmbPaper.addItem("%s   %g x %g mm" % (label, lo, sh), (lo, sh))
        self.cmbPaper.setToolTip("The long side matches the picture's long side. With the lock on, the picture fits INSIDE the paper.")
        self.cmbPaper.setMaxVisibleItems(20)
        self.cmbPaper.activated.connect(self._paper_picked)
        row2.addWidget(self.cmbPaper, 1)
        root.addLayout(row2)

        row3 = QHBoxLayout()
        row3.addWidget(QLabel("Format"))
        self.cmbFmt = QComboBox()
        for label, ext, _flt in FORMATS:
            self.cmbFmt.addItem(label, ext)
        last = str(self._prefs.value("resize_fmt", ".jpg"))
        self.cmbFmt.setCurrentIndex(max(0, self.cmbFmt.findData(last)))
        self.cmbFmt.setToolTip("The file format. The size shown below is the real size of a file in this format.")
        row3.addWidget(self.cmbFmt, 1)
        root.addLayout(row3)
        self.qRow = QWidget()
        rq = QHBoxLayout(self.qRow)
        rq.setContentsMargins(0, 0, 0, 0)
        rq.addWidget(QLabel("Quality"))
        self.slQ = QSlider(Qt.Orientation.Horizontal)
        self.slQ.setRange(10, 100)
        self.spQ = QSpinBox()
        self.spQ.setRange(10, 100)
        self.spQ.setKeyboardTracking(False)
        self.spQ.setMinimumWidth(80)
        self.spQ.setToolTip("JPG / WEBP / PDF quality. %d is what the normal Save uses. Lower = smaller file." % Q_DEFAULT)
        self.slQ.setValue(Q_DEFAULT)
        self.spQ.setValue(Q_DEFAULT)
        rq.addWidget(self.slQ, 1)
        rq.addWidget(self.spQ)
        root.addWidget(self.qRow)
        rt = QHBoxLayout()
        rt.addWidget(QLabel("Target size"))
        self.spTarget = QDoubleSpinBox()
        self.spTarget.setRange(1, 99999)
        self.spTarget.setDecimals(0)
        self.spTarget.setValue(100)
        self.spTarget.setKeyboardTracking(False)
        self.spTarget.setMinimumWidth(96)
        self.cmbTUnit = QComboBox()
        self.cmbTUnit.setMinimumWidth(72)
        self.cmbTUnit.addItem("KB", 1024)
        self.cmbTUnit.addItem("MB", 1024 * 1024)
        self.btnFit = QPushButton("Fit to size")
        self.btnFit.setToolTip("For sites that accept a file only under a size limit: the program lowers the quality (JPG / WEBP / PDF) "
                               "down to %d, and if that is not enough it makes the picture smaller, until the file is under this size." % Q_FLOOR)
        rt.addWidget(self.spTarget)
        rt.addWidget(self.cmbTUnit)
        rt.addWidget(self.btnFit)
        rt.addStretch(1)
        root.addLayout(rt)

        self.lblNew = QLabel("")
        self.lblNew.setWordWrap(True)
        self.lblNew.setStyleSheet("font-weight: 600;")
        root.addWidget(self.lblNew)
        self.lblSize = QLabel("")
        self.lblSize.setWordWrap(True)
        self.lblSize.setStyleSheet("font-weight: 600;")
        root.addWidget(self.lblSize)
        btns = QHBoxLayout()
        btns.addStretch(1)
        self.btnCancel = QPushButton("Cancel")
        self.btnSave = QPushButton("Save as...")
        self.btnSave.setToolTip("Write the picture at this size, in the chosen format, to a file. The page itself is not changed.")
        self.btnOk = QPushButton("Resize")
        self.btnOk.setProperty("accent", True)
        self.btnOk.setDefault(True)
        btns.addWidget(self.btnCancel)
        btns.addWidget(self.btnSave)
        btns.addWidget(self.btnOk)
        root.addLayout(btns)
        self.setMinimumWidth(480)

        self.spW.valueChanged.connect(lambda _v: self._edited("w"))
        self.spH.valueChanged.connect(lambda _v: self._edited("h"))
        self.spDpi.valueChanged.connect(self._dpi_changed)
        self.chkLock.toggled.connect(lambda _c: self._edited("w"))
        units.UnitStore.get().changed.connect(self._summary)
        self.btnCancel.clicked.connect(self.reject)
        self.btnOk.clicked.connect(self._ok)
        self.btnSave.clicked.connect(self._save_as)
        self.slScale.valueChanged.connect(self._percent)
        self.spPct.valueChanged.connect(self._percent)
        self.slQ.valueChanged.connect(self.spQ.setValue)
        self.spQ.valueChanged.connect(self._quality_changed)
        self.btnFit.clicked.connect(self._fit)
        self._fitted.connect(self._on_fitted)
        self.qRow.setVisible(self._ext() in LOSSY)
        self.cmbFmt.currentIndexChanged.connect(self._fmt_changed)
        self._sized.connect(self._on_sized)
        self._timer = QTimer(self)                # the real size is measured when the numbers stop changing
        self._timer.setSingleShot(True)
        self._timer.setInterval(350)
        self._timer.timeout.connect(self._measure)
        self.finished.connect(self._on_finished)
        self._summary()

    # ------------------------------------------------------------------ helpers
    def _px(self):
        return max(1, self.spW.px()), max(1, self.spH.px())

    def _set_px(self, w, h):
        self._busy = True
        try:
            self.spW.set_px(w)
            self.spH.set_px(h)
        finally:
            self._busy = False
        self._summary()

    def _edited(self, which):
        if self._busy:
            return
        if self.chkLock.isChecked():
            self._busy = True
            try:
                if which == "w":
                    self.spH.set_px(max(1, round(self.spW.px() / self._ratio)))
                else:
                    self.spW.set_px(max(1, round(self.spH.px() * self._ratio)))
            finally:
                self._busy = False
        self._summary()

    def _dpi_changed(self, d):
        """A new dpi keeps the PIXELS the same and changes the real size (mm / inch) - like the Image Size box of an editor."""
        w, h = self._px()
        self._dpi = int(d)
        self.spW.set_own_dpi(self._dpi)
        self.spH.set_own_dpi(self._dpi)
        self.spW.set_limits_mm(units.px_to_mm(1, self._dpi), units.px_to_mm(core.MAX_UPSCALE_SIDE, self._dpi))
        self.spH.set_limits_mm(units.px_to_mm(1, self._dpi), units.px_to_mm(core.MAX_UPSCALE_SIDE, self._dpi))
        self._set_px(w, h)

    def _percent(self, p):
        if self._busy:
            return
        self._set_px(max(1, round(self._w0 * p / 100.0)), max(1, round(self._h0 * p / 100.0)))

    def _paper_picked(self, i):
        v = self.cmbPaper.itemData(i)
        if v:
            self._paper(v[0], v[1])

    def _paper(self, lo, sh):
        long_side_is_w = self._w0 >= self._h0
        w_mm, h_mm = (lo, sh) if long_side_is_w else (sh, lo)
        if self.chkLock.isChecked():           # fit INSIDE the paper size, the shape of the picture stays
            k = min(units.mm_to_px(w_mm, self._dpi) / float(self._w0), units.mm_to_px(h_mm, self._dpi) / float(self._h0))
            self._set_px(max(1, round(self._w0 * k)), max(1, round(self._h0 * k)))
        else:
            self._set_px(units.mm_to_px(w_mm, self._dpi), units.mm_to_px(h_mm, self._dpi))

    def _summary(self, *_):
        w, h = self._px()
        wm, hm = units.px_to_mm(w, self._dpi), units.px_to_mm(h, self._dpi)
        self.lblNow.setText("Now: %d x %d px   (%s x %s at %d dpi)" % (
            self._w0, self._h0, units.fmt(units.px_to_mm(self._w0, self._dpi), "mm", self._dpi),
            units.fmt(units.px_to_mm(self._h0, self._dpi), "mm", self._dpi), self._dpi))
        pct = 100.0 * w / self._w0
        self._busy = True                                   # the slider and the % box follow the real width
        try:
            self.slScale.setValue(int(max(1, min(300, round(pct)))))
            self.spPct.setValue(int(max(1, min(1000, round(pct)))))
        finally:
            self._busy = False
        self.lblNew.setText("New: %d x %d px   =   %s x %s   (%s x %s)   %.0f%%" % (
            w, h, units.fmt(wm, "mm", self._dpi), units.fmt(hm, "mm", self._dpi),
            units.fmt(wm, "in", self._dpi), units.fmt(hm, "in", self._dpi), pct))
        too_big = max(w, h) > core.MAX_UPSCALE_SIDE
        self.btnOk.setEnabled(not too_big and not self._fitting)
        self.btnSave.setEnabled(not too_big and not self._fitting)
        if too_big:
            self.lblNew.setText(self.lblNew.text() + "\nToo big. The limit is %d px on the long side." % core.MAX_UPSCALE_SIDE)
            self.lblSize.setText("")
            self._req += 1
            return
        self._size_start()

    # ------------------------------------------------------------------ exact file size
    def _ext(self):
        return self.cmbFmt.currentData() or ".jpg"

    def _fmt_name(self):
        return self.cmbFmt.currentText()

    def _fmt_changed(self, _i):
        self._prefs.setValue("resize_fmt", self._ext())
        self.qRow.setVisible(self._ext() in LOSSY)
        self._size_start()

    def _quality(self):
        """The quality for the chosen format, or None when the format has none (PNG, TIFF, BMP)."""
        return int(self.spQ.value()) if self._ext() in LOSSY else None

    def _quality_changed(self, v):
        self.slQ.blockSignals(True)
        self.slQ.setValue(int(v))
        self.slQ.blockSignals(False)
        self._size_start()

    def _size_start(self):
        """Show the exact size at once when it is already known, otherwise measure it (after a short pause)."""
        w, h = self._px()
        self._req += 1
        key = (w, h, self._dpi, self._ext(), self._quality())
        if key in self._cache:
            self._timer.stop()
            self.lblSize.setText("File size (%s, exact):  %s" % (self._fmt_name(), fmt_bytes(self._cache[key])))
            return
        self.lblSize.setText("File size (%s):  measuring ..." % self._fmt_name())
        self._timer.start()

    def _measure(self):
        w, h = self._px()
        ext, dpi, req, q = self._ext(), self._dpi, self._req, self._quality()
        threading.Thread(target=self._measure_work, args=(req, w, h, dpi, ext, q), daemon=True).start()

    def _measure_work(self, req, w, h, dpi, ext, q):
        """Worker thread: make the final picture once, resize it exactly as Resize does, write it in the format, measure."""
        try:
            with self._lock:
                if self._closed or req != self._req:             # a newer number was typed meanwhile
                    return
                if self._full is None:
                    self._full = self._render() if self._render is not None else self._image
                img = core.resized_for_save(self._full, (w, h), dpi)
                n = core.encoded_size(img, ext, src=self._src, quality=q)
            out = (n, (w, h, dpi, ext, q))
        except Exception as ex:
            out = ("%s" % ex, None)
        try:
            self._sized.emit(req, out)
        except RuntimeError:                                      # the box was closed
            pass

    def _on_sized(self, req, out):
        n, key = out
        if key is not None:
            self._cache[key] = n
        if req != self._req or self._closed:
            return
        if key is None:
            self.lblSize.setText("File size (%s):  could not be measured (%s)" % (self._fmt_name(), n))
        else:
            self.lblSize.setText("File size (%s, exact):  %s" % (self._fmt_name(), fmt_bytes(n)))

    def _on_finished(self, _r):
        self._closed = True
        self._req += 1
        self._timer.stop()

    # ------------------------------------------------------------------ fit to a file size
    def _lockables(self):
        return (self.spW, self.spH, self.spDpi, self.slScale, self.spPct, self.cmbFmt, self.slQ, self.spQ, self.spTarget,
                self.cmbTUnit, self.btnFit, self.btnSave, self.btnOk, self.cmbPaper)

    def _fit(self):
        """Fit to size: find the biggest picture (and the best quality) whose file, in the chosen format, is under the target.
        Everything is really encoded and measured in a worker thread, so the answer is exact."""
        target = int(self.spTarget.value() * self.cmbTUnit.currentData())
        w, h = self._px()
        self._req += 1
        self._timer.stop()
        self._fitting = True
        for wd in self._lockables():
            wd.setEnabled(False)
        self.lblSize.setText("Fitting to %s ...  (the real file is made and measured, a few seconds)" % fmt_bytes(target).split("  ")[0])
        threading.Thread(target=self._fit_work, args=(target, w, h, self._dpi, self._ext(), self._quality()), daemon=True).start()

    def _fit_work(self, target, w, h, dpi, ext, q0):
        try:
            with self._lock:
                if self._full is None:
                    self._full = self._render() if self._render is not None else self._image
                full, src = self._full, self._src

                def size_of(s, q):
                    ww, hh = max(1, round(w * s)), max(1, round(h * s))
                    n = core.encoded_size(core.resized_for_save(full, (ww, hh), dpi), ext, src=src, quality=q)
                    return n, ww, hh
                q, s = q0, 1.0
                n, ww, hh = size_of(1.0, q)
                note = "The picture already fits: nothing had to be changed."
                if n > target:
                    note = ""
                    shrink = True
                    if q0 is not None and q0 > Q_FLOOR:
                        if size_of(1.0, Q_FLOOR)[0] <= target:          # the quality alone is enough: highest one that fits
                            lo, hi = Q_FLOOR, q0 - 1
                            while lo < hi:
                                mid = (lo + hi + 1) // 2
                                if size_of(1.0, mid)[0] <= target:
                                    lo = mid
                                else:
                                    hi = mid - 1
                            q, shrink = lo, False
                        else:
                            q = Q_FLOOR
                    if shrink:                                           # then the pixels: the biggest scale that fits
                        lo, hi = 0.02, 1.0
                        for _i in range(10):
                            mid = (lo + hi) / 2.0
                            if size_of(mid, q)[0] <= target:
                                lo = mid
                            else:
                                hi = mid
                        s = lo
                    n, ww, hh = size_of(s, q)
                    if n > target:
                        raise ValueError("this size limit is too small for this picture")
            out = {"ok": True, "w": ww, "h": hh, "q": q, "n": n, "dpi": dpi, "ext": ext, "note": note}
        except Exception as ex:
            out = {"ok": False, "msg": "%s" % ex}
        try:
            self._fitted.emit(out)
        except RuntimeError:
            pass

    def _on_fitted(self, r):
        if self._closed:
            return
        self._fitting = False
        for wd in self._lockables():
            wd.setEnabled(True)
        if not r["ok"]:
            self.lblSize.setText("Fit to size: %s." % r["msg"])
            self._summary()
            return
        if r["q"] is not None:
            self.spQ.blockSignals(True)
            self.slQ.blockSignals(True)
            self.spQ.setValue(int(r["q"]))
            self.slQ.setValue(int(r["q"]))
            self.spQ.blockSignals(False)
            self.slQ.blockSignals(False)
        self._cache[(r["w"], r["h"], r["dpi"], r["ext"], r["q"])] = r["n"]
        self._set_px(r["w"], r["h"])                          # shows the exact size from the cache at once
        if r["note"]:
            self.lblSize.setText(self.lblSize.text() + "\n" + r["note"])

    def _save_as(self):
        """Ask for the file name, then close the box: the caller writes the file (in the background) at this size."""
        w, h = self._px()
        ext = self._ext()
        flt = [f for _l, e, f in FORMATS if e == ext][0]
        start_dir = str(self._prefs.value("resize_save_dir", "")) or os.path.expanduser("~")
        stem = os.path.splitext(self._name)[0] or "picture"
        path, _f = QFileDialog.getSaveFileName(self, "Save as %s" % self._fmt_name(), os.path.join(start_dir, stem + ext), flt)
        if not path:
            return
        if os.path.splitext(path)[1].lower() != ext:
            path = os.path.splitext(path)[0] + ext
        self._prefs.setValue("resize_save_dir", os.path.dirname(path))
        self.save_path = path
        self.save_quality = self._quality()
        self.result_value = (w, h, self._dpi)
        self.accept()

    def _ok(self):
        w, h = self._px()
        self.result_value = (w, h, self._dpi)
        self.accept()

    def run(self):
        if self.exec():
            return self.result_value
        return None
