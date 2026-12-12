#!/usr/bin/env python3
"""Faux nix-build : « construit » un moteur en liant le faux ovms (tests uniquement)."""
import os, sys
from pathlib import Path

a = sys.argv[1:]
def argstr(name):
    i = a.index(name)
    return a[i + 1]
out = Path(a[a.index("--out-link") + 1])
print(f"these 2 derivations will be built: ovms {argstr('version')}", flush=True)
if "casse" in argstr("url"):
    print("error: builder failed", flush=True); sys.exit(1)
store = Path(os.environ["FAKE_NIX_STORE"]) / argstr("sha256")[:20]
(store / "bin").mkdir(parents=True, exist_ok=True)
target = store / "bin" / "ovms"
if not target.exists():
    target.symlink_to(Path(__file__).resolve().parent / "fake_ovms.py")
out.parent.mkdir(parents=True, exist_ok=True)
if out.is_symlink():
    out.unlink()
out.symlink_to(store)
print(store, flush=True)
