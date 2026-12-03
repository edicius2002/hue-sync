from dataclasses import replace
from types import SimpleNamespace

import pytest
import requests

from huebpm.beat_catalog import BeatCatalog, BeatData
from huebpm.beat_maps import LiveBeatMaps
from huebpm.media import Playback, Track
from huebpm.state import AudioState

TRACK = Track("Artista", "Pieza", 20)
GRID = BeatData(tuple(i * 0.5 for i in range(40)))


def engine():
    return SimpleNamespace(
        cfg=SimpleNamespace(prior_bpm=120),
        tempo=SimpleNamespace(prior_bpm=120),
        clock=SimpleNamespace(bpm=120),
    )


def frame(service, eng, now, position, onset, track=TRACK):
    service.publish(Playback(track, "player", position, now))
    state = AudioState(silent=False, last_audio_onset=onset)
    return service.select(eng, state, now, now + 0.05)


def test_acepta_pcm_alineado_y_evalua_con_un_solo_anticipo():
    service, eng = LiveBeatMaps(), engine()
    service.result = TRACK, GRID
    for i in range(4):
        t = i * 0.5 + 0.025
        mapped = frame(service, eng, t, t, t)
    assert mapped is not None
    assert mapped.phase(t + 0.05) == pytest.approx(0.10)
    assert eng.tempo.prior_bpm == 120
    # Salto en la misma pista, respuesta de la anterior y pausa.
    assert frame(service, eng, t + 0.1, 12, t) is None
    assert frame(service, eng, t + 0.2, 0, t, replace(TRACK, title="Otra")) is None
    service.publish(None)
    assert service.select(eng, AudioState(), t + 0.3, t + 0.35) is None
    assert service.status == "LOCAL"


@pytest.mark.parametrize("offset,step", [(0.18, 0.5), (0, 0.25)])
def test_descarta_intro_desplazada_y_fase_ambigua(offset, step):
    service, eng = LiveBeatMaps(), engine()
    service.result = TRACK, GRID
    outputs = []
    for i in range(25):
        t = i * step + offset
        outputs.append(frame(service, eng, t, t, t))
    assert not any(outputs)


def test_sin_mapa_y_sesion_caducada_restauran_el_detector():
    service, eng = LiveBeatMaps(), engine()
    assert frame(service, eng, 0, 0, 0) is None
    assert eng.tempo.prior_bpm == 120
    service.result = TRACK, BeatData(bpm=124)
    assert frame(service, eng, 0.2, 0.2, 0.2) is None
    assert eng.tempo.prior_bpm == 124
    assert service.select(eng, AudioState(), 2, 2.05) is None
    assert eng.tempo.prior_bpm == 120


def test_catalogo_usa_identidad_duracion_marcas_ordenadas_y_cache(tmp_path, monkeypatch):
    catalog = BeatCatalog(tmp_path)
    mid = "398bf241-7d57-4993-860b-1f9ef496c97f"
    monkeypatch.setattr(catalog, "_isrc", lambda *a: "USUM71703085")

    def get(url, **params):
        if "musicbrainz.org" in url:
            return {
                "recordings": [
                    {
                        "title": "Pieza",
                        "length": 20000,
                        "artist-credit": [{"name": "Artista"}],
                        "id": mid,
                    }
                ]
            }
        assert "acousticbrainz.org" in url
        return {
            "metadata": {"audio_properties": {"length": 20}},
            "rhythm": {"beats_position": GRID.beats},
        }

    monkeypatch.setattr(catalog, "_get", get)
    assert catalog.resolve(TRACK).beats == GRID.beats
    monkeypatch.setattr(catalog, "_get", lambda *a, **kw: pytest.fail("caché accedió a la red"))
    assert catalog.resolve(TRACK).recording == mid


@pytest.mark.parametrize("tempos,expected", [([139.05], 139.05), ([101.1, 69.5], None)])
def test_isrc_identificado_y_musicbrainz_caido(tmp_path, monkeypatch, tempos, expected):
    catalog = BeatCatalog(tmp_path)
    monkeypatch.setattr(catalog, "_isrc", lambda *args: "QMFME2364182")

    def get(url, **params):
        if "musicbrainz.org" in url:
            raise requests.ConnectionError("simulado")
        assert params == {"ids": "QMFME2364182"}
        return {"content": [{"tempo": t} for t in tempos]}

    monkeypatch.setattr(catalog, "_get", get)
    assert catalog.resolve(TRACK) == BeatData(bpm=expected)
