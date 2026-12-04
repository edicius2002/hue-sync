"""Salida de color mediante las entidades ZHA de Home Assistant."""

from __future__ import annotations

import json
import math
import os
import sys
import time
from concurrent.futures import Future, ThreadPoolExecutor
from contextlib import ExitStack, contextmanager
from getpass import getpass
from hashlib import sha256
from pathlib import Path
from tempfile import gettempdir

import requests

from .config import OutputConfig
from .effects.base import Channels


class ZhaError(RuntimeError):
    pass


class TokenRechazado(ZhaError):
    pass


class ZhaNoDisponible(ZhaError):
    """Fallo temporal de transporte al que puede sobrevivir el render."""


@contextmanager
def _claim_light(url: str, entity: str):
    key = sha256(f"{url.rstrip('/')}/{entity}".encode()).hexdigest()
    # El bloqueo se libera al cerrar el descriptor, incluso si muere el proceso.
    with (Path(gettempdir()) / f"huebpm-zha-{key}.lock").open("a+b") as lock:
        lock.seek(0)
        try:
            if sys.platform == "win32":
                import msvcrt
                msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except (PermissionError, BlockingIOError) as exc:
            raise ZhaError(f"Otra sesión ya controla {entity}.") from exc
        yield


def _windows_vault():
    if sys.platform != "win32":
        return None
    from keyring.backends.Windows import WinVaultKeyring

    vault = WinVaultKeyring()
    vault.persist = "local machine"
    return vault


# Los nombres de entidad los asigna ZHA al emparejar. La dirección IEEE
# identifica el mismo foco físico en Hue y en ZHA, incluso si cambia de nombre.
LIGHTS_TEMPLATE = """
{% set result = namespace(lights=[]) %}
{% for e in integration_entities('zha') | select('match', '^light[.]') | sort %}
  {% set ids = device_attr(e, 'identifiers') or [] %}
  {% set ieee = ids | selectattr('0', 'eq', 'zha') | map(attribute='1') | first %}
  {% set result.lights = result.lights + [dict(entity=e, ieee=ieee | default(''),
       state=states(e), modes=state_attr(e, 'supported_color_modes') or [])] %}
{% endfor %}
{{ result.lights | to_json }}
"""


class ZhaSession:
    def __init__(self, config: OutputConfig):
        self.config = config
        self.entities: list[str] = []
        self._claims = ExitStack()
        self.http = requests.Session()
        self.next_send = 0.0
        self.worker = ThreadPoolExecutor(max_workers=1, thread_name_prefix="zha")
        self.pending: Future[float] | None = None
        self.send_duration = 0.0
        self.color_send_duration = 0.0
        self.pending_color = False
        self.failed_frames = 0
        self.retry_delay = 0.0
        self.levels: dict[str, int] = {}
        self.colors: dict[str, tuple[int, ...]] = {}
        self.color_updated: dict[str, float] = {}
        self.token = os.environ.get("HA_TOKEN")

    def _request(self, path: str, data: dict):
        try:
            result = self.http.post(
                f"{self.config.url.rstrip('/')}/api/{path}", json=data,
                headers={"Authorization": f"Bearer {self.token}"}, timeout=(2, 4),
                allow_redirects=False,
            )
        except (requests.Timeout, requests.ConnectionError) as exc:
            raise ZhaNoDisponible(f"Home Assistant no respondió a {path}: {exc}") from exc
        except requests.RequestException as exc:
            raise ZhaError(f"Home Assistant no respondió a {path}: {exc}") from exc
        if result.status_code == 401:
            raise TokenRechazado("Home Assistant rechazó el token (HTTP 401).")
        if result.status_code in (429, 500, 502, 503, 504):
            raise ZhaNoDisponible(f"Home Assistant devolvió HTTP {result.status_code} en {path}.")
        if result.status_code != 200:
            raise ZhaError(f"Home Assistant devolvió HTTP {result.status_code} en {path}.")
        return result

    def _inventory(self) -> list[dict]:
        data = json.loads(self._request("template", {"template": LIGHTS_TEMPLATE}).text)
        if not isinstance(data, list) or not all(
            isinstance(row, dict) and {"entity", "ieee", "state", "modes"} <= row.keys()
            for row in data
        ):
            raise ZhaError("Respuesta inesperada al consultar las luces ZHA.")
        return data

    def lights(self) -> list[dict]:
        if self.token:
            return self._inventory()
        vault = _windows_vault()
        service = f"Hue BPM Sync - {self.config.url.rstrip('/')}"
        if vault is not None:
            try:
                self.token = vault.get_password(service, "Home Assistant")
            except OSError as exc:
                raise ZhaError("Windows no pudo leer la credencial de Hue BPM Sync.") from exc
        if self.token:
            try:
                return self._inventory()
            except TokenRechazado:
                self.token = None
                if not sys.stdin.isatty():
                    raise
                print("El token guardado ha sido rechazado. Pega uno vigente.")
        if not sys.stdin.isatty():
            raise ZhaError("Abre sincronizar.bat para introducir el token o define HA_TOKEN.")
        hint = "se guardará en tus credenciales de Windows" if vault is not None else "entrada oculta"
        self.token = getpass(f"Pega el token de Home Assistant ({hint}) y pulsa Enter: ").strip()
        if not self.token:
            raise ZhaError("Falta el token de Home Assistant.")
        lights = self._inventory()
        if vault is not None:
            try:
                vault.set_password(service, "Home Assistant", self.token)
            except OSError as exc:
                raise ZhaError("El token es válido, pero Windows no pudo guardarlo.") from exc
            print("Token guardado en tus credenciales de Windows.")
        return lights

    def start(self) -> None:
        if not self.config.lights:
            raise ZhaError("Elige tus focos en output.lights. Lista los disponibles con run.py zha-lights.")
        available = self.lights()
        entities = []
        for target in self.config.lights:
            matches = [row for row in available if target in (
                row["ieee"], row["entity"], self.config.guarded_lights.get(row["ieee"]),
            )]
            if not matches:
                raise ZhaError(f"{target} aún no figura en ZHA. Comprueba el emparejamiento.")
            if len(matches) > 1:
                raise ZhaError(f"{target} tiene varias luces. Elige la entidad light.* en output.lights.")
            light = matches[0]
            entity = light["entity"]
            if light["state"] not in ("on", "off"):
                raise ZhaError(f"{entity} no está disponible ({light['state']}).")
            if not {"hs", "xy", "rgb", "rgbw", "rgbww"}.intersection(light["modes"]):
                raise ZhaError(f"{entity} no admite efectos de color RGB.")
            guarded = self.config.guarded_lights.get(light["ieee"])
            if guarded is not None:
                check = self._request("template", {
                    "template": "{{ (entity in integration_entities('template') and "
                                "states(entity) in ['on', 'off']) | to_json }}",
                    "variables": {"entity": guarded},
                })
                if guarded == entity or json.loads(check.text) is not True:
                    raise ZhaError(f"La luz protegida {guarded} no está disponible.")
                entity = guarded
            if entity in entities:
                raise ZhaError(f"{entity} está seleccionado en dos canales.")
            entities.append(entity)
        with ExitStack() as claims:
            for entity in entities:
                claims.enter_context(_claim_light(self.config.url, entity))
            self._claims.enter_context(claims.pop_all())
        self.entities = entities

    def send(self, channels: Channels, *, next_beat_in: float | None = None,
             transition: float = 0.0, rhythmic_channels: tuple[int, ...] = ()) -> bool | None:
        self.keepalive()
        now = time.monotonic()
        if self.pending is not None or now < self.next_send:
            return None
        interval = 1 / self.config.max_fps
        # Dejar libre la radio para el pico que ya predijo el reloj.
        # Si el foco todavía está en el pico anterior, debe poder bajar.
        if (next_beat_in is not None and next_beat_in < max(interval, self.send_duration)
                and 255 not in self.levels.values()):
            return None
        changes = {}
        color_fade = True
        has_color = False
        room_for_color = (next_beat_in is None
                          or next_beat_in >= self.color_send_duration + interval)
        for channel, entity in enumerate(self.entities):
            rgb = tuple(round(255 * max(0.0, min(1.0, v))) for v in channels[channel])
            level = max(rgb)
            color = tuple(round(v * 255 / level) for v in rgb) if level else None
            # Un cambio de brillo usa una orden Zigbee. Añadir cromaticidad
            # cuesta otra. Entre pulsos el foco interpola hacia el nuevo color.
            previous = self.levels.get(entity)
            color_due = (
                channel not in rhythmic_channels or not previous
                or (now - self.color_updated[entity] >= 0.2 and room_for_color
                    and level < 255)
            )
            update_color = color is not None and color != self.colors.get(entity) and color_due
            if previous == level and not update_color:
                continue
            changes[entity] = (level, color if update_color else None)
            color_fade &= channel in rhythmic_channels and 0 < level < 255
            self.levels[entity] = level
            if update_color:
                has_color = True
                self.colors[entity] = color
                self.color_updated[entity] = now
            elif not level:
                self.colors.pop(entity, None)
        if not changes:
            return None
        if color_fade and has_color and transition == 0:
            # Zigbee expresa las transiciones en décimas de segundo. El
            # fundido termina antes del próximo pulso y el pico es inmediato.
            window = 0.2 if next_beat_in is None else min(0.2, next_beat_in)
            transition = math.floor(max(0.0, window) * 10) / 10
        self.next_send = now + interval
        self.pending_color = has_color
        self.pending = self.worker.submit(self._write_frame, changes, transition)
        return True

    def _write_frame(self, changes: dict, transition: float) -> float:
        started = time.perf_counter()
        # HA admite varios destinos en una orden. Los canales con el mismo
        # efecto pueden empezar juntos sin esperar la respuesta del primero.
        targets = {}
        for entity, command in changes.items():
            targets.setdefault(command, []).append(entity)
        for (brightness, color), entities in targets.items():
            payload = {"entity_id": entities if len(entities) > 1 else entities[0],
                       "transition": transition}
            if brightness:
                payload["brightness"] = brightness
            if color is not None:
                payload["rgb_color"] = list(color)
            action = "turn_on" if brightness else "turn_off"
            self._request(f"services/light/{action}", payload)
        return time.perf_counter() - started

    def keepalive(self) -> None:
        if self.pending is not None and self.pending.done():
            finished, self.pending = self.pending, None
            try:
                self.send_duration = finished.result()
            except ZhaNoDisponible as exc:
                self.failed_frames += 1
                if not self.retry_delay:
                    print(f"Salida ZHA interrumpida: {exc}. Reintentando con el estado actual.")
                self.retry_delay = min(2.0, max(.25, 2 * self.retry_delay))
                self.next_send = time.monotonic() + self.retry_delay
                # HA puede haber aplicado una parte de la orden antes del timeout.
                self.levels.clear()
                self.colors.clear()
                self.color_updated.clear()
                self.color_send_duration = self.send_duration = 0.0
                return
            if self.retry_delay:
                print("Salida ZHA recuperada.")
                self.retry_delay = 0.0
            if self.pending_color:
                self.color_send_duration = self.send_duration

    def stop(self) -> None:
        try:
            self.worker.shutdown(wait=True)
            self.keepalive()
        finally:
            self._claims.close()
            self.http.close()
