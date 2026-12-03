"""Pruebas del arranque de sync sin audio, bridge ni red."""

from __future__ import annotations

from dataclasses import replace
from types import SimpleNamespace

import numpy as np
import pytest

from huebpm.beat_maps import MapBeat
from huebpm.cli import sync
from huebpm.config import Config
from huebpm.state import AudioState


def ejecutar_frames(monkeypatch, estados, instantes, *, mode=None, cfg=None, envios_ok=None,
                    duration=0.1, beat_maps=False):
    """Corre frames reales de sync con dobles que solo reemplazan I/O."""
    enviados: list[dict[int, tuple[float, float, float]]] = []

    class Capture:
        def __init__(self, **kwargs) -> None:  # noqa: ANN003
            pass

        def start(self) -> None:
            pass

        def stop(self) -> None:
            pass

    class Analyzer:
        def __init__(self, *args) -> None:  # noqa: ANN002
            pass

        def start(self) -> None:
            pass

        def stop(self) -> None:
            pass

    class Engine:
        def __init__(self) -> None:
            self.clock = SimpleNamespace(locked=False, beat_index=lambda now: None)
            self.bars = SimpleNamespace(locked=False)
            self._estados = iter(estados)

        @property
        def state(self):
            return next(self._estados)

    class Limiter:
        def __init__(self, fps: float) -> None:
            self.jitter = SimpleNamespace(mean_ms=0.0, max_ms=0.0)
            self._instantes = iter(instantes)

        def tick(self) -> float:
            return next(self._instantes)

    class Timer:
        def __init__(self, resolution: int) -> None:
            pass

        def __enter__(self):
            return self

        def __exit__(self, *args) -> None:  # noqa: ANN002
            return None

    class Session:
        def __init__(self, *args) -> None:  # noqa: ANN002
            self.channel_count = 2

        def start(self) -> None:
            pass

        def send(self, channels) -> bool:  # noqa: ANN001
            enviados.append(channels)
            return next(envios_ok) if envios_ok is not None else True

        def keepalive(self) -> None:
            pass

        def stop(self) -> None:
            pass

    monkeypatch.setattr(
        sync,
        "resolve_device",
        lambda *args: SimpleNamespace(index=0, name="falso", samplerate=48000.0),
    )
    monkeypatch.setattr(sync, "LoopbackCapture", Capture)
    monkeypatch.setattr(sync, "AnalysisEngine", lambda *args: Engine())
    monkeypatch.setattr(sync, "LiveAnalyzer", Analyzer)
    monkeypatch.setattr(sync, "RateLimiter", Limiter)
    monkeypatch.setattr(sync, "TimerResolution", Timer)
    monkeypatch.setattr(sync, "EntertainmentSession", Session)
    monkeypatch.setattr(
        sync,
        "load_hue_credentials",
        lambda: SimpleNamespace(
            bridge_ip="127.0.0.1", username="usuario", clientkey="clave", entertainment_area_id="area"
        ),
    )
    monkeypatch.setattr(sync, "_status", lambda *args: None)
    monkeypatch.setattr(sync.time, "perf_counter", lambda: instantes[0])

    cfg = cfg or Config()
    cfg.effects.ceiling_channel = 1
    assert sync.run_sync(cfg, duration=duration, mode=mode, beat_maps=beat_maps) == 0
    return enviados


def test_composicion_invalida_avisa_antes_del_loop(monkeypatch, capsys):
    """Un dry-run de un canal no puede ocultar el fallback de toda el area."""
    reloj = [0.0]

    class Capture:
        def __init__(self, **kwargs) -> None:  # noqa: ANN003
            pass

        def start(self) -> None:
            pass

        def stop(self) -> None:
            pass

    class Analyzer:
        def __init__(self, *args) -> None:  # noqa: ANN002
            pass

        def start(self) -> None:
            pass

        def stop(self) -> None:
            pass

    class Limiter:
        def __init__(self, fps: float) -> None:
            self.jitter = SimpleNamespace(mean_ms=0.0, max_ms=0.0)

        def tick(self) -> float:
            return 1.0

    class Timer:
        def __init__(self, resolution: int) -> None:
            pass

        def __enter__(self) -> Timer:
            return self

        def __exit__(self, *args) -> None:  # noqa: ANN002
            return None

    monkeypatch.setattr(
        sync,
        "resolve_device",
        lambda *args: SimpleNamespace(index=0, name="falso", samplerate=48000.0),
    )
    monkeypatch.setattr(sync, "LoopbackCapture", Capture)
    monkeypatch.setattr(sync, "AnalysisEngine", lambda *args: object())
    monkeypatch.setattr(sync, "LiveAnalyzer", Analyzer)
    monkeypatch.setattr(sync, "RateLimiter", Limiter)
    monkeypatch.setattr(sync, "TimerResolution", Timer)
    monkeypatch.setattr(sync.time, "perf_counter", lambda: reloj[0])

    cfg = Config()
    assert sync.run_sync(cfg, duration=0.1, dry_run=True) == 0
    salida = capsys.readouterr().out
    assert "AVISO: composicion invalida" in salida
    assert "esperaba 1" in salida
    assert "channel_modes=('combo', 'harmony')" in salida


def test_el_guard_cenital_conserva_idle_al_volver_el_audio(monkeypatch):
    """El primer frame tras silencio parte del idle fisico, no de la nada.

    Conservar el ultimo RGB, ya transformado por la salida, deja el primer
    salto en 0.03. Limpiar la memoria deja sin cota el retorno del audio.
    """
    estados = (
        AudioState(silent=True, bands=np.array((0.9, 0.3, 0.1))),
        AudioState(silent=False, bands=np.array((0.9, 0.3, 0.1)), tonality=0.5),
    )
    enviados = ejecutar_frames(monkeypatch, estados, (100.0, 100.02, 101.0))

    assert len(enviados) == 2
    brillo_idle = max(enviados[0][1])
    brillo_retorno = max(enviados[1][1])
    assert brillo_retorno - brillo_idle <= 0.03 + 1e-12


def test_composicion_invalida_con_controles_validos_alcanza_el_loop(monkeypatch):
    """El aviso de una lista corta no puede indexar el canal cenital ausente."""
    cfg = Config()
    cfg.effects.channel_modes = ("combo",)
    estados = (AudioState(silent=False, bands=np.array((0.9, 0.3, 0.1))),)

    enviados = ejecutar_frames(monkeypatch, estados, (100.0, 101.0), cfg=cfg)

    assert len(enviados) == 1
    assert set(enviados[0]) == {0, 1}


def test_idle_conserva_su_brillo_configurado_antes_del_recorte(monkeypatch):
    """Rango y normalizacion solo dan forma a musica; idle sigue siendo tenue."""
    estados = (AudioState(silent=True, bands=np.array((0.9, 0.3, 0.1))),)

    enviados = ejecutar_frames(monkeypatch, estados, (100.0, 101.0))

    assert max(enviados[0][0]) == 0.07
    assert max(enviados[0][1]) == 0.07


def test_mode_explicitamente_sobre_escribe_la_composicion_en_el_loop(monkeypatch):
    """`--mode spectrum` conserva el look aunque cada canal tenga su salida."""
    estados = (AudioState(silent=False, bands=np.array((0.9, 0.3, 0.1))),)
    enviados = ejecutar_frames(monkeypatch, estados, (100.0, 101.0), mode="spectrum")

    assert len(enviados) == 1
    assert max(enviados[0][0]) > 0.7
    assert max(enviados[0][1]) > 0.9


@pytest.mark.parametrize("primer_envio_ok", [True, False])
def test_combo_asocia_el_ataque_solo_a_un_pulso_emitido(monkeypatch, primer_envio_ok):
    cfg = Config()
    cfg.render.latency_compensation_ms = 90
    cfg.effects.combo_full_peak = True
    cfg.effects.ceiling_clamp = False
    context = sync._context

    def mapped(*args, **kwargs):
        return replace(context(*args, **kwargs), clock=MapBeat(100, 0.5))

    monkeypatch.setattr(sync, "_context", mapped)
    initial = AudioState(silent=False, bands=np.array((0.7, 0.7, 0.7)))
    hit = replace(initial, last_audio_onset=100, onset_confirmed_at=100.01,
                  last_onset_time=100, last_onset_strength=1, audio_onset_count=1)
    offbeat = replace(hit, last_audio_onset=100.25, onset_confirmed_at=100.26,
                      last_onset_time=100.25, audio_onset_count=2)
    frames = ejecutar_frames(
        monkeypatch, [initial, initial, hit, offbeat], (99.92, 99.99, 100.01, 100.26, 101),
        mode="combo", cfg=cfg, envios_ok=iter([primer_envio_ok, True, True, True]), duration=0.5,
    )
    peaks = [max(frame[0]) for frame in frames]
    assert peaks[0] == 1
    assert peaks[1] < 1
    assert (peaks[2] < 1) == primer_envio_ok
    assert peaks[3] == 1


def test_un_maximo_por_clic_a_100_bpm_con_anticipo(monkeypatch):
    cfg = Config()
    cfg.render.latency_compensation_ms = 90
    cfg.effects.combo_full_peak = True
    cfg.effects.ceiling_clamp = False
    context = sync._context
    monkeypatch.setattr(sync, "_context", lambda *a, **kw: replace(
        context(*a, **kw), clock=MapBeat(100, 0.6)))
    state = AudioState(silent=False, bands=np.array((0.7, 0.7, 0.7)))
    states, times = [], []
    for tick in range(24 * 30):
        # 50 Hz, golpe a 100.0 y confirmación en el fotograma siguiente.
        now = 99.9 + tick / 50
        if tick % 30 == 6:
            state = replace(state, last_audio_onset=now - 0.02, onset_confirmed_at=now,
                            audio_onset_count=state.audio_onset_count + 1)
        states.append(state)
        times.append(now)
    frames = ejecutar_frames(monkeypatch, states, [*times, times[-1] + 1],
                             mode="combo", cfg=cfg, duration=24 * 0.6)
    maximum = [max(frame[0]) == 1 for frame in frames]
    for tick in range(0, len(maximum), 30):
        pulse = maximum[tick:tick + 30]
        assert sum(on and not prev for on, prev in zip(pulse, [False, *pulse], strict=False)) == 1
        assert not pulse[6]


def test_compensacion_negativa_retrasa_el_ataque_y_su_color(monkeypatch):
    cfg = Config()
    cfg.render.latency_compensation_ms = -290
    cfg.effects.combo_full_peak = True
    cfg.effects.ceiling_clamp = False
    # Dos ataques de colores distintos ya han pasado al llegar su turno de envío.
    idle = AudioState(silent=True)
    bass = AudioState(silent=False, bands=np.array([1, 0, 0]), last_audio_onset=100.02,
                      onset_confirmed_at=100.02, audio_onset_count=1)
    treble = replace(bass, bands=np.array([0, 0, 1]), last_audio_onset=100.12,
                     onset_confirmed_at=100.12, audio_onset_count=2)
    times = [100 + tick / 50 for tick in range(29)]
    states = [idle if i == 0 or i >= 10 else bass if i < 6 else treble for i in range(29)]
    frames = ejecutar_frames(monkeypatch, states, [*times, 101], mode="combo", cfg=cfg, duration=.6)
    assert all(max(frame[0]) < 0.1 for frame in frames[:16])
    assert max(frames[16][0]) == max(frames[21][0]) == 1
    assert frames[16][0] != frames[21][0]
    assert max(frames[-1][0]) < 0.1


def test_salto_descarta_fotogramas_retenidos(monkeypatch):
    class Maps:
        status, diagnostics = "MAPA", ""

        def __init__(self):
            self.follower = SimpleNamespace(generation=1)

        def start(self):
            pass

        def stop(self):
            pass

        def select(self, engine, state, now, target):
            self.follower.generation = 1 if now < 100.1 else 2
            return MapBeat(100 if now < 100.1 else 100.32, 0.5)

    monkeypatch.setattr(sync, "LiveBeatMaps", Maps)
    cfg = Config()
    cfg.render.latency_compensation_ms = -290
    cfg.effects.combo_full_peak = True
    cfg.effects.ceiling_clamp = False
    state = AudioState(silent=False, bands=np.array([.7, .7, .7]))
    times = [100 + tick / 50 for tick in range(40)]
    frames = ejecutar_frames(monkeypatch, [state] * 40, [*times, 101], cfg=cfg,
                             mode="combo", duration=.8, beat_maps=True)
    assert all(max(frame[0]) < .1 for frame in frames[:19])
    assert max(frames[31][0]) == 1
