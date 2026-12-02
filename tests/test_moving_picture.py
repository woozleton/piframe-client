"""A slideshow may carry `moving`: a picture's prepared clip and how it plays (`gap`, `random`, `sound`); the frame
says it can with `moving_picture` in its features. The page's side is in test_kiosk_page.py; these cover what the
client hands it."""
from __future__ import annotations

import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

# Make the repo root importable regardless of how pytest is invoked.
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import piframe_client  # noqa: E402
from piframe_client import NAS_ROOT, PiFrameClient  # noqa: E402

A = f"{NAS_ROOT}/a.jpg"
B = f"{NAS_ROOT}/b.jpg"
CLIP = f"{NAS_ROOT}/_moving/a.mp4"
DEFAULTS = {"gap": 60, "random": True, "sound": False}


def test_moving_picture_is_a_feature():
    assert "moving_picture" in piframe_client.CLIENT_FEATURES


class FakeRenderer:
    def __init__(self):
        self.calls = []
        self.slideshow_active = False
        self.slideshow_images = []

    def play_slideshow(self, items, interval, **kw):
        self.calls.append({"items": list(items), "interval": interval, **kw})
        self.slideshow_active = True
        self.slideshow_images = list(items)
        return True


def make_client():
    client = object.__new__(PiFrameClient)
    client.renderer = FakeRenderer()
    client.current_playlist_name = ""
    client.current_playlist_id = ""
    client.current_slideshow = []
    client.current_interval = 0.0
    client.current_shuffle = False
    client.current_sync = None
    client.current_video_mode = None
    client.current_moving = {}
    client.current_video_sync = None
    client.current_video = ""
    client.playback_state = "idle"
    client.slideshow_started_at = 0.0
    client._send_render_command = lambda *a, **kw: None
    return client


def slideshow(**params):
    base = {"images": [A, B], "interval": 10, "playlist_id": "p1"}
    return {"cmd": "slideshow", "params": {**base, **params}}


def send(client, msg):
    client._handle_slideshow(msg, msg["params"])


@pytest.fixture(autouse=True)
def quiet_events(monkeypatch):
    marks = []
    monkeypatch.setattr(piframe_client, "BROWSER_EVENT_STATE", SimpleNamespace(
        clear_slideshow_index=lambda: marks.append("clear"), set_paused=lambda flag: None))
    return marks


def test_moving_reaches_the_renderer_keyed_by_the_normalized_picture():
    client = make_client()
    send(client, slideshow(moving={A: {"clip": CLIP, "gap": "turn", "random": False, "sound": True}}))
    want = {A: {"clip": CLIP, "gap": "turn", "random": False, "sound": True}}
    assert client.renderer.calls[-1]["moving"] == want
    assert client.current_moving == want


def test_moving_is_read_from_the_top_level_too_and_a_bare_string_takes_the_defaults():
    client = make_client()
    msg = {"cmd": "slideshow", "moving": {A: CLIP}, "params": slideshow()["params"]}
    send(client, msg)
    assert client.renderer.calls[-1]["moving"] == {A: {"clip": CLIP, **DEFAULTS}}


def test_entries_and_clip_paths_are_normalized_like_media_paths():
    client = make_client()
    unc_pic, unc_clip = "//nas/share/a.jpg", "//nas/share/_moving/a.mp4"
    send(client, slideshow(images=[unc_pic, B], moving={unc_pic: {"clip": unc_clip}}))
    assert client.renderer.calls[-1]["moving"] == {A: {"clip": CLIP, **DEFAULTS}}


@pytest.mark.parametrize("bad", ["x", 5, ["a"], True])
def test_a_moving_that_is_not_an_object_counts_as_absent(bad):
    client = make_client()
    send(client, slideshow(moving=bad))
    assert client.renderer.calls[-1]["moving"] == {}


def test_unknown_keys_and_entries_without_a_clip_are_dropped():
    client = make_client()
    send(client, slideshow(moving={
        f"{NAS_ROOT}/other.jpg": CLIP,   # not in images
        B: {"gap": 20},                  # no clip
        A: {"clip": ""},                 # empty clip
    }))
    assert client.renderer.calls[-1]["moving"] == {}


@pytest.mark.parametrize("gap,want", [
    (0, 0), (20, 20), (3, 3), (3600, 3600), (12.5, 12.5), ("turn", "turn"),
    (None, 60), (-5, 60), (2, 60), (3601, 60), ("60", 60), ("always", 60), (True, 60), ([20], 60),
])
def test_a_missing_or_bad_gap_is_60(gap, want):
    client = make_client()
    send(client, slideshow(moving={A: {"clip": CLIP, "gap": gap}}))
    assert client.renderer.calls[-1]["moving"][A]["gap"] == want


def test_a_missing_or_bad_random_is_on_and_sound_is_off():
    client = make_client()
    send(client, slideshow(moving={A: {"clip": CLIP, "random": "no", "sound": "yes"}}))
    assert client.renderer.calls[-1]["moving"][A] == {"clip": CLIP, **DEFAULTS}
    send(client, slideshow(moving={A: {"clip": CLIP}}))
    assert client.renderer.calls[-1]["moving"][A] == {"clip": CLIP, **DEFAULTS}


def test_an_identical_resend_is_skipped_but_a_new_pairing_or_setting_is_applied():
    client = make_client()
    send(client, slideshow())
    send(client, slideshow(moving={A: CLIP}))                       # a pairing appears
    assert len(client.renderer.calls) == 2
    send(client, slideshow(moving={A: CLIP}))                       # unchanged: skipped
    assert len(client.renderer.calls) == 2
    for setting in ({"gap": 20}, {"random": False}, {"sound": True}):
        send(client, slideshow(moving={A: {"clip": CLIP, **setting}}))
    assert len(client.renderer.calls) == 5
    send(client, slideshow())                                       # the pairing goes
    assert len(client.renderer.calls) == 6
    assert client.renderer.calls[-1]["moving"] == {}


def test_a_lap_resend_with_a_changed_pairing_is_still_continuous(quiet_events):
    sync = {"mode": "clock", "length": 2}
    client = make_client()
    send(client, slideshow(sync=sync))
    assert quiet_events == ["clear"]
    send(client, slideshow(sync=sync, images=[B, A], moving={A: {"clip": CLIP, "gap": 20}}))
    assert quiet_events == ["clear"]
    assert client.renderer.calls[-1]["moving"] == {A: {"clip": CLIP, "gap": 20, "random": True, "sound": False}}


def test_the_page_state_carries_moving_on_the_picture_item_only(monkeypatch):
    # The frame's paths are POSIX; Path.as_uri() refuses them on Windows.
    monkeypatch.setattr(piframe_client, "_media_file_src", lambda path: "file://" + path)
    renderer = object.__new__(piframe_client.BrowserController)
    moving = {A: {"clip": CLIP, "gap": 0, "random": False, "sound": True},
              f"{NAS_ROOT}/v.mp4": {"clip": CLIP, **DEFAULTS}}
    picture = renderer._make_slide_item(A, moving)
    assert picture["kind"] == "image"
    assert picture["src"] == "file://" + A
    assert picture["moving"] == {"clip": "file://" + CLIP, "gap": 0, "random": False, "sound": True}
    assert "moving" not in renderer._make_slide_item(f"{NAS_ROOT}/v.mp4", moving)   # a video stays a video
    assert "moving" not in renderer._make_slide_item(B, moving)
    assert "moving" not in renderer._make_slide_item(A, None)


def test_play_slideshow_threads_it_to_the_page_state():
    calls = []
    renderer = SimpleNamespace(
        _set_items_state=lambda **kw: calls.append(kw) or True,
        _pick_existing_idle_media=lambda path: "",
    )
    moving = {A: {"clip": CLIP, **DEFAULTS}}
    piframe_client.BrowserController.play_slideshow(renderer, [A, B], 10.0, moving=moving)
    piframe_client.BrowserController.play_slideshow(renderer, [A, B], 10.0)
    assert [c["moving"] for c in calls] == [moving, None]
