"""Sincroniza Hue con el audio. Un anticipo positivo predice el próximo pulso.

Una compensación negativa retiene el estado completo durante el retardo medido
del altavoz, incluidos los ataques reactivos y el color.
"""

from __future__ import annotations

import sys
import time
from collections import deque
from copy import copy
from dataclasses import replace
from math import isfinite
from numbers import Real

from ..audio.capture import LoopbackCapture, resolve_device
from ..beat_maps import LiveBeatMaps
from ..config import Config, load_hue_credentials
from ..effects.base import (
    Channels,
    Color,
    RenderContext,
    channel_hue_shift,
    channel_normalize,
    channel_range,
    channel_saturation,
    limit_slope,
    next_peak,
)
from ..effects.modes import (
    LOOK_MAX_STEPS,
    CompositionEffect,
    IdleEffect,
    combo_predicted_beat,
    get_effect,
)
from ..engine import AnalysisEngine, LiveAnalyzer
from ..hue.backends import StreamError
from ..hue.client import EntertainmentSession
from ..hue.rest import BridgeError
from ..state import AudioState
from ..timing import RateLimiter, TimerResolution
from ..zha import ZhaError, ZhaSession


class DelayedRender:
    """Reproduce estados pasados cuando el altavoz tarda más que los focos."""

    def __init__(self, seconds: float):
        self.seconds = seconds
        self.pending = deque()
        self.last = None

    def frame(self, ctx: RenderContext, source: str, diagnostics: str):
        # BeatClock cambia en el hilo de análisis. AudioState ya es inmutable.
        self.pending.append((replace(ctx, clock=copy(ctx.clock)), source, diagnostics))
        cutoff = ctx.now - self.seconds
        while self.pending and self.pending[0][0].now <= cutoff:
            self.last = self.pending.popleft()
        if self.last is None:
            return replace(ctx, state=AudioState(silent=True)), "LOCAL (esperando salida)", ""
        return self.last

    def next_onset_in(self, ctx: RenderContext) -> float | None:
        # Con audio Bluetooth ya conocemos los ataques en el tramo retenido.
        for future, _, _ in self.pending:
            if future.state.audio_onset_count > ctx.state.audio_onset_count:
                return max(0.0, future.now - ctx.now)
        return None


def run_sync(
    cfg: Config,
    duration: float | None = None,
    mode: str | None = None,
    area_id: str | None = None,
    dry_run: bool = False,
    beat_maps: bool = False,
) -> int:
    try:
        effect = get_effect(mode or cfg.effects.mode)
    except ValueError as exc:
        print(exc)
        return 1
    if cfg.output.backend == "zha" and area_id:
        print("--area solo se aplica a Hue. Para ZHA usa output.lights.")
        return 1
    if cfg.output.backend == "zha" and not dry_run and not cfg.output.lights:
        print("Elige los focos en output.lights. Consulta run.py zha-lights.")
        return 1

    device = resolve_device(cfg.audio.device_index, cfg.audio.device_name)
    try:
        cfg.render.compensation_for(device.name)
    except ValueError as exc:
        print(exc)
        return 1
    capture = LoopbackCapture(
        device=device,
        blocksize=cfg.audio.blocksize,
        buffer_seconds=cfg.audio.buffer_seconds,
    )
    try:
        session, channel_count = open_output(cfg, area_id, dry_run)
    except (ZhaError, ValueError, FileNotFoundError, BridgeError, StreamError) as exc:
        print(exc)
        return 1
    maps = LiveBeatMaps() if beat_maps else None
    return render(cfg, duration, mode, dry_run, effect, device, capture, session, channel_count, maps)


def open_output(cfg, area_id, dry_run):
    session = None
    channel_count = (len(cfg.output.lights) or 1) if cfg.output.backend == "zha" else 1
    if not dry_run and cfg.output.backend == "zha":
        session = ZhaSession(cfg.output)
        try:
            session.start()
        except (ZhaError, ValueError):
            session.stop()
            raise
        print(f"Salida ZHA: {', '.join(session.entities)} (hasta {cfg.output.max_fps:g} Hz)")
    elif not dry_run:
        creds = load_hue_credentials()
        area = area_id or creds.entertainment_area_id
        if not area:
            raise ValueError("Falta entertainment_area_id en hue_config.json (o usa --area).")
        session = EntertainmentSession(
            creds.bridge_ip, creds.username, creds.clientkey, area
        )
        try:
            session.start()
        except (BridgeError, StreamError) as exc:
            print(f"\n{exc}\n")
            print("Cierra Hue Sync si esta abierto: compite por la misma area.")
            raise
        channel_count = session.channel_count or 1

    return session, channel_count


def render(cfg, duration, mode, dry_run, effect, device, capture, session, channel_count, maps):
    idle_effect = IdleEffect()
    controls_shape_valid = _output_controls_valid(None, cfg.effects)
    compensation_ms = cfg.render.compensation_for(device.name)
    comp = compensation_ms / 1000.0
    engine = AnalysisEngine(device.samplerate, cfg.analysis)
    analyzer = LiveAnalyzer(capture, engine)

    channel_modes = (mode,) * channel_count if mode else cfg.effects.channel_modes
    composition = CompositionEffect(effect, channel_modes)
    composition_valid = composition.is_valid(channel_count, cfg.effects)
    active_modes = channel_modes if composition_valid else (effect.name,) * channel_count
    combo_channels = tuple(i for i, name in enumerate(active_modes) if name == "combo")
    controls_valid = controls_shape_valid and _output_controls_valid(channel_count, cfg.effects)

    print(f"Audio:  [{device.index}] {device.name} @ {device.samplerate} Hz")
    print(f"Luces:  {'(dry-run, sin bridge)' if dry_run else f'{channel_count} canal(es)'}")
    print(f"Modo:   {effect.name}   render {cfg.render.fps:.0f} Hz   "
          f"compensacion {compensation_ms:.0f} ms")
    if not composition_valid:
        print(
            "AVISO: composicion invalida: esperaba "
            f"{channel_count} modos; encontro channel_modes={channel_modes!r}. "
            f"Se usara mode `{effect.name}` en todos los canales."
        )
    if not controls_valid:
        print(
            "AVISO: controles de salida invalidos; se usara RGB crudo antes del "
            "recorte cenital. Revisa channel_range, channel_saturation, "
            "channel_hue_shift y channel_normalize."
        )
    if composition_valid and cfg.effects.ceiling_clamp and cfg.effects.ceiling_channel is not None:
        ceiling = cfg.effects.ceiling_channel
        if 0 <= ceiling < channel_count:
            look = channel_modes[ceiling]
            salto = LOOK_MAX_STEPS[look]
            if salto > cfg.effects.ceiling_max_step:
                print(
                    f"AVISO: canal {ceiling} (cenital) con `{look}`, que salta hasta "
                    f"{salto:.2f}/frame sobre audio real. Se recorta a "
                    f"{cfg.effects.ceiling_max_step:.2f}. Para verlo sin recortar: "
                    "ceiling_clamp: false"
                )
    if cfg.env_overrides:
        # Se muestran a proposito: un ajuste que crees activo y no lo esta, o
        # uno que sigue puesto de una prueba anterior, cuesta horas.
        print(f"Entorno: {'   '.join(cfg.env_overrides)}")
    print("Ctrl-C para salir.\n")

    limiter = RateLimiter(cfg.render.fps)
    started = time.perf_counter()
    sent = failed = 0
    zha_shutdown_error = False
    next_status = 0.0
    previous_colors: dict[int, Color] = {}
    peak_references: dict[int, float] = {}
    sent_peaks: dict[int, float] = {}
    last_onset_count = full_onsets = anticipated_onsets = 0
    last_source = None
    sent_beats = deque(maxlen=32)
    generation = None
    delay = DelayedRender(-comp) if comp < 0 else None

    capture.start()
    analyzer.start()
    try:
        if maps:
            maps.start()
        with TimerResolution(1):
            while True:
                now = limiter.tick()
                if duration and now - started > duration:
                    break

                state = engine.state
                # El efecto se evalua en el instante en que la luz mostrara
                # esto, no en el que se calcula.
                lookahead = now + max(comp, 0.0)
                ctx = _context(engine, state, lookahead, channel_count, cfg, now_real=now)
                if maps:
                    mapped = maps.select(engine, state, now, lookahead)
                    if mapped:
                        # Los índices del compás local pertenecen a otra rejilla.
                        ctx = replace(ctx, clock=mapped, bar_locked=False, beat_in_bar=0,
                                      bar_phase=0.0, phrase_phase=0.0)
                current_generation = maps.follower.generation if maps else None
                if current_generation != generation:
                    sent_beats.clear()
                    generation = current_generation
                    if delay:
                        delay = DelayedRender(-comp)
                source = maps.status if maps else "LOCAL"
                diagnostics = maps.diagnostics if maps else ""
                if delay:
                    ctx, source, diagnostics = delay.frame(ctx, source, diagnostics)
                    state = ctx.state
                if state.silent:
                    sent_beats.clear()
                track_peaks = bool(combo_channels) and cfg.effects.combo_full_peak and not state.silent
                if track_peaks:
                    ctx = replace(ctx, sent_combo_beats=tuple(sent_beats))
                active = idle_effect if state.silent else composition
                channels = active.render(ctx)
                predicted = None
                if track_peaks and all(max(channels[i]) == 1.0 for i in combo_channels):
                    period = ctx.clock.period if ctx.clock.locked else None
                    if period:
                        beat = combo_predicted_beat(ctx)
                        if beat is not None:
                            margin = min(0.070, period * cfg.analysis.onset_offbeat_margin)
                            predicted = beat, margin
                channels, peak_references = _output_pipeline(
                    channels, peak_references, previous_colors, cfg.effects,
                    cfg.render.fps, apply_controls=controls_valid and not state.silent,
                )
                previous_colors = channels.copy()

                if session is not None and cfg.output.backend == "zha":
                    until_beat = None
                    if (track_peaks and predicted is None and ctx.clock.locked and ctx.clock.period
                            and ctx.clock.prediction_weight(ctx.now_real) > 0):
                        until_beat = (1 - ctx.clock.phase(ctx.now)) * ctx.clock.period
                    # Un ataque real fuera de la rejilla también tiene prioridad.
                    full_peak = track_peaks and any(max(channels[i]) == 1 for i in combo_channels)
                    if full_peak:
                        until_beat = None
                    elif track_peaks and delay and (
                        cfg.effects.combo_offbeat_flashes or not ctx.clock.locked
                        or ctx.clock.prediction_weight(ctx.now_real) <= 0
                    ):
                        until_onset = delay.next_onset_in(ctx)
                        if until_onset is not None:
                            until_beat = min(until_onset, until_beat) if until_beat is not None else until_onset
                    delivered = session.send(channels, next_beat_in=until_beat,
                                             rhythmic_channels=combo_channels if track_peaks else (),
                                             transition=0)
                else:
                    delivered = session is None or session.send(channels)
                if delivered and predicted is not None and (not sent_beats or predicted != sent_beats[-1]):
                    sent_beats.append(predicted)
                if session is not None:
                    if delivered:
                        sent += 1
                        if state.audio_onset_count > last_onset_count and combo_channels:
                            if ctx.combo_covered(state.last_audio_onset):
                                anticipated_onsets += 1
                            elif all(max(channels[i]) == 1.0 for i in combo_channels):
                                full_onsets += 1
                        for channel, rgb in channels.items():
                            sent_peaks[channel] = max(sent_peaks.get(channel, 0.0), max(rgb))
                    elif delivered is False:
                        failed += 1
                    last_onset_count = state.audio_onset_count
                    session.keepalive()

                if now >= next_status or source != last_source:
                    next_status = now + (0.1 if sys.stdout.isatty() else 15.0)
                    last_source = source
                    details = f"{source} | {diagnostics}" if diagnostics else source
                    lost = getattr(session, "failed_frames", 0)
                    _status(state, engine, channels, sent - lost, failed + lost, limiter,
                            active.name, lookahead, details, sent_peaks,
                            (anticipated_onsets, full_onsets, last_onset_count) if session and combo_channels
                            and cfg.effects.combo_full_peak else None)
                    sent_peaks.clear()
    except ZhaError as exc:
        print(f"Error de salida ZHA: {exc}")
        return 1
    except KeyboardInterrupt:
        pass
    finally:
        print()
        if maps:
            maps.stop()
        analyzer.stop()
        capture.stop()
        if session is not None:
            try:
                session.stop()
            except ZhaError as exc:
                # Una última petición puede terminar después del último frame.
                print(f"Error al finalizar la salida ZHA: {exc}")
                sent -= 1
                failed += 1
                zha_shutdown_error = True
            print("Sesion de streaming cerrada.")

    if session is not None:
        lost = getattr(session, "failed_frames", 0)
        if dry_run:
            print(f"Cuadros calculados: {sent}. Salida a luces desactivada.")
        else:
            print(f"Paquetes: {sent - lost} enviados, {failed + lost} fallidos")
    print(f"Jitter del loop: media {limiter.jitter.mean_ms:.2f} ms, "
          f"max {limiter.jitter.max_ms:.2f} ms")
    return 1 if zha_shutdown_error else 0


def _limit_ceiling(
    channels: Channels, previous_colors: dict[int, Color], cfg
) -> Channels:  # noqa: ANN001
    """Aplica la proteccion de salida solo al canal cenital declarado."""
    ceiling = cfg.ceiling_channel
    if not cfg.ceiling_clamp or ceiling is None:
        return channels
    return limit_slope(
        previous_colors.get(ceiling), channels, ceiling, cfg.ceiling_max_step
    )


def _output_controls_valid(channel_count: int | None, cfg) -> bool:  # noqa: ANN001
    """Verifica formas y rangos sin desempaquetar datos de un YAML roto."""
    try:
        channel_range = cfg.channel_range
        listas = (
            channel_range,
            cfg.channel_saturation,
            cfg.channel_hue_shift,
            cfg.channel_normalize,
        )
        if any(not isinstance(valores, (tuple, list)) for valores in listas):
            return False
        if channel_count is not None and any(
            len(valores) != channel_count for valores in listas
        ):
            return False
        for rango in channel_range:
            if not isinstance(rango, (tuple, list)) or len(rango) != 2:
                return False
            minimo, maximo = rango
            if not _unit_interval(minimo) or not _unit_interval(maximo) or minimo > maximo:
                return False
        if not all(_unit_interval(valor) for valores in listas[1:] for valor in valores):
            return False
        return _positive_finite(cfg.channel_normalize_floor) and _positive_finite(
            cfg.channel_normalize_release
        )
    except (AttributeError, TypeError, ValueError, OverflowError):
        return False


def _unit_interval(value) -> bool:  # noqa: ANN001
    return (
        isinstance(value, Real)
        and not isinstance(value, bool)
        and isfinite(float(value))
        and 0.0 <= value <= 1.0
    )


def _positive_finite(value) -> bool:  # noqa: ANN001
    return (
        isinstance(value, Real)
        and not isinstance(value, bool)
        and isfinite(float(value))
        and value > 0.0
    )


def _output_pipeline(
    channels: Channels,
    peak_references: dict[int, float],
    previous_colors: dict[int, Color],
    cfg,
    fps: float,
    *,
    apply_controls: bool = True,
) -> tuple[Channels, dict[int, float]]:  # noqa: ANN001
    """Aplica el orden fijo de salida y deja el recorte cenital al final.

    Rango, saturacion, hue y normalizacion son transformaciones puras; los
    dos historiales se reciben y devuelven para que el estado viva en el loop.
    El recorte VA al final: normalizar despues podria reabrir un salto ya
    limitado y romper la cota de 0.03 del techo.
    """
    picos = peak_references.copy()
    salida: Channels = {}
    for channel, color in channels.items():
        if apply_controls:
            minimo, maximo = cfg.channel_range[channel]
            color = channel_range(color, minimo, maximo)
            color = channel_saturation(color, cfg.channel_saturation[channel])
            color = channel_hue_shift(color, cfg.channel_hue_shift[channel])
            pico = next_peak(
                picos.get(channel), max(color), 1.0 / fps,
                floor=cfg.channel_normalize_floor,
                release_seconds=cfg.channel_normalize_release,
            )
            picos[channel] = pico
            color = channel_normalize(color, pico, cfg.channel_normalize[channel])
        salida[channel] = color
    return _limit_ceiling(salida, previous_colors, cfg), picos


def _context(engine, state, now, channel_count, cfg, now_real=None) -> RenderContext:  # noqa: ANN001
    """Construye el contexto del efecto, incluyendo la metrica del compas.

    Se calcula aqui y no dentro de cada efecto para que los efectos sigan
    siendo funciones puras de datos ya resueltos.
    """
    bars, clock = engine.bars, engine.clock
    index = clock.beat_index(now)
    if index is None or not bars.locked:
        return RenderContext(
            now=now, state=state, clock=clock,
            channel_count=channel_count, cfg=cfg.effects,
            render_fps=cfg.render.fps, now_real=now_real,
        )

    beat_phase = clock.phase(now)
    return RenderContext(
        now=now, state=state, clock=clock,
        channel_count=channel_count, cfg=cfg.effects,
        bar_phase=bars.bar_phase(index, beat_phase),
        phrase_phase=bars.phrase_phase(index, beat_phase),
        beat_in_bar=bars.beat_in_bar(index),
        bar_locked=True,
        render_fps=cfg.render.fps,
        now_real=now_real,
    )


def _status(state, engine, channels, sent, failed, limiter, mode, now,
            source="LOCAL", sent_peaks=None, onset_coverage=None) -> None:  # noqa: ANN001
    bpm = f"{state.bpm:6.1f}" if state.bpm else "  --  "
    r, g, b = next(iter(channels.values()))
    niveles = "".join(
        "#" * int(round(v * 8)) + "." * (8 - int(round(v * 8)))
        for v in (list(state.bands) + [0, 0, 0])[:3]
    )
    estado = "SILENCIO" if state.silent else ("LOCK" if engine.clock.locked else "buscando")

    # La confianza de compas se muestra siempre, enganche o no. Si nunca
    # engancha hace falta saber si esta en 0.05 (no hay metrica que detectar)
    # o en 0.28 (rozando el umbral y solo hay que bajarlo un poco).
    indice = engine.clock.beat_index(now)
    if engine.bars.locked and indice is not None:
        compas = f"{engine.bars.beat_in_bar(indice) + 1}/{engine.bars.beats_per_bar}"
    elif (indice is not None and engine.bars.confidence >= engine.bars.min_confidence
          and engine.bars.ambiguous):
        compas = "?"
    else:
        compas = "-"

    line = (
        f"{mode:<10} [{source}] BPM local {bpm} conf {state.confidence:4.2f} {estado:<9} "
        f"compas {compas:<5} bconf {engine.bars.confidence:4.2f}  "
        f"g/m/a {niveles}  rgb {r:.2f},{g:.2f},{b:.2f}  "
        f"env {sent} err {failed} jit {limiter.jitter.mean_ms:.2f}ms   "
    )
    if sent_peaks:
        line += "pico RGB " + " ".join(
            f"ch{channel}={int(255 * peak)}/255" for channel, peak in sorted(sent_peaks.items())
        )
    if onset_coverage:
        anticipated, reactive, total = onset_coverage
        line += f"  ataques {total}, anticipados {anticipated}, reactivos al 100% {reactive}"
    sys.stdout.write("\r" + line if sys.stdout.isatty() else line + "\n")
    sys.stdout.flush()
