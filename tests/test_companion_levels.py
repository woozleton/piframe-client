"""A frame's music starts at the volume and mute the frame had saved, never at the companion's default."""
import os
import sys

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))  # noqa: E402

import piframe_client  # noqa: E402


class _Renderer:
    def __init__(self, volume, mute):
        self._last_volume = volume
        self._last_mute = mute


def _companion():
    return piframe_client.MpvCompanion(piframe_client.ClockSync())


@pytest.mark.parametrize("volume,mute,want_volume,want_muted", [
    (10.0, False, 10.0, False),
    (100.0, False, 100.0, False),
    (40.0, True, 40.0, True),
    (0.0, False, 0.0, True),          # a volume of 0 is muted, as a volume command makes it
    (250.0, False, 100.0, False),     # held within 0 to 100
])
def test_the_music_starts_where_the_frame_was_saved(volume, mute, want_volume, want_muted):
    companion = _companion()
    piframe_client._adopt_saved_levels(companion, _Renderer(volume, mute))
    assert companion._last_volume == want_volume
    assert companion._last_muted is want_muted


def test_junk_leaves_the_music_as_it_was():
    companion = _companion()
    before = (companion._last_volume, companion._last_muted)
    piframe_client._adopt_saved_levels(companion, _Renderer("loud", False))
    piframe_client._adopt_saved_levels(companion, object())
    assert (companion._last_volume, companion._last_muted) == before


def test_no_player_is_started_for_it(monkeypatch):
    companion = _companion()
    sent = []
    monkeypatch.setattr(companion, "_send_command", lambda cmd: sent.append(cmd) or True)
    piframe_client._adopt_saved_levels(companion, _Renderer(10.0, False))
    assert sent == [] and companion.process is None
