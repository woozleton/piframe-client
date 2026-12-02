"""A slideshow may hold videos and carry `video_mode` ("loop" / "once"); the frame says it can with `slide_video` in
its features. The page's side is in test_kiosk_page.py; these cover what the client hands it."""
from __future__ import annotations

import sys
from pathlib import Path
from types import SimpleNamespace

# Make the repo root importable regardless of how pytest is invoked.
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import piframe_client  # noqa: E402
from piframe_client import PiFrameClient  # noqa: E402


def test_slide_video_is_a_feature():
    assert "slide_video" in piframe_client.CLIENT_FEATURES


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
    client.current_video_sync = None
    client.current_video = ""
    client.playback_state = "idle"
    client.slideshow_started_at = 0.0
    client._send_render_command = lambda *a, **kw: None
    return client


def slideshow(**params):
    base = {"images": ["/mnt/nas/a.jpg", "/mnt/nas/v.mp4"], "interval": 10, "playlist_id": "p1"}
    return {"cmd": "slideshow", "params": {**base, **params}}


def send(client, msg):
    client._handle_slideshow(msg, msg["params"])


def test_video_mode_reaches_the_page_and_the_state(monkeypatch):
    monkeypatch.setattr(piframe_client, "BROWSER_EVENT_STATE", SimpleNamespace(
        clear_slideshow_index=lambda: None, set_paused=lambda flag: None))
    for mode in ("loop", "once"):
        client = make_client()
        send(client, slideshow(video_mode=mode))
        assert client.renderer.calls[-1]["video_mode"] == mode
        assert client.current_video_mode == mode
    # From the top level too, like the other fields.
    client = make_client()
    msg = {"cmd": "slideshow", "video_mode": "loop", "params": slideshow()["params"]}
    send(client, msg)
    assert client.renderer.calls[-1]["video_mode"] == "loop"


def test_a_bad_video_mode_counts_as_absent(monkeypatch):
    monkeypatch.setattr(piframe_client, "BROWSER_EVENT_STATE", SimpleNamespace(
        clear_slideshow_index=lambda: None, set_paused=lambda flag: None))
    for bad in ("LOOP", "repeat", 1, ["loop"], {"mode": "loop"}, ""):
        client = make_client()
        send(client, slideshow(video_mode=bad))
        assert client.renderer.calls[-1]["video_mode"] is None, bad
    client = make_client()
    send(client, slideshow())
    assert client.renderer.calls[-1]["video_mode"] is None


def test_once_ignores_a_sync_and_free_runs(monkeypatch, capsys):
    monkeypatch.setattr(piframe_client, "BROWSER_EVENT_STATE", SimpleNamespace(
        clear_slideshow_index=lambda: None, set_paused=lambda flag: None))
    sync = {"mode": "clock", "length": 2}
    client = make_client()
    send(client, slideshow(video_mode="once", sync=sync))
    assert client.renderer.calls[-1]["sync"] is None
    assert client.current_sync is None
    assert "slideshow_sync_ignored | reason=video_mode_once" in capsys.readouterr().out
    client = make_client()
    send(client, slideshow(video_mode="loop", sync=sync))
    assert client.renderer.calls[-1]["sync"] == sync


def test_an_identical_resend_is_skipped_but_a_new_mode_or_playlist_id_is_not(monkeypatch):
    monkeypatch.setattr(piframe_client, "BROWSER_EVENT_STATE", SimpleNamespace(
        clear_slideshow_index=lambda: None, set_paused=lambda flag: None))
    client = make_client()
    send(client, slideshow(video_mode="loop"))
    send(client, slideshow(video_mode="loop"))
    assert len(client.renderer.calls) == 1
    send(client, slideshow(video_mode="once"))
    assert len(client.renderer.calls) == 2
    # The same list under another playlist id is applied (the id was once
    # compared after it had been overwritten, so it never counted).
    send(client, slideshow(video_mode="once", playlist_id="p2"))
    assert len(client.renderer.calls) == 3
    send(client, slideshow(video_mode="once", playlist_id="p2"))
    assert len(client.renderer.calls) == 3


def test_a_lap_resend_with_a_new_mode_is_a_restart(monkeypatch):
    marks = []
    monkeypatch.setattr(piframe_client, "BROWSER_EVENT_STATE", SimpleNamespace(
        clear_slideshow_index=lambda: marks.append("clear"), set_paused=lambda flag: None))
    sync = {"mode": "clock", "length": 2}
    client = make_client()
    send(client, slideshow(video_mode="loop", sync=sync))
    assert marks == ["clear"]
    # A lap's fresh row, same mode: continuous.
    send(client, slideshow(video_mode="loop", sync=sync, images=["/mnt/nas/v.mp4", "/mnt/nas/a.jpg"]))
    assert marks == ["clear"]
    # The same playlist now without video_mode: a restart.
    send(client, slideshow(sync=sync))
    assert marks == ["clear", "clear"]


def test_play_slideshow_threads_it_to_the_page_state():
    calls = []
    renderer = SimpleNamespace(
        _set_items_state=lambda **kw: calls.append(kw) or True,
        _pick_existing_idle_media=lambda path: "",
    )
    piframe_client.BrowserController.play_slideshow(renderer, ["/mnt/nas/v.mp4"], 10.0, video_mode="loop")
    piframe_client.BrowserController.play_slideshow(renderer, ["/mnt/nas/v.mp4"], 10.0)
    assert [c["video_mode"] for c in calls] == ["loop", None]
