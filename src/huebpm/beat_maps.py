"""Selecciona una rejilla de catálogo solo mientras encaje con el audio del PC."""

from __future__ import annotations

import asyncio
import logging
import math
import statistics
import threading
import time
from bisect import bisect_left, bisect_right
from collections import deque
from dataclasses import dataclass

from .beat_catalog import BeatCatalog, BeatData
from .media import Playback, Track, read_playback

log = logging.getLogger(__name__)


@dataclass(frozen=True)
class MapBeat:
    start: float
    period: float
    locked: bool = True

    def phase(self, now: float) -> float:
        return ((now - self.start) / self.period) % 1.0

    def prediction_weight(self, now: float) -> float:
        return 1.0


class MapFollower:
    def __init__(self):
        self.generation = -1
        self.since = 0.0
        self.onsets: deque[float] = deque(maxlen=128)
        self.checked = -math.inf
        self.offset: float | None = None

    def frame(self, generation, playback, data, onset, now, target) -> MapBeat | None:
        if self.generation != generation:
            self.generation = generation
            self.onsets.clear()
            self.since = now
            self.offset = None
            self.checked = -math.inf
        if playback is None or now - playback.observed > 1.0:
            self.onsets.clear()
            self.offset = None
            self.since = now
            return None
        if self.since <= onset <= now and (not self.onsets or onset > self.onsets[-1]):
            self.onsets.append(onset)
        while self.onsets and self.onsets[0] < now - 4.5:
            self.onsets.popleft()
        if not data.beats:
            self.offset = None
            return None
        if now - self.checked >= 0.10:
            self.checked = now
            self.offset = self._alignment(playback, data.beats)
        if self.offset is None or not self.onsets:
            return None
        # offset = posición del audio observado menos la marca del catálogo.
        position = playback.at(target) - self.offset
        i = bisect_right(data.beats, position)
        if i == 0 or i == len(data.beats):
            return None
        period = (data.beats[i] - data.beats[i - 1]) / playback.speed
        if not 0.18 <= period <= 1.6 or now - self.onsets[-1] > min(1.25, 1.8 * period):
            return None
        return MapBeat(target - (position - data.beats[i - 1]) / playback.speed, period)

    def _alignment(self, playback, beats):
        if len(self.onsets) < 4:
            return None
        times = [playback.at(t) for t in self.onsets]
        tolerance = 0.070 * playback.speed
        lo = bisect_left(beats, times[0] - tolerance)
        hi = bisect_right(beats, times[-1] + tolerance)
        if hi - lo < 4:
            return None

        def error(t):
            i = bisect_left(times, t)
            return min((v - t for v in times[max(0, i - 1) : i + 1]), key=abs)

        errors = [error(t) for t in beats[lo:hi]]
        hits = [e for e in errors if abs(e) <= tolerance]
        # Si los contratiempos explican tantos ataques como el mapa, la fase es ambigua.
        rivals = sum(
            abs(error((beats[i] + beats[i + 1]) / 2)) <= tolerance for i in range(lo, hi - 1)
        )
        if len(hits) < max(4, 0.60 * len(errors)) or len(hits) <= rivals + 1:
            return None
        if not any(abs(e) <= tolerance for e in errors[-2:]):
            return None
        return statistics.median(hits)


class LiveBeatMaps:
    """El render solo lee instantáneas. WinRT y HTTP tienen hilos independientes."""

    def __init__(self):
        self.transport: tuple[int, Playback | None] = (0, None)
        self.result: tuple[Track | None, BeatData] = (None, BeatData())
        self.status = "LOCAL"
        self.stop_event = threading.Event()
        self.follower = MapFollower()
        self.threads = [
            threading.Thread(target=self._media_thread, daemon=True, name="hue-media"),
            threading.Thread(target=self._catalog_thread, daemon=True, name="hue-catalog"),
        ]

    def start(self):
        for thread in self.threads:
            thread.start()

    def stop(self):
        self.stop_event.set()
        for thread in self.threads:
            thread.join(timeout=0.5)

    def publish(self, playback):
        gen, old = self.transport
        if old is None or playback is None:
            changed = old is not playback
        else:
            changed = (
                old.track != playback.track
                or old.app != playback.app
                or old.speed != playback.speed
                or playback.observed - old.observed > 1
                or abs(old.at(playback.observed) - playback.position) > 0.14
            )
        self.transport = gen + int(changed), playback

    def _media_thread(self):
        try:
            from winsdk.windows.media.control import (
                GlobalSystemMediaTransportControlsSessionManager,
            )
        except ImportError:
            log.warning("Sin lector multimedia de Windows. Se mantiene el audio local.")
            return

        async def poll():
            manager = None
            while not self.stop_event.is_set():
                try:
                    if manager is None:
                        manager = (
                            await GlobalSystemMediaTransportControlsSessionManager.request_async()
                        )
                    self.publish(await read_playback(manager))
                except Exception:
                    # La sesión puede desaparecer mientras WinRT entrega los metadatos.
                    self.publish(None)
                    manager = None
                    log.debug("Sesión multimedia no disponible", exc_info=True)
                    await asyncio.sleep(0.75)
                await asyncio.sleep(0.20)

        asyncio.run(poll())

    def _catalog_thread(self):
        catalog = BeatCatalog()
        cache = {}
        try:
            while not self.stop_event.wait(0.20):
                _, playing = self.transport
                if not playing or time.perf_counter() - playing.observed > 1:
                    continue
                track = playing.track
                entry = cache.get(track)
                if entry and entry[0] > time.monotonic():
                    self.result = track, entry[1]
                    continue
                try:
                    data = catalog.resolve(track)
                    ttl = 3600 if not data.beats else 86400
                except Exception:
                    log.debug("El catálogo no respondió", exc_info=True)
                    data, ttl = BeatData(), 30
                cache[track] = time.monotonic() + ttl, data
                if len(cache) > 128:
                    del cache[next(iter(cache))]
                self.result = track, data
                self.stop_event.wait(1.05)  # límite de consultas de MusicBrainz
        finally:
            catalog.http.close()

    def select(self, engine, state, now, target):
        gen, playback = self.transport
        key, data = self.result
        fresh = playback is not None and now - playback.observed <= 1
        if not fresh or playback.track != key:
            data = BeatData()
        mapped = self.follower.frame(gen, playback, data, state.last_audio_onset, now, target)
        prior = engine.cfg.prior_bpm
        status = "LOCAL"
        if fresh:
            reason = "buscando" if key != playback.track else "sin mapa"
            if data.beats:
                reason = "verificando fase"
            elif data.bpm and engine.clock.bpm:
                # El catálogo orienta el estimador solo si el audio corrobora
                # el tempo o una octava. La fase sigue siendo la de Hue.
                ratio = math.log2(data.bpm * playback.speed / engine.clock.bpm)
                if abs(ratio - round(ratio)) < 0.09 and abs(round(ratio)) <= 1:
                    prior = data.bpm * playback.speed
                    reason = f"BPM orientativo {prior:.1f}"
            status = (
                f"MAPA | {playback.track.title}"
                if mapped and not state.silent
                else f"LOCAL ({reason}) | {playback.track.title}"
            )
        engine.tempo.prior_bpm = prior
        self.status = status
        return mapped if not state.silent else None
