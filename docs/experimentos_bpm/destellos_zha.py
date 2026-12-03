"""Mide destellos con audio de referencia y los dos focos ZHA configurados.

Ejecutar con el sincronizador detenido. Usa luces reales y no reproduce sonido.
"""
# ruff: noqa: E402 -- usa el código del checkout
import argparse
import asyncio
import sys
import threading
import time
from pathlib import Path
from unittest.mock import patch

import aiohttp
import numpy as np

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))
from huebpm.audio.capture import resolve_device
from huebpm.audio.ringbuffer import RingBuffer
from huebpm.cli import sync
from huebpm.cli.analyze import load_wav
from huebpm.config import load_config
from huebpm.testing.synth import click_track
from huebpm.zha import ZhaSession


class ReferenceCapture:
    def __init__(self, samples, rate, block):
        self.samples = samples
        self.buffer = RingBuffer(rate * 2)
        self.rate = rate
        self.block = block
        self.done = threading.Event()
        self.thread = threading.Thread(target=self.feed)
        self.origin = None

    def start(self):
        self.origin = time.perf_counter()
        self.thread.start()

    def stop(self):
        self.done.set()
        self.thread.join()

    def feed(self):
        for pos in range(0, len(self.samples), self.block):
            chunk = self.samples[pos:pos + self.block]
            due = self.origin + (pos + len(chunk)) / self.rate
            if self.done.wait(max(0, due - time.perf_counter())):
                break
            self.buffer.write(chunk)


def score(label, reference, events, lo, hi):
    events = [t for t in events if lo <= t < hi]
    reference = [t for t in reference if lo <= t < hi]
    i = j = 0
    errors = []
    while i < len(reference) and j < len(events):
        error = events[j] - reference[i]
        if error < -.070:
            j += 1
        elif error > .070:
            i += 1
        else:
            errors.append(1000 * error)
            i += 1
            j += 1
    timing = ""
    if errors:
        timing = (f" mediana_ms={np.median(errors):.1f}"
                  f" p95_abs_ms={np.percentile(np.abs(errors), 95):.1f}")
    print(f"{label} aciertos={len(errors)}/{len(reference)} "
          f"extras={len(events)-len(errors)}{timing}", flush=True)


async def measure(bpm, duration, wav=None, lead_ms=None):
    cfg = load_config(ROOT / "config.yaml")
    device = resolve_device(cfg.audio.device_index, cfg.audio.device_name)
    if lead_ms is not None:
        cfg.render.latency_by_device_ms = {device.name: lead_ms}
    if wav is None:
        audio, beats = click_track(bpm, duration, device.samplerate, downbeat_accent=2.0)
        label = f"{bpm:g} BPM"
    else:
        samples, rate = load_wav(wav)
        duration = min(duration, len(samples) / rate)
        audio = np.interp(np.arange(round(duration * device.samplerate)) * rate / device.samplerate,
                          np.arange(len(samples)), samples).astype(np.float32)
        beats = np.loadtxt(wav.with_suffix(".beats"), usecols=0, ndmin=1)
        beats = beats[beats < duration]
        label = wav.name
    cap = ReferenceCapture(audio, device.samplerate, cfg.audio.blocksize)
    session = ZhaSession(cfg.output)
    orders, states, previous = {}, {}, {}
    sent_at, delays = {}, {}

    def observe(table, entity, level, t, context):
        if entity not in table or level is None:
            return
        key = (id(table), entity)
        if level >= 250 and previous.get(key, 0) < 250:
            table[entity].append(t)
            if context and table is orders:
                sent_at[entity, context] = t
            if table is states and (entity, context) in sent_at:
                delays[entity].append(1000 * (t - sent_at[entity, context]))
        previous[key] = level

    try:
        lights = session.lights()
        for row in lights:
            if row["entity"] in cfg.output.lights or row["ieee"] in cfg.output.lights:
                orders[row["entity"]] = []
                states[row["entity"]] = []
                delays[row["entity"]] = []
        if len(orders) != len(cfg.output.lights):
            raise RuntimeError("Faltan luces de la configuración")
        async with aiohttp.ClientSession() as http, http.ws_connect(
            cfg.output.url.replace("http", "ws", 1) + "/api/websocket"
        ) as ws:
            await ws.receive_json()
            await ws.send_json({"type": "auth", "access_token": session.token})
            if (await ws.receive_json())["type"] != "auth_ok":
                raise RuntimeError("Autenticación WS fallida")
            for i, kind in enumerate(("call_service", "state_changed"), 1):
                await ws.send_json({"id": i, "type": "subscribe_events", "event_type": kind})
                while True:
                    msg = await ws.receive_json()
                    if msg.get("type") == "result" and msg.get("id") == i:
                        if not msg["success"]:
                            raise RuntimeError(f"Fallo al suscribirse a {kind}")
                        break
            with patch.object(sync, "LoopbackCapture", return_value=cap):
                runner = asyncio.create_task(asyncio.to_thread(
                    sync.run_sync, cfg, duration=duration, beat_maps=False))
                while not runner.done():
                    try:
                        msg = await asyncio.wait_for(ws.receive_json(), .25)
                    except TimeoutError:
                        continue
                    t = time.perf_counter()
                    event = msg.get("event", {})
                    data = event.get("data", {})
                    context = event.get("context", {}).get("id")
                    if event.get("event_type") == "state_changed":
                        state = data.get("new_state") or {}
                        level = (0 if state.get("state") == "off" else
                                 state.get("attributes", {}).get("brightness"))
                        observe(states, data.get("entity_id"), level, t, context)
                    elif data.get("domain") == "light":
                        sd = data.get("service_data", {})
                        entities = sd.get("entity_id", [])
                        level = sd.get("brightness", 0 if data["service"] == "turn_off" else None)
                        for e in [entities] if isinstance(entities, str) else entities:
                            observe(orders, e, level, t, context)
                if await runner:
                    raise RuntimeError("La sesión ZHA terminó con error")
    finally:
        session.stop()
    reference = cap.origin + beats
    first = int(np.searchsorted(beats, 6))
    if first == 0 or first >= len(reference):
        raise ValueError("La referencia debe abarcar el arranque y varios golpes tras 6 s")
    lo = (reference[first - 1] + reference[first]) / 2
    hi = reference[-1] + np.median(np.diff(reference)) / 2
    hi = min(hi, cap.origin + duration)
    print(f"Referencia {label}; ventana {lo-cap.origin:.2f}..{hi-cap.origin:.2f} s")
    for entity in orders:
        lead = cfg.render.compensation_for(device.name) / 1000
        score(entity + " orden vs envío previsto", reference - lead, orders[entity],
              lo - lead, hi - lead)
        score(entity + " estado", reference, states[entity], lo, hi)
        if delays[entity]:
            print(f"{entity} orden->estado por contexto HA n={len(delays[entity])} "
                  f"mediana_ms={np.median(delays[entity]):.1f} "
                  f"p95_ms={np.percentile(delays[entity], 95):.1f}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("bpm", type=float, nargs="*")
    parser.add_argument("--wav", type=Path, nargs="+", help="WAV con anotaciones .beats de GTZAN")
    parser.add_argument("--duration", type=float, default=24)
    parser.add_argument("--lead-ms", type=float, help="Compensación sólo para esta prueba")
    args = parser.parse_args()
    if not (args.bpm or args.wav):
        parser.error("Indica al menos un BPM o un WAV")
    for tempo in args.bpm:
        asyncio.run(measure(tempo, args.duration, lead_ms=args.lead_ms))
    for path in args.wav or []:
        asyncio.run(measure(None, args.duration, path, args.lead_ms))
