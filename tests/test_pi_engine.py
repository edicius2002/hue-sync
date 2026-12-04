import base64
import io
from types import SimpleNamespace
from unittest.mock import Mock

import numpy as np
import pytest

from huebpm import pi_relay
from huebpm.audio.capture import DeviceInfo
from huebpm.audio.ringbuffer import RingBuffer
from huebpm.config import Config
from huebpm.media import Playback, Track
from huebpm.pi_engine import FrameOutput, read_message, write_message
from huebpm.pi_relay import AudioGap, AudioRelay, PlaybackRelay
from huebpm.zha import ZhaSession


def test_frame_carries_pcm_playback_and_real_delivery_result(monkeypatch):
    monkeypatch.setattr("time.perf_counter", lambda: 3.0)
    reader, writer = io.BytesIO(), io.BytesIO()
    pc, pi = RingBuffer(40), RingBuffer(40)
    audio = AudioRelay(pc, 48000)
    pc.write(np.array([0.25, -0.5], dtype=np.float32))
    media = PlaybackRelay()
    track = Track("Björk", "Pista", 240)
    media.publish(Playback(track, "player", 20, 2.8, 1.0))
    write_message(
        reader, {"pcm": audio.packet(), "delivered": None, "failed": 2, **media.changes()}
    )
    reader.seek(0)
    received = []
    output = FrameOutput(
        reader, writer, SimpleNamespace(buffer=pi), SimpleNamespace(publish=received.append)
    )
    monkeypatch.setattr("time.perf_counter", lambda: 900.0)
    assert output.send({0: (1, 0, 0)}, rhythmic_channels=(0,)) is None
    assert output.failed_frames == 2
    assert received[0].at(900) == pytest.approx(20.2)
    assert received[0].track == track
    np.testing.assert_array_equal(pi.read_since(0, 10)[0], [0.25, -0.5])
    writer.seek(0)
    assert read_message(writer)["options"] == {"rhythmic_channels": [0]}
    assert media.changes() == {}
    media.publish(None)
    assert media.changes() == {"playback": None}


def test_paused_audio_feeds_silence_and_a_backlog_requests_resync(monkeypatch):
    monkeypatch.setattr("time.perf_counter", lambda: 100.0)
    pc = RingBuffer(1000)
    audio = AudioRelay(pc, 1000)
    monkeypatch.setattr("time.perf_counter", lambda: 100.15)
    assert base64.b64decode(audio.packet()) == bytes(4 * 150)
    pc.write(np.ones(251, dtype=np.float32))
    with pytest.raises(AudioGap):
        audio.packet()


@pytest.mark.parametrize("reply", [None, b"", b"not-json\n", b'{"engine":2}\n'])
def test_unavailable_engine_starts_windows_with_same_options(monkeypatch, reply):
    cfg = Config()
    monkeypatch.setattr(pi_relay, "resolve_device", lambda *args: SimpleNamespace(name="JBL"))
    monkeypatch.setattr(pi_relay, "LoopbackCapture", lambda *args: None)
    proc = SimpleNamespace(
        stdout=io.BytesIO(reply or b""),
        stdin=io.BytesIO(),
        wait=lambda timeout: 255,
        kill=lambda: None,
    )

    def ssh(*args, **kwargs):
        if reply is None:
            raise FileNotFoundError("ssh")
        return proc

    def local(config, duration, mode, area, dry_run, beat_maps):
        assert config is cfg and (duration, mode, area, dry_run, beat_maps) == (
            8,
            "combo",
            None,
            True,
            False,
        )
        assert reply is None or proc.stdout.closed
        return 7

    monkeypatch.setattr(pi_relay.subprocess, "Popen", ssh)
    monkeypatch.setattr(pi_relay, "run_sync", local)
    assert pi_relay.run_pi_sync(cfg, 8, "combo", None, True) == 7


def test_audio_device_error_is_reported_without_starting_another_engine(monkeypatch):
    def missing_device(*args):
        raise ValueError("JBL desconectado")

    monkeypatch.setattr(pi_relay, "resolve_device", missing_device)
    monkeypatch.setattr(pi_relay, "run_sync", lambda *args, **kwargs: pytest.fail("otro motor"))
    assert pi_relay.run_pi_sync(Config(), None, None, None, True) == 1


def test_unavailable_zha_is_reported_before_ssh(monkeypatch, capsys):
    wait = Mock()
    monkeypatch.setattr("huebpm.zha.time.sleep", wait)
    cfg = Config()
    cfg.output.backend = "zha"
    cfg.output.lights = ("light.moon_radio",)
    monkeypatch.setattr(pi_relay, "resolve_device", lambda *args: SimpleNamespace(name="JBL"))
    monkeypatch.setattr(pi_relay, "LoopbackCapture", lambda *args: None)
    monkeypatch.setattr(pi_relay, "_connect_engine", lambda *args: pytest.fail("SSH prematuro"))
    monkeypatch.setattr(ZhaSession, "lights", lambda self: [{
        "entity": "light.moon_radio", "ieee": "00:17:88:01:0e:c7:2c:44",
        "state": "unavailable", "modes": ["xy"], "entry_state": "setup_retry",
    }])
    assert pi_relay.run_pi_sync(cfg, None, None, None, False) == 1
    output = capsys.readouterr().out
    assert "light.moon_radio" in output and "coordinador" in output
    assert "SSH" not in output
    assert wait.call_count == 3


@pytest.mark.parametrize(("status", "expected"), [(0, 0), (1, 7), (130, 130), (255, 7)])
def test_remote_exit_after_first_frame(monkeypatch, status, expected):
    device = DeviceInfo(0, "JBL", 48000, 2)
    capture = Mock(buffer=RingBuffer(48000))
    session = Mock(failed_frames=0)
    session.send.return_value = True
    proc = Mock(stdout=io.BytesIO(b'{"colors":{"0":[0,0,0]},"options":{}}\n'), stdin=io.BytesIO())
    proc.wait.return_value = status
    monkeypatch.setattr(pi_relay, "resolve_device", lambda *args: device)
    monkeypatch.setattr(pi_relay, "LoopbackCapture", lambda *args: capture)
    monkeypatch.setattr(pi_relay, "open_output", lambda *args: (session, 1))
    monkeypatch.setattr(pi_relay, "_connect_engine", lambda *args: (proc, "pi"))

    def local(cfg, duration, mode, area, dry_run, beat_maps):
        capture.stop.assert_called_once()
        session.stop.assert_called_once()
        assert 0 < duration <= 8
        return 7

    fallback = Mock(side_effect=local)
    monkeypatch.setattr(pi_relay, "run_sync", fallback)
    assert pi_relay.run_pi_sync(Config(), 8, None, None, False, beat_maps=False) == expected
    assert fallback.call_count == (expected == 7)
