"""Consulta el catálogo en la Raspberry mediante el alias SSH configurado."""

import json
import os
import subprocess
import sys
from dataclasses import asdict
from pathlib import Path

from .beat_catalog import BeatCatalog, BeatData
from .media import Track


def resolve_on_pi(track: Track) -> BeatData:
    host = os.environ.get("HUE_SYNC_PI_HOST", "bodas")
    result = subprocess.run(
        ["ssh", "-T", "-o", "BatchMode=yes", "-o", "StrictHostKeyChecking=yes",
         "-o", "ConnectTimeout=5", "--", host, "python3 .local/share/hue-sync/catalog.pyz"],
        input=json.dumps(asdict(track)).encode("ascii"), capture_output=True, timeout=90,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    if result.returncode:
        raise RuntimeError(result.stderr.decode("utf8", errors="replace").strip())
    row = json.loads(result.stdout)
    return BeatData(tuple(row["beats"]), row["bpm"], row["recording"])


def serve():
    """Punto de entrada del archivo catalog.pyz instalado en la Pi."""
    catalog = BeatCatalog(Path.home() / ".local/share/hue-sync/beats")
    try:
        data = catalog.resolve(Track(**json.load(sys.stdin)))
        print(json.dumps(asdict(data), allow_nan=False))
    finally:
        catalog.http.close()
