"""A slideshow may carry `moving`: a picture's prepared file (each of its clips a segment), and how it plays (`gap`,
`random`, `shuffle`, `sound`); the frame says it can with `moving_picture` in its features. The page's side is in
test_kiosk_page.py; these cover what the client hands it."""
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
SEGS = [[0.1, 2.35], [2.6, 5.85]]
DEFAULTS = {"gap": 60, "random": True, "shuffle": True, "sound": False}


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


def value(**over):
    return {"clip": CLIP, "segments": SEGS, **over}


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
    send(client, slideshow(moving={A: value(gap="turn", random=False, shuffle=False, sound=True)}))
    want = {A: {"clip": CLIP, "segments": SEGS, "gap": "turn", "random": False, "shuffle": False, "sound": True}}
    assert client.renderer.calls[-1]["moving"] == want
    assert client.current_moving == want


def test_moving_is_read_from_the_top_level_too_with_the_defaults():
    client = make_client()
    msg = {"cmd": "slideshow", "moving": {A: value()}, "params": slideshow()["params"]}
    send(client, msg)
    assert client.renderer.calls[-1]["moving"] == {A: {"clip": CLIP, "segments": SEGS, **DEFAULTS}}


def test_entries_and_file_paths_are_normalized_like_media_paths():
    client = make_client()
    unc_pic, unc_clip = "//nas/share/a.jpg", "//nas/share/_moving/a.mp4"
    send(client, slideshow(images=[unc_pic, B], moving={unc_pic: {"clip": unc_clip, "segments": SEGS}}))
    assert client.renderer.calls[-1]["moving"] == {A: {"clip": CLIP, "segments": SEGS, **DEFAULTS}}


@pytest.mark.parametrize("bad", ["x", 5, ["a"], True])
def test_a_moving_that_is_not_an_object_counts_as_absent(bad):
    client = make_client()
    send(client, slideshow(moving=bad))
    assert client.renderer.calls[-1]["moving"] == {}


def test_unknown_keys_entries_without_a_file_and_bare_strings_are_dropped():
    client = make_client()
    send(client, slideshow(moving={
        f"{NAS_ROOT}/other.jpg": value(),   # not in images
        B: {"segments": SEGS},              # no file
        A: CLIP,                            # a bare string has no segments
    }))
    assert client.renderer.calls[-1]["moving"] == {}
    send(client, slideshow(moving={A: value(clip="")}))
    assert client.renderer.calls[-1]["moving"] == {}


@pytest.mark.parametrize("segments", [None, "x", [], [[3, 1]], [[2, 2]], [[-1, 2]], [[0.1]], [[0.1, 2, 3]],
                                      [["0", "2"]], [[True, 2]], [[0, float("nan")]], [[0, float("inf")]], {"a": 1}])
def test_a_value_without_usable_segments_is_dropped(segments):
    client = make_client()
    send(client, slideshow(moving={A: value(segments=segments)}))
    assert client.renderer.calls[-1]["moving"] == {}


def test_only_the_usable_segments_are_kept_in_order():
    client = make_client()
    send(client, slideshow(moving={A: value(segments=[[0.1, 2], [5, 4], "x", [3, 6.5], [0, 1]])}))
    assert client.renderer.calls[-1]["moving"][A]["segments"] == [[0.1, 2.0], [3.0, 6.5], [0.0, 1.0]]


@pytest.mark.parametrize("gap,want", [
    (0, 0), (20, 20), (3, 3), (3600, 3600), (12.5, 12.5), ("turn", "turn"),
    (None, 60), (-5, 60), (2, 60), (3601, 60), ("60", 60), ("always", 60), (True, 60), ([20], 60),
])
def test_a_missing_or_bad_gap_is_60(gap, want):
    client = make_client()
    send(client, slideshow(moving={A: value(gap=gap)}))
    assert client.renderer.calls[-1]["moving"][A]["gap"] == want


def test_a_missing_or_bad_random_or_shuffle_is_on_and_sound_is_off():
    client = make_client()
    send(client, slideshow(moving={A: value(random="no", shuffle=0, sound="yes")}))
    assert client.renderer.calls[-1]["moving"][A] == {"clip": CLIP, "segments": SEGS, **DEFAULTS}
    send(client, slideshow(moving={A: value()}))
    assert client.renderer.calls[-1]["moving"][A] == {"clip": CLIP, "segments": SEGS, **DEFAULTS}


def test_an_identical_resend_is_skipped_but_a_new_pairing_file_segments_or_setting_is_applied():
    client = make_client()
    send(client, slideshow())
    send(client, slideshow(moving={A: value()}))                          # a pairing appears
    assert len(client.renderer.calls) == 2
    send(client, slideshow(moving={A: value()}))                          # unchanged: skipped
    assert len(client.renderer.calls) == 2
    changes = ({"gap": 20}, {"random": False}, {"shuffle": False}, {"sound": True},
               {"segments": [[0.1, 2.35]]}, {"clip": f"{NAS_ROOT}/_moving/a2.mp4"})
    for change in changes:
        send(client, slideshow(moving={A: value(**change)}))
    assert len(client.renderer.calls) == 2 + len(changes)
    send(client, slideshow())                                             # the pairing goes
    assert len(client.renderer.calls) == 3 + len(changes)
    assert client.renderer.calls[-1]["moving"] == {}


def test_a_lap_resend_with_a_changed_pairing_is_still_continuous(quiet_events):
    sync = {"mode": "clock", "length": 2}
    client = make_client()
    send(client, slideshow(sync=sync))
    assert quiet_events == ["clear"]
    send(client, slideshow(sync=sync, images=[B, A], moving={A: value(gap=20)}))
    assert quiet_events == ["clear"]
    assert client.renderer.calls[-1]["moving"] == {A: {"clip": CLIP, "segments": SEGS, **DEFAULTS, "gap": 20}}


def test_the_page_state_carries_moving_on_the_picture_item_only(monkeypatch):
    # The frame's paths are POSIX; Path.as_uri() refuses them on Windows.
    monkeypatch.setattr(piframe_client, "_media_file_src", lambda path: "file://" + path)
    renderer = object.__new__(piframe_client.BrowserController)
    spec = {"clip": CLIP, "segments": SEGS, "gap": 0, "random": False, "shuffle": False, "sound": True}
    moving = {A: spec, f"{NAS_ROOT}/v.mp4": {**spec, "gap": 60}}
    picture = renderer._make_slide_item(A, moving)
    assert picture["kind"] == "image"
    assert picture["src"] == "file://" + A
    assert picture["moving"] == {**spec, "clip": "file://" + CLIP}
    assert "moving" not in renderer._make_slide_item(f"{NAS_ROOT}/v.mp4", moving)   # a video stays a video
    assert "moving" not in renderer._make_slide_item(B, moving)
    assert "moving" not in renderer._make_slide_item(A, None)


def test_play_slideshow_threads_it_to_the_page_state():
    calls = []
    renderer = SimpleNamespace(
        _set_items_state=lambda **kw: calls.append(kw) or True,
        _pick_existing_idle_media=lambda path: "",
    )
    moving = {A: {"clip": CLIP, "segments": SEGS, **DEFAULTS}}
    piframe_client.BrowserController.play_slideshow(renderer, [A, B], 10.0, moving=moving)
    piframe_client.BrowserController.play_slideshow(renderer, [A, B], 10.0)
    assert [c["moving"] for c in calls] == [moving, None]
