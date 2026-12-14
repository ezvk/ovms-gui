"""Test fonctionnel de bout en bout avec le faux ovms (QT_QPA_PLATFORM=offscreen).

Lancement : python tests/test_gui.py   (affiche « TOUT EST OK » à la fin)
"""
import os, sys, tempfile, threading, time
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from functools import partial
from pathlib import Path

HERE = Path(__file__).resolve().parent
tmp = Path(tempfile.mkdtemp(prefix="ovms-gui-test-"))
# Faux « ovms » du système et faux nix-build en tête du PATH : le vrai moteur n'est jamais lancé.
fakebin = tmp / "bin"; fakebin.mkdir()
(fakebin / "ovms").symlink_to(HERE / "fake_ovms.py")
(fakebin / "nix-build").symlink_to(HERE / "fake_nix_build.py")
builder = tmp / "engine.nix"; builder.write_text("# recette factice\n")
os.environ.update(QT_QPA_PLATFORM="offscreen", XDG_CONFIG_HOME=str(tmp / "cfg"),
                  XDG_DATA_HOME=str(tmp / "data"), PATH=f"{fakebin}:{os.environ['PATH']}",
                  OVMS_GUI_ENGINE_BUILDER=str(builder), FAKE_NIX_STORE=str(tmp / "store"),
                  OVMS_FAKE_DEVICES="CPU", OVMS_FAKE_ENGINE_DEVICES="CPU")
sys.path.insert(0, str(HERE.parent))
for f in ("fake_ovms.py", "fake_nix_build.py"):
    os.chmod(HERE / f, 0o755)

from PySide6.QtTest import QTest
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication, QListWidgetItem
from ovms_gui import backend as B, engines as E
from ovms_gui.app import MainWindow, PAGES, STYLE, Tray
from ovms_gui.config import Settings, set_autostart, autostart_enabled

app = QApplication([])
app.setStyleSheet(STYLE)

def wait(cond, ms=8000, what=""):
    t = time.time()
    while time.time() - t < ms / 1000:
        app.processEvents(); QTest.qWait(20)
        if cond(): return
    raise AssertionError("timeout: " + what)

# ---------------------------------------------------------------- logique pure
assert E.parse_sha256("9ae385feabd842d28ceadd65745503f9805d50cf43123cea40baa7a4d3cfb733  ovms_ubuntu26.tar.gz\n")[:6] == "9ae385"
try: E.parse_sha256("<html>"); raise SystemExit("sha illisible accepté")
except ValueError: pass
assert E.parse_devices("[..][modelmanager.cpp:238] Available devices for Open VINO: CPU, GPU, NPU") == {"CPU", "GPU", "NPU"}
assert E.parse_devices("Available devices: CPU GPU.0") == {"CPU", "GPU"}
assert E.parse_devices("Started REST server") is None
# comparaison de millésimes : numérique, pas lexical (le piège « 9 » > « 10 »)
assert E.major("2027.0.0") == 2027 and E.major("2026.5.1") == 2026
assert E.major("v2026.5") == 0 and E.major("") == 0 and E.major("n/a") == 0
assert E.major("10.0") > E.major("9.9")
tree = {"name": "production", "children": [{"name": "repositories", "children": [{"name": "openvino_model_server", "children": [
    {"name": "packages", "children": [{"name": "weekly", "children": [
        {"name": "2027.0.0.497e7953c", "last modified": "2026-12-04 14:13", "children": [{"name": "ovms_ubuntu26.tar.gz"}, {"name": "ovms_ubuntu26.tar.gz.sha256"}]},
        {"name": "latest", "last modified": "2026-12-04 14:13", "children": [{"name": "ovms_ubuntu26.tar.gz"}, {"name": "ovms_ubuntu26.tar.gz.sha256"}]},
        {"name": "2026.4.0.103456a0", "last modified": "2026-08-13 11:16", "children": [{"name": "ovms_ubuntu24_2026.4.0_python_on.tar.gz"}]},
        {"name": "2026.5.0.c60cac3f5", "last modified": "2026-11-25 22:57", "children": [{"name": "ovms_ubuntu26.tar.gz"}, {"name": "ovms_ubuntu26.tar.gz.sha256"}]}]}]}]}]}]}
assert [b.name for b in E.weekly_builds(tree)] == ["2027.0.0.497e7953c", "2026.5.0.c60cac3f5"]
assert E.weekly_builds(tree)[0].version == "2027.0.0"
rel = [{"tag_name": "v2026.5.1", "published_at": "2026-12-09T10:00:00Z", "assets": [{"name": "ovms_ubuntu26.tar.gz"}, {"name": "ovms_ubuntu26.tar.gz.sha256"}]},
       {"tag_name": "v2026.6.0-rc1", "prerelease": True, "assets": [{"name": "ovms_ubuntu26.tar.gz"}, {"name": "ovms_ubuntu26.tar.gz.sha256"}]}]
r = E.releases(rel); assert [b.name for b in r] == ["v2026.5.1"] and r[0].version == "2026.5.1"
assert r[0].url.endswith("/download/v2026.5.1/ovms_ubuntu26.tar.gz")
assert E.build_from_text(" 2027.0.0.497e7953c ").channel == "weekly"
try: E.build_from_text("latest; rm -rf ~"); raise SystemExit("version invalide acceptée")
except ValueError: pass
assert E.resolve("0123456789ab") is None and E.resolve("custom", "/nexiste/pas") is None
assert Path(E.resolve("system")).resolve() == (HERE / "fake_ovms.py").resolve()
assert B.parse_graph('node { calculator: "EmbeddingsCalculator"\n device: "NPU" }') == ("embeddings", "NPU")
loop = tmp / "boucle"; (loop / "a").mkdir(parents=True); (loop / "a" / "f").write_bytes(b"z" * 10)
(loop / "a" / "parent").symlink_to(loop)
assert B.dir_size(loop) == 10                    # un lien vers un parent ne boucle pas

# ------------------------------------------------------- migration des réglages
cfgdir = tmp / "cfg" / "ovms-gui"; cfgdir.mkdir(parents=True)
(cfgdir / "settings.json").write_text('{"ovms_bin": "/run/current-system/sw/bin/ovms", "rest_port": 18765}')
s = Settings(); assert s["engine"] == "system" and s["rest_port"] == 18765
(cfgdir / "settings.json").write_text('[1, 2]'); assert Settings()["engine"] == "system"
(cfgdir / "settings.json").unlink()

s = Settings()
s["engine"] = "custom"; s["ovms_bin"] = str(HERE / "fake_ovms.py"); s["rest_port"] = 18765
be = B.Backend(s)
logs = []; be.log_line.connect(logs.append)
w = MainWindow(be); w.show()
wait(lambda: be.has_probed, what="probe")

assert be.supports("idle_unload_timeout_seconds") and "FAKE" in be.version()
assert "--idle_unload_timeout_seconds" in be.server_args() and "127.0.0.1" in be.server_args()
assert str(E.cache_dir("custom")) in be.server_args()

# ---------------------------------------------------------------- téléchargement
cat, banner = w.models.catalog, w.models.banner
cat.source.setText("OpenVINO/Qwen3-test-ov"); cat.on_pull_clicked()
assert banner.detail.text() == "Connexion…" and not banner.isHidden() and cat.pull_btn.text() == "Annuler"
wait(lambda: not be.pulling(), what="pull")
assert "Terminé" in banner.detail.text()
from ovms_gui.models_page import repo_total_size
info = {"siblings": [{"rfilename": "a.Q4_K_M.gguf", "size": 10}, {"rfilename": "a.Q8_0.gguf", "size": 99}, {"rfilename": "README.md", "size": 1}]}
assert repo_total_size(info) == 110 and repo_total_size(info, "a.Q4_K_M.gguf") == 11
# dépôt fait pour un autre moteur (vu le 2026-12-12) : signalé avant le téléchargement
from ovms_gui.models_page import repo_problem
omko = {"pipeline_tag": "text-generation", "siblings": [{"rfilename": f} for f in
        ("openvino_model.xml", "openvino_model.bin", "tokenizer.json", "omko.json")]}
assert "config.json" in repo_problem(omko)
ok_ov = {"pipeline_tag": "text-generation", "siblings": [{"rfilename": f} for f in
         ("config.json", "openvino_model.xml", "openvino_tokenizer.xml", "openvino_detokenizer.xml")]}
assert repo_problem(ok_ov) == "" and repo_problem(info, gguf=True) == "" and repo_problem({}) == ""
assert "gguf" in repo_problem(ok_ov, gguf=True)
# GGUF d'unsloth (vu le 2026-12-12) : annexes masquées, parties regroupées sous la première
from ovms_gui.models_page import gguf_choices
uns = {"siblings": [{"rfilename": n, "size": z} for n, z in (
    ("MTP/dflash-Q-Q4_K_M.gguf", 2), ("MTP/mtp-Q-Q8_0.gguf", 3), ("mmproj-F16.gguf", 9),
    ("UD-Q4_K_S/Q-UD-Q4_K_S-00002-of-00002.gguf", 115), ("UD-Q4_K_S/Q-UD-Q4_K_S-00001-of-00002.gguf", 227),
    ("Q-Q8_0.gguf", 50), ("README.md", 1))]}
ch, hidden = gguf_choices(uns)
assert hidden == 3 and sorted(ch) == [("Q-Q8_0.gguf", 50, 1),
                                      ("UD-Q4_K_S/Q-UD-Q4_K_S-00001-of-00002.gguf", 342, 2)], ch
assert repo_total_size(uns, "UD-Q4_K_S/Q-UD-Q4_K_S-00001-of-00002.gguf") == 343
assert repo_total_size(uns, "Q-Q8_0.gguf") == 51
banner.total = 4096; banner.on_progress(2048); assert banner.bar.value() == 500
# au-delà de 2 Go : le signal ne doit pas déborder (Signal(int) = 32 bits, vu avec 18 Go)
got = []; be.pull_progress.connect(got.append); be.pull_progress.emit(18_606_182_400)
assert got == [18_606_182_400]; be.pull_progress.disconnect(got.append)
banner.total = 18_658_096_192; banner.on_progress(18_606_182_400); assert banner.bar.value() == 997
log = (tmp / "data/ovms-gui/logs/ovms-gui.log").read_text(); assert "[pull] $" in log and "downloading 3/3" in log
ms = be.local_models(); assert [m.name for m in ms] == ["OpenVINO/Qwen3-test-ov"], ms
assert ms[0].enabled and ms[0].task == "text_generation" and ms[0].size >= 2048
assert w.models.installed.table.rowCount() == 1 and w.chat.model_box.currentText() == "OpenVINO/Qwen3-test-ov"
# GGUF décoché : un ancien nom de fichier ne part pas avec un modèle OpenVINO
cat.gguf_file.addItem("vieux.Q4_K_M.gguf")
# échec, puis annulation (statuts distincts)
statuses = []; be.pull_finished.connect(lambda st, _n: statuses.append(st))
cat.source.setText("x/inexistant"); cat.on_pull_clicked()
wait(lambda: not be.pulling()); assert "Échec" in banner.log.toPlainText() and "Échec" in banner.detail.text()
assert "--gguf_filename" not in banner.log.toPlainText()
assert cat.pull_btn.text() == "Télécharger" and statuses == [B.PULL_FAILED]
cat.source.setText("OpenVINO/Autre-ov"); cat.on_pull_clicked(); QTest.qWait(100); cat.on_pull_clicked()
wait(lambda: not be.pulling()); assert statuses[-1] == B.PULL_CANCELLED and "Annulé" in banner.detail.text(), statuses
# gardé pour reprise s il a eu le temps d être créé (annulé à 100 ms : pas toujours), retiré ici
import shutil; shutil.rmtree(s.repo / "OpenVINO/Autre-ov", ignore_errors=True)

# --------------------------------------------------------------------- discussion
assert be.state == B.STOPPED
w.chat.input.setPlainText("salut"); w.chat.on_send_clicked()
wait(lambda: be.state == B.RUNNING, what="server start")
wait(lambda: len(w.chat.messages) == 2, what="chat answer")
assert w.chat.messages[1]["content"] == "**Bonjour** — vous avez dit : salut", w.chat.messages
assert w.chat.send_btn.text() == "Envoyer"
wait(lambda: be.devices == {"CPU"}, what="devices")     # ligne témoin recollée
assert any("Available devices for Open VINO: CPU" in l for l in logs)
wait(lambda: be.served == {"OpenVINO/Qwen3-test-ov"}, what="served")
w.models.refresh(); assert w.models.installed.table.item(0, 4).text() == "● Servi"
# annulation avant le premier jeton : la question est retirée, les rôles alternent toujours
w.chat.input.setPlainText("question annulée"); w.chat.on_send_clicked(); w.chat.stop()
wait(lambda: w.chat.reply is None and w.chat.bubble is None, what="cancel")
assert [m["role"] for m in w.chat.messages] == ["user", "assistant"], w.chat.messages
# le serveur s'arrête pendant l'attente : la discussion se débloque
be.stop(); wait(lambda: be.state == B.STOPPED, what="stop")
w.chat.input.setPlainText("encore"); w.chat.on_send_clicked(); be.stop()
wait(lambda: w.chat.bubble is None and w.chat.send_btn.text() == "Envoyer", what="unblock")
be.start(); wait(lambda: be.state == B.RUNNING)

# ------------------------------------------------------ périphérique, désactivation
ok, out = be.set_device("OpenVINO/Qwen3-test-ov", "GPU"); assert ok, out
assert be.local_models()[0].device == "GPU"
# Le changement de périphérique garde les réglages du graphe (parseurs…) et s'applique
# vraiment : OVMS 2026.5 ignore --target_device sans --task.
g = be.settings.repo / "OpenVINO/Qwen3-test-ov" / "graph.pbtxt"
g.write_text('node { calculator: "HttpLLMCalculator"\n node_options: { [x.y]: {\n'
             ' device: "GPU",\n tool_parser: "hermes3",\n } } }')
ok, out = be.set_device("OpenVINO/Qwen3-test-ov", "CPU"); assert ok, out
assert be.local_models()[0].device == "CPU", g.read_text()
assert B.graph_options(g.parent) == {"tool_parser": "hermes3"}, g.read_text()
# Cache KV fixe : imposé, puis gardé par un simple changement de périphérique.
ok, out = be.set_device("OpenVINO/Qwen3-test-ov", "CPU", options={"cache_size": "4"}); assert ok, out
assert B.graph_options(g.parent) == {"tool_parser": "hermes3", "cache_size": "4"}, g.read_text()
ok, out = be.set_device("OpenVINO/Qwen3-test-ov", "GPU"); assert ok, out
assert B.graph_options(g.parent)["cache_size"] == "4", g.read_text()
ok, out = be.set_device("OpenVINO/Qwen3-test-ov", "GPU", options={"bad_option": "1"})
assert not ok and "bad_option" in out, out
# Conseil mémoire à la Unsloth (fit.py), avec un budget saisi ; bascule 4 Gio → 1,6 Gio.
from ovms_gui import fit as F
GI = F.GIB
assert F.need(10 * GI) == int(12.5 * GI) and F.need(10 * GI, 4) == int(16.5 * GI)
assert F.verdict(10 * GI, 16 * GI) == F.FITS and F.verdict(13 * GI, 16 * GI) == F.TIGHT
assert F.verdict(14 * GI, 16 * GI) == F.TOO_BIG and F.cache_room_gib(9 * GI, 16 * GI) == 4
assert F.best_quant({"Q8": 9 * GI, "Q6": 7 * GI, "Q4": 5 * GI}, 12 * GI) == "Q6"
assert F.best_quant({"Q8": 20 * GI}, 12 * GI) == "" and F.budget("NPU") is None
assert F.budget("CPU").source == "moitié de la RAM" and F.budget("GPU", 12).bytes == 12 * GI
# /proc/meminfo : une seule lecture (sampler.meminfo), réutilisée par fit et gguf_convert
from ovms_gui import sampler as _S, gguf_convert as _G
_real_meminfo = _S.meminfo
_S.meminfo = lambda root=None: {"MemTotal": 32 * 1024**3, "MemAvailable": 8 * 1024**3, "SwapFree": 2 * 1024**3}
assert F.ram_total() == 32 * 1024**3 and _G.mem_available() == 10 * 1024**3   # MemAvailable + swap
_S.meminfo = lambda root=None: {}
assert F.ram_total() == 0 and _G.mem_available() == 0                          # 0 si inconnue
_S.meminfo = _real_meminfo
assert F.ram_total() == _real_meminfo().get("MemTotal", 0)                     # cohérent sur la machine
inst = w.models.installed
be.settings["gpu_budget_gib"] = 4; inst.refresh(); inst.table.selectRow(0); app.processEvents()
inst.device_box.setCurrentIndex(inst.device_box.findData("GPU")); inst.cache_box.setValue(0)
assert inst.cache_hint.text() == "✓ tient · conseillé ≤ 2 Go", inst.cache_hint.text()
inst.cache_box.setValue(3); assert inst.cache_hint.text().startswith("✗ trop gros"), inst.cache_hint.text()
inst.device_box.setCurrentIndex(inst.device_box.findData("NPU")); assert inst.cache_hint.isHidden()
be.settings["gpu_budget_gib"] = 1.6; inst.device_box.setCurrentIndex(inst.device_box.findData("GPU"))
assert "aucune place" in inst.cache_hint.text() and "1,6 Go (réglage)" in inst.cache_hint.toolTip(), inst.cache_hint.toolTip()
be.settings["gpu_budget_gib"] = 0
ok, out = be.set_device("OpenVINO/Qwen3-test-ov", ""); assert ok, out          # Automatique
ok, _ = be.disable("OpenVINO/Qwen3-test-ov"); assert ok and not be.local_models()[0].enabled
assert w.chat.model_box.count() == 0
ok, out = be.delete("OpenVINO/Qwen3-test-ov"); assert ok, out
assert be.local_models() == [] and not (s.repo / "OpenVINO").exists()
assert be.delete("../..")[0] is False

# ------------------------------- import de modèles déjà présents : liens, source intacte
src = tmp / "systeme"
llm = src / "OpenVINO" / "Llm-int4-ov"; llm.mkdir(parents=True)
(llm / "openvino_model.xml").write_text("<net/>"); (llm / "openvino_model.bin").write_bytes(b"y" * 4096)
(llm / "config.json").write_text('{"architectures": ["Qwen3MoeForCausalLM"]}')
emb = src / "microsoft" / "emb-int8-ov"; emb.mkdir(parents=True)
(emb / "openvino_model.xml").write_text("<net/>"); (emb / "config.json").write_text('{"architectures": ["Qwen3Model"]}')
asr = src / "OpenVINO" / "asr-ov"; asr.mkdir(parents=True)
for f in ("openvino_encoder_model.xml", "openvino_decoder_model.xml"): (asr / f).write_text("<net/>")
(asr / "graph.pbtxt").write_text('node { calculator: "S2tCalculator"\n device: "NPU" }')
(src / "banc").mkdir(); (src / "banc" / "notes.txt").write_text("pas un modèle")
assert B.find_model_dirs(src) == [llm, asr, emb], B.find_model_dirs(src)
assert [B.guess_task(d) for d in (llm, emb, asr)] == ["text_generation", "embeddings", "speech2text"]
avant = sorted(p.name for p in llm.iterdir())

from ovms_gui.models_page import ImportDialog, import_name
assert import_name(llm, src) == "OpenVINO/Llm-int4-ov" and import_name(llm, llm) == "OpenVINO/Llm-int4-ov"
dlg = ImportDialog(src, B.find_model_dirs(src), set(), "")
assert dlg.table.cellWidget(1, 4).currentData() == "NPU"          # périphérique lu dans graph.pbtxt
assert dlg.table.cellWidget(2, 3).currentData() == "embeddings"
dlg.table.cellWidget(0, 4).setCurrentIndex(dlg.table.cellWidget(0, 4).findData("GPU"))
dlg.table.item(0, 5).setText("--reasoning_parser qwen3")
assert w.models.installed.import_from(src, dlg) == []
ms = {m.name: m for m in be.local_models()}
assert set(ms) == {"OpenVINO/asr-ov", "OpenVINO/Llm-int4-ov", "microsoft/emb-int8-ov"}, ms
assert all(m.linked and m.enabled for m in ms.values())
assert ms["OpenVINO/Llm-int4-ov"].device == "GPU" and ms["OpenVINO/Llm-int4-ov"].size >= 4096
assert ms["microsoft/emb-int8-ov"].task == "embeddings"
assert ms["OpenVINO/asr-ov"].task == "speech2text" and ms["OpenVINO/asr-ov"].device == "NPU"
assert not (s.repo / "OpenVINO/asr-ov/graph.pbtxt").is_symlink()   # copie : la source reste intacte
assert w.models.installed.table.rowCount() == 3 and "(lié)" in w.models.installed.table.item(1, 3).text()
assert "OpenVINO/Llm-int4-ov" in be.chat_models() and "microsoft/emb-int8-ov" not in be.chat_models()
# déjà importé, nom invalide, guillemets invalides, option refusée par ovms : erreur propre
assert be.import_local(llm, "OpenVINO/Llm-int4-ov", "text_generation")[0] is False
assert be.import_local(llm, "../x", "text_generation")[0] is False
assert be.import_local(llm, "autre/Llm", "text_generation", "CPU", '--x "ouvert')[0] is False
ok, out = be.import_local(llm, "autre/Llm", "text_generation", "CPU", "--bad_option")
assert not ok and "bad_option" in out and not (s.repo / "autre").exists()
# changer de périphérique garde la tâche et réécrit le graphe du dépôt, pas celui de la source
ok, out = be.set_device("OpenVINO/asr-ov", "CPU"); assert ok, out
assert "S2tCalculator" in (s.repo / "OpenVINO/asr-ov/graph.pbtxt").read_text()
assert "NPU" in (asr / "graph.pbtxt").read_text()
for n in list(ms): assert be.delete(n)[0]
assert be.local_models() == [] and sorted(p.name for p in llm.iterdir()) == avant
assert (llm / "openvino_model.bin").stat().st_size == 4096 and (asr / "graph.pbtxt").exists()

# --------------------------------------------------------- erreur HTTP côté chat
w.chat.model_box.addItem("casse"); w.chat.model_box.setCurrentText("casse")
w.chat.input.setPlainText("x"); w.chat.on_send_clicked(); bubble = w.chat.bubble
wait(lambda: w.chat.reply is None and w.chat.bubble is None, what="chat error")
assert len(w.chat.messages) == 2, w.chat.messages
assert "Mediapipe graph definition" in bubble.meta.text() and "{" not in bubble.meta.text()

# réglages de génération : température et jetons max, envoyés seulement si demandés
w.chat._model = "demo"
body = w.chat._build_body([{"role": "user", "content": "x"}])
assert "temperature" not in body and "max_tokens" not in body, "par défaut, rien n'est imposé au serveur"
be.settings["temperature_set"] = True; be.settings["temperature"] = 0.3; be.settings["max_tokens"] = 256
body = w.chat._build_body([{"role": "user", "content": "x"}])
assert body["temperature"] == 0.3 and body["max_tokens"] == 256
be.settings["system_prompt"] = "Tu es utile."
assert w.chat._build_body([{"role": "user", "content": "x"}])["messages"][0] == {"role": "system", "content": "Tu es utile."}
be.settings["system_prompt"] = ""; be.settings["temperature_set"] = False; be.settings["max_tokens"] = 0
# le panneau se déplie et persiste les réglages
assert w.chat.gen_panel.isHidden()
w.chat.gen_btn.setChecked(True); app.processEvents()
assert not w.chat.gen_panel.isHidden()
w.chat.temp_chk.setChecked(True); w.chat.temp_spin.setValue(0.42); w.chat.max_spin.setValue(128); app.processEvents()
assert be.settings["temperature_set"] and abs(be.settings["temperature"] - 0.42) < 1e-9
assert be.settings["max_tokens"] == 128 and w.chat.temp_spin.isEnabled()
w.chat.temp_chk.setChecked(False); app.processEvents()
assert not w.chat.temp_spin.isEnabled() and not be.settings["temperature_set"]
w.chat.max_spin.setValue(0); w.chat.gen_btn.setChecked(False); app.processEvents()
assert be.settings["max_tokens"] == 0 and w.chat.gen_panel.isHidden()

# ------------------------------------------- réglages : redémarrage sur demande seulement
sp = w.settings_page
assert not sp.save_btn.isEnabled()
sp.port.setValue(18766); assert sp.save_btn.isEnabled(); sp.save()
assert "18765" in be.last_command and sp.restart_btn.isVisibleTo(sp)      # pas de redémarrage d'office
sp.restart()
wait(lambda: be.state == B.RUNNING and "18766" in be.last_command, what="restart")
set_autostart(True, "ovms-gui"); assert autostart_enabled(); set_autostart(False, "")
assert oct((tmp / "cfg/ovms-gui/settings.json").stat().st_mode)[-3:] == "600"
s["extra_args"] = '--x "ouvert'; be.stop(); wait(lambda: be.state == B.STOPPED)
be.start(); assert be.state == B.ERROR and "invalides" in logs[-1]; s["extra_args"] = ""

# ---------------------------------- plantage -> erreur, qui reste ; port occupé -> erreur
be.start(); wait(lambda: be.state == B.RUNNING)
os.kill(be.proc.processId(), 9); wait(lambda: be.state == B.ERROR, what="crash")
be.poll(); QTest.qWait(1500); app.processEvents(); assert be.state == B.ERROR    # ne s'efface pas
blocker = ThreadingHTTPServer(("127.0.0.1", 18767), SimpleHTTPRequestHandler)
s["rest_port"] = 18767; be.start(); assert be.state == B.ERROR and "occupé" in logs[-1]
blocker.server_close(); s["rest_port"] = 18766
# moteur choisi absent : erreur, jamais de repli sur l'ovms du PATH
s["ovms_bin"] = "/nexiste/pas"; be.start(); assert be.state == B.ERROR and "introuvable" in logs[-1]
s["ovms_bin"] = str(HERE / "fake_ovms.py")
be.start(); wait(lambda: be.state == B.RUNNING)
be.stop(); wait(lambda: be.state == B.STOPPED, what="stop")

# ------------------------------------------------------------------ moteurs
sha_dir = tmp / "weekly" / "2027.0.0.497e7953c"; sha_dir.mkdir(parents=True)
(sha_dir / "ovms_ubuntu26.tar.gz.sha256").write_text("ab" * 32 + "  ovms_ubuntu26.tar.gz\n")
casse = tmp / "weekly" / "2026.9.0.badbadbad"; casse.mkdir(parents=True)
(casse / "ovms_ubuntu26.tar.gz.sha256").write_text("cd" * 32 + "\n")
srv = ThreadingHTTPServer(("127.0.0.1", 0), partial(SimpleHTTPRequestHandler, directory=str(tmp / "weekly")))
threading.Thread(target=srv.serve_forever, daemon=True).start()
E.WEEKLY_BASE = f"http://127.0.0.1:{srv.server_port}/"
ep = w.engine
ep._catalog_loaded = True                       # pas de requête réseau pendant le test
assert E.builder_available()
results = []; ep.installer.finished.connect(lambda ok, msg: results.append((ok, msg)))
ep.installer.install(E.Build("weekly", "2027.0.0.497e7953c"))
wait(lambda: results, ms=20000, what="install")
assert results[-1][0], results
eng = E.installed(); assert [e.id for e in eng] == ["ab" * 6] and eng[0].devices == ["CPU"], eng
assert "FAKE" in eng[0].version and s["engine"] == "custom"          # installé, pas activé
# même empreinte : déjà installé
ep.installer.install(E.Build("weekly", "2027.0.0.497e7953c")); wait(lambda: len(results) == 2, ms=10000)
assert not results[-1][0] and "déjà" in results[-1][1] and E.installed()
# témoin : un moteur qui voit moins que le système est refusé, et rien ne reste
os.environ["OVMS_FAKE_DEVICES"] = "CPU, NPU"
E.WEEKLY_BASE = f"http://127.0.0.1:{srv.server_port}/"
ep.installer.install(E.Build("weekly", "2026.9.0.badbadbad")); wait(lambda: len(results) == 3, ms=20000)
assert not results[-1][0] and "NPU" in results[-1][1], results[-1]
assert [e.id for e in E.installed()] == ["ab" * 6] and not (E.ENGINES_DIR / ("cd" * 6)).exists()
os.environ["OVMS_FAKE_DEVICES"] = "CPU"
# bascule explicite, retour au précédent, retour au système
ep.switch(eng[0].id); assert s["engine"] == eng[0].id and s["previous_engine"] == "custom"
assert be.ovms == str(eng[0].binary)
be.start(); wait(lambda: be.state == B.RUNNING); assert str(E.cache_dir(eng[0].id)) in be.last_command
ep.switch(engines_prev := s["previous_engine"]); assert s["engine"] == engines_prev == "custom"
wait(lambda: be.state == B.RUNNING and str(HERE / "fake_ovms.py") in be.last_command, what="switch restart")
ep.switch("system"); assert s["engine"] == "system"
wait(lambda: be.state == B.RUNNING and str(fakebin / "ovms") in be.last_command, what="system restart")
be.stop(); wait(lambda: be.state == B.STOPPED)
# essai des modèles avec le moteur installé
ok, _ = be.import_local(llm, "OpenVINO/Llm-int4-ov", "text_generation"); assert ok
trial = []
from ovms_gui.engine_installer import ModelTrial
t = ModelTrial(be, str(eng[0].binary), E.cache_dir(eng[0].id)); t.finished.connect(lambda r, m: trial.append((r, m)))
wait(lambda: trial, ms=20000, what="trial"); assert trial[0] == ({"OpenVINO/Llm-int4-ov": "ok"}, ""), trial
E.remove(eng[0].id); assert E.installed() == []
srv.shutdown()

# -------------------------------------------- copier un message de la discussion (erreur comprise)
from ovms_gui.chat import Bubble
bub = Bubble("assistant"); bub.set_text("**Bonjour**", "je pense"); bub.set_meta("Erreur : boum")
bub.show(); app.processEvents()
from PySide6.QtCore import Qt as _Qt
assert bub.meta.textInteractionFlags() & _Qt.TextSelectableByMouse
bub.copy_all()
assert app.clipboard().text() == "Réflexion : je pense\n\n**Bonjour**\n\nErreur : boum", app.clipboard().text()
bub.hide()

# -------------------------------------------- en-tête GGUF : types de quantification
import struct
from ovms_gui import gguf_header as H
def fake_gguf(types):
    out = b"GGUF" + struct.pack("<IQQ", 3, len(types), 2)
    out += struct.pack("<Q", 20) + b"general.architecture" + struct.pack("<I", 8) + struct.pack("<Q", 4) + b"test"
    out += struct.pack("<Q", 3) + b"arr" + struct.pack("<IIQ", 9, 4, 3) + struct.pack("<3I", 1, 2, 3)
    for i, t in enumerate(types):
        n = f"t{i}".encode()
        out += struct.pack("<Q", len(n)) + n + struct.pack("<I", 2) + struct.pack("<QQ", 4, 4) + struct.pack("<IQ", t, 0)
    return out
counts, complete = H.tensor_types(fake_gguf([8, 8, 0, 40]))
assert complete and counts == {8: 2, 0: 1, 40: 1}, counts
assert "1 en NVFP4" in H.unsupported_note(counts, complete)
assert H.unsupported_note(*H.tensor_types(fake_gguf([2, 3, 6, 14]))) == ""
part, complete = H.tensor_types(fake_gguf([8, 40, 40])[:-30]); assert not complete
try: H.tensor_types(b"PK\x03\x04"); raise AssertionError("pas un GGUF accepté")
except ValueError: pass
logs = []; be.log_line.connect(logs.append)
be._server_line("Check 'tr.bytes_per_block != 0' failed at src/frontends/gguf/src/quant/gguf.cpp:687:")
assert any("NVFP4" in l for l in logs); be.log_line.disconnect(logs.append)

# -------------------------------------------- GGUF servi directement : périphérique et lecteur
gd = be.settings.repo / "unsloth/Ink-GGUF"; gd.mkdir(parents=True)
(gd / "Ink.gguf").write_bytes(b"GGUF")
(gd / "graph.pbtxt").write_text('node { calculator: "HttpLLMCalculator"\n node_options: { [x.y]: {\n'
                                 ' models_path: "./Ink.gguf",\n device: "GPU",\n'
                                 " plugin_config: '{\"NUM_STREAMS\":\"1\"}',\n } } }")
m = next(x for x in be.local_models() if x.name == "unsloth/Ink-GGUF")
assert m.gguf == "Ink.gguf" and m.gguf_reader == ""
ok, out = be.set_device("unsloth/Ink-GGUF", "GPU", "FRONTEND"); assert ok, out
m = next(x for x in be.local_models() if x.name == "unsloth/Ink-GGUF")
assert m.gguf == "Ink.gguf" and m.gguf_reader == "FRONTEND", (gd / "graph.pbtxt").read_text()
assert "NUM_STREAMS" in (gd / "graph.pbtxt").read_text()          # même périphérique : gardé
ok, out = be.set_device("unsloth/Ink-GGUF", "CPU"); assert ok, out    # autre périphérique
g = (gd / "graph.pbtxt").read_text()
assert '"./Ink.gguf"' in g and "FRONTEND" in g and "NUM_STREAMS" not in g, g
assert "NUM_STREAMS" in out                                           # signalé
ok, out = be.set_device("unsloth/Ink-GGUF", "CPU", ""); assert ok, out
assert "plugin_config" not in (gd / "graph.pbtxt").read_text()
logs = []; be.log_line.connect(logs.append)
be._server_line('The default legacy GGUF reader failed to load this model. Try GGUF_READER="FRONTEND"')
assert any("FRONTEND" in l and "Installés" in l for l in logs); be.log_line.disconnect(logs.append)
assert be.delete("unsloth/Ink-GGUF")[0]

# -------------------------------------------- aperçu de la taille avant téléchargement
cat.gguf.setChecked(True); app.processEvents()
cat.apply_info("unsloth/Q", uns)
items = [cat.gguf_file.itemText(i) for i in range(cat.gguf_file.count())]
assert any(t.startswith("UD-Q4_K_S/Q-UD-Q4_K_S-00001-of-00002.gguf  —  ") and "en 2 parties" in t for t in items), items
cat.gguf_file.setCurrentIndex(items.index(next(t for t in items if t.startswith("UD-"))))
assert cat.gguf_selected() == "UD-Q4_K_S/Q-UD-Q4_K_S-00001-of-00002.gguf"
assert "À télécharger : 342 o en 2 parties" in cat.warn.text() and "3 fichier(s) annexe(s)" in cat.warn.text(), cat.warn.text()
cat.gguf_file.setEditText("autre.gguf"); assert cat.gguf_selected() == "autre.gguf"
# Recommandation selon le matériel : la plus grosse quantification qui tient (cache 2 Go).
be.settings["gpu_budget_gib"] = 12; cat.pull_device.setCurrentIndex(cat.pull_device.findData("GPU"))
qs = {"siblings": [{"rfilename": f"M-{q}.gguf", "size": n * 1024**3} for q, n in
                   (("Q8_0", 9), ("Q6_K", 7), ("Q4_K_M", 5))]}
cat.apply_info("u/M", qs)
assert cat.gguf_selected() == "M-Q6_K.gguf", cat.gguf_selected()
items = [cat.gguf_file.itemText(i) for i in range(cat.gguf_file.count())]
assert "✗ trop gros" in items[0] and items[1].endswith("✓ tient  ·  conseillé"), items
assert "Mémoire : ✓ tient" in cat.warn.text() and "jusqu'à 2 Go" in cat.warn.text(), cat.warn.text()
cat.pull_device.setCurrentIndex(cat.pull_device.findData("NPU"))
assert "Mémoire" not in cat.warn.text(), cat.warn.text()                        # témoin : pas d'avis
be.settings["gpu_budget_gib"] = 0; cat.pull_device.setCurrentIndex(0)
cat.apply_info("u/M", qs); assert cat.gguf_selected() in ("M-Q4_K_M.gguf", "M-Q6_K.gguf", "M-Q8_0.gguf")
big = {"siblings": [{"rfilename": "x.gguf", "size": 10**15}]}
cat.apply_info("g/x", big); assert "plus que la mémoire" in cat.warn.text(), cat.warn.text()
cat.fmt_ov.setChecked(True); app.processEvents(); assert not cat.gguf.isChecked()
cat.results.clear(); it = QListWidgetItem("OpenVINO/M-ov    —  42 téléchargements"); it.setData(Qt.UserRole, "OpenVINO/M-ov"); cat.results.addItem(it)
cat.apply_info("OpenVINO/M-ov", ok_ov | {"siblings": [{"rfilename": "config.json", "size": 1500},
               {"rfilename": "openvino_tokenizer.xml", "size": 500}]})
assert "À télécharger : 2 Ko" in cat.warn.text() and it.text().endswith("· 2 Ko"), (cat.warn.text(), it.text())

# -------------------------------------------- GGUF rangé dans un sous-dossier du dépôt HF
done = []; be.pull_finished.connect(lambda st, n: done.append(st))
be.pull("unsloth/Sous-GGUF", gguf_filename="UD-Q4_K_S/Sous-00001-of-00002.gguf")
wait(lambda: done, ms=15000, what="pull gguf sous-dossier")
assert done[-1] == B.PULL_OK, banner.log.toPlainText()[-400:]
assert (be.settings.repo / "unsloth/Sous-GGUF/UD-Q4_K_S/Sous-00001-of-00002.gguf").is_file()
assert be.delete("unsloth/Sous-GGUF")[0]

# -------------------------------------------- conversion durable d'un GGUF
from ovms_gui import gguf_convert as G
# Témoin du sys.path transmis : un module visible seulement par le sys.path de ce processus,
# comme numpy sous le lanceur NixOS (site.addsitedir). Les faux scripts l'importent.
extra = tmp / "chemin-parent"; extra.mkdir(); (extra / "temoin_chemin.py").write_text("")
sys.path.append(str(extra))
assert G.engine_python(str(fakebin / "ovms")) is None            # moteur sans openvino_genai
fe = tmp / "fake-engine"; (fe / "bin").mkdir(parents=True); (fe / "lib").mkdir()
(fe / "bin" / "ovms").write_text(f"#!/bin/sh\nexec {HERE / 'fake_ovms.py'} \"$@\"\n"); os.chmod(fe / "bin" / "ovms", 0o755)
(fe / "lib" / "python").symlink_to(HERE / "fake_engine_python")
s["engine"], s["ovms_bin"] = "custom", str(fe / "bin" / "ovms")
assert G.engine_python(be.ovms) == fe / "lib" / "python"
src = tmp / "ggufs"; src.mkdir()
for n in ("petit.Q4_0.gguf", "frontend-only.Q4_0.gguf", "casse.gguf"):
    (src / n).write_bytes(b"GGUF")

def convert(path, name, reader=""):
    res = []; c = G.GgufConverter(be); logs = []
    c.log.connect(logs.append); c.finished.connect(lambda ok, m: res.append((ok, m)))
    c.convert(path, name, reader); wait(lambda: res, ms=30000, what="conversion " + name)
    return res[0], logs

(ok, msg), _ = convert(src / "petit.Q4_0.gguf", "gguf/petit-ov")
assert ok, msg
out = G.CONVERTED_DIR / "gguf/petit-ov"
assert sorted(f.name for f in out.iterdir()) == sorted(G.OUTPUTS)          # le lien GGUF est retiré
assert (src / "petit.Q4_0.gguf").read_bytes() == b"GGUF"                   # l'original intact
assert "gguf/petit-ov" in be.enabled_names() and (be.settings.repo / "gguf/petit-ov/graph.pbtxt").is_file()
assert (out / "openvino_model.xml").read_text() == "LEGACY"
# lecteur automatique : LEGACY refusé avec la suggestion de GenAI → FRONTEND
(ok, msg), logs = convert(src / "frontend-only.Q4_0.gguf", "gguf/fo-ov")
assert ok and "FRONTEND" in msg and any("essai avec FRONTEND" in l for l in logs), (msg, logs)
# lecteur imposé : pas de repli
(ok, msg), _ = convert(src / "frontend-only.Q4_0.gguf", "gguf/fo2-ov", "LEGACY")
assert not ok and not (G.CONVERTED_DIR / "gguf/fo2-ov").exists(), msg
(ok, msg), _ = convert(src / "casse.gguf", "gguf/casse-ov")
assert not ok and not (G.CONVERTED_DIR / "gguf/casse-ov").exists(), msg
(ok, msg), _ = convert(src / "petit.Q4_0.gguf", "gguf/petit-ov")             # nom déjà pris
assert not ok and "existe déjà" in msg
(ok, msg), _ = convert(src / "petit.Q4_0.gguf", "../x")
assert not ok and "invalide" in msg
assert G.memory_warning(src / "petit.Q4_0.gguf") == ""
for n in ("gguf/petit-ov", "gguf/fo-ov"):
    assert be.delete(n)[0]

# -------------------------------------------- tokeniseur non converti : conversion vérifiée
from ovms_gui import tokenizer_convert as TK
from ovms_gui.models_page import TokenizerDialog
# Faux convert_tokenizer : écrit les 4 fichiers ; « ecart » = vérification ratée (code 3),
# « casse » = échec ; « lent » attend (annulation).
FAKE_TOK = TK.PRELUDE + r"""
import temoin_chemin
import sys, time
from pathlib import Path
src, out = Path(sys.argv[2]), Path(sys.argv[3])
print("faux convert_tokenizer", flush=True)
if "casse" in src.name: sys.exit(1)
if "lent" in src.name: time.sleep(30)
for f in ("openvino_tokenizer.xml", "openvino_tokenizer.bin", "openvino_detokenizer.xml", "openvino_detokenizer.bin"):
    (out / f).write_text("tok")
print("VERIF 0/7" if "ecart" in src.name else "VERIF 7/7", flush=True)
sys.exit(3 if "ecart" in src.name else 0)
"""
TK.missing_python_deps = lambda: []           # transformers n'est pas dans l'environnement de test
toks = tmp / "toks"
for n in ("bon", "ecart", "casse", "lent"):
    d = toks / n; d.mkdir(parents=True)
    (d / "config.json").write_text('{"architectures": ["XForCausalLM"]}')
    (d / "openvino_model.xml").write_text("<net/>"); (d / "tokenizer.json").write_text("{}")
assert TK.needs_tokenizer(toks / "bon") and not TK.needs_tokenizer(toks)
assert not TK.needs_tokenizer(tmp / "ggufs")                                  # ni modèle ni tokeniseur

def tok_convert(path, cancel=False):
    res = []; c = TK.TokenizerConverter(be); c.script = FAKE_TOK; logs = []
    c.log.connect(logs.append); c.finished.connect(lambda ok, m: res.append((ok, m)))
    c.convert(path)
    if cancel:
        wait(lambda: any("faux" in l for l in logs) or res, what="démarrage"); c.cancel()
    wait(lambda: res, ms=30000, what="tokeniseur " + path.name)
    return res[0], logs

(ok, msg), logs = tok_convert(toks / "ecart")
assert not ok and "rien n'est installé" in msg and any("VERIF 0/7" in l for l in logs), (msg, logs)
assert not (toks / "ecart" / "openvino_tokenizer.xml").exists() and not (toks / "ecart" / TK.WORK).exists()
(ok, msg), _ = tok_convert(toks / "casse")
assert not ok and "code 1" in msg and not (toks / "casse" / TK.WORK).exists(), msg
(ok, msg), _ = tok_convert(toks / "lent", cancel=True)
assert not ok and "annulée" in msg and not (toks / "lent" / "openvino_tokenizer.xml").exists(), msg
(ok, msg), _ = tok_convert(toks / "bon")
assert ok, msg
assert all((toks / "bon" / f).read_text() == "tok" for f in TK.OUTPUTS) and not (toks / "bon" / TK.WORK).exists()
(ok, msg), _ = tok_convert(toks / "bon")                                       # déjà converti
assert not ok and "déjà" in msg, msg
# page Modèles : signalé dans l'état, bouton seulement pour ce modèle
for f in TK.OUTPUTS:
    (toks / "bon" / f).unlink()
assert be.import_local(toks / "bon", "tok/sans", "text_generation")[0]
inst = w.models.installed; inst.refresh()
row = next(r for r in range(inst.table.rowCount()) if inst.table.item(r, 0).text() == "tok/sans")
assert "tokeniseur à convertir" in inst.table.item(row, 4).text()
inst.table.selectRow(row); app.processEvents()
assert not inst.tokenizer_btn.isHidden()           # page Modèles pas affichée : isHidden
other = next(r for r in range(inst.table.rowCount()) if r != row)
inst.table.selectRow(other); app.processEvents()
assert inst.tokenizer_btn.isHidden()
dlg = TokenizerDialog(be, "tok/sans", be.settings.repo / "tok/sans"); dlg.conv.script = FAKE_TOK
dlg.start(); wait(lambda: not dlg.conv.running() and "installé" in dlg.log.toPlainText(), ms=30000, what="dialogue")
assert (be.settings.repo / "tok/sans" / "openvino_tokenizer.xml").is_file()
assert (toks / "bon" / "openvino_model.xml").read_text() == "<net/>"           # source intacte (liens)
inst.refresh(); assert "tokeniseur" not in inst.table.item(row, 4).text()
assert be.delete("tok/sans")[0]
assert "Convertir le tokeniseur" in repo_problem({"pipeline_tag": "text-generation", "siblings": [
    {"rfilename": "config.json"}, {"rfilename": "tokenizer.json"}]})
s["engine"], s["ovms_bin"] = "system", ""

# -------------------------------------------- barre système (offscreen n'en a pas)
tray = Tray(be, w); tray.on_state(B.ERROR); assert "Erreur" in tray.status_action.text()
tray.fill_models(); assert [a.text() for a in tray.models_menu.actions()] == ["OpenVINO/Llm-int4-ov"]

# pilotage à distance sans instance : réponse immédiate, l'application ne se lance pas
import subprocess
r = subprocess.run([sys.executable, "-m", "ovms_gui", "--status"], cwd=HERE.parent,
                   capture_output=True, text=True, timeout=30, env={**os.environ, "XDG_RUNTIME_DIR": str(tmp)})
assert r.stdout.strip() == "stopped", (r.stdout, r.stderr)

w.grab().save(str(tmp / "win.png"))
for i in range(5):
    w.nav.setCurrentRow(i); app.processEvents(); w.grab().save(str(tmp / f"page{i + 1}.png"))
# thème : bascule sombre -> clair -> sombre, lue sur la palette réelle
from PySide6.QtGui import QPalette
from ovms_gui.theme import Theme
th = Theme(app, "dark"); app.processEvents()
assert app.palette().color(QPalette.Window).lightness() < 80
th.set_choice("light"); app.processEvents()
assert app.palette().color(QPalette.Window).lightness() > 180
th.set_choice("dark"); app.processEvents()
assert app.palette().color(QPalette.Window).lightness() < 80
for i in range(w.nav.count()):
    w.nav.setCurrentRow(i); app.processEvents(); w.grab().save(str(tmp / f"sombre{i + 1}.png"))

# -------------------------------------------- moniteur : mesures sur une fausse arborescence
from ovms_gui import sampler as S
root = tmp / "racine"
def put(rel, text):
    p = root / rel; p.parent.mkdir(parents=True, exist_ok=True); p.write_text(text)
def machine(jiffies, idle, busy_us, ovms_ticks, cycles, total):
    put("proc/stat", f"cpu  {jiffies - idle} 0 0 {idle} 0 0 0 0 0 0\ncpu0 1 2 3 4\n")
    put("proc/meminfo", "MemTotal: 1000 kB\nMemAvailable: 250 kB\nSwapTotal: 100 kB\nSwapFree: 100 kB\n")
    put("proc/4242/stat", "4242 (ovms (x)) S " + " ".join(["0"] * 10) + f" {ovms_ticks} 0 0 0\n")
    put("proc/4242/status", "Name: ovms\nVmRSS:\t  2048 kB\n")
    put("proc/4242/fdinfo/7", f"pos: 0\ndrm-driver:\txe\ndrm-client-id:\t9\ndrm-total-system:\t1024 KiB\n"
        f"drm-total-gtt:\t1 MiB\ndrm-cycles-ccs:\t{cycles}\ndrm-total-cycles-ccs:\t{total}\n"
        f"drm-cycles-rcs:\t0\ndrm-total-cycles-rcs:\t{total}\n")
    put("proc/4242/fdinfo/8", "drm-driver:\txe\ndrm-client-id:\t9\ndrm-total-system:\t1024 KiB\n")  # même client
    put("proc/4242/fdinfo/6", "drm-driver:\tintel_vpu\ndrm-client-id:\t3\ndrm-total-memory:\t0\n")
    put("sys/class/accel/accel0/device/npu_busy_time_us", str(busy_us))
    put("sys/class/accel/accel0/device/npu_current_frequency_mhz", "1500")
    put("sys/class/accel/accel0/device/npu_max_frequency_mhz", "2050")
    put("sys/class/accel/accel0/device/npu_memory_utilization", "110841856")
    put("sys/class/drm/card0/device/tile0/gt0/freq0/act_freq", "1800")
    put("sys/class/drm/card0/device/tile0/gt0/freq0/max_freq", "2500")
    put("sys/class/hwmon/hwmon7/name", "coretemp")
    put("sys/class/hwmon/hwmon7/temp1_label", "Package id 0")
    put("sys/class/hwmon/hwmon7/temp1_input", "68000")
(root / "sys/bus/pci/drivers/xe").mkdir(parents=True, exist_ok=True)
machine(1000, 1000, 0, 0, 0, 1000)
(root / "sys/class/drm/card0/device/driver").symlink_to(root / "sys/bus/pci/drivers/xe")
horloge = [100.0]
sm = S.Sampler(root, clock=lambda: horloge[0]); sm.ticks = 100
sm.sample(4242)
machine(2000, 1250, 500_000, 50, 300, 1000 + 1000)   # 1 s plus tard
horloge[0] += 1.0
x = sm.sample(4242)
assert round(x.cpu) == 75 and x.mem_used == 750 * 1024 and x.temp == 68.0, x
assert round(x.npu) == 50 and x.npu_freq == 1500 and x.npu_memory == 110841856, x
assert round(x.ovms_cpu) == 50 and x.ovms_rss == 2048 * 1024, x
assert round(x.ovms_gpu) == 30 and x.ovms_gpu_engines["rcs"] == 0, x
assert x.ovms_gpu_memory == 2 * 1024 * 1024 and x.ovms_npu_memory == 0, x   # client compté une fois
assert x.gpu_freq == {"gt0": (1800, 2500)}, x.gpu_freq
# métriques Prometheus -> débit par graphe
rows = S.parse_prometheus('# HELP a\novms_llm_generated_tokens_total{name="m",node="n"} 100\n'
                          'ovms_llm_ttft_milliseconds_sum{name="m",node="n"} 900\n'
                          'ovms_llm_ttft_milliseconds_count{name="m",node="n"} 3\n'
                          'ovms_graph_loaded{name="m"} 1\n')
g, prev = S.graph_stats(rows, None, 0)
assert g[0].name == "m" and g[0].gen_rate is None and g[0].ttft_ms == 300 and g[0].loaded
rows2 = S.parse_prometheus(rows and 'ovms_llm_generated_tokens_total{name="m",node="n"} 150\n')
g, _ = S.graph_stats(rows2, prev, 2.0)
assert g[0].gen_rate == 25.0, g

# -------------------------------------------- moniteur : page, /metrics du serveur
w.nav.setCurrentRow(PAGES.index("Moniteur")); app.processEvents()
mon = w.monitor
be.start(); wait(lambda: be.state == B.RUNNING, what="serveur pour le moniteur")
assert "--metrics_enable" in be.last_command and be.metrics_on
mon.tick(); wait(lambda: mon.graphs, what="métriques")
avant = sum(g.generated for g in mon.graphs)
w.nav.setCurrentRow(PAGES.index("Discussion"))
w.chat.input.setPlainText("compte"); w.chat.on_send_clicked()
wait(lambda: w.chat.reply is None and w.chat.bubble is None, what="réponse")
mon.tick(); wait(lambda: sum(g.generated for g in mon.graphs) == avant + 12, what="jetons comptés")
assert any((g.gen_rate or 0) > 0 for g in mon.graphs) and mon.table.rowCount() == len(mon.graphs)
assert mon.ovms.value.text() != "–"                      # processus du serveur mesuré
# moteur qui refuse la liste : relance sans métriques, le serveur tourne quand même
os.environ["OVMS_FAKE_REFUSE_METRICS"] = "1"
journal = []; be.log_line.connect(journal.append)
be.stop(); wait(lambda: be.state == B.STOPPED); be.start()
wait(lambda: be.state == B.RUNNING and not be.metrics_on, what="relance sans métriques")
assert any("Invalid name in metrics_list" in l for l in journal)        # refus vu
assert any("relance sans métriques" in l for l in journal) and "--metrics_enable" not in be.last_command
mon.tick(); assert "désactivées" in mon.note.text()
del os.environ["OVMS_FAKE_REFUSE_METRICS"]
print("TOUT EST OK", tmp)
