#!/usr/bin/env python3
"""Faux exécutable ovms pour tester l'interface sans OpenVINO (CLI + API /v3)."""
import json, os, sys, time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

a = sys.argv[1:]
def opt(name, default=None):
    return a[a.index(name) + 1] if name in a else default

HELP = "--rest_port --config_path --idle_unload_timeout_seconds --configure --pull --add_to_config --task --target_device --tool_parser --cache_size --plugin_config --metrics_enable --metrics_list"
if "--help" in a: print(HELP); sys.exit(0)
if "--version" in a: print("OpenVINO Model Server FAKE 2026.5"); sys.exit(0)

def load(cfg):
    try: return json.loads(Path(cfg).read_text())
    except Exception: return {"model_config_list": []}

if "--pull" in a:
    name = opt("--model_name"); d = Path(opt("--model_repository_path")) / name
    if "inexistant" in name: print("[ERROR] repository not found"); sys.exit(1)
    d.mkdir(parents=True, exist_ok=True)
    gf = opt("--gguf_filename")
    if gf and not (d / gf).parent.is_dir():   # comme OVMS 2026.5 : pas de création du sous-dossier
        print(f"failure, cannot open file to write: {d / gf}"); sys.exit(1)
    if gf: (d / gf).write_bytes(b"GGUF")
    for i in range(3): print(f"[INFO] downloading {i+1}/3", flush=True); time.sleep(0.2)
    (d / "openvino_model.bin").write_bytes(b"x" * 2048)
    (d / "graph.pbtxt").write_text('node { calculator: "HttpLLMCalculator"\n device: "%s" }' % (opt("--target_device") or "CPU"))
    sys.exit(0)
CALC = {"text_generation": "HttpLLMCalculator", "embeddings": "EmbeddingsCalculator",
        "speech2text": "S2tCalculator"}
if "--configure" in a:
    if "--model_name" in a: print("error parsing options - --model_name cannot be used with --configure"); sys.exit(1)
    if "--bad_option" in a: print("error: unknown option --bad_option"); sys.exit(1)
    g = Path(opt("--model_path")) / "graph.pbtxt"
    # Comme OVMS 2026.5 : sans --task, --target_device est ignoré (plus de ligne device).
    dev = opt("--target_device", "") if "--task" in a else ""
    extra = '\n tool_parser: "%s",' % opt("--tool_parser") if opt("--tool_parser") else ""
    extra += "\n cache_size: %s," % opt("--cache_size") if opt("--cache_size") else ""
    # Comme OVMS 2026.5 : models_path "." sauf --gguf_filename ; plugin_config tel quel.
    extra += '\n models_path: "./%s",' % opt("--gguf_filename") if opt("--gguf_filename") else '\n models_path: ".",'
    extra += "\n plugin_config: '%s'," % opt("--plugin_config") if opt("--plugin_config") else ""
    g.write_text('node { calculator: "%s"\n node_options: { [x.y]: {\n device: "%s",%s\n } } }'
                 % (CALC.get(opt("--task"), "HttpLLMCalculator"), dev, extra))
    sys.exit(0)
if "--add_to_config" in a or "--remove_from_config" in a:
    cfg = opt("--config_path"); c = load(cfg); name = opt("--model_name")
    lst = [m for m in c.get("mediapipe_config_list", []) if m["name"] != name]
    if "--add_to_config" in a: lst.append({"name": name, "base_path": name})
    c["mediapipe_config_list"] = lst; Path(cfg).write_text(json.dumps(c)); sys.exit(0)

cfg = opt("--config_path")
# Moteur « ancien » : refuse la liste de métriques, comme OVMS (« Invalid name in metrics_list »).
if "--metrics_list" in a and os.environ.get("OVMS_FAKE_REFUSE_METRICS"):
    print("[modelmanager][error][metric_config.cpp:169] Metrics family name not supported: ovms_graph_loaded", flush=True)
    print("[serving][error][servablemanagermodule.cpp:59] ovms::ModelManager::Start() Error: Invalid name in metrics_list", flush=True)
    sys.exit(1)
GENERATED = [0]
# Ligne témoin, au format d'OVMS 2026.5 (modelmanager.cpp) ; coupée en deux écritures pour
# vérifier que l'interface recolle les lignes. Un moteur « installé » lit sa propre variable.
devices = os.environ.get("OVMS_FAKE_ENGINE_DEVICES" if "/engines/" in sys.argv[0] else "OVMS_FAKE_DEVICES", "CPU")
sys.stdout.write("[2026-12-12 01:10:02.666][1][modelmanager][info][modelmanager.cpp:238] Available dev")
sys.stdout.flush(); time.sleep(0.05)
print(f"ices for Open VINO: {devices}", flush=True)
class H(BaseHTTPRequestHandler):
    def log_message(self, *x): pass
    def do_GET(self):
        names = [m["name"] for m in load(cfg).get("mediapipe_config_list", [])]
        if self.path == "/metrics":
            if "--metrics_enable" not in a:
                self.send_response(404); self.send_header("Content-Length", "0"); self.end_headers(); return
            lines = []
            for n in names:
                lab = f'name="{n}",node="LLMExecutor"'
                lines += [f'ovms_llm_generated_tokens_total{{{lab}}} {GENERATED[0]}',
                          f'ovms_llm_prompt_tokens_total{{{lab}}} {GENERATED[0] // 2}',
                          f'ovms_llm_ttft_milliseconds_sum{{{lab}}} {250 * (GENERATED[0] // 12)}',
                          f'ovms_llm_ttft_milliseconds_count{{{lab}}} {GENERATED[0] // 12}',
                          f'ovms_kv_cache_utilization_percent{{{lab}}} 12.5',
                          f'ovms_graph_loaded{{name="{n}"}} 1']
            body = ("# HELP x\n# TYPE x counter\n" + "\n".join(lines) + "\n").encode()
            self.send_response(200); self.send_header("Content-Type", "text/plain")
            self.send_header("Content-Length", str(len(body))); self.end_headers(); self.wfile.write(body)
            return
        body = json.dumps({"object": "list", "data": [{"id": n, "object": "model"} for n in names]}).encode()
        self.send_response(200); self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body))); self.end_headers(); self.wfile.write(body)
    def do_POST(self):
        req = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))) or b"{}")
        if self.path.endswith("/reload"):
            self.send_response(200); self.send_header("Content-Length", "2"); self.end_headers(); self.wfile.write(b"{}"); return
        if req.get("model") == "casse":
            body = b'{"error": "Mediapipe graph definition with requested name is not found"}'
            self.send_response(404); self.send_header("Content-Length", str(len(body))); self.end_headers(); self.wfile.write(body); return
        self.send_response(200); self.send_header("Content-Type", "text/event-stream"); self.end_headers()
        last = req["messages"][-1]["content"]
        def ev(d): self.wfile.write(b"data: " + json.dumps(d).encode() + b"\n\n"); self.wfile.flush()
        ev({"choices": [{"delta": {"reasoning_content": "je pense"}}]})
        for w in ["**Bonjour**", " — vous", " avez dit : ", last]:
            ev({"choices": [{"delta": {"content": w}}]}); time.sleep(0.05)
        ev({"choices": [], "usage": {"completion_tokens": 12}})
        GENERATED[0] += 12
        self.wfile.write(b"data: [DONE]\n\n")
print("[INFO] Started REST server at", opt("--rest_bind_address"), opt("--rest_port"), flush=True)
ThreadingHTTPServer((opt("--rest_bind_address", "127.0.0.1"), int(opt("--rest_port"))), H).serve_forever()
