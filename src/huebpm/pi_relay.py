"""Acceso del motor remoto a WASAPI, SMTC y la salida física del PC."""

import base64
import os
import subprocess
import threading
import time
from contextlib import ExitStack, suppress
from dataclasses import asdict

from .audio.capture import LoopbackCapture, resolve_device
from .cli.sync import open_output, run_sync
from .effects.modes import get_effect
from .media import poll_playback
from .pi_engine import read_message, write_message


class PlaybackRelay:
    def __init__(self):
        self.current = None
        self.sent = None
        self.stop = threading.Event()

    def publish(self, playback):
        self.current = playback

    def changes(self):
        playback = self.current
        if playback is self.sent:
            return {}
        self.sent = playback
        if playback is None:
            return {"playback": None}
        data = asdict(playback)
        data["age"] = max(0, time.perf_counter() - data.pop("observed"))
        return {"playback": data}


class AudioGap(Exception):
    """El motor debe tomar una referencia nueva tras una pausa del enlace."""


class PiUnavailable(Exception):
    """El transporte SSH o el motor remoto no están disponibles."""


def _startup_message(proc):
    # ConnectTimeout cubre SSH. El saludo del proceso remoto también tiene un límite.
    timeout = threading.Timer(12, proc.kill)
    timeout.start()
    try:
        return read_message(proc.stdout)
    finally:
        timeout.cancel()
        timeout.join()


def _connect_engine(resources, command):
    try:
        proc = subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE)
        resources.callback(close_link, proc)
        hello = _startup_message(proc)
    except EOFError as exc:
        raise PiUnavailable("No se recibió el saludo del motor por SSH.") from exc
    except (OSError, ValueError) as exc:
        raise PiUnavailable(str(exc)) from exc
    if not isinstance(hello, dict) or hello.get("engine") != 1 or not hello.get("host"):
        raise PiUnavailable("El motor remoto no respondió con una versión compatible.")
    return proc, hello["host"]


def _send_to_pi(proc, message):
    try:
        write_message(proc.stdin, message)
    except OSError as exc:
        raise PiUnavailable("Se perdió el enlace SSH.") from exc


class AudioRelay:
    def __init__(self, buffer, rate):
        self.buffer, self.rate = buffer, rate
        self.index = buffer.total_written
        self.last_audio = self.through = time.perf_counter()

    def packet(self):
        now = time.perf_counter()
        limit = max(1, self.rate // 4)
        if self.buffer.total_written - self.index > limit:
            raise AudioGap
        samples, self.index = self.buffer.read_since(self.index, limit)
        pcm = samples.astype("<f4", copy=False).tobytes()
        if pcm:
            self.through = self.last_audio = now
        elif now - self.last_audio > 0.12:
            # WASAPI puede suspender callbacks cuando el reproductor se detiene.
            count = min(limit, round((now - self.through) * self.rate))
            pcm = bytes(4 * count)
            self.through = now
        return base64.b64encode(pcm).decode("ascii")


def run_pi_sync(cfg, duration, mode, area_id, dry_run, beat_maps=True):
    deadline = time.monotonic() + duration if duration else None
    while True:
        try:
            return _session(cfg, duration, mode, area_id, dry_run, beat_maps)
        except AudioGap:
            print("Se interrumpió el flujo de audio. Resincronizando con la Pi.")
            if deadline is not None:
                duration = deadline - time.monotonic()
                if duration <= 0:
                    return 1


def _session(cfg, duration, mode, area_id, dry_run, beat_maps):
    host = os.environ.get("HUE_SYNC_PI_HOST", "bodas")
    started = None
    command = [
        "ssh",
        "-T",
        "-o",
        "BatchMode=yes",
        "-o",
        "StrictHostKeyChecking=yes",
        "-o",
        "ConnectTimeout=5",
        "-o",
        "ServerAliveInterval=3",
        "-o",
        "ServerAliveCountMax=2",
        "--",
        host,
        "OPENBLAS_NUM_THREADS=1 python3 -u .local/share/hue-sync/engine.pyz",
    ]
    try:
        get_effect(mode or cfg.effects.mode)
        if cfg.output.backend == "zha" and area_id:
            raise ValueError("--area solo se aplica a Hue.")
        device = resolve_device(cfg.audio.device_index, cfg.audio.device_name)
        cfg.render.compensation_for(device.name)
        capture = LoopbackCapture(device, cfg.audio.blocksize, cfg.audio.buffer_seconds)
        with ExitStack() as resources:
            session, channels = open_output(cfg, area_id, dry_run)
            if session:
                resources.callback(session.stop)
            print(f"Conectando por SSH a {host}...", flush=True)
            proc, engine_host = _connect_engine(resources, command)
            media = PlaybackRelay()
            if beat_maps:
                threading.Thread(
                    target=poll_playback,
                    args=(media.stop, media.publish),
                    daemon=True,
                    name="hue-media",
                ).start()
                resources.callback(media.stop.set)
            resources.callback(capture.stop)
            render_config = asdict(cfg)
            # El PC aplica la configuración de los focos al abrir la salida física.
            # El render remoto solo necesita el tipo de salida y el número de canales.
            render_config["output"] = {"backend": cfg.output.backend}
            _send_to_pi(
                proc,
                {
                    "config": render_config,
                    "device": asdict(device),
                    "duration": duration,
                    "mode": mode,
                    "maps": beat_maps,
                    "dry_run": dry_run,
                    "channels": channels,
                },
            )
            audio = None
            while True:
                try:
                    frame = _startup_message(proc) if audio is None else read_message(proc.stdout)
                except EOFError:
                    try:
                        status = proc.wait(timeout=5)
                    except subprocess.TimeoutExpired as exc:
                        raise PiUnavailable("El motor dejó de responder por SSH.") from exc
                    if status == 130:
                        return status
                    if status != 0 or audio is None:
                        raise PiUnavailable(f"SSH o el motor remoto terminó con código {status}.") from None
                    return status
                except (OSError, ValueError) as exc:
                    raise PiUnavailable(str(exc)) from exc
                if not isinstance(frame, dict) or not {"colors", "options"} <= frame.keys():
                    raise PiUnavailable("El motor remoto devolvió un cuadro incompatible.")
                if audio is None:
                    print(f"Motor de luces en {engine_host}.", flush=True)
                    capture.start()
                    audio = AudioRelay(capture.buffer, device.samplerate)
                    started = time.monotonic()
                colors = {int(i): tuple(rgb) for i, rgb in frame["colors"].items()}
                pcm = audio.packet()
                delivered = True
                if session:
                    delivered = session.send(colors, **frame["options"])
                    session.keepalive()
                _send_to_pi(
                    proc,
                    {
                        "delivered": delivered,
                        "failed": getattr(session, "failed_frames", 0),
                        "pcm": pcm,
                        **media.changes(),
                    },
                )
    except KeyboardInterrupt:
        return 0
    except PiUnavailable as exc:
        print(f"{host} no disponible ({exc}). Motor de luces en Windows.", flush=True)
        if duration and started is not None:
            duration -= time.monotonic() - started
            if duration <= 0:
                return 0
        return run_sync(cfg, duration, mode, area_id, dry_run, beat_maps=False)
    except (EOFError, OSError, RuntimeError, ValueError, subprocess.TimeoutExpired) as exc:
        print(f"No se pudo completar la sincronización: {exc}")
        return 1


def close_link(proc):
    with suppress(BrokenPipeError):
        proc.stdin.close()
    proc.stdout.close()
    try:
        proc.wait(timeout=3)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.wait()
