"""Thème clair ou sombre, au choix ou selon le bureau.

Qt 6 ne suit la préférence du bureau qu'avec certains thèmes de plateforme ; sous un
compositeur sans thème Qt (mango, sway…), le thème générique reste clair même quand le
portail XDG annonce « sombre » (vu sur utu le 2026-12-12 : color-scheme = 1). On lit donc
cette préférence au portail (org.freedesktop.appearance color-scheme : 0 aucune,
1 sombre, 2 clair), on suit ses changements, et on applique une palette Fusion.
"""
from __future__ import annotations

from PySide6.QtCore import SLOT, QObject, Qt, Slot
from PySide6.QtDBus import QDBusConnection, QDBusMessage
from PySide6.QtGui import QColor, QPalette
from PySide6.QtWidgets import QApplication

CHOICES = [("Comme le bureau", "system"), ("Clair", "light"), ("Sombre", "dark")]

_PORTAL = ("org.freedesktop.portal.Desktop", "/org/freedesktop/portal/desktop",
           "org.freedesktop.portal.Settings")


def portal_prefers_dark() -> bool | None:
    """True/False selon le portail XDG, None s'il ne dit rien ou n'est pas joignable."""
    msg = QDBusMessage.createMethodCall(*_PORTAL, "ReadOne")
    msg.setArguments(["org.freedesktop.appearance", "color-scheme"])
    reply = QDBusConnection.sessionBus().call(msg, timeout=1000)
    if reply.type() != QDBusMessage.ReplyMessage or not reply.arguments():
        return None
    value = reply.arguments()[0]
    while hasattr(value, "variant"):          # v(v(u)) selon la version du portail
        value = value.variant()
    return {1: True, 2: False}.get(value) if isinstance(value, int) else None


def dark_palette() -> QPalette:
    p = QPalette()
    base, window, text = QColor(30, 30, 32), QColor(43, 43, 46), QColor(230, 230, 230)
    for group in (QPalette.Active, QPalette.Inactive):
        p.setColor(group, QPalette.Window, window)
        p.setColor(group, QPalette.WindowText, text)
        p.setColor(group, QPalette.Base, base)
        p.setColor(group, QPalette.AlternateBase, QColor(52, 52, 56))
        p.setColor(group, QPalette.ToolTipBase, window)
        p.setColor(group, QPalette.ToolTipText, text)
        p.setColor(group, QPalette.PlaceholderText, QColor(150, 150, 155))
        p.setColor(group, QPalette.Text, text)
        p.setColor(group, QPalette.Button, QColor(55, 55, 60))
        p.setColor(group, QPalette.ButtonText, text)
        p.setColor(group, QPalette.BrightText, QColor(255, 90, 90))
        p.setColor(group, QPalette.Light, QColor(75, 75, 80))
        p.setColor(group, QPalette.Midlight, QColor(62, 62, 66))
        p.setColor(group, QPalette.Mid, QColor(45, 45, 48))
        p.setColor(group, QPalette.Dark, QColor(20, 20, 22))
        p.setColor(group, QPalette.Shadow, QColor(0, 0, 0))
        p.setColor(group, QPalette.Highlight, QColor(42, 110, 175))
        p.setColor(group, QPalette.HighlightedText, QColor(255, 255, 255))
        p.setColor(group, QPalette.Link, QColor(110, 170, 240))
        p.setColor(group, QPalette.LinkVisited, QColor(170, 140, 230))
    disabled = QColor(120, 120, 125)
    for role in (QPalette.WindowText, QPalette.Text, QPalette.ButtonText, QPalette.HighlightedText):
        p.setColor(QPalette.Disabled, role, disabled)
    for role in (QPalette.Window, QPalette.Base, QPalette.AlternateBase, QPalette.Button,
                 QPalette.Highlight, QPalette.Light, QPalette.Midlight, QPalette.Mid,
                 QPalette.Dark, QPalette.Shadow, QPalette.PlaceholderText):
        p.setColor(QPalette.Disabled, role, p.color(QPalette.Active, role))
    p.setColor(QPalette.Disabled, QPalette.Highlight, QColor(70, 70, 75))
    return p


def wants_dark(choice: str) -> bool:
    if choice in ("dark", "light"):
        return choice == "dark"
    if QApplication.styleHints().colorScheme() == Qt.ColorScheme.Dark:
        return True
    return bool(portal_prefers_dark())


class Theme(QObject):
    """Applique le choix (system / light / dark) et suit le bureau en mode « system »."""

    def __init__(self, app: QApplication, choice: str = "system") -> None:
        super().__init__(app)
        self.app, self.choice = app, choice
        self.dark = False
        app.setStyle("Fusion")                 # palette complète et identique partout
        app.styleHints().colorSchemeChanged.connect(lambda _s: self.apply())
        QDBusConnection.sessionBus().connect(*_PORTAL, "SettingChanged", self,
                                             SLOT("_on_portal(QDBusMessage)"))
        self.apply()

    def set_choice(self, choice: str) -> None:
        self.choice = choice
        self.apply()

    def apply(self) -> None:
        self.dark = wants_dark(self.choice)
        self.app.setPalette(dark_palette() if self.dark else self.app.style().standardPalette())
        self.app.setStyleSheet(self.app.styleSheet())     # repasse les palette(...) du style

    @Slot(QDBusMessage)
    def _on_portal(self, msg: QDBusMessage) -> None:
        args = msg.arguments()
        if self.choice == "system" and args[:2] == ["org.freedesktop.appearance", "color-scheme"]:
            self.apply()
