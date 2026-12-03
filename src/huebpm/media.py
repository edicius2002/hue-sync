"""Identidad y posición publicadas por el reproductor de Windows (SMTC)."""

from __future__ import annotations

import asyncio
import logging
import math
import time
from dataclasses import dataclass
from datetime import UTC, datetime

log = logging.getLogger(__name__)


@dataclass(frozen=True)
class Track:
    artist: str
    title: str
    duration: int
    album: str = ""


@dataclass(frozen=True)
class Playback:
    track: Track
    app: str
    position: float
    observed: float
    speed: float = 1.0

    def at(self, wall: float) -> float:
        return self.position + (wall - self.observed) * self.speed


async def read_playback(manager) -> Playback | None:
    playing = [
        s for s in manager.get_sessions() if s.get_playback_info().playback_status.name == "PLAYING"
    ]
    if len(playing) != 1:
        return None
    session = playing[0]
    media = await session.try_get_media_properties_async()
    info = session.get_playback_info()
    if info.playback_status.name != "PLAYING":
        return None
    timeline = session.get_timeline_properties()
    duration = timeline.end_time.total_seconds()
    stamp = timeline.last_updated_time
    title, artist = media.title.strip(), media.artist.strip()
    if not title or not artist or not 1 < duration < 24 * 3600 or not stamp or stamp.year < 1971:
        return None
    if stamp.tzinfo is None:
        stamp = stamp.replace(tzinfo=UTC)
    age = (datetime.now(UTC) - stamp).total_seconds()
    speed = info.playback_rate if info.playback_rate is not None else 1.0
    pos = timeline.position.total_seconds() + max(age, 0.0) * speed
    if not (math.isfinite(pos) and 0 <= pos < duration and 0.25 <= speed <= 4 and age >= -0.5):
        return None
    return Playback(
        Track(artist, title, round(duration), media.album_title or ""),
        session.source_app_user_model_id,
        pos,
        time.perf_counter(),
        speed,
    )


def poll_playback(stop_event, publish):
    try:
        from winsdk.windows.media.control import (
            GlobalSystemMediaTransportControlsSessionManager,
        )
    except ImportError:
        log.warning("Sin lector multimedia de Windows. Se mantiene el audio local.")
        return

    async def poll():
        manager = None
        while not stop_event.is_set():
            try:
                if manager is None:
                    manager = (
                        await GlobalSystemMediaTransportControlsSessionManager.request_async()
                    )
                publish(await read_playback(manager))
            except Exception:
                # La sesión puede desaparecer mientras WinRT entrega los metadatos.
                publish(None)
                manager = None
                log.debug("Sesión multimedia no disponible", exc_info=True)
                await asyncio.sleep(0.75)
            await asyncio.sleep(0.20)

    asyncio.run(poll())
