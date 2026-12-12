"""Icônes dessinées à la volée (aucun fichier image à distribuer)."""

from __future__ import annotations

from functools import lru_cache

from PySide6.QtCore import QRectF, Qt
from PySide6.QtGui import QColor, QFont, QIcon, QPainter, QPen, QPixmap

from .backend import ERROR, EXTERNAL, RUNNING, STARTING, STOPPED

STATE_COLORS = {
    STOPPED: "#8a8f98",
    STARTING: "#e8a33d",
    RUNNING: "#3fb950",
    EXTERNAL: "#58a6ff",
    ERROR: "#f85149",
}
# L'état ne passe jamais par la couleur seule : chaque état a aussi sa forme.
STATE_SYMBOLS = {STOPPED: "○", STARTING: "◐", RUNNING: "●", EXTERNAL: "◈", ERROR: "✖"}


def _pixmap(size: int, state: str | None) -> QPixmap:
    pm = QPixmap(size, size)
    pm.fill(Qt.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.Antialiasing)
    p.setPen(Qt.NoPen)
    p.setBrush(QColor("#5b3fd6"))
    p.drawRoundedRect(QRectF(0, 0, size, size), size * 0.24, size * 0.24)
    font = QFont("Sans Serif")
    font.setBold(True)
    font.setPixelSize(int(size * 0.46))
    p.setFont(font)
    p.setPen(QColor("white"))
    p.drawText(QRectF(0, -size * 0.04, size, size), Qt.AlignCenter, "OV")
    if state is not None:
        d = size * 0.40
        p.setPen(Qt.NoPen)
        p.setBrush(QColor("#1b1b1f"))
        p.drawEllipse(QRectF(size - d, size - d, d, d))
        p.setBrush(QColor(STATE_COLORS[state]))
        m = d * 0.16
        inner = QRectF(size - d + m, size - d + m, d - 2 * m, d - 2 * m)
        if state == STOPPED:                      # anneau
            p.setBrush(Qt.NoBrush)
            pen = QPen(QColor(STATE_COLORS[state]))
            pen.setWidthF(max(1.0, d * 0.14))
            p.setPen(pen)
            p.drawEllipse(inner.adjusted(d * 0.07, d * 0.07, -d * 0.07, -d * 0.07))
        else:
            p.drawEllipse(inner)
        if state == ERROR:                        # croix blanche
            pen = QPen(QColor("white"))
            pen.setWidthF(max(1.0, d * 0.13))
            p.setPen(pen)
            c = inner.adjusted(d * 0.2, d * 0.2, -d * 0.2, -d * 0.2)
            p.drawLine(c.topLeft(), c.bottomRight())
            p.drawLine(c.topRight(), c.bottomLeft())
    p.end()
    return pm


@lru_cache(maxsize=None)
def app_icon(state: str | None = None) -> QIcon:
    icon = QIcon()
    for size in (22, 32, 48, 64, 128):
        icon.addPixmap(_pixmap(size, state))
    return icon
