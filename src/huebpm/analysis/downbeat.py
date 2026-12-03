"""Deteccion del "1" del compas a partir de la energia de cada beat.

El BeatClock sabe *cuando* cae cada beat pero no cual de ellos es el primero
del compas. Sin eso, cambiar de color "en el beat" cae en un tiempo cualquiera
y se ve arbitrario aunque este perfectamente sincronizado.

Se compara el ataque de graves por posición sobre compases completos. Solo se
publica el "1" cuando una posición domina de forma sostenida. El decaimiento
permite seguir un cambio de sección.
"""

from __future__ import annotations

import numpy as np


class BarTracker:
    def __init__(
        self,
        beats_per_bar: int = 4,
        beats_per_phrase: int = 16,
        decay: float = 0.97,
        min_confidence: float = 0.14,
        unlock_confidence: float = 0.07,
        offset_hold: int = 8,
    ) -> None:
        self.beats_per_bar = beats_per_bar
        self.beats_per_phrase = beats_per_phrase
        self.decay = decay
        self.min_confidence = min_confidence
        self.unlock_confidence = unlock_confidence
        self.offset_hold = offset_hold
        self._scores = np.zeros(beats_per_bar, dtype=np.float64)
        self._bar = np.zeros_like(self._scores)
        self.reset()

    def reset(self) -> None:
        """Se llama cuando el reloj cambia de tempo o de fase: el histograma
        anterior ya no corresponde a los mismos beats."""
        self._scores[:] = 0.0
        self._last_beat: int | None = None
        self._beats_seen = 0
        self._locked = False
        self._offset = 0
        self._candidate = None
        self._candidate_votes = 0

    def push_beat(self, beat_index: int, energy: float) -> None:
        if self._last_beat is not None and beat_index != self._last_beat + 1:
            self.reset()
        self._last_beat = beat_index
        self._bar[beat_index % self.beats_per_bar] = energy
        self._beats_seen += 1
        if self._beats_seen % self.beats_per_bar == 0:
            # Las posiciones deben tener el mismo número y antigüedad de votos.
            self._scores *= self.decay ** self.beats_per_bar
            self._scores += self._bar
            self._update_lock()

    def _update_lock(self) -> None:
        """Confirma un único candidato sobre compases completos."""
        mejor = int(np.argmax(self._scores))
        umbral = (self.unlock_confidence if self._locked and mejor == self._offset
                  else self.min_confidence)
        if self.ambiguous or self.confidence < umbral or self._bar.max() <= 0:
            self._locked = False
            self._candidate = None
            self._candidate_votes = 0
            return
        if mejor != self._candidate:
            self._candidate = mejor
            self._candidate_votes = 0
        self._candidate_votes += self.beats_per_bar
        self._locked = self._candidate_votes >= self.offset_hold
        if self._locked:
            self._offset = mejor

    @property
    def offset(self) -> int:
        """Indice de beat (modulo compas) que hace de "1"."""
        return self._offset

    @property
    def confidence(self) -> float:
        """Cuanta estructura metrica hay: 0 = los tiempos pesan igual, 1 = uno
        se lo lleva todo.

        Es la distancia de variacion total al reparto uniforme, y NO "cuanto
        domina el maximo". La diferencia importa: medido sobre Billie Jean, el
        bombo cae en el 1 y en el 3, y esos dos tiempos se llevan el 70% de la
        energia frente al 30% de los otros dos. La estructura es inequivoca,
        pero mirando solo el maximo (35%) la metrica daba 0.14 y no enganchaba
        nunca. Con la desviacion completa da 0.27 y separa bien: el mismo
        calculo sobre house four-on-the-floor, donde de verdad no hay metrica,
        da 0.05.
        """
        total = self._scores.sum()
        if total <= 0 or self._beats_seen < self.beats_per_bar:
            return 0.0
        reparto = self._scores / total
        uniforme = 1.0 / self.beats_per_bar
        desviacion = float(np.abs(reparto - uniforme).sum())
        return float(np.clip(desviacion / (2.0 * (1.0 - uniforme)), 0.0, 1.0))

    @property
    def ambiguous(self) -> bool:
        """True si falta señal o el segundo tiempo casi empata con el primero."""
        if self._scores.sum() <= 0:
            return True
        ordenados = np.sort(self._scores)[::-1]
        return bool(ordenados[1] > 0.85 * ordenados[0])

    @property
    def locked(self) -> bool:
        """Hay una posición dominante y sostenida que el render puede acentuar."""
        return self._locked

    def beat_in_bar(self, beat_index: int) -> int:
        """Posicion del beat dentro del compas: 0 es el downbeat."""
        return (beat_index - self.offset) % self.beats_per_bar

    def beat_in_phrase(self, beat_index: int) -> int:
        return (beat_index - self.offset) % self.beats_per_phrase

    def bar_phase(self, beat_index: int, beat_phase: float) -> float:
        """Posicion continua dentro del compas, 0..1."""
        return (self.beat_in_bar(beat_index) + beat_phase) / self.beats_per_bar

    def phrase_phase(self, beat_index: int, beat_phase: float) -> float:
        """Posicion continua dentro de la frase, 0..1."""
        return (self.beat_in_phrase(beat_index) + beat_phase) / self.beats_per_phrase

    @property
    def scores(self) -> np.ndarray:
        """Histograma crudo. Publico para diagnostico, como `score_curve`."""
        return self._scores.copy()
