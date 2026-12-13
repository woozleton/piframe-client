"""A scripted creature's sound cues: the extractor keeps the good ones (a bad cue dropped alone, at most 32, never
on a creature that isn't scripted, never in what the page gets), and SpriteSound plays each as its own `paplay` at
its moment, with a silent keep-awake `pacat` around them. A fake clock and a fake process starter: no real sound,
no real sleep."""
from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

# Make the repo root importable regardless of how pytest is invoked.
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import pytest  # noqa: E402

import piframe_client  # noqa: E402
from piframe_client import PiFrameClient, SpriteSound  # noqa: E402

T = 1700000000.0
ROOT = piframe_client.NAS_ROOT
LEAD = piframe_client.SOUND_LEAD_S


@pytest.fixture(autouse=True)
def _local_src(monkeypatch):
    # The file:// src is the kiosk's own business (Path.as_uri on the Pi); anything but an absolute path is refused.
    def src(url):
        if not url.startswith("/"):
            raise ValueError(url)
        return "file://" + url

    monkeypatch.setattr(piframe_client, "_media_file_src", src)


# --- the extractor -----------------------------------------------------------------------------------------------
def _wav(name):
    return f"{ROOT}/_mural/sounds/{name}.wav"


def _pic(name):
    return {"kind": "image", "url": f"{ROOT}/_mural/sprites/{name}.png", "w": 200, "h": 300}


def _cues():
    return [
        {"t": T + 5, "url": _wav("giggle"), "gain": 1},
        {"t": T + 8, "url": _wav("wave")},
        {"t": T + 10, "url": _wav("boing"), "gain": 0.5},
    ]


def _entity(cues=None, **extra):
    segments = [
        {"t0": T + 5, "t1": T + 8, "from": [0.1, 0.5], "to": [0.3, 0.5], "sprite": _pic("peek")},
        {"t0": T + 8, "t1": T + 11, "from": [0.3, 0.5], "to": [1.5, -0.2], "sprite": _pic("leap")},
    ]
    raw = {"id": "elf", "sprite": _pic("peek"), "motion": {"mode": "script", "segments": segments},
           "until": T + 13, **extra}
    raw["cues"] = _cues() if cues is None else cues
    return raw


def _extract(raw):
    return PiFrameClient._extract_sprite_entity(0, raw)


def test_a_good_cue_list_is_kept():
    cues = _cues()
    cues[0]["extra"] = "x"
    entity = _extract(_entity(cues))
    assert entity["cues"] == [
        {"t": T + 5, "url": _wav("giggle"), "gain": 1.0},
        {"t": T + 8, "url": _wav("wave"), "gain": 1.0},
        {"t": T + 10, "url": _wav("boing"), "gain": 0.5},
    ]
    # The rest of the creature is exactly what it is without cues.
    without = _extract(_entity([]))
    assert "cues" not in without
    assert {k: v for k, v in entity.items() if k != "cues"} == without


def test_a_share_path_maps_onto_the_media_root_like_a_sprite_url():
    entity = _extract(_entity([{"t": T + 5, "url": "//nas-example/media/_mural/sounds/a.WAV"}]))
    assert entity["cues"] == [{"t": T + 5, "url": f"{ROOT}/_mural/sounds/a.WAV", "gain": 1.0}]


@pytest.mark.parametrize("gain,kept", [(0, 0.0), (2, 2.0), (-1, 0.0), (5, 2.0), (1.5, 1.5)])
def test_gain_is_held_within_zero_to_two(gain, kept):
    entity = _extract(_entity([{"t": T + 5, "url": _wav("a"), "gain": gain}]))
    assert entity["cues"][0]["gain"] == kept


BAD_CUES = {
    "not_object": ("giggle", "cue_not_object"),
    "t_missing": ({"url": _wav("a")}, "cue_t"),
    "t_text": ({"t": "1700000005", "url": _wav("a")}, "cue_t"),
    "t_bool": ({"t": True, "url": _wav("a")}, "cue_t"),
    "t_nan": ({"t": float("nan"), "url": _wav("a")}, "cue_t"),
    "t_inf": ({"t": float("inf"), "url": _wav("a")}, "cue_t"),
    "url_missing": ({"t": T + 5}, "cue_url"),
    "url_number": ({"t": T + 5, "url": 3}, "cue_url"),
    "url_not_wav": ({"t": T + 5, "url": f"{ROOT}/_mural/sounds/a.mp3"}, "cue_url"),
    "url_outside_root": ({"t": T + 5, "url": "/etc/sounds/a.wav"}, "cue_url"),
    "url_root_prefix_only": ({"t": T + 5, "url": f"{ROOT}x/a.wav"}, "cue_url"),
    "url_dot_dot": ({"t": T + 5, "url": f"{ROOT}/_mural/../../etc/a.wav"}, "cue_url"),
    "url_double_slash": ({"t": T + 5, "url": f"{ROOT}//a.wav"}, "cue_url"),
    "url_relative": ({"t": T + 5, "url": "_mural/sounds/a.wav"}, "cue_url"),
    "url_web": ({"t": T + 5, "url": "https://cdn.planespotters.net/a.wav"}, "cue_url"),
    "gain_text": ({"t": T + 5, "url": _wav("a"), "gain": "1"}, "cue_gain"),
    "gain_null": ({"t": T + 5, "url": _wav("a"), "gain": None}, "cue_gain"),
    "gain_bool": ({"t": T + 5, "url": _wav("a"), "gain": True}, "cue_gain"),
    "gain_nan": ({"t": T + 5, "url": _wav("a"), "gain": float("nan")}, "cue_gain"),
}


@pytest.mark.parametrize("name", sorted(BAD_CUES))
def test_a_bad_cue_is_dropped_alone(name, capsys):
    bad, reason = BAD_CUES[name]
    cues = _cues()
    cues.insert(1, bad)
    entity = _extract(_entity(cues))
    assert entity is not None and entity["id"] == "elf"
    assert [c["url"] for c in entity["cues"]] == [_wav("giggle"), _wav("wave"), _wav("boing")]
    out = capsys.readouterr().out
    assert "sprite_cue_invalid" in out and f"reason={reason}" in out and "cue=1" in out


@pytest.mark.parametrize("cues", ["giggle", {"t": T}, 3])
def test_cues_that_are_not_a_list_leave_the_creature_without_sound(cues, capsys):
    entity = _extract(_entity(cues))
    assert entity is not None and "cues" not in entity
    assert "reason=cues_not_list" in capsys.readouterr().out


def test_only_the_first_32_cues_are_kept(capsys):
    cues = [{"t": T + i, "url": _wav(f"c{i}")} for i in range(40)]
    entity = _extract(_entity(cues))
    assert [c["url"] for c in entity["cues"]] == [_wav(f"c{i}") for i in range(32)]
    assert "reason=cues_too_many" in capsys.readouterr().out


@pytest.mark.parametrize("motion", [
    {"mode": "sweep", "sweep_s": 20, "y_period_s": 15},
    {"mode": "pinned", "x_frac": 0.2, "y_frac": 0.8},
    {"mode": "path", "points": [[0, 0], [1, 1]], "sweep_s": 10},
])
def test_a_creature_that_is_not_scripted_has_no_cues(motion):
    raw = {"id": "fish", "sprite": _pic("fish"), "motion": motion, "cues": _cues()}
    entity = _extract(raw)
    assert entity is not None and "cues" not in entity


def _show(entities, latency_ms=150):
    return {"epoch": 1.0, "latency_ms": latency_ms, "world": {"w": 4000, "h": 1000},
            "window": {"x": 0, "y": 0, "w": 500, "h": 1000}, "entities": entities}


def _client():
    calls = {"page": [], "sound": [], "stop": []}
    client = SimpleNamespace(
        _extract_sprite_show=PiFrameClient._extract_sprite_show,
        renderer=SimpleNamespace(set_sprite=calls["page"].append),
        sprite_sound=SimpleNamespace(
            update=lambda cues, latency_ms: calls["sound"].append((cues, latency_ms)),
            stop_all=calls["stop"].append,
        ),
    )
    return client, calls


def test_cues_never_reach_the_page_and_go_to_the_player():
    client, calls = _client()
    fish = {"id": "fish", "sprite": _pic("fish"), "motion": {"mode": "sweep", "sweep_s": 20, "y_period_s": 15}}
    PiFrameClient._handle_sprite_show(client, {}, _show([fish, _entity()]))
    (page,) = calls["page"]
    assert '"cues"' not in json.dumps(page)
    assert [e["id"] for e in page["entities"]] == ["fish", "elf"]
    (cues, latency_ms), = calls["sound"]
    assert latency_ms == 150
    assert cues == [
        {"id": "elf", "until": T + 13, "t": T + 5, "url": _wav("giggle"), "gain": 1.0},
        {"id": "elf", "until": T + 13, "t": T + 8, "url": _wav("wave"), "gain": 1.0},
        {"id": "elf", "until": T + 13, "t": T + 10, "url": _wav("boing"), "gain": 0.5},
    ]


def test_a_show_without_cues_hands_the_player_nothing():
    client, calls = _client()
    PiFrameClient._handle_sprite_show(client, {}, _show([_entity([])]))
    assert calls["sound"] == [([], 150)]


def test_sprite_stop_stops_the_sounds():
    client, calls = _client()
    PiFrameClient._handle_sprite_stop(client, {}, {})
    assert calls["page"] == [None] and calls["stop"] == ["sprite_stop"]


def test_the_status_says_this_frame_plays_sounds():
    assert piframe_client.SPRITE_SOUND == 1
    source = Path(piframe_client.__file__).read_text(encoding="utf-8")
    assert '"sprite_sound": SPRITE_SOUND if self.sprite_sound.available else 0' in source


def test_the_page_is_not_changed():
    page = Path(piframe_client.__file__).with_name("browser_renderer_template.py").read_text(encoding="utf-8")
    assert "cues" not in page


# --- the player ----------------------------------------------------------------------------------------------------
class FakeProc:
    def __init__(self, rig, args, **kwargs):
        self.args = args
        self.kwargs = kwargs
        self.started = rig.now
        self.returncode = None
        self.terminated = False
        self.killed = False
        self.ended_at = None
        self.pid = 1000 + len(rig.procs)
        self.stdin = SimpleNamespace() if kwargs.get("stdin") is subprocess.PIPE else None
        self._rig = rig

    def poll(self):
        return self.returncode

    def terminate(self):
        self.terminated = True
        self._end(-15)

    def kill(self):
        self.killed = True
        self._end(-9)

    def wait(self, timeout=None):
        return self.returncode

    def finish(self):
        self._end(0)

    def _end(self, code):
        if self.returncode is None:
            self.returncode = code
            self.ended_at = self._rig.now


class Rig:
    def __init__(self, volume=50.0, muted=False, which=None, exists=None):
        self.now = T
        self.procs = []
        self.threads = []
        self.levels = (volume, muted)
        self.player = SpriteSound(
            lambda: self.levels,
            clock=lambda: self.now,
            popen=self._popen,
            which=which or (lambda name: f"/usr/bin/{name}"),
            exists=exists or (lambda path: True),
            start_thread=lambda target, name: self.threads.append(name),
        )

    def _popen(self, args, **kwargs):
        proc = FakeProc(self, args, **kwargs)
        self.procs.append(proc)
        return proc

    def sounds(self):
        return [p for p in self.procs if p.args[0] == "/usr/bin/paplay"]

    def awakes(self):
        return [p for p in self.procs if p.args[0] == "/usr/bin/pacat"]

    def at(self, when):
        self.now = when
        return self.player.tick()

    def show(self, cues, latency_ms=0.0, until=None):
        self.player.update(
            [{"id": "elf", "until": until, "gain": 1.0, **c} for c in cues], latency_ms
        )


def _cue(t, name="giggle", **extra):
    return {"t": t, "url": _wav(name), **extra}


def test_a_cue_starts_at_its_moment_less_the_latency_and_the_lead():
    rig = Rig()
    rig.show([_cue(T + 10)], latency_ms=200)
    start = T + 10 - 0.2 - LEAD
    assert rig.at(T) == pytest.approx(start - piframe_client.SOUND_AWAKE_BEFORE_S)
    assert rig.procs == []
    assert rig.at(start - 0.001) == pytest.approx(start)
    assert rig.sounds() == [] and len(rig.awakes()) == 1
    rig.at(start)
    (sound,) = rig.sounds()
    assert sound.args == ["/usr/bin/paplay", "--volume=52016", "--client-name=piframe-sound", _wav("giggle")]
    assert sound.started == start
    assert rig.threads[0] == "sprite-sound"


def test_the_lead_defaults_to_80_ms():
    assert LEAD == pytest.approx(0.08)


def test_a_cue_late_on_arrival_is_skipped(capsys):
    rig = Rig()
    rig.now = T + 10 - LEAD + 0.26
    rig.show([_cue(T + 10)])
    for _ in range(100):
        rig.at(rig.now + 0.05)
    assert rig.procs == []
    assert "sound_cue_late" in capsys.readouterr().out


def test_a_cue_a_little_late_on_arrival_still_plays():
    rig = Rig()
    rig.now = T + 10 - LEAD + 0.2
    rig.show([_cue(T + 10)])
    rig.at(rig.now)
    assert len(rig.sounds()) == 1


def test_the_same_show_twice_starts_nothing_twice():
    rig = Rig()
    cues = [_cue(T + 5), _cue(T + 6, "boing")]
    rig.show(cues)
    rig.at(T + 5 - LEAD)
    rig.show(cues)  # another guest joined the screen
    rig.at(T + 6 - LEAD)
    rig.sounds()[0].finish()
    rig.show(cues)  # a reconnect, after the first has played
    rig.at(T + 6.1)
    rig.show(cues)
    rig.at(T + 7)
    assert [Path(p.args[-1]).name for p in rig.sounds()] == ["giggle.wav", "boing.wav"]


def test_a_show_without_the_cue_stops_it_and_drops_the_rest():
    rig = Rig()
    rig.show([_cue(T + 5), _cue(T + 8, "boing")])
    rig.at(T + 5 - LEAD)
    (playing,) = rig.sounds()
    rig.show([])  # the creature is gone from the show
    assert playing.terminated
    rig.at(T + 8)
    rig.at(T + 9)
    assert rig.sounds() == [playing]


def test_a_show_that_keeps_the_entity_but_drops_one_cue():
    rig = Rig()
    rig.show([_cue(T + 5), _cue(T + 8, "boing")])
    rig.show([_cue(T + 8, "boing")])
    rig.at(T + 5)
    assert rig.sounds() == []
    rig.at(T + 8 - LEAD)
    assert [Path(p.args[-1]).name for p in rig.sounds()] == ["boing.wav"]


def test_sprite_stop_stops_all():
    rig = Rig()
    rig.show([_cue(T + 5), _cue(T + 8, "boing")])
    rig.at(T + 5 - LEAD)
    (playing,) = rig.sounds()
    (awake,) = rig.awakes()
    rig.player.stop_all("sprite_stop")
    assert playing.terminated and awake.terminated
    for step in range(100):
        rig.at(T + 5 + step * 0.05)
    assert rig.sounds() == [playing] and rig.awakes() == [awake]


@pytest.mark.parametrize("volume,muted", [(50.0, True), (0.0, False), (0.0, True)])
def test_muted_starts_nothing(volume, muted):
    rig = Rig(volume=volume, muted=muted)
    rig.show([_cue(T + 5), _cue(T + 6, "boing")])
    for step in range(200):
        rig.at(T + step * 0.05)
    assert rig.procs == []
    assert rig.player.tick() is None


def test_the_volume_is_read_when_the_sound_starts():
    rig = Rig(volume=50.0)
    rig.show([_cue(T + 5)])
    rig.at(T + 4)
    rig.levels = (25.0, False)
    rig.at(T + 5 - LEAD)
    assert rig.sounds()[0].args[1] == "--volume=41285"


@pytest.mark.parametrize("volume,gain,expected", [
    (100, 1, 65536),
    (75, 1, 59543),
    (50, 1, 52016),
    (25, 1, 41285),
    (10, 1, 30419),
    (0, 1, 0),
    (50, 2, 65536),
    (50, 0.5, 41285),
    (10, 2, 38326),
    (50, 0, 0),
    (100, 2, 65536),
    (150, 1, 65536),
    (-5, 1, 0),
])
def test_the_volume_mapping(volume, gain, expected):
    assert piframe_client._paplay_volume(volume, gain) == expected


def test_gain_sets_the_volume_of_a_cue():
    rig = Rig(volume=50.0)
    rig.player.update([{"id": "elf", "until": None, "t": T + 5, "url": _wav("a"), "gain": 0.5}], 0)
    rig.at(T + 5 - LEAD)
    assert rig.sounds()[0].args[1] == "--volume=41285"


def test_the_silent_stream_opens_before_the_first_cue_and_closes_after_the_last_sound_once():
    rig = Rig()
    cues = [_cue(T + 5), _cue(T + 5.6, "wave"), _cue(T + 6.2, "boing")]
    rig.show(cues)
    first_start = T + 5 - LEAD
    alive_awakes = []
    when = T
    while when < T + 12:
        rig.at(when)
        for sound in rig.sounds():  # each sound lasts 0.3 s
            if sound.returncode is None and rig.now - sound.started >= 0.3:
                sound.finish()
        alive_awakes.append(sum(1 for p in rig.awakes() if p.returncode is None))
        when += 0.01
    (awake,) = rig.awakes()
    assert max(alive_awakes) == 1
    assert awake.started <= first_start - 1.5
    assert awake.args[:3] == ["/usr/bin/pacat", "--playback", "--raw"]
    assert awake.kwargs["stdin"] is subprocess.PIPE
    assert awake.terminated
    last_end = max(s.ended_at for s in rig.sounds())
    assert len(rig.sounds()) == 3 and awake.ended_at >= last_end
    assert awake.ended_at - last_end < 0.1
    assert "sprite-sound-silence" in rig.threads
    assert rig.player.tick() is None


def test_a_near_cue_opens_the_silent_stream_at_once():
    rig = Rig()
    rig.show([_cue(T + 0.5)])
    rig.at(T)
    assert len(rig.awakes()) == 1 and rig.sounds() == []


def test_five_at_once_stops_the_oldest():
    rig = Rig()
    rig.show([_cue(T + 5 + i * 0.01, f"s{i}") for i in range(5)])
    rig.at(T + 5)
    sounds = rig.sounds()
    assert len(sounds) == 5
    assert sounds[0].terminated
    assert [s.returncode for s in sounds[1:]] == [None] * 4


def test_a_cue_after_the_creature_is_gone_is_not_played_and_one_playing_stops():
    rig = Rig()
    rig.show([_cue(T + 5), _cue(T + 9, "boing")], until=T + 6)
    rig.at(T + 5 - LEAD)
    (playing,) = rig.sounds()
    rig.at(T + 6)
    assert playing.terminated
    rig.at(T + 9)
    assert rig.sounds() == [playing]


def test_a_missing_file_is_skipped_and_logged_once(capsys):
    rig = Rig(exists=lambda path: False)
    rig.show([_cue(T + 5), _cue(T + 6)])
    rig.at(T + 5)
    rig.at(T + 6)
    assert rig.sounds() == []
    assert capsys.readouterr().out.count("sound_file_missing") == 1


@pytest.mark.parametrize("missing", ["paplay", "pacat"])
def test_a_missing_player_means_no_sound_and_no_flag(missing, capsys):
    rig = Rig(which=lambda name: None if name == missing else f"/usr/bin/{name}")
    assert rig.player.available is False
    out = capsys.readouterr().out
    assert out.count("sprite_sound_unavailable") == 1 and f"missing={missing}" in out
    rig.show([_cue(T + 1)])
    rig.at(T + 1)
    assert rig.procs == [] and rig.threads == []


def test_every_process_ends_at_shutdown():
    rig = Rig()
    rig.show([_cue(T + 5), _cue(T + 9, "boing")])
    rig.at(T + 5 - LEAD)
    rig.player.shutdown()
    assert all(p.terminated for p in rig.procs) and len(rig.procs) == 2
    rig.show([_cue(T + 20)])
    rig.at(T + 20)
    assert len(rig.procs) == 2


def test_a_stopped_sound_that_will_not_end_is_killed_and_reaped():
    rig = Rig()
    rig.show([_cue(T + 5)])
    rig.at(T + 5 - LEAD)
    (sound,) = rig.sounds()
    sound.terminate = lambda: setattr(sound, "terminated", True)  # ignores the signal
    rig.player.stop_all("sprite_stop")
    assert rig.at(T + 5.5) is not None and not sound.killed
    rig.at(T + 5 + piframe_client.SOUND_STOP_GRACE_S)
    assert sound.killed
    assert rig.player.tick() is None


def test_the_worker_ends_when_nothing_is_left():
    rig = Rig()
    rig.player._worker_on = True
    rig.player._run()
    assert rig.player._worker_on is False


def test_the_silence_feeder_writes_zeros_until_the_stream_goes():
    written = []

    class Stdin:
        closed = False

        def write(self, data):
            if len(written) == 3:
                raise BrokenPipeError
            written.append(data)

        def flush(self):
            pass

        def close(self):
            self.closed = True

    proc = SimpleNamespace(stdin=Stdin())
    SpriteSound._feed_silence(proc, piframe_client.threading.Event())
    assert len(written) == 3 and set(b"".join(written)) == {0} and proc.stdin.closed
