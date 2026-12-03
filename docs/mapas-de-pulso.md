# Probar mapas de pulso con Hue

En esta rama, `python run.py sync` arranca el detector habitual y lee en paralelo la sesión multimedia de Windows. Reproduce la edición de álbum en Spotify u otro reproductor que publique artista, título, duración y posición. Si hay dos sesiones reproduciendo a la vez, Hue usa el audio local. La captura y los envíos continúan mientras se resuelve una pista.

| Estado en consola | Qué mueve el brillo |
|---|---|
| `LOCAL` o `LOCAL (buscando)` | El análisis de audio de Hue. |
| `LOCAL (esperando ataques …)` o `LOCAL (coincidencias insuficientes)` | Hue encontró un mapa. Las luces siguen el audio mientras se reúnen cuatro golpes que encajen con sus marcas. |
| `LOCAL (confirmando desfase)` | Hue encontró un desplazamiento constante y espera cuatro coincidencias nuevas para confirmarlo. |
| `LOCAL (fase ambigua)` | Los ataques a mitad de camino entre pulsos compiten con los que caen sobre el pulso. Sigue activo el reloj local. |
| `LOCAL (sin ataques recientes)`, `LOCAL (silencio)` o `LOCAL (fin del mapa)` | Faltan golpes recientes, el audio está en reposo o se han agotado las marcas. |
| `MAPA` | La posición publicada por Windows y las marcas verificadas gobiernan la envolvente predictiva. El color, los acentos reactivos y la detección de silencio siguen viniendo del audio. |
| `LOCAL (BPM de catálogo …)` | Hue recuperó el tempo de esa edición y lo usa como referencia desde el inicio. El audio sitúa los golpes y confirma si la sección sigue ese tempo. |
| `LOCAL (sin mapa)` | El detector sigue el audio de la reproducción. |

Deezer y MusicBrainz identifican la grabación. AcousticBrainz aporta marcas y, cuando está disponible, el BPM de esa grabación. ReccoBeats también puede aportar el BPM. Hue guarda los resultados en la tabla `canciones` de `%LOCALAPPDATA%\hue-sync\beats\catalogo.sqlite3`, por artista, título, álbum y duración. Los mapas JSON de versiones anteriores se importan al volver a reproducir la edición.

El BPM y el mapa guardados se reutilizan sin caducidad, incluso sin conexión. Una consulta completada sin metadatos puede repetirse después de 24 horas. Si el proveedor falla, la búsqueda puede reintentarse. La biblioteca conserva únicamente metadatos de catálogo. Cada reproducción usa la posición actual del reproductor y la fase del audio. Con `python run.py sync --local-only` solo se usa el detector local.

Empieza por *Me Porto Bonito*, después prueba *HUMBLE.* y salta al segundo 60. Un salto o una pausa observados invalidan la fase y obligan a verificarla de nuevo. No hay cola de pulsos futuros. El render solo calcula el próximo fotograma. Con *MÓNACO* puedes probar el BPM de catálogo. Elegir otro vídeo, edición o mezcla puede dejar cualquiera de estas canciones en modo local.

En consola, `pulsos 6/8, contratiempos 2, desfase +18 ms` significa que seis de las ocho marcas evaluadas coinciden con ataques. También coinciden dos marcas a contratiempo. El signo positivo indica que el ataque llegó después de la marca según la posición del reproductor. El primer enganche exige al menos cuatro coincidencias, un 60 % de las marcas y dos coincidencias más que el contratiempo. Una vez verificado, el mapa puede continuar con el 50 % si conserva esa ventaja y el desfase es estable.

La tolerancia habitual es de ±70 ms. Para recuperar desfases mayores, Hue busca hasta ±120 ms, con un límite de un cuarto del período. Dos grupos separados de al menos cuatro golpes deben confirmar el desplazamiento con una diferencia máxima de 25 ms. Una pausa o un salto descartan la confirmación. Para tempos lentos la ventana crece hasta cubrir cuatro períodos.

## Calibrar el anticipo de las luces

En `combo`, Hue recuerda el instante de cada pulso cuyo comando de máximo ya salió. Si el audio confirma ese golpe, evita el segundo máximo. Los ataques entre pulsos y los que llegan antes de que Hue haya emitido una predicción conservan su destello reactivo. Los contadores `anticipados` y `reactivos al 100%` permiten ver ambas vías.

1. Reproduce un metrónomo de 100 BPM por el altavoz habitual y arranca `python run.py sync --local-only --mode combo`. Espera al indicador `LOCK`. Graba juntos el sonido y un foco, con la misma cámara y posición en cada toma.
2. Empareja cada luz con el clic que la originó. Si hay dudas de un pulso entero, intercala marcas identificables o registra la orden de envío y enciende el foco solo en golpes numerados. Mide desde el inicio del clic hasta la subida a mitad de brillo y usa la mediana de varias repeticiones. Si la luz llega tarde, suma ese retraso a la compensación. Si llega antes, réstalo. El desfase del mapa que aparece en consola mide el encaje con el audio del PC.
3. Prueba el valor en PowerShell con `$env:HUEBPM_RENDER_LATENCY_COMPENSATION_MS = '70'` (ejemplo) y repite la toma. Un valor negativo retrasa juntos el brillo, los ataques y el color. Guarda el valor verificado en `render.latency_by_device_ms` de `config.yaml`, bajo un fragmento del nombre del altavoz. Después quita la variable con `Remove-Item Env:HUEBPM_RENDER_LATENCY_COMPENSATION_MS`. Las demás salidas usan `latency_compensation_ms`. La resolución y el desfase interno entre cámara y micrófono limitan la precisión.

### Medición del JBL Charge 6 en este montaje

Se reprodujeron cuatro clics irregulares y 24 a 100 BPM por la salida WASAPI del JBL. Windows grabó juntos la cámara HP True Vision y el micrófono integrado en modo directo. Se midió la mediana de brillo de 192 zonas de la imagen. La cámara entregó un fotograma cada 48 ms de mediana. Los tiempos de subida interpolan el cruce del 50 % del brillo de cada pico.

| Compensación | Comprobación | Subida de luz menos clic, mediana | Error absoluto p95 |
|---|---|---:|---:|
| +280 ms | Seis pulsos identificados por su orden de envío | −572 ms | 586 ms |
| −290 ms | Seis pulsos identificados por su orden de envío | +6 ms | 31 ms |
| −290 ms | `combo` normal, 18 clics tras el calentamiento | +6 ms | 31 ms |

Con el perfil guardado, cada uno de los 18 clics produjo un máximo distinguible. El máximo ocurrió 54 ms después del sonido como mediana y el puente recibió 1.598 envíos sin fallos. La medida describe la luz conjunta de ambos focos. En una secuencia regular de 600 ms, el ajuste de +280 ms parecía acertar el clic vecino. Identificar qué pulso se había enviado permitió detectar ese error de un tiempo entero.
