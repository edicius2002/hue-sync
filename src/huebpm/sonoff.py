"""Recuperación del coordinador USB registrado para una entrada ZHA local."""

import json
import os
import re
import subprocess
import sys
from pathlib import Path
from urllib.parse import urlsplit


def reattach_coordinator(url: str, entry_id: str) -> bool:
    if sys.platform != "win32" or urlsplit(url).hostname not in {"localhost", "127.0.0.1", "::1"}:
        return False
    if not entry_id or not os.environ.get("LOCALAPPDATA") or not os.environ.get("PROGRAMFILES"):
        return False
    registration = Path(os.environ["LOCALAPPDATA"]) / "Hue BPM Sync" / "coordinador.json"
    usbipd = Path(os.environ["PROGRAMFILES"]) / "usbipd-win" / "usbipd.exe"
    try:
        if not registration.is_file():
            return False
        saved = json.loads(registration.read_text(encoding="utf-8-sig"))
        if saved["url"] != url.rstrip("/") or saved["entry_id"] != entry_id:
            return False
        instance = saved["instance_id"]
        if not isinstance(instance, str) or not instance:
            return False
        result = subprocess.run([usbipd, "state"], capture_output=True, check=True,
                                encoding="utf-8-sig", timeout=5)
        devices = [d for d in json.loads(result.stdout)["Devices"]
                   if d.get("InstanceId") == instance]
        if len(devices) != 1:
            return False
        device = devices[0]
        bus = device["BusId"]
        if (not device["PersistedGuid"] or device["ClientIPAddress"] is not None
                or not isinstance(bus, str) or not re.fullmatch(r"[0-9]+-[0-9]+", bus)):
            return False
        subprocess.run([usbipd, "attach", "--wsl", "--busid", bus], check=True, timeout=15)
        return True
    except (OSError, ValueError, TypeError, KeyError, AttributeError, subprocess.SubprocessError) as exc:
        print(f"No se pudo reconectar el coordinador registrado a WSL: {exc}")
        return False
