# Probar mapas de pulso con Hue

En esta rama, `python run.py sync` arranca el detector habitual y lee en paralelo la sesión multimedia de Windows. Reproduce la edición de álbum en Spotify u otro reproductor que publique artista, título, duración y posición. Si hay dos sesiones reproduciendo a la vez, Hue usa el audio local. La captura y los envíos continúan mientras se resuelve una pista.

| Estado en consola | Qué mueve el brillo |
|---|---|
| `LOCAL` o `LOCAL (buscando)` | El análisis de audio de Hue. |
| `LOCAL (verificando fase)` | Hue encontró un mapa y contrasta sus marcas con los ataques del audio. Sigue aplicando el reloj local. |
| `MAPA` | La posición publicada por Windows y las marcas verificadas gobiernan la envolvente predictiva. El color, los acentos reactivos y la detección de silencio siguen viniendo del audio. |
| `LOCAL (sin mapa)` o `LOCAL (BPM orientativo …)` | La fase procede del audio. Un tempo de catálogo coherente con el detectado puede orientar al estimador. |

Deezer y MusicBrainz reciben consultas de artista y título para identificar la grabación. AcousticBrainz proporciona posiciones de pulsos, y ReccoBeats puede aportar un BPM. Se guardan los mapas encontrados en `%LOCALAPPDATA%\hue-sync\beats` durante 30 días. Para probar el detector local sin búsquedas, arranca con `python run.py sync --local-only`. Usa una sola instancia de sync por área Entertainment.

Empieza por *Me Porto Bonito*, después prueba *HUMBLE.* y salta al segundo 60. Un salto o una pausa observados invalidan la fase y obligan a verificarla de nuevo. No hay cola de pulsos futuros. El render solo calcula el próximo fotograma. Con *MÓNACO* puedes probar el camino de BPM orientativo. Elegir otro vídeo, edición o mezcla puede dejar cualquiera de estas canciones en modo local.

La verificación requiere al menos cuatro ataques que coincidan con pulsos distintos a ±70 ms y que la fase explique más ataques que el contratiempo. Es una comprobación de encaje acústico. La identificación del tiempo fuerte musical y la latencia física del foco requieren una referencia independiente.
