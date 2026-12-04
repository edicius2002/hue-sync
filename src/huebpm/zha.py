"""Salida de color mediante las entidades ZHA de Home Assistant."""

from __future__ import annotations

import json
import math
import os
import sys
import time
from concurrent.futures import Future, ThreadPoolExecutor
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass
from getpass import getpass
from hashlib import sha256
from pathlib import Path
from tempfile import gettempdir

import requests

from .config import OutputConfig
from .effects.base import Channels
from .sonoff import reattach_coordinator


class ZhaError(RuntimeError):
    pass


class TokenRechazado(ZhaError):
    pass


class ZhaNoDisponible(ZhaError):
    """Fallo temporal de transporte al que puede sobrevivir el render."""


class _CoordinadorEnArranque(ZhaNoDisponible):
    def __init__(self, light):
        self.entry_id = light.get("entry_id")
        super().__init__(f"{light['entity']} está registrado. ZHA está reintentando el arranque. "
                         "Comprueba la conexión del coordinador en Home Assistant.")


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
{% set active = integration_entities('zha') | select('match', '^light[.]') | list %}
{% set restored = states.light | selectattr('attributes.restored', 'defined')
                               | map(attribute='entity_id') | list %}
{% for e in (active + restored) | unique | sort %}
  {% set entry = config_entry_id(e) %}
  {% if e in active or (entry and config_entry_attr(entry, 'domain') == 'zha') %}
  {% set ids = device_attr(e, 'identifiers') or [] %}
  {% set ieee = ids | selectattr('0', 'eq', 'zha') | map(attribute='1') | first %}
  {% set result.lights = result.lights + [dict(entity=e, ieee=ieee | default(''),
       state=states(e), modes=state_attr(e, 'supported_color_modes') or [],
       entry_id=entry, entry_state=config_entry_attr(entry, 'state') if entry else none)] %}
  {% endif %}
{% endfor %}
{{ result.lights | to_json }}
"""


@dataclass
class _Frame:
    # Varios focos pueden fallar en el mismo frame. El render lo cuenta una vez.
    failed: bool = False


class _LightOutput:
    def __init__(self, entity: str):
        self.entity = entity
        self.http = requests.Session()
        self.worker = ThreadPoolExecutor(max_workers=1, thread_name_prefix=f"zha-{entity}")
        self.pending: Future[float] | None = None
        self.frame = _Frame()
        self.next_send = self.send_duration = self.color_send_duration = self.retry_delay = 0.0
        self.pending_color = False
        self.level: int | None = None
        self.color: tuple[int, ...] | None = None
        self.color_updated = 0.0

    def send(self, request, rgb, now, interval, next_beat_in, rhythmic, transition, frame):
        if self.pending is not None or now < self.next_send:
            return False
        if (next_beat_in is not None and next_beat_in < max(interval, self.send_duration)
                and self.level != 255):
            return False

        rgb = tuple(round(255 * max(0.0, min(1.0, v))) for v in rgb)
        level = max(rgb)
        color = tuple(round(v * 255 / level) for v in rgb) if level else None
        room_for_color = next_beat_in is None or next_beat_in >= self.color_send_duration + interval
        color_due = (not rhythmic or not self.level or
                     (now - self.color_updated >= 0.2 and room_for_color and level < 255))
        update_color = color is not None and color != self.color and color_due
        if self.level == level and not update_color:
            return False
        falling = self.level is not None and level < self.level
        if rhythmic and 0 < level < 255 and (update_color or falling) and transition == 0:
            window = 0.2 if update_color else 0.1
            if next_beat_in is not None:
                window = min(window, next_beat_in)
            transition = math.floor(max(0.0, window) * 10) / 10

        payload = {"entity_id": self.entity, "transition": transition}
        action = "turn_on" if level else "turn_off"
        if level:
            payload["brightness"] = level
        if update_color:
            payload["rgb_color"] = list(color)
            self.color, self.color_updated = color, now
        elif not level:
            self.color = None
        self.level = level
        self.next_send = now + interval
        self.frame = frame
        self.pending_color = update_color
        self.pending = self.worker.submit(self._write, request, action, payload)
        return True

    def _write(self, request, action, payload):
        started = time.perf_counter()
        request(f"services/light/{action}", payload, http=self.http)
        return time.perf_counter() - started

    def reap(self) -> bool:
        """Devuelve True para el primer fallo temporal de este frame."""
        if self.pending is None or not self.pending.done():
            return False
        finished, self.pending = self.pending, None
        try:
            self.send_duration = finished.result()
        except ZhaNoDisponible as exc:
            if not self.retry_delay:
                print(f"Salida ZHA interrumpida para {self.entity}: {exc}. Reintentando con el estado actual.")
            self.retry_delay = min(2.0, max(.25, 2 * self.retry_delay))
            self.next_send = time.monotonic() + self.retry_delay
            self.level = self.color = None
            self.send_duration = self.color_send_duration = 0.0
            already_failed = self.frame.failed
            self.frame.failed = True
            return not already_failed
        if self.retry_delay:
            print(f"Salida ZHA recuperada para {self.entity}.")
            self.retry_delay = 0.0
        if self.pending_color:
            self.color_send_duration = self.send_duration
        return False

    def close(self):
        self.worker.shutdown(wait=True)
        self.http.close()


class ZhaSession:
    def __init__(self, config: OutputConfig):
        self.config = config
        self.entities: list[str] = []
        self._claims = ExitStack()
        self.http = requests.Session()
        self.outputs: dict[str, _LightOutput] = {}
        self.failed_frames = 0
        self.token = os.environ.get("HA_TOKEN")

    def _request(self, path: str, data: dict, *, http: requests.Session | None = None):
        try:
            result = (http if http is not None else self.http).post(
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
        attempted_usb = False
        for delay in (2, 5, 10, None):
            try:
                entities = self._resolve_entities()
                break
            except ZhaNoDisponible as exc:
                if delay is None:
                    raise
                if isinstance(exc, _CoordinadorEnArranque) and not attempted_usb:
                    attempted_usb = True
                    if reattach_coordinator(self.config.url, exc.entry_id):
                        print("Coordinador conectado a WSL. Reintentando el arranque de ZHA.")
                        try:
                            self._request(f"config/config_entries/entry/{exc.entry_id}/reload", {})
                        except TokenRechazado:
                            raise
                        except ZhaError as reload_error:
                            print(f"Esperando el reintento de Home Assistant: {reload_error}")
                print(f"{exc} Nuevo intento en {delay} s.")
                time.sleep(delay)
        with ExitStack() as claims:
            for entity in entities:
                claims.enter_context(_claim_light(self.config.url, entity))
            self._claims.enter_context(claims.pop_all())
        self.entities = entities

    def _resolve_entities(self) -> list[str]:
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
                if light.get("entry_state") == "setup_retry":
                    raise _CoordinadorEnArranque(light)
                raise ZhaNoDisponible(f"{entity} no está disponible ({light['state']}).")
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
        return entities

    def send(self, channels: Channels, *, next_beat_in: float | None = None,
             transition: float = 0.0, rhythmic_channels: tuple[int, ...] = ()) -> bool | None:
        self.keepalive()
        now = time.monotonic()
        interval = 1 / self.config.max_fps
        frame = _Frame()
        sent = False
        for channel, entity in enumerate(self.entities):
            if entity not in self.outputs:
                self.outputs[entity] = _LightOutput(entity)
            output = self.outputs[entity]
            if output.send(self._request, channels[channel], now, interval, next_beat_in,
                           channel in rhythmic_channels, transition, frame):
                sent = True
        return True if sent else None

    def keepalive(self) -> None:
        for output in self.outputs.values():
            if output.reap():
                self.failed_frames += 1

    def stop(self) -> None:
        try:
            for output in self.outputs.values():
                output.close()
            self.keepalive()
        finally:
            self.outputs.clear()
            self._claims.close()
            self.http.close()
