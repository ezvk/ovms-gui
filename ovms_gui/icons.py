"""Icônes dessinées à la volée (aucun fichier image à distribuer)."""

from __future__ import annotations

from PySide6.QtCore import QRectF, Qt
from PySide6.QtGui import QColor, QFont, QIcon, QPainter, QPixmap

from .backend import ERROR, EXTERNAL, RUNNING, STARTING, STOPPED

STATE_COLORS = {
    STOPPED: "#8a8f98",
    STARTING: "#e8a33d",
    RUNNING: "#3fb950",
    EXTERNAL: "#3fb950",
    ERROR: "#f85149",
}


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
        p.drawEllipse(QRectF(size - d + m, size - d + m, d - 2 * m, d - 2 * m))
    p.end()
    return pm


def app_icon(state: str | None = None) -> QIcon:
    icon = QIcon()
    for size in (22, 32, 48, 64, 128):
        icon.addPixmap(_pixmap(size, state))
    return icon
