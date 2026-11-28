"""Test fonctionnel de bout en bout avec le faux ovms (QT_QPA_PLATFORM=offscreen)."""
import os, sys, tempfile, time
from pathlib import Path

tmp = Path(tempfile.mkdtemp())
os.environ.update(QT_QPA_PLATFORM="offscreen", XDG_CONFIG_HOME=str(tmp / "cfg"), XDG_DATA_HOME=str(tmp / "data"))
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication
from ovms_gui import backend as B
from ovms_gui.app import MainWindow, STYLE
from ovms_gui.config import Settings, set_autostart, autostart_enabled

app = QApplication([])
app.setStyleSheet(STYLE)

def wait(cond, ms=8000, what=""):
    t = time.time()
    while time.time() - t < ms / 1000:
        app.processEvents(); QTest.qWait(20)
        if cond(): return
    raise AssertionError("timeout: " + what)

os.chmod(Path(__file__).parent / "fake_ovms.py", 0o755)
s = Settings()
s["ovms_bin"] = str(Path(__file__).parent / "fake_ovms.py"); s["rest_port"] = 18765
be = B.Backend(s)
logs = []; be.log_line.connect(logs.append)
w = MainWindow(be); w.show()

assert be.supports("idle_unload_timeout_seconds") and "FAKE" in be.version()
assert "--idle_unload_timeout_seconds" in be.server_args() and "127.0.0.1" in be.server_args()

# pull -> activé automatiquement
prog = []; be.pull_progress.connect(prog.append)
w.models.source.setText("OpenVINO/Qwen3-test-ov"); w.models.on_pull_clicked()
assert w.models.progress_label.text() == "Connexion…"
wait(lambda: not be.pulling(), what="pull")
from ovms_gui.models_page import repo_total_size
info = {"siblings": [{"rfilename": "a.Q4_K_M.gguf", "size": 10}, {"rfilename": "a.Q8_0.gguf", "size": 99}, {"rfilename": "README.md", "size": 1}]}
assert repo_total_size(info) == 110 and repo_total_size(info, "a.Q4_K_M.gguf") == 11
w.models._pull_total = 4096; w.models._on_pull_progress(2048); assert w.models.progress.value() == 500
log = (tmp / "data/ovms-gui/logs/ovms-gui.log").read_text(); assert "[pull] $" in log and "downloading 3/3" in log
ms = be.local_models(); assert [m.name for m in ms] == ["OpenVINO/Qwen3-test-ov"], ms
assert ms[0].enabled and ms[0].task == "text_generation" and ms[0].size >= 2048
assert w.models.table.rowCount() == 1 and w.chat.model_box.currentText() == "OpenVINO/Qwen3-test-ov"
# pull en échec
w.models.source.setText("x/inexistant"); w.models.on_pull_clicked()
wait(lambda: not be.pulling()); assert "Échec" in w.models.log.toPlainText()
assert "Échec" in w.models.progress_label.text()
assert w.models.pull_btn.text() == "Télécharger"

# chat serveur arrêté -> démarrage automatique puis réponse en streaming
assert be.state == B.STOPPED
w.chat.input.setPlainText("salut"); w.chat.on_send_clicked()
wait(lambda: be.state == B.RUNNING, what="server start")
wait(lambda: len(w.chat.messages) == 2, what="chat answer")
assert w.chat.messages[1]["content"] == "**Bonjour** — vous avez dit : salut", w.chat.messages
assert w.chat.send_btn.text() == "Envoyer"
wait(lambda: be.served == {"OpenVINO/Qwen3-test-ov"}, what="served")
w.models.refresh(); assert w.models.table.item(0, 4).text() == "Servi"

# device, désactivation, suppression
ok, out = be.set_device("OpenVINO/Qwen3-test-ov", "GPU"); assert ok, out
assert be.local_models()[0].device == "GPU"
ok, _ = be.disable("OpenVINO/Qwen3-test-ov"); assert ok and not be.local_models()[0].enabled
assert w.chat.model_box.count() == 0
ok, out = be.delete("OpenVINO/Qwen3-test-ov"); assert ok, out
assert be.local_models() == [] and not (s.repo / "OpenVINO").exists()
assert be.delete("../..")[0] is False

# erreur HTTP côté chat
w.chat.model_box.addItem("casse"); w.chat.input.setPlainText("x"); w.chat.on_send_clicked()
wait(lambda: w.chat.reply is None and w.chat.bubble is None, what="chat error")
assert len(w.chat.messages) == 2, w.chat.messages

# réglages : changement de port -> redémarrage
w.settings_page.port.setValue(18766); w.settings_page.save()
wait(lambda: be.state == B.RUNNING and "18766" in be.last_command, what="restart")
set_autostart(True, "ovms-gui"); assert autostart_enabled(); set_autostart(False, "")

# plantage -> état erreur ; arrêt propre -> arrêté
os.kill(be.proc.processId(), 9); wait(lambda: be.state == B.ERROR, what="crash")
be.start(); wait(lambda: be.state == B.RUNNING)
be.stop(); wait(lambda: be.state == B.STOPPED, what="stop")
assert oct((tmp / "cfg/ovms-gui/settings.json").stat().st_mode)[-3:] == "600"
w.grab().save(str(tmp / "win.png")); print("TOUT EST OK", tmp)
