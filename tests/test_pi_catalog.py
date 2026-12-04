import json
from dataclasses import asdict
from types import SimpleNamespace

import pytest

from huebpm.media import Track
from huebpm.pi_catalog import resolve_on_pi


def test_ssh_sends_track_as_data_and_reads_remote_grid(monkeypatch):
    track = Track("Björk", "It's Oh So Quiet", 218)
    monkeypatch.setenv("HUE_SYNC_PI_HOST", "music-pi")

    def ssh(command, **kwargs):
        assert command[-2] == "music-pi"
        assert track.title not in " ".join(command)
        assert json.loads(kwargs["input"]) == asdict(track)
        return SimpleNamespace(returncode=0, stdout=b'{"beats":[0,0.5,1,1.5,2],"bpm":120,"recording":"r"}')

    monkeypatch.setattr("huebpm.pi_catalog.subprocess.run", ssh)
    data = resolve_on_pi(track)
    assert data.bpm == 120 and data.beats == (0, 0.5, 1, 1.5, 2)


def test_unreachable_pi_does_not_create_windows_catalog(monkeypatch, tmp_path):
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    monkeypatch.setattr("huebpm.pi_catalog.subprocess.run", lambda *a, **kw:
                        SimpleNamespace(returncode=255, stderr=b"unreachable"))
    with pytest.raises(RuntimeError, match="unreachable"):
        resolve_on_pi(Track("Artista", "Pista", 180))
    assert not list(tmp_path.iterdir())
