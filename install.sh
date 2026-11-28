#!/bin/sh
# Installe ovms-gui pour l'utilisateur courant : venv local, lanceur, entrée de menu, icône.
#   sh install.sh
set -e
cd "$(dirname "$0")"
HERE=$(pwd)
DATA="${XDG_DATA_HOME:-$HOME/.local/share}"

python3 -m venv .venv
.venv/bin/pip install --quiet --upgrade pip
.venv/bin/pip install --quiet -e .

mkdir -p "$HOME/.local/bin" "$DATA/applications" "$DATA/icons/hicolor/128x128/apps"
ln -sf "$HERE/.venv/bin/ovms-gui" "$HOME/.local/bin/ovms-gui"

QT_QPA_PLATFORM=offscreen .venv/bin/python - "$DATA/icons/hicolor/128x128/apps/ovms-gui.png" <<'PY'
import sys
from PySide6.QtWidgets import QApplication
app = QApplication([])
from ovms_gui.icons import _pixmap
_pixmap(128, None).save(sys.argv[1])
PY

cat > "$DATA/applications/ovms-gui.desktop" <<DESKTOP
[Desktop Entry]
Type=Application
Name=OVMS
GenericName=OpenVINO Model Server
Comment=Serveur de modèles OpenVINO : tray, modèles, chat
Exec=$HERE/.venv/bin/ovms-gui
Icon=ovms-gui
Categories=Utility;Science;
StartupWMClass=ovms-gui
DESKTOP

echo "Installé. Lancez : ovms-gui   (ou « OVMS » depuis votre lanceur d'applications)"
