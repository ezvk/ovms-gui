"""Le modèle tient-il dans la mémoire de cette machine ? Estimation à la manière d'Unsloth Studio.

Estimation reprise d'Unsloth Studio (hub, fonctions is/as du paquet 2026.12.8) :
mémoire nécessaire ≈ poids × 1,15 + 1 Gio, comparée au budget moins une marge de 3 %
(au moins 0,5 Gio). Sur CPU, le budget est la moitié de la RAM.

Différences avec Unsloth :
- OVMS ne répartit pas un modèle entre GPU et RAM : pas de « déchargement partiel ».
- Le cache KV est compté à part, puisqu'ovms-gui le fixe (cache_size) : on peut donc
  recommander la taille de cache qui tient encore.

Budget du GPU : sur un GPU intégré, la mémoire vient de la RAM. Le défaut est la limite
TTM du noyau (/sys/module/ttm/parameters/pages_limit, la moitié de la RAM par défaut).
Mesure sur utu (Xe3, 32 Go, 2026-12-13) : limite TTM 15,4 Gio ; le bureau a tenu
jusqu'à ≈ 20,6 Go de mémoire GPU au total, dont 2,3 Go pour lui. La limite TTM laisse
donc la place au bureau. Pour une carte dédiée, saisir sa VRAM dans les Réglages.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

GIB = 1024 ** 3
OVERHEAD = 1.15            # Unsloth : poids × 1,15
FIXED_GIB = 1.0            # Unsloth : + 1 Gio
MARGIN = 0.03              # Unsloth : budget × 0,97 …
MIN_MARGIN_GIB = 0.5       # … mais au moins 0,5 Gio de marge
CATALOG_CACHE_GIB = 2      # cache KV supposé pour conseiller une quantification

FITS, TIGHT, TOO_BIG = "fits", "tight", "too_big"
LABELS = {FITS: "✓ tient", TIGHT: "◐ juste", TOO_BIG: "✗ trop gros"}


def ttm_limit() -> int:
    """Limite TTM du noyau, en octets (0 si illisible)."""
    try:
        pages = int(Path("/sys/module/ttm/parameters/pages_limit").read_text().strip())
    except (OSError, ValueError):
        return 0
    return pages * 4096


def ram_total() -> int:
    """Mémoire vive de la machine, en octets (0 si inconnue)."""
    try:
        for line in Path("/proc/meminfo").read_text().splitlines():
            if line.startswith("MemTotal:"):
                return int(line.split()[1]) * 1024
    except (OSError, ValueError, IndexError):
        pass
    return 0


@dataclass
class Budget:
    bytes: int
    source: str             # d'où vient le chiffre, pour l'afficher


def budget(device: str, setting_gib: float = 0) -> Budget | None:
    """Budget mémoire pour un périphérique OVMS ("" = automatique, compté comme le GPU).

    None : pas d'estimation (NPU, ou budget inconnu).
    """
    dev = (device or "GPU").split(".")[0].upper()
    if dev == "CPU":
        ram = ram_total()
        return Budget(ram // 2, "moitié de la RAM") if ram else None
    if dev != "GPU":
        return None
    if setting_gib > 0:
        return Budget(int(setting_gib * GIB), "réglage")
    limit = ttm_limit()
    return Budget(limit, "limite TTM du noyau") if limit else None


def need(weights: int, cache_gib: float = 0) -> int:
    """Mémoire nécessaire estimée, en octets : poids × 1,15 + 1 Gio + cache KV."""
    return int(weights * OVERHEAD + (FIXED_GIB + cache_gib) * GIB)


def usable(total: int) -> int:
    return total - max(int(total * MARGIN), int(MIN_MARGIN_GIB * GIB))


def verdict(weights: int, total: int, cache_gib: float = 0) -> str:
    n = need(weights, cache_gib)
    if n <= usable(total):
        return FITS
    return TIGHT if n <= total else TOO_BIG


def cache_room_gib(weights: int, total: int) -> int:
    """Cache KV fixe (Go entiers) qui tient encore à côté des poids ; 0 si aucun."""
    return max(0, int((usable(total) - need(weights)) // GIB))


def best_quant(sizes: dict[str, int], total: int) -> str:
    """La plus grosse quantification qui tient avec un cache de CATALOG_CACHE_GIB ("" sinon)."""
    ok = [(size, name) for name, size in sizes.items()
          if size and verdict(size, total, CATALOG_CACHE_GIB) == FITS]
    return max(ok)[1] if ok else ""
