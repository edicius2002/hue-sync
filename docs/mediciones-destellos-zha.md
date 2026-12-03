# Seguimiento del pulso en moon y Third Reality

Se inyectó audio con tiempos de golpe conocidos en la entrada del analizador. El reloj, el render, el transporte ZHA y los dos focos funcionaron como en una sesión local. Un observador independiente escuchó los eventos de Home Assistant antes de iniciar cada reproducción. Las pruebas usaron el perfil de salida del JBL Charge 6. Los tiempos de referencia corresponden al audio digital.

Se contó una subida al cruzar el nivel 250/255 desde un nivel inferior. Cada subida se emparejó como máximo con un golpe, con una tolerancia de ±70 ms. Se puntuó cada extracto de 24 s desde el primer golpe a partir de los 6 s, dejando medio intervalo de margen en los extremos. El estado es el brillo que Home Assistant publicó para la entidad. El retardo entre orden y estado se calculó para los eventos con el mismo identificador de contexto. Una grabación conjunta del altavoz y los focos permitiría medir el desfase acústico y óptico.

## Calibración del transporte

Con el perfil a 0 ms, las órdenes coincidieron con los 36 golpes de la pista a 120 BPM y los 42 golpes de la primera pasada a 142 BPM. En ambas pasadas, para ambas entidades, ninguno de los estados de brillo cayó dentro de ±70 ms. A 100 BPM hubo 30 órdenes para 30 golpes. La mediana entre orden y publicación del estado fue 102,7 ms en moon y 96,0 ms en Third Reality. En los extractos de disco y reggae las medianas fueron 102,8–103,8 ms y 96,5–97,5 ms, respectivamente.

Con 100 ms de anticipo, en la pista a 120 BPM la mediana del desfase del estado respecto al golpe fue +9,1 ms en moon y +2,5 ms en Third Reality. A 142 BPM fue +13,3 ms y +7,2 ms. El signo positivo indica que el estado llegó después del golpe. Esta comparación motivó el ajuste del perfil JBL.

## Aciertos de brillo con 100 ms de anticipo

Cada fila corresponde a una pasada. Los extras son subidas de brillo que quedaron sin emparejar dentro de la ventana. Un pico desplazado más de 70 ms puede contar como un golpe omitido y un destello extra.

| Referencia | Golpes | moon, aciertos | moon, extras | Third Reality, aciertos | Third Reality, extras |
|---|---:|---:|---:|---:|---:|
| Metrónomo 120 BPM | 36 | 36 | 0 | 36 | 0 |
| Metrónomo 142 BPM | 42 | 42 | 0 | 42 | 0 |
| GTZAN disco.00000 | 34 | 33 | 1 | 34 | 0 |
| GTZAN reggae.00000 | 37 | 37 | 0 | 37 | 0 |
| GTZAN pop.00000 | 20 | 16 | 24 | 17 | 23 |
| GTZAN hiphop.00000 | 36 | 19 | 20 | 17 | 22 |

En pop, el reloj local marcó 133 BPM frente a 66,5 BPM anotados y los dos focos produjeron 40 subidas para 20 golpes. En hip-hop, una lectura del reloj de 119,3 BPM coincidió en velocidad con la media anotada de 119,2 BPM, pero muchas subidas cayeron fuera de la ventana. El ajuste de transporte compensa el tiempo hasta el estado publicado. La estimación del tempo y la posición de los golpes siguen dependiendo de la grabación.

## Pérdida temporal del transporte

En una segunda pasada a 142 BPM con 0 ms de anticipo, una petición de luz agotó el tiempo de espera de 4 s. Se enviaron a tiempo 30 de las 42 órdenes esperadas. El proceso siguió analizando el audio y volvió a enviar el fotograma vigente al recuperarse la conexión. La prueba automática reproduce ese fallo y verifica que la reconexión descarte el color antiguo. Una credencial revocada sigue produciendo un error de autenticación.

## Verificación en directo con el JBL

Después de iniciar la sesión con el ajuste de 100 ms se observaron 40 s de música. Una segunda instancia del analizador escuchó el mismo audio por loopback y mantuvo un pulso estimado de 102,2 BPM de mediana. De sus 67 pulsos, 46 coincidieron a ±70 ms con el estado de cada foco. Cada luz registró 64 subidas, de las cuales 18 quedaron fuera de la ventana. Entre las coincidencias, la mediana del desfase fue +8,4 ms en moon y +1,7 ms en Third Reality. Esta referencia también es una estimación del audio. Las anotaciones musicales de la tabla anterior ofrecen la comprobación independiente de precisión.

## Reproducción de la prueba

Desde la raíz del proyecto y con la sesión musical detenida, estos comandos controlan las luces reales. La sonda calcula los tiempos del metrónomo y, para cada canción, lee los segundos de la primera columna del archivo GTZAN `.beats` homónimo. El argumento `--lead-ms` sólo modifica la sesión de prueba. [Sonda](experimentos_bpm/destellos_zha.py)

```powershell
$m = Join-Path $env:TEMP 'hue-fmp-20261202'
.\.venv\Scripts\python.exe -B docs/experimentos_bpm/destellos_zha.py 120 142 --lead-ms 0
.\.venv\Scripts\python.exe -B docs/experimentos_bpm/destellos_zha.py 120 142 --lead-ms 100 --wav (Join-Path $m 'disco.00000.wav') (Join-Path $m 'reggae.00000.wav')
.\.venv\Scripts\python.exe -B docs/experimentos_bpm/destellos_zha.py --lead-ms 100 --wav (Join-Path $m 'pop.00000.wav') (Join-Path $m 'hiphop.00000.wav')
```
