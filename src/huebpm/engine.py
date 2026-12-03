"""Orquestador del analisis: audio crudo -> AudioState publicado.

Dos piezas:

* `AnalysisEngine` es sincrono y puro. Se le pasan muestras y produce estado.
  Sirve igual para audio en vivo que para senal sintetica, que es lo que
  permite validar el algoritmo sin tocar el hardware.
* `LiveAnalyzer` es el hilo que lee del ring buffer y lo alimenta.
"""

from __future__ import annotations

import threading
import time
from collections import deque

import numpy as np

from .analysis.bands import BandLevels
from .analysis.beatclock import BeatClock
from .analysis.chroma import ChromaAnalyzer
from .analysis.downbeat import BarTracker
from .analysis.odf import SpectralAnalyzer
from .analysis.onsets import OnsetDetector, OnsetRate
from .analysis.palette import SpectrumStep
from .analysis.sustain import SustainDetector
from .analysis.tempo import TempoTracker
from .config import AnalysisConfig
from .state import AudioState, StatePublisher

BEAT_STRENGTH_HISTORY_SECONDS = 20.0
BEAT_STRENGTH_PERCENTILE = 90.0


class ClockMapper:
    """Convierte tiempo-de-stream a tiempo de pared (perf_counter).

    Sigue el *minimo* offset observado con una deriva lenta hacia arriba, en
    vez de promediar. Promediar metería el jitter del scheduler del hilo de
    analisis directamente en el timing del beat; el seguimiento por minimo se
    queda con el mejor caso, que es el que refleja la latencia real.
    """

    def __init__(self, creep_per_second: float = 0.002) -> None:
        self.creep = creep_per_second
        self._offset: float | None = None
        self._last_wall = 0.0

    def observe(self, stream_t: float, wall_t: float) -> None:
        measured = wall_t - stream_t
        if self._offset is None:
            self._offset = measured
        else:
            allowed = self._offset + self.creep * max(0.0, wall_t - self._last_wall)
            self._offset = min(measured, allowed)
        self._last_wall = wall_t

    def to_wall(self, stream_t: float) -> float:
        return stream_t + (self._offset or 0.0)

    @property
    def offset(self) -> float:
        return self._offset or 0.0


class AnalysisEngine:
    def __init__(self, samplerate: int, cfg: AnalysisConfig) -> None:
        self.samplerate = samplerate
        self.cfg = cfg

        self.spectral = SpectralAnalyzer(
            samplerate,
            fft_size=cfg.fft_size,
            hop=cfg.hop,
            bands=cfg.band_edges,
            low_cutoff_hz=cfg.low_cutoff_hz,
        )
        self.tempo = TempoTracker(
            frame_rate=self.spectral.frame_rate,
            min_bpm=cfg.min_bpm,
            max_bpm=cfg.max_bpm,
            history_seconds=cfg.history_seconds,
            prior_bpm=cfg.prior_bpm,
            prior_width=cfg.prior_width,
            harmonics=cfg.harmonics,
            smoothing_seconds=cfg.smoothing_seconds,
            min_history_seconds=cfg.min_history_seconds,
            salience_scale=cfg.salience_scale,
        )
        self.clock = BeatClock(
            phase_gain=cfg.phase_gain,
            period_gain=cfg.period_gain,
            min_confidence=cfg.min_confidence,
            full_confidence=cfg.full_confidence,
        )
        self.bands = BandLevels(
            n_bands=len(cfg.band_edges),
            peak_decay=cfg.band_peak_decay,
            attack=cfg.band_attack,
            release=cfg.band_release,
        )
        self.sub_bass = BandLevels(
            n_bands=1,
            peak_decay=cfg.band_peak_decay,
            attack=cfg.band_attack,
            release=cfg.band_release,
        )
        self.spectrum_step = SpectrumStep(
            edges=cfg.spectrum_step_edges,
            tau=cfg.spectrum_step_tau,
            margin=cfg.spectrum_step_margin,
            dwell=cfg.spectrum_step_dwell,
        )
        self.bars = BarTracker(
            beats_per_bar=cfg.beats_per_bar,
            beats_per_phrase=cfg.beats_per_phrase,
            decay=cfg.downbeat_decay,
            min_confidence=cfg.downbeat_min_confidence,
            unlock_confidence=cfg.downbeat_unlock_confidence,
            offset_hold=cfg.downbeat_offset_hold,
        )
        self.onsets = OnsetDetector(
            frame_rate=self.spectral.frame_rate,
            window=cfg.onset_window,
            delta=cfg.onset_delta,
            lookahead=cfg.onset_lookahead,
            min_separation=cfg.onset_min_separation,
        )
        self.onset_rates = OnsetRate()
        self.sustain = SustainDetector(
            self.spectral.frame_rate,
            window=cfg.sustain_window,
            transition=cfg.sustain_transition,
            energy_full=cfg.sustain_energy_full,
            energy_zero=cfg.sustain_energy_zero,
        )
        self.chroma = ChromaAnalyzer(
            samplerate,
            fft_size=cfg.chroma_fft_size,
            hop=cfg.chroma_hop,
            fmin=cfg.chroma_fmin,
            fmax=cfg.chroma_fmax,
            smoothing=cfg.chroma_smoothing,
            tonality_smoothing=cfg.chroma_tonality_smoothing,
            peaks_only=cfg.chroma_peaks_only,
            hue_glide=cfg.chroma_hue_glide,
        )
        self.mapper = ClockMapper()
        self.publisher = StatePublisher()

        self._last_estimate_t = 0.0
        self._frames_analyzed = 0
        self._last_onset_time = -1e9
        self._last_audio_onset = -1e9
        self._onset_confirmed_at = -1e9
        self._audio_onset_count = 0
        self._last_onset_strength = 0.0
        self._onset_rate = 0.0
        self._beat_strength = 0.0
        self._current_beat: int | None = None
        self._beat_energy = 0.0
        self._bar_beat: int | None = None
        self._bar_energy = 0.0
        self._bar_floor: float | None = None
        self._beat_energy_history: deque[tuple[float, float]] = deque()
        self._clock_generation = self.clock.generation
        self._silence_since: float | None = None

    def feed(self, samples: np.ndarray, start_sample: int, wall_t: float | None = None) -> None:
        if wall_t is None:
            wall_t = time.perf_counter()
        if len(samples) == 0:
            return

        rms = float(np.sqrt(np.mean(np.square(samples, dtype=np.float64))))
        silent = rms < self.cfg.silence_rms

        frames = self.spectral.process(samples, start_sample)
        if not frames:
            return

        self.mapper.observe(frames[-1].t, wall_t)
        dt = len(frames) / self.spectral.frame_rate

        # El tempo se sigue sobre todo con graves; el espectro completo entra
        # con poco peso, solo para no perder el pulso en pasajes sin bombo.
        w_low, w_full = self.cfg.tempo_low_weight, self.cfg.tempo_full_weight
        sustain = 0.0
        for f in frames:
            self.tempo.push(w_low * f.flux_low + w_full * f.flux, f.t)
            sustain = self.sustain.push(f)
        self._frames_analyzed += len(frames)

        self._detect_onsets(frames, wall_t)
        self.chroma.process(samples)
        band_levels = self.bands.update(frames[-1].bands, dt)
        sub_bass = float(self.sub_bass.update(np.array([frames[-1].sub_bass]), dt)[0])
        spectrum_step = self.spectrum_step.update(band_levels, dt)
        self._accumulate_beat_energy(frames)

        stream_now = frames[-1].t
        if silent:
            if self._silence_since is None:
                self._silence_since = stream_now
            elif self.clock.locked and stream_now - self._silence_since > self.cfg.silence_timeout:
                self.clock.reset()
        else:
            self._silence_since = None

        wall_now = self.mapper.to_wall(stream_now)
        if self.clock.locked and self.clock.is_stale(wall_now):
            self.clock.reset()

        if (
            not silent
            and stream_now - self._last_estimate_t >= self.cfg.estimate_interval
        ):
            self._last_estimate_t = stream_now
            est = self.tempo.estimate()
            if est is not None:
                # El BeatClock vive en tiempo de pared, que es donde tiene que
                # vivir el render y el envio DTLS.
                self.clock.update(
                    type(est)(
                        bpm=est.bpm,
                        period=est.period,
                        last_beat_time=self.mapper.to_wall(est.last_beat_time),
                        confidence=est.confidence,
                    ),
                    wall_now,
                )

        # Una caja seca deja bloques mudos justo donde el render debe
        # anticipar el golpe siguiente. Mantener el patrón hasta un período.
        hold = min(self.clock.period or 0.0, self.cfg.silence_timeout)
        render_silent = (
            self._silence_since is not None and stream_now - self._silence_since >= hold
        )
        self.publisher.publish(
            AudioState(
                t=stream_now,
                bpm=self.clock.bpm,
                confidence=self.clock.confidence,
                locked=self.clock.locked,
                flux=frames[-1].flux,
                bands=band_levels,
                chroma_hue=self.chroma.hue,
                tonality=self.chroma.tonality,
                sustain=sustain,
                last_onset_time=self._last_onset_time,
                last_audio_onset=self._last_audio_onset,
                onset_confirmed_at=self._onset_confirmed_at,
                audio_onset_count=self._audio_onset_count,
                last_onset_strength=self._last_onset_strength,
                sub_bass=sub_bass,
                beat_strength=self._beat_strength,
                onset_rate=self._onset_rate,
                spectrum_step=spectrum_step,
                rms=rms,
                silent=render_silent,
                frames_analyzed=self._frames_analyzed,
            )
        )

    def _detect_onsets(self, frames, wall_t: float) -> None:  # noqa: ANN001
        """Guarda y cuenta los golpes fuera de pulso.

        Los que caen en el beat ya los cubre la envolvente del reloj;
        acentuarlos otra vez solo duplica el mismo destello. Lo que aporta esto
        son los redobles, stabs y palmas a contratiempo, que hasta ahora se
        descartaban porque el analisis solo buscaba periodicidad. La tasa se
        actualiza DESPUES del filtro: los golpes en pulso son una componente
        comun a cualquier tema ritmico; quitarlos mide sincopa y conserva una
        unica definicion de onset para el estado y los efectos.
        """
        margen = self.cfg.onset_offbeat_margin
        for f in frames:
            onset = self.onsets.push(f.flux, f.t)
            if onset is None:
                continue
            wall = self.mapper.to_wall(onset.t)
            self._last_audio_onset = wall
            self._onset_confirmed_at = wall_t
            self._audio_onset_count += 1
            if self.clock.locked:
                fase = self.clock.phase(wall)
                distancia = min(fase, 1.0 - fase)
                if distancia < margen:
                    continue
            self._last_onset_time = wall
            self._last_onset_strength = onset.strength
            self._onset_rate = self.onset_rates.push(onset.t)
        self._onset_rate = self.onset_rates.advance(frames[-1].t)

    def _observe_bar(self, index: int, delta: float, low: float, margin: float) -> None:
        """Mide el ataque de graves sobre el nivel anterior al pulso más próximo."""
        if index != self._bar_beat:
            if self._bar_beat is not None:
                self.bars.push_beat(self._bar_beat, self._bar_energy)
            self._bar_beat = index
            self._bar_energy = 0.0
            self._bar_floor = None
        if delta < -margin:
            self._bar_floor = low if self._bar_floor is None else min(self._bar_floor, low)
        elif delta <= margin:
            self._bar_energy = max(self._bar_energy, low - (self._bar_floor or 0.0))

    def _accumulate_beat_energy(self, frames) -> None:  # noqa: ANN001
        """Mide la fuerza del golpe de graves de cada beat para el BarTracker.

        Dos decisiones que no son obvias:

        **Energia cruda, no flujo espectral.** La ODF esta log-comprimida a
        proposito (`log1p(1000*|X|)`), que es lo que la hace invariante al
        volumen y permite seguir el tempo con la musica bajita. Esa misma
        compresion aplasta la diferencia entre un bombo normal y uno acentuado
        justo cuando se quiere medirla. Para el compas hace falta la magnitud
        real de la banda de graves.

        **Pico, no suma.** El acento del downbeat es un transitorio. Sumar
        sobre todo el beat lo diluye entre el bajo sostenido, que reparte por
        igual en los cuatro tiempos y no distingue nada.

        **Percentil 90 en 20 s, no pico reciente.** A 90 BPM son 30 beats y a
        155 BPM son casi 52: historia suficiente para que un breakdown de
        varios compases se compare contra el estribillo, sin mezclar secciones
        de una cancion entera. El percentil, en vez del maximo, evita que un
        unico golpe atipico aplaste todos los demas.

        Es una senal de cola baja, no de mediana: en techno programado casi
        todos los golpes son de los mas fuertes y una mediana alta es verdad
        del material (kobosil: p50 crudo 0.972, fuerza p50 0.975). Lo que
        distingue los arreglos es la cola: summer da p10/p25/p50 de
        0.401/0.508/0.764 por beat, mientras kobosil da 0.923/0.953/0.974.

        El limite inferior si esta medido. En malugi, p25 vale 0.889 con 2.5 s,
        0.852 con 5 s, 0.421 con 10 s y 0.195 con 20 s; en summer la fraccion
        0.3..0.8 sube de 25.5% a 27.7%, 40.4% y 51.1%. Veinte segundos y el
        tema entero coinciden a tres decimales en extractos de 25 s, pero esos
        extractos no distinguen 20 s de 30 o 60: solo justifican >= 10 s.
        """
        if self.clock.generation != self._clock_generation:
            # El reloj se reengancho o salto de octava: los indices de beat ya
            # no significan lo mismo y el histograma acumulado es basura.
            self.bars.reset()
            self._clock_generation = self.clock.generation
            self._current_beat = None
            self._beat_energy = 0.0
            self._bar_beat = None
            self._beat_strength = 0.0
            self._beat_energy_history.clear()

        period = self.clock.period
        if period is None:
            return

        margin = self.cfg.onset_offbeat_margin * period
        for f in frames:
            wall = self.mapper.to_wall(f.t)
            low = float(f.bands[0])
            index = self.clock.beat_index(wall)
            if index is None:
                continue
            delta = wall - self.clock.beat_time(index)
            if delta >= period / 2:
                self._observe_bar(index + 1, delta - period, low, margin)
            else:
                self._observe_bar(index, delta, low, margin)
            if self._current_beat is None:
                self._current_beat = index
            elif index != self._current_beat:
                beat_t = self.clock.beat_time(self._current_beat)
                if beat_t is None:
                    beat_t = self.mapper.to_wall(f.t)
                self._beat_energy_history.append((beat_t, self._beat_energy))
                oldest = beat_t - BEAT_STRENGTH_HISTORY_SECONDS
                while self._beat_energy_history and self._beat_energy_history[0][0] < oldest:
                    self._beat_energy_history.popleft()
                reference = np.percentile(
                    [energy for _, energy in self._beat_energy_history], BEAT_STRENGTH_PERCENTILE
                )
                self._beat_strength = float(np.clip(self._beat_energy / max(reference, 1e-9), 0.0, 1.0))
                self._current_beat = index
                self._beat_energy = 0.0
            self._beat_energy = max(self._beat_energy, low)

    @property
    def state(self) -> AudioState:
        return self.publisher.state


class LiveAnalyzer:
    """Hilo que drena el ring buffer hacia el AnalysisEngine."""

    def __init__(self, capture, engine: AnalysisEngine, poll_interval: float = 0.005) -> None:  # noqa: ANN001
        self.capture = capture
        self.engine = engine
        self.poll_interval = poll_interval
        self._thread: threading.Thread | None = None
        self._stop = threading.Event()
        self._read_index = 0

    def _run(self) -> None:
        buf = self.capture.buffer
        max_chunk = self.engine.samplerate  # como mucho 1 s por vuelta
        while not self._stop.is_set():
            samples, new_index = buf.read_since(self._read_index, max_chunk)
            self._read_index = new_index
            if len(samples):
                self.engine.feed(samples, new_index - len(samples))
            else:
                time.sleep(self.poll_interval)

    def start(self) -> None:
        self._read_index = self.capture.buffer.total_written
        self._stop.clear()
        self._thread = threading.Thread(target=self._run, name="analysis", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=2.0)
            self._thread = None
