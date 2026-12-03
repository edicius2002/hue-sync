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


@dataclass(frozen=True)
class PhaseMatch:
    hits: int = 0
    total: int = 0
    rivals: int = 0
    offset: float | None = None
    recent_hit: bool = False

    def matches(self, fraction: float = 0.60) -> bool:
        return (
            self.hits >= max(4, fraction * self.total)
            and self.hits > self.rivals + 1
            and self.recent_hit
        )


def _score(times, beats, center, tolerance):
    """Mide el encaje alrededor de un desfase, en segundos del reproductor."""
    lo = bisect_left(beats, times[0] - center - tolerance)
    hi = bisect_right(beats, times[-1] - center + tolerance)
    if lo == hi:
        return PhaseMatch()

    def residual(beat):
        target = beat + center
        i = bisect_left(times, target)
        return min(times[max(0, i - 1):i + 1], key=lambda t: abs(t - target)) - beat

    errors = [residual(t) for t in beats[lo:hi]]
    hits = [e for e in errors if abs(e - center) <= tolerance]
    rivals = sum(abs(residual((beats[i] + beats[i + 1]) / 2) - center) <= tolerance
                 for i in range(lo, hi - 1))
    return PhaseMatch(len(hits), len(errors), rivals, statistics.median(hits) if hits else None,
                      any(abs(e - center) <= tolerance for e in errors[-2:]))


class MapFollower:
    def __init__(self):
        self.generation = -1
        self.since = 0.0
        self.onsets: deque[float] = deque(maxlen=128)
        self.checked = -math.inf
        self.offset: float | None = None
        self.pending: tuple[float, float] | None = None  # desfase, último ataque del grupo
        self.match = PhaseMatch()
        self.reason = "esperando ataques"

    def frame(self, generation, playback, data, onset, now, target) -> MapBeat | None:
        stale = playback is None or now - playback.observed > 1.0
        if self.generation != generation or stale:
            self.generation = generation
            self.onsets.clear()
            self.since = now
            self.offset = None
            self.checked = -math.inf
            self.pending = None
            self.match = PhaseMatch()
            self.reason = "esperando ataques"
        if stale:
            return None
        if self.since <= onset <= now and (not self.onsets or onset > self.onsets[-1]):
            self.onsets.append(onset)
        beats = data.beats
        position = playback.at(target)
        period = 0.5
        if beats:
            i = max(1, min(len(beats) - 1, bisect_right(beats, position)))
            period = (beats[i] - beats[i - 1]) / playback.speed
        window = max(4.5, 4 * min(period, 1.6))
        while self.onsets and self.onsets[0] < now - window:
            self.onsets.popleft()
        if not beats:
            self.offset = None
            self.pending = None
            return None
        if self.pending and now - self.pending[1] > window:
            self.pending = None
        if now - self.checked >= 0.10:
            self.checked = now
            self.offset = self._alignment(playback, beats, period)
        # offset = posición del audio observado menos la marca del catálogo.
        position -= self.offset or 0.0
        i = bisect_right(beats, position)
        if i == 0 or i == len(beats):
            self.reason = "antes del mapa" if i == 0 else "fin del mapa"
            return None
        period = (beats[i] - beats[i - 1]) / playback.speed
        if not 0.18 <= period <= 1.6:
            self.reason = "periodo fuera de rango"
            return None
        if self.onsets and now - self.onsets[-1] > max(period + 0.10, min(1.25, 1.8 * period)):
            self.reason = "sin ataques recientes"
            return None
        if self.offset is None:
            return None
        return MapBeat(target - (position - beats[i - 1]) / playback.speed, period)

    def _alignment(self, playback, beats, period):
        if len(self.onsets) < 4:
            self.match = PhaseMatch()
            self.reason = f"esperando ataques {len(self.onsets)}/4"
            return None
        times = [playback.at(t) for t in self.onsets]
        speed = playback.speed
        bound = min(0.120, period / 4) * speed
        tolerance = min(0.070 * speed, bound)
        agreement = 0.025 * speed
        if self.offset is not None:
            # Una fase ya medida admite algún golpe omitido si sigue ganando
            # al contratiempo y el desfase permanece estable.
            center = self.offset if abs(self.offset) > tolerance else 0.0
            held = _score(times, beats, center, tolerance)
            if (held.matches(0.50) and abs(held.offset - self.offset) <= agreement
                    and abs(held.offset) <= bound):
                self.match = held
                return held.offset
        match = _score(times, beats, 0.0, tolerance)
        self.match = match
        if match.matches():
            self.pending = None
            return match.offset

        # La mediana de los ataques cercanos propone un desplazamiento. La
        # votación se repite con la tolerancia normal y con los contratiempos.
        coarse = _score(times, beats, 0.0, bound)
        if coarse.offset is not None and abs(coarse.offset) > tolerance:
            match = _score(times, beats, coarse.offset, tolerance)
            self.match = match
            if match.matches() and abs(match.offset) <= bound:
                if self.pending is None or abs(self.pending[0] - match.offset) > agreement:
                    self.pending = match.offset, self.onsets[-1]
                candidate, cutoff = self.pending
                fresh = times[bisect_right(self.onsets, cutoff):]
                if len(fresh) >= 4:
                    confirmation = _score(fresh, beats, candidate, tolerance)
                    if (confirmation.matches() and abs(confirmation.offset) <= bound
                            and abs(confirmation.offset - candidate) <= agreement):
                        self.pending = None
                        self.match = confirmation
                        return confirmation.offset
                self.reason = "confirmando desfase"
                return None
        self.pending = None
        ambiguous = match.hits >= 4 and match.hits <= match.rivals + 1
        self.reason = "fase ambigua" if ambiguous else "coincidencias insuficientes"
        return None


class LiveBeatMaps:
    """El render solo lee instantáneas. WinRT y HTTP tienen hilos independientes."""

    def __init__(self):
        self.transport: tuple[int, Playback | None] = (0, None)
        self.result: tuple[Track | None, BeatData] = (None, BeatData())
        self.status = "LOCAL"
        self.diagnostics = ""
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
        self.diagnostics = ""
        if fresh:
            reason = "buscando" if key != playback.track else "sin mapa"
            if data.beats:
                reason = "silencio" if state.silent else self.follower.reason
                match = self.follower.match
                self.diagnostics = f"pulsos {match.hits}/{match.total}, contratiempos {match.rivals}"
                if match.offset is not None:
                    ms = 1000 * match.offset / playback.speed
                    self.diagnostics += f", desfase {ms:+.0f} ms"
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
