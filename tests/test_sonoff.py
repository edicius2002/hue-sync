import json
from unittest.mock import Mock

import pytest

from huebpm import sonoff


@pytest.mark.parametrize("case", [
    "registrado", "otro_usb", "duplicado", "ocupado", "sin_compartir", "sin_bus",
    "otra_entrada", "remoto", "sin_registro", "estado_incompleto",
])
def test_solo_reconecta_el_usb_registrado_y_libre(case, tmp_path, monkeypatch):
    monkeypatch.setattr(sonoff.sys, "platform", "win32")
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    monkeypatch.setenv("PROGRAMFILES", str(tmp_path))
    url = "http://127.0.0.1:8123"
    registration = tmp_path / "Hue BPM Sync" / "coordinador.json"
    registration.parent.mkdir()
    if case != "sin_registro":
        registration.write_text(json.dumps(dict(url=url, entry_id="zha1", instance_id="usb1")))
    device = dict(InstanceId="usb2" if case == "otro_usb" else "usb1",
                  PersistedGuid=None if case == "sin_compartir" else "guid",
                  ClientIPAddress="192.0.2.2" if case == "ocupado" else None,
                  BusId=None if case == "sin_bus" else "1-3")
    if case == "estado_incompleto":
        del device["ClientIPAddress"]
    devices = [device, device] if case == "duplicado" else [device]
    run = Mock(return_value=Mock(stdout=json.dumps({"Devices": devices})))
    monkeypatch.setattr(sonoff.subprocess, "run", run)
    assert sonoff.reattach_coordinator(
        "http://remote" if case == "remoto" else url, "otra" if case == "otra_entrada" else "zha1",
    ) is (case == "registrado")
    calls = [c.args[0][1:] for c in run.call_args_list]
    if case == "registrado":
        assert calls == [["state"], ["attach", "--wsl", "--busid", "1-3"]]
    else:
        assert calls in ([], [["state"]])
