"""Main window: header, slide-able cards, thumbnail strip, tray, drag & drop, saving."""
import os
import shutil
import tempfile
import time

from PIL import Image, ImageOps
from PySide6.QtCore import (QEasingCurve, QEvent, QItemSelectionModel, QObject, QPointF, QRect, QRunnable, QSettings, QSize, Qt, QThreadPool, QTimer,
                            QUrl, QVariantAnimation, Signal)
from PySide6.QtCore import QMimeData
from PySide6.QtGui import (QAction, QActionGroup, QColor, QCursor, QDesktopServices, QMouseEvent, QDrag, QFontMetrics, QIcon, QImage,
                           QKeySequence, QPainter, QPixmap, QShortcut, QTransform)
from PySide6.QtWidgets import (QAbstractItemView, QApplication, QCheckBox, QDialog, QFileDialog, QFrame, QHBoxLayout, QInputDialog, QLabel,
                               QGridLayout, QToolButton, QLineEdit, QAbstractSpinBox, QListView, QListWidget, QListWidgetItem, QMainWindow, QMenu, QMessageBox, QProgressBar,
                               QPushButton, QSizePolicy, QStackedLayout, QSystemTrayIcon, QTextBrowser, QVBoxLayout, QWidget)

import core
import extprint
import units
import updater
import winutil
from card import CLIP_FILES, CROP_KEYS, EXPORT_DIR, TOOL_KEYS, Card, export_path
from feedback import DropOverlay, install_ripples
from flow import ElidedLabel
from icons import icon as _ico, style_button as _sb, label_button as _lb
from savedlg import SaveAllDialog, SaveSelectedDialog
from guidedlg import GuideDialog
from jobs import JobRunner
from updatedlg import UpdateManager
from theme import AUTHOR, logo_pixmap, make_icon, scaled_qss

FILTER = "Pictures and PDF (%s);;All files (*)" % " ".join("*" + e for e in sorted(core.IMG_EXT | {core.PDF_EXT}))


# --------------------------------------------------------------- thumbnails
class ThumbSignals(QObject):
    done = Signal(str, QImage)


class ThumbJob(QRunnable):
    def __init__(self, uid, path, signals):
        super().__init__()
        self.uid, self.path, self.signals = uid, path, signals

    def run(self):
        try:
            im = Image.open(self.path)
            try:
                im.draft("RGB", (400, 400))
            except Exception:
                pass
            im = ImageOps.exif_transpose(im)
            if im.mode in ("RGBA", "LA", "P"):
                rgba = im.convert("RGBA")
                bg = Image.new("RGB", rgba.size, (255, 255, 255))
                bg.paste(rgba, mask=rgba.split()[3])
                im = bg
            im = im.convert("RGB")
            im.thumbnail((180, 180))
            w, h = im.size
            q = QImage(im.tobytes(), w, h, w * 3, QImage.Format.Format_RGB888).copy()
            self.signals.done.emit(self.uid, q)
        except Exception:
            pass


class Strip(QListWidget):
    """Thumbnails, selected like files in Explorer: click, Ctrl+click, Shift+click, drag a box, Ctrl+A.
    Delete removes the selected pictures, Ctrl+C copies them, dragging them out gives the files (with their edits)
    to other programs."""
    removeRequested = Signal(list)      # uids of the selected pictures
    copyRequested = Signal(list)
    duplicateRequested = Signal(list)
    printRequested = Signal(list)
    saveRequested = Signal(list)
    stepRequested = Signal(int)         # wheel over the thumbnails: +1 = next picture, -1 = previous

    def __init__(self):
        super().__init__()
        self._wheel = 0
        self._last_wheel = 0.0
        self.provider = None            # provider(list of uids) -> QMimeData
        self.preparer = None            # preparer(uid): make the edited file in the background
        self._press = None
        self._press_item = None
        self.setMouseTracking(True)
        self.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.customContextMenuRequested.connect(self._context_menu)
        self.itemEntered.connect(lambda it: self.preparer(it.data(Qt.ItemDataRole.UserRole)) if self.preparer else None)

    def wheelEvent(self, e):
        # the wheel over the thumbnails changes the picture, one by one
        d = e.angleDelta().y() or e.angleDelta().x()
        if not d:
            e.ignore()
            return
        now = time.monotonic()
        if now - self._last_wheel > 0.6:
            self._wheel = 0
        self._last_wheel = now
        self._wheel += d
        if abs(self._wheel) >= 120:
            self.stepRequested.emit(1 if self._wheel < 0 else -1)
            self._wheel = 0
        e.accept()

    def uids(self):
        """Selected pictures, in the order of the strip."""
        return [self.item(r).data(Qt.ItemDataRole.UserRole) for r in range(self.count()) if self.item(r).isSelected()]

    # ---- keys.  The window has its own Delete / Ctrl+A / Ctrl+C (for the picture): while the thumbnails have the
    # focus (after a click on them) these keys belong to the thumbnails.
    def event(self, e):
        if e.type() == QEvent.Type.ShortcutOverride:
            k = e.key()
            ctrl = bool(e.modifiers() & Qt.KeyboardModifier.ControlModifier)
            if k in (Qt.Key.Key_Delete, Qt.Key.Key_Backspace) or (ctrl and k in (Qt.Key.Key_A, Qt.Key.Key_C)):
                e.accept()
                return True
        return super().event(e)

    def keyPressEvent(self, e):
        k = e.key()
        ctrl = bool(e.modifiers() & Qt.KeyboardModifier.ControlModifier)
        if k in (Qt.Key.Key_Delete, Qt.Key.Key_Backspace):
            u = self.uids()
            if u:
                self.removeRequested.emit(u)
            e.accept()
            return
        if ctrl and k == Qt.Key.Key_A:
            self.selectAll()
            e.accept()
            return
        if ctrl and k == Qt.Key.Key_C:
            u = self.uids()
            if u:
                self.copyRequested.emit(u)
            e.accept()
            return
        super().keyPressEvent(e)

    def _context_menu(self, pos):
        it = self.itemAt(pos)
        if it is not None and not it.isSelected():
            self.clearSelection()
            it.setSelected(True)
        u = self.uids()
        n = len(u)
        what = "this picture" if n == 1 else "%d pictures" % n
        m = QMenu(self)
        a_sv = m.addAction("Save selected (%d)...\tCtrl+S" % n if n > 1 else "Save this picture...\tCtrl+S")
        m.addSeparator()
        a_dup = m.addAction("Duplicate %s" % what)
        a_pr = m.addAction("Print %s\tCtrl+P" % what)
        m.addSeparator()
        a_rm = m.addAction("Remove %s\tDel" % what)
        a_cp = m.addAction("Copy %s\tCtrl+C" % what)
        for a_ in (a_sv, a_dup, a_pr, a_rm, a_cp):
            a_.setEnabled(n > 0)
        m.addSeparator()
        a_all = m.addAction("Select all\tCtrl+A")
        act = m.exec(self.viewport().mapToGlobal(pos))
        if act is a_sv:
            self.saveRequested.emit(u)
        elif act is a_dup:
            self.duplicateRequested.emit(u)
        elif act is a_pr:
            self.printRequested.emit(u)
        elif act is a_rm:
            self.removeRequested.emit(u)
        elif act is a_cp:
            self.copyRequested.emit(u)
        elif act is a_all:
            self.selectAll()

    # ---- mouse: Qt does the selection; we start the drag ourselves
    def mousePressEvent(self, e):
        self._press = e.position().toPoint() if e.button() == Qt.MouseButton.LeftButton else None
        self._press_item = self.itemAt(e.position().toPoint())
        super().mousePressEvent(e)
        if self._press is not None and self.preparer is not None:
            for u in self.uids():                       # the edited files are made now, so a drag can start at once
                self.preparer(u)
            if self._press_item is not None:
                self.preparer(self._press_item.data(Qt.ItemDataRole.UserRole))

    def _end_band(self):
        """The selection box (rubber band) sticks to the mouse when Qt never gets the button release (window lost focus,
        a menu / drag swallowed it, touchpad tap-drag ...).  End it the way a real release would."""
        if self.state() == QAbstractItemView.State.DragSelectingState:
            gp = QCursor.pos()
            p = QPointF(self.viewport().mapFromGlobal(gp))
            ev = QMouseEvent(QEvent.Type.MouseButtonRelease, p, QPointF(gp), Qt.MouseButton.LeftButton,
                             Qt.MouseButton.NoButton, Qt.KeyboardModifier.NoModifier)
            QListWidget.mouseReleaseEvent(self, ev)
        self._press = None
        self._press_item = None

    def focusOutEvent(self, e):
        self._end_band()
        super().focusOutEvent(e)

    def leaveEvent(self, e):
        if not (QApplication.mouseButtons() & Qt.MouseButton.LeftButton):
            self._end_band()
        super().leaveEvent(e)

    def hideEvent(self, e):
        self._end_band()
        super().hideEvent(e)

    def mouseMoveEvent(self, e):
        """Our own drag start (Qt's list drag does not start in this layout): press a thumbnail, move a little."""
        if not (e.buttons() & Qt.MouseButton.LeftButton):    # button is NOT down: a box that still follows the mouse is stuck
            self._end_band()
        if (self._press is not None and self._press_item is not None and (e.buttons() & Qt.MouseButton.LeftButton)
                and (e.position().toPoint() - self._press).manhattanLength() >= QApplication.startDragDistance()):
            it = self._press_item
            self._press = None
            self._press_item = None
            self._drag_items(it)
            return
        super().mouseMoveEvent(e)

    def mouseReleaseEvent(self, e):
        self._press = None
        self._press_item = None
        super().mouseReleaseEvent(e)

    def _drag_pixmap(self, it, n):
        ic = it.icon()
        pm = ic.pixmap(96, 96) if not ic.isNull() else QPixmap()
        if pm.isNull():
            pm = QPixmap(96, 96)
            pm.fill(QColor("#222836"))
        if n > 1:                                       # a badge with the number of pictures that are dragged
            pm = pm.copy()
            p = QPainter(pm)
            p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
            r = QRect(max(0, pm.width() - 36), 0, 36, 26)
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor("#6366f1"))
            p.drawRoundedRect(r, 13, 13)
            p.setPen(QColor("white"))
            p.drawText(r, int(Qt.AlignmentFlag.AlignCenter), str(n))
            p.end()
        return pm

    def _drag_items(self, it):
        """Always COPY: a move would take the user's original file away.  Dragging one of several selected
        thumbnails takes all of them; dragging an unselected one takes only that one."""
        if self.provider is None:
            return
        uids = self.uids() if it.isSelected() else [it.data(Qt.ItemDataRole.UserRole)]
        try:
            md = self.provider(uids)
        except Exception:
            md = None
        if md is None:
            return
        d = QDrag(self)
        d.setMimeData(md)
        pm = self._drag_pixmap(it, len(uids))
        d.setPixmap(pm)
        d.setHotSpot(pm.rect().center())
        d.exec(Qt.DropAction.CopyAction, Qt.DropAction.CopyAction)

    def startDrag(self, supportedActions):
        pass

    def mimeData(self, items):
        if self.provider is not None and items:
            try:
                md = self.provider([i.data(Qt.ItemDataRole.UserRole) for i in items])
            except Exception:
                md = None
            if md is not None:
                return md
        return super().mimeData(items)


# ---------------------------------------------------------------- carousel
class Carousel(QWidget):
    """Cards side by side, each as big as the window; slides smoothly between them."""
    currentChanged = Signal(int)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.cards = []
        self._pos = 0.0
        self._idx = 0
        self._wheel = 0
        self._last_wheel = 0.0
        self._anim = QVariantAnimation(self)
        self._anim.setDuration(260)
        self._anim.setEasingCurve(QEasingCurve.Type.OutCubic)
        self._anim.valueChanged.connect(self._set_pos)

    @property
    def index(self):
        return self._idx

    def add_card(self, card):
        card.setParent(self)
        self.cards.append(card)
        card.hide()
        self._layout()

    def remove_card(self, card):
        self.remove_cards([card])

    def remove_cards(self, cards):
        """Several pictures at once: one re-layout, one signal.  The picture next to the removed place is shown."""
        gone = [c for c in cards if c in self.cards]
        if not gone:
            return
        old_idx = self._idx
        removed_before = sum(1 for c in gone if self.cards.index(c) < old_idx)
        cur_removed = self.cards[old_idx] in gone if self.cards else False
        for c in gone:
            self.cards.remove(c)
            if hasattr(c, "dispose"):
                c.dispose()
            c.hide()
            c.setParent(None)
            c.deleteLater()
        self._anim.stop()
        self._idx = old_idx - removed_before
        if cur_removed:
            pass                                         # the next picture moved into this place
        self._idx = max(0, min(self._idx, len(self.cards) - 1))
        self._pos = float(self._idx)
        self._layout()
        self._renumber()
        if self.cards:
            self.cards[self._idx].load_async(foreground=True)
        self.currentChanged.emit(self._idx)

    def current(self):
        return self.cards[self._idx] if self.cards else None

    def _renumber(self):
        """The order or the number of pictures changed: every picture shows its new page number."""
        for c in self.cards:
            cv = getattr(c, "canvas", None)
            if cv is not None:
                cv.update()

    def move_card(self, i, j):
        """Page order: the card at i goes to position j."""
        if not (0 <= i < len(self.cards) and 0 <= j < len(self.cards)) or i == j:
            return
        c = self.cards.pop(i)
        self.cards.insert(j, c)
        self._idx = j
        self._pos = float(j)
        self._anim.stop()
        self._layout()
        self._renumber()

    def move_after(self, card, ref):
        """Puts `card` right behind `ref`.  The picture that is shown stays the picture that is shown."""
        if card not in self.cards or ref not in self.cards or card is ref:
            return
        cur = self.cards[self._idx]
        self.cards.remove(card)
        self.cards.insert(self.cards.index(ref) + 1, card)
        self._idx = self.cards.index(cur)
        self._pos = float(self._idx)
        self._anim.stop()
        self._layout()
        self._renumber()

    def go_to(self, i, animate=True):
        if not self.cards:
            return
        i = max(0, min(i, len(self.cards) - 1))
        self.cards[i].load_async(foreground=True)
        changed = i != self._idx
        self._idx = i
        self._anim.stop()
        if animate and abs(self._pos - i) > 1e-3:
            self._anim.setStartValue(float(self._pos))
            self._anim.setEndValue(float(i))
            self._anim.start()
        else:
            self._pos = float(i)
            self._layout()
        if changed:
            self.currentChanged.emit(i)
            nxt = i + 1
            if nxt < len(self.cards):                    # the next picture is opened quietly in the background
                QTimer.singleShot(600, self.cards[nxt].load_async)

    def next(self):
        self.go_to(self._idx + 1)

    def prev(self):
        self.go_to(self._idx - 1)

    def _set_pos(self, v):
        self._pos = float(v)
        self._layout()

    def _layout(self):
        w, h = self.width(), self.height()
        for i, c in enumerate(self.cards):
            off = i - self._pos
            if abs(off) < 1.0:
                c.setGeometry(int(round(off * w)), 0, w, h)
                if not c.isVisible():
                    c.show()
            elif c.isVisible():
                c.hide()

    def resizeEvent(self, e):
        super().resizeEvent(e)
        self._layout()

    def wheelEvent(self, e):
        e.ignore()          # the wheel belongs to whatever is under the pointer (picture, side panel, thumbnails)

# ---- Settings > Keyboard shortcuts: ONE list; the tool rows come from the same table the keys are registered from
def _k(tool):
    return TOOL_KEYS[tool]


SHORTCUT_GROUPS = (
    ("Go back / help", (
        ("Esc", "Back one step: close a text field, Compare / Preview, cancel Crop / Erase / Transform, leave the tool, deselect, leave a single picture"),
        ("F1  or  ?", "The Guide (every feature, Bangla / English). This shortcut list: Settings > Keyboard shortcuts, or the button inside the Guide"),
        ("Ctrl+,", "Settings menu"),
        ("PgUp / PgDn / Home / End", "Previous / next / first / last picture"),
        ("Ctrl+Shift+P", "Add from phone"),
        ("Ctrl+Shift+U", "ID card: front + back from pictures, files or paste (auto crop, real size, A4 / A5 page)"),
        ("Ctrl+Shift+A", "Apply the last setting to all pictures"),
        ("Ctrl+Shift+E", "All pages as one PDF"),
        ("Ctrl+Shift+Left / Right", "Move this page earlier / later"),
        ("Ctrl+G", "Group the selected layers (Ctrl + click several first): they move, resize and rotate as one"),
        ("Ctrl+Shift+G", "Ungroup"))),
    ("Files and saving", (
        ("Ctrl+O", "Choose files"),
        ("Ctrl+N", "New blank page of any color (like Picsart / Word); or put a color on this page as an overlay"),
        ("Ctrl+V", "Paste pictures (or a PDF) from the clipboard"),
        ("Ctrl+Shift+N", "Scan: opens the Scan window (TWAIN / WIA scanners, ID card front + back on one page; Enter there = scan)"),
        ("Ctrl+C", "Copy the picture (full quality)"),
        ("Ctrl+S", "Save this picture (replaces the original; asked once).  With 2 or more thumbnails selected: Save selected (separately, any format, or all together as one PDF)"),
        ("Ctrl+Shift+S", "Save all pictures (replace the originals, or a folder, any format)"),
        ("Ctrl+P", "Print: opens Image Fixer's own print screen (preview, page numbers, pages per sheet, Transform) with the selected pictures, or with this picture. Settings > Print can switch to another program or the Windows print window"),
        ("Right-click a thumbnail", "Save selected, Duplicate, Print, Remove, Copy"))),
    ("Undo / Redo", (
        ("Ctrl+Z", "Undo, step by step"),
        ("Ctrl+Y  or  Ctrl+Shift+Z", "Redo"))),
    ("Select tools", (
        (_k("brush"), "Brush select"),
        (_k("rect"), "Box select"),
        (_k("ellipse"), "Ellipse select"),
        (_k("lasso"), "Freehand select (lasso)"),
        (_k("color"), "Color range select"),
        (_k("deselect"), "Deselect brush"))),
    ("Move tools", (
        (_k("move"), "Move  (Alt + drag = copy)"),
        (_k("copy"), "Copy"),
        (_k("transform"), "Transform (resize / rotate) the selection"))),
    ("Erase tools", (
        (_k("erase_brush"), "Erase brush"),
        (_k("erase_rect"), "Erase box"),
        (_k("erase_ellipse"), "Erase ellipse"),
        (_k("erase_lasso"), "Erase freehand"))),
    ("Crop tools", (
        ("A", "AUTO CROP: finds the page / card / book page and shows the 4 corners; drag one if needed, Enter crops and straightens"),
        (_k("crop"), "Crop (box)"),
        (_k("persp"), "Straighten (drag the 4 corners)"),
        (_k("crop_circle"), "Crop to circle"),
        (_k("crop_oval"), "Crop to oval"),
        (_k("crop_round"), "Crop to rounded box"),
        ("Alt+X", "Crop to the selection shape"),
        ("R  /  Shift+R", "Turn 90 degrees right / left (picture or text box selected, else the page)"))),
    ("Other tools", (
        (_k("paint"), "Color brush"),
        (_k("view"), "Hand (Space + drag also pans)"),
        ("T", "New text box"))),
    ("Look at the picture", (
        ("Q", "Compare with the original: on / off"),
        ("Shift+Q", "Compare: slider / side by side"),
        ("F", "Real-quality preview: on / off (every real pixel, as Save / Copy give it; Ctrl+1 for 100%)"),
        ("U", "Upscale: make the picture bigger and sharp (each press = one step; the step is in Settings)"),
        ("Ctrl+Alt+I", "Resize: type an exact size in px, mm, cm or inch"),
        ("Ctrl+B", "Show / hide the side panel"))),
    ("Selection", (
        ("Ctrl+A", "Select all"),
        ("Ctrl+D", "Deselect"),
        ("Ctrl+Shift+I", "Inverse selection"),
        ("Ctrl+J", "New layer: from the selection, or from the brush stroke you just drew (nodes still showing). Nothing selected = copy of the selected layer / the whole picture"),
        ("Ctrl+Shift+J", "Cut the selection to a new layer (the place is filled from the paper around it)"),
        ("Shift + select", "Add to selection"),
        ("Alt + select", "Subtract from selection"),
        ("Delete / Backspace", "Delete the selection (filled from the paper around it)"),
        ("Alt+Backspace", "Fill the selection with the fill color (Color tab)"),
        ("Alt+1 / Alt+2 / Alt+3", "Fill color: paper / white / black"),
        ("Alt+I", "Fill color: click a spot in the picture"))),
    ("Transform / placing a picture or text box", (
        ("Enter", "Apply (also Crop, Straighten and the Auto crop corners)"),
        ("Esc", "Cancel"),
        ("Arrow keys", "Nudge 1 px  (Shift = 10 px)"),
        ("[  and  ]", "Rotate 1 degree"),
        ("Ctrl+[  and  Ctrl+]", "Rotate 15 degrees"),
        ("Ctrl+Alt+Left / Right", "Rotate 90 degrees"),
        ("Shift + drag", "Dead straight (sideways, up / down or diagonal)"),
        ("Alt + drag", "Copy instead of move"),
        ("Double click", "Edit the text of a text box"))),
    ("Layers (overlay pictures and text boxes)", (
        ("Ctrl+Alt+Up", "Move the selected layer UP one step"),
        ("Ctrl+Alt+Down", "Move the selected layer DOWN one step"),
        ("Ctrl+Alt+Shift+Up", "Bring the selected layer to the very TOP"),
        ("Ctrl+Alt+Shift+Down", "Send the selected layer to the very BOTTOM"),
        ("Delete", "Remove the selected layer"),
        ("Ctrl + click", "Select a layer while another tool is active"),
        ("Click empty place", "Done / deselect the layer"))),
    ("View", (
        ("Ctrl + wheel", "Zoom"),
        ("Ctrl +  /  Ctrl -", "Zoom in / out"),
        ("Ctrl+0", "Fit to window"),
        ("Ctrl+1", "Actual size (100%)"),
        ("Wheel", "Up / down (Shift + wheel = left / right)"),
        ("Left / Right", "Previous / next picture"))),
    ("Thumbnails (bottom)", (
        ("Click, Ctrl+click, Shift+click", "Select one / many"),
        ("Ctrl+A", "Select all"),
        ("Del", "Remove selected from the list (files stay)"))),
)


def shortcuts_html():
    from html import escape
    out = []
    for title, rows in SHORTCUT_GROUPS:
        out.append("<h3 style='margin:12px 0 4px'>%s</h3><table cellspacing='0' cellpadding='3'>" % escape(title))
        for keys, text in rows:
            out.append("<tr><td style='white-space:nowrap; padding-right:18px'><b>%s</b></td><td>%s</td></tr>"
                       % (escape(keys), escape(text)))
        out.append("</table>")
    return "\n".join(out)



# ------------------------------------------------------------- main window
class MainWindow(QMainWindow):
    def __init__(self, settings):
        super().__init__()
        self.settings = settings
        self.quitting = False
        self.tmp = tempfile.mkdtemp(prefix="imagefixer_")
        self._paste_n = 0
        self.items = {}
        self._sync = False
        self._hibernating = False
        self._pre_timer = QTimer(self)                       # a little after the last edit: the print file is made in the background
        self._pre_timer.setSingleShot(True)
        self._pre_timer.setInterval(4000)
        self._pre_timer.timeout.connect(self._pre_export)
        self.runner = JobRunner(self)
        self.runner.changed.connect(self._job_changed)
        self.phone = None
        self.phone_tunnel = None
        self._phone_dlg = None
        self._scan_dlg = None
        self._idup_dlg = None
        self.setWindowTitle("Image Fixer  -  by " + AUTHOR)
        self.setWindowIcon(make_icon())
        self.setAcceptDrops(True)
        scr = QApplication.primaryScreen()
        geo = scr.availableGeometry() if scr is not None else QRect(0, 0, 1366, 768)
        self._screen_long = max(geo.width(), geo.height()) * (scr.devicePixelRatio() if scr is not None else 1.0)
        self._ui_scale = 1.0
        self._compact_style = False                # small window: tighter buttons / text (see _fit_layout)
        core.purge_dir(EXPORT_DIR, older_than=6 * 3600)         # leftovers of an earlier run
        core.purge_dir(core.ORIG_DIR, older_than=6 * 3600)
        self._replace_ok = False                   # 'Save replaces the original' was confirmed in this session
        self._pdf_n = 0
        self._pdf_src = {}                         # picture of a PDF page -> (PDF copy, page index, picture time)
        self._origin = {}                          # path -> 'phone' / 'paste' for pictures that have no file of their own
        self._add_queue = []                       # pictures waiting to get their card (added in small slices)
        self._add_total = 0
        self._add_done = 0
        self._add_first = None
        self._adding = False
        # the window can be made small (split screen, multitasking): the layout adapts in _fit_layout
        self.setMinimumSize(min(480, int(geo.width() * 0.5)), min(340, int(geo.height() * 0.5)))
        self._apply_quality(self.settings.value("quality", "auto", type=str), say=False)

        central = QWidget()
        central.setObjectName("root")
        self.setCentralWidget(central)
        v = QVBoxLayout(central)
        v.setContentsMargins(0, 0, 0, 0)
        v.setSpacing(0)
        v.addWidget(self._build_header())
        host = QWidget()
        self.stack = QStackedLayout(host)
        self.stack.addWidget(self._build_empty())
        self.stack.addWidget(self._build_work())
        v.addWidget(host, 1)

        self.thumbs = ThumbSignals()
        self.thumbs.done.connect(self._thumb_done)
        self._build_tray()
        self._build_shortcuts()
        self.drop = DropOverlay(self)              # dims the window and shows a drop zone while files are dragged over it
        install_ripples(self)   # every button gives a soft wave where it is pressed
        self.updater.start()                      # auto update: looks for a new build a few seconds after start (if switched on)
        self._apply_ui_size(self.settings.value("ui_size", "auto", type=str), say=False)
        self._apply_upscale(self.settings.value("upscale_step", "1.5", type=str), say=False)
        self._fit_layout()
        self._refresh_dir()
        self._refresh_counts()

    # -------------------------------------------------------------- builders
    def _build_header(self):
        """One slim icon bar.  Primary actions (Add, Save) keep a short label, everything else is an icon with a
        tooltip (name + shortcut).  Groups: [add sources] | [apply] ...... [folder] | [save] [help] [settings]."""
        h = QWidget()
        h.setObjectName("header")
        l = QHBoxLayout(h)
        l.setContentsMargins(12, 6, 12, 6)
        l.setSpacing(4)
        self.hdrLayout = l

        def sep():
            f = QFrame()
            f.setObjectName("vsep")
            f.setFixedSize(1, 22)
            l.addSpacing(4)
            l.addWidget(f)
            l.addSpacing(4)
            return f
        logo = QLabel()
        logo.setPixmap(logo_pixmap(26))
        logo.setToolTip("Image Fixer  by " + AUTHOR)
        self.lblLogo = logo
        brand = QLabel("Image Fixer")
        brand.setObjectName("brand")
        brand.setStyleSheet("font-size: 15px;")
        self.lblBrand = brand
        l.addWidget(logo)
        l.addWidget(brand)
        l.addSpacing(10)
        self.btnChoose = QPushButton()
        self.btnChoose.setProperty("accent", True)
        _sb(self.btnChoose, "add", "Add pictures", "Ctrl+O", label="Add")
        self.btnChoose.setProperty("chip", True)
        self.btnChoose.setIconSize(QSize(18, 18))
        self.btnChoose.clicked.connect(self.choose_files)
        self.btnBlank = QPushButton()
        _sb(self.btnBlank, "blank", "Blank page", "Ctrl+N", extra_tip="A new page of any color and size, or a color put on this page as an overlay")
        self.btnBlank.clicked.connect(self.open_blank)
        self.btnScan = QPushButton()
        _sb(self.btnScan, "scan", "Scan", "Ctrl+Shift+N", extra_tip="TWAIN / WIA scanner, also ID card front + back on one page")
        self.btnScan.clicked.connect(self.open_scan)
        self.btnPhone = QPushButton()
        _sb(self.btnPhone, "phone", "Add from phone", "Ctrl+Shift+P", extra_tip="Use your phone as a wireless scanner / picture sender (QR code)")
        self.btnPhone.clicked.connect(self.open_phone)
        self.btnIdFile = QPushButton()
        _sb(self.btnIdFile, "blank", "ID card", "Ctrl+Shift+U",
            extra_tip="NID front + back from picture files (phone photo, saved scan): auto crop, real size, A4 / A5 page with border")
        self.btnIdFile.clicked.connect(self.open_id_upload)
        self.btnApplyAll = QPushButton()
        self.btnApplyAll.setProperty("good", True)
        _sb(self.btnApplyAll, "apply", "Apply last setting to all", "Ctrl+Shift+A",
            extra_tip="Copies ONLY the setting you changed last (one slider, the shadow removal, or the picked colors) "
                      "to all the other pictures. Crop, erase, move ... are never copied.")
        self.btnApplyAll.setProperty("ico", True)
        self.btnApplyAll.setProperty("good", False)
        self.btnApplyAll.clicked.connect(lambda: self._with_loaded(self.apply_to_all))
        l.addWidget(self.btnChoose)
        l.addWidget(self.btnBlank)
        l.addWidget(self.btnScan)
        l.addWidget(self.btnPhone)
        l.addWidget(self.btnIdFile)
        self._sepA = sep()
        l.addWidget(self.btnApplyAll)
        l.addSpacing(6)
        l.addStretch(1)
        self.btnFolder = QPushButton("Folder: not set")
        self.btnFolder.setIcon(_ico("folder", 18))
        self.btnFolder.setIconSize(QSize(18, 18))
        self.btnFolder.setProperty("flat", True)
        self.btnFolder.setMinimumWidth(60)
        self.btnFolder.setToolTip("Edited pictures are saved here. Click to change.")
        self.btnFolder.clicked.connect(self.choose_dir)
        self.btnOpenDir = QPushButton()
        _sb(self.btnOpenDir, "open", "Open the save folder")
        self.btnOpenDir.clicked.connect(self.open_dir)
        self.btnClear = QPushButton()
        self.btnClear.setProperty("danger", True)
        _sb(self.btnClear, "trash", "Clear all pictures", "", extra_tip="The files on the disk are not touched")
        self.btnClear.clicked.connect(self.clear_all)
        self.btnSettings = QPushButton()
        _sb(self.btnSettings, "settings", "Settings", "Ctrl+,")
        self.btnSettings.setMenu(self._build_menu())
        self.btnHelp = QPushButton()
        _sb(self.btnHelp, "help", "Guide", "F1  or  ?", extra_tip="Every feature explained, in Bangla and English")
        self.btnHelp.clicked.connect(self.show_guide)
        l.insertWidget(l.indexOf(self.btnApplyAll) + 1, self.updater.badge)      # green 'New update available'
        l.addWidget(self.btnFolder)
        l.addWidget(self.btnOpenDir)
        l.addWidget(self.btnClear)
        self.btnMore = QPushButton()
        _sb(self.btnMore, "more", "More")
        self.btnMore.setMenu(self._build_more_menu())
        self.btnMore.hide()
        l.addWidget(self.btnMore)
        self._sepB = sep()
        l.addWidget(self._build_save_group())
        l.addSpacing(4)
        l.addWidget(self.btnHelp)
        l.addWidget(self.btnSettings)
        return h

    def _build_more_menu(self):
        """The buttons that do not fit in the top bar of a small window."""
        m = QMenu(self)

        def act(text, fn):
            a = QAction(text, self)
            a.triggered.connect(lambda _=False: fn())
            m.addAction(a)
            return a
        act("New blank page...", self.open_blank)
        act("Scan...", self.open_scan)
        act("Add from phone...", self.open_phone)
        act("ID card...", self.open_id_upload)
        act("Apply last setting to all", lambda: self._with_loaded(self.apply_to_all))
        act("Choose save folder...", self.choose_dir)
        self.actMoreOpen = act("Open save folder", self.open_dir)
        m.addSeparator()
        act("Save all...", self.save_all)
        act("All pages as one PDF", self.save_all_pdf)
        m.addSeparator()
        act("Clear all", self.clear_all)
        m.aboutToShow.connect(lambda: self.actMoreOpen.setEnabled(bool(self._dir())))
        return m

    def _build_save_group(self):
        """Save (this picture) + a small arrow with the other ways to save / share. Sits left of Settings."""
        box = QWidget()
        bl = QHBoxLayout(box)
        bl.setContentsMargins(0, 0, 0, 0)
        bl.setSpacing(2)
        self.btnSave = QPushButton()
        self.btnSave.setProperty("accent", True)
        _sb(self.btnSave, "save", "Save", "Ctrl+S", label="Save",
            extra_tip="Replaces the original file with the edited picture.\nA picture from the phone / clipboard goes to the save folder.")
        self.btnSave.setProperty("chip", True)
        self.btnSave.setProperty("save", True)
        self.btnSave.setIconSize(QSize(18, 18))
        self.btnSave.clicked.connect(lambda: self._with_loaded(self.save_card))
        self.btnSaveMore = QPushButton("\u25be")
        self.btnSaveMore.setFixedWidth(28)
        self.btnSaveMore.setToolTip("Save as...  Save all  PDF  Print  Copy   (select several thumbnails + Ctrl+S = Save selected)")
        m = QMenu(self)

        def act(text, fn, key=None):
            a = QAction(text, self)
            if key:
                a.setShortcutVisibleInContextMenu(True)
            a.triggered.connect(lambda _=False: fn())
            m.addAction(a)
            return a
        self.actSaveAs = act("Save as...", lambda: self._with_loaded(self.save_card_as))
        self.actSaveAll = act("Save all...", self.save_all)
        self.actPdfAll = act("All pages as one PDF", self.save_all_pdf)
        self.actPrint = act("Print...\tCtrl+P", lambda: self._with_loaded(lambda c: self.print_cards(self.print_targets())))
        m.addSeparator()
        self.actCopy = act("Copy picture\tCtrl+C", lambda: self._with_loaded(lambda c: c.copy_image()))
        self.btnSaveMore.setMenu(m)
        bl.addWidget(self.btnSave)
        bl.addWidget(self.btnSaveMore)
        return box

    def _with_loaded(self, fn):
        c = self.carousel.current()
        if c is not None and getattr(c, "_loaded", True) and not self.runner.busy:
            fn(c)

    def _build_menu(self):
        m = QMenu(self)
        self.actAuto = QAction("Start with Windows (stays in tray)", self)
        self.actAuto.setCheckable(True)
        self.actAuto.setChecked(winutil.is_autostart())
        self.actAuto.toggled.connect(self._toggle_autostart)
        self.actSend = QAction("Show in right-click > Send to menu", self)
        self.actSend.setCheckable(True)
        self.actSend.setChecked(self.settings.value("sendto", True, type=bool))
        self.actSend.toggled.connect(self._toggle_sendto)
        m.addAction(self.actAuto)
        m.addAction(self.actSend)
        m.addSeparator()
        # ---- auto update (all of it lives here)
        self.updater = UpdateManager(self)
        self.actUpd = QAction("Auto update (tell me, ask, then install)", self)
        self.actUpd.setCheckable(True)
        self.actUpd.setChecked(self.updater.enabled())
        self.actUpd.setToolTip("ON: the program looks for a new version on GitHub, tells you, asks, then updates itself.\n"
                               "OFF: it never looks and never shows anything about updates.")
        self.actUpd.toggled.connect(self._toggle_update)
        self.actUpdReady = QAction("", self)
        self.actUpdReady.setVisible(False)
        self.actUpdReady.triggered.connect(lambda: self.updater.info and self.updater.ask(self.updater.info))
        self.actUpdNow = QAction("Check for updates now...", self)
        self.actUpdNow.triggered.connect(lambda: self.updater.check(True))
        self.actUpdVer = QAction("Version: " + updater.version_text(), self)
        self.actUpdVer.setEnabled(False)
        self.updater.available_changed.connect(self._update_available)
        m.addAction(self.actUpd)
        m.addAction(self.actUpdReady)
        m.addAction(self.actUpdNow)
        m.addAction(self.actUpdVer)
        self.actAbout = QAction("About Image Fixer  (made by %s)" % AUTHOR, self)
        self.actAbout.triggered.connect(self.about)
        m.addAction(self.actAbout)
        m.addSeparator()
        self._build_print_menu(m)
        QTimer.singleShot(4000, self._prewarm_print)          # print screen ready in the background (see printweb.prewarm)
        a = QAction("Choose save folder...", self)
        a.triggered.connect(self.choose_dir)
        m.addAction(a)
        gd = QAction("Guide  (F1)...", self)
        gd.triggered.connect(self.show_guide)
        m.addAction(gd)
        ks = QAction("Keyboard shortcuts...", self)
        ks.triggered.connect(self.show_shortcuts)
        m.addAction(ks)
        m.addSeparator()
        self._radio_menu(m, "Picture detail (sharpness on screen)", "quality", self._apply_quality,
                         (("auto", "Automatic (best for this screen)"), ("fast", "Fast  (slow computers)"),
                          ("balanced", "Balanced"), ("sharp", "Sharp"), ("max", "Maximum  (big screens)")))
        self._radio_menu(m, "Interface size", "ui_size", self._apply_ui_size,
                         (("auto", "Automatic"), ("small", "Small"), ("normal", "Normal"), ("large", "Large"),
                          ("xl", "Extra large")))
        self._radio_menu(m, "Upscale step (each click on Upscale)", "upscale_step", self._apply_upscale,
                         (("1.25", "A little  (x 1.25)"), ("1.5", "Normal  (x 1.5)"), ("2", "Double  (x 2)")), default="1.5")
        self._radio_menu(m, "Units (px / mm / cm / inch)", "units/unit", lambda v: units.set_unit(v),
                         (("px", "Pixels  (px)"), ("mm", "Millimetres  (mm)"), ("cm", "Centimetres  (cm)"), ("in", "Inches")),
                         default=units.DEFAULT_UNIT)
        self._radio_menu(m, "Resolution for real sizes (dpi)", "units/dpi", lambda v: units.set_dpi(int(v)),
                         (("96", "96 dpi  (screen)"), ("150", "150 dpi"), ("200", "200 dpi"), ("300", "300 dpi  (print)"),
                          ("600", "600 dpi  (fine print)")), default=str(units.DEFAULT_DPI))
        m.addSeparator()
        q = QAction("Exit Image Fixer", self)
        q.triggered.connect(self.quit_app)
        m.addAction(q)
        return m

    def show_guide(self):
        """F1 / the ? button: the Guide (chapters + search, Bangla / English)."""
        GuideDialog(self, self.settings, self.show_shortcuts).exec()

    def show_shortcuts(self):
        """Settings > Keyboard shortcuts: every key of the program in one list."""
        dlg = QDialog(self)
        dlg.setWindowTitle("Keyboard shortcuts")
        dlg.resize(620, 640)
        lay = QVBoxLayout(dlg)
        view = QTextBrowser()
        view.setHtml(shortcuts_html())
        lay.addWidget(view)
        close = QPushButton("Close")
        close.clicked.connect(dlg.accept)
        lay.addWidget(close, 0, Qt.AlignmentFlag.AlignRight)
        dlg.exec()

    def about(self):
        box = QMessageBox(self)
        box.setWindowTitle("About Image Fixer")
        box.setIconPixmap(logo_pixmap(72))
        box.setTextFormat(Qt.TextFormat.RichText)
        box.setText("<span style='font-size:18px; font-weight:700'>Image Fixer</span><br>"
                    "Made by <b>%s</b><br><br>Version: %s" % (AUTHOR, updater.version_text()))
        box.exec()

    def _radio_menu(self, menu, title, key, fn, choices, default="auto"):
        sub = menu.addMenu(title)
        grp = QActionGroup(self)
        grp.setExclusive(True)
        cur = self.settings.value(key, default, type=str)
        for val, text in choices:
            a = QAction(text, self)
            a.setCheckable(True)
            a.setChecked(val == cur)
            grp.addAction(a)
            a.triggered.connect(lambda _=False, v=val: (self.settings.setValue(key, v), fn(v)))
            sub.addAction(a)

    def _build_empty(self):
        """Start screen: one big drop zone with four colour-coded start tiles (the same icons as the top bar)."""
        w = QWidget()
        l = QVBoxLayout(w)
        l.setContentsMargins(60, 40, 60, 40)
        self._empty_lay = l
        zone = QFrame()
        zone.setObjectName("dropzone")
        z = QVBoxLayout(zone)
        z.setAlignment(Qt.AlignmentFlag.AlignCenter)
        z.setSpacing(12)
        ico = QLabel()
        ico.setPixmap(logo_pixmap(72))
        ico.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._empty_ico = ico
        t = QLabel("Drop pictures here")
        t.setObjectName("big")
        t.setAlignment(Qt.AlignmentFlag.AlignCenter)
        s = QLabel("or pick how you want to start")
        s.setObjectName("muted")
        s.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._empty_sub = s
        z.addWidget(ico)
        z.addWidget(t)
        z.addWidget(s)
        z.addSpacing(8)
        grid = QGridLayout()
        grid.setSpacing(12)
        tiles = (("add", "Add pictures", "Ctrl+O", "#818cf8", self.choose_files),
                 ("scan", "Scan", "Ctrl+Shift+N", "#22d3ee", self.open_scan),
                 ("phone", "From phone", "Ctrl+Shift+P", "#34d399", self.open_phone),
                 ("blank", "Blank page", "Ctrl+N", "#60a5fa", self.open_blank),
                 ("blank", "ID card", "Ctrl+Shift+U", "#fbbf24", self.open_id_upload))
        for n, (ic, name, keys, col, fn) in enumerate(tiles):
            b = QToolButton()
            b.setIcon(_ico(ic, 30))
            b.setIconSize(QSize(30, 30))
            b.setText(name + "\n" + keys)
            b.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextUnderIcon)
            b.setCursor(Qt.CursorShape.PointingHandCursor)
            b.setMinimumSize(128, 92)
            b.setToolTip(name + "   " + keys)
            b.setStyleSheet(
                "QToolButton { background: #161b28; border: 1px solid #2a3042; border-top: 3px solid %s; border-radius: 12px;"
                " color: #dfe3ef; font-weight: 600; padding: 8px 10px; }"
                "QToolButton:hover { background: #20263a; border-color: %s; }" % (col, col))
            b.clicked.connect(fn)
            grid.addWidget(b, n // 2, n % 2)
        z.addLayout(grid)
        z.addSpacing(6)
        zone.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)       # right click on the start screen
        zone.customContextMenuRequested.connect(lambda pt, zn=zone: self._start_menu(zn.mapToGlobal(pt)))
        w.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        w.customContextMenuRequested.connect(lambda pt, ww=w: self._start_menu(ww.mapToGlobal(pt)))
        hint = QLabel("Ctrl+V  paste     |     right click  menu     |     drag & drop     |     F1  all shortcuts     |     Esc  go back")
        hint.setObjectName("muted")
        hint.setAlignment(Qt.AlignmentFlag.AlignCenter)
        hint.setWordWrap(True)
        z.addWidget(hint)
        z.addSpacing(6)
        credit = QLabel("Made by " + AUTHOR)
        credit.setObjectName("muted")
        credit.setAlignment(Qt.AlignmentFlag.AlignCenter)
        z.addWidget(credit)
        l.addWidget(zone)
        return w

    def _build_work(self):
        w = QWidget()
        l = QVBoxLayout(w)
        l.setContentsMargins(0, 0, 0, 0)
        l.setSpacing(0)
        self.carousel = Carousel()
        self.carousel.currentChanged.connect(self._current_changed)
        l.addWidget(self.carousel, 1)
        bar = QWidget()
        bar.setObjectName("bottom")
        b = QHBoxLayout(bar)
        b.setContentsMargins(12, 8, 12, 8)
        b.setSpacing(8)
        self.barLayout = b
        self.btnPrev = QPushButton()
        self.btnPrev.setObjectName("nav")
        _sb(self.btnPrev, "prev", "Previous picture", "\u2190  /  PgUp")
        self.btnNext = QPushButton()
        self.btnNext.setObjectName("nav")
        _sb(self.btnNext, "next", "Next picture", "\u2192  /  PgDn")
        self.btnPrev.clicked.connect(lambda: self.carousel.prev())
        self.btnNext.clicked.connect(lambda: self.carousel.next())
        self.strip = Strip()
        self.strip.provider = self._mime_for
        self.strip.preparer = self._prepare_for
        self.strip.stepRequested.connect(lambda d: self.carousel.next() if d > 0 else self.carousel.prev())
        self.strip.removeRequested.connect(self.remove_by_uids)
        self.strip.copyRequested.connect(self.copy_by_uids)
        self.strip.duplicateRequested.connect(self.duplicate_by_uids)
        self.strip.saveRequested.connect(self.save_by_uids)
        self.strip.printRequested.connect(lambda uids: self.print_cards([c for c in (self._card(x) for x in uids) if c is not None]))
        self.strip.setDragEnabled(False)
        self.strip.setDragDropMode(QAbstractItemView.DragDropMode.NoDragDrop)
        self.strip.setDefaultDropAction(Qt.DropAction.CopyAction)
        self.strip.setObjectName("strip")
        self.strip.setViewMode(QListView.ViewMode.IconMode)
        self.strip.setFlow(QListView.Flow.LeftToRight)
        self.strip.setWrapping(False)
        self.strip.setMovement(QListView.Movement.Static)
        self.strip.setSpacing(4)
        self.strip.setHorizontalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
        self.strip.setFocusPolicy(Qt.FocusPolicy.ClickFocus)     # a click on the thumbnails gives them the keyboard (Delete ...)
        self.strip.setToolTip("Click = select.  Ctrl + click / Shift + click = select several.  Del = remove, Ctrl+C = copy.\n"
                              "Drag the selected pictures out to take them to another program.")
        self.strip.itemSelectionChanged.connect(self._strip_selection)
        self._thumb_px = 64
        self._apply_thumb_size()
        self.btnPageL = QPushButton()
        self.btnPageR = QPushButton()
        for pb, d, tip, ic in ((self.btnPageL, -1, "Move this page earlier (page order in the PDF)", "pageL"),
                               (self.btnPageR, 1, "Move this page later (page order in the PDF)", "pageR")):
            _sb(pb, ic, tip, "Ctrl+Shift+\u2190" if d < 0 else "Ctrl+Shift+\u2192")
            pb.clicked.connect(lambda _=False, d=d: self.move_page(d))
        self.progress = QProgressBar()
        self.progress.setFixedWidth(130)
        self.progress.setTextVisible(False)
        self.progress.hide()
        self.lblCount = QLabel("")
        self.lblCount.setObjectName("muted")
        self.lblCount.setMinimumWidth(96)
        self.lblStatus = ElidedLabel("")           # long text ends with '...' (full text in the tooltip): never pushes the window wider
        self.lblStatus.setObjectName("muted")
        self.lblStatus.setMinimumWidth(40)
        self.lblStatus.setMaximumWidth(420)
        self.lblStatus.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Preferred)
        b.addWidget(self.btnPrev)
        b.addWidget(self.strip, 1)
        b.addWidget(self.btnNext)
        b.addWidget(self.btnPageL)
        b.addWidget(self.btnPageR)
        b.addWidget(self.lblCount)
        b.addWidget(self.progress)
        b.addWidget(self.lblStatus)
        l.addWidget(bar)
        return w

    def _build_tray(self):
        self.tray = None
        if not QSystemTrayIcon.isSystemTrayAvailable():
            return
        self.tray = QSystemTrayIcon(make_icon(), self)
        self.tray.setToolTip("Image Fixer  -  by " + AUTHOR)
        m = QMenu()
        o = QAction("Open Image Fixer", self)
        o.triggered.connect(self.show_front)
        m.addAction(o)
        c = QAction("Choose files...", self)
        c.triggered.connect(lambda: (self.show_front(), self.choose_files()))
        m.addAction(c)
        m.addSeparator()
        q = QAction("Exit", self)
        q.triggered.connect(self.quit_app)
        m.addAction(q)
        self._tray_menu = m
        self.tray.setContextMenu(m)
        self.tray.activated.connect(self._tray_click)
        self.tray.show()

    def _tray_click(self, reason):
        if reason in (QSystemTrayIcon.ActivationReason.Trigger, QSystemTrayIcon.ActivationReason.DoubleClick):
            if self.isVisible() and not self.isMinimized():
                self.hide()
            else:
                self.show_front()

    KEY_NAMES = {"Left": "\u2190", "Right": "\u2192", "Up": "\u2191", "Down": "\u2193", "Delete": "Del",
                 "Return": "Enter", "Escape": "Esc"}

    def _key_chip(self, keys, label):
        """A shortcut was pressed: show its key caps and what it does on the picture (label may be a function)."""
        c = self.carousel.current()
        if c is None or self.runner.busy:
            return
        text = label() if callable(label) else label
        if not text:
            return
        parts = (keys[:-2].split("+") + ["+"]) if keys.endswith("++") else keys.split("+")
        c.canvas.fx.key([self.KEY_NAMES.get(k, k) for k in parts], text)

    def _tf_active(self):
        c = self.carousel.current()
        return c is not None and c._tool == "transform"

    def _pending_active(self):
        c = self.carousel.current()
        return c is not None and (c._tool in CROP_KEYS or c._tool == "transform")

    def _build_shortcuts(self):
        def sc(keys, fn, label=None):
            s = QShortcut(QKeySequence(keys), self)
            if label:
                s.activated.connect(lambda k=keys, t=label: self._key_chip(k, t))
            s.activated.connect(fn)

        def cur(fn):
            return lambda: self._with_current(fn)
        def arrow(dx, dy):
            c = self.carousel.current()
            if c is not None and c._tool == "transform":
                c.tf_nudge(dx, dy)
            elif dx < 0:
                self.carousel.prev()
            elif dx > 0:
                self.carousel.next()

        def nudge(n):
            return lambda: ("Nudge %d px" % n) if self._tf_active() else None
        sc("Left", lambda: arrow(-1, 0), lambda: "Nudge 1 px" if self._tf_active() else "Previous picture")
        sc("Right", lambda: arrow(1, 0), lambda: "Nudge 1 px" if self._tf_active() else "Next picture")
        sc("Up", lambda: arrow(0, -1), nudge(1))
        sc("Down", lambda: arrow(0, 1), nudge(1))
        sc("Shift+Left", lambda: arrow(-10, 0) if (self.carousel.current() is not None and self.carousel.current()._tool == "transform") else None, nudge(10))
        sc("Shift+Right", lambda: arrow(10, 0) if (self.carousel.current() is not None and self.carousel.current()._tool == "transform") else None, nudge(10))
        sc("Shift+Up", lambda: arrow(0, -10) if (self.carousel.current() is not None and self.carousel.current()._tool == "transform") else None, nudge(10))
        sc("Shift+Down", lambda: arrow(0, 10) if (self.carousel.current() is not None and self.carousel.current()._tool == "transform") else None, nudge(10))
        for keys, deg in (("[", -1), ("]", 1), ("Ctrl+[", -15), ("Ctrl+]", 15),
                          ("Ctrl+Alt+Left", -90), ("Ctrl+Alt+Right", 90)):
            sc(keys, lambda d=deg: self._with_current(lambda c: c.tf_rotate(d)),
               lambda d=deg: ("Rotate %d\u00b0 %s" % (abs(d), "left" if d < 0 else "right")) if self._tf_active() else None)
        sc("R", lambda: self._with_current(lambda c: c.rotate_key(-90.0)), "Turn 90\u00b0 right")      # the selected picture, else the page
        sc("Shift+R", lambda: self._with_current(lambda c: c.rotate_key(90.0)), "Turn 90\u00b0 left")
        sc("Ctrl+V", self.paste, "Paste")
        sc("Ctrl+C", cur(lambda c: self.copy_cards([c])), "Copy picture")
        sc("Ctrl+P", cur(lambda c: self.print_cards(self.print_targets())), "Print")
        sc("Ctrl+O", self.choose_files)
        sc("Ctrl+N", self.open_blank)
        sc("Ctrl+S", self.save_smart, "Save")
        sc("Ctrl+Shift+S", self.save_all, "Save all")
        # history
        sc("Ctrl+Z", cur(lambda c: c.undo_step()), "Undo")
        sc("Ctrl+Y", cur(lambda c: c.redo_step()), "Redo")
        sc("Ctrl+Shift+Z", cur(lambda c: c.redo_step()), "Redo")
        # selection / editing
        sc("Ctrl+A", cur(lambda c: c.select_all()), "Select all")
        sc("Ctrl+D", cur(lambda c: c.deselect()), "Deselect")
        sc("Ctrl+Shift+I", cur(lambda c: c.invert_selection()), "Invert selection")
        sc("Ctrl+J", cur(lambda c: c.layer_from_selection(False)), "New layer from selection")
        sc("Ctrl+Shift+J", cur(lambda c: c.layer_from_selection(True)), "Cut selection to a layer")
        sc("Ctrl+T", cur(lambda c: c.start_transform()), "Transform")
        sc("Ctrl+G", cur(lambda c: c.group_layers()), "Group layers")
        sc("Ctrl+Shift+G", cur(lambda c: c.ungroup_layers()), "Ungroup layers")
        del_label = lambda: "Delete selection" if (self.carousel.current() is not None and self.carousel.current().sel is not None) else None
        sc("Delete", cur(lambda c: c.delete_selection()), del_label)
        sc("Backspace", cur(lambda c: c.delete_selection()), del_label)
        sc("Alt+Backspace", cur(lambda c: c.fill_selection()), "Fill the selection with the fill color")
        sc("Alt+1", cur(lambda c: c._paper_fill()), "Fill color: paper")
        sc("Alt+2", cur(lambda c: c._set_fill((255, 255, 255))), "Fill color: white")
        sc("Alt+3", cur(lambda c: c._set_fill((0, 0, 0))), "Fill color: black")
        sc("Alt+I", cur(lambda c: c._eyedrop_fill()), "Fill color: click a spot in the picture")
        sc("Return", cur(lambda c: c.apply_pending()), lambda: "Apply" if self._pending_active() else None)
        sc("Enter", cur(lambda c: c.apply_pending()), lambda: "Apply" if self._pending_active() else None)
        sc("Escape", self._escape)
        # navigation / help / quick actions
        sc("F1", self.show_guide)
        sc("?", self.show_guide)
        sc("Ctrl+,", lambda: self.btnSettings.showMenu())
        sc("PgUp", lambda: self.carousel.prev())
        sc("PgDown", lambda: self.carousel.next())
        sc("Home", lambda: self.carousel.go_to(0))
        sc("End", lambda: self.carousel.go_to(max(0, len(self.carousel.cards) - 1)) if hasattr(self.carousel, "cards") else None)
        sc("Ctrl+Shift+P", self.open_phone)
        sc("Ctrl+Shift+U", self.open_id_upload)
        sc("Ctrl+Shift+A", lambda: self._with_loaded(self.apply_to_all), "Apply the last setting to all")
        sc("Ctrl+Shift+Left", lambda: self.move_page(-1), "Page earlier")
        sc("Ctrl+Shift+Right", lambda: self.move_page(1), "Page later")
        sc("Ctrl+Shift+E", self.save_all_pdf, "All pages as one PDF")
        # tools (single letters, like in a picture editor): the toast of the tool says the letter
        for tool, key in TOOL_KEYS.items():                      # every tool has a key (Ctrl+T = Transform is registered above)
            if tool != "transform":
                sc(key, cur(lambda c, t=tool: c.choose_tool(t)))
        sc("T", cur(lambda c: c.add_text_layer()), "Text box")
        sc("Alt+X", cur(lambda c: c.crop_to_selection()), "Crop to the selection shape")
        # auto crop, compare, real-quality preview, upscale, panel
        sc("A", cur(lambda c: c.auto_crop()), "Auto crop (find the page, then fix the corners)")
        sc("Q", cur(lambda c: c.compare()), "Compare with the original")
        sc("Shift+Q", cur(lambda c: c._cmp_mode()), "Compare: slider / side by side")
        sc("F", cur(lambda c: c.preview_full()), "Real-quality preview")
        sc("U", cur(lambda c: c.upscale()), "Upscale")
        sc("Ctrl+Alt+I", cur(lambda c: c.resize_dialog()), "Resize (exact size in px / mm / cm / inch)")
        sc("Ctrl+B", cur(lambda c: c.toggle_panel()), "Show / hide the side panel")
        # layer order (which overlay / text box is above which)
        sc("Ctrl+Alt+Up", cur(lambda c: c.order_selected(1)), "Layer up")
        sc("Ctrl+Alt+Down", cur(lambda c: c.order_selected(-1)), "Layer down")
        sc("Ctrl+Alt+Shift+Up", cur(lambda c: c.order_selected(1, True)), "Layer to front")
        sc("Ctrl+Alt+Shift+Down", cur(lambda c: c.order_selected(-1, True)), "Layer to back")
        # zoom
        sc("Ctrl+Shift+N", self.open_scan)
        sc("Ctrl+0", cur(lambda c: c.canvas.fit()), "Fit to window")
        sc("Ctrl+1", cur(lambda c: c.canvas.zoom_to(1.0 / max(c.scale, 1e-6))), "Actual size")
        sc("Ctrl+=", cur(lambda c: c.canvas.zoom_by(1.25)), "Zoom in")
        sc("Ctrl++", cur(lambda c: c.canvas.zoom_by(1.25)), "Zoom in")
        sc("Ctrl+-", cur(lambda c: c.canvas.zoom_by(0.8)), "Zoom out")

    def _escape(self):
        """Esc = back one step, always the same order: a text field -> compare / preview -> a pending tool (crop, erase,
        transform) -> any other tool -> the selection -> the single-picture view -> the thumbnail selection."""
        fw = QApplication.focusWidget()
        if isinstance(fw, (QLineEdit, QAbstractSpinBox)):
            fw.clearFocus()
            return
        if self.runner.busy:
            return
        c = self.carousel.current()
        if c is None:
            return
        if getattr(c, "_cmp", None) is not None:
            c.compare()
            return self._key_chip("Escape", "Compare closed")
        if getattr(c, "_fq", None) is not None:
            c.preview_full()
            return self._key_chip("Escape", "Preview closed")
        if c._tool != "view":
            c.cancel_pending()
            if c._tool != "view":
                c._go_move()
            return self._key_chip("Escape", "Back to Hand")
        if c.sel is not None:
            c.deselect()
            return self._key_chip("Escape", "Deselected")
        if getattr(c, "ctx", None) is not None:
            c.leave_layer()
            return self._key_chip("Escape", "Back to the page")
        if self.strip.selectedItems():
            self.strip.clearSelection()

    def _with_current(self, fn):
        c = self.carousel.current()
        if c is not None and not self.runner.busy:
            fn(c)

    def _job_changed(self, busy, frac, text):
        """A slow job is running: show progress, keep the window alive but lock the pictures."""
        self.carousel.setEnabled(not busy)
        self.progress.setVisible(busy)
        if busy:
            if frac < 0:
                self.progress.setRange(0, 0)
            else:
                self.progress.setRange(0, 1000)
                self.progress.setValue(int(frac * 1000))
            self._job_text = text
            self.lblStatus.setText(text)
        elif self.lblStatus.text() == getattr(self, "_job_text", None):
            self.lblStatus.setText("")                  # the work is finished: remove "Selecting" etc.

    def _busy(self):
        if self.runner.heavy_busy:
            self.say("Please wait until the current work is finished.")
            return True
        return False

    # ------------------------------------------------------------ layout that follows the window / screen
    def resizeEvent(self, e):
        super().resizeEvent(e)
        self._fit_layout()

    def _thumb_px_for(self, h):
        return int(round((44 if h < 560 else 56 if h < 720 else 64 if h < 1000 else 80) * self._ui_scale))

    def _fit_layout(self):
        """The window follows its size (split screen, multitasking): the top bar, the bottom bar, the thumbnails and the
        empty page shrink step by step.  Nothing is cut off or pushed out; less used buttons move into the ... menu."""
        if not hasattr(self, "btnMore") or not hasattr(self, "strip"):
            return
        w, h = self.width(), self.height()
        # tighter buttons / smaller text in a small window (with a little hysteresis, so it never flickers)
        want = (w < 800 or h < 640) if not self._compact_style else not (w >= 860 and h >= 700)
        if want != self._compact_style:
            self._compact_style = want
            QTimer.singleShot(0, self._restyle)
        self._refresh_dir()
        self._fit_header(w)
        self._fit_bar(w)
        # the empty page (drop zone)
        small = h < 560 or w < 600
        self._empty_lay.setContentsMargins(*((14, 10, 14, 10) if small else (60, 40, 60, 40)))
        self._empty_ico.setVisible(h >= 520)
        self._empty_sub.setVisible(h >= 400)
        if self._phone_dlg is not None and self._phone_dlg.isVisible():
            self._phone_dlg.reposition()
        # thumbnails: smaller when the window is low; a very low window keeps only the arrows + counter
        self.strip.setVisible(h >= 470)
        px = self._thumb_px_for(h)
        if px != self._thumb_px:
            self._thumb_px = px
            self._apply_thumb_size()

    def _fit_header(self, w):
        """Top bar: the first of these steps that fits the width is used (measured, not guessed)."""
        lay = self.hdrLayout
        small = w < 700
        lay.setContentsMargins(*((6, 4, 6, 4) if small else (12, 6, 12, 6)))
        lay.setSpacing(2 if small else 4)

        words = ((self.btnBlank, "Blank"), (self.btnScan, "Scan"), (self.btnPhone, "Phone"), (self.btnIdFile, "ID card"), (self.btnApplyAll, "Apply to all"))
        for b_, word in words:                              # a word next to each icon - only if the whole bar still fits
            _lb(b_, word)
        for b_ in (self.lblBrand, self.btnFolder, self.btnOpenDir, self.btnClear, self.btnApplyAll, self.btnPhone, self.btnIdFile, self.lblLogo):
            b_.setVisible(True)
        self.btnMore.setVisible(False)
        lay.invalidate()
        if lay.sizeHint().width() > w:
            for b_, word in words:
                _lb(b_, "")

        def step(k):
            self.lblBrand.setVisible(k < 1)
            self.btnFolder.setVisible(k < 2)                # folder name goes first, its icon-buttons stay in the ... menu
            self.btnHelp.setVisible(k < 5)
            more = k >= 3                                   # open-folder, clear, apply-to-all, phone ... go into the ... menu
            for b in (self.btnOpenDir, self.btnClear, self.btnApplyAll):
                b.setVisible(not more)
            self.btnPhone.setVisible(k < 4)
            self.btnIdFile.setVisible(k < 4)
            self._sepA.setVisible(not more)
            self.btnMore.setVisible(k >= 2)
            self.lblLogo.setVisible(k < 4)
            self.btnChoose.setText("Add" if k < 3 else "")
        for k in range(6):
            step(k)
            lay.invalidate()
            if lay.sizeHint().width() <= w:
                break

    def _fit_bar(self, w):
        """Bottom bar (thumbnails, arrows, counter, status) in a narrow window."""
        tight = w < 760
        bl = self.barLayout
        bl.setContentsMargins(*((6, 4, 6, 4) if tight else (12, 8, 12, 8)))
        bl.setSpacing(4 if tight else 8)
        self.progress.setFixedWidth(80 if tight else 130)
        self.lblCount.setMinimumWidth(0 if tight else 96)
        self.lblStatus.setMaximumWidth(min(420, max(60, int(w * 0.3))))
        self.btnPageL.setVisible(w >= 560)
        self.btnPageR.setVisible(w >= 560)

    def _restyle(self):
        """Tighter / normal style sheet after the window became small / big again."""
        # Only the top bar and the bottom bar get the tighter style.  Setting the style sheet of the WHOLE application here
        # made Qt re-style every button and slider of every open picture (seconds of freeze each time the window went
        # between small and full screen).  The pictures adapt to a small window by themselves (Card._fit_card).
        css = scaled_qss(self._ui_scale, True) if self._compact_style else ""
        self.setUpdatesEnabled(False)
        try:
            for lay in (self.hdrLayout, self.barLayout):
                w = lay.parentWidget()
                if w is not None and w.styleSheet() != css:
                    w.setStyleSheet(css)
        finally:
            self.setUpdatesEnabled(True)
        self._fit_layout()

    def _thumb_hint(self):
        return QSize(self._thumb_px + 32, self._thumb_px + 26)

    def _apply_thumb_size(self):
        px = self._thumb_px
        self.strip.setIconSize(QSize(px, px))
        hint = self._thumb_hint()
        self.strip.setFixedHeight(hint.height() + 16)
        for r in range(self.strip.count()):
            self.strip.item(r).setSizeHint(hint)
        for c in getattr(self.carousel, "cards", []):
            it = self.items.get(c.uid)
            if it is not None:
                it.setText(self._label(c))

    def _apply_quality(self, level, say=True):
        """How big the working copy on the screen is.  Bigger = sharper when zoomed in (a little slower on old computers)."""
        n = core.quality_preview_max(level, self._screen_long)
        core.set_preview_max(n)
        if say:
            self.say("Picture detail set. It is used for pictures opened from now on (up to %d px on the long side)." % n)

    def _apply_upscale(self, v, say=True):
        """Settings > Upscale step: how much bigger the picture gets with one click on Upscale."""
        try:
            f = float(v)
        except (TypeError, ValueError):
            f = 1.5
        Card.UPSCALE_STEP = min(4.0, max(1.1, f))
        if say:
            self.say("Every click on Upscale now makes the picture x %g bigger." % Card.UPSCALE_STEP)

    def _apply_ui_size(self, mode, say=True):
        """Text / button size: automatic = from the screen (small laptop screens a bit smaller, 4K a bit larger)."""
        scr = QApplication.primaryScreen()
        geo = scr.availableGeometry() if scr is not None else QRect(0, 0, 1366, 768)
        if mode == "auto":
            f = 0.92 if geo.height() < 800 else (1.2 if geo.width() >= 2500 else 1.0)
        else:
            f = {"small": 0.9, "normal": 1.0, "large": 1.15, "xl": 1.3}.get(mode, 1.0)
        self._ui_scale = f
        QApplication.instance().setStyleSheet(scaled_qss(f, False))
        if hasattr(self, "hdrLayout"):
            self._restyle()
        if hasattr(self, "strip"):
            px = self._thumb_px_for(self.height())
            if px != getattr(self, "_thumb_px", None) or getattr(self, "_thumb_n", -1) != self.strip.count():
                self._thumb_px = px                      # only when the size really changed (not on every resize step)
                self._thumb_n = self.strip.count()
                self._apply_thumb_size()
        if say:
            self.say("Interface size changed.")

    # ------------------------------------------------------------ show/hide
    def showEvent(self, e):
        super().showEvent(e)
        self._wake()

    def changeEvent(self, e):
        super().changeEvent(e)
        if e.type() == QEvent.Type.WindowStateChange and not self.isMinimized():
            self._wake()

    def show_front(self):
        self._wake()
        was_hidden = (not self.isVisible()) or self.isMinimized()
        if self.isMinimized():
            self.showNormal()
        self.show()
        self.raise_()
        self.activateWindow()
        if was_hidden and hasattr(self, "updater"):
            self.updater.on_shown()                      # an update is waiting: the question comes again

    def closeEvent(self, e):
        if self.quitting:
            e.accept()
            return
        if self.tray is None:
            e.ignore()
            self.quit_app()
            return
        e.ignore()
        self.hide()
        if not self.settings.value("tray_tip", False, type=bool):
            self.settings.setValue("tray_tip", True)
            self.tray.showMessage("Image Fixer is still running",
                                  "It stays in the tray. Right-click the tray icon > Exit to close it.",
                                  make_icon(), 5000)

    def quit_app(self):
        n = sum(1 for c in self.carousel.cards if c.is_unsaved())
        if n:
            ans = QMessageBox.question(self, "Exit", "%d edited picture(s) are not saved. Exit anyway?" % n,
                                       QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No)
            if ans != QMessageBox.StandardButton.Yes:
                return
        self.quitting = True
        for c in list(self.carousel.cards):                    # the temporary copies (edited files for drag / copy / print) go away
            c.dispose()
        core.purge_dir(EXPORT_DIR)
        core.purge_dir(core.ORIG_DIR)
        if self.phone_tunnel is not None:
            self.phone_tunnel.stop()
        if self.phone is not None:
            self.phone.stop()
        self.settings.setValue("geometry", self.saveGeometry())
        if self.tray is not None:
            self.tray.hide()
        try:
            import printweb
            printweb.shutdown()                                # the print screen's web engine is closed properly first
        except Exception:
            pass
        try:
            self.settings.sync()                               # settings are on disk before anything below can end the process
            import threading
            t = threading.Timer(10, lambda: os._exit(0))       # if the shut down hangs for any reason, the process still ends
            t.daemon = True
            t.start()
        except Exception:
            pass
        QApplication.quit()

    # --------------------------------------------------------------- adding
    def dragEnterEvent(self, e):
        md = e.mimeData()
        if md.hasUrls() or md.hasImage():
            e.acceptProposedAction()
            self.drop.present()

    def dragLeaveEvent(self, e):
        self.drop.dismiss()
        super().dragLeaveEvent(e)

    def dropEvent(self, e):
        self.drop.dismiss()
        md = e.mimeData()
        paths = [u.toLocalFile() for u in md.urls() if u.isLocalFile()] if md.hasUrls() else []
        if paths:
            self._incoming(paths, "file")
        elif self._take_pdf_data(md):
            pass
        elif md.hasImage():
            self._add_qimage(md.imageData())
        e.acceptProposedAction()

    def _start_menu(self, global_pt):
        """Right click on the empty start screen: paste, add, scan ... (the same things as the buttons)."""
        cb = QApplication.clipboard().mimeData()
        has = bool(cb is not None and (cb.hasImage() or cb.hasUrls() or cb.hasFormat("application/pdf")))
        m = QMenu(self)
        a_paste = m.addAction("Paste picture\tCtrl+V")
        a_paste.setEnabled(has)
        m.addSeparator()
        items = ((m.addAction("Add pictures...\tCtrl+O"), self.choose_files), (m.addAction("ID card...\tCtrl+Shift+U"), self.open_id_upload),
                 (m.addAction("Scan...\tCtrl+Shift+N"), self.open_scan), (m.addAction("Add from phone...\tCtrl+Shift+P"), self.open_phone),
                 (m.addAction("New blank page...\tCtrl+N"), self.open_blank))
        act = m.exec(global_pt)
        if act is a_paste:
            self.paste()
            return
        for a_, fn in items:
            if act is a_:
                fn()
                return

    def paste(self):
        cb = QApplication.clipboard()
        md = cb.mimeData()
        if md is None:
            return
        if md.hasUrls():
            paths = [u.toLocalFile() for u in md.urls() if u.isLocalFile()]
            if paths:
                self._incoming(paths, "file")
                return
        if self._take_pdf_data(md):
            return
        if md.hasImage():
            self._add_qimage(cb.image())
            return
        self.say("Nothing to paste. Copy picture or PDF files in Explorer first.")

    def _take_pdf_data(self, md):
        """A PDF that arrives as data (not as a file): written to a temporary file and opened like any PDF."""
        if not md.hasFormat("application/pdf"):
            return False
        data = bytes(md.data("application/pdf"))
        if not data.startswith(b"%PDF"):
            return False
        self._paste_n += 1
        p = os.path.join(self.tmp, "pasted_%s_%d.pdf" % (time.strftime("%H%M%S"), self._paste_n))
        with open(p, "wb") as f:
            f.write(data)
        self._incoming([p], "paste")
        return True

    def _add_qimage(self, img):
        if img is None or not isinstance(img, QImage) or img.isNull():
            return
        self._paste_n += 1
        p = os.path.join(self.tmp, "pasted_%s_%d.png" % (time.strftime("%H%M%S"), self._paste_n))
        if img.save(p, "PNG"):
            self._incoming([p], "paste")

    def choose_files(self):
        start = self.settings.value("last_dir", "", type=str)
        files, _ = QFileDialog.getOpenFileNames(self, "Choose pictures", start, FILTER)
        if files:
            self.settings.setValue("last_dir", os.path.dirname(files[0]))
            self.add_files(files)

    def _expand(self, paths):
        out = []
        for p in paths:
            if os.path.isdir(p):
                try:
                    for n in sorted(os.listdir(p)):
                        fp = os.path.join(p, n)
                        if os.path.isfile(fp):
                            out.append(fp)
                except OSError:
                    pass
            else:
                out.append(p)
        ok = core.IMG_EXT | {core.PDF_EXT}
        return [p for p in out if os.path.isfile(p) and os.path.splitext(p)[1].lower() in ok]

    def _open_pdfs(self, pdfs, then):
        """PDF -> pictures, like Photoshop: every page becomes its own picture (its own card).  The pages are drawn in a
        worker thread; then(list of png paths) is called when they are ready."""
        for pdf in pdfs:
            self._pdf_n += 1
            out_dir = os.path.join(self.tmp, "pdf%d" % self._pdf_n)
            name = os.path.basename(pdf)

            def work(progress, pdf=pdf, out_dir=out_dir):
                pages = core.pdf_to_pictures(pdf, out_dir, progress)
                copy = os.path.join(out_dir, "source.pdf")       # kept for printing untouched pages as real text
                shutil.copyfile(pdf, copy)
                for i, p in enumerate(pages):
                    self._pdf_src[p] = (copy, i, os.path.getmtime(p))
                return pages

            def done(pages, name=name):
                self.say("%s: %d page(s) opened as pictures." % (name, len(pages)))
                then(pages)

            def fail(msg, name=name):
                QMessageBox.warning(self, "PDF", "Could not open %s:\n%s" % (name, msg.splitlines()[0]))
            self.runner.run("Opening " + name, work, done, fail, light=True)

    def add_files(self, paths):
        paths = self._expand(paths)
        pdfs = [p for p in paths if core.is_pdf(p)]
        if pdfs:
            def pages_ready(pages):
                for p in pages:
                    self._origin[p] = "pdf"
                self.add_files(pages)
            self._open_pdfs(pdfs, pages_ready)
            paths = [p for p in paths if not core.is_pdf(p)]
            if not paths:
                return
        have = {c.path for c in self.carousel.cards} | set(self._add_queue)
        files = []
        for p in paths:
            if p not in have:
                have.add(p)
                files.append(p)
        if not files:
            self.say("No new pictures found.")
            return
        self._add_queue.extend(files)
        self._add_total += len(files)
        if not self._adding:
            self._adding = True
            self._add_first = None
            self.stack.setCurrentIndex(1)
            QTimer.singleShot(0, self._add_tick)

    def _add_tick(self):
        """Makes the cards a few at a time (about 30 ms of work, then the window may repaint and react)."""
        t0 = time.monotonic()
        while self._add_queue and (time.monotonic() - t0) < 0.03:
            first = self._add_first is None
            if first:
                self._add_first = len(self.carousel.cards)
            self._add_one(self._add_queue.pop(0))
            self._add_done += 1
            if first:                                                      # the first new picture opens at once
                self.carousel.go_to(self._add_first, animate=False)
                self._current_changed(self.carousel.index)
        if self._add_total > 6:                                             # a long list: show how far it is
            self.progress.setVisible(True)
            self.progress.setRange(0, max(1, self._add_total))
            self.progress.setValue(self._add_done)
            self.lblStatus.setText("Adding pictures  %d / %d" % (self._add_done, self._add_total))
        self._refresh_counts()
        if self._add_queue:
            QTimer.singleShot(15, self._add_tick)            # a real gap: clicks, repaints and the progress bar get their turn
            return
        n = self._add_total
        self._adding = False
        self._add_total = self._add_done = 0
        if not self.runner.busy:
            self.progress.setVisible(False)
        if self._add_first is not None and self.carousel.cards:
            self._current_changed(self.carousel.index)
        self.say("Added %d picture(s)." % n)
        self._refresh_counts()

    def _add_one(self, path):
        c = Card(path)
        install_ripples(c)                                              # the soft wave on this picture's buttons
        c.origin = self._origin.pop(path, "paste" if path.startswith(self.tmp) else "file")
        c.runner = self.runner
        c.editedChanged.connect(self._card_edited)
        c.removeRequested.connect(self.remove_card)
        c.copyRequested.connect(lambda card: self.copy_cards([card]))
        c.printRequested.connect(lambda card: self.print_cards([card]))
        c.pasteRequested.connect(self.paste)
        c.saveRequested.connect(self.save_card)
        c.saveAsRequested.connect(self.save_card_as)
        c.saveAllRequested.connect(self.save_all)
        c.pdfAllRequested.connect(self.save_all_pdf)
        c.applyAllRequested.connect(self.apply_to_all)
        c.applyTabRequested.connect(self.apply_tab_to_all)
        c.message.connect(self.say)
        self.carousel.add_card(c)
        it = QListWidgetItem(self._label(c))
        it.setSizeHint(self._thumb_hint())
        it.setToolTip(path + "\n(drag it out to take the picture to another program)")
        it.setData(Qt.ItemDataRole.UserRole, c.uid)
        it.setTextAlignment(Qt.AlignmentFlag.AlignHCenter)
        self._sync = True
        self.strip.addItem(it)
        self._sync = False
        self.items[c.uid] = it
        QThreadPool.globalInstance().start(ThumbJob(c.uid, path, self.thumbs))

    def _thumb_done(self, uid, img):
        it = self.items.get(uid)
        if it is not None:
            it.setIcon(QIcon(QPixmap.fromImage(img)))

    def _label(self, c):
        mark = ""
        if c.is_edited():
            mark = "\u25cf " if c.is_unsaved() else "\u2713 "
        fm = QFontMetrics(self.font())
        return mark + fm.elidedText(c.name, Qt.TextElideMode.ElideMiddle, self._thumb_px + 20)

    # ------------------------------------------------------------ navigation
    def _strip_selection(self):
        """One thumbnail selected = show that picture.  Several (Ctrl / Shift) = just a selection, nothing slides."""
        if self._sync:
            return
        rows = [self.strip.row(i) for i in self.strip.selectedItems()]
        if len(rows) == 1:
            self.carousel.go_to(rows[0])
        self._refresh_counts()

    def _current_changed(self, i):
        prev = self._sync
        self._sync = True
        if 0 <= i < self.strip.count():
            self.strip.setCurrentRow(i, QItemSelectionModel.SelectionFlag.ClearAndSelect)   # just this one is selected
            self.strip.scrollToItem(self.strip.item(i))
        self._sync = prev
        self._refresh_counts()

    def _refresh_counts(self):
        n = len(self.carousel.cards) if hasattr(self, "carousel") else 0
        i = self.carousel.index if n else 0
        sel = len(self.strip.selectedItems()) if hasattr(self, "strip") and n else 0
        if n and sel > 1:
            self.lblCount.setText("%d selected  (%d)" % (sel, n))
        else:
            self.lblCount.setText("%d / %d" % (i + 1, n) if n else "")
        self.btnPrev.setEnabled(n > 1 and i > 0)
        self.btnNext.setEnabled(n > 1 and i < n - 1)
        label = "Save all (%d)" % n if n else "Save all"
        if hasattr(self, "actSaveAll"):                       # the Save v menu in the top bar
            self.actSaveAll.setText("Save all (%d)..." % n if n else "Save all...")
            self.actSaveAll.setEnabled(n > 0)
            self.actPdfAll.setEnabled(n > 0)
            for w in (self.btnSave, self.btnSaveMore):
                w.setEnabled(n > 0)
            self.btnApplyAll.setEnabled(n > 1)
        if (label, n) != getattr(self, "_saveall_key", None):
            self._saveall_key = (label, n)
            for c in (self.carousel.cards if n else []):      # (was done for EVERY picture on every call: slow with many)
                c.btnSaveAll.setText(label)
                c.btnSaveAll.setEnabled(n > 0)
        self.btnClear.setEnabled(n > 0)
        self.btnPageL.setEnabled(n > 1 and i > 0)
        self.btnPageR.setEnabled(n > 1 and i < n - 1)
        if n == 0:
            self.stack.setCurrentIndex(0)

    def _pre_export(self):
        """Print program chosen + the picture was edited and then left alone: its file is made now (background thread), so
        Ctrl+P only has to start the program."""
        try:
            if self._hibernating or self.quitting or self.runner.busy:
                return
            if self._print_mode() != "external" or not self.settings.value("print_exe", "", type=str):
                return                                       # only the "other program" way needs the file made beforehand
            c = self.carousel.current()
            if c is not None and c._loaded and not c._dead and c.is_edited() and c.export_ready() is None:
                c.prepare_export()
        except Exception:
            pass

    def _card_edited(self, c):
        self._pre_timer.start()
        it = self.items.get(c.uid)
        if it is not None:
            it.setText(self._label(c))
        self._refresh_counts()

    def say(self, text):
        self.lblStatus.setText(text)
        QTimer.singleShot(9000, lambda t=text: self.lblStatus.setText("") if self.lblStatus.text() == t else None)

    # ------------------------------------------------- apply to all / drag out
    def apply_to_all(self, card):
        others = [c for c in self.carousel.cards if c is not card]
        if not others:
            self.say("There is no other picture yet.")
            return
        act = card.last_action
        if act is None:
            self.say("Change a setting first (a slider, shadow removal ...). Then this button copies that one setting.")
            return
        for c in others:
            c.apply_action(act)
        self._refresh_counts()
        self.say("Last setting (%s) applied to %d other picture(s). Crop, erase and other edits were not touched."
                 % (act["label"], len(others)))

    def apply_tab_to_all(self, card, tab):
        """The 'Apply ... to all pictures' button of a tab (Adjust / Color / Shadow / Text): copies every setting of that tab."""
        others = [c for c in self.carousel.cards if c is not card]
        if not others:
            self.say("There is no other picture yet.")
            return
        act = card.tab_action(tab)
        for c in others:
            c.apply_action(act)
        self._refresh_counts()
        self.say("All %s settings applied to %d other picture(s). Crop, erase and other edits were not touched."
                 % (act["label"], len(others)))

    def _card(self, uid):
        for c in self.carousel.cards:
            if c.uid == uid:
                return c
        return None

    def _prepare_for(self, uid):
        c = self._card(uid)
        if c is not None and not self.runner.busy:
            c.prepare_export()

    def _mime_for(self, uids):
        """The files of one or several pictures (with their edits) for a drag."""
        if isinstance(uids, str):
            uids = [uids]
        cards = [c for c in (self._card(u) for u in uids) if c is not None]
        if not cards:
            return None
        QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
        try:
            urls = []
            for c in cards:
                path = c.make_mime(with_image=False)[1]       # the file was prepared in the background while pointing
                urls.append(QUrl.fromLocalFile(path))
        finally:
            QApplication.restoreOverrideCursor()
        md = QMimeData()
        md.setUrls(urls)
        return md

    # ------------------------------------------------------------ duplicate (thumbnail right-click)
    def duplicate_by_uids(self, uids):
        """Right-click > Duplicate: a copy of the picture AS IT LOOKS NOW (edits included) is added right behind it.
        The copy is a new picture of its own, edit it freely; the original is not touched."""
        cards = [c for c in dict.fromkeys(self._card(x) for x in uids) if c is not None]
        if not cards or self._busy():
            return
        jobs = []
        for c in cards:
            stem = os.path.splitext(c.name)[0] + " copy"
            jobs.append((c, c.render_source(), core.unique_path(self.tmp, stem, ".png")))

        def work(progress):
            for i, (c, src, path) in enumerate(jobs):
                progress(i / len(jobs), "%d / %d" % (i + 1, len(jobs)))
                core.save_image(src(), path, src=c.path)
            return [p for _, _, p in jobs]

        def done(paths):
            added = 0
            for (c, _, _), p in zip(jobs, paths):
                if c not in self.carousel.cards or not os.path.isfile(p):
                    continue
                self._add_one(p)
                new = self.carousel.cards[-1]
                self.carousel.move_after(new, c)                    # right behind the original, in the cards ...
                j = self.carousel.cards.index(new)
                self._sync = True
                it = self.strip.takeItem(self.strip.count() - 1)
                self.strip.insertItem(j, it)                        # ... and in the thumbnails
                self._sync = False
                added += 1
            self._current_changed(self.carousel.index)
            self.say("Duplicated %d picture(s): the copy is right behind the original." % added if added else "Nothing was duplicated.")
        self.runner.run("Duplicating " + (cards[0].name if len(cards) == 1 else "%d pictures" % len(cards)), work, done,
                        lambda msg: self.say("Could not duplicate: " + msg.splitlines()[0]))

    # ------------------------------------------------------------ print program (Ctrl+P) + sleeping
    def _build_print_menu(self, menu):
        sub = menu.addMenu("Print  (Ctrl+P)")
        self.actPrintNow = QAction("", self)
        self.actPrintNow.setEnabled(False)
        sub.addAction(self.actPrintNow)
        grp = QActionGroup(self)
        grp.setExclusive(True)
        self._print_mode_acts = {}
        for mode, text in (("builtin", "Image Fixer's own print screen  (preview, page numbers, pages per sheet, Transform)"),
                           ("external", "Another program (.exe)"),
                           ("windows", "The normal Windows print window")):
            a = QAction(text, self)
            a.setCheckable(True)
            a.triggered.connect(lambda _=False, m=mode: self._set_print_mode(m))
            grp.addAction(a)
            sub.addAction(a)
            self._print_mode_acts[mode] = a
        sub.addSeparator()
        a = QAction("Choose the other program (.exe)...", self)
        a.triggered.connect(self.choose_print_exe)
        sub.addAction(a)
        sub.addSeparator()
        self.actPrintSleep = QAction("Other program only: after opening it go to the tray and sleep (saves RAM and power)", self)
        self.actPrintSleep.setCheckable(True)
        self.actPrintSleep.setChecked(self.settings.value("print_sleep", True, type=bool))
        self.actPrintSleep.setToolTip("Image Fixer hides in the tray and gives back memory. Your pictures and edits are kept; "
                                      "click the tray icon to continue. Nothing is deleted until you remove a picture or exit.")
        self.actPrintSleep.toggled.connect(lambda on: self.settings.setValue("print_sleep", on))
        sub.addAction(self.actPrintSleep)
        sub.addSeparator()
        self.actPrintWarm = QAction("Open the print screen faster (keeps it ready in the background, uses a little more memory)", self)
        self.actPrintWarm.setCheckable(True)
        self.actPrintWarm.setChecked(self.settings.value("print_prewarm", True, type=bool))
        self.actPrintWarm.toggled.connect(lambda on: self.settings.setValue("print_prewarm", on))
        sub.addAction(self.actPrintWarm)
        sub.aboutToShow.connect(self._refresh_print_menu)
        self._refresh_print_menu()

    def _prewarm_print(self):
        """Shortly after start: get the print screen ready in the background so Ctrl+P opens it at once."""
        try:
            if self.quitting or self._print_mode() != "builtin":
                return
            import printweb
            printweb.prewarm(self, self.settings, engine=self.settings.value("print_prewarm", True, type=bool))
        except Exception:
            pass

    def _print_mode(self):
        """'builtin' (Image Fixer's own print screen), 'external' (the chosen .exe) or 'windows' (the normal print window).
        Not chosen yet: the program that was chosen before keeps working, otherwise the own print screen."""
        m = self.settings.value("print_mode", "", type=str)
        if m in ("builtin", "external", "windows"):
            return m
        return "external" if self.settings.value("print_exe", "", type=str) else "builtin"

    def _set_print_mode(self, mode):
        if mode == "external" and not self.settings.value("print_exe", "", type=str):
            self.choose_print_exe()                      # nothing to open yet: ask for the program first
            return
        self.settings.setValue("print_mode", mode)
        self._refresh_print_menu()
        self.say({"builtin": "Ctrl+P now opens Image Fixer's own print screen.",
                  "external": "Ctrl+P now opens the pictures in the other print program.",
                  "windows": "Ctrl+P now opens the normal Windows print window."}[mode])

    def _refresh_print_menu(self):
        exe = self.settings.value("print_exe", "", type=str)
        mode = self._print_mode()
        names = {"builtin": "Image Fixer's own print screen", "windows": "the normal Windows print window",
                 "external": (extprint.program_name(exe) or exe) if exe else "another program"}
        self.actPrintNow.setText("Now: " + names[mode])
        for m, a in getattr(self, "_print_mode_acts", {}).items():
            a.setChecked(m == mode)
        self.actPrintSleep.setEnabled(mode == "external")

    def choose_print_exe(self):
        start = self.settings.value("print_exe", "", type=str) or os.environ.get("ProgramFiles", "")
        path, _ = QFileDialog.getOpenFileName(self, "Choose the program that should open the pictures for printing", start,
                                              "Programs (*.exe *.bat *.cmd *.com);;All files (*)")
        if not path:
            return
        self.settings.setValue("print_exe", os.path.normpath(path))
        self.settings.setValue("print_mode", "external")
        self._refresh_print_menu()
        self.say("Ctrl+P now opens the pictures in " + (extprint.program_name(path) or path) + ".")

    def clear_print_exe(self):
        self._set_print_mode("windows")

    def print_targets(self):
        """Ctrl+P: two or more selected thumbnails = all of them; otherwise only the picture that is being worked on."""
        sel = [c for c in (self._card(x) for x in self.strip.uids()) if c is not None]
        if len(sel) >= 2:
            return sel
        c = self.carousel.current()
        return [c] if c is not None else []

    def _print_external(self, cards, exe):
        """Opens the pictures (full resolution, edits included, nothing is saved) in the chosen print program."""
        if not os.path.isfile(exe):
            self.say("The print program was not found. Choose it again in Settings > Print program.")
            return
        self.say("Opening in %s ..." % (extprint.program_name(exe) or "the print program"))

        def finish(files):
            err = extprint.launch(exe, files)
            if err:
                self.say(err)
                return
            name = extprint.program_name(exe) or exe
            self.say("Opened %d picture(s) in %s." % (len([f for f in files if f]), name))
            if self.settings.value("print_sleep", True, type=bool):
                extprint.cpu_load()                          # starting point for the "is the PC calm?" check
                QTimer.singleShot(1000, self._sleep_when_ready)   # not at once: the print program is starting and needs the disk / CPU
        self._export_for_print(cards, extprint.program_name(exe) or "the print program", finish)

    def _export_for_print(self, cards, label, finish):
        """Makes the picture files (full resolution, all edits, nothing is saved in the user's folders) and then calls
        finish(files) - one path per card, in the same order.  Used by the other print program and by the print screen."""
        made, todo = {}, []
        for c in cards:
            p = c.export_ready()                             # untouched = its own file; edited = the file made before
            if p and os.path.isfile(p):
                made[c.uid] = p
            else:
                stem, ext = c.out_name()
                todo.append((c, c.render_source(), export_path(stem, ext), c._ver if c._loaded else None))

        if not todo:
            finish([made.get(c.uid) for c in cards])
            return

        def work(progress):
            # Rendering the next picture and packing (zlib, no GIL) the previous one run at the same time; at most 2
            # big pictures are in memory at once.  The files are exactly the same (lossless) as before.
            from concurrent.futures import ThreadPoolExecutor

            def write(img, path, srcp):
                try:
                    core.save_image(img, path, src=srcp, fast=True)
                finally:
                    del img
            pending = []
            with ThreadPoolExecutor(max_workers=2) as pool:
                for i, (c, src, path, ver) in enumerate(todo):
                    progress(i / len(todo), "%d / %d" % (i + 1, len(todo)))
                    while len(pending) >= 2:
                        pending.pop(0).result()
                    pending.append(pool.submit(write, src(), path, c.path))
                for f in pending:
                    f.result()
            return True

        def done(_):
            for c, _src, path, ver in todo:
                made[c.uid] = path
                if ver is not None and c._loaded and c._ver == ver:
                    c.set_export(ver, path)                  # the next print / drag reuses this file
            finish([made.get(c.uid) for c in cards])
        self.runner.run("Preparing %d picture(s) for %s" % (len(cards), label),
                        work, done, lambda msg: self.say("Could not prepare the pictures: " + msg.splitlines()[0]))

    def _sleep_when_ready(self, waited=1000):
        """Sleep as soon as the print program is open and the PC is calm (usually 2-3 seconds), never in the middle of its
        start-up.  After 10 seconds it sleeps anyway."""
        if self._hibernating or self.quitting:
            return
        if waited >= 10000 or (extprint.other_app_in_front() and extprint.cpu_calm(0.4)):
            self.hibernate()
            return
        QTimer.singleShot(500, lambda: self._sleep_when_ready(waited + 500))

    def hibernate(self):
        """The print program is open: go to the tray and sleep.  Only what can be made again is dropped (old undo pictures
        go to the disk, caches, free memory); the pictures, the edits and the undo steps stay.
        The heavy parts (disk writes, giving memory back) wait for a calm PC, so the work never hangs."""
        if self._hibernating or self.quitting:
            return
        if self.runner.heavy_busy:                           # something is still being saved / made: try again soon
            QTimer.singleShot(2000, self.hibernate)
            return
        self._hibernating = True
        if self.tray is not None:
            self.hide()
            self.tray.setToolTip("Image Fixer is sleeping (your work is kept). Click to open it.")
        else:
            self.showMinimized()
        cards = list(self.carousel.cards)
        extprint.cpu_load()

        def trim(waits=0):                                   # memory is given back last, when the PC is quiet
            if not self._hibernating:
                return
            if waits < 30 and not extprint.cpu_calm(0.3):
                QTimer.singleShot(300, lambda: trim(waits + 1))
                return
            extprint.trim_memory()

        def step(i=0, waits=0):                              # one picture at a time, and only while the PC is calm
            if not self._hibernating:
                return
            if i >= len(cards):
                QTimer.singleShot(1500, trim)
                return
            if waits < 20 and not extprint.cpu_calm(0.6):
                QTimer.singleShot(300, lambda: step(i, waits + 1))
                return
            try:
                cards[i].hibernate()
            except Exception:
                pass
            QTimer.singleShot(150, lambda: step(i + 1))
        QTimer.singleShot(800, step)
        try:
            from PySide6.QtGui import QPixmapCache
            QPixmapCache.clear()
        except Exception:
            pass
        extprint.economy_mode(True)

    def _wake(self):
        if not self._hibernating:
            return
        self._hibernating = False
        extprint.economy_mode(False)
        if self.tray is not None:
            self.tray.setToolTip("Image Fixer  -  by " + AUTHOR)

    # ------------------------------------------------------------ print (with all edits; nothing is saved)
    def _print_builtin(self, cards):
        """Image Fixer's own print screen = the PC Print screen (printweb.py), with the selected pictures in its list
        (all edits included).  Returns False when no print screen is available."""
        try:
            import printweb                                   # the PC Print screen (same as the PrintMerged program)
        except Exception:                                     # no web engine in this build: the older Qt print screen
            printweb = None
        if printweb is not None:
            everything = [c for c in self.carousel.cards if c in cards]   # only the chosen pictures, in thumbnail order:
            for c in cards:                                       # the print screen numbers them 1, 2, 3 ... itself
                if c not in everything:
                    everything.append(c)
            chosen = {c.uid for c in cards}

            def show(files):
                files = [printweb.original_page(f, c, self._pdf_src) for f, c in zip(files, everything)]
                pairs = [(f, c) for f, c in zip(files, everything) if f and os.path.isfile(f)]
                ticked = {f for f, c in pairs if c.uid in chosen}
                if not ticked:
                    self.say("Nothing to print.")
                    return

                sel = [(f, c) for f, c in pairs if f in ticked]

                def go():
                    if not printweb.open_print_screen(self, self.settings, [f for f, _ in sel],
                                                      uids=[c.uid for _, c in sel],
                                                      live=[c.uid for c in self.carousel.cards]):
                        self._print_builtin_qt(cards)         # the print screen could not start: the older Qt one
                QTimer.singleShot(0, go)
            self._export_for_print(everything, "printing", show)
            return True
        return self._print_builtin_qt(cards)

    def _print_builtin_qt(self, cards):
        """The older Qt print screen (only used when the PC Print screen cannot be started)."""
        try:
            from printstudio import PrintStudio
        except ImportError:
            return False
        everything = list(self.carousel.cards)
        for c in cards:
            if c not in everything:
                everything.append(c)
        PrintStudio(self, self.settings, everything, {c.uid for c in cards}).exec()
        return True

    def print_cards(self, cards):
        cards = [c for c in cards if c is not None]
        if not cards or self._busy():
            return
        mode = self._print_mode()
        exe = self.settings.value("print_exe", "", type=str)
        if mode == "external" and exe:                    # the program the user chose in Settings > Print
            self._print_external(cards, exe)
            return
        if mode in ("builtin", "external"):               # own print screen (also when the chosen program is gone)
            if self._print_builtin(cards):
                return
        try:
            from PySide6.QtPrintSupport import QPrintDialog, QPrinter
        except ImportError:
            self.say("Printing is not available on this computer.")
            return
        printer = QPrinter(QPrinter.PrinterMode.HighResolution)
        dlg = QPrintDialog(printer, self)
        dlg.setWindowTitle("Print " + (cards[0].name if len(cards) == 1 else "%d pictures" % len(cards)))
        if dlg.exec() != QDialog.DialogCode.Accepted:
            return
        sources = [c.render_source() for c in cards]

        def work(progress):
            out = []
            for i, src in enumerate(sources):
                progress(i / len(sources), "%d / %d" % (i + 1, len(sources)))
                im = core.flatten(src())                      # a shaped page: the transparent outside prints as white paper
                out.append((im.width, im.height, im.tobytes()))
            return out

        def done(pages):
            p = QPainter(printer)
            for i, (w, h, data) in enumerate(pages):
                if i:
                    printer.newPage()
                img = QImage(data, w, h, 3 * w, QImage.Format.Format_RGB888)
                area = p.viewport()
                if (w > h) != (area.width() > area.height()):            # a wide picture on a tall page: turn it
                    img = img.transformed(QTransform().rotate(90))
                s = min(area.width() / img.width(), area.height() / img.height())
                tw, th = int(img.width() * s), int(img.height() * s)
                p.drawImage(QRect(area.x() + (area.width() - tw) // 2, area.y() + (area.height() - th) // 2, tw, th), img)
            p.end()
            self.say("Sent to the printer.")
        self.runner.run("Preparing the print", work, done, lambda msg: self.say("Could not print: " + msg.splitlines()[0]))

    # ------------------------------------------------------------ copy (one or many pictures)
    def copy_by_uids(self, uids):
        self.copy_cards([c for c in (self._card(u) for u in uids) if c is not None])

    @staticmethod
    def _fx(card):
        """The feedback layer of a card's picture, or None (card gone)."""
        try:
            return None if card is None or card._dead else card.canvas.fx
        except Exception:
            return None

    def copy_cards(self, cards):
        """Ctrl+C: the pictures (with their edits) go to the clipboard.  Rendering happens in a worker thread."""
        cards = [c for c in cards if c is not None]
        if not cards:
            return
        if self._busy():
            return
        entries = []
        for c in cards:
            p = c.export_ready()
            if p is not None:
                entries.append((c, p, None, None, None, None))
            else:
                stem, ext = c.out_name()
                entries.append((c, None, c.render_source(), stem, ext, c._ver))

        def work(progress):
            out = []
            for i, (c, p, src, stem, ext, ver) in enumerate(entries):
                progress(i / len(entries), "%d / %d" % (i + 1, len(entries)))
                if p is None:
                    p = export_path(stem, ext)
                    core.save_image(src(), p, src=c.path, fast=True)
                out.append(p)
            qimg = QImage(out[0]) if len(out) == 1 else None
            return out, qimg

        for c in cards:
            fx = self._fx(c)
            if fx is not None:
                fx.busy("copy", "Copying the picture\u2026")

        def done(r):
            paths, qimg = r
            md = QMimeData()
            md.setUrls([QUrl.fromLocalFile(p) for p in paths])
            if qimg is not None and not qimg.isNull():
                md.setImageData(qimg)
            CLIP_FILES.clear()
            CLIP_FILES.update(os.path.abspath(p) for p in paths)      # these files stay until the program is closed
            QApplication.clipboard().setMimeData(md)
            for (c, p, src, stem, ext, ver), path in zip(entries, paths):
                if p is None and not c._dead:
                    c.set_export(ver, path)
            self.say("Copied %d picture(s). Paste them anywhere with Ctrl+V." % len(paths))
            for c in cards:
                fx = self._fx(c)
                if fx is not None:
                    fx.done("copy", "Picture copied", "paste it anywhere with Ctrl+V")
                    fx.pulse("copy")

        def copy_failed(msg):
            for c in cards:
                fx = self._fx(c)
                if fx is not None:
                    fx.cancel_busy()
                    fx.fail("Could not copy", msg.splitlines()[0])
            self.say("Could not copy: " + msg.splitlines()[0])
        self.runner.run("Copying %d picture(s)" % len(entries) if len(entries) > 1 else "Copying " + cards[0].name,
                        work, done, copy_failed)

    # ------------------------------------------------------------ page order
    def move_page(self, d):
        if self._busy():
            return
        i = self.carousel.index
        j = i + d
        if not self.carousel.cards or not (0 <= j < len(self.carousel.cards)):
            return
        self.carousel.move_card(i, j)
        self._sync = True
        it = self.strip.takeItem(i)
        self.strip.insertItem(j, it)
        self._sync = False
        self._current_changed(j)
        self.say("Moved to position %d." % (j + 1))

    # ----------------------------------------------------------- removing
    def remove_card(self, c):
        self.remove_cards([c])

    def remove_by_uids(self, uids):
        self.remove_cards([c for c in (self._card(u) for u in uids) if c is not None])

    def remove_cards(self, cards):
        """Removes pictures from the list (the files on the disk are never touched).  One question at most, only when
        some of them have edits that are not saved."""
        cards = [c for c in dict.fromkeys(cards) if c in self.carousel.cards]
        if not cards or self._busy():
            return
        unsaved = [c for c in cards if c.is_unsaved()]
        if unsaved:
            if len(cards) == 1:
                msg = "This picture has edits that are not saved. Remove it anyway?"
            else:
                msg = "%d of the %d pictures have edits that are not saved. Remove them anyway?" % (len(unsaved), len(cards))
            ans = QMessageBox.question(self, "Remove", msg, QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No)
            if ans != QMessageBox.StandardButton.Yes:
                return
        rows = sorted(self.carousel.cards.index(c) for c in cards)
        self._sync = True
        self.strip.setUpdatesEnabled(False)
        try:
            for r in reversed(rows):                       # from the back, so the other rows keep their number
                it = self.strip.takeItem(r)
                if it is not None:
                    self.items.pop(it.data(Qt.ItemDataRole.UserRole), None)
            self.carousel.remove_cards(cards)
        finally:
            self.strip.setUpdatesEnabled(True)
            self._sync = False
        self._current_changed(self.carousel.index)
        self.say("Removed %d picture(s)." % len(cards))

    def clear_all(self):
        if self._busy():
            return
        n = sum(1 for c in self.carousel.cards if c.is_unsaved())
        if n:
            ans = QMessageBox.question(self, "Clear all", "%d edited picture(s) are not saved. Clear anyway?" % n,
                                       QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No)
            if ans != QMessageBox.StandardButton.Yes:
                return
        self._sync = True
        self._add_queue.clear()
        self.carousel.remove_cards(list(self.carousel.cards))
        self.strip.clear()
        self.items.clear()
        self._sync = False
        self._refresh_counts()

    # -------------------------------------------------------------- saving
    def _dir(self):
        return self.settings.value("save_dir", "", type=str)

    def _refresh_dir(self):
        d = self._dir()
        room = int(max(60, min(260, self.width() * 0.16)))
        fm = QFontMetrics(self.font())
        if d:
            name = os.path.basename(d.rstrip("/\\")) or d
            self.btnFolder.setText(fm.elidedText(name, Qt.TextElideMode.ElideMiddle, room))
            self.btnFolder.setToolTip("Edited pictures are saved in:\n" + d + "\nClick to change.")
        else:
            self.btnFolder.setText("Choose save folder")
            self.btnFolder.setToolTip("Edited pictures are saved here. Click to choose the folder.")
        self.btnOpenDir.setEnabled(bool(d))

    def choose_dir(self):
        d = QFileDialog.getExistingDirectory(self, "Where should edited pictures be saved?", self._dir())
        if d:
            self.settings.setValue("save_dir", d)
            self._refresh_dir()
            self.say("Save folder: " + d)
        return d

    def open_dir(self):
        d = self._dir()
        if d and os.path.isdir(d):
            QDesktopServices.openUrl(QUrl.fromLocalFile(d))

    def _need_dir(self, why=""):
        """The remembered save folder; asked for (and remembered) when there is none yet."""
        d = self._dir()
        if d and os.path.isdir(d):
            return d
        if why:
            QMessageBox.information(self, "Save folder", why)
        return self.choose_dir() or None

    def _fail_box(self, title):
        return lambda msg: QMessageBox.warning(self, title, "Could not save:\n%s" % msg.splitlines()[0])

    # ------------------------------------------------------------ saving, like Photoshop
    #   Save        = the picture replaces its original file.  A picture that has no file of its own (phone, clipboard)
    #                 goes to the remembered save folder (asked once, then used every time until it is changed).
    #   Save as     = choose folder, name and format (JPG / PNG / PDF); that folder is remembered.
    #   Save all    = EVERY open picture: replace the originals (edited ones), or a folder, in any format.
    #   Save selected = the selected thumbnails (Ctrl+S with 2+ selected, or right-click): separately (replace / folder,
    #                 any format) or all together as ONE PDF.
    BASIC = (".jpg", ".jpeg", ".png")

    def _basic_ext(self, card):
        e = os.path.splitext(card.name)[1].lower()
        if card._has_transparency():                      # a shaped page (transparent outside) needs PNG
            return ".png"
        return ".jpg" if e in (".jpg", ".jpeg") else ".png"

    def _folder_path(self, card, folder, fmt="same", taken=None):
        stem = os.path.splitext(card.name)[0] + ("_edited" if card.origin == "file" else "")
        ext = self._basic_ext(card) if fmt == "same" else "." + fmt
        p = core.unique_path(folder, stem, ext)
        n = 2
        while taken is not None and p in taken:
            p = os.path.join(folder, "%s (%d)%s" % (stem, n, ext))
            n += 1
        if taken is not None:
            taken.add(p)
        return p

    def _confirm_replace(self, n):
        if not self.settings.value("confirm_replace", True, type=bool) or self._replace_ok:
            return True
        box = QMessageBox(self)
        box.setWindowTitle("Save")
        box.setIcon(QMessageBox.Icon.Question)
        box.setText("Save replaces the original file%s with the edited picture.\nUse 'Save as' to keep the original." %
                    ("" if n == 1 else "s (%d pictures)" % n))
        chk = QCheckBox("Do not ask again")
        box.setCheckBox(chk)
        box.setStandardButtons(QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No)
        box.button(QMessageBox.StandardButton.Yes).setText("Replace")
        box.button(QMessageBox.StandardButton.No).setText("Cancel")
        if box.exec() != QMessageBox.StandardButton.Yes:
            return False
        self._replace_ok = True
        if chk.isChecked():
            self.settings.setValue("confirm_replace", False)
        return True

    def _write_job(self, entries, label):
        """entries = [(card, path, replace)].  Rendering and writing happen in a worker thread; a replaced original is
        first copied to a temporary place (Reset / Compare still show it) and written through a temporary file."""
        pdf_mode = None
        if any(p.lower().endswith(".pdf") for _c, p, _r in entries):
            pdf_mode = self._pdf_mode()
            if pdf_mode is None:
                return
        jobs = [(c, p, r, c.render_source(), c.uid) for c, p, r in entries]
        for c, _p, _r, _s, _u in jobs:
            fx = self._fx(c)
            if fx is not None:
                fx.busy("save", "Saving\u2026")

        def work(progress):
            ok, failed = [], []
            for i, (c, p, rep, src, uid) in enumerate(jobs):
                progress(i / len(jobs), "%d / %d" % (i + 1, len(jobs)))
                try:
                    bk = core.backup_original(p, uid) if rep else None
                    img = src()
                    if p.lower().endswith(".pdf"):
                        core.save_pdf([img], p, pdf_mode)
                    elif rep:
                        core.write_replacing(img, p)
                    else:
                        core.save_image(img, p, src=c.path)
                    ok.append((c, p, bk))
                except Exception as ex:
                    failed.append("%s: %s" % (c.name, ex))
            return ok, failed

        def done(r):
            ok, failed = r
            for c, _p, _r, _s, _u in jobs:                    # the 'Saving...' toast ends here for every picture
                fx = self._fx(c)
                if fx is not None:
                    fx.cancel_busy()
            for c, p, bk in ok:
                fx = self._fx(c)
                if fx is not None:
                    fx.done("save", "Saved", os.path.basename(p) + ("  (original replaced)" if bk else ""))
                    fx.pulse("save")
            for c, p, bk in ok:
                if bk:
                    c.orig_path = c.orig_path or bk
                c.mark_saved(p)
                it = self.items.get(c.uid)
                if it is not None and bk:
                    QThreadPool.globalInstance().start(ThumbJob(c.uid, p, self.thumbs))
            if len(ok) == 1:
                self.say(("Saved (original replaced): " if jobs[0][2] else "Saved: ") + ok[0][1])
            elif ok:
                self.say("Saved %d picture(s)." % len(ok))
            if failed:
                QMessageBox.warning(self, "Save", "Some pictures could not be saved:\n" + "\n".join(failed))
        fail_box = self._fail_box("Save")

        def save_failed(msg):
            for c, _p, _r, _s, _u in jobs:
                fx = self._fx(c)
                if fx is not None:
                    fx.cancel_busy()
            fail_box(msg)
        self.runner.run(label, work, done, save_failed)

    def save_card(self, card):
        """Save (Ctrl+S)."""
        if self._busy():
            return
        if card.can_replace():
            if self._confirm_replace(1):
                self._write_job([(card, card.path, True)], "Saving " + card.name)
            return
        if card.origin == "file" and card._has_transparency():
            why = ("This picture was cropped to a shape and is transparent outside it, which a JPG cannot keep, so it is saved "
                   "as a new PNG and the original file stays as it is.\n\n")
        else:
            why = "This picture came from the phone or the clipboard, so there is no original file to replace.\n\n"
        d = self._need_dir(why + "Choose the folder where such pictures are saved. It is remembered and used every time\n"
                           "(change it with 'Save as...' or the folder button at the top).")
        if d:
            self._write_job([(card, self._folder_path(card, d), False)], "Saving " + card.name)

    def save_card_as(self, card):
        """Save as...: folder, name and format (JPG, PNG, PDF) are chosen; the folder is remembered."""
        if self._busy():
            return
        ext = self._basic_ext(card)
        start_dir = self._dir() if (card.origin != "file" or not os.path.isdir(os.path.dirname(card.path))) else os.path.dirname(card.path)
        start = os.path.join(start_dir or os.path.expanduser("~"), os.path.splitext(card.name)[0] + ext)
        filters = "JPG picture (*.jpg);;PNG picture (*.png);;PDF document (*.pdf)"
        sel = "JPG picture (*.jpg)" if ext == ".jpg" else "PNG picture (*.png)"
        path, flt = QFileDialog.getSaveFileName(self, "Save as", start, filters, sel)
        if not path:
            return
        want = ".pdf" if "pdf" in flt.lower() else (".jpg" if "jpg" in flt.lower() else ".png")
        cur = os.path.splitext(path)[1].lower()
        if cur not in self.BASIC + (".pdf",):
            path = os.path.splitext(path)[0] + want
        self.settings.setValue("save_dir", os.path.dirname(path))
        self._refresh_dir()
        same = os.path.abspath(path) == os.path.abspath(card.path) and card.can_replace()
        self._write_job([(card, path, same)], "Saving " + os.path.basename(path))

    def save_smart(self):
        """Ctrl+S: two or more selected thumbnails = Save selected; otherwise Save for the picture that is open."""
        if self._busy():
            return
        sel = self.strip.uids() if hasattr(self, "strip") else []
        if len(sel) >= 2:
            self.save_by_uids(sel)
        else:
            self._with_current(self.save_card)

    def _plan_entries(self, cards, r):
        """cards + the dialog's answers (mode / folder / fmt) -> [(card, path, replace)]."""
        taken, entries = set(), []
        for c in cards:
            if r["mode"] == "replace" and c.can_replace():
                entries.append((c, c.path, True))
            else:
                entries.append((c, self._folder_path(c, r["folder"], r["fmt"] if r["mode"] == "folder" else "same", taken), False))
        return entries

    def _remember_target(self, r):
        self.settings.setValue("saveall_mode", r["mode"])
        if r["folder"] and r["remember"]:
            self.settings.setValue("save_dir", r["folder"])
            self._refresh_dir()

    def _job_label(self, entries, r):
        if r["mode"] == "folder" and r["fmt"] == "pdf":
            return "Saving %d PDF files" % len(entries)
        return "Saving %d pictures" % len(entries)

    def save_all(self):
        """Save all: every open picture - replace the originals (the edited ones) or a folder, in any format."""
        if self._busy():
            return
        cards = list(self.carousel.cards)
        if not cards:
            self.say("There is no picture to save.")
            return
        edited = [c for c in cards if c.is_unsaved()]
        n_rep = sum(1 for c in edited if c.can_replace())
        n_other = sum(1 for c in cards if (c.is_unsaved() or c.origin != "file") and not c.can_replace())
        dlg = SaveAllDialog(self, len(cards), len(edited), n_rep, n_other, self._dir(), self.settings.value("saveall_mode", "replace", type=str))
        if dlg.exec() != QDialog.DialogCode.Accepted:
            return
        r = dlg.result_values()
        self._remember_target(r)
        if r["mode"] == "replace":
            # not edited + has its own file = identical to the file already: nothing to write.  The rest is written.
            todo = [c for c in cards if c.is_unsaved() or c.origin != "file"]
            if not todo:
                self.say("Nothing to replace: no picture is edited.")
                return
            if any(c.can_replace() for c in todo) and not self._confirm_replace(sum(1 for c in todo if c.can_replace())):
                return
        else:
            todo = cards
        entries = self._plan_entries(todo, r)
        self._write_job(entries, self._job_label(entries, r))

    def save_by_uids(self, uids):
        """Save selected (the selected thumbnails, in thumbnail order): separately, or together as one PDF."""
        if self._busy():
            return
        cards = [c for c in (self._card(u) for u in uids) if c is not None]
        if not cards:
            return
        n_rep = sum(1 for c in cards if c.can_replace())
        dlg = SaveSelectedDialog(self, len(cards), n_rep, len(cards) - n_rep, self._dir(),
                                 self.settings.value("saveall_mode", "replace", type=str),
                                 self.settings.value("saveselected_how", "separate", type=str))
        if dlg.exec() != QDialog.DialogCode.Accepted:
            return
        r = dlg.result_values()
        self.settings.setValue("saveselected_how", r["how"])
        if r["how"] == "pdf":
            self.save_all_pdf(cards, "Save the selected pictures as one PDF", "Selected.pdf")
            return
        self._remember_target(r)
        if r["mode"] == "replace" and n_rep and not self._confirm_replace(n_rep):
            return
        entries = self._plan_entries(cards, r)
        self._write_job(entries, self._job_label(entries, r))

    def _pdf_mode(self):
        items = ["Same shape as the picture (nothing cut or padded)", "A4 paper (turned to fit each picture)",
                 "US Letter paper (turned to fit each picture)"]
        modes = ["fit", "a4", "letter"]
        last = self.settings.value("pdf_mode", "fit", type=str)
        cur = modes.index(last) if last in modes else 0
        item, ok = QInputDialog.getItem(self, "PDF page size", "Page size:", items, cur, False)
        if not ok:
            return None
        mode = modes[items.index(item)]
        self.settings.setValue("pdf_mode", mode)
        return mode

    def save_all_pdf(self, cards=None, title="Save all pages as one PDF", name="Pages.pdf"):
        """Every open picture (or the given ones) = one page, in thumbnail order."""
        if self._busy():
            return
        if not isinstance(cards, (list, tuple)):             # (a menu / button passes a 'checked' flag here)
            cards = list(self.carousel.cards)
        if not cards:
            self.say("There is no picture to save.")
            return
        try:
            from printstudio import PdfOptionsDialog
            opts = PdfOptionsDialog(self.settings, self)
            if opts.exec() != QDialog.DialogCode.Accepted:
                return
            mode, spec = opts.mode(), opts.spec()
        except ImportError:                                  # no print screen file: the old question, no page numbers
            mode, spec = self._pdf_mode(), None
            if mode is None:
                return
        start = os.path.join(self._dir() or os.path.expanduser("~"), name)
        path, _ = QFileDialog.getSaveFileName(self, title, start, "PDF document (*.pdf)")
        if not path:
            return
        if not path.lower().endswith(".pdf"):
            path += ".pdf"
        sources = [c.render_source() for c in cards]       # made and written one by one in the worker thread
        numbered = spec is not None and spec.on

        def work(progress):
            if numbered:                                     # the number is real text at the paper's edge (sharp at any zoom)
                import printlayout
                printlayout.save_pdf_numbered(sources, path, mode, spec, pdf_page=core.pdf_page, progress=progress)
            else:
                core.save_pdf(sources, path, mode, progress=progress)
            return path

        def done(p):
            self.say("PDF saved (%d pages%s): %s" % (len(cards), ", with page numbers" if numbered else "", p))
        self.runner.run("Making the PDF", work, done, self._fail_box("PDF"))

    # --------------------------------------------------------------- scanner
    # ------------------------------------------------------- blank page (solid color)
    def open_blank(self):
        """A page of one solid color, any size: opened as a new page, or put on the current page as an overlay."""
        from blankdlg import BlankPageDialog, _hex_rgb
        c = self.carousel.current()
        ready = c is not None and getattr(c, "_loaded", False) and not self.runner.heavy_busy
        size = None
        if ready:
            try:
                size = c.page_pixel_size()
            except Exception:
                size = None
        try:
            start = _hex_rgb(self.settings.value("blank/color", "#ffffff", type=str))
        except Exception:
            start = (255, 255, 255)
        dlg = BlankPageDialog(self, size, bool(ready and size), start)
        dlg.newPage.connect(self._blank_page)
        dlg.newOverlay.connect(self._blank_overlay)
        dlg.exec()

    def _remember_blank(self, rgb):
        try:
            self.settings.setValue("blank/color", "#%02x%02x%02x" % tuple(rgb))
        except Exception:
            pass

    def _blank_page(self, rgb, size):
        import blankdlg
        self._remember_blank(rgb)
        im = blankdlg.make_page(rgb, size)
        path = core.unique_path(self.tmp, "Blank page", ".png")
        im.save(path, compress_level=1)
        self._origin[path] = "paste"
        self.show_front()
        self.add_files([path])
        self.say("New blank page %d x %d px." % im.size)

    def _blank_overlay(self, rgb, size):
        import blankdlg
        self._remember_blank(rgb)
        c = self.carousel.current()
        if c is None or not getattr(c, "_loaded", False):
            return
        page = c.page_pixel_size()
        fill = size is None or tuple(size) == tuple(page)
        im = blankdlg.make_page(rgb, page if size is None else size)
        c.add_picture(image=im, name="Color page", keep_background=True, fill_page=fill)
        self.say("Color added on this page as an overlay (Layers tab: opacity, order, move, resize).")

    def open_scan(self):
        from scandlg import ScanDialog
        if self._scan_dlg is None:
            self._scan_dlg = ScanDialog(self)
        self._scan_dlg.show_front()

    def open_id_upload(self):
        from idupload import IdUploadDialog
        if self._idup_dlg is None:
            self._idup_dlg = IdUploadDialog(self)
        self._idup_dlg.show_front()

    def scan_received(self, paths):
        """Scanned pages (normal mode): every page is a new picture."""
        for p in paths:
            self._origin[p] = "paste"
        self.add_files(paths)
        self.say("Scanned %d page(s)." % len(paths))

    def scan_id_page(self, page_path, items, border=None, round_pct=None, tries=0):
        """ID card: a white page is added as a new picture, front and back are put on it as two layers."""
        if tries == 0:
            self._origin[page_path] = "paste"
            self.add_files([page_path])
        card = next((c for c in self.carousel.cards if c.path == page_path), None)
        if card is None or self._adding:
            if tries < 100:
                QTimer.singleShot(100, lambda: self.scan_id_page(page_path, items, border, round_pct, tries + 1))
            return
        self.carousel.go_to(self.carousel.cards.index(card), animate=False)
        self._current_changed(self.carousel.index)
        card.ensure_loaded()
        card.add_fixed_layers(items, border, round_pct)
        self.say("ID card page ready: Front and Back are layers (Layers tab). Border, shadow, corner roundness: Style tab.")

    # --------------------------------------------------------------- phone
    def open_phone(self):
        from phonedlg import PhoneDialog
        if self._phone_dlg is None:
            self._phone_dlg = PhoneDialog(self)
        self._phone_dlg.show_front()

    def phone_received(self, paths):
        self.show_front()
        n = self._incoming(paths, "phone")
        if n < 0:
            self.say("Received %d picture(s) from the phone (added as overlay pictures)." % len(paths))
        else:
            self.say("Received %d picture(s) from the phone." % len(paths))

    def _incoming(self, paths, origin):
        """Something arrives (drag, paste, phone / QR): while the PICTURE tab is open it becomes an overlay picture on the
        current page (signature, stamp ...); in any other tab it is a new main picture.  Returns -1 for overlays."""
        files = [p for p in self._expand(paths)]
        pdfs = [p for p in files if core.is_pdf(p)]
        if pdfs:
            self._open_pdfs(pdfs, lambda pages: self._incoming(pages, "pdf"))
            files = [p for p in files if not core.is_pdf(p)]
            if not files:
                return len(pdfs)
        c = self.carousel.current()
        if files and c is not None and c.picture_tab_active() and not self.runner.heavy_busy:
            for p in files:
                c.add_picture(p)
            self.say("Added %d picture(s) as overlay on this page." % len(files))
            return -1
        for p in files:
            self._origin[p] = origin
        self.add_files(files)
        return len(files)

    # ------------------------------------------------------------- settings
    def _toggle_autostart(self, on):
        winutil.set_autostart(on)
        self.say("Image Fixer will start with Windows." if on else "Image Fixer will not start with Windows.")

    def _toggle_update(self, on):
        self.updater.set_enabled(on)
        self.say("Auto update is on: you will be told when a new version is ready." if on
                 else "Auto update is off: new versions will not be shown.")

    def _update_available(self, info):
        self.actUpdReady.setVisible(info is not None)
        if info is not None:
            self.actUpdReady.setText("Update ready: build %d - install..." % info["build"])

    def _toggle_sendto(self, on):
        self.settings.setValue("sendto", on)
        winutil.set_sendto(on)
        self.say("Added to the Send to menu." if on else "Removed from the Send to menu.")
