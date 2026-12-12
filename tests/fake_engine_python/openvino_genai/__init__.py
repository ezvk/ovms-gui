"""Faux openvino_genai pour les tests : imite enable_save_ov_model (écrit à côté du GGUF).

Un fichier dont le nom contient « frontend-only » est refusé par le lecteur LEGACY avec le
message de GenAI qui suggère FRONTEND ; « casse » échoue toujours.
"""
from pathlib import Path

import temoin_chemin  # noqa: F401  (témoin : sys.path d'ovms-gui transmis, voir child_env)


def get_version():
    return "FAKE-2026.5"


class LLMPipeline:
    def __init__(self, path, device, **props):
        p = Path(path)
        assert device == "CPU" and props.get("enable_save_ov_model") is True, props
        if "casse" in p.name:
            raise RuntimeError("conversion impossible")
        if "frontend-only" in p.name and props.get("GGUF_READER") == "LEGACY":
            raise RuntimeError("The default legacy GGUF reader failed. Try GGUF_READER=\"FRONTEND\"")
        for f in ("openvino_model.xml", "openvino_model.bin", "openvino_tokenizer.xml",
                  "openvino_detokenizer.xml"):
            (p.parent / f).write_text(props["GGUF_READER"])
