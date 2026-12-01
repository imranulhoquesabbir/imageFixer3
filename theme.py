"""Look and feel: colours, style sheet, app icon, eyedropper cursor."""
import os
import tempfile

from PySide6.QtCore import Qt, QPointF, QRectF
from PySide6.QtGui import (QBrush, QColor, QCursor, QIcon, QImage, QLinearGradient, QPainter, QPainterPath, QPen,
                           QPixmap, QPolygonF)

ACCENT = "#6366f1"
AUTHOR = "Imranul Hoque Sabbir"          # who made Image Fixer: shown in the header, About, the empty screen and the tray


def logo_pixmap(size):
    pm = QPixmap(size, size)
    pm.fill(Qt.GlobalColor.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    g = QLinearGradient(0, 0, size, size)
    g.setColorAt(0.0, QColor("#6366f1"))
    g.setColorAt(0.55, QColor("#a855f7"))
    g.setColorAt(1.0, QColor("#ec4899"))
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(QBrush(g))
    p.drawRoundedRect(QRectF(0, 0, size, size), size * 0.22, size * 0.22)
    s = size / 64.0
    # picture frame
    p.setPen(QPen(QColor("white"), max(1.5, 4 * s), Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap,
                  Qt.PenJoinStyle.RoundJoin))
    p.setBrush(Qt.BrushStyle.NoBrush)
    p.drawRoundedRect(QRectF(14 * s, 16 * s, 36 * s, 32 * s), 5 * s, 5 * s)
    # sun + hills
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(QBrush(QColor("white")))
    p.drawEllipse(QPointF(26 * s, 28 * s), 4 * s, 4 * s)
    hills = QPolygonF([QPointF(18 * s, 44 * s), QPointF(29 * s, 33 * s), QPointF(36 * s, 40 * s),
                       QPointF(41 * s, 35 * s), QPointF(46 * s, 44 * s)])
    p.drawPolygon(hills)
    p.end()
    return pm


def make_icon():
    ic = QIcon()
    for s in (16, 24, 32, 48, 64, 128, 256):
        ic.addPixmap(logo_pixmap(s))
    return ic


def dropper_cursor():
    """Little eyedropper; the hot spot is the tip (bottom left)."""
    pm = QPixmap(32, 32)
    pm.fill(Qt.GlobalColor.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    for width, color in ((7.0, "#ffffff"), (4.0, "#1b2030")):
        pen = QPen(QColor(color), width, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap)
        p.setPen(pen)
        p.drawLine(QPointF(24, 8), QPointF(10, 22))
    p.setPen(QPen(QColor("#ffffff"), 5.0, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
    p.drawLine(QPointF(10, 22), QPointF(4, 28))
    p.setPen(QPen(QColor("#1b2030"), 2.5, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
    p.drawLine(QPointF(10, 22), QPointF(4, 28))
    p.setPen(QPen(QColor("#ffffff"), 1.5))
    p.setBrush(QBrush(QColor("#1b2030")))
    p.drawEllipse(QPointF(26, 6), 4.5, 4.5)
    p.end()
    return QCursor(pm, 4, 28)


def move_selection_cursor():
    """Photoshop's 'move the selection outline': an arrow with a small dotted box (hot spot = the arrow tip)."""
    pm = QPixmap(32, 32)
    pm.fill(Qt.GlobalColor.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    arrow = QPolygonF([QPointF(2, 2), QPointF(2, 20), QPointF(7, 15.5), QPointF(11, 24), QPointF(14.5, 22.5),
                       QPointF(10.5, 14.5), QPointF(17, 14)])
    p.setPen(QPen(QColor("#000000"), 1.6))
    p.setBrush(QBrush(QColor("#ffffff")))
    p.drawPolygon(arrow)
    box = QRectF(17.5, 19.5, 11, 8)
    p.setBrush(Qt.BrushStyle.NoBrush)
    p.setPen(QPen(QColor("#ffffff"), 3.2))
    p.drawRect(box)
    pen = QPen(QColor("#000000"), 1.4)
    pen.setStyle(Qt.PenStyle.DashLine)
    p.setPen(pen)
    p.drawRect(box)
    p.end()
    return QCursor(pm, 2, 2)


def copy_cursor():
    """Alt is held: an arrow with a green round '+' badge, so it is clear that the drag will make a COPY (hot spot = arrow tip)."""
    pm = QPixmap(32, 32)
    pm.fill(Qt.GlobalColor.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    arrow = QPolygonF([QPointF(2, 2), QPointF(2, 20), QPointF(7, 15.5), QPointF(11, 24), QPointF(14.5, 22.5),
                       QPointF(10.5, 14.5), QPointF(17, 14)])
    p.setPen(QPen(QColor("#000000"), 1.6))
    p.setBrush(QBrush(QColor("#ffffff")))
    p.drawPolygon(arrow)
    p.setPen(QPen(QColor("#ffffff"), 1.6))
    p.setBrush(QBrush(QColor("#16a34a")))
    p.drawEllipse(QPointF(24, 22), 7.0, 7.0)
    p.setPen(QPen(QColor("#ffffff"), 2.2, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
    p.drawLine(QPointF(20.5, 22), QPointF(27.5, 22))
    p.drawLine(QPointF(24, 18.5), QPointF(24, 25.5))
    p.end()
    return QCursor(pm, 2, 2)



def _make_arrows():
    """Little arrow pictures for the number boxes and drop-down lists (a style sheet can only show arrows from files).
    Drawn once at start into a temp folder; returns the folder with forward slashes, ready for url(...)."""
    d = os.path.join(tempfile.gettempdir(), "imagefixer_ui")
    try:
        os.makedirs(d, exist_ok=True)
        for name, up, color in (("up", True, "#b4bcd0"), ("down", False, "#b4bcd0"),
                                ("up_off", True, "#4d5468"), ("down_off", False, "#4d5468")):
            img = QImage(20, 20, QImage.Format.Format_ARGB32)
            img.fill(Qt.GlobalColor.transparent)
            p = QPainter(img)
            p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
            p.setPen(QPen(QColor(color), 2.4, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
            if up:
                p.drawPolyline(QPolygonF([QPointF(5.5, 12.5), QPointF(10, 8), QPointF(14.5, 12.5)]))
            else:
                p.drawPolyline(QPolygonF([QPointF(5.5, 7.5), QPointF(10, 12), QPointF(14.5, 7.5)]))
            p.end()
            img.save(os.path.join(d, name + ".png"), "PNG")
    except Exception:
        pass
    return d.replace("\\", "/")


_ARROW_DIR = _make_arrows()


QSS = """
* { font-family: "Segoe UI"; font-size: 13px; color: #e8eaed; }
QMainWindow, QDialog, QMessageBox { background: #0e1116; }
QWidget#root { background: #0e1116; }
QWidget#header { background: #0a0c10; border-bottom: 1px solid #1c2130; }
QWidget#bottom { background: #0a0c10; border-top: 1px solid #1c2130; }
QWidget#panel { background: #12161e; border-left: 1px solid #1f2535; }
QLabel { background: transparent; }
QLabel#title { font-size: 17px; font-weight: 700; }
QLabel#brand { font-size: 18px; font-weight: 700; }
QLabel#sub { font-size: 13px; font-weight: 600; }
QLabel#muted, QLabel#hint { color: #8d95a8; font-size: 12px; }
QLabel#big { font-size: 26px; font-weight: 700; }
QPushButton { background: #222836; border: 1px solid #30374a; border-radius: 8px; padding: 4px 10px; }
QPushButton:hover { background: #2b3246; }
QPushButton:pressed { background: #1b2030; }
QPushButton:disabled { color: #5d6475; background: #181c26; border-color: #232838; }
QPushButton:checked { background: #4f46e5; border-color: #6366f1; color: white; }
QPushButton[accent="true"] { border: none; font-weight: 600; color: white;
  background: qlineargradient(x1:0,y1:0,x2:1,y2:0, stop:0 #6366f1, stop:1 #a855f7); }
QPushButton[accent="true"]:hover { background: qlineargradient(x1:0,y1:0,x2:1,y2:0, stop:0 #7578ff, stop:1 #b66dff); }
QPushButton[accent="true"]:disabled { background: #2a2f3f; color: #6b7388; }
QPushButton[danger="true"] { background: #3a1b22; border-color: #5a2630; color: #ffb4bd; }
QPushButton[danger="true"]:hover { background: #4a222b; }
QPushButton[good="true"] { background: #1c7c54; border: none; color: white; font-weight: 600; }
QPushButton[good="true"]:hover { background: #22966a; }
QPushButton[good="true"]:disabled { background: #2a2f3f; color: #6b7388; }
QToolButton { background: #222836; border: 1px solid #30374a; border-radius: 8px; padding: 4px 10px; }
QToolButton:hover { background: #2b3246; }
QToolButton:disabled { color: #5d6475; background: #181c26; border-color: #232838; }
QToolButton[active="true"] { background: #4f46e5; border-color: #6366f1; color: white; }
QToolButton::menu-indicator { image: none; width: 0px; }
QPushButton::menu-indicator { image: none; width: 0px; }
QPushButton[tab="true"] { background: transparent; border: none; border-bottom: 2px solid transparent; border-radius: 0;
  padding: 5px 2px; font-weight: 600; font-size: 12px; color: #9aa3b8; }
QPushButton[tab="true"]:hover { color: white; background: #171c28; }
QPushButton[tab="true"]:checked { background: transparent; color: white; border-bottom: 2px solid #818cf8; }
QProgressBar { background: #222836; border: none; border-radius: 4px; height: 8px; text-align: center; }
QProgressBar::chunk { background: #6366f1; border-radius: 4px; }
QDoubleSpinBox, QSpinBox, QComboBox { background: #1a1f2b; border: 1px solid #30374a; border-radius: 8px; padding: 5px 8px; }
QSpinBox, QDoubleSpinBox { padding-right: 26px; min-width: 66px; selection-background-color: #4f46e5; }
QSpinBox[nobtn="true"], QDoubleSpinBox[nobtn="true"] { padding-right: 8px; min-width: 0px; }
QSpinBox::up-button, QDoubleSpinBox::up-button { subcontrol-origin: border; subcontrol-position: top right; width: 22px;
  border-left: 1px solid #30374a; border-bottom: 1px solid #30374a; border-top-right-radius: 7px; background: #222836; margin: 1px 1px 0px 0px; }
QSpinBox::down-button, QDoubleSpinBox::down-button { subcontrol-origin: border; subcontrol-position: bottom right; width: 22px;
  border-left: 1px solid #30374a; border-bottom-right-radius: 7px; background: #222836; margin: 0px 1px 1px 0px; }
QSpinBox::up-button:hover, QDoubleSpinBox::up-button:hover, QSpinBox::down-button:hover, QDoubleSpinBox::down-button:hover { background: #343c58; }
QSpinBox::up-button:pressed, QDoubleSpinBox::up-button:pressed, QSpinBox::down-button:pressed, QDoubleSpinBox::down-button:pressed { background: #4f46e5; }
QSpinBox[nobtn="true"]::up-button, QSpinBox[nobtn="true"]::down-button, QDoubleSpinBox[nobtn="true"]::up-button, QDoubleSpinBox[nobtn="true"]::down-button { width: 0px; border: none; }
QSpinBox::up-arrow, QDoubleSpinBox::up-arrow { image: url("@ARROWS@/up.png"); width: 12px; height: 12px; }
QSpinBox::down-arrow, QDoubleSpinBox::down-arrow { image: url("@ARROWS@/down.png"); width: 12px; height: 12px; }
QSpinBox::up-arrow:disabled, QSpinBox::up-arrow:off, QDoubleSpinBox::up-arrow:disabled, QDoubleSpinBox::up-arrow:off { image: url("@ARROWS@/up_off.png"); }
QSpinBox::down-arrow:disabled, QSpinBox::down-arrow:off, QDoubleSpinBox::down-arrow:disabled, QDoubleSpinBox::down-arrow:off { image: url("@ARROWS@/down_off.png"); }
QSpinBox:disabled, QDoubleSpinBox:disabled, QComboBox:disabled { color: #5d6475; background: #151922; border-color: #232838; }
QComboBox { padding-right: 28px; min-height: 18px; }
QComboBox::drop-down { subcontrol-origin: border; subcontrol-position: center right; width: 24px; border: none; border-top-right-radius: 8px; border-bottom-right-radius: 8px; }
QComboBox::drop-down:hover { background: #2b3246; }
QComboBox::down-arrow { image: url("@ARROWS@/down.png"); width: 12px; height: 12px; }
QComboBox::down-arrow:disabled { image: url("@ARROWS@/down_off.png"); }
QComboBox QAbstractItemView { background: #171b24; border: 1px solid #30374a; border-radius: 6px; padding: 3px; outline: 0;
  selection-background-color: #2b3246; selection-color: #ffffff; }
QComboBox QAbstractItemView::item { min-height: 22px; padding: 2px 8px; border-radius: 5px; }
QPushButton[flat="true"] { background: transparent; border: none; padding: 4px 8px; color: #9aa3b8; }
QPushButton[flat="true"]:hover { color: white; background: #1f2535; }
QPushButton#nav { font-size: 20px; padding: 2px 12px; }
QSlider::groove:horizontal { height: 5px; background: #2a3042; border-radius: 2px; }
QSlider::sub-page:horizontal { background: #6366f1; border-radius: 2px; }
QSlider::handle:horizontal { background: #ffffff; width: 16px; height: 16px; margin: -6px 0; border-radius: 8px; }
QSlider::handle:horizontal:hover { background: #c7d2fe; }
QScrollArea { border: none; background: transparent; }
QScrollBar:vertical { background: transparent; width: 10px; margin: 0; }
QScrollBar::handle:vertical { background: #2f3649; border-radius: 5px; min-height: 30px; }
QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical { height: 0; }
QScrollBar:horizontal { background: transparent; height: 10px; margin: 0; }
QScrollBar::handle:horizontal { background: #2f3649; border-radius: 5px; min-width: 30px; }
QScrollBar::add-line:horizontal, QScrollBar::sub-line:horizontal { width: 0; }
QFrame#adjRow { background: #1a1f2b; border: 1px solid #262c3b; border-radius: 12px; }
QFrame#adjRow[hl="true"] { border: 1px solid #818cf8; background: #1e2335; }
QFrame#group { background: #151924; border: 1px solid #262c3b; border-radius: 10px; }
QPushButton[gh="true"] { background: transparent; border: none; text-align: left; font-size: 13px; font-weight: 600; padding: 3px 4px; }
QPushButton[gh="true"]:hover { background: #1f2535; }
QSplitter::handle { background: #1c2130; }
QSplitter::handle:hover { background: #6366f1; }
QFrame#dropzone { border: 2px dashed #3a4363; border-radius: 26px; background: #11151c; }
QListWidget#strip { background: #0a0c10; border: none; outline: 0; }
QListWidget#strip::item { color: #8d95a8; border: 1px solid transparent; border-radius: 10px; padding: 3px; }
QListWidget#strip::item:hover { background: #171c28; }
QListWidget#layers { background: #12151c; border: 1px solid #30374a; border-radius: 8px; outline: 0; padding: 4px; }
QListWidget#layers::item { color: #d5d9e5; border: 1px solid transparent; border-radius: 8px; padding: 4px; }
QListWidget#layers::item:hover { background: #171c28; }
QListWidget#layers::item:selected { background: #1f2640; border: 1px solid #6366f1; color: white; }
QListWidget#strip::item:selected { background: #1f2640; border: 1px solid #6366f1; color: white; }
QMenu { background: #171b24; border: 1px solid #30374a; padding: 3px; border-radius: 8px; }
QMenu::item { padding: 4px 14px 4px 10px; border-radius: 6px; }
QMenu::item:selected { background: #2b3246; }
QMenu::separator { height: 1px; background: #2a3042; margin: 3px 6px; }
QCheckBox { spacing: 8px; background: transparent; }
QCheckBox::indicator { width: 16px; height: 16px; border-radius: 5px; border: 1px solid #4a5268; background: #1a1f2b; }
QCheckBox::indicator:hover { border-color: #818cf8; }
QCheckBox::indicator:checked { background: #6366f1; border-color: #a5b4fc; }
QPushButton[ico="true"], QToolButton[ico="true"] { padding: 0px; min-width: 32px; max-width: 32px; min-height: 30px; max-height: 30px; background: transparent; border: 1px solid transparent; border-radius: 8px; }
QPushButton[ico="true"]:hover, QToolButton[ico="true"]:hover { background: #262d40; border-color: #343c54; }
QPushButton[ico="true"]:pressed, QToolButton[ico="true"]:pressed { background: #1b2030; }
QPushButton[ico="true"]:checked, QToolButton[ico="true"][active="true"] { background: #4f46e5; border-color: #6366f1; }
QPushButton[ico="true"][accent="true"] { background: qlineargradient(x1:0,y1:0,x2:1,y2:1, stop:0 #6366f1, stop:1 #a855f7); border: none; }
QPushButton[ico="true"][danger="true"]:hover { background: #4a222b; border-color: #5a2630; }
QPushButton[ico="true"]:disabled, QToolButton[ico="true"]:disabled { background: transparent; border-color: transparent; }
QPushButton[tab="true"][ico="true"] { min-width: 0px; max-width: 16777215px; min-height: 30px; max-height: 34px; border-radius: 0; border: none; border-bottom: 2px solid transparent; }
QPushButton[tab="true"][ico="true"]:hover { background: #171c28; border-bottom: 2px solid transparent; }
QPushButton[tab="true"][ico="true"]:checked { background: transparent; border-bottom: 2px solid #818cf8; }
QPushButton[chip="true"] { padding: 4px 12px 4px 8px; border-radius: 15px; }
QPushButton[accent="true"][save="true"] { background: qlineargradient(x1:0,y1:0,x2:1,y2:0, stop:0 #16a34a, stop:1 #22c55e); }
QPushButton[accent="true"][save="true"]:hover { background: qlineargradient(x1:0,y1:0,x2:1,y2:0, stop:0 #22c55e, stop:1 #4ade80); }
QPushButton[ico="true"]:hover, QToolButton[ico="true"]:hover { background: #2a3150; border-color: #4a5380; }
QPushButton[lbl="true"], QToolButton[lbl="true"] { background: transparent; border: 1px solid transparent; border-radius: 8px; padding: 4px 10px 4px 6px; font-weight: 600; font-size: 12px; }
QPushButton[lbl="true"]:hover, QToolButton[lbl="true"]:hover { background: #2a3150; border-color: #4a5380; }
QPushButton[lbl="true"]:checked, QToolButton[lbl="true"][active="true"] { background: #4f46e5; border-color: #6366f1; color: white; }
QPushButton[lbl="true"]:disabled, QToolButton[lbl="true"]:disabled { background: transparent; border-color: transparent; color: #5d6475; }
QComboBox:hover, QDoubleSpinBox:hover, QSpinBox:hover, QLineEdit:hover { border-color: #4a5380; }
QComboBox:focus, QDoubleSpinBox:focus, QSpinBox:focus, QLineEdit:focus { border-color: #818cf8; }
QCheckBox:hover { color: #ffffff; }
QPushButton:focus { outline: none; }
QPushButton:default { border: 1px solid #818cf8; }
QSlider::handle:horizontal:pressed { background: #a5b4fc; }
QPushButton[gh="true"] { background: transparent; border: none; text-align: left; font-weight: 700; font-size: 13px; color: #e4e7f2; padding: 4px 2px; }
QPushButton[gh="true"]:hover { color: #ffffff; background: #1b2132; border-radius: 6px; }
QLabel#hint { color: #7f879b; }
QLabel#info { color: #9aa3b8; font-size: 11px; background: #111623; border: 1px solid #1f2639; border-radius: 8px; padding: 7px 9px; }
QFrame#group QPushButton { min-height: 28px; }
QFrame#group QPushButton[accent="true"] { min-height: 36px; font-size: 13px; }
QFrame#group QCheckBox { padding: 2px 0px; }
QFrame#vsep { background: #2a3042; max-width: 1px; min-width: 1px; margin: 6px 3px; }
QPushButton#nav { min-width: 30px; max-width: 30px; padding: 2px; font-size: 14px; }
QToolTip { border-radius: 6px; }
QToolTip { background: #222836; color: #e8eaed; border: 1px solid #3a4260; padding: 5px 7px; }
"""


QSS = QSS.replace("@ARROWS@", _ARROW_DIR)


def scaled_qss(factor, compact=False):
    """The style sheet with every font size multiplied (interface size setting).
    compact = small window: tighter button padding and slightly smaller text, so more fits."""
    import re
    q = QSS
    if compact:
        q = (q.replace("padding: 4px 10px;", "padding: 2px 6px;")
              .replace("padding: 5px 8px;", "padding: 3px 6px;")
              .replace("QMenu::item { padding: 4px 14px 4px 10px;", "QMenu::item { padding: 3px 12px 3px 8px;")
              .replace("QPushButton#nav { font-size: 20px; padding: 2px 12px; }", "QPushButton#nav { font-size: 20px; padding: 2px 8px; }")
              .replace("QComboBox { padding-right: 28px; min-height: 18px; }", "QComboBox { padding-right: 26px; min-height: 16px; }"))
        factor = factor * 0.94
    if abs(factor - 1.0) < 0.01:
        return q
    return re.sub(r"font-size:\s*(\d+)px", lambda m: "font-size: %dpx" % max(9, int(round(int(m.group(1)) * factor))), q)
