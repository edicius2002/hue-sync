"""Instala el lector del catálogo en la Pi usando el SSH del usuario."""

import argparse
import os
import subprocess
import tempfile
import uuid
import zipfile
from pathlib import Path


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--host", default=os.environ.get("HUE_SYNC_PI_HOST", "bodas"))
    host = parser.parse_args().host
    options = ["-o", "BatchMode=yes", "-o", "StrictHostKeyChecking=yes"]
    ssh = ["ssh", *options, "--", host]
    base = ".local/share/hue-sync"
    stage = f"{base}/catalog-{uuid.uuid4().hex}.pyz"
    src = Path(__file__).resolve().parents[1] / "src"
    with tempfile.TemporaryDirectory() as directory:
        app = Path(directory) / "catalog.pyz"
        with zipfile.ZipFile(app, "w", compression=zipfile.ZIP_DEFLATED) as archive:
            archive.writestr("__main__.py", "from huebpm.pi_catalog import serve\nserve()\n")
            for module in ("__init__", "media", "beat_catalog", "pi_catalog"):
                name = f"huebpm/{module}.py"
                archive.write(src / name, name)
        subprocess.run([*ssh, f"umask 077 && mkdir -p {base}"], check=True)
        subprocess.run(["scp", *options, "--", str(app), f"{host}:{stage}"], check=True)
        # Comprueba Python y sus dependencias antes del reemplazo atómico.
        subprocess.run([*ssh, f"PYTHONPATH={stage} python3 -c 'import huebpm.pi_catalog'"
                              f" && mv {stage} {base}/catalog.pyz"], check=True)


if __name__ == "__main__":
    main()
