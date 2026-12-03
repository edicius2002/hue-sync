"""Mide el primer tiempo que ve el render local durante la reproducción."""
# ruff: noqa: E402 -- el script se ejecuta desde el checkout sin instalar huebpm.

import argparse
import sys
from dataclasses import dataclass, field, replace
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))

from huebpm.analysis.beatclock import BeatClock
from huebpm.analysis.tempo import TempoEstimate
from huebpm.cli.analyze import load_wav
from huebpm.cli.sync import _context
from huebpm.config import load_config
from huebpm.effects.base import RenderContext, beat_envelope
from huebpm.effects.modes import ComboEffect
from huebpm.engine import AnalysisEngine
from huebpm.state import AudioState
from huebpm.testing.synth import click_track


@dataclass
class Medida:
    referencias: int = 0
    predicciones: int = 0
    frames: int = 0
    activos: int = 0
    ambiguos: int = 0
    otros_tiempos: int = 0
    errores_ms: list[float] = field(default_factory=list)

    def sumar(self, otra):
        for campo in ("referencias", "predicciones", "frames", "activos", "ambiguos",
                      "otros_tiempos"):
            setattr(self, campo, getattr(self, campo) + getattr(otra, campo))
        self.errores_ms.extend(otra.errores_ms)


def medir(audio, rate, tiempos, posiciones, cfg):
    duracion = len(audio) / rate
    if not (len(tiempos) and len(tiempos) == len(posiciones) and np.all(np.diff(tiempos) > 0)
            and 0 <= tiempos[0] <= tiempos[-1] <= duracion):
        raise ValueError("Marcas de tiempo inconsistentes")
    motor = AnalysisEngine(rate, cfg.analysis)
    fps, bloque = cfg.render.fps, cfg.audio.blocksize
    anticipo = cfg.render.latency_compensation_ms / 1000
    if anticipo < 0:
        raise ValueError("Esta sonda mide la ruta local con anticipo cero o positivo")
    medida = Medida(referencias=int(np.count_nonzero(posiciones == 1)))
    inicio = 0
    emitidos = set()
    predicciones = []
    for tick in range(int(np.ceil(duracion * fps))):
        ahora = tick / fps
        objetivo = ahora + anticipo
        if objetivo >= duracion:
            break
        while inicio + bloque <= round(ahora * rate):
            fin = inicio + bloque
            motor.feed(audio[inicio:fin], inicio, wall_t=fin / rate)
            inicio = fin
        ctx = _context(motor, motor.state, objetivo, 1, cfg, now_real=ahora)
        medida.frames += 1
        if (ctx.state.silent or not ctx.bar_locked or not ctx.clock.locked
                or ctx.clock.prediction_weight(ahora) <= 0):
            continue
        medida.activos += 1
        medida.ambiguos += int(motor.bars.ambiguous)
        if ctx.beat_in_bar != 0:
            continue
        indice = ctx.clock.beat_index(objetivo)
        instante = ctx.clock.beat_time(indice)
        clave = (ctx.clock.generation, indice)
        if objetivo - 1 / fps < instante <= objetivo and clave not in emitidos:
            emitidos.add(clave)
            predicciones.append(instante)

    # La anotación solo interviene al puntuar. Cada "1" cuenta una sola vez.
    usados = set()
    for instante in predicciones:
        i = int(np.argmin(abs(tiempos - instante)))
        error = instante - tiempos[i]
        if abs(error) <= 0.070:
            if posiciones[i] != 1:
                medida.otros_tiempos += 1
            elif i not in usados:
                usados.add(i)
                medida.errores_ms.append(error * 1000)
    medida.predicciones = len(predicciones)
    return medida


def mostrar(nombre, medida):
    n = len(medida.errores_ms)
    p = medida.predicciones
    r = medida.referencias
    p95 = f"{np.percentile(np.abs(medida.errores_ms), 95):.1f}" if n else "-"
    ambiguos = f"{100 * medida.ambiguos / medida.activos:.1f}" if medida.activos else "-"
    print(f"{nombre:16} {r:4} {p:4} {n:4} {medida.otros_tiempos:5} "
          f"{2*n/(p+r):6.3f} {100*medida.activos/medida.frames:7.1f} "
          f"{ambiguos:>8} {p95:>7}", flush=True)


def comparar_brillo(cfg):
    """Aísla la posición del compás con espectro fijo y fase exacta de pulso."""
    reloj = BeatClock()
    reloj.update(TempoEstimate(120.0, 0.5, 0.0, 1.0), 0.0)
    estado = AudioState(bands=np.array([0.8, 0.3, 0.2]), silent=False, locked=True)
    combo = ComboEffect()
    for i in range(4):
        ctx = RenderContext(now=i * 0.5, state=estado, clock=reloj, cfg=cfg.effects,
                            channel_count=1, beat_in_bar=i, bar_phase=i/4, bar_locked=True)
        print(f"Tiempo {i+1}: envolvente {beat_envelope(ctx):.3f}, "
              f"máximo RGB de combo {max(combo.render(ctx)[0]):.3f}, "
              f"a +80 ms {max(combo.render(replace(ctx, now=ctx.now + 0.080))[0]):.3f}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("gtzan", nargs="?", type=Path, help="Carpeta con los diez pares 00000")
    args = parser.parse_args()
    cfg = load_config(ROOT / "config.yaml")
    comparar_brillo(cfg)
    print("pista             ref pred  hit otros     F1 activo% ambiguo% p95(ms)")
    for bpm, acento in ((90, 3), (120, 3), (128, 3), (155, 3), (128, 1)):
        audio, tiempos = click_track(bpm, 30, downbeat_accent=acento)
        posiciones = np.arange(len(tiempos)) % 4 + 1
        mostrar(f"{bpm} BPM x{acento}", medir(audio, 48000, tiempos, posiciones, cfg))
    if args.gtzan:
        total = Medida()
        for genero in ("blues", "classical", "country", "disco", "hiphop", "jazz",
                       "metal", "pop", "reggae", "rock"):
            base = args.gtzan / f"{genero}.00000.wav"
            audio, rate = load_wav(base)
            tiempos, posiciones = np.loadtxt(base.with_suffix(".beats"), unpack=True)
            resultado = medir(audio, rate, tiempos, posiciones, cfg)
            mostrar(genero, resultado)
            total.sumar(resultado)
        mostrar("GTZAN (total)", total)


if __name__ == "__main__":
    main()
