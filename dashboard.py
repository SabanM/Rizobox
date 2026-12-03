"""Rizobox window: an Apple Health-style dashboard drawn with Qt (PySide6), no browser needed.

Everything is painted with QPainter (antialiased rounded cards, soft shadows, sparklines),
so it looks the same on any Raspberry Pi desktop. Data comes from Engine.state().
"""
import datetime as dt

from PySide6.QtCore import Qt, QTimer, QRectF, QPointF, QPropertyAnimation, QEasingCurve, QPoint
from PySide6.QtGui import (QColor, QFont, QFontDatabase, QFontMetricsF, QPainter, QPainterPath, QPen,
                           QLinearGradient, QRadialGradient, QBrush, QIcon, QKeySequence, QShortcut)
from PySide6.QtWidgets import (QApplication, QWidget, QMainWindow, QScrollArea, QVBoxLayout, QHBoxLayout,
                               QGridLayout, QGraphicsDropShadowEffect, QPushButton, QSizePolicy)

# ---------- palette (iOS system colours) ----------
BG = QColor("#F2F2F7")
CARD = QColor("#FFFFFF")
TEXT = QColor("#1D1D1F")
TEXT2 = QColor("#6E6E73")
TEXT3 = QColor("#AEAEB2")
SEP = QColor(60, 60, 67, 30)
FILL = QColor(120, 120, 128, 31)
FILL_HI = QColor(120, 120, 128, 52)
BLUE = QColor("#007AFF")
GREEN = QColor("#34C759")
ORANGE = QColor("#FF9500")
RED = QColor("#FF3B30")
ACCENT = {"temp": (QColor("#FF9F0A"), QColor("#FF6B35")),
          "hum": (QColor("#5AC8FA"), QColor("#0A84FF")),
          "ec": (QColor("#BF5AF2"), QColor("#AF52DE"))}
CHIP = {"ok": (QColor("#248A3D"), QColor(52, 199, 89, 36)),
        "warn": (QColor("#C93400"), QColor(255, 149, 0, 41)),
        "idle": (TEXT2, FILL)}
METRICS = [("temp", "Temperature", "°C", 1), ("hum", "Moisture", "%", 1), ("ec", "Conductivity", "µS/cm", 0)]

FAMILY = "Sans Serif"


def pick_family():
    global FAMILY
    have = set(QFontDatabase.families())
    for f in ("SF Pro Display", "SF Pro Text", "Inter", "Inter Display", "Noto Sans", "Cantarell", "DejaVu Sans"):
        if f in have:
            FAMILY = f
            return


def font(px, weight=QFont.Normal, spacing=-0.2):
    f = QFont(FAMILY)
    f.setPixelSize(int(px))
    f.setWeight(weight)
    f.setLetterSpacing(QFont.AbsoluteSpacing, spacing * px / 20)
    f.setHintingPreference(QFont.PreferNoHinting)
    return f


def fmt(v, d):
    if v is None:
        return "–"
    try:
        return f"{float(v):.{d}f}"
    except (TypeError, ValueError):
        return str(v)


def mean(vals):
    v = [x for x in vals if x is not None]
    return sum(v) / len(v) if v else None


# ---------- icons (drawn in a 24x24 box) ----------
def icon_path(kind):
    p = QPainterPath()
    if kind == "hum":
        p.moveTo(12, 2.5)
        p.cubicTo(12, 2.5, 5.5, 10, 5.5, 14.5)
        p.cubicTo(5.5, 18.1, 8.4, 21, 12, 21)
        p.cubicTo(15.6, 21, 18.5, 18.1, 18.5, 14.5)
        p.cubicTo(18.5, 10, 12, 2.5, 12, 2.5)
    elif kind == "ec":
        for i, (x, y) in enumerate([(13.5, 2), (5, 13.5), (10.5, 13.5), (9.5, 22), (19, 9.8), (13.4, 9.8)]):
            (p.lineTo if i else p.moveTo)(x, y)
        p.closeSubpath()
    elif kind == "temp":
        p.addRoundedRect(QRectF(9.4, 2, 5.2, 13.5), 2.6, 2.6)
        p.addEllipse(QPointF(12, 17.4), 4.6, 4.6)
        p = p.simplified()
    elif kind == "folder":
        p.addRoundedRect(QRectF(3, 7, 18, 12.5), 2.5, 2.5)
        p.addRoundedRect(QRectF(3, 4.5, 8, 5), 1.8, 1.8)
        p = p.simplified()
    return p


def draw_icon(p, kind, rect, color):
    path = icon_path(kind)
    p.save()
    p.translate(rect.x(), rect.y())
    p.scale(rect.width() / 24, rect.height() / 24)
    p.setPen(Qt.NoPen)
    p.setBrush(color)
    p.drawPath(path)
    p.restore()


def draw_upload(p, rect, color):
    p.save()
    p.translate(rect.x(), rect.y())
    p.scale(rect.width() / 24, rect.height() / 24)
    pen = QPen(color, 2.3, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin)
    p.setPen(pen)
    p.setBrush(Qt.NoBrush)
    p.drawLine(QPointF(12, 15.5), QPointF(12, 4))
    p.drawPolyline([QPointF(7.5, 8.5), QPointF(12, 4), QPointF(16.5, 8.5)])
    path = QPainterPath(QPointF(5, 13.5))
    path.lineTo(5, 17.5)
    path.quadTo(5, 20, 7.5, 20)
    path.lineTo(16.5, 20)
    path.quadTo(19, 20, 19, 17.5)
    path.lineTo(19, 13.5)
    p.drawPath(path)
    p.restore()


def draw_sparkline(p, rect, values, color, filled=True):
    pts = [(i, v) for i, v in enumerate(values) if v is not None]
    if len(pts) < 2:
        return
    ys = [v for _, v in pts]
    lo, hi = min(ys), max(ys)
    if hi - lo < 1e-9:
        lo, hi = lo - 1, hi + 1
    pad_v = (hi - lo) * 0.15
    lo, hi = lo - pad_v, hi + pad_v
    n = max(1, len(values) - 1)
    top, h = rect.top() + 3, rect.height() - 6

    def X(i):
        return rect.left() + rect.width() * i / n

    def Y(v):
        return top + h - (v - lo) / (hi - lo) * h

    line = QPainterPath(QPointF(X(pts[0][0]), Y(pts[0][1])))
    for (i0, v0), (i1, v1) in zip(pts, pts[1:]):
        cx = (X(i0) + X(i1)) / 2
        line.cubicTo(cx, Y(v0), cx, Y(v1), X(i1), Y(v1))
    if filled:
        area = QPainterPath(line)
        area.lineTo(X(pts[-1][0]), rect.bottom())
        area.lineTo(X(pts[0][0]), rect.bottom())
        area.closeSubpath()
        g = QLinearGradient(0, rect.top(), 0, rect.bottom())
        c1, c2 = QColor(color), QColor(color)
        c1.setAlpha(70)
        c2.setAlpha(0)
        g.setColorAt(0, c1)
        g.setColorAt(1, c2)
        p.setPen(Qt.NoPen)
        p.setBrush(g)
        p.drawPath(area)
    p.setPen(QPen(color, 2.2, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
    p.setBrush(Qt.NoBrush)
    p.drawPath(line)


def text_w(f, s):
    return QFontMetricsF(f).horizontalAdvance(s)


def draw_value(p, x, baseline, value, unit, vfont, ufont, vcolor, gap=4):
    p.setFont(vfont)
    p.setPen(vcolor)
    p.drawText(QPointF(x, baseline), value)
    x2 = x + text_w(vfont, value) + gap
    p.setFont(ufont)
    p.setPen(TEXT2)
    p.drawText(QPointF(x2, baseline), unit)


def shadow(widget, blur=36, dy=8, alpha=22):
    e = QGraphicsDropShadowEffect(widget)
    e.setBlurRadius(blur)
    e.setOffset(0, dy)
    e.setColor(QColor(0, 0, 0, alpha))
    widget.setGraphicsEffect(e)


# ---------- widgets ----------
class Card(QWidget):
    radius = 22

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setAttribute(Qt.WA_TranslucentBackground)
        shadow(self)

    def paint_card(self, p):
        p.setRenderHint(QPainter.Antialiasing)
        p.setRenderHint(QPainter.TextAntialiasing)
        p.setPen(Qt.NoPen)
        p.setBrush(CARD)
        p.drawRoundedRect(QRectF(self.rect()), self.radius, self.radius)


class SensorCard(Card):
    H = 340

    def __init__(self, name, channels):
        super().__init__()
        self.name = name
        self.sub = (f"Channel{'s' if len(channels) > 1 else ''} " + " & ".join(map(str, channels))) if channels \
            else "Soil probe"
        self.values = {k: None for k, *_ in METRICS}
        self.series = {k: [] for k, *_ in METRICS}
        self.state, self.error = "idle", None
        self.setFixedHeight(self.H)
        self.setMinimumWidth(330)

    def set_data(self, values, series, state, error):
        self.values, self.series, self.state, self.error = values, series, state, error
        self.update()

    def paintEvent(self, _e):
        p = QPainter(self)
        self.paint_card(p)
        w = self.width()
        pad = 20
        # header
        p.setFont(font(19, QFont.Bold, -0.5))
        p.setPen(TEXT)
        p.drawText(QPointF(pad, 42), self.name)
        p.setFont(font(13, QFont.Medium))
        if self.state == "warn" and self.error:
            p.setPen(ORANGE)
            msg = self.error[:1].upper() + self.error[1:]
        else:
            p.setPen(TEXT2)
            msg = self.sub
        chip_text = {"ok": "Live", "warn": "Check", "idle": "Waiting" if self.state == "idle" else "No data"}
        label = chip_text.get(self.state, "Waiting")
        cf = font(12, QFont.DemiBold, 0)
        cw = text_w(cf, label) + 30
        msg = QFontMetricsF(p.font()).elidedText(msg, Qt.ElideRight, w - pad * 2 - cw - 10)
        p.drawText(QPointF(pad, 62), msg)
        # status chip
        fg, bg = CHIP.get(self.state, CHIP["idle"])
        chip = QRectF(w - pad - cw, 26, cw, 24)
        p.setPen(Qt.NoPen)
        p.setBrush(bg)
        p.drawRoundedRect(chip, 12, 12)
        p.setBrush(fg)
        p.drawEllipse(QPointF(chip.left() + 12, chip.center().y()), 3, 3)
        p.setFont(cf)
        p.setPen(fg)
        p.drawText(chip.adjusted(20, 0, 0, 0), Qt.AlignVCenter | Qt.AlignLeft, label)
        # separator
        p.setPen(QPen(SEP, 1))
        p.drawLine(QPointF(pad, 80.5), QPointF(w - pad, 80.5))
        # three metric columns
        colw = (w - pad * 2) / 3
        dim = self.state != "ok"
        for i, (k, label, unit, d) in enumerate(METRICS):
            x = pad + i * colw + (16 if i else 0)
            cw_i = colw - (16 if i else 0) - 4
            if i:
                p.setPen(QPen(SEP, 1))
                p.drawLine(QPointF(pad + i * colw + 0.5, 81), QPointF(pad + i * colw + 0.5, self.height() - 20))
            c2 = ACCENT[k][1]
            draw_icon(p, k, QRectF(x, 96, 14, 14), c2)
            p.setFont(font(13, QFont.DemiBold, 0))
            p.setPen(c2)
            p.drawText(QPointF(x + 19, 108), label)
            v = self.values.get(k)
            vf = font(40, QFont.Bold, -1.0)
            uf = font(14, QFont.DemiBold)
            txt = fmt(v, d)
            while text_w(vf, txt) + text_w(uf, unit) + 6 > cw_i and vf.pixelSize() > 18:
                vf.setPixelSize(vf.pixelSize() - 2)
            draw_value(p, x, 160, txt, unit, vf, uf, TEXT3 if (dim or v is None) else TEXT, gap=4)
            # today's trend for this value, with min / max
            ser = [y for y in self.series.get(k, []) if y is not None]
            chart = QRectF(x, 184, cw_i, self.height() - 184 - 44)
            if chart.height() >= 36:
                if len(ser) >= 2:
                    draw_sparkline(p, chart, self.series.get(k, []), c2, filled=True)
                else:  # empty chart: faint baseline
                    p.setPen(QPen(SEP, 1.5, Qt.DashLine))
                    p.drawLine(QPointF(x, chart.bottom() - 4), QPointF(x + cw_i, chart.bottom() - 4))
            p.setFont(font(12, QFont.Medium, 0))
            p.setPen(TEXT2)
            today = f"Today  {fmt(min(ser), d)} – {fmt(max(ser), d)}" if len(ser) >= 2 else "No data today"
            if text_w(p.font(), today) > cw_i and len(ser) >= 2:
                today = f"{fmt(min(ser), d)} – {fmt(max(ser), d)}"
            p.drawText(QRectF(x, self.height() - 38, cw_i, 18), Qt.AlignLeft | Qt.AlignVCenter,
                       QFontMetricsF(p.font()).elidedText(today, Qt.ElideRight, cw_i))


class StatusPill(QWidget):
    def __init__(self):
        super().__init__()
        self.setAttribute(Qt.WA_TranslucentBackground)
        shadow(self, blur=24, dy=4, alpha=18)
        self.state, self.bold, self.text = "idle", "", "Connecting…"
        self.f, self.fb = font(14, QFont.Medium), font(14, QFont.DemiBold)
        self.setFixedHeight(36)
        self._resize()

    def set(self, state, bold, text):
        if (state, bold, text) != (self.state, self.bold, self.text):
            self.state, self.bold, self.text = state, bold, text
            self._resize()
            self.update()

    def _resize(self):
        self.setFixedWidth(int(min(760, 58 + text_w(self.fb, self.bold) + text_w(self.f, self.text))))

    def paintEvent(self, _e):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        r = QRectF(self.rect())
        p.setPen(Qt.NoPen)
        p.setBrush(CARD)
        p.drawRoundedRect(r, r.height() / 2, r.height() / 2)
        dot = {"ok": GREEN, "warn": ORANGE, "err": RED}.get(self.state, TEXT3)
        if self.state == "ok":
            halo = QColor(GREEN)
            halo.setAlpha(60)
            p.setBrush(halo)
            p.drawEllipse(QPointF(18, r.center().y()), 7, 7)
        p.setBrush(dot)
        p.drawEllipse(QPointF(18, r.center().y()), 4, 4)
        x = 32
        if self.bold:
            p.setFont(self.fb)
            p.setPen(TEXT)
            p.drawText(QRectF(x, 0, r.width(), r.height()), Qt.AlignVCenter, self.bold)
            x += text_w(self.fb, self.bold)
        p.setFont(self.f)
        p.setPen(TEXT2)
        p.drawText(QRectF(x, 0, r.width() - x - 14, r.height()), Qt.AlignVCenter,
                   QFontMetricsF(self.f).elidedText(self.text, Qt.ElideRight, r.width() - x - 14))


class PillButton(QPushButton):
    def __init__(self, text, primary, icon):
        super().__init__(text)
        self.primary, self.icon = primary, icon
        self.setCursor(Qt.PointingHandCursor)
        self.setFont(font(15, QFont.DemiBold))
        self.setFixedHeight(44)
        self.setFixedWidth(int(text_w(self.font(), text) + 74))
        self.setAttribute(Qt.WA_Hover)

    def paintEvent(self, _e):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        r = QRectF(self.rect())
        on = self.isEnabled()
        hover = self.underMouse() and on
        if self.primary:
            bg = QColor(BLUE).darker(112) if (self.isDown() or hover) else QColor(BLUE)
            if not on:
                bg = QColor(BLUE)
                bg.setAlpha(140)
            fg = QColor("white")
        else:
            bg = FILL_HI if (self.isDown() or hover) else FILL
            fg = BLUE if on else TEXT2
        if self.isDown():
            r = r.adjusted(1, 1, -1, -1)
        p.setPen(Qt.NoPen)
        p.setBrush(bg)
        p.drawRoundedRect(r, 14, 14)
        tw = text_w(self.font(), self.text())
        x = r.center().x() - (tw + 26) / 2
        ir = QRectF(x, r.center().y() - 9, 18, 18)
        if self.icon == "upload":
            draw_upload(p, ir, fg)
        else:
            draw_icon(p, self.icon, ir, fg)
        p.setFont(self.font())
        p.setPen(fg)
        p.drawText(QRectF(x + 26, r.top(), tw + 4, r.height()), Qt.AlignVCenter | Qt.AlignLeft, self.text())


class SaveInfo(QWidget):
    """Left part of the toolbar: countdown ring + last save / next auto-save."""

    def __init__(self):
        super().__init__()
        self.level, self.text, self.next_text, self.frac = "idle", "Nothing saved yet", "", None
        self.setMinimumWidth(200)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Preferred)

    def set(self, level, text, next_text, frac):
        self.level, self.text, self.next_text, self.frac = level, text, next_text, frac
        self.update()

    def paintEvent(self, _e):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        h = self.height()
        x = 4
        if self.frac is not None:
            ring = QRectF(4, h / 2 - 12, 24, 24)
            p.setPen(QPen(FILL, 3))
            p.drawEllipse(ring)
            p.setPen(QPen(BLUE, 3, Qt.SolidLine, Qt.RoundCap))
            p.drawArc(ring, 90 * 16, int(-360 * 16 * max(0.0, min(1.0, self.frac))))
            x = 42
        dot = {"ok": GREEN, "warn": ORANGE, "err": RED, "busy": BLUE}.get(self.level, TEXT3)
        p.setPen(Qt.NoPen)
        p.setBrush(dot)
        p.drawEllipse(QPointF(x + 3.5, h / 2 - 9), 3.5, 3.5)
        f1, f2 = font(14, QFont.DemiBold), font(13, QFont.Normal)
        avail = self.width() - x - 14
        p.setFont(f1)
        p.setPen(TEXT)
        p.drawText(QPointF(x + 13, h / 2 - 4), QFontMetricsF(f1).elidedText(self.text, Qt.ElideRight, avail))
        p.setFont(f2)
        p.setPen(TEXT2)
        p.drawText(QPointF(x, h / 2 + 15), QFontMetricsF(f2).elidedText(self.next_text, Qt.ElideRight, avail + 13))


class Toolbar(QWidget):
    def __init__(self, on_save, on_open):
        super().__init__()
        self.setAttribute(Qt.WA_TranslucentBackground)
        shadow(self, blur=44, dy=10, alpha=34)
        lay = QHBoxLayout(self)
        lay.setContentsMargins(16, 10, 10, 10)
        lay.setSpacing(10)
        self.info = SaveInfo()
        self.open_btn = PillButton("Open Folder", False, "folder")
        self.save_btn = PillButton("Save & Sync", True, "upload")
        self.save_btn.setFixedWidth(self.save_btn.width() + 10)
        self.open_btn.clicked.connect(on_open)
        self.save_btn.clicked.connect(on_save)
        lay.addWidget(self.info, 1)
        lay.addWidget(self.open_btn)
        lay.addWidget(self.save_btn)
        self.setFixedHeight(64)

    def paintEvent(self, _e):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        p.setPen(QPen(QColor(0, 0, 0, 16), 1))
        p.setBrush(QColor(255, 255, 255, 240))
        p.drawRoundedRect(QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5), 22, 22)


class Toast(QWidget):
    def __init__(self, parent):
        super().__init__(parent)
        self.setAttribute(Qt.WA_TranslucentBackground)
        shadow(self, blur=40, dy=8, alpha=40)
        self.text, self.level = "", "ok"
        self.f = font(14, QFont.DemiBold)
        self.anim = QPropertyAnimation(self, b"pos", self)
        self.anim.setDuration(420)
        self.anim.setEasingCurve(QEasingCurve.OutBack)
        self.hide_timer = QTimer(self, singleShot=True, timeout=self.slide_out)
        self.hide()

    def show_message(self, text, level):
        self.text, self.level = text, level
        w = int(min(self.parent().width() - 40, text_w(self.f, text) + 64))
        self.resize(w, 44)
        x = (self.parent().width() - w) // 2
        self.anim.stop()
        self.anim.setStartValue(QPoint(x, -60))
        self.anim.setEndValue(QPoint(x, 18))
        self.show()
        self.raise_()
        self.anim.start()
        self.hide_timer.start(3800)

    def slide_out(self):
        self.anim.stop()
        self.anim.setStartValue(self.pos())
        self.anim.setEndValue(QPoint(self.x(), -70))
        self.anim.start()

    def paintEvent(self, _e):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        r = QRectF(self.rect())
        p.setPen(Qt.NoPen)
        p.setBrush(QColor(255, 255, 255, 248))
        p.drawRoundedRect(r, 22, 22)
        c = {"ok": GREEN, "warn": ORANGE}.get(self.level, RED)
        p.setBrush(c)
        p.drawEllipse(QPointF(25, r.center().y()), 11, 11)
        pen = QPen(QColor("white"), 2.4, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin)
        p.setPen(pen)
        cy = r.center().y()
        if self.level == "ok":
            p.drawPolyline([QPointF(20, cy), QPointF(23.5, cy + 3.5), QPointF(30, cy - 3.5)])
        else:
            p.drawLine(QPointF(25, cy - 5), QPointF(25, cy + 1))
            p.drawPoint(QPointF(25, cy + 5))
        p.setFont(self.f)
        p.setPen(TEXT)
        p.drawText(r.adjusted(46, 0, -16, 0), Qt.AlignVCenter | Qt.AlignLeft,
                   QFontMetricsF(self.f).elidedText(self.text, Qt.ElideRight, r.width() - 62))


class Backdrop(QWidget):
    """Window background: system grey with soft colour washes."""

    def paintEvent(self, _e):
        p = QPainter(self)
        p.fillRect(self.rect(), BG)
        w, h = self.width(), self.height()
        for cx, cy, rad, col in ((0.1, 0.05, 0.45, QColor(255, 159, 10, 30)),
                                 (0.9, 0.1, 0.45, QColor(10, 132, 255, 28)),
                                 (0.6, 1.0, 0.5, QColor(175, 82, 222, 22))):
            g = QRadialGradient(QPointF(w * cx, h * cy), max(w, h) * rad)
            g.setColorAt(0, col)
            g.setColorAt(1, QColor(col.red(), col.green(), col.blue(), 0))
            p.fillRect(self.rect(), QBrush(g))


class Label(QWidget):
    """Single line of painted text (keeps the look independent of the desktop theme)."""

    def __init__(self, text, f, color, height):
        super().__init__()
        self.text, self.f, self.color = text, f, color
        self.setFixedHeight(height)
        self.setMinimumWidth(int(text_w(f, text)) + 4)

    def set_text(self, t):
        self.text = t
        self.setMinimumWidth(int(text_w(self.f, t)) + 4)
        self.update()

    def paintEvent(self, _e):
        p = QPainter(self)
        p.setRenderHint(QPainter.TextAntialiasing)
        p.setRenderHint(QPainter.Antialiasing)
        p.setFont(self.f)
        p.setPen(self.color)
        p.drawText(QRectF(self.rect()), Qt.AlignLeft | Qt.AlignBottom, self.text)


# ---------- main window ----------
class Dashboard(QMainWindow):
    def __init__(self, engine, icon_path=None):
        super().__init__()
        self.engine = engine
        self.setWindowTitle("Rizobox")
        if icon_path:
            self.setWindowIcon(QIcon(icon_path))
        self.setMinimumSize(720, 480)

        root = Backdrop()
        self.setCentralWidget(root)
        outer = QVBoxLayout(root)
        outer.setContentsMargins(0, 0, 0, 0)
        self.scroll = QScrollArea()
        self.scroll.setWidgetResizable(True)
        self.scroll.setFrameShape(QScrollArea.NoFrame)
        self.scroll.setStyleSheet("QScrollArea, QScrollArea > QWidget > QWidget { background: transparent; }"
                                  "QScrollBar:vertical { width: 0px; }")
        self.scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        outer.addWidget(self.scroll)

        page = QWidget()
        page.setAttribute(Qt.WA_TranslucentBackground)
        self.scroll.setWidget(page)
        pl = QHBoxLayout(page)
        pl.setContentsMargins(0, 0, 0, 0)
        pl.addStretch(1)
        body = QWidget()
        body.setMaximumWidth(1680)
        body.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Preferred)
        pl.addWidget(body, 100)
        pl.addStretch(1)
        self.body_lay = v = QVBoxLayout(body)
        v.setContentsMargins(48, 40, 48, 110)
        v.setSpacing(0)

        # header
        hdr = QHBoxLayout()
        left = QVBoxLayout()
        left.setSpacing(0)
        self.date_lbl = Label(dt.date.today().strftime("%A %-d %B").upper(), font(13, QFont.DemiBold, 0.3), TEXT2, 18)
        left.addWidget(self.date_lbl)
        left.addWidget(Label("Soil Sensors", font(44, QFont.Bold, -1.0), TEXT, 56))
        hdr.addLayout(left)
        hdr.addStretch(1)
        self.pill = StatusPill()
        hdr.addWidget(self.pill, 0, Qt.AlignBottom)
        v.addLayout(hdr)
        v.addSpacing(28)

        # one card per probe (each probe sits in a different soil, so no averages)
        self.grid = QGridLayout()
        self.grid.setSpacing(18)
        v.addLayout(self.grid)
        v.addStretch(1)
        self.cards = []
        self.cols = None

        # floating toolbar + toast
        self.toolbar = Toolbar(self.on_save, self.engine.open_folder)
        self.toolbar.setParent(root)
        self.toast = Toast(root)
        self.last_saved = None
        self.first = True

        QShortcut(QKeySequence("F11"), self, self.toggle_fullscreen)
        QShortcut(QKeySequence("Escape"), self, self.showMaximized)
        self.timer = QTimer(self, interval=1000, timeout=self.refresh)
        self.timer.start()
        self.refresh()

    # ----- layout -----
    def toggle_fullscreen(self):
        self.showMaximized() if self.isFullScreen() else self.showFullScreen()

    def resizeEvent(self, e):
        if e is not None:
            super().resizeEvent(e)
        w = self.centralWidget().width()
        h = self.centralWidget().height()
        tw = min(940, w - 32)
        self.toolbar.setFixedWidth(tw)
        self.toolbar.move((w - tw) // 2, h - self.toolbar.height() - 22)
        self.toolbar.raise_()
        m = 48 if w > 1000 else 20
        top = 40 if h > 700 else 22
        self.body_lay.setContentsMargins(m, top, m, 110)
        self._reflow()
        rows = max(1, -(-len(self.cards) // (self.cols or 3)))
        avail = h - top - 74 - 28 - 104 - 18 * (rows - 1)
        ch = int(max(240, min(380, avail / min(rows, 2))))
        for c in self.cards:
            c.setFixedHeight(ch)

    def _reflow(self):
        if not self.cards:
            return
        w = self.centralWidget().width()
        cols = 3 if w >= 1150 else 2 if w >= 760 else 1
        if cols == self.cols:
            return
        self.cols = cols
        for c in self.cards:
            self.grid.removeWidget(c)
        for i, c in enumerate(self.cards):
            self.grid.addWidget(c, i // cols, i % cols)
        for c in range(3):
            self.grid.setColumnStretch(c, 1 if c < cols else 0)

    # ----- data -----
    def refresh(self):
        s = self.engine.state()
        sensors = s["sensors"]
        if len(self.cards) != len(sensors):
            for c in self.cards:
                c.setParent(None)
            self.cards = [SensorCard(x["name"], x["channels"]) for x in sensors]
            self.cols = None
            self._reflow()
            self.resizeEvent(None)

        hist = s["history"]
        # status pill
        warn = [x for x in sensors if x["error"]]
        if s["error"]:
            e = s["error"][:1].upper() + s["error"][1:]
            self.pill.set("idle" if "waiting" in s["error"].lower() else "err", "", e)
        elif warn:
            n = len(warn)
            self.pill.set("warn", f"{n} sensor{'s need' if n > 1 else ' needs'} attention",
                          f"  ·  Updated {s['updated']}")
        elif s["updated"]:
            self.pill.set("ok", "Live", f"  ·  Updated {s['updated']}")

        # cards
        for i, (card, x) in enumerate(zip(self.cards, sensors)):
            values = {k: x[k] for k, *_ in METRICS}
            if s["error"] or not s["updated"]:
                state = "idle"
            elif x["error"]:
                state = "warn"
            elif all(v is None for v in values.values()):
                state = "nodata"
            else:
                state = "ok"
            card.set_data(values, {k: hist[k][i] if i < len(hist[k]) else [] for k, *_ in METRICS},
                          state, x["error"])

        # toolbar
        sv = s["saved"]
        text = f"{sv['text']}  ·  {sv['at']}" if sv["at"] else sv["text"]
        if s["next_auto_s"] is not None:
            left = s["next_auto_s"]
            nxt = f"Next auto-save in {left // 60}:{left % 60:02d}  ·  {s['data_dir']}"
            frac = left / (s["auto_minutes"] * 60 or 1)
        else:
            nxt, frac = f"Saves when you press Save & Sync  ·  {s['data_dir']}", None
        self.toolbar.info.set(sv["level"], text, nxt, frac)
        b = self.toolbar.save_btn
        b.setEnabled(not s["syncing"])
        b.setText("Syncing…" if s["syncing"] else "Save & Sync")
        key = (sv["text"], sv["level"], sv["at"])
        if not self.first and key != self.last_saved and sv["at"] and sv["level"] in ("ok", "warn", "err"):
            self.toast.show_message(sv["text"], sv["level"])
        self.last_saved = key
        self.first = False

    def on_save(self):
        self.engine.save_and_sync()
        self.refresh()

    def closeEvent(self, e):
        self.timer.stop()
        self.engine.close()
        super().closeEvent(e)


def run(engine, icon_path=None, fullscreen=False):
    import sys
    QApplication.setApplicationName("Rizobox")
    QApplication.setDesktopFileName("rizobox-logger")
    app = QApplication.instance() or QApplication(sys.argv[:1])
    pick_family()
    app.setFont(font(14))
    win = Dashboard(engine, icon_path)
    win.resize(1440, 900)
    win.showFullScreen() if fullscreen else win.showMaximized()
    return app.exec()
