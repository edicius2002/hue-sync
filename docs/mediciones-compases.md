# Detección del primer tiempo del compás en Hue Sync

La corrección del 3 de diciembre de 2026 pasó de **4 a 11 aciertos sobre 134 comienzos de compás** en diez extractos de GTZAN. Los falsos positivos bajaron de 60 a 29. La precisión pasó del 6,25 % al 27,5 %, la cobertura del 2,99 % al 8,21 % y el F1 de 0,040 a 0,126. La cobertura sigue siendo baja. Son los mismos archivos utilizados durante el desarrollo.

| Extracto | Anotados | Marcados antes → después | Aciertos antes → después |
|---|---:|---:|---:|
| Blues | 16 | 1 → 0 | 0 → 0 |
| Clásica | 12 | 6 → 6 | 0 → 4 |
| Country | 11 | 5 → 9 | 0 → 4 |
| Disco | 15 | 3 → 0 | 0 → 0 |
| Hip-hop | 15 | 10 → 1 | 3 → 0 |
| Jazz | 15 | 8 → 8 | 0 → 0 |
| Metal | 12 | 5 → 0 | 0 → 0 |
| Pop | 8 | 14 → 7 | 0 → 1 |
| Reggae | 15 | 1 → 0 | 1 → 0 |
| Rock | 15 | 11 → 9 | 0 → 2 |

El detector mide el ataque sobre el fondo de graves previo y lo asigna al pulso más cercano dentro del margen de ataque configurado. Compara todas las posiciones después de acumular un compás completo y exige un ganador sostenido. En los cuatro controles acentuados acertó las 46 marcas que emitió sobre 63 comienzos reales, frente a 44 aciertos y 3 marcas erróneas antes. Al igualar los dos bombos a 128 BPM, las marcas bajaron de 13 a cero. En `combo`, a 120 BPM con los ajustes locales, el máximo dura 102 ms en el primer tiempo confirmado y 60 ms en los otros tres. La sonda comprueba el RGB en el pulso y 80 ms después.

## Línea base anterior a la corrección

Un acierto es una marca que cae a ±70 ms de un primer tiempo anotado, con un emparejamiento por marca. «Otro tiempo» cuenta marcas dentro de esa misma tolerancia de los tiempos 2, 3 o 4. «Activo» es la fracción de fotogramas con audio activo, reloj vigente y enganche de compás. Los ejemplos son el extracto 00000 de cada género.

| Extracto | Unos anotados | Unos marcados | Aciertos | Otro tiempo | Activo |
|---|---:|---:|---:|---:|---:|
| Blues | 16 | 1 | 0 | 1 | 8,1 % |
| Clásica | 12 | 6 | 0 | 4 | 52,9 % |
| Country | 11 | 5 | 0 | 0 | 21,0 % |
| Disco | 15 | 3 | 0 | 3 | 15,6 % |
| Hip-hop | 15 | 10 | 3 | 3 | 49,3 % |
| Jazz | 15 | 8 | 0 | 1 | 51,4 % |
| Metal | 12 | 5 | 0 | 2 | 35,4 % |
| Pop | 8 | 14 | 0 | 0 | 84,7 % |
| Reggae | 15 | 1 | 1 | 0 | 4,9 % |
| Rock | 15 | 11 | 0 | 3 | 84,2 % |
| **Total** | **134** | **64** | **4** | **17** | **40,7 %** |

La precisión fue 6,25 % (4/64), la cobertura de los comienzos reales fue 2,99 % (4/134) y el F1 global fue 0,040. De las 60 marcas adicionales, 17 coincidieron con otro tiempo musical y 43 quedaron fuera de la tolerancia de cualquier pulso anotado. El detector calificó el 56,0 % de los fotogramas activos como ambiguos. En pop se mantuvo activo el 84,7 % del tiempo y ninguna de sus 14 marcas acertó. Un solo extracto por género permite comparar estas grabaciones concretas.

## Controles con batería sintética

El patrón alterna bombo y caja. El factor multiplica el bombo del primer tiempo de cada compás. A factor 1, los bombos del primero y el tercero tienen la misma intensidad. La evaluación incluye el arranque en frío. El p95 corresponde al error absoluto de los aciertos.

| BPM | Factor | Unos anotados | Unos marcados | Aciertos | p95 |
|---:|---:|---:|---:|---:|---:|
| 90 | 3 | 12 | 8 | 7 | 5,1 ms |
| 120 | 3 | 15 | 11 | 10 | 5,7 ms |
| 128 | 3 | 16 | 12 | 11 | 8,7 ms |
| 155 | 3 | 20 | 16 | 16 | 7,8 ms |
| 128 | 1 | 16 | 13 | 0 | — |

Al quitar el acento a 128 BPM, las trece marcas coincidieron con otro pulso. El detector indicó ambigüedad durante el 81,1 % de los fotogramas activos. Esto explica cómo puede seguir un ritmo regular y equivocarse al nombrar el comienzo del compás.

## Control de brillo anterior a la corrección

El motor acumula el máximo de graves de cada pulso en cuatro posiciones. La confianza mide cuánto se aparta su reparto del uniforme. Dos tiempos fuertes pueden bastar para enganchar. La consola muestra un signo de interrogación cuando las dos posiciones más fuertes casi empatan. El render local sigue utilizando la posición elegida en ese estado. [Detector](../src/huebpm/analysis/downbeat.py) · [Contexto del render](../src/huebpm/cli/sync.py)

Con el reloj a 120 BPM, posición conocida y espectro fijo, la envolvente de brillo dio **1,000 / 0,692 / 0,692 / 0,692** en los cuatro pulsos. En esos mismos instantes el máximo RGB del efecto `combo` fue **1,000 / 1,000 / 1,000 / 1,000**. La opción activa `combo_full_peak` lleva cada pulso al máximo. El compás puede influir entre picos. Al usar un mapa de pulsos, el sincronizador desactiva explícitamente el compás local mientras usa la rejilla del mapa. La prueba llega hasta el cálculo del efecto en software. [Modo combo](../src/huebpm/effects/modes.py)

## Reproducción

Desde la raíz del proyecto, con los diez pares WAV/`.beats` de GTZAN, ejecutar lo siguiente. Cada WAV se llama `<género>.00000.wav` y su archivo `.beats` contiene segundos y posición dentro del compás. Si se omite la carpeta, se ejecutan los controles sintéticos y de brillo. [Anotaciones GTZAN usadas](https://github.com/CPJKU/beat_this_annotations/tree/v1.0/gtzan/annotations/beats) · [Sonda de compases](experimentos_bpm/compases.py)

```powershell
.\.venv\Scripts\python.exe -B docs/experimentos_bpm/compases.py (Join-Path $env:TEMP 'hue-fmp-20261202')
```

La sonda reproduce cada WAV a su frecuencia original, en bloques de 256 muestras, sin información futura. Consulta el contexto del render local a 50 Hz con los 90 ms de anticipo del YAML. Registra el instante de la rejilla al entrar en el primer tiempo, una vez por índice y generación del reloj. Las anotaciones se leen para puntuar las marcas. La medición cubre la rejilla objetivo y el control de brillo en software. La latencia física del foco queda fuera de este ensayo.
