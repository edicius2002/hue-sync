"""Resolución de una edición y caché de sus marcas de pulso, fuera del render."""

from __future__ import annotations

import hashlib
import json
import logging
import math
import os
import re
import sqlite3
import statistics
import time
import unicodedata
from contextlib import closing
from dataclasses import asdict, dataclass
from pathlib import Path
from uuid import UUID

import requests

from .media import Track

log = logging.getLogger(__name__)


@dataclass(frozen=True)
class BeatData:
    beats: tuple[float, ...] = ()
    bpm: float | None = None
    recording: str = ""


def _name(text: str) -> str:
    letters = unicodedata.normalize("NFKD", text.casefold())
    return " ".join(
        re.findall(r"[^\W_]+", "".join(c for c in letters if not unicodedata.combining(c)))
    )


def _beats(values, duration: int) -> tuple[float, ...]:
    beats = tuple(float(t) for t in values)
    if (
        len(beats) < 5
        or not 0 <= beats[0] < beats[-1] <= duration + 2
        or not all(b - a >= 0.10 for a, b in zip(beats, beats[1:], strict=False))
    ):
        return ()
    return beats


def _bpm(value) -> float | None:
    try:
        tempo = float(value)
    except (ValueError, TypeError, OverflowError):
        return None
    return tempo if 30 <= tempo <= 300 else None


class BeatCatalog:
    def __init__(self, directory: Path | None = None):
        self.directory = (
            directory or Path(os.getenv("LOCALAPPDATA") or Path.home()) / "hue-sync" / "beats"
        )
        self.http = requests.Session()
        self.http.headers["User-Agent"] = "hue-sync/0.1 (https://github.com/edicius2002/hue-sync)"

    def _get(self, url, **params):
        res = self.http.get(url, params=params, timeout=(3, 5))
        if res.status_code == 404:
            return {}
        res.raise_for_status()
        data = res.json()
        if isinstance(data, dict) and data.get("error"):
            raise requests.RequestException("El proveedor devolvió un error de catálogo")
        return data

    def _legacy_map(self, track: Track) -> BeatData | None:
        key = hashlib.sha256(json.dumps(asdict(track), sort_keys=True).encode()).hexdigest()
        path = self.directory / (key + ".json")
        try:
            data = json.loads(path.read_text(encoding="utf8"))
            beats = _beats(data["beats"], track.duration)
            if beats:
                return BeatData(beats, _bpm(data.get("bpm")), data["recording"])
        except (OSError, TypeError, ValueError, KeyError):
            pass
        return None

    def _database(self):
        self.directory.mkdir(parents=True, exist_ok=True)
        db = sqlite3.connect(self.directory / "catalogo.sqlite3")
        try:
            db.execute("""CREATE TABLE IF NOT EXISTS canciones (
                artista TEXT NOT NULL, titulo TEXT NOT NULL, album TEXT NOT NULL, duracion INTEGER NOT NULL,
                bpm REAL, pulsos TEXT, grabacion TEXT NOT NULL, consultado REAL NOT NULL,
                PRIMARY KEY (artista, titulo, album, duracion))""")
        except sqlite3.Error:
            db.close()
            raise
        return db

    @staticmethod
    def _read(db, key) -> BeatData | None:
        row = db.execute("""SELECT bpm, pulsos, grabacion, consultado FROM canciones
                            WHERE artista=? AND titulo=? AND album=? AND duracion=?""", key).fetchone()
        if row is None:
            return None
        bpm, encoded, recording, checked = row
        if encoded is not None:
            try:
                beats = _beats(json.loads(encoded), key[-1])
            except (ValueError, TypeError, OverflowError):
                return None
            if not beats:
                return None
            return BeatData(beats, bpm=_bpm(bpm), recording=recording)
        if _bpm(bpm) is not None:
            return BeatData(bpm=float(bpm), recording=recording)
        if bpm is None and 0 <= time.time() - checked < 86400:
            return BeatData()  # Consulta completada sin metadatos.
        return None

    def resolve(self, track: Track) -> BeatData:
        # Conservar edición, signos y acentos. Solo varían mayúsculas y espacios.
        names = (track.artist, track.title, track.album)
        key = (*(" ".join(unicodedata.normalize("NFC", s).casefold().split()) for s in names),
               track.duration)
        try:
            with closing(self._database()) as db:
                saved = self._read(db, key)
                if saved is not None:
                    return saved
        except (sqlite3.Error, OSError):
            log.debug("Biblioteca de pulsos inaccesible", exc_info=True)

        data = self._legacy_map(track) or self._lookup(track)
        if data is None:  # Consulta parcial por una caída del proveedor.
            return BeatData()
        try:
            with closing(self._database()) as db, db:
                # La red queda fuera de la transacción. Una consulta concurrente
                # vacía no debe borrar una asociación que otra instancia ya guardó.
                db.execute("BEGIN IMMEDIATE")
                saved = self._read(db, key)
                if saved is not None and (saved.beats or (saved.bpm and not data.beats)):
                    return saved
                db.execute("""INSERT OR REPLACE INTO canciones
                    (artista, titulo, album, duracion, bpm, pulsos, grabacion, consultado)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
                    (*key, data.bpm, json.dumps(data.beats) if data.beats else None,
                     data.recording, time.time()))
        except (sqlite3.Error, OSError):
            log.warning("No se pudo guardar la edición en la biblioteca de pulsos", exc_info=True)
        return data

    def _isrc(self, track, artist):
        rows = self._get("https://api.deezer.com/search", q=f"{artist} {track.title}", limit=12)
        matches = [
            r
            for r in rows.get("data", [])
            if _name(r["artist"]["name"]) == _name(artist)
            and _name(r["title"]) == _name(track.title)
            and abs(r["duration"] - track.duration) <= 2.5
        ]
        if matches:
            row = min(
                matches,
                key=lambda r: (
                    _name(r["album"]["title"]) != _name(track.album),
                    abs(r["duration"] - track.duration),
                ),
            )
            code = self._get(f"https://api.deezer.com/track/{int(row['id'])}").get("isrc", "")
            if re.fullmatch("[A-Z0-9]{12}", code):
                return code
        return None

    def _lookup(self, track: Track) -> BeatData | None:
        artist = re.split(r"[,;]|\s+(?:feat\.?|ft\.?)\s+", track.artist, maxsplit=1, flags=re.I)[0]
        incomplete = False
        try:
            code = self._isrc(track, artist)
        except requests.RequestException:
            code = None
            incomplete = True
        if code:
            try:
                result = self._get(f"https://musicbrainz.org/ws/2/isrc/{code}", fmt="json")
            except requests.RequestException:
                # El ISRC ya está verificado: la consulta independiente de BPM aún puede servir.
                result = {}
                incomplete = True
        else:
            query = f'recording:"{_name(track.title)}" AND artist:"{_name(artist)}"'
            result = self._get(
                "https://musicbrainz.org/ws/2/recording/", query=query, fmt="json", limit=45
            )
        candidates = []
        for row in result.get("recordings", []):
            credits = row.get("artist-credit", [])
            names = {_name(c["name"]) for c in credits}
            names.add(_name("".join(c["name"] + c.get("joinphrase", "") for c in credits)))
            if (not code or credits) and _name(artist) not in names:
                continue
            if _name(row["title"]) != _name(track.title):
                continue
            error = abs((row.get("length") or 0) / 1000 - track.duration)
            if error <= 2.5:
                album = any(
                    _name(r["title"]) == _name(track.album) for r in row.get("releases", [])
                )
                candidates.append((not album, not bool(row.get("isrcs")), error, row["id"], row))
        candidates.sort(key=lambda c: c[:4])
        isrcs = {code} if code else set()
        tempos_by_recording = []
        for _, _, _, recording, row in candidates[:3]:
            isrcs.update(row.get("isrcs", []))
            recording = str(UUID(recording))
            try:
                doc = self._get(f"https://acousticbrainz.org/api/v1/{recording}/low-level")
            except requests.RequestException:
                if not isrcs:
                    raise
                incomplete = True
                continue
            length = doc.get("metadata", {}).get("audio_properties", {}).get("length", 0)
            if abs(length - track.duration) <= 2.5:
                rhythm = doc.get("rhythm", {})
                bpm = _bpm(rhythm.get("bpm"))
                beats = _beats(rhythm.get("beats_position", []), track.duration)
                if beats:
                    return BeatData(beats, bpm, recording)
                if bpm is not None:
                    tempos_by_recording.append(BeatData(bpm=bpm, recording=recording))
        if tempos_by_recording:
            tempos = [item.bpm for item in tempos_by_recording]
            if max(tempos) / min(tempos) < 1.03:
                return tempos_by_recording[0]  # Edición mejor clasificada.
        if len(isrcs) == 1:
            features = self._get("https://api.reccobeats.com/v1/audio-features", ids=isrcs.pop())
            tempos = [float(r["tempo"]) for r in features.get("content", []) if r.get("tempo")]
            if (
                tempos
                and all(math.isfinite(t) and 30 <= t <= 300 for t in tempos)
                and max(tempos) / min(tempos) < 1.03
            ):
                return BeatData(bpm=statistics.median(tempos))
        return None if incomplete else BeatData()
