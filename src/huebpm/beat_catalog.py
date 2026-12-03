"""Resolución de una edición y caché de sus marcas de pulso, fuera del render."""

from __future__ import annotations

import hashlib
import json
import math
import os
import re
import statistics
import tempfile
import time
import unicodedata
from dataclasses import asdict, dataclass
from pathlib import Path
from uuid import UUID

import requests

from .media import Track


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
        return res.json()

    def resolve(self, track: Track) -> BeatData:
        key = hashlib.sha256(json.dumps(asdict(track), sort_keys=True).encode()).hexdigest()
        path = self.directory / (key + ".json")
        try:
            if time.time() - path.stat().st_mtime < 30 * 86400:
                data = json.loads(path.read_text(encoding="utf8"))
                beats = _beats(data["beats"], track.duration)
                if beats:
                    return BeatData(beats, recording=data["recording"])
        except (OSError, TypeError, ValueError, KeyError):
            pass
        data = self._lookup(track)
        if data.beats:
            try:
                self.directory.mkdir(parents=True, exist_ok=True)
                with tempfile.NamedTemporaryFile(
                    mode="w", dir=self.directory, encoding="utf8", delete=False
                ) as tmp:
                    json.dump(asdict(data), tmp)
                os.replace(tmp.name, path)
            except OSError:
                pass  # El mapa en memoria también sirve con una caché de solo lectura.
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

    def _lookup(self, track: Track) -> BeatData:
        artist = re.split(r"[,;]|\s+(?:feat\.?|ft\.?)\s+", track.artist, maxsplit=1, flags=re.I)[0]
        try:
            code = self._isrc(track, artist)
        except requests.RequestException:
            code = None
        if code:
            try:
                result = self._get(f"https://musicbrainz.org/ws/2/isrc/{code}", fmt="json")
            except requests.RequestException:
                # El ISRC ya está verificado: la consulta independiente de BPM aún puede servir.
                result = {}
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
        for _, _, _, recording, row in candidates[:3]:
            isrcs.update(row.get("isrcs", []))
            recording = str(UUID(recording))
            try:
                doc = self._get(f"https://acousticbrainz.org/api/v1/{recording}/low-level")
            except requests.RequestException:
                if not isrcs:
                    raise
                continue
            length = doc.get("metadata", {}).get("audio_properties", {}).get("length", 0)
            if abs(length - track.duration) <= 2.5:
                beats = _beats(doc.get("rhythm", {}).get("beats_position", []), track.duration)
                if beats:
                    return BeatData(beats, recording=recording)
        if len(isrcs) == 1:
            features = self._get("https://api.reccobeats.com/v1/audio-features", ids=isrcs.pop())
            tempos = [float(r["tempo"]) for r in features.get("content", []) if r.get("tempo")]
            if (
                tempos
                and all(math.isfinite(t) and 30 <= t <= 300 for t in tempos)
                and max(tempos) / min(tempos) < 1.03
            ):
                return BeatData(bpm=statistics.median(tempos))
        return BeatData()
