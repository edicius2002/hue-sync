"""Senales de composicion publicadas por el motor.

Las pruebas usan audio y frames sinteticos porque cada magnitud tiene ground
truth exacto: asi se prueba la semantica DSP sin depender del bridge ni de una
tarjeta de sonido.
"""

from __future__ import annotations

import numpy as np
import pytest

from huebpm.analysis.odf import Frame, SpectralAnalyzer
from huebpm.analysis.onsets import Onset, OnsetRate
from huebpm.analysis.tempo import TempoEstimate
from huebpm.config import AnalysisConfig
from huebpm.engine import AnalysisEngine

SR = 48000


def test_pausa_entre_golpes_y_silencio_sostenido():
    engine = AnalysisEngine(SR, AnalysisConfig())
    engine.feed(np.ones(1024, np.float32), 0, 1024 / SR)
    engine.clock.update(TempoEstimate(120, 0.5, 0.0, 1.0), 0.0)
    zeros = np.zeros(256, np.float32)
    for i in range(1024, SR * 3, 256):
        t = (i + 256) / SR
        engine.feed(zeros, i, t)
        if 0.1 < t < 0.45:
            assert not engine.state.silent
        if t > 0.6:
            assert engine.state.silent
    assert not engine.clock.locked
    assert engine.clock.generation == 2


def test_tono_continuo_pierde_el_pulso_al_caducar_la_evidencia():
    engine = AnalysisEngine(SR, AnalysisConfig())
    engine.clock.update(TempoEstimate(120, 0.5, 0, 1), 0)
    cycle = np.sin(2 * np.pi * np.arange(64) / 64).astype('f')
    for i in range(0, 4 * SR, 256):
        engine.feed(np.tile(cycle, 4), i, (i + 256) / SR)
    assert not engine.state.silent
    assert not engine.clock.locked


def _tono(freq: float, duration: float = 1.0, amplitude: float = 0.5) -> np.ndarray:
    t = np.arange(int(SR * duration)) / SR
    return (amplitude * np.sin(2 * np.pi * freq * t)).astype(np.float32)


def _frames(audio: np.ndarray) -> list[Frame]:
    analyzer = SpectralAnalyzer(SR)
    frames = []
    for start in range(0, len(audio) - analyzer.hop, analyzer.hop):
        frames.extend(analyzer.process(audio[start : start + analyzer.hop], start))
    return frames


def test_la_fft_expone_subgrave_20_a_80_hz_sin_cambiar_las_tres_bandas():
    subgrave = _frames(_tono(50.0))
    bajo = _frames(_tono(160.0))

    assert hasattr(subgrave[-1], "sub_bass")
    assert subgrave[-1].bands.shape == (3,)
    nivel_subgrave = np.mean([frame.sub_bass for frame in subgrave[20:]])
    nivel_bajo = np.mean([frame.sub_bass for frame in bajo[20:]])
    assert nivel_subgrave > nivel_bajo * 4.0


def _engine_con_reloj() -> AnalysisEngine:
    engine = AnalysisEngine(SR, AnalysisConfig())
    engine.clock.update(
        TempoEstimate(bpm=120.0, period=0.5, last_beat_time=0.0, confidence=1.0),
        now=0.0,
    )
    return engine


def _frame(t: float, low: float) -> Frame:
    return Frame(0, t, 0.0, 0.0, np.array([low, 0.0, 0.0]))


def test_la_fuerza_cierra_el_beat_y_olvida_la_rejilla_anterior():
    engine = _engine_con_reloj()
    engine._accumulate_beat_energy([_frame(0.10, 0.8), _frame(0.35, 0.4)])
    engine._accumulate_beat_energy([_frame(0.51, 0.2)])
    primer_beat = engine._beat_strength
    assert primer_beat == pytest.approx(1.0)

    engine.clock.reset()
    engine._accumulate_beat_energy([_frame(1.10, 0.9)])
    assert engine._beat_strength == 0.0


@pytest.mark.parametrize("adelanto", [-0.035, 0.035])
def test_acento_antes_o_despues_del_pulso_pertenece_al_mismo_tiempo(adelanto):
    engine = _engine_con_reloj()
    for beat in range(1, 42):
        t = beat * 0.5
        engine._accumulate_beat_energy([
            _frame(t - 0.10, 0), _frame(t + adelanto, 5 if beat % 4 == 2 else 1),
            _frame(t + 0.10, 0),
        ])
    assert engine.bars.locked
    assert engine.bars.offset == 2


def test_un_contratiempo_mas_fuerte_no_desplaza_el_compas():
    engine = _engine_con_reloj()
    for beat in range(40):
        t = beat * 0.5
        engine._accumulate_beat_energy([
            _frame(t, 4 if beat % 4 == 0 else 1),
            _frame(t + 0.20, 12 if beat % 4 == 2 else 0),
        ])
    assert engine.bars.locked
    assert engine.bars.offset == 0


def test_el_bajo_sostenido_no_oculta_el_ataque_del_uno():
    engine = _engine_con_reloj()
    for beat in range(40):
        t = beat * 0.5
        engine._accumulate_beat_energy([
            _frame(t - 0.18, 20), _frame(t, 24 if beat % 4 == 3 else 21),
            _frame(t + 0.12, 20),
        ])
    assert engine.bars.locked
    assert engine.bars.offset == 3


def test_la_fuerza_conserva_el_contraste_de_los_beats_fuertes():
    """Ocho segundos debiles siguen comparandose contra el estribillo previo.

    El horizonte largo evita que tres beats bajos redefinan el pico y oculten
    un breakdown que dura varios compases.
    """
    engine = _engine_con_reloj()
    energias = [1.0] * 20 + [0.4] * 16
    engine._accumulate_beat_energy([_frame(0.10, energias[0])])
    for index, energia in enumerate(energias[1:], start=1):
        engine._accumulate_beat_energy([_frame(index * 0.5 + 0.01, energia)])
    engine._accumulate_beat_energy([_frame(len(energias) * 0.5 + 0.01, 0.0)])

    assert 0.3 < engine._beat_strength < 0.8


def test_la_fuerza_se_normaliza_con_el_percentil_90():
    engine = _engine_con_reloj()
    energias = (0.2, 0.4, 0.6, 0.8, 1.0, 0.6)
    engine._accumulate_beat_energy([_frame(0.10, energias[0])])
    for index, energia in enumerate(energias[1:], start=1):
        engine._accumulate_beat_energy([_frame(index * 0.5 + 0.01, energia)])
    engine._accumulate_beat_energy([_frame(len(energias) * 0.5 + 0.01, 0.0)])

    # p90(0.2, 0.4, 0.6, 0.8, 1.0, 0.6) = 0.9; p50 y p100 no dan 2/3.
    assert engine._beat_strength == pytest.approx(2.0 / 3.0)


def test_la_historia_guarda_el_tiempo_del_beat_que_cerro():
    engine = _engine_con_reloj()
    engine._accumulate_beat_energy([_frame(0.10, 0.8)])
    engine._accumulate_beat_energy([_frame(0.51, 0.2)])

    assert engine._beat_energy_history[0][0] == 0.0


def test_la_ventana_de_onsets_cubre_dos_segundos():
    rate = OnsetRate()
    for t in (0.1, 0.5, 1.9):
        rate.push(t)

    assert rate.advance(2.1) == pytest.approx(1.0)


def test_subgrave_bajo_tambien_llega_al_techo_adaptativo():
    def nivel(amplitud: float) -> float:
        engine = AnalysisEngine(SR, AnalysisConfig())
        audio = _tono(50.0, 1.2, amplitud)
        for start in range(0, len(audio) - 256, 256):
            engine.feed(audio[start : start + 256], start, wall_t=(start + 256) / SR)
        return engine.state.sub_bass

    assert nivel(0.0001) > 0.9
    assert nivel(0.5) > 0.9


def test_la_tasa_descarta_los_golpes_en_el_pulso():
    engine = _engine_con_reloj()

    class DetectorEnElPulso:
        def push(self, _flux: float, t: float) -> Onset:
            return Onset(t=t, strength=1.0)

    engine.onsets = DetectorEnElPulso()  # type: ignore[assignment]
    engine._detect_onsets([_frame(0.0, 0.0), _frame(0.5, 0.0), _frame(1.0, 0.0)], wall_t=1.02)

    # Los tres caen exactamente en beats: son pulso comun, no sincopa.
    assert engine._last_onset_time == -1e9
    assert engine._onset_rate == 0.0
    assert engine._onset_confirmed_at == 1.02
    assert engine._audio_onset_count == 3


def test_el_motor_publica_las_tres_senales_en_el_estado():
    engine = _engine_con_reloj()

    class DetectorSiempre:
        def push(self, _flux: float, t: float) -> Onset:
            return Onset(t=t, strength=1.0)

    engine.onsets = DetectorSiempre()  # type: ignore[assignment]
    audio = _tono(50.0, 1.2)
    for start in range(0, len(audio) - 256, 256):
        engine.feed(audio[start : start + 256], start, wall_t=(start + 256) / SR)

    state = engine.state
    assert state.sub_bass > 0.5
    assert state.beat_strength > 0.0
    assert state.onset_rate > 0.0
