"""Fenêtre principale, icône de la zone de notification et point d'entrée."""

from __future__ import annotations

import argparse
import os
import signal
import socket
import sys

from PySide6.QtCore import QLibraryInfo, QLocale, QSize, QSocketNotifier, Qt, QTimer, QTranslator
from PySide6.QtGui import QAction, QCloseEvent, QGuiApplication, QKeySequence, QShortcut
from PySide6.QtNetwork import QLocalServer, QLocalSocket
from PySide6.QtWidgets import (QApplication, QFrame, QHBoxLayout, QLabel, QListWidget,
                               QMainWindow, QMenu, QMessageBox, QPushButton, QStackedWidget,
                               QSystemTrayIcon, QVBoxLayout, QWidget)

from . import APP_NAME, __version__, engines
from .backend import (ERROR, EXTERNAL, PULL_CANCELLED, PULL_OK, RUNNING, STARTING, STATE_HINTS,
                      STATE_LABELS, STOPPED, Backend)
from .chat import ChatPage
from .config import Settings
from .engine_page import EnginePage
from .icons import STATE_COLORS, STATE_SYMBOLS, app_icon
from .theme import Theme
from .models_page import ModelsPage
from .monitor_page import MonitorPage
from .pages import LogPage, SettingsPage

STYLE = """
QFrame#user { background: palette(highlight); border-radius: 10px; }
QFrame#user QLabel { color: palette(highlighted-text); }
QFrame#assistant { background: palette(alternate-base); border-radius: 10px; }
QLabel#think { color: palette(placeholder-text); font-style: italic; }
QLabel#meta { color: palette(placeholder-text); }
QFrame#tile { background: palette(alternate-base); border-radius: 8px; }
QLabel#banner { background: palette(alternate-base); border-left: 3px solid #e8a33d; padding: 6px; }
QListWidget#nav { border: none; background: transparent; }
QListWidget#nav::item { padding-left: 8px; border-radius: 6px; }
QListWidget#nav::item:selected { background: palette(highlight); color: palette(highlighted-text); }
QFrame#side { border-right: 1px solid palette(mid); }
"""

PAGES = ["Discussion", "Modèles", "Moteur", "Moniteur", "Journal", "Réglages"]


class MainWindow(QMainWindow):
    def __init__(self, backend: Backend) -> None:
        super().__init__()
        self.backend = backend
        self.really_quit = False
        self.tray: QSystemTrayIcon | None = None
        self.setWindowTitle("OVMS")
        self.resize(1040, 720)

        self.chat = ChatPage(backend)
        self.models = ModelsPage(backend)
        self.engine = EnginePage(backend)
        self.monitor = MonitorPage(backend)
        self.server = LogPage(backend)
        self.settings_page = SettingsPage(backend)
        self.stack = QStackedWidget()
        self.nav = QListWidget()
        self.nav.setObjectName("nav")
        self.nav.setAccessibleName("Navigation")
        for i, (name, page) in enumerate(zip(PAGES, (self.chat, self.models, self.engine, self.monitor,
                                                     self.server, self.settings_page))):
            self.stack.addWidget(page)
            self.nav.addItem(f"{name}")
            self.nav.item(i).setToolTip(f"{name} (Ctrl+{i + 1})")
            self.nav.item(i).setSizeHint(QSize(0, self.fontMetrics().lineSpacing() * 2))
            QShortcut(QKeySequence(f"Ctrl+{i + 1}"), self, lambda i=i: self.nav.setCurrentRow(i))
        self.nav.currentRowChanged.connect(self.stack.setCurrentIndex)
        self.nav.setCurrentRow(0)

        # pied de la barre latérale : état du serveur, toujours visible
        self.title = QLabel()
        self.title.setWordWrap(True)
        self.state_label = QLabel()
        self.state_label.setAccessibleName("État du serveur")
        self.state_label.setWordWrap(True)
        self.devices_label = QLabel()
        self.devices_label.setObjectName("meta")
        self.devices_label.setWordWrap(True)
        self.toggle_btn = QPushButton()
        self.toggle_btn.clicked.connect(backend.toggle)
        self.copy_btn = QPushButton("Copier l'URL")
        self.copy_btn.setToolTip("Copie l'adresse de l'API compatible OpenAI")
        self.copy_btn.clicked.connect(self.copy_url)

        side = QFrame()
        side.setObjectName("side")
        side.setFixedWidth(self.fontMetrics().horizontalAdvance("M") * 16)
        sv = QVBoxLayout(side)
        sv.addWidget(self.title)
        sv.addWidget(self.nav, 1)
        sv.addWidget(self.state_label)
        sv.addWidget(self.devices_label)
        sv.addWidget(self.toggle_btn)
        sv.addWidget(self.copy_btn)

        central = QWidget()
        h = QHBoxLayout(central)
        h.setContentsMargins(0, 0, 0, 0)
        h.addWidget(side)
        h.addWidget(self.stack, 1)
        self.setCentralWidget(central)

        backend.state_changed.connect(self.on_state)
        backend.devices_changed.connect(lambda _d: self.on_state(backend.state))
        self.on_state(backend.state)

    def show_page(self, page: QWidget) -> None:
        self.nav.setCurrentRow(self.stack.indexOf(page))
        self.bring_up()

    def copy_url(self) -> None:
        QGuiApplication.clipboard().setText(self.backend.settings.api_url)
        self.statusBar().showMessage("URL de l'API copiée : " + self.backend.settings.api_url, 3000)

    def on_state(self, state: str) -> None:
        self.setWindowIcon(app_icon(state))
        s = self.backend.settings
        self.title.setText(f"<b>OVMS</b><br><span>{engines.describe(s['engine'], s['ovms_bin'])}</span>")
        color, sym = STATE_COLORS[state], STATE_SYMBOLS[state]
        port = f" · :{s['rest_port']}" if state in (RUNNING, EXTERNAL, STARTING) else ""
        self.state_label.setText(f'<span style="color:{color}">{sym}</span> <b>{STATE_LABELS[state]}</b>{port}')
        self.state_label.setToolTip(STATE_HINTS.get(state, ""))
        seen = self.backend.devices
        missing = self.backend.missing_devices()
        self.devices_label.setText((" · ".join(sorted(seen)) if seen else "")
                                   + (f"<br>⚠ {', '.join(sorted(missing))} absent" if missing else ""))
        self.toggle_btn.setText("Arrêter" if state in (RUNNING, STARTING) else "Démarrer")
        self.toggle_btn.setEnabled(state != EXTERNAL)
        self.copy_btn.setEnabled(state in (RUNNING, EXTERNAL))

    def bring_up(self) -> None:
        self.show()
        self.setWindowState(self.windowState() & ~Qt.WindowMinimized)
        self.raise_()
        self.activateWindow()

    def closeEvent(self, event: QCloseEvent) -> None:
        if self.really_quit:
            event.accept()
            return
        if self.tray is not None and self.tray.isVisible():
            # Comme Ollama : fermer la fenêtre laisse l'application dans la zone de notification.
            event.ignore()
            self.hide()
            return
        answer = QMessageBox.question(
            self, "Fermer OVMS",
            "Aucune zone de notification n'est disponible.\n\n"
            "Arrêter le serveur et quitter ?\n(« Non » : la fenêtre se ferme, le serveur continue ; "
            "relancez ovms-gui pour la rouvrir.)")
        if answer == QMessageBox.Yes:
            event.accept()
            self.really_quit = True
            QApplication.instance().quit()
        else:
            event.ignore()
            self.hide()


class Tray(QSystemTrayIcon):
    def __init__(self, backend: Backend, window: MainWindow) -> None:
        super().__init__(app_icon(backend.state))
        self.backend = backend
        self.window = window
        menu = QMenu()
        self.status_action = menu.addAction("")
        self.status_action.setEnabled(False)
        self.warn_action = menu.addAction("")
        self.warn_action.setEnabled(False)
        self.pull_action = menu.addAction("")
        self.pull_action.setEnabled(False)
        menu.addSeparator()
        menu.addAction("Ouvrir la discussion", lambda: window.show_page(window.chat))
        self.toggle_action = menu.addAction("Démarrer le serveur", backend.toggle)
        self.models_menu = menu.addMenu("Modèles")
        self.models_menu.aboutToShow.connect(self.fill_models)
        menu.addAction("Gérer les modèles…", lambda: window.show_page(window.models))
        menu.addAction("Moteur…", lambda: window.show_page(window.engine))
        menu.addSeparator()
        menu.addAction("Copier l'URL de l'API", window.copy_url)
        menu.addAction("Journal", lambda: window.show_page(window.server))
        menu.addAction("Réglages", lambda: window.show_page(window.settings_page))
        menu.addSeparator()
        menu.addAction("Quitter (arrête le serveur)", self.quit)
        self.menu = menu
        self.setContextMenu(menu)
        self.activated.connect(self.on_activated)
        backend.state_changed.connect(self.on_state)
        backend.devices_changed.connect(lambda _d: self.on_state(backend.state))
        backend.models_changed.connect(self.fill_models)
        backend.pull_progress.connect(self.on_pull_progress)
        backend.pull_finished.connect(self.on_pull_finished)
        self.pull_action.setVisible(False)
        self.on_state(backend.state)
        self.fill_models()

    def on_state(self, state: str) -> None:
        previous = getattr(self, "_state", None)
        self._state = state
        s = self.backend.settings
        self.setIcon(app_icon(state))
        self.setToolTip(f"OVMS : {STATE_LABELS[state]}")
        self.status_action.setText(f"{STATE_SYMBOLS[state]} OVMS ({engines.describe(s['engine'], s['ovms_bin'])}) : "
                                   f"{STATE_LABELS[state]}")
        missing = self.backend.missing_devices()
        self.warn_action.setText(f"⚠ {', '.join(sorted(missing))} absent pour OVMS")
        self.warn_action.setVisible(bool(missing))
        self.toggle_action.setText("Arrêter le serveur" if state in (RUNNING, STARTING)
                                   else "Démarrer le serveur")
        self.toggle_action.setEnabled(state != EXTERNAL)
        if state == ERROR and previous != ERROR:
            self.showMessage("OVMS", "Le serveur s'est arrêté sur une erreur. Voir le journal.",
                             QSystemTrayIcon.Warning)

    def fill_models(self) -> None:
        self.models_menu.clear()
        models = self.backend.local_models(with_size=False)
        if not models:
            self.models_menu.addAction("Aucun modèle installé").setEnabled(False)
        for m in models:
            action = QAction(m.name, self.models_menu)
            action.setCheckable(True)
            action.setChecked(m.enabled)
            action.triggered.connect(lambda checked, name=m.name: self.set_enabled(name, checked))
            self.models_menu.addAction(action)

    def set_enabled(self, name: str, enabled: bool) -> None:
        ok, out = self.backend.enable(name) if enabled else self.backend.disable(name)
        if not ok:
            self.fill_models()                 # la case reflète l'état réel, pas le clic
            self.showMessage("OVMS", out or "La commande ovms a échoué.", QSystemTrayIcon.Warning)

    def on_pull_progress(self, _done: int) -> None:
        self.pull_action.setText(f"↓ {self.backend.pull_name}…")
        self.pull_action.setVisible(True)

    def on_pull_finished(self, status: str, name: str) -> None:
        self.pull_action.setVisible(False)
        text = {PULL_OK: "téléchargement terminé.", PULL_CANCELLED: "téléchargement annulé."}
        self.showMessage("OVMS", f"{name} : " + text.get(status, "téléchargement en échec."))

    def on_activated(self, reason) -> None:
        # Sous Wayland, la fenêtre n'est presque jamais « active » après un clic dans la barre :
        # un seul comportement, honnête, « afficher ».
        if reason in (QSystemTrayIcon.Trigger, QSystemTrayIcon.DoubleClick):
            self.window.bring_up()

    def quit(self) -> None:
        self.window.really_quit = True
        QApplication.instance().quit()


def _install_translator(app: QApplication) -> None:
    """Boutons et menus standard de Qt en français (Oui/Non, Annuler, menus contextuels)."""
    tr = QTranslator(app)
    if tr.load(QLocale(QLocale.French), "qtbase", "_",
               QLibraryInfo.path(QLibraryInfo.TranslationsPath)):
        app.installTranslator(tr)


def _install_signal_handlers(app: QApplication) -> None:
    """Ctrl+C / SIGTERM : sortie propre (et arrêt du serveur), sans réveil périodique.
    Le signal écrit dans une socket que la boucle Qt surveille : Python reprend la main."""
    rsock, wsock = socket.socketpair()
    rsock.setblocking(False)
    wsock.setblocking(False)
    signal.set_wakeup_fd(wsock.fileno(), warn_on_full_buffer=False)
    notifier = QSocketNotifier(rsock.fileno(), QSocketNotifier.Read, app)
    notifier.activated.connect(lambda *_: rsock.recv(64))
    app._signal_sockets = (rsock, wsock, notifier)      # garder en vie
    for sig in (signal.SIGINT, signal.SIGTERM):
        signal.signal(sig, lambda *_: app.quit())


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog=APP_NAME, description="Interface de bureau pour OpenVINO Model Server")
    parser.add_argument("--hidden", action="store_true", help="démarrer réduit dans la zone de notification")
    parser.add_argument("--version", action="version", version=f"{APP_NAME} {__version__}")
    remote = parser.add_mutually_exclusive_group()
    remote.add_argument("--stop-server", action="store_true",
                        help="arrêter le serveur OVMS de l'instance en cours (libère le GPU) et attendre l'arrêt")
    remote.add_argument("--start-server", action="store_true",
                        help="démarrer le serveur OVMS (lance l'application dans le tray si besoin)")
    remote.add_argument("--status", action="store_true", help="afficher l'état du serveur")
    args, qt_args = parser.parse_known_args(sys.argv[1:] if argv is None else argv)

    app = QApplication([APP_NAME, *qt_args])
    app.setApplicationName(APP_NAME)
    app.setApplicationDisplayName("OVMS")
    QGuiApplication.setDesktopFileName(APP_NAME)
    app.setQuitOnLastWindowClosed(False)
    app.setWindowIcon(app_icon())
    app.setStyleSheet(STYLE)
    _install_translator(app)

    # --- instance unique : un second lancement ré-affiche la fenêtre existante ---
    # Pilotage à distance (geshtu, pause-ia…) : --stop-server ne répond qu'une fois OVMS arrêté.
    socket_name = f"{APP_NAME}-{os.getuid()}"
    command = ("stop" if args.stop_server else "start" if args.start_server
               else "status" if args.status else "show")
    probe = QLocalSocket()
    probe.connectToServer(socket_name)
    if probe.waitForConnected(1500):
        probe.write(command.encode() + b"\n")
        probe.waitForBytesWritten(500)
        if command != "show":
            answer = b""
            while b"\n" not in answer and probe.waitForReadyRead(30000):
                answer += bytes(probe.readAll())
            print(answer.decode().strip() or "pas de réponse")
            return 0 if answer.strip() else 1
        return 0
    if probe.error() == QLocalSocket.LocalSocketError.SocketTimeoutError:
        print("ovms-gui : une instance existe mais ne répond pas.", file=sys.stderr)
        return 1
    if command in ("stop", "status"):          # aucune instance : rien à arrêter
        print(STOPPED)
        return 0
    if command == "start":
        args.hidden = True
    QLocalServer.removeServer(socket_name)
    ipc = QLocalServer()
    ipc.listen(socket_name)

    settings = Settings()
    app.ovms_theme = Theme(app, settings["theme"])
    backend = Backend(settings)
    window = MainWindow(backend)

    def serve(conn: QLocalSocket) -> None:
        def answer(state: str) -> None:
            conn.write(state.encode() + b"\n")
            conn.flush()
            conn.disconnectFromServer()

        def handle() -> None:
            if not conn.canReadLine():
                return
            cmd = bytes(conn.readLine()).decode().strip()
            if cmd == "stop":
                window.chat.stop()
                if backend.is_managed():
                    # réponse une fois le processus réellement terminé, sans geler la fenêtre
                    backend.proc.finished.connect(lambda *_: answer(STOPPED), Qt.SingleShotConnection)
                    backend.stop()
                    return
                return answer(STOPPED if backend.state != EXTERNAL else EXTERNAL)
            if cmd == "start":
                backend.start()
            elif cmd != "status":
                window.bring_up()
            answer(backend.state)
        conn.readyRead.connect(handle)
        conn.disconnected.connect(conn.deleteLater)
        handle()

    def on_ipc() -> None:
        while (conn := ipc.nextPendingConnection()) is not None:
            serve(conn)
    ipc.newConnection.connect(on_ipc)

    def make_tray() -> bool:
        if window.tray is None and QSystemTrayIcon.isSystemTrayAvailable():
            window.tray = Tray(backend, window)
            window.tray.show()
        return window.tray is not None

    if not make_tray():
        # Pas d'hôte StatusNotifier (barre sans zone de notification) : on réessaie plus tard.
        retry = QTimer(window, interval=5000)
        retry.timeout.connect(lambda: make_tray() and retry.stop())
        retry.start()

    if not args.hidden:
        window.show()
    if not backend.ovms:
        window.nav.setCurrentRow(PAGES.index("Moteur"))      # sans forcer l'affichage (--hidden)
    elif settings["start_server_on_launch"] or args.start_server:
        # Démarrer seulement une fois le port sondé : un serveur externe y répond peut-être déjà.
        def autostart() -> None:
            if backend.state != EXTERNAL:
                backend.start()
        if backend.has_probed:
            autostart()
        else:
            backend.probed.connect(autostart, Qt.SingleShotConnection)

    def shutdown() -> None:
        window.chat.stop()
        window.engine.cancel_task()
        backend.cancel_pull()
        backend.stop(wait=True)
    app.aboutToQuit.connect(shutdown)
    _install_signal_handlers(app)

    return app.exec()
