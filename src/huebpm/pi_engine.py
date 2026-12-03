"""Motor de la Pi. Un intercambio SSH por frame une el render con los periféricos."""

import base64
import json
import socket
import sys
import time
from contextlib import closing, redirect_stdout
from pathlib import Path

import numpy as np

from .audio.capture import DeviceInfo
from .audio.ringbuffer import RingBuffer
from .beat_catalog import BeatCatalog
from .beat_maps import LiveBeatMaps
from .cli.sync import render
from .config import Config, _apply
from .effects.modes import get_effect
from .media import Playback, Track


def write_message(stream, value):
    stream.write(json.dumps(value, separators=(",", ":"), allow_nan=False).encode("ascii") + b"\n")
    stream.flush()


def read_message(stream):
    line = stream.readline(4 * 1024 * 1024)
    if not line:
        raise EOFError("Se cerró el enlace con los periféricos.")
    if not line.endswith(b"\n"):
        raise ValueError("Mensaje de sincronización incompleto.")
    return json.loads(line)


class InputStream:
    def __init__(self, device, seconds):
        self.buffer = RingBuffer(int(device.samplerate * seconds))

    def start(self):
        pass  # La captura física pertenece al cliente.

    def stop(self):
        pass


class FrameOutput:
    def __init__(self, reader, writer, capture, maps):
        self.reader, self.writer = reader, writer
        self.capture, self.maps = capture, maps
        self.failed_frames = 0

    def send(self, channels, **options):
        write_message(self.writer, {"colors": channels, "options": options})
        reply = read_message(self.reader)
        now = time.perf_counter()
        self.capture.buffer.write(np.frombuffer(base64.b64decode(reply["pcm"]), dtype="<f4"))
        if self.maps and "playback" in reply:
            row = reply["playback"]
            self.maps.publish(
                Playback(
                    Track(**row["track"]),
                    row["app"],
                    row["position"],
                    now - row["age"],
                    row["speed"],
                )
                if row
                else None
            )
        self.failed_frames = reply["failed"]
        return reply["delivered"]

    def keepalive(self):
        pass  # Cada respuesta incluye el estado del transporte físico.

    def stop(self):
        pass  # El cliente libera sus periféricos al recibir EOF.


def serve():
    reader, writer = sys.stdin.buffer, sys.stdout.buffer
    with redirect_stdout(sys.stderr):
        write_message(writer, {"engine": 1, "host": socket.gethostname()})
        setup = read_message(reader)
        cfg = Config()
        for section in ("audio", "analysis", "effects", "output", "render"):
            _apply(getattr(cfg, section), setup["config"][section])
        cfg.env_overrides = setup["config"]["env_overrides"]
        device = DeviceInfo(**setup["device"])
        effect = get_effect(setup["mode"] or cfg.effects.mode)
        capture = InputStream(device, cfg.audio.buffer_seconds)
        catalog = BeatCatalog(Path.home() / ".local/share/hue-sync/beats")
        with closing(catalog.http):
            maps = (
                LiveBeatMaps(resolver=catalog.resolve, read_media=False) if setup["maps"] else None
            )
            output = FrameOutput(reader, writer, capture, maps)
            return render(
                cfg,
                setup["duration"],
                setup["mode"],
                setup["dry_run"],
                effect,
                device,
                capture,
                output,
                setup["channels"],
                maps,
            )
