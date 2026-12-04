"""Carga de configuracion.

`config.yaml` lleva los parametros ajustables. `hue_config.json` lleva las
credenciales del bridge y nunca se versiona ni se hardcodea en el codigo.
"""

from __future__ import annotations

import json
import math
import os
import re
from dataclasses import dataclass, field, fields
from difflib import get_close_matches
from pathlib import Path
from typing import Any

import yaml

ENV_PREFIX = "HUEBPM_"
"""Prefijo de las variables de entorno que pisan la configuracion.

El nombre completo es PREFIJO + SECCION + CAMPO, todo en mayusculas:

    HUEBPM_EFFECTS_ONSET_ACCENT=0.5
    HUEBPM_RENDER_FPS=40
    HUEBPM_ANALYSIS_ONSET_DELTA=4.5

Sirve para iterar sobre un parametro sin tocar config.yaml, que es justo lo que
se hace al afinar un efecto a ojo.
"""

PROJECT_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_CONFIG_PATH = PROJECT_ROOT / "config.yaml"
DEFAULT_HUE_CONFIG_PATH = PROJECT_ROOT / "hue_config.json"


@dataclass
class AudioConfig:
    blocksize: int = 256
    buffer_seconds: float = 10.0
    device_name: str | None = None
    """Subcadena del nombre del dispositivo loopback, p.ej. "JBL Charge 6".

    Preferible a device_index: los indices de WASAPI se renumeran en cuanto
    aparece o desaparece un dispositivo de audio, asi que un indice fijado en
    la configuracion deja de valer al conectar unos auriculares.
    """
    device_index: int | None = None
    """Tiene prioridad sobre device_name. None y sin nombre = el que el sistema
    tenga por defecto."""


@dataclass
class AnalysisConfig:
    fft_size: int = 1024
    hop: int = 256
    """A 48 kHz: 187.5 frames/s, o sea 5.3 ms de resolucion temporal."""

    band_edges: tuple[tuple[float, float], ...] = (
        (20.0, 250.0),
        (250.0, 2000.0),
        (2000.0, 16000.0),
    )

    low_cutoff_hz: float = 500.0
    """Corte del ODF de graves usado para seguir el tempo."""
    tempo_low_weight: float = 1.0
    tempo_full_weight: float = 0.3

    min_bpm: float = 60.0
    max_bpm: float = 180.0
    prior_bpm: float = 120.0
    prior_width: float = 0.9
    """Ancho del prior en octavas. Mas alto = menos sesgo hacia prior_bpm."""
    history_seconds: float = 6.0
    min_history_seconds: float = 3.0
    """Historia minima antes de la primera estimacion. La ventana crece sola
    hasta history_seconds; esperar a llenarla entera solo retrasa el enganche."""
    salience_scale: float = 10.0
    """Divisor del z-score robusto que produce la confianza. Mas bajo = mas
    generoso. Se calibra contra musica real, no contra el self-test."""
    estimate_interval: float = 0.5
    smoothing_seconds: float = 1.5
    """Ventana de la media movil que se resta a la ODF.

    Debe cubrir varios beats. Si se acerca a un periodo de beat funciona como
    un notch en la frecuencia del pulso y el detector se va a un submultiplo.
    """

    harmonics: tuple[tuple[int, float], ...] = ((2, 0.5), (3, 0.35), (4, 0.25))
    """Multiplos del lag candidato que refuerzan su puntuacion, con su peso.

    Incluir el 3 no es decorativo: distingue el pulso real de un candidato a
    1.5x. Para el verdadero, todos los multiplos enteros correlacionan; para
    uno a 1.5x solo lo hacen los pares (2x=3 beats si, 3x=4.5 beats no).
    """

    phase_gain: float = 0.45
    period_gain: float = 0.12
    min_confidence: float = 0.15
    """Por debajo de esto la estimacion se descarta. Medido sobre musica real:
    los pasajes turbios bajan a ~0.29, asi que 0.25 dejaba cero margen."""
    full_confidence: float = 0.6
    """A partir de aqui el PLL corrige con la ganancia completa."""

    band_peak_decay: float = 0.5
    band_attack: float = 0.005
    band_release: float = 0.15

    silence_rms: float = 1e-4
    silence_timeout: float = 2.0

    onset_window: float = 0.15
    """Contexto para la media local del umbral adaptativo."""
    onset_delta: float = 3.5
    """Desviaciones por encima de la media local. Calibrado con ground truth de
    impulsos: a 3.5 da 100% de aciertos y 0% de falsos incluso con ruido, y en
    musica real detecta 3.7 golpes/s contra los 3.9 teoricos de un patron con
    hi-hats en corcheas a 117 BPM."""
    onset_lookahead: int = 3
    """Frames de espera para confirmar el maximo. Es latencia (~16 ms a 187
    fps) pero el render ya va con compensacion por delante."""
    onset_min_separation: float = 0.05
    onset_offbeat_margin: float = 0.15
    """Cuanto tiene que alejarse un golpe del pulso, en fracciones de beat,
    para contar como fuera de tiempo. Los que caen en el beat ya los cubre la
    envolvente; acentuarlos otra vez solo duplica el mismo destello."""

    sustain_window: float = 2.5
    """Segundos de energia RMS cruda que mide SustainDetector."""
    sustain_transition: float = 0.75
    """Constante de la rampa de sostenimiento, en segundos y no en beats."""
    sustain_energy_full: float = 0.20
    """CV de energia que equivale a sostenimiento pleno."""
    sustain_energy_zero: float = 0.43
    """CV de energia que equivale a sostenimiento nulo.

    La ventana 0.20..0.43 cubre 87.9% del CV de summer.wav y ninguno de
    billie.wav; se expone porque hace falta contrastarla con mas material real.
    """

    chroma_fft_size: int = 8192
    """Mucho mayor que el de la ODF a proposito: con 1024 los semitonos solo se
    resuelven por encima de 788 Hz, o sea que no sirve para las fundamentales.
    Con 8192 se resuelven desde 99 Hz. Se paga en resolucion temporal, que aqui
    da igual: los acordes duran segundos, no milisegundos."""
    chroma_hop: int = 2048
    chroma_fmin: float = 100.0
    chroma_fmax: float = 2000.0
    """Por encima dominan los armonicos, y el tercero cae una quinta arriba, o
    sea en otra clase de altura: ampliar el rango anade ruido tonal."""
    chroma_smoothing: float = 0.93
    chroma_tonality_smoothing: float = 0.97
    """Mas fuerte que el del chroma a proposito: la tonalidad gobierna la
    mezcla entre color armonico y espectral, y si oscila el color va y viene
    entre dos fuentes distintas."""
    chroma_peaks_only: bool = True
    chroma_hue_glide: float = 0.0
    """Suavizado extra del color. Cero: medido, no aporta estabilidad sobre lo
    que ya da el umbral de tonalidad, y cuesta precision en material tonal."""
    """Acumular solo los maximos locales del espectro. En mezcla completa sube
    la separacion entre musica y ruido de 3.9x a 8.8x."""

    spectrum_step_edges: tuple[float, ...] = (0.4628, 0.5202)
    """Bordes entre escalones del centroide de bandas, para la paleta corta.

    Son los terciles medidos sobre los ocho WAV, no una reja repartida sobre
    0..1: el centroide vive entre 0.398 y 0.576 (p10-p90 global) y una reja
    uniforme dejaria la luz clavada en el color central.

    Cuantos menos escalones, mas tiempo pasan encendidos los extremos, y eso
    importa mas de lo que parece: con cinco colores el rojo y el azul juntos
    se llevaban el 21% del tiempo y el 79% se lo comian los tres del medio.
    Con tres, los extremos suben al 58%.

    Que sean FIJOS y no por tema es deliberado. Adaptarlos al tema reparte el
    tiempo en cinco partes exactamente iguales y con eso borra el genero: con
    bordes fijos, kobosil (hard techno) pasa el 83% del tiempo en rojo y ambar
    y calvin (house) el 57% en cian y azul. Esa diferencia es informacion.
    """
    spectrum_step_tau: float = 0.15
    """Suavizado del centroide antes de cuantizar, en segundos.

    Sin el, el escalon cambia 12.1 veces por segundo. Subirlo mas de 0.35
    arrastra el centroide a su media, que cae en el escalon central, y los
    colores de los extremos se mueren."""
    spectrum_step_margin: float = 0.002
    """Histeresis para salir del escalon actual.

    Pequeno a proposito: los bordes exteriores estan cerca de las colas, asi
    que a 0.004 ya hay temas que pierden un color entero."""
    spectrum_step_dwell: float = 0.5
    """Permanencia minima en un color, en segundos.

    Es lo que de verdad convierte el estrobo en lectura: fija el techo del
    ritmo de cambio en 2 por segundo. Medido queda en 1.32..1.86."""

    beats_per_bar: int = 4
    beats_per_phrase: int = 16
    downbeat_decay: float = 0.97
    """Decaimiento del histograma de compas. Bajo = se readapta rapido a un
    cambio de seccion pero es mas inestable."""
    downbeat_min_confidence: float = 0.14
    """Umbral para ENGANCHAR. Calibrado sobre musica real, no sintetica."""
    downbeat_unlock_confidence: float = 0.07
    """Umbral para SOLTAR. La histeresis no es opcional: medido en vivo, la
    confianza oscila entre 0.03 y 0.27 sobre el mismo tema, asi que con un
    solo umbral la feature entra y sale cada pocos segundos."""
    downbeat_offset_hold: int = 8
    """Pulsos de evidencia para confirmar el primer tiempo, contados por compases completos."""


@dataclass
class RenderConfig:
    fps: float = 50.0
    latency_compensation_ms: float = 50.0
    """Positivo anticipa el pulso. Negativo retrasa el fotograma completo."""
    latency_by_device_ms: dict[str, float] = field(default_factory=dict)
    """Compensación medida por nombre de salida WASAPI (subcadena más específica)."""

    def compensation_for(self, device_name: str) -> float:
        if not isinstance(self.latency_by_device_ms, dict):
            raise ValueError("render.latency_by_device_ms debe asociar nombres a milisegundos.")
        matches = []
        for name in self.latency_by_device_ms:
            if not isinstance(name, str) or not name.strip():
                raise ValueError("Nombre de dispositivo vacío o inválido en latency_by_device_ms.")
            if name.casefold() in device_name.casefold():
                matches.append(name)
        key = max(matches, key=len, default=None)
        value = self.latency_by_device_ms[key] if key is not None else self.latency_compensation_ms
        if type(value) not in (int, float) or not math.isfinite(value):
            raise ValueError("La compensación de latencia debe ser un número finito.")
        return float(value)


@dataclass
class EffectsConfig:
    mode: str = "combo"
    """combo | harmony | spectrum | sustain | wash | idle"""

    beat_attack: float = 0.08
    """Fraccion del beat que dura la subida ANTES del golpe.

    Es lo que convierte el flash en algo que se anticipa al ritmo en vez de
    reaccionar a el. Solo tiene sentido porque el BeatClock sabe cuando llega
    el proximo beat.
    """
    beat_decay: float = 4.0
    """Constante de caida tras el golpe, en unidades de 1/beat."""
    beat_floor: float = 0.12
    """Brillo entre golpes. A cero la luz parpadea de forma agresiva."""
    combo_full_peak: bool = False
    """Lleva combo al brillo máximo en cada pulso del reloj y cada ataque confirmado."""
    combo_offbeat_flashes: bool = True
    """Permite que los ataques entre pulsos provoquen destellos con el reloj enganchado."""

    bass_color: tuple[float, float, float] = (1.0, 0.12, 0.0)
    mid_color: tuple[float, float, float] = (0.1, 1.0, 0.25)
    treble_color: tuple[float, float, float] = (0.25, 0.45, 1.0)

    spectrum_palette: tuple[tuple[float, float, float], ...] = (
        (1.0, 0.00, 0.00),   # graves      rojo
        (1.0, 0.00, 0.85),   #             magenta
        (0.0, 0.05, 1.00),   # agudos      azul
    )
    """Los colores entre los que salta `spectrum`, de grave a agudo.

    Un color por escalon de `spectrum_step_edges`: tres colores, dos bordes.
    Si no cuadran, el look recorta el indice en vez de fallar.

    Los tres son de los mas saturados que da una Hue. Se descartaron el ambar
    y el cian: el ambar se lee casi como una lampara normal encendida y el
    cian sale palido, y entre los dos ocupaban el 52% del tiempo. Un color
    debil en el centro de la distribucion cuesta mas que en un extremo.

    Ademas son VECINOS en el circulo de matiz (0deg, 320deg, 240deg), asi que
    cada cambio recorre la rueda por el lado purpura en vez de saltar al azar.

    Los cinco tienen `max(RGB) = 1.0` a proposito. El brillo que sale del look
    es `max(RGB) = nivel`, asi que cambiar de color no mueve el brillo y el
    recorte cenital sigue midiendo lo mismo que antes de existir la paleta.
    """

    idle_color: tuple[float, float, float] = (1.0, 0.55, 0.2)
    idle_brightness: float = 0.07
    """Estado en reposo cuando no suena nada: tenue y fijo, nunca apagado."""

    channel_modes: tuple[str, ...] = ("combo", "combo")
    """Un LOOK por canal, en orden de canal.

    Toma los nombres reales de modo, no alias: un modo es un look y tiene un
    solo nombre. Incluye tambien `idle`, para que todos los looks reales se
    puedan asignar a un canal.

    El indice es el channel_id del bridge, que es el ORDEN EN QUE SE ANADIERON
    LAS LUCES AL AREA, no una posicion geometrica. Usa `run.py identify` para
    saber cual es cual antes de asignar.

    """
    channel_gain: tuple[float, ...] = (0.7, 1.0)
    """SOLO entrada de migracion. Nada lo lee para pintar.

    La salida real usa `channel_range`, `channel_saturation`,
    `channel_hue_shift` y `channel_normalize`. Poner `channel_gain` —por YAML o
    por `HUEBPM_EFFECTS_CHANNEL_GAIN`— se traduce a rangos `0..ganancia`; si en
    el mismo camino hay un `channel_range`, este tiene prioridad. Asi una
    configuracion vieja no se acepta para despues ignorarla en silencio.

    El campo sigue existiendo porque `_apply` rechaza toda clave desconocida:
    borrarlo convertiria cualquier `config.yaml` viejo en un arranque roto, que
    es peor que traducirlo. No lo uses en configuraciones nuevas.
    """

    channel_range: tuple[tuple[float, float], ...] = ((0.0, 1.0), (0.0, 1.0))
    """Suelo y techo de brillo por canal, en el orden de `channel_modes`.

    NEUTRO por defecto: `0.0..1.0` deja pasar el look sin tocarlo. Los cuatro
    controles de esta seccion arrancan inertes a proposito, para que lo que se
    ve sea el look y no un ajuste que nadie recuerda haber puesto. Cada montaje
    fisico es distinto y estos valores solo los puede decidir quien mira.

    Que hace cuando lo enciendes: remapea `max(RGB)` al rango sin mover el
    matiz, asi que levanta el suelo sin recortar el pico, cosa que una simple
    ganancia no puede. Medido, combo tenia mediana 0.20 sobre summer.wav y
    nunca llegaba a 1.0; con `0.25..1.0` sube la pared sin perder el pico, y
    `0.45..1.0` deja un canal como ambiente dominante. Tiene precio: levantar
    el suelo baja el CV de summer de 0.526 a 0.219, un 58% de dinamica
    relativa.
    """
    channel_saturation: tuple[float, ...] = (1.0, 1.0)
    """Multiplicador de saturacion HSV por canal, 0..1.

    NEUTRO por defecto. Bajarlo a 0.85 quita agresividad a un canal que llene
    la periferia sin borrar el hue, pero sobre una paleta de colores puros
    trabaja en contra: es lo que convierte el rojo de `spectrum` en naranja.
    """
    channel_hue_shift: tuple[float, ...] = (0.0, 0.0)
    """Offset circular de hue por canal, 0..1.

    NEUTRO por defecto. Sumar el mismo offset a un canal conserva la distancia
    circular entre acordes, asi que le da paleta propia sin borrar que el
    acorde cambio. Sobre `spectrum` desplaza la paleta entera: 0.08 son 28.8
    grados, suficiente para que el rojo puro salga naranja.
    """
    channel_normalize: tuple[float, ...] = (0.0, 0.0)
    """Cuanto acercar cada canal a su pico adaptativo, 0..1.

    NEUTRO por defecto: cero conserva toda la dinamica. Uno llena el rango
    disponible; 0.6 gana presencia sin comprimir del todo la estructura.
    """
    channel_normalize_floor: float = 0.60
    """Minimo del pico de referencia para normalizar.

    Sin suelo, un pasaje casi silencioso se dividiria por un pico diminuto y
    encenderia la luz de golpe. 0.60 limita esa ganancia inicial a 1.67x.
    """
    channel_normalize_release: float = 120.0
    """Segundos de release exponencial del pico de referencia.

    El ataque es inmediato para que un pico nuevo nunca se sobreamplifique.
    A 12 s, la razon de brillo entre t=8..17 y t=20..24 de summer.wav es
    1.003: el contraste entre secciones queda en cero. A 120 s es 0.964. La
    referencia lenta no dice cual seccion "debe" ser mas apagada; evita que
    el seguidor nivele ambas hasta volverlas indistinguibles.
    """

    ceiling_channel: int | None = None
    """Que canal es la luz cenital, o None si no hay ninguna declarada.

    Una luz de techo llena el campo visual incluida la periferia, que es donde
    mas dispara la fotosensibilidad; una lateral es un acento localizado. La
    proteccion cuelga de la POSICION y no del look, porque cualquier look puede
    asignarse a cualquier canal.

    """
    ceiling_max_step: float = 0.03
    """Salto maximo de brillo por frame de render en el canal cenital.

    Por encima de ~0.03 a 50 fps el ojo lo lee como parpadeo; es el mismo
    numero que ya justifican `gentle_brightness` y `SustainEffect`.

    Medido sobre audio real, NINGUN look activo lo respeta por si solo: los
    maximos por frame van de 0.31 (`sustain`) a 0.65 (`wash`), y hasta
    `harmony` llega a 0.51. Solo `idle` cumple. Por eso el recorte no
    es una lista blanca de looks: se aplica siempre en el canal cenital.

    El test que sostenia esa cota barre la fase del beat con el audio
    congelado, asi que solo medi la componente del reloj; la envolvente del
    audio mueve el brillo tanto o mas.
    """
    ceiling_clamp: bool = True
    """Si recortar la pendiente en el canal cenital.

    A False la proteccion se desactiva entera. Existe para poder ver un look
    sin recortar a sabiendas, no como default: el modo de fallo silencioso
    seria una luz cenital destellando sin que nadie lo haya elegido.
    """

    downbeat_accent: float = 0.35
    """Cuanto mas brillante es el "1" del compas que los demas tiempos.

    A 0 todos los beats pesan igual, que es lo que hacia que el efecto
    pareciera sincronizado pero no musical."""
    onset_accent: float = 0.5
    """Golpe de brillo extra en los onsets fuera de tiempo, de 0 a 1.

    Es aditivo sobre la envolvente del beat: lo que aporta son los redobles,
    stabs y palmas que no caen en el pulso y que la luz se comia enteros."""
    onset_flash: float = 0.75
    """Cuanto blanquea el color el golpe, de 0 a 1.

    Es lo que de verdad hace visible un onset con una sola luz. Subir solo el
    brillo apenas se percibe: cerca de un beat la envolvente ya esta alta y el
    acento se satura sin cambiar nada. Un cambio de color se lee como un
    impacto distinto del pulso aunque el brillo apenas se mueva."""
    onset_decay: float = 0.13
    """Constante de caida del acento, en segundos. Por debajo de ~0.1 el
    destello dura 4 o 5 frames de render y pasa desapercibido."""

    harmony_min_tonality: float = 0.03
    """Por debajo no hay armonia fiable y el color viene del espectro.

    Medido sobre ocho temas, 0.08..0.20 no abria en cinco; 0.03..0.06 abre
    77-100% de los tonales y queda sobre el maximo 0.0228 de ruido rosa. Bajar
    a 0.025 rompe malugi: sube de 30% a 77% sin razon musical.
    """
    harmony_full_tonality: float = 0.06
    """A partir de aqui el color es armonia pura. Entre los dos se mezcla
    progresivamente: un corte seco produce un fogonazo al cruzarlo."""
    """Por debajo de esto no hay armonia que seguir (percusion, ruido) y el
    modo `harmony` cae a color espectral en vez de inventarse un tono."""
    harmony_saturation: float = 0.9
    harmony_beat_depth: float = 0.0
    """Cuanto modula el beat el brillo en `harmony`, de 0 a 1.

    Cero por defecto: brillo constante y solo cambia el color. Es la separacion
    limpia entre modos, `combo` lleva el ritmo y `harmony` la armonia. Cualquier
    bajada de brillo entre cambios de color se percibe como un apagado, no como
    parte de la musica.

    Subelo si lo quieres con pulso; la pendiente se acota sola."""
    harmony_max_step: float = 0.03
    """Cambio maximo de brillo entre frames de render.

    Acotar esto y no la profundidad es lo que hace que la sensacion sea la
    misma a cualquier tempo: la fase avanza (BPM/60)/fps por frame, asi que una
    profundidad comoda a 120 BPM parpadea a 174."""

    sustain_min: float = 0.55
    """Por debajo de esto no hay sostenido y el brillo lo lleva el beat.

    Medido sobre summer.wav, no sobre sintetico: durante todo el tramo
    sostenido el detector vive entre 0.63 y 0.99, o sea POR ENCIMA del 0.65
    provisional. Con 0.35/0.65 once de veintidos filas quedaban clavadas en
    mezcla 1.000 y la curva era una meseta sin relieve. Con 0.55/0.95 solo
    saturan dos y el recorrido queda entre 0.21 y 1.00, que es la gradacion
    que el modo necesita para no verse como un interruptor."""
    sustain_full: float = 0.95
    """A partir de aqui el brillo es continuo del todo. Entre los dos se mezcla
    progresivamente.

    0.95 y no 1.0 porque el maximo observado en material real es 0.988: un
    techo en 1.0 seria inalcanzable y el modo nunca llegaria a pleno."""

    sustain_min_tonality: float = 0.03
    """Puerta de tonalidad: por debajo, sostenido sin armonia no cuenta.

    Sin esta puerta una cama de ruido, unos aplausos o el hiss de un vinilo
    puntuan alto en sostenido y encienden el modo, que es justo lo que no se
    quiere: lo que se persigue son pads, cuerdas y organo, no cualquier
    textura quieta.

    En summer.wav, 0.03 abre mezcla en 60.1% del tiempo. El maximo medido sobre
    ruido de banda ancha es 0.0228 (ruido rosa, el peor de diez generaciones;
    la media es 0.005 y el maximo del ruido blanco 0.016). Se cita el MAXIMO y
    no la media porque es el maximo el que decide si se cruza la puerta. El
    margen es 1.3x y esta ajustado: bajarla a 0.020 dejaria pasar mezcla 0.19
    sobre ruido puro, y el ruido sostenido puntua `sustain` cerca de 1.0 por
    definicion, porque su envolvente es plana.

    AVISO: la tonalidad de summer.wav recorre 0.020..0.073, o sea que SE SOLAPA
    con ese maximo de ruido. Sobre material producido denso esta puerta no
    puede separar musica de ruido de banda ancha; solo cubre el caso claro.
    Ver tambien el limite conocido con ruido COLOREADO, que la cruza entero.

    Es distinto de `harmony_min_tonality`: alli se decide el color y aqui el
    brillo."""
    sustain_full_tonality: float = 0.045
    """A partir de aqui la puerta esta abierta del todo.

    Con el 0.08 provisional la puerta no saturaba nunca sobre material real y
    acababa siendo ELLA la que modulaba el brillo en vez del detector: medido
    sobre summer.wav, la mezcla resultante era literalmente la rampa de
    tonalidad, con el termino de sostenimiento clavado en 1.0 en catorce de
    veintidos filas. Con 0.045 la puerta satura durante el nucleo del tramo
    sostenido (t=8..14 s, tonalidad 0.045..0.073) y vuelve a ser lo que T0
    queria: un veto, no la senal principal."""

    sustain_max_step: float = 0.03
    """Cambio maximo de brillo entre frames de render en `sustain`.

    Arranca con el mismo 0.03 que `harmony_max_step` pero tiene nombre propio
    a proposito: alli acota el pulso del modo armonia y aqui el de
    sostenimiento. Afinar uno no debe mover el otro.

    A 120 BPM y 50 fps el limite es 0.03 / (pi * 0.04) = 0.2387, o sea que el
    brillo oscila 0.761-1.0 en sostenimiento pleno. A 76 BPM es 0.377
    (0.623-1.0) y a 174 BPM es 0.165 (0.835-1.0): acota la pendiente, no la
    profundidad. No es plano; "continuo" respira. Este parametro permite
    ajustar esa respiracion sin tocar `harmony`."""

    saturation_boost: float = 1.15
    """Las luces Hue lavan los colores; un poco de saturacion extra compensa."""


@dataclass
class OutputConfig:
    backend: str = "hue"
    url: str = "http://127.0.0.1:8123"
    lights: tuple[str, ...] = ()
    max_fps: float = 4.0
    guarded_lights: dict[str, str] = field(default_factory=dict)


@dataclass
class Config:
    audio: AudioConfig = field(default_factory=AudioConfig)
    analysis: AnalysisConfig = field(default_factory=AnalysisConfig)
    render: RenderConfig = field(default_factory=RenderConfig)
    effects: EffectsConfig = field(default_factory=EffectsConfig)
    output: OutputConfig = field(default_factory=OutputConfig)
    env_overrides: list[str] = field(default_factory=list)
    """Que se piso desde el entorno. Se muestra al arrancar para que no haya
    ajustes activos que uno no recuerde haber puesto."""


def _apply(obj: Any, data: dict | None) -> Any:
    if not data:
        return obj
    known = {f.name for f in fields(obj)}
    for key, value in data.items():
        if key not in known:
            raise ValueError(f"Clave desconocida en config.yaml: {key}")
        if key == "band_edges":
            value = tuple(tuple(float(x) for x in pair) for pair in value)
        elif key == "harmonics":
            value = tuple((int(m), float(w)) for m, w in value)
        elif key.endswith("_color"):
            value = tuple(float(x) for x in value)
        else:
            value = _a_tupla(value, getattr(obj, key, None))
        setattr(obj, key, value)
    if "channel_gain" in data and "channel_range" not in data:
        _migrar_channel_gain(obj, obj.channel_gain)
    return obj


def _migrar_channel_gain(destino: Any, gain: Any) -> bool:
    """Traduce la ganancia vieja a rangos `0..ganancia`. Dice si migro.

    Vive en una funcion y no en cada camino porque YAML y entorno ya se
    desincronizaron una vez con las tuplas: dos copias de esta regla volverian
    a dar comportamiento distinto segun por donde entre el mismo valor.
    """
    try:
        if isinstance(gain, tuple) and all(float(g) >= 0.0 for g in gain):
            destino.channel_range = tuple((0.0, float(g)) for g in gain)
            return True
    except (TypeError, ValueError):
        pass
    return False


def _a_tupla(valor: Any, referencia: Any) -> Any:
    """Convierte una lista del YAML en tupla, siguiendo la forma del default.

    Existe para no repetir el error que ya costo dos parches. Cada campo de
    tupla necesitaba su propio `elif` en DOS sitios —aqui y en los overrides de
    entorno—, y olvidar uno dejaba una lista donde el resto del codigo espera
    una tupla: comportamiento distinto segun el camino, YAML o entorno.

    Va como fallback DESPUES de los casos explicitos, no en su lugar: los que
    ya estaban siguen decidiendo, asi que ningun campo existente cambia de
    comportamiento. Solo alcanza a los que nadie caso a mano.

    El tipo de los elementos sale del propio default, que es la unica fuente
    fiable: los propios defaults declaran floats, cadenas y tuplas anidadas,
    y de ahi se deduce sin listarlos.
    """
    if not isinstance(referencia, tuple) or not isinstance(valor, list):
        return valor
    modelo = referencia[0] if referencia else None
    if isinstance(modelo, tuple):
        return tuple(_a_tupla(list(v) if isinstance(v, list) else v, modelo) for v in valor)
    # bool antes que int: bool es subclase de int y `int(True)` daria 1.
    for tipo in (bool, int, float, str):
        if isinstance(modelo, tipo):
            return tuple(tipo(v) for v in valor)
    return tuple(valor)


def _coerce(texto: str, actual: Any) -> Any:
    """Convierte el texto de la variable de entorno al tipo del campo."""
    if isinstance(actual, bool):
        return texto.strip().lower() in ("1", "true", "yes", "on", "si")
    if isinstance(actual, int):
        return int(texto)
    if isinstance(actual, float):
        return float(texto)
    if isinstance(actual, (tuple, list, dict)):
        return json.loads(texto)
    if texto.strip().lower() in ("none", "null", ""):
        return None
    if actual is None:
        # Campos opcionales (device_index, device_name): se prueba el tipo mas
        # restrictivo primero para no convertir un indice en cadena.
        for conv in (int, float):
            try:
                return conv(texto)
            except ValueError:
                continue
    return texto


def apply_env_overrides(cfg: Config, entorno: dict[str, str] | None = None) -> list[str]:
    """Pisa la configuracion con variables de entorno. Devuelve lo aplicado.

    Devolver la lista y no aplicarlas en silencio es deliberado: una variable
    con el nombre mal escrito que no hace nada es exactamente el tipo de fallo
    silencioso que cuesta horas de depuracion a ojo.
    """
    entorno = os.environ if entorno is None else entorno
    aplicados: list[str] = []
    vistos: set[tuple[str, str]] = set()
    secciones = {
        "AUDIO": cfg.audio,
        "ANALYSIS": cfg.analysis,
        "RENDER": cfg.render,
        "EFFECTS": cfg.effects,
        "OUTPUT": cfg.output,
    }
    for clave, valor in entorno.items():
        if not clave.startswith(ENV_PREFIX):
            continue
        resto = clave[len(ENV_PREFIX) :]
        seccion, _, campo = resto.partition("_")
        destino = secciones.get(seccion)
        if destino is None:
            raise ValueError(
                f"{clave}: seccion desconocida {seccion!r}. "
                f"Opciones: {', '.join(secciones)}"
            )
        nombre = campo.lower()
        conocidos = {f.name for f in fields(destino)}
        if nombre not in conocidos:
            # Sugerir el parecido mas cercano. Sin esto, una variable que quedo
            # en la sesion de una prueba anterior tumba CUALQUIER comando con un
            # mensaje que no dice como salir, y renombrar un campo convierte a
            # todo el que tuviera el viejo puesto en un usuario bloqueado.
            cerca = get_close_matches(nombre, sorted(conocidos), n=1, cutoff=0.6)
            pista = f" Quiza querias {cerca[0]!r}." if cerca else ""
            raise ValueError(
                f"{clave}: {seccion.lower()} no tiene el campo {nombre!r}.{pista}"
                f" Para quitarla: set {clave}= (Windows) o unset {clave} (shell)."
            )
        actual = getattr(destino, nombre)
        convertido = _coerce(valor, actual)
        convertido = _a_tupla(convertido, actual)
        setattr(destino, nombre, convertido)
        vistos.add((seccion, nombre))
        aplicados.append(f"{seccion.lower()}.{nombre} = {valor}")

    # La misma migracion que hace el YAML. Sin esto la variable se aceptaba, se
    # anunciaba como aplicada y no movia un solo pixel: el fallo silencioso que
    # esta funcion existe para evitar, y encima con el resultado dependiendo de
    # por que camino entro el valor.
    migrable = (
        ("EFFECTS", "channel_gain") in vistos
        and ("EFFECTS", "channel_range") not in vistos
    )
    if migrable and _migrar_channel_gain(cfg.effects, cfg.effects.channel_gain):
        aplicados.append(
            f"effects.channel_range = {cfg.effects.channel_range} "
            "(migrado de channel_gain)"
        )
    if ("RENDER", "latency_compensation_ms") in vistos and ("RENDER", "latency_by_device_ms") not in vistos:
        cfg.render.latency_by_device_ms = {}
    return sorted(aplicados)


def load_config(path: Path | str | None = None) -> Config:
    path = Path(path) if path else DEFAULT_CONFIG_PATH
    cfg = Config()
    if path.exists():
        with path.open("r", encoding="utf-8") as fh:
            data = yaml.safe_load(fh) or {}
        _apply(cfg.audio, data.get("audio"))
        _apply(cfg.analysis, data.get("analysis"))
        _apply(cfg.render, data.get("render"))
        _apply(cfg.effects, data.get("effects"))
        _apply(cfg.output, data.get("output"))
    cfg.env_overrides = apply_env_overrides(cfg)
    if cfg.output.backend not in ("hue", "zha"):
        raise ValueError("output.backend debe ser hue o zha.")
    lights = cfg.output.lights
    if not isinstance(lights, tuple) or not all(
        isinstance(e, str) and re.fullmatch(r"light\.[a-z0-9_]+|(?:[0-9a-f]{2}:){7}[0-9a-f]{2}", e)
        for e in lights
    ) or len(set(lights)) != len(lights):
        raise ValueError("output.lights debe listar entidades light.* o direcciones Zigbee en minúsculas sin repetir.")
    guards = cfg.output.guarded_lights
    if not isinstance(guards, dict) or not all(
        isinstance(ieee, str) and re.fullmatch(r"(?:[0-9a-f]{2}:){7}[0-9a-f]{2}", ieee)
        and isinstance(entity, str) and re.fullmatch(r"light\.[a-z0-9_]+", entity)
        for ieee, entity in guards.items()
    ) or len(set(guards.values())) != len(guards):
        raise ValueError("output.guarded_lights debe asociar cada dirección Zigbee a una luz protegida distinta.")
    if type(cfg.output.max_fps) not in (int, float) or not 0 < cfg.output.max_fps <= 50:
        raise ValueError("output.max_fps debe ser mayor que cero y como máximo 50.")
    return cfg


@dataclass(frozen=True)
class HueCredentials:
    bridge_ip: str
    username: str
    clientkey: str
    entertainment_area_id: str | None = None


def load_hue_credentials(path: Path | str | None = None) -> HueCredentials:
    path = Path(path) if path else DEFAULT_HUE_CONFIG_PATH
    if not path.exists():
        raise FileNotFoundError(
            f"No existe {path}. Ejecuta 'python run.py register' con el boton "
            "del bridge presionado para generarlo."
        )
    with path.open("r", encoding="utf-8") as fh:
        data = json.load(fh)
    missing = {"bridge_ip", "username", "clientkey"} - data.keys()
    if missing:
        raise ValueError(f"Faltan claves en {path}: {sorted(missing)}")
    return HueCredentials(
        bridge_ip=data["bridge_ip"],
        username=data["username"],
        clientkey=data["clientkey"],
        entertainment_area_id=data.get("entertainment_area_id"),
    )
