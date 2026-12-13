from pathlib import Path
from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QIcon, QLinearGradient, QPainter, QPainterPath, QPen, QPixmap


def render_chart_pixmap(size: int = 256) -> QPixmap:
    """Renders a crisp dark-slate badge with a bright blue upward-trending line chart."""
    pm = QPixmap(size, size)
    pm.fill(Qt.transparent)

    p = QPainter(pm)
    p.setRenderHint(QPainter.Antialiasing, True)

    pad = size * 0.06
    rect = QRectF(pad, pad, size - 2 * pad, size - 2 * pad)
    radius = size * 0.20

    # Background card gradient
    bg_grad = QLinearGradient(rect.topLeft(), rect.bottomRight())
    bg_grad.setColorAt(0.0, QColor("#0f172a"))
    bg_grad.setColorAt(1.0, QColor("#1e293b"))
    p.setBrush(bg_grad)
    p.setPen(QPen(QColor("#334155"), max(1.5, size * 0.025)))
    p.drawRoundedRect(rect, radius, radius)

    # Subtle chart gridlines
    grid_pen = QPen(QColor("#263449"), max(1.0, size * 0.012))
    p.setPen(grid_pen)
    inner_left = size * 0.18
    inner_right = size * 0.82
    inner_top = size * 0.22
    inner_bottom = size * 0.78

    for frac in (0.25, 0.50, 0.75):
        y = inner_top + (inner_bottom - inner_top) * frac
        p.drawLine(QPointF(inner_left, y), QPointF(inner_right, y))
        x = inner_left + (inner_right - inner_left) * frac
        p.drawLine(QPointF(x, inner_top), QPointF(x, inner_bottom))

    # Upward market trendline coordinates (normalized 0..1 inside chart area)
    norm_pts = [
        (0.00, 0.86),
        (0.22, 0.72),
        (0.38, 0.78),
        (0.60, 0.46),
        (0.76, 0.52),
        (1.00, 0.14),
    ]
    pts = [
        QPointF(
            inner_left + nx * (inner_right - inner_left),
            inner_top + ny * (inner_bottom - inner_top),
        )
        for nx, ny in norm_pts
    ]

    # Translucent blue area under the upward curve
    area_path = QPainterPath(QPointF(pts[0].x(), inner_bottom))
    for pt in pts:
        area_path.lineTo(pt)
    area_path.lineTo(QPointF(pts[-1].x(), inner_bottom))
    area_path.closeSubpath()

    area_grad = QLinearGradient(0, inner_top, 0, inner_bottom)
    area_grad.setColorAt(0.0, QColor(56, 189, 248, 115))
    area_grad.setColorAt(1.0, QColor(2, 132, 199, 10))
    p.fillPath(area_path, area_grad)

    # Bright blue upward trend line
    line_path = QPainterPath(pts[0])
    for pt in pts[1:]:
        line_path.lineTo(pt)

    line_pen = QPen(QColor("#38bdf8"), max(2.2, size * 0.068))
    line_pen.setCapStyle(Qt.RoundCap)
    line_pen.setJoinStyle(Qt.RoundJoin)
    p.setPen(line_pen)
    p.setBrush(Qt.NoBrush)
    p.drawPath(line_path)

    # Highlight dot at the upper-right peak
    peak = pts[-1]
    glow_r = max(3.0, size * 0.085)
    p.setPen(Qt.NoPen)
    p.setBrush(QColor(56, 189, 248, 95))
    p.drawEllipse(peak, glow_r, glow_r)

    dot_r = max(2.0, size * 0.048)
    p.setBrush(QColor("#e0f2fe"))
    p.drawEllipse(peak, dot_r, dot_r)

    p.end()
    return pm


def build_app_icon(ico_path: Path | None = None) -> QIcon:
    """Builds a multi-size QIcon and optionally writes an .ico file for Windows / PyInstaller."""
    icon = QIcon()
    sizes = [16, 24, 32, 48, 64, 128, 256]
    for s in sizes:
        icon.addPixmap(render_chart_pixmap(s))

    if ico_path is not None:
        try:
            ico_path.parent.mkdir(parents=True, exist_ok=True)
            render_chart_pixmap(256).save(str(ico_path), "ICO")
        except Exception:
            pass

    return icon