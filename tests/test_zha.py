from concurrent.futures import Future
from threading import Event
from time import perf_counter, sleep
from unittest.mock import Mock

import pytest
import requests

from huebpm.config import OutputConfig
from huebpm.zha import TokenRechazado, ZhaError, ZhaSession

MOON = "00:17:88:01:00:00:00:01"
SUN = "00:17:88:01:00:00:00:02"


def light(entity, ieee):
    return dict(entity=entity, ieee=ieee, modes=["xy"], state="off")


def wait_for_outputs(session):
    for output in session.outputs.values():
        if output.pending is not None:
            output.pending.result(timeout=2)


def test_tercero_atascado_cuatro_segundos_no_detiene_pulsos_de_moon(monkeypatch):
    cfg = OutputConfig(url="http://isolation.invalid", lights=(MOON, SUN), max_fps=50)
    session = ZhaSession(cfg)
    monkeypatch.setattr(session, "lights", lambda: [light("light.moon", MOON), light("light.r3", SUN)])
    commands = {"light.moon": [], "light.r3": []}
    entered = Event()

    def post(http, url, *, json, **kwargs):
        targets = json["entity_id"]
        for entity in targets if isinstance(targets, list) else [targets]:
            commands[entity].append(json["brightness"])
        if "light.r3" in targets and not entered.is_set():
            entered.set()
            sleep(4)
            raise requests.ReadTimeout("Third Reality")
        return Mock(status_code=200)

    monkeypatch.setattr(requests.Session, "post", post)
    session.start()
    try:
        assert session.send({0: (1, 0, 0), 1: (1, 0, 0)})
        assert entered.wait(1)
        start = perf_counter()
        while (elapsed := perf_counter() - start) < 4.6:
            # Ocho pulsos a 120 BPM. Al recuperarse, el brillo vigente es 64.
            level = (1 if elapsed % .5 < .2 else .25) if elapsed < 4 else .25
            session.send(dict.fromkeys((0, 1), (level, 0, 0)))
            sleep(.01)
    finally:
        session.stop()
    assert commands["light.moon"] == [255, 64] * 8
    assert commands["light.r3"] == [255, 64]
    assert session.failed_frames == 1


def test_un_timeout_descarta_el_frame_y_reanuda_con_el_color_actual(monkeypatch):
    session = ZhaSession(OutputConfig())
    session.entities = ["light.test"]
    response = Mock(status_code=200)
    post = Mock(side_effect=[requests.ReadTimeout("prueba"), response])
    monkeypatch.setattr(requests.Session, "post", post)
    now = 100.0
    monkeypatch.setattr("huebpm.zha.time.monotonic", lambda: now)
    try:
        assert session.send({0: (1, 0, 0)})
        session.outputs["light.test"].pending.exception(timeout=2)
        session.keepalive()
        assert not session.send({0: (0, 1, 0)})
        now += 3
        assert session.send({0: (0, 0, 1)})
        wait_for_outputs(session)
        session.keepalive()
        assert session.failed_frames == 1
        assert [c.kwargs["json"]["rgb_color"] for c in post.call_args_list] == [
            [255, 0, 0], [0, 0, 255],
        ]
    finally:
        session.stop()


def test_credencial_revocada_durante_el_envio_sigue_siendo_fatal(monkeypatch):
    session = ZhaSession(OutputConfig())
    session.entities = ["light.test"]
    monkeypatch.setattr(requests.Session, "post", Mock(return_value=Mock(status_code=401)))
    try:
        assert session.send({0: (.5, 0, 0)})
        session.outputs["light.test"].pending.exception(timeout=2)
        with pytest.raises(TokenRechazado):
            session.keepalive()
    finally:
        session.stop()


def test_un_envio_lento_no_bloquea_render_ni_encola_colores_viejos(monkeypatch):
    session = ZhaSession(OutputConfig(max_fps=8))
    session.entities = ["light.moon"]
    release = Event()
    requests = []

    def slow(path, data, **kwargs):
        requests.append(data["brightness"])
        assert release.wait(1), "la petición bloqueó el hilo de render"

    monkeypatch.setattr(session, "_request", slow)
    try:
        assert session.send({0: (0.2, 0, 0)})
        assert session.send({0: (0.4, 0, 0)}) is None
    finally:
        release.set()
        session.stop()
    assert requests == [51]


def test_con_zha_ocupado_205ms_los_golpes_previstos_llegan_al_maximo(monkeypatch):
    from huebpm import zha

    session = ZhaSession(OutputConfig(max_fps=8))
    session.entities = ["light.moon"]
    peaks = []
    busy_until = None

    def submit(self, fn, request, action, payload):
        nonlocal busy_until
        assert busy_until is None
        busy_until = now + 0.205
        if payload["brightness"] == 255:
            peaks.append(tick)
        return Future()

    monkeypatch.setattr(zha.ThreadPoolExecutor, "submit", submit)
    monkeypatch.setattr(zha.time, "monotonic", lambda: now)
    for tick in range(300):
        now = tick / 50
        if busy_until is not None and now >= busy_until:
            session.outputs["light.moon"].pending.set_result(0.205)
            busy_until = None
        ticks_to_beat = (5 - tick) % 25
        level = 1.0 if ticks_to_beat == 0 else 0.2 + (tick % 7) * 0.01
        session.send({0: (level, 0, 0)}, next_beat_in=ticks_to_beat / 50 or None)
    assert peaks == list(range(5, 300, 25))


def test_golpe_usa_solo_nivel_y_actualiza_el_color_entre_golpes(monkeypatch):
    from huebpm import zha

    session = ZhaSession(OutputConfig(max_fps=50))
    session.entities = ["light.moon"]
    request = Mock()
    monkeypatch.setattr(session, "_request", request)
    frames = [(0, (.4, 0, 0)), (.65, (0, 1, 0)), (.77, (0, .2, 0)), (.89, (0, 1, 0))]
    for now, color in frames:
        monkeypatch.setattr(zha.time, "monotonic", lambda t=now: t)
        assert session.send({0: color}, rhythmic_channels=(0,))
        wait_for_outputs(session)
    session.stop()
    payloads = [call.args[1] for call in request.call_args_list]
    assert [p["brightness"] for p in payloads] == [102, 255, 51, 255]
    assert [p.get("rgb_color") for p in payloads] == [[255, 0, 0], None, [0, 255, 0], None]
    assert payloads[2]["transition"] >= 0.1
    assert payloads[1]["transition"] == payloads[3]["transition"] == 0


def test_descenso_de_brillo_sin_cambio_de_color_entre_pulsos(monkeypatch):
    from huebpm import zha

    session = ZhaSession(OutputConfig(max_fps=50))
    session.entities = ["light.moon", "light.third_reality"]
    request = Mock()
    monkeypatch.setattr(session, "_request", request)
    # Niveles observados en HA. El último descenso deja menos de una décima.
    frames = [(0, 255, None), (.15, 79, .396), (.32, 41, .226),
              (.46, 26, .086), (.546, 255, None)]
    try:
        for now, level, remaining in frames:
            monkeypatch.setattr(zha.time, "monotonic", lambda t=now: t)
            rgb = (level / 255, 0, 0)
            assert session.send({0: rgb, 1: rgb}, next_beat_in=remaining, rhythmic_channels=(0, 1))
            wait_for_outputs(session)
    finally:
        session.stop()
    commands = [call.args[1] for call in request.call_args_list]
    for entity in session.entities:
        sent = [cmd for cmd in commands if cmd["entity_id"] == entity]
        assert [cmd["brightness"] for cmd in sent] == [255, 79, 41, 26, 255]
        assert [cmd["transition"] for cmd in sent] == [0, .1, .1, 0, 0]
        assert all("rgb_color" not in cmd for cmd in sent[1:])


def test_color_se_renueva_entre_beats_sin_alargar_el_siguiente_pico(monkeypatch):
    from huebpm import zha

    session = ZhaSession(OutputConfig(max_fps=50))
    session.entities = ["light.moon"]
    request = Mock()
    monkeypatch.setattr(session, "_request", request)
    try:
        for now, rgb, remaining in [(0, (1, 0, 0), None), (.24, (0, .3, 0), .18),
                                    (.42, (0, 0, 1), None)]:
            monkeypatch.setattr(zha.time, "monotonic", lambda t=now: t)
            assert session.send({0: rgb}, next_beat_in=remaining, rhythmic_channels=(0,))
            wait_for_outputs(session)
    finally:
        session.stop()
    changes = [call.args[1] for call in request.call_args_list]
    assert changes[1]["rgb_color"] == [0, 255, 0]
    assert .1 <= changes[1]["transition"] <= .18
    assert changes[2]["brightness"] == 255 and changes[2]["transition"] == 0


@pytest.mark.parametrize("guardado", [None, "caducado"])
def test_recuerda_token_validado_entre_sesiones(monkeypatch, guardado):
    from huebpm import zha

    monkeypatch.delenv("HA_TOKEN", raising=False)
    vault = Mock()
    vault.get_password.side_effect = [guardado, "nuevo"]
    monkeypatch.setattr(zha, "_windows_vault", lambda: vault)
    monkeypatch.setattr(zha.sys.stdin, "isatty", lambda: True)
    prompt = Mock(return_value="nuevo")
    monkeypatch.setattr(zha, "getpass", prompt)

    def inventory(session):
        if session.token != "nuevo":
            raise zha.TokenRechazado()
        return []

    monkeypatch.setattr(ZhaSession, "_inventory", inventory)
    for _ in range(2):
        assert ZhaSession(OutputConfig()).lights() == []
    prompt.assert_called_once()
    vault.set_password.assert_called_once_with("Hue BPM Sync - http://127.0.0.1:8123",
                                               "Home Assistant", "nuevo")


def test_ruta_por_ieee_color_brillo_y_limite(monkeypatch):
    session = ZhaSession(OutputConfig(lights=(MOON, SUN), max_fps=4))
    monkeypatch.setattr(session, "lights", lambda: [
        light("light.sun", SUN), light("light.r3", "other"), light("light.renamed", MOON),
    ])
    request = Mock()
    monkeypatch.setattr(session, "_request", request)
    times = iter([1, 1.1, 1.25, 1.5])
    monkeypatch.setattr("huebpm.zha.time.monotonic", lambda: next(times))
    session.start()
    frame = {0: (0.5, 0, 0), 1: (0, 0, 0)}
    assert session.send(frame)
    wait_for_outputs(session)
    calls = {call.args[1]["entity_id"]: call.args for call in request.call_args_list}
    assert calls["light.renamed"] == ("services/light/turn_on", {
        "entity_id": "light.renamed", "brightness": 128, "rgb_color": [255, 0, 0], "transition": 0,
    })
    assert calls["light.sun"] == ("services/light/turn_off", {
        "entity_id": "light.sun", "transition": 0,
    })
    assert session.send({0: (0, 1, 0), 1: (1, 0, 0)}) is None
    assert session.send(frame) is None
    assert request.call_count == 2
    assert session.send({0: (1, 0, 0), 1: (0, 0, 0)})
    session.stop()
    assert request.call_count == 3


@pytest.mark.parametrize("extra", [
    [], [dict(light("light.sun", SUN), state="unavailable")],
    [dict(light("light.sun", SUN), modes=["brightness"])],
    [light("light.sun1", SUN), light("light.sun2", SUN)],
])
def test_no_envia_a_otros_dispositivos_si_falta_un_canal(extra, monkeypatch):
    monkeypatch.setattr("huebpm.zha.time.sleep", lambda delay: None)
    session = ZhaSession(OutputConfig(lights=(MOON, SUN)))
    monkeypatch.setattr(session, "lights", lambda: [light("light.moon", MOON), *extra])
    with pytest.raises(ZhaError):
        session.start()
    assert not session.entities


def test_recupera_coordinador_una_vez_y_conserva_la_salida_protegida(monkeypatch, tmp_path):
    session = ZhaSession(OutputConfig(lights=(MOON,), guarded_lights={MOON: "light.moon"}))
    ready = light("light.moon_radio", MOON)
    retry = dict(ready, state="unavailable", entry_state="setup_retry", entry_id="entrada")
    monkeypatch.setattr(session, "lights", Mock(side_effect=[[retry], [retry], [ready]]))
    monkeypatch.setattr("huebpm.zha.time.sleep", lambda delay: None)
    monkeypatch.setattr("huebpm.zha.gettempdir", lambda: str(tmp_path))
    attach = Mock(return_value=True)
    monkeypatch.setattr("huebpm.zha.reattach_coordinator", attach)
    request = Mock(return_value=Mock(text="true"))
    monkeypatch.setattr(session, "_request", request)
    try:
        session.start()
        assert session.entities == ["light.moon"]
        attach.assert_called_once_with(session.config.url, "entrada")
        assert [c.args[0] for c in request.call_args_list] == [
            "config/config_entries/entry/entrada/reload", "template",
        ]
    finally:
        session.stop()


def test_sync_zha_sin_credenciales_hue(monkeypatch):
    from test_sync import ejecutar_frames

    from huebpm.cli import sync
    from huebpm.config import Config
    from huebpm.state import AudioState

    cfg = Config(output=OutputConfig(backend="zha", url="http://test.invalid", lights=(MOON, SUN)))
    monkeypatch.setattr(ZhaSession, "lights", lambda self: [
        light("light.moon", MOON), light("light.sun", SUN),
    ])
    request = Mock()
    monkeypatch.setattr(ZhaSession, "_request", request)
    ejecutar_frames(monkeypatch, [AudioState(silent=True)], [100, 101], cfg=cfg)
    assert sorted(call.args[1]["entity_id"] for call in request.call_args_list) == ["light.moon", "light.sun"]
    assert sync.run_sync(cfg, area_id="area-hue") == 1


def test_dos_timeouts_del_mismo_frame_se_cuentan_una_vez(monkeypatch):
    session = ZhaSession(OutputConfig())
    session.entities = ["light.moon", "light.third_reality"]
    post = Mock(side_effect=requests.ReadTimeout("prueba"))
    monkeypatch.setattr(requests.Session, "post", post)
    try:
        assert session.send(dict.fromkeys((0, 1), (.25, .5, 1)))
    finally:
        session.stop()
    assert session.failed_frames == 1
    assert sorted(call.kwargs["json"]["entity_id"] for call in post.call_args_list) == session.entities


def test_un_solo_emisor_por_entidad_hasta_que_se_cierre(monkeypatch):
    inventory = [light("light.test_guard_moon", MOON)]
    monkeypatch.setattr(ZhaSession, "lights", lambda self: inventory)
    first = ZhaSession(OutputConfig(lights=(MOON,)))
    other = ZhaSession(OutputConfig(lights=("light.test_guard_moon",)))
    try:
        first.start()
        with pytest.raises(ZhaError, match="sesión"):
            other.start()
        first.stop()
        other.start()
    finally:
        first.stop()
        other.stop()


def test_moon_siempre_usa_la_luz_protegida_incluso_al_elegir_la_radio(monkeypatch, tmp_path):
    monkeypatch.setattr("huebpm.zha.gettempdir", lambda: str(tmp_path))
    cfg = OutputConfig(lights=("light.moon_radio", SUN), guarded_lights={MOON: "light.moon"})
    session = ZhaSession(cfg)
    monkeypatch.setattr(session, "lights", lambda: [
        light("light.moon_radio", MOON), light("light.r3", SUN),
    ])
    request = Mock(return_value=Mock(text="true"))
    monkeypatch.setattr(session, "_request", request)
    try:
        session.start()
        assert session.entities == ["light.moon", "light.r3"]
        request.reset_mock()
        assert session.send(dict.fromkeys((0, 1), (0, .2, .5)))
        wait_for_outputs(session)
        assert sorted(call.args[1]["entity_id"] for call in request.call_args_list) == ["light.moon", "light.r3"]
    finally:
        session.stop()


def test_no_usa_la_radio_si_falta_la_luz_protegida(monkeypatch):
    session = ZhaSession(OutputConfig(lights=(MOON,), guarded_lights={MOON: "light.moon"}))
    monkeypatch.setattr(session, "lights", lambda: [light("light.moon_radio", MOON)])
    request = Mock(return_value=Mock(text="false"))
    monkeypatch.setattr(session, "_request", request)
    try:
        with pytest.raises(ZhaError, match="protegida"):
            session.start()
        assert not session.entities
        assert all(c.args[0] == "template" for c in request.call_args_list)
    finally:
        session.stop()
