import hashlib
import json
import os
from dataclasses import asdict, replace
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


@pytest.mark.parametrize("delay", [-0.10, 0.10])
def test_desfase_constante_exige_dos_grupos_independientes(delay):
    service, eng = LiveBeatMaps(), engine()
    service.result = TRACK, GRID
    for i in range(1, 9):
        t = i * 0.5 + delay
        mapped = frame(service, eng, t, t, t)
        if i == 4:
            # Repetir la observación de los mismos ataques no confirma el desfase.
            assert frame(service, eng, t + 0.12, t + 0.12, t) is None
            assert "confirmando desfase" in service.status
        if i < 8:
            assert mapped is None
    assert mapped is not None
    assert mapped.phase(t + 0.05) == pytest.approx(0.10)
    assert "ms" in service.diagnostics
    assert "contratiempos" in service.diagnostics
    # Un salto borra también la confirmación anterior.
    assert frame(service, eng, t + 0.14, 9, t) is None


def test_contratiempo_desplazado_sigue_siendo_ambiguo():
    service, eng = LiveBeatMaps(), engine()
    service.result = TRACK, GRID
    for i in range(32):
        t = i * 0.25 + 0.10
        assert frame(service, eng, t, t, t) is None
    assert "ambigua" in service.status


def test_mapa_lento_permanece_activo_entre_ataques():
    service, eng = LiveBeatMaps(), engine()
    period = 60 / 38
    service.result = TRACK, BeatData(tuple(i * period for i in range(12)))
    for tick in range(440):
        t = tick / 50
        onset = int(t / period) * period
        mapped = frame(service, eng, t, t, onset)
        if t > 3 * period + 0.15:
            assert mapped is not None


def test_fase_verificada_tolera_una_seccion_con_golpes_omitidos():
    service, eng = LiveBeatMaps(), engine()
    service.result = TRACK, GRID
    last = 0
    for tick in range(311):
        t = tick / 50
        if tick % 25 == 0 and (t < 2 or tick % 50 == 0):
            last = t
        mapped = frame(service, eng, t, t, last)
    assert mapped is not None
    assert mapped.period == pytest.approx(0.5)


def test_estado_distingue_silencio_y_final_del_mapa():
    service, eng = LiveBeatMaps(), engine()
    service.result = TRACK, GRID
    for t in [18.0, 18.5, 19.0, 19.5]:
        frame(service, eng, t, t, t)
    assert "fin del mapa" in service.status
    assert service.select(eng, AudioState(silent=True), 19.52, 19.57) is None
    assert "silencio" in service.status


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


@pytest.mark.parametrize("data", [BeatData(bpm=93.5), GRID, replace(GRID, bpm=120)])
def test_edicion_reconocida_sobrevive_reinicio_sin_red(tmp_path, monkeypatch, data):
    first = BeatCatalog(tmp_path)
    monkeypatch.setattr(first, "_lookup", lambda track: data)
    assert first.resolve(TRACK) == data
    second = BeatCatalog(tmp_path)
    monkeypatch.setattr(second, "_lookup", lambda track: pytest.fail("volvió a consultar"))
    assert second.resolve(replace(TRACK, title="  PIEZA  ")) == data
    monkeypatch.setattr(second, "_lookup", lambda track: BeatData(bpm=82))
    assert second.resolve(replace(TRACK, album="En vivo")).bpm == 82
    assert second.resolve(replace(TRACK, duration=23)).bpm == 82
    assert second.resolve(TRACK) == data


def test_importa_mapa_anterior_aunque_pasaron_30_dias(tmp_path, monkeypatch):
    key = hashlib.sha256(json.dumps(asdict(TRACK), sort_keys=True).encode()).hexdigest()
    legacy = tmp_path / (key + ".json")
    legacy.write_text(json.dumps(asdict(GRID)), encoding="utf8")
    os.utime(legacy, (100000, 100000))
    monkeypatch.setattr(BeatCatalog, "_lookup", lambda *a: pytest.fail("necesitó red"))
    assert BeatCatalog(tmp_path).resolve(TRACK) == GRID
    legacy.unlink()
    assert BeatCatalog(tmp_path).resolve(TRACK) == GRID


def test_consulta_vacia_se_recuerda_y_se_vuelve_a_intentar(tmp_path, monkeypatch):
    calls = []
    def lookup(self, track):
        calls.append(track)
        return BeatData() if len(calls) == 1 else BeatData(bpm=118)

    monkeypatch.setattr(BeatCatalog, "_lookup", lookup)
    monkeypatch.setattr("huebpm.beat_catalog.time.time", lambda: 100000)
    assert BeatCatalog(tmp_path).resolve(TRACK) == BeatData()
    assert BeatCatalog(tmp_path).resolve(TRACK) == BeatData()
    monkeypatch.setattr("huebpm.beat_catalog.time.time", lambda: 100000 + 86401)
    assert BeatCatalog(tmp_path).resolve(TRACK).bpm == 118


def test_bpm_conocido_se_usa_desde_el_arranque_y_se_quita_al_cambiar():
    service, eng = LiveBeatMaps(), engine()
    eng.clock.bpm = None
    service.result = TRACK, BeatData(bpm=93)
    service.publish(Playback(TRACK, "player", 0, 0, speed=1.25))
    assert service.select(eng, AudioState(), 0, .05) is None
    assert eng.tempo.catalog_bpm == eng.tempo.prior_bpm == 116.25
    assert frame(service, eng, .2, 0, 0, replace(TRACK, title="Otra")) is None
    assert eng.tempo.catalog_bpm is None
    assert eng.tempo.prior_bpm == 120


@pytest.mark.parametrize("beats", [(), GRID.beats])
def test_conserva_bpm_de_la_grabacion_de_acousticbrainz(tmp_path, monkeypatch, beats):
    catalog = BeatCatalog(tmp_path)
    monkeypatch.setattr(catalog, "_isrc", lambda *args: None)
    recording = "398bf241-7d57-4993-860b-1f9ef496c97f"

    def get(url, **params):
        if "musicbrainz.org" in url:
            return {"recordings": [{"id": recording, "title": TRACK.title, "length": 20000,
                                    "artist-credit": [{"name": TRACK.artist}]}]}
        assert "acousticbrainz.org" in url
        return {"metadata": {"audio_properties": {"length": 20}},
                "rhythm": {"bpm": 120.0, "beats_position": beats}}

    monkeypatch.setattr(catalog, "_get", get)
    assert catalog.resolve(TRACK) == BeatData(beats, 120.0, recording)
    monkeypatch.setattr(BeatCatalog, "_lookup", lambda *a: pytest.fail("necesitó red"))
    assert BeatCatalog(tmp_path).resolve(TRACK) == BeatData(beats, 120.0, recording)


def test_un_fallo_parcial_no_se_registra_como_ausencia(tmp_path, monkeypatch):
    catalog = BeatCatalog(tmp_path)
    monkeypatch.setattr(catalog, "_isrc", lambda *a: "QMFME2364182")

    def offline(url, **params):
        if "musicbrainz.org" in url:
            raise requests.ConnectionError("temporal")
        return {"content": []}

    monkeypatch.setattr(catalog, "_get", offline)
    assert catalog.resolve(TRACK) == BeatData()
    monkeypatch.setattr(BeatCatalog, "_lookup", lambda *a: BeatData(bpm=88))
    assert BeatCatalog(tmp_path).resolve(TRACK).bpm == 88
