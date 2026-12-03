"""Los modos concretos. Todos caben en pocas lineas porque el trabajo duro
(fase del beat, normalizacion de bandas) ya esta hecho aguas arriba."""

from __future__ import annotations

from .base import (
    Channels,
    Color,
    Effect,
    RenderContext,
    apply_onset_flash,
    beat_envelope,
    blend,
    fill,
    gentle_brightness,
    harmony_color,
    harmony_mix,
    onset_accent,
    palette_color,
    scale,
    spectrum_color,
    sustain_mix,
)


class IdleEffect:
    """Reposo: tenue y fijo. Nunca apagado del todo, para que se note que la
    app sigue viva y no parezca que se colgo."""

    name = "idle"

    def render(self, ctx: RenderContext) -> Channels:
        color = scale(ctx.cfg.idle_color, ctx.cfg.idle_brightness)
        return fill(color, ctx.channel_count)


class SpectrumEffect:
    """Un color fuerte de una paleta corta, elegido por el espectro.

    No mezcla: ELIGE. Promediar graves, medios y agudos por peso da marron
    mucho mas a menudo que rojo, porque tres colores sumados tiran al gris.
    Saltar entre colores puros conserva la relacion "el color dice que suena"
    y ademas sobrevive a que las luces Hue laven los tonos mezclados.

    Quien elige es `SpectrumStep`, en el analisis: la decision necesita
    memoria y este look sigue siendo una funcion pura del estado publicado.
    El brillo no se toca, sigue siendo la energia de la banda mas fuerte.
    """

    name = "spectrum"

    def render(self, ctx: RenderContext) -> Channels:
        bands = list(ctx.state.bands) + [0.0, 0.0, 0.0]
        energy = max(bands[0], bands[1], bands[2])
        level = ctx.cfg.beat_floor + (1.0 - ctx.cfg.beat_floor) * energy
        return fill(scale(palette_color(ctx), level), ctx.channel_count)


class WashEffect:
    """Color fijo que respira con la energia, pensado para el techo.

    Dos matices distintos se suman a marron sobre las paredes de un cuarto
    pequeno. Reutilizar `idle_color` deja un unico color estable mientras la
    energia conserva el movimiento; es el intermedio entre `idle` plano y
    `spectrum`, que cambia de matiz. En render real a 50 fps tras el warmup,
    Billie llega a p99 0.52 y maximo 0.65 por frame; Summer llega a 0.31.
    Como el color es fijo, ``max(RGB) = nivel * max(idle_color)``: transmite
    el salto de energia entero, mientras la mezcla de color de `spectrum`
    amortigua su maximo RGB. Es el look mas abrupto y depende de `limit_slope`
    en la salida, no de una suavidad propia.

    En `summer.wav` se satura casi todo el tiempo (media de brillo crudo 0.925,
    minimo 0.825, CV 0.036), donde degenera visualmente en un `idle` brillante.
    Es una calibracion de `beat_floor`/energia, no una razon para cambiar el
    color fijo.
    """

    name = "wash"

    def render(self, ctx: RenderContext) -> Channels:
        bands = list(ctx.state.bands) + [0.0, 0.0, 0.0]
        energy = max(bands[0], bands[1], bands[2])
        level = ctx.cfg.beat_floor + (1.0 - ctx.cfg.beat_floor) * energy
        return fill(scale(ctx.cfg.idle_color, level), ctx.channel_count)


def combo_predicted_beat(ctx: RenderContext) -> float | None:
    """Instante musical del pulso para el que este fotograma pide brillo máximo."""
    now = ctx.now_real if ctx.now_real is not None else ctx.now
    if not ctx.clock.locked:
        return None
    period = ctx.clock.period
    if not period or ctx.clock.prediction_weight(now) <= 0:
        return None
    phase = ctx.clock.phase(ctx.now)
    hold = 0.060
    if ctx.bar_locked and ctx.beat_in_bar == 0:
        # Sostener el "1" conserva el máximo de los demás pulsos y ataques.
        hold += ctx.cfg.downbeat_accent * min(0.120, period / 2)
    if phase * period < hold:
        return ctx.now - phase * period
    until_next = (1.0 - phase) * period
    if until_next <= 0.5 / ctx.render_fps:
        return ctx.now + until_next
    return None


class ComboEffect:
    """El modo por defecto: color del espectro, brillo del beat.

    Separar las dos dimensiones es lo que hace que se lea como musica y no como
    un estrobo: el color dice *que* suena y el brillo dice *cuando*.
    """

    name = "combo"

    def render(self, ctx: RenderContext) -> Channels:
        color = spectrum_color(ctx)
        now = ctx.now_real if ctx.now_real is not None else ctx.now
        follow_onsets = (ctx.cfg.combo_offbeat_flashes or not ctx.clock.locked
                         or ctx.clock.prediction_weight(now) <= 0)
        accent = follow_onsets and not ctx.combo_covered(ctx.state.last_onset_time)
        if accent:
            color = apply_onset_flash(ctx, color)
        peak = max(color)
        if ctx.cfg.combo_full_peak and peak > 0:
            reactive = (follow_onsets and 0 <= now - ctx.state.onset_confirmed_at < 0.060
                        and not ctx.combo_covered(ctx.state.last_audio_onset))
            if reactive or combo_predicted_beat(ctx) is not None:
                return fill(tuple(value / peak for value in color), ctx.channel_count)
        envelope = beat_envelope(ctx)
        brillo = min(1.0, envelope + (onset_accent(ctx) if accent else 0))
        if ctx.cfg.combo_full_peak and peak > 0 and envelope > ctx.cfg.beat_floor:
            # Recupera el brillo perdido al mezclar bandas en proporción al pulso.
            strength = (envelope - ctx.cfg.beat_floor) / (1.0 - ctx.cfg.beat_floor)
            target = brillo * (peak + (1.0 - peak) * strength)
            return fill(tuple(value / peak * target for value in color), ctx.channel_count)
        return fill(scale(color, brillo), ctx.channel_count)


class HarmonyEffect:
    """Color por armonia, brillo por beat.

    Es el modo mas musical de los cinco: el color deja de responder al timbre
    de la mezcla y responde a que notas suenan, asi que se queda quieto
    mientras dura un acorde y se mueve cuando cambia. Los otros modos parpadean
    con cada golpe de bateria aunque la armonia no se haya movido.

    Cuando no hay contenido tonal —percusion sola, ruido— cae a color
    espectral. Inventarse un tono ahi produciria un color aleatorio que salta
    en cada golpe, que es peor que no seguir la armonia.

    Por defecto el brillo es **constante** y solo cambia el color: es la
    separacion limpia entre los dos modos, `combo` lleva el ritmo y `harmony`
    lleva la armonia. Subiendo `harmony_beat_depth` se le devuelve pulso, con
    la pendiente acotada para que no parpadee a tempos altos.
    """

    name = "harmony"

    def render(self, ctx: RenderContext) -> Channels:
        color = blend(spectrum_color(ctx), harmony_color(ctx), harmony_mix(ctx))
        brillo = gentle_brightness(
            ctx, ctx.cfg.harmony_beat_depth, ctx.cfg.harmony_max_step
        )
        return fill(scale(color, brillo), ctx.channel_count)


class SustainEffect:
    """Destello de beat que se vuelve brillo continuo con material sostenido.

    Pads, cuerdas, organo: el destello por golpe se lee como parpadeo porque
    el sonido no tiene transitorio. A 120 BPM y 50 fps la envolvente de pico
    salta 0.150 por frame; por encima de ~0.03 el ojo lo percibe como
    parpadeo. Se mezcla hacia `gentle_brightness` (profundidad 1, recortada
    por `sustain_max_step`), que ya acota esa pendiente a cualquier tempo.

    Con mezcla 0 el brillo es exactamente `beat_envelope`: degradacion segura
    mientras el detector no este cableado (sustain arranca a 0) y tambien
    cuando suena percusion o una cama de ruido.
    """

    name = "sustain"

    def render(self, ctx: RenderContext) -> Channels:
        mezcla = sustain_mix(ctx)
        destello = beat_envelope(ctx)
        continuo = gentle_brightness(ctx, 1.0, ctx.cfg.sustain_max_step)
        brillo = destello + (continuo - destello) * mezcla
        return fill(scale(spectrum_color(ctx), brillo), ctx.channel_count)


class CompositionEffect:
    """Compone un look por canal sin ser un look registrable.

    Un compositor dentro de ``EFFECTS`` podria componerse a si mismo y entrar
    en recursion. Solo se aceptan sus looks reales; si la configuracion no
    describe el area entera se conserva el fallback para no dejar un canal
    mostrando su RGB viejo.

    El brillo por canal NO se decide aqui. Lo fija la capa de salida con
    `channel_range`, que separa suelo y techo; una ganancia ademas seria un
    segundo control de brillo compitiendo con aquel por el mismo pixel.
    """

    name = "composicion"

    def __init__(
        self,
        fallback: Effect,
        channel_modes: tuple[str, ...] | None = None,
    ) -> None:
        self.fallback = fallback
        self.channel_modes = channel_modes

    def configuration(self, cfg) -> tuple[str, ...]:  # noqa: ANN001
        """Los looks que van a renderizarse, vengan del compositor o del config."""
        return self.channel_modes if self.channel_modes is not None else cfg.channel_modes

    def is_valid(self, channel_count: int, cfg) -> bool:  # noqa: ANN001
        modes = self.configuration(cfg)
        return (
            bool(modes)
            and len(modes) == channel_count
            and all(name in EFFECTS for name in modes)
        )

    def render(self, ctx: RenderContext) -> Channels:
        modes = self.configuration(ctx.cfg)
        if not self.is_valid(ctx.channel_count, ctx.cfg):
            return self.fallback.render(ctx)

        colores: dict[str, Color] = {}
        for name in modes:
            if name not in colores:
                colores[name] = EFFECTS[name].render(ctx)[0]
        return {channel: colores[name] for channel, name in enumerate(modes)}


EFFECTS = {
    e.name: e
    for e in (ComboEffect(), HarmonyEffect(),
              SpectrumEffect(), SustainEffect(), IdleEffect(),
              WashEffect())
}

LOOK_MAX_STEPS = {
    "combo": 0.55,
    "harmony": 0.51,
    "spectrum": 0.50,
    "sustain": 0.31,
    "idle": 0.00,
    "wash": 0.65,
}
"""Maximos medidos de brillo por frame a 50 fps sobre audio real.

Sirven solo para avisar al arrancar: el recorte real vive en la salida y mide
cada frame, porque cualquier envolvente de audio puede superar esta referencia.
"""


def get_effect(name: str):  # noqa: ANN201
    try:
        return EFFECTS[name]
    except KeyError:
        raise ValueError(
            f"Modo desconocido {name!r}. Opciones: {', '.join(sorted(EFFECTS))}"
        ) from None
