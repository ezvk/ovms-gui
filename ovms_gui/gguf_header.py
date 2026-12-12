"""Types de quantification d'un GGUF, lus dans son en-tête (sans télécharger les poids).

Vu le 2026-12-12 : les Inkling-2-Mini « UD » d'unsloth portent 40 tenseurs NVFP4 ; le lecteur
GGUF d'OpenVINO ne connaît pas ce type et refuse le modèle au chargement (« Check
'tr.bytes_per_block != 0' failed at src/frontends/gguf/src/quant/gguf.cpp »), après 16 Go
de téléchargement. Le début du fichier suffit pour le savoir : en-tête, métadonnées puis la
table des tenseurs (nom, dimensions, type, position), avant les poids.

Numéros de type : ggml/include/ggml.h (llama.cpp). Types que le lecteur d'OpenVINO ne lit pas :
absents de src/frontends/gguf/src/quant/gguf.cpp (OpenVINO d2f7798, weekly OVMS 2027.0) — les
IQ*, TQ* et NVFP4. Liste à revoir quand le moteur change.
"""
from __future__ import annotations

import struct
from collections import Counter

HEADER_BYTES = 24 * 1024 * 1024      # assez pour les métadonnées et la table de ~1000 tenseurs

NAMES = {0: "F32", 1: "F16", 2: "Q4_0", 3: "Q4_1", 6: "Q5_0", 7: "Q5_1", 8: "Q8_0", 9: "Q8_1",
         10: "Q2_K", 11: "Q3_K", 12: "Q4_K", 13: "Q5_K", 14: "Q6_K", 15: "Q8_K", 16: "IQ2_XXS",
         17: "IQ2_XS", 18: "IQ3_XXS", 19: "IQ1_S", 20: "IQ4_NL", 21: "IQ3_S", 22: "IQ2_S",
         23: "IQ4_XS", 24: "I8", 25: "I16", 26: "I32", 27: "I64", 28: "F64", 29: "IQ1_M",
         30: "BF16", 34: "TQ1_0", 35: "TQ2_0", 39: "MXFP4", 40: "NVFP4", 41: "Q1_0"}
UNSUPPORTED = {16, 17, 18, 19, 20, 21, 22, 23, 29, 34, 35, 40}

_SCALAR = {0: 1, 1: 1, 2: 2, 3: 2, 4: 4, 5: 4, 6: 4, 7: 1, 10: 8, 11: 8, 12: 8}


class _Reader:
    def __init__(self, data: bytes) -> None:
        self.data, self.pos = data, 0

    def take(self, n: int) -> bytes:
        if self.pos + n > len(self.data):
            raise EOFError
        chunk = self.data[self.pos:self.pos + n]
        self.pos += n
        return chunk

    def u32(self) -> int:
        return struct.unpack("<I", self.take(4))[0]

    def u64(self) -> int:
        return struct.unpack("<Q", self.take(8))[0]

    def string(self) -> bytes:
        return self.take(self.u64())

    def skip_value(self, kind: int) -> None:
        if kind == 8:
            self.string()
        elif kind == 9:
            inner, count = self.u32(), self.u64()
            if inner in _SCALAR:
                self.take(_SCALAR[inner] * count)
            else:
                for _ in range(count):
                    self.skip_value(inner)
        else:
            self.take(_SCALAR[kind])


def tensor_types(data: bytes) -> tuple[Counter, bool]:
    """(compte des types de tenseurs, table complète ?) d'après le début d'un fichier GGUF.

    Lève ValueError si ce n'est pas un GGUF. Un début trop court donne un compte partiel.
    """
    r = _Reader(data)
    counts: Counter = Counter()
    try:
        if r.take(4) != b"GGUF":
            raise ValueError("pas un fichier GGUF")
        r.u32()                                    # version
        n_tensors, n_kv = r.u64(), r.u64()
        for _ in range(n_kv):
            r.string()
            r.skip_value(r.u32())
        for _ in range(n_tensors):
            r.string()
            dims = r.u32()
            r.take(8 * dims)
            counts[r.u32()] += 1
            r.u64()                                # position des données
        return counts, True
    except (EOFError, KeyError, struct.error):
        return counts, False


def unsupported_note(counts: Counter, complete: bool) -> str:
    """Phrase à afficher si des tenseurs sont d'un type que le lecteur d'OpenVINO ne lit pas."""
    bad = {NAMES.get(t, f"type {t}"): n for t, n in counts.items() if t in UNSUPPORTED}
    if not bad:
        return ""
    detail = ", ".join(f"{n} en {name}" for name, n in sorted(bad.items()))
    return (f"Tenseurs {detail} : type que le lecteur GGUF d'OpenVINO ne lit pas, le modèle sera "
            "refusé au chargement. Prenez une autre quantification (Q4_0, Q4_K_M, Q8_0…) ou un "
            "autre publieur.")
