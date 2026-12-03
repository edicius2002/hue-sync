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
    parser.add_argument("--engine", action="store_true", help="instalar el motor de sincronización")
    args = parser.parse_args()
    host = args.host
    app_name, module = ("engine", "pi_engine") if args.engine else ("catalog", "pi_catalog")
    options = ["-o", "BatchMode=yes", "-o", "StrictHostKeyChecking=yes"]
    ssh = ["ssh", *options, "--", host]
    base = ".local/share/hue-sync"
    stage = f"{base}/{app_name}-{uuid.uuid4().hex}.pyz"
    src = Path(__file__).resolve().parents[1] / "src"
    with tempfile.TemporaryDirectory() as directory:
        app = Path(directory) / f"{app_name}.pyz"
        with zipfile.ZipFile(app, "w", compression=zipfile.ZIP_DEFLATED) as archive:
            archive.writestr(
                "__main__.py", f"from huebpm.{module} import serve\nraise SystemExit(serve())\n"
            )
            package = src / "huebpm"
            files = (
                package.rglob("*.py")
                if args.engine
                else (
                    package / f"{name}.py"
                    for name in ("__init__", "media", "beat_catalog", "pi_catalog")
                )
            )
            for path in files:
                archive.write(path, path.relative_to(src))
        subprocess.run([*ssh, f"umask 077 && mkdir -p {base}"], check=True)
        subprocess.run(["scp", *options, "--", str(app), f"{host}:{stage}"], check=True)
        # Comprueba Python y sus dependencias antes del reemplazo atómico.
        subprocess.run(
            [
                *ssh,
                f"PYTHONPATH={stage} python3 -c 'import huebpm.{module}'"
                f" && mv {stage} {base}/{app_name}.pyz",
            ],
            check=True,
        )


if __name__ == "__main__":
    main()
