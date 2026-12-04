# Hue BPM Sync

Sincronizador de luces con el audio de Windows. El motor en la Raspberry Pi
detecta el tempo, predice el próximo pulso y calcula el color de cada canal. Admite Hue
Entertainment y focos emparejados al SONOFF mediante Home Assistant y ZHA.

## Salida por el SONOFF de esta PC

`config.yaml` selecciona `output.backend: zha`. El canal 0 controla `moon`
por su dirección Zigbee. El canal 1 controla `light.third_reality_inc_3rpl01084z`.
Ambos siguen el mismo pulso en modo `combo`. Para moon, `output.guarded_lights`
envía los efectos a `light.moon`, una luz de plantilla de Home Assistant que
comprueba la presencia del R3 antes de cada encendido o cambio de color/brillo.
La entidad ZHA física es `light.moon_radio`. La definición de la plantilla está en
[deploy/moon_presencia.yaml](deploy/moon_presencia.yaml).
ZHA mantiene el control del puerto USB en WSL.

1. Ejecuta `.\.venv\Scripts\python.exe run.py zha-lights` para ver las luces
   registradas. En el primer inicio, pega el token en la consola y pulsa Enter.
   La entrada está oculta. Tras validarlo, la aplicación lo guarda en el
   Administrador de credenciales de Windows para esta instancia de Home Assistant.
   Puedes crearlo en **Perfil → Seguridad → Tokens de acceso
   de larga duración**. También puedes proporcionar `HA_TOKEN` en el entorno
   del proceso. La consulta del inventario utiliza la API de plantillas.
2. Ejecuta `sincronizar.bat`. La aplicación comprueba que ambas luces estén
   disponibles y admitan color antes de enviar el primer efecto.

Si Home Assistant tarda en responder o ZHA está arrancando, el lanzador vuelve
a consultar las luces tras 2, 5 y 10 segundos. Abre SSH cuando están listas
todas las salidas configuradas, incluida la plantilla protegida de Moon.
Si los intentos se agotan, muestra la causa y termina.

En Windows, la reconexión del coordinador a WSL es opcional. Se configura por
equipo en `%LOCALAPPDATA%\Hue BPM Sync\coordinador.json`. El archivo contiene
`url` (la URL local de Home Assistant), `entry_id` (el ID de la entrada ZHA) e
`instance_id` (el `InstanceId` exacto del SONOFF mostrado por `usbipd state`).
Cuando esa entrada está en `setup_retry`, el lanzador puede conectar una vez
el dispositivo registrado si sigue compartido y libre. Después solicita a
Home Assistant que recargue esa entrada y vuelve a validar ambas luces.

El render evalúa ambos canales a 50 Hz. Cada foco tiene una conexión a Home
Assistant y admite una petición en curso. Si un foco tarda en responder, el
otro sigue recibiendo pulsos. Al recuperarse, el foco recibe el brillo y color
vigentes. La consola identifica qué entidad tuvo el fallo y cuándo se recuperó.
La cadencia efectiva depende de la lámpara y de ZHA. En `combo`, el pico
de brillo es inmediato y el color puede fundirse hasta 200 ms entre pulsos.
Con `combo_offbeat_flashes: false`, el reloj marca los destellos mientras
tiene pulso y los ataques del audio toman el relevo al perderlo. Cada entidad
admite una sola sesión de salida. El perfil JBL Charge 6 anticipa los pulsos
100 ms para compensar el tiempo observado entre la orden y la publicación del
brillo en Home Assistant. [Mediciones de los dos focos](docs/mediciones-destellos-zha.md)
Los focos conservan el último color al salir. Para utilizar el
Bridge con focos que sigan emparejados allí, selecciona `output.backend: hue`.

## Motor y catálogo en la Raspberry Pi

Al abrir `sincronizar.bat`, el lanzador intenta iniciar el motor en la Pi por SSH.
Si la conexión falla, el motor remoto no arranca o termina con error, el lanzador inicia el
motor en Windows automáticamente. En ese modo estima el pulso a partir del
audio del JBL y controla los mismos focos, sin consultar el catálogo de la Pi.
La consola indica qué equipo está ejecutando el motor.
Windows envía el audio mono del JBL y la posición del reproductor por esa
conexión. La Pi analiza el audio, calcula ambos canales y devuelve los
colores a Windows, que los entrega a Home Assistant. Las credenciales y
el coordinador SONOFF siguen en el equipo donde está Home Assistant.
Ctrl+C cierra la sesión y el proceso remoto.

Al cambiar de canción, la Pi busca esa edición por artista, título, álbum y duración en
`~/.local/share/hue-sync/beats/catalogo.sqlite3`, recupera los mapas anteriores
en JSON y consulta a los proveedores cuando necesita datos nuevos. El BPM orienta el detector
de tempo. Si la edición tiene marcas de pulso, el motor las contrasta con los
ataques del audio antes de usarlas para los destellos.

El alias SSH predeterminado es `bodas`. Para usar otra Pi, configura
`HUE_SYNC_PI_HOST` con su alias. La conexión requiere una clave SSH autorizada
y una clave del servidor ya verificada. La Pi necesita Python 3.11 o superior
con `numpy`, `PyYAML` y `requests`. Para instalar o actualizar el motor desde
este repositorio, ejecuta `python deploy/install_pi_catalog.py --engine`.

Puedes probar la selección del motor, la captura, el análisis
y el render con `sincronizar.bat --dry-run --duration 20`. Las letras y ajustes
de Lyrica se guardan en su propia biblioteca de la Pi.

## Estado

| Fase | Contenido | Estado |
|------|-----------|--------|
| 1 | Captura WASAPI + ODF + tempo + PLL + monitor | **hecho** |
| 2a | Registro y CLIP v2 (credenciales, entertainment areas) | **hecho y verificado** |
| 2b | DTLS-PSK + HueStream (el streaming en si) | **hecho y verificado** |
| 3 | Efectos y loop de sincronizacion | **hecho** |
| 3b | Calibrar la compensacion de latencia contra la luz real | pendiente |
| 4 | Reconexion, idle, watchdog | **hecho** (sin probar cortes reales) |

## Instalacion

Requiere **Python 3.11 o superior**. No hay extensiones nativas en el camino
critico, asi que no depende de que nadie publique wheels.

```powershell
py -3.11 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
```

## Uso

```powershell
# Valida el detector contra ground truth sintetico. No necesita audio ni luces.
.\.venv\Scripts\python.exe run.py selftest

# Lista los dispositivos loopback WASAPI.
.\.venv\Scripts\python.exe run.py devices

# BPM y beats en vivo desde lo que este sonando.
.\.venv\Scripts\python.exe run.py monitor

# Graba el audio del sistema, para afinar contra material real y repetible.
.\.venv\Scripts\python.exe run.py record summer.wav --seconds 25

# Analiza un WAV y explica por que eligio ese tempo.
.\.venv\Scripts\python.exe run.py analyze summer.wav --bpm 128
```

### Lo principal

En Windows, haz doble clic en `sincronizar.bat` para iniciar la sincronización.
Ambas luces usan `combo` con el rango de brillo completo (0–100 %).
Para detenerla, pulsa `Ctrl+C` en la ventana.

```powershell
# Luces sincronizadas con lo que suene en el PC.
.\.venv\Scripts\python.exe run.py sync

# Igual pero sin bridge, para ver el efecto en consola.
.\.venv\Scripts\python.exe run.py sync --dry-run --mode spectrum
```

Modos: `combo` (por defecto), `harmony`, `spectrum`, `sustain`, `wash`, `idle`.
Que hace cada uno, de que senal vive y **cuando decepciona**, en
[`docs/modos-actuales.md`](docs/modos-actuales.md).

`bars` y `beat_flash` se retiraron por redundantes: medidos sobre audio real,
`bars` salia identico a `combo` en el 81.1% de los frames de `summer.wav` —sin
enganche de compas cae al mismo color espectral— y `beat_flash` correlacionaba
0.999 con `bars` en brillo. El seguimiento de compas NO desaparece: sigue
alimentando `downbeat_accent`, que acentua el "1" en todos los looks con pulso.

`wash` conserva un color fijo (`idle_color`) y modula su brillo con la energia
del audio; sirve para un techo que llena el cuarto, pero su pendiente depende
del recorte cenital.

### Afinar sin editar ficheros

Cualquier valor de `config.yaml` se puede pisar con una variable de entorno,
con el patron `HUEBPM_<SECCION>_<CAMPO>`:

```powershell
$env:HUEBPM_EFFECTS_ONSET_ACCENT = "0.5"
$env:HUEBPM_ANALYSIS_ONSET_DELTA = "4.5"
.\.venv\Scripts\python.exe run.py sync
```

`sync` imprime al arrancar lo que viene del entorno. Es a proposito: un ajuste
que crees activo y no lo esta, o uno que sigue puesto de una prueba de hace un
rato, cuesta horas. Y un nombre mal escrito **falla en voz alta** en vez de
ignorarse.

### Bridge (una sola vez)

```powershell
# Pulsa el boton redondo del bridge justo despues de lanzarlo.
.\.venv\Scripts\python.exe run.py register --ip 192.168.1.50

# Lista las entertainment areas de un bridge ya registrado.
.\.venv\Scripts\python.exe run.py areas

# Streaming real a las luces: barrido de color y flashes.
.\.venv\Scripts\python.exe run.py huetest --seconds 12
```

`register` escribe `hue_config.json` con `bridge_ip`, `username` y `clientkey`,
verifica las credenciales leyendo las entertainment areas y guarda el id del
area si solo hay una. Ese fichero esta en `.gitignore` y es el unico sitio
donde viven las credenciales: no hay ninguna hardcodeada en el codigo.

El `clientkey` es la PSK del handshake DTLS. Solo se emite si se pide
`generateclientkey` en el registro, y sin el no hay Entertainment API — de ahi
que reutilizar un `username` viejo de la API v1 no sirva.

Si se queda en `SILENCIO` con `frames 0`, el dispositivo por defecto no es
donde suena la musica (pasa con dispositivos virtuales tipo Steam o Discord).
Mira `run.py devices` y fija el nombre en `config.yaml`:

```yaml
audio:
  device_name: "JBL Charge 6"
```

Por nombre y no por indice a proposito: **los indices de WASAPI se renumeran**
en cuanto conectas o desconectas cualquier dispositivo de audio, asi que un
indice fijado en la configuracion deja de valer al enchufar unos auriculares.

## Arquitectura

```
audio/     capture.py      loopback WASAPI -> ring buffer (hilo de PortAudio)
           ringbuffer.py   buffer circular con contador global de muestras

analysis/  odf.py          STFT -> flujo espectral + energia por bandas
           tempo.py        autocorrelacion -> BPM y fase
           beatclock.py    PLL de fase, prediccion del proximo beat
           downbeat.py     histograma de energia -> cual beat es el "1"
           chroma.py       12 clases de altura -> color por armonia
           onsets.py       peak-picking -> golpes fuera del pulso
           bands.py        normalizacion adaptativa graves/medios/agudos

hue/       rest.py         CLIP v2: registro, areas, start/stop de la sesion
           backends.py     DTLS-PSK + serializacion HueStream
           client.py       sesion completa, keepalive y reconexion

effects/   base.py         RenderContext, envolvente del beat, mezcla de color
           modes.py        combo | harmony | spectrum | sustain | wash | idle

engine.py                  orquestador: audio -> AudioState publicado
state.py                   estado compartido, publicado por swap atomico
timing.py                  temporizacion sub-ms en Windows
config.py                  config.yaml + hue_config.json
```

Tres hilos:

1. **Callback de WASAPI** — hace downmix a mono y escribe al ring buffer. Nada
   mas: cualquier analisis aqui hace que PortAudio suelte bloques.
2. **Analisis** — drena el buffer, calcula ODF a ~188 fps, estima tempo a 2 Hz,
   actualiza el PLL.
3. **Render** — corre a 50 Hz, consulta el reloj, evalua el efecto y emite el
   paquete HueStream.

## Documentos de analisis

Los umbrales de `config.yaml` no estan elegidos a ojo: cada uno sale de una
medicion sobre ocho WAV de 25 s que cubren techno, hard dance, pop EDM, rap,
reggaeton, trap, house y pop de los 80. Esas mediciones estan en
[`docs/`](docs/README.md), y se conservan porque un numero sin su medicion es
indistinguible de uno inventado.

| Documento | Que responde |
|---|---|
| [`modos-actuales.md`](docs/modos-actuales.md) | Que hace cada look, de que senal vive y cuando decepciona |
| [`capa-de-salida.md`](docs/capa-de-salida.md) | Como se calcula el brillo por canal, y por que los numeros no se comportan como parecen |
| [`senales-disponibles.md`](docs/senales-disponibles.md) | Que pide un diseno ambicioso, que existe, que cuesta y que es imposible |
| [`taxonomia-looks.md`](docs/taxonomia-looks.md) | Los tres ejes (color / brillo / enganche), solapes y huecos |
| [`modos-redundantes.md`](docs/modos-redundantes.md) | Matrices de distancia RGB: que looks son la misma luz con otro nombre |
| [`coordinacion-dos-focos.md`](docs/coordinacion-dos-focos.md) | Matriz de pares de looks: consistente, redundante o conflictivo |
| [`compas-factibilidad.md`](docs/compas-factibilidad.md) | Si vale la pena otro detector de compas con estas senales |
| [`dos-luces.md`](docs/dos-luces.md) | Analisis de diseno previo a la capa de composicion |

`docs/README.md` dice cuales describen el estado actual y cuales se conservan
solo como evidencia de una decision ya tomada.

## Por que un PLL y no deteccion reactiva

El Hue Sync oficial reacciona: detecta energia y responde. Eso impone un suelo
de latencia igual a la suma de captura + analisis + red + Zigbee.

Aqui el `BeatClock` es un oscilador de fase de rodadura libre que se corrige
contra las estimaciones del tracker. Eso permite preguntar en cualquier
instante:

```python
clock.time_to_next_beat(now)   # segundos hasta el proximo beat
clock.phase(now)               # posicion dentro del beat, 0..1
```

Como el proximo beat se conoce *antes* de que ocurra, el comando puede emitirse
por adelantado (`render.latency_compensation_ms`) y llegar a la luz justo a
tiempo. Un sistema reactivo no puede hacer esto por construccion.

## Resultados del self-test

Sobre patrones sinteticos de 30 s con ground truth exacto. El error es la
distancia entre el beat predicho y el beat real:

| caso | real | detectado | error medio | p90 |
|------|------|-----------|-------------|-----|
| house 128 | 128.0 | 127.9 | 4.0 ms | 5.3 ms |
| hip-hop 90 | 90.0 | 90.0 | 5.5 ms | 5.5 ms |
| dnb 174 | 174.0 | 173.7 | 1.0 ms | 1.7 ms |
| balada 76 | 76.0 | 152.0 (x2) | 7.8 ms | 8.9 ms |
| 128 + jitter 8 ms | 128.0 | 128.2 | 12.3 ms | 24.7 ms |
| 128 + ruido | 128.0 | 127.9 | 1.6 ms | 2.6 ms |
| 100 + jitter + ruido | 100.0 | 99.9 | 6.2 ms | 12.7 ms |

Enganche en ~3 s.

### Validacion con musica real

Calvin Harris — *Summer* (128 BPM real), capturado por loopback:

- **128.0 detectado**, estable desde los 3.0 s y sin oscilar en todo el tramo.
- En la tabla de candidatos el correcto gana 0.855 contra 0.371 del segundo:
  no esta cerca de dudar.
- Confianza entre 0.29 y 1.00 segun el pasaje. El z del pico sobre el fondo de
  la curva es ~8-19 en musica real, contra ~46 en el self-test sintetico. De
  ahi salen `salience_scale`, `min_confidence` y `full_confidence`, que estan
  calibrados contra esta grabacion y no contra el self-test.

Sobre los primeros segundos: en la intro el detector lee 88 BPM, no 128. No es
un fallo — ese tramo tiene otro pulso percibido, y analizando desde `--start 8`
engancha a 128 en 3 s. Sirve de recordatorio de que el self-test sintetico no
sustituye a `record` + `analyze` sobre material real.

Sobre el caso de la balada: engancha a la octava (152 en vez de 76). Para luces
eso sigue viendose sincronizado, porque un flash de cada dos cae en el pulso.
Lo que si arruina el efecto es una relacion no entera, y el self-test
distingue los dos casos explicitamente.

## Notas de implementacion no obvias

Cosas que costaron encontrar y conviene no deshacer sin medir:

- **Autocorrelacion sesgada, no insesgada.** Dividir por el solape de cada lag
  infla los lags largos y hace que el refuerzo armonico premie tempos falsos.
- **Armonicos muestreados en un entorno, no en el bin exacto.** El periodo real
  casi nunca cae en un lag entero; muestrear en `k*lag` falla el pico por
  redondeo y el error crece con `k`. Esto solo hacia que un tema a 174 BPM se
  detectara como 116.
- **La ventana de la media movil debe cubrir varios beats.** Con 0.35 s (~65
  frames) actuaba como un notch justo en la frecuencia del pulso a 174 BPM.
- **ODF de graves para el tempo.** Los hi-hats marcan corcheas y llevan al
  detector a la octava de arriba; bombo y caja marcan el pulso real.
- **El compas se mide con energia cruda de graves, no con la ODF.** La ODF
  esta log-comprimida (`log1p(1000*|X|)`), que es justo lo que la hace
  invariante al volumen y permite seguir el tempo con la musica bajita. Esa
  misma compresion aplasta la diferencia entre un bombo normal y uno acentuado.
  Y se toma el **pico** de la banda, no la suma: el acento es un transitorio y
  sumarlo sobre el beat entero lo diluye entre el bajo sostenido.
- **La confianza es un z-score robusto, no la autocorrelacion cruda.** La
  correlacion absoluta depende del material: un click sintetico da 0.8 y una
  pista producida da 0.3 con el pulso igual de claro, porque el sidechain y la
  reverb llenan la ODF. Lo comparable es cuanto sobresale el pico sobre el
  fondo de la curva.
- **`timeBeginPeriod(1)` en Windows.** Sin eso `time.sleep` tiene granularidad
  de ~15.6 ms y un loop a 50 Hz es imposible. Con eso, el jitter medido es de
  0.00 ms de media y 0.35 ms de maximo.

## Por que hay dos backends DTLS

Medido contra el bridge real (BSB002, firmware 1.78.0):

| backend | resultado |
|---------|-----------|
| `pure` (por defecto) | 600 paquetes, 0 fallos, 50.0 Hz |
| `mbedtls` | el bridge nunca responde al ClientHello |

La causa esta en una linea del log del backend que funciona:

    DTLS handshake ServerHello timeout, resending cookie ClientHello

El bridge exige el intercambio de cookie de DTLS (`HelloVerifyRequest`) y el
primer flight se pierde. El backend puro-python reenvia el ClientHello con la
cookie; python-mbedtls, a traves de su envoltorio de socket, no retransmite
nunca, asi que el handshake muere en silencio. El sintoma —cero respuesta— es
identico al de un bridge caido, y por eso costo tanto encontrarlo.

Descartados por el camino, todos por medicion: formato del paquete (verificado
byte a byte), secuencia de arranque (cuatro variantes), cifrado y version DTLS
(los 48 cifrados PSK y DTLS 1.0-1.2), interfaz de salida, firewall de Windows
(DNS por UDP funciona desde el mismo proceso), Hue Sync compitiendo, area
concreta corrupta y reinicio del bridge.

Leccion de esa caza, por si vuelve a pasar algo parecido: durante la
depuracion se valido el cliente mbedtls contra un servidor DTLS local y pasaba
sin problema. No demostraba nada util, porque usaba python-mbedtls en los dos
extremos y ninguno exigia cookie. Una prueba de loopback comprueba coherencia
interna, no interoperabilidad.

Conviene tener Hue Sync cerrado al probar: compite por la misma entertainment
area.

Cuando vuelva a conectar, queda calibrar `render.latency_compensation_ms`
contra las luces reales. Los 120 ms actuales son una estimacion, no una medida.

## Los efectos

`combo`, el modo por defecto, separa las dos dimensiones a proposito: **el
color dice que suena** (mezcla de graves/medios/agudos) y **el brillo dice
cuando** (envolvente del beat). Juntarlas produce un estrobo; separarlas se lee
como musica.

`spectrum` no mezcla bandas: **elige** uno de tres colores fuertes —rojo,
magenta y azul— segun donde caiga el peso del espectro. Promediar graves,
medios y agudos por peso da marron mucho mas a menudo que rojo, porque tres
colores sumados tiran al gris. Los tres son vecinos en el circulo de matiz
(0deg, 320deg, 240deg), asi que cada cambio recorre la rueda por el lado
purpura en vez de saltar al azar.

Elegir exige decidir cuando cambiar, y eso son tres medidas. El centroide de
bandas no recorre 0..1: sobre los ocho WAV vive entre 0.398 y 0.576 (p10-p90),
asi que los bordes son los terciles reales y no una reja uniforme, que dejaria
la luz clavada en el color central. Cuantizar sin mas da 12.1 cambios de color
por segundo, o sea un estrobo; el suavizado (0.15 s), la histeresis (0.002) y
la permanencia minima (0.5 s) lo dejan en 1.47 cambios/s de media.

El numero de colores no es solo estetica: decide cuanto se ven los extremos.
Con cinco escalones, el primero y el ultimo se repartian el 21% del tiempo y
el 79% se lo comian los tres del medio, asi que un color debil en el centro
—el ambar se lee casi como una lampara normal, el cian sale palido— ocupaba
la pantalla mas que los fuertes. Con tres escalones los extremos suben al 58%.

Los bordes son fijos y no se adaptan al tema a proposito: adaptarlos reparte el
tiempo en partes iguales y con eso borra el genero. Con bordes fijos, kobosil
(hard techno) pasa el 74.6% del tiempo en rojo y calvin (house) el 45.4% en
azul. Esa diferencia es informacion, no un defecto; el precio es que un tema
muy concentrado cambia poco: kobosil baja a 0.41 cambios/s, un color cada
2.5 s, frente a 1.8 en billie.

La capa de composicion asigna un look real por canal con `channel_modes` y
aplica despues cuatro controles de salida en el mismo orden de insercion del
bridge: `channel_range`, `channel_saturation`, `channel_hue_shift` y
`channel_normalize`. El rango separa suelo y techo de brillo, la saturacion y
el hue dan una paleta propia a cada foco, y la normalizacion es un escalar
0..1 para no elegir entre apagado y compresion total. Asi la pared puede llevar
`combo` con rango 0.25..1.0 y el techo `harmony` con 0.45..1.0, sin asumir una
geometria ni un numero de luces. `--mode X` conserva X como look en todos los
canales; los controles fisicos por canal siguen aplicandose.

**Los cuatro arrancan neutros.** De fabrica no modifican nada: el rango es
`0.0..1.0`, la saturacion `1.0`, el hue `0.0` y la normalizacion `0.0`, asi que
lo que llega a la luz es exactamente lo que dio el look. Es deliberado. Estos
controles describen un montaje fisico concreto —que luz llena la periferia,
cual es un acento localizado— y eso solo lo sabe quien mira las luces; un
default heredado de otro cuarto se lee como si el look fuera raro. Tambien
`ceiling_channel` arranca en `null` por lo mismo.

Sobre una paleta de colores puros como la de `spectrum` esto importa mas de lo
que parece: con `channel_saturation: 0.85` y `channel_hue_shift: 0.08` el rojo
puro sale `(1.00, 0.56, 0.15)`, o sea naranja. Los controles se disenaron para
mezclas continuas, no para colores elegidos.

El seguidor de pico de `channel_normalize` sube en un frame y baja en 120 s,
con suelo 0.60. El suelo limita la ganancia inicial a 1.67x; el release evita
que el seguidor nivele secciones hasta volverlas iguales. En summer.wav, la
razon t=8..17 / t=20..24 es 1.003 con release de 12 s y 0.964 con 120 s.

Levantar el suelo con `channel_range` tiene un precio explicito: reduce la
dinamica relativa. El CV de summer pasa de 0.526 crudo a 0.219 con rango;
`channel_normalize` queda en 0.221, asi que no es quien comprime. A cambio,
la normalizacion recupera recorrido absoluto de 0.241 a 0.348, por encima de
0.321 crudo.

El canal que declares como `ceiling_channel` se recorta en la salida a
`ceiling_max_step` de brillo por frame, preservando el matiz RGB. Arranca en
`null`, o sea sin ninguna luz protegida: si tienes una lampara que llena la
periferia, declararla es lo primero que deberias configurar. El orden es
fijo: efecto, rango, saturacion, hue, normalizacion y recorte. Ningun look
activo respeta 0.03 por si solo sobre audio real; el techo se protege aunque
su look cambie y el recorte queda ultimo para que ninguna normalizacion vuelva
a ampliar un salto ya limitado. La memoria conserva el RGB de `idle` al salir
del silencio y tambien permite apagar negro paso a paso: negro no se puede
reescalar, asi que se atenúa el ultimo color hasta cero. Pon
`ceiling_clamp: false` solo para inspeccionar a sabiendas el destello sin
recortar.

La envolvente se calcula de la *fase* del beat, no de eventos "hubo un beat".
Por eso puede subir el brillo durante la fraccion `beat_attack` ANTERIOR al
golpe. Combinado con `latency_compensation_ms`, el comando sale del PC antes
del beat y la luz enciende justo en el.

Cuando el detector confirma el primer tiempo, `downbeat_accent` modula la
envolvente. En `combo` con `combo_full_peak` activo, los cuatro pulsos alcanzan
el máximo y el primero lo sostiene más tiempo.

`sustain` es un modo nuevo y no cambia `combo`: solo deja el destello por beat
cuando coinciden una envolvente estable y contenido tonal. El detector mide el
CV de energia RMS cruda durante 2.5 s; entre 0.20 y 0.43 lo convierte en un
nivel continuo. La puerta tonal va de 0.03 a 0.08: en `summer.wav` activa la
mezcla el 65.1% del tiempo, mientras ruido blanco llega como maximo a 0.013 y queda fuera. En
`billie.wav` sigue apagado porque su CV entero queda por encima de 0.43, que es
la respuesta correcta para un tema seco y percusivo. El CV aun puede confundir
compresion con textura; es un riesgo conocido que hay que comprobar con luces
reales.

Cuando no hay evidencia suficiente de donde cae el compas, los efectos degradan
a tratar todos los beats por igual. Acentuar un tiempo al azar se ve peor que
no acentuar ninguno.

Un efecto es una funcion pura de `RenderContext` a colores: no guarda estado,
no sabe de audio ni de DTLS. Anadir un modo es anadir una clase a
`effects/modes.py`.

## Onsets fuera del pulso

La ODF ya veia los redobles, stabs y palmas a contratiempo, pero solo se usaba
para estimar el tempo, o sea que todo lo no periodico se descartaba. El
detector de onsets los lee y anade un golpe de brillo sobre la envolvente del
beat.

Solo cuentan los que **no** caen en el pulso: los que si, ya los cubre la
envolvente, y acentuarlos otra vez duplica el mismo destello.

Medido con ground truth de impulsos en instantes exactos:

| caso | aciertos | falsos positivos |
|------|----------|------------------|
| golpes regulares | 100% | 0% |
| golpes irregulares | 100% | 0% |
| irregulares + ruido blanco | 100% | 0% |

Sobre musica real detecta 3.7 golpes/s en un patron con hi-hats en corcheas a
117 BPM, contra los 3.9 teoricos.

El umbral es el parametro que gobierna los falsos positivos: a 1.0 el ruido
blanco dispara tres veces mas golpes que los que hay, a 3.5 ninguno.

**El acento cambia el color, no solo el brillo.** Con una sola luz el brillo es
un canal pobre para senalar un golpe: cerca de un beat la envolvente ya esta
arriba y sumar acento se satura sin que se note nada. Blanqueando el color
momentaneamente el golpe se lee como un impacto distinto del pulso. Medido
sobre musica real, el acento esta activo el 42% del tiempo y en esos instantes
el color se desplaza 0.158 de media en distancia RGB y el brillo sube un 71%.

**El acento se evalua sin compensacion de latencia**, al reves que todo lo
demas. El beat se predice; un golpe suelto no se puede predecir, cuando se
detecta ya ocurrio. Mirandolo en el futuro llegaria ya apagado: con 130 ms de
caida y 120 ms de compensacion se perderia mas de la mitad del golpe antes de
mostrarlo.

## Que rinde el modo `harmony`

El color deja de responder al timbre de la mezcla y responde a que notas
suenan. Medido:

| material | tonalidad detectada |
|----------|---------------------|
| acordes sintetizados | 0.20 - 0.41 |
| musica real (mezcla completa) | 0.04 - 0.05 |
| ruido blanco | 0.008 |

Identifica las 12 notas sueltas y todas las notas de triadas, septimas y
quintas, con armonicos incluidos. Volver al mismo acorde devuelve el mismo
color.

El brillo se comporta distinto que en los demas modos, y hicieron falta dos
cambios para que el modo sirva de algo en la practica:

**Menos profundidad.** Con la misma pulsacion que `combo` el parpadeo domina la
percepcion y el color pasa desapercibido, asi que ambos modos se ven identicos
aunque el color sea distinto.

**Envolvente sinusoidal en vez de pico.** Bajar la profundidad no basta: los
flancos agudos de la envolvente normal se siguen leyendo como destellos. Medido
a 120 BPM y 50 fps, el brillo saltaba 0.150 por frame con la envolvente de pico
y 0.031 con el coseno, y eso con MAS rango de brillo. Lo que importa es la
forma, no la profundidad.

**Brillo constante por defecto, y pendiente acotada por tempo.** Ni siquiera el
coseno suave acaba de funcionar: cualquier bajada entre cambios de color se
percibe como un apagado en vez de como parte de la musica, asi que
`harmony_beat_depth` viene a cero y solo cambia el color. Si se le sube, la
profundidad se recorta sola para que el salto por frame no pase de
`harmony_max_step`. Hace falta porque la fase avanza (BPM/60)/fps por frame:
un ajuste comodo a 120 BPM parpadea a 174.

**La puerta armonica abre donde hay contenido tonal producido, no solo en una
progresion limpia.** En ocho temas reales, 0.08/0.20 quedaba cerrada en cinco:
`harmony` era `spectrum` con otro nombre. La rampa 0.03/0.06 abre 77-100% de
los temas tonales y sigue por encima del maximo 0.0228 del ruido rosa; hard
techno y reggaeton solo la abren 21%. Bajar a 0.025 hace que malugi salte de
30% a 77% sin razon musical, asi que 0.03 es el borde medido.

Antes de dar con eso se probaron dos cosas que **no** funcionan, anotadas para
que nadie las repita. Cuantizar a la clase de altura dominante con histeresis,
que es lo que arreglo el compas: en una triada las tres notas pesan casi igual
y el maximo es una moneda al aire, asi que sobre una progresion con 3 cambios
reales la clase dominante cambiaba 11 veces. Y suavizar fuerte el color, que
cuesta precision sin comprar estabilidad: volver al mismo acorde daba un color
desviado 0.24 en el circulo contra 0.09 sin suavizado.

**En mezcla completa la ganancia de estabilidad de color es modesta.** El color resulta un 15% mas
estable que el espectral (0.016 contra 0.019 de movimiento por frame), no el
salto que sugiere la prueba sintetica. La bateria reparte energia por las 12
clases y aplana el chroma, asi que la tonalidad de una mezcla real queda mucho
mas cerca del ruido que de un acorde limpio. Donde de verdad luce es en
material tonal y poco denso.

Coste: 1.4% de un nucleo sobre lo que ya habia.

## Limites del seguimiento de compas

El detector compara el ataque de graves alrededor de cada pulso a lo largo de
compases completos. Con la configuración de cuatro tiempos, exige ocho pulsos
de evidencia antes de publicar una posición. Si el bombo cae igual de fuerte
en el primero y el tercero, puede seguir el pulso y dejar el compás sin marcar.
La consola muestra `?` cuando hay estructura y empatan varios tiempos fuertes.
En música con bajo sincopado o poco contraste entre los golpes, la cobertura
del primer tiempo es limitada. [Mediciones con canciones y controles sintéticos](docs/mediciones-compases.md)

## Nota de diseno: numero de canales

Las dos entertainment areas del bridge (`bed` y `Baño`) tienen **un solo canal
cada una**. Con un canal no hay mapeo espacial posible: los efectos se reducen
a color y brillo en el tiempo, sin barridos ni izquierda/derecha. El codigo ya
soporta N canales, pero no tiene sentido invertir en efectos espaciales hasta
que haya mas luces en un area.
