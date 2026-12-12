"""Mesures du moniteur : machine (CPU, RAM, température, batterie), GPU Intel (xe), NPU, processus
OVMS, et métriques LLM d'OVMS (/metrics). Rien ne demande de privilège.

Sources (vérifiées sur utu, Panther Lake, le 2026-12-12) :
- /proc/stat, /proc/meminfo, /proc/<pid>/stat et status ;
- GPU : /sys/class/drm/card*/device/tile*/gt*/freq0/act_freq (fréquence réelle, 0 = au repos) et,
  pour OVMS, /proc/<pid>/fdinfo du pilote xe : drm-cycles-<moteur> / drm-total-cycles-<moteur>
  (part du temps GPU) et drm-total-<région> (mémoire) ;
- NPU : /sys/class/accel/accel0/device/npu_busy_time_us (cumul), npu_current_frequency_mhz,
  npu_max_frequency_mhz, npu_memory_utilization (octets) ; fdinfo intel_vpu : drm-total-memory ;
- hwmon : coretemp « Package id 0 », BAT0 power1_input (µW, seulement sur batterie) ;
- OVMS : /metrics avec --metrics_enable --metrics_list (préréglage all_llm : jetons, TTFT, TPOT,
  cache KV ; continuous batching seulement, pas les servables stateful ni le NPU).
"""
from __future__ import annotations

import os
import re
import time
from dataclasses import dataclass, field
from pathlib import Path

ROOT = Path("/")

# Métriques demandées à OVMS. Un nom inconnu du moteur l'empêche de démarrer (témoin du
# 2026-12-12 : « Invalid name in metrics_list ») : l'interface relance alors sans.
METRICS_LIST = ("all_llm,ovms_current_graphs,ovms_requests_accepted,ovms_graph_error,"
                "ovms_graph_loaded")


def _read(path: Path) -> str | None:
    try:
        return path.read_text()
    except OSError:
        return None


def _int(path: Path) -> int | None:
    t = _read(path)
    try:
        return int(t.strip()) if t is not None else None
    except ValueError:
        return None


# ------------------------------------------------------------------- lectures brutes
def cpu_times(root: Path = ROOT) -> tuple[int, int] | None:
    """(inactif, total) en jiffies, toutes les CPU."""
    t = _read(root / "proc/stat")
    if not t:
        return None
    v = [int(x) for x in t.split("\n", 1)[0].split()[1:]]
    idle = v[3] + (v[4] if len(v) > 4 else 0)          # idle + iowait
    return idle, sum(v[:8])


def meminfo(root: Path = ROOT) -> dict[str, int]:
    """Valeurs de /proc/meminfo, en octets."""
    out = {}
    for line in (_read(root / "proc/meminfo") or "").splitlines():
        k, _, rest = line.partition(":")
        parts = rest.split()
        if parts and parts[0].isdigit():
            out[k] = int(parts[0]) * (1024 if parts[1:2] == ["kB"] else 1)
    return out


def proc_usage(pid: int, root: Path = ROOT) -> tuple[int, int] | None:
    """(utime + stime en jiffies, RSS en octets) d'un processus."""
    stat = _read(root / f"proc/{pid}/stat")
    status = _read(root / f"proc/{pid}/status")
    if not stat or status is None:
        return None
    fields = stat.rsplit(")", 1)[1].split()               # le nom peut contenir des espaces
    ticks = int(fields[11]) + int(fields[12])
    m = re.search(r"^VmRSS:\s+(\d+) kB", status, re.M)
    return ticks, int(m.group(1)) * 1024 if m else 0


@dataclass
class DrmUsage:
    gpu_cycles: dict[str, tuple[int, int]] = field(default_factory=dict)   # moteur -> (cycles, total)
    gpu_memory: int = 0                                                     # octets
    npu_memory: int = 0
    seen_gpu: bool = False
    seen_npu: bool = False


_KIB = {"KiB": 1024, "MiB": 1024 ** 2, "GiB": 1024 ** 3}


def _size(value: str) -> int:
    parts = value.split()
    if not parts or not parts[0].isdigit():
        return 0
    return int(parts[0]) * (_KIB.get(parts[1], 1) if len(parts) > 1 else 1)   # « 0 » sans unité


def drm_usage(pid: int, root: Path = ROOT) -> DrmUsage:
    """Usage GPU xe et NPU d'un processus, d'après ses fdinfo. Un client DRM ouvert par plusieurs
    descripteurs n'est compté qu'une fois (drm-client-id)."""
    u = DrmUsage()
    seen: set[tuple[str, str]] = set()
    base = root / f"proc/{pid}/fdinfo"
    try:
        entries = os.listdir(base)
    except OSError:
        return u
    for fd in entries:
        text = _read(base / fd)
        if not text or "drm-driver:" not in text:
            continue
        kv = dict(line.split(":", 1) for line in text.splitlines() if ":" in line)
        kv = {k.strip(): v.strip() for k, v in kv.items()}
        driver, client = kv.get("drm-driver", ""), kv.get("drm-client-id", fd)
        if (driver, client) in seen:
            continue
        seen.add((driver, client))
        if driver == "xe":
            u.seen_gpu = True
            for k, v in kv.items():
                m = re.fullmatch(r"drm-cycles-(\w+)", k)
                if m:
                    eng = m.group(1)
                    c, t = u.gpu_cycles.get(eng, (0, 0))
                    u.gpu_cycles[eng] = (c + int(v), max(t, int(kv.get(f"drm-total-cycles-{eng}", 0))))
                elif re.fullmatch(r"drm-total-(system|gtt|vram\d*|stolen)", k):
                    u.gpu_memory += _size(v)
        elif driver == "intel_vpu":
            u.seen_npu = True
            u.npu_memory += _size(kv.get("drm-total-memory", "0"))
    return u


def gpu_frequencies(root: Path = ROOT) -> dict[str, tuple[int, int]]:
    """{gt: (fréquence réelle, max) en MHz} du GPU xe. gt0 = rendu/calcul, gt1 = média."""
    out = {}
    for card in sorted((root / "sys/class/drm").glob("card[0-9]*")):
        if not card.name[4:].isdigit():
            continue
        driver = card / "device/driver"
        if not driver.exists() or Path(os.path.realpath(driver)).name != "xe":
            continue
        for gt in sorted(card.glob("device/tile*/gt*")):
            act, mx = _int(gt / "freq0/act_freq"), _int(gt / "freq0/max_freq")
            if act is not None:
                out[gt.name] = (act, mx or 0)
        break
    return out


@dataclass
class Npu:
    busy_us: int
    freq: int
    max_freq: int
    memory: int


def npu(root: Path = ROOT) -> Npu | None:
    for dev in sorted((root / "sys/class/accel").glob("accel*")):
        d = dev / "device"
        busy = _int(d / "npu_busy_time_us")
        if busy is not None:
            return Npu(busy, _int(d / "npu_current_frequency_mhz") or 0,
                       _int(d / "npu_max_frequency_mhz") or 0, _int(d / "npu_memory_utilization") or 0)
    return None


def hwmon(root: Path = ROOT) -> tuple[float | None, float | None]:
    """(température du processeur en °C, puissance tirée de la batterie en W ; None sur secteur)."""
    temp = power = None
    for h in sorted((root / "sys/class/hwmon").glob("hwmon*")):
        name = (_read(h / "name") or "").strip()
        if name == "coretemp":
            for label in sorted(h.glob("temp*_label")):
                if (_read(label) or "").strip() == "Package id 0":
                    v = _int(label.with_name(label.name.replace("_label", "_input")))
                    temp = v / 1000 if v is not None else None
        elif name.startswith("BAT"):
            status = _read(h / "device/status") or ""
            v = _int(h / "power1_input")
            if v and "Discharging" in status:
                power = v / 1e6
    return temp, power


# ---------------------------------------------------------------- métriques OVMS
_METRIC = re.compile(r'^([a-zA-Z_:][\w:]*)(?:\{(.*)\})?\s+(\S+)')
_LABEL = re.compile(r'(\w+)="((?:[^"\\]|\\.)*)"')


def parse_prometheus(text: str) -> list[tuple[str, dict[str, str], float]]:
    out = []
    for line in text.splitlines():
        if not line or line.startswith("#"):
            continue
        m = _METRIC.match(line)
        if not m:
            continue
        try:
            value = float(m.group(3))
        except ValueError:
            continue
        out.append((m.group(1), dict(_LABEL.findall(m.group(2) or "")), value))
    return out


@dataclass
class GraphStats:
    name: str
    loaded: bool | None = None
    generated: float = 0.0         # jetons générés (cumul)
    prompt: float = 0.0
    gen_rate: float | None = None  # jetons/s sur l'intervalle
    ttft_ms: float | None = None   # moyenne sur l'intervalle, sinon depuis le démarrage
    tpot_ms: float | None = None
    kv_percent: float | None = None
    kv_bytes: float | None = None
    scheduled: float | None = None
    in_flight: float | None = None


def _sum_by_name(rows, metric: str) -> dict[str, float]:
    out: dict[str, float] = {}
    for n, labels, v in rows:
        if n == metric and "name" in labels:
            out[labels["name"]] = out.get(labels["name"], 0.0) + v
    return out


def graph_stats(rows, previous: dict[str, dict[str, float]] | None, dt: float) -> tuple[list[GraphStats], dict]:
    """Statistiques par graphe à partir de /metrics ; `previous` = cumuls du relevé précédent."""
    totals = {key: _sum_by_name(rows, metric) for key, metric in (
        ("gen", "ovms_llm_generated_tokens_total"), ("prompt", "ovms_llm_prompt_tokens_total"),
        ("ttft_sum", "ovms_llm_ttft_milliseconds_sum"), ("ttft_n", "ovms_llm_ttft_milliseconds_count"),
        ("tpot_sum", "ovms_llm_tpot_milliseconds_sum"), ("tpot_n", "ovms_llm_tpot_milliseconds_count"))}
    gauges = {key: _sum_by_name(rows, metric) for key, metric in (
        ("loaded", "ovms_graph_loaded"), ("kv", "ovms_kv_cache_utilization_percent"),
        ("kv_bytes", "ovms_kv_cache_size_bytes"), ("sched", "ovms_llm_scheduled_requests"),
        ("flight", "ovms_current_graphs"))}
    names = sorted(set().union(*totals.values(), *gauges.values()))
    prev = previous or {}
    out = []
    for name in names:
        g = GraphStats(name)
        cur = {k: totals[k].get(name, 0.0) for k in totals}
        p = prev.get(name)
        g.generated, g.prompt = cur["gen"], cur["prompt"]
        if p is not None and dt > 0:
            g.gen_rate = max(0.0, cur["gen"] - p["gen"]) / dt

        def mean(s: str, n: str) -> float | None:
            if p is not None and cur[n] > p[n]:
                return (cur[s] - p[s]) / (cur[n] - p[n])
            return cur[s] / cur[n] if cur[n] else None
        g.ttft_ms, g.tpot_ms = mean("ttft_sum", "ttft_n"), mean("tpot_sum", "tpot_n")
        if name in gauges["loaded"]:
            g.loaded = gauges["loaded"][name] > 0
        g.kv_percent = gauges["kv"].get(name)
        g.kv_bytes = gauges["kv_bytes"].get(name)
        g.scheduled = gauges["sched"].get(name)
        g.in_flight = gauges["flight"].get(name)
        out.append(g)
    return out, {n: {k: totals[k].get(n, 0.0) for k in totals} for n in names}


# ------------------------------------------------------------------- échantillonneur
@dataclass
class Snapshot:
    cpu: float | None = None             # % machine
    mem_used: int = 0
    mem_total: int = 0
    swap_used: int = 0
    swap_total: int = 0
    temp: float | None = None
    battery_w: float | None = None
    gpu_freq: dict[str, tuple[int, int]] = field(default_factory=dict)
    npu: float | None = None             # % occupé
    npu_freq: int = 0
    npu_max: int = 0
    npu_memory: int = 0
    present_npu: bool = False
    # processus OVMS (None si pas de serveur géré)
    ovms_cpu: float | None = None        # % d'un cœur
    ovms_rss: int | None = None
    ovms_gpu: float | None = None        # % du temps du moteur GPU le plus chargé
    ovms_gpu_engines: dict[str, float] = field(default_factory=dict)
    ovms_gpu_memory: int | None = None
    ovms_npu_memory: int | None = None


class Sampler:
    """Garde le relevé précédent pour transformer les cumuls en pourcentages."""

    def __init__(self, root: Path = ROOT, clock=time.monotonic) -> None:
        self.root = root
        self.clock = clock
        self.ticks = os.sysconf("SC_CLK_TCK") if hasattr(os, "sysconf") else 100
        self._cpu = None
        self._npu = None
        self._proc = None      # (pid, t, ticks)
        self._gpu = None       # (pid, cycles)

    def sample(self, pid: int | None) -> Snapshot:
        r, now, s = self.root, self.clock(), Snapshot()
        cpu = cpu_times(r)
        if cpu and self._cpu:
            di, dt = cpu[0] - self._cpu[0], cpu[1] - self._cpu[1]
            s.cpu = 100.0 * (1 - di / dt) if dt > 0 else None
        self._cpu = cpu
        m = meminfo(r)
        s.mem_total = m.get("MemTotal", 0)
        s.mem_used = s.mem_total - m.get("MemAvailable", 0)
        s.swap_total = m.get("SwapTotal", 0)
        s.swap_used = s.swap_total - m.get("SwapFree", 0)
        s.temp, s.battery_w = hwmon(r)
        s.gpu_freq = gpu_frequencies(r)
        n = npu(r)
        if n:
            s.present_npu = True
            s.npu_freq, s.npu_max, s.npu_memory = n.freq, n.max_freq, n.memory
            if self._npu:
                dt = now - self._npu[0]
                s.npu = min(100.0, 100.0 * (n.busy_us - self._npu[1]) / (dt * 1e6)) if dt > 0 else None
            self._npu = (now, n.busy_us)
        if pid:
            pu = proc_usage(pid, r)
            if pu:
                s.ovms_rss = pu[1]
                if self._proc and self._proc[0] == pid and now > self._proc[1]:
                    s.ovms_cpu = 100.0 * (pu[0] - self._proc[2]) / self.ticks / (now - self._proc[1])
                self._proc = (pid, now, pu[0])
            d = drm_usage(pid, r)
            if d.seen_gpu:
                s.ovms_gpu_memory = d.gpu_memory
                if self._gpu and self._gpu[0] == pid:
                    for eng, (c, t) in d.gpu_cycles.items():
                        pc, pt = self._gpu[1].get(eng, (c, t))
                        if t > pt:
                            s.ovms_gpu_engines[eng] = min(100.0, 100.0 * (c - pc) / (t - pt))
                    s.ovms_gpu = max(s.ovms_gpu_engines.values(), default=0.0)
                self._gpu = (pid, d.gpu_cycles)
            if d.seen_npu:
                s.ovms_npu_memory = d.npu_memory
        else:
            self._proc = self._gpu = None
        return s
