"""A scripted creature (`motion.mode == "script"`): a timed run of beats, each with its own picture, played once.
A good script is kept whole; any bad beat list drops that entity alone (never the show); `flip` and `loop` count
only when strictly True; and the status says this frame plays them."""
from __future__ import annotations

import copy
import sys
from pathlib import Path

# Make the repo root importable regardless of how pytest is invoked.
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import pytest  # noqa: E402

import piframe_client  # noqa: E402

T = 1700000000.0


@pytest.fixture(autouse=True)
def _local_src(monkeypatch):
    # The file:// src is the kiosk's own business; these tests are about the beats. Like Path.as_uri on the Pi,
    # anything but an absolute path is refused.
    def src(url):
        if not url.startswith("/"):
            raise ValueError(url)
        return "file://" + url

    monkeypatch.setattr(piframe_client, "_media_file_src", src)


def _pic(name, **extra):
    return {"kind": "image", "url": f"/mnt/nas/_mural/sprites/{name}.png", "w": 200, "h": 300, **extra}


def _beats():
    return [
        {"t0": T + 5, "t1": T + 7, "from": [-0.1, 0.5], "to": [0.2, 0.5], "flip": False, "loop": True,
         "sprite": _pic("peek", anim={"frames": 4, "fps": 8, "cols": 2})},
        {"t0": T + 8, "t1": T + 10, "from": [0.2, 0.5], "to": [0.2, 0.5], "flip": True, "loop": False,
         "sprite": _pic("wave", anim={"frames": 6, "fps": 6, "seq": [0, 1, 2, 3, 4, 5, 5]})},
        {"t0": T + 10, "t1": T + 11.5, "from": [0.2, 0.5], "to": [1.6, -0.4], "flip": True, "loop": True,
         "sprite": _pic("leap")},
    ]


def _entity(segments=None, **extra):
    segments = _beats() if segments is None else segments
    first = segments[0]["sprite"] if segments and isinstance(segments[0], dict) else _pic("peek")
    return {"id": "elf", "sprite": first, "motion": {"mode": "script", "segments": segments},
            "until": T + 13.5, **extra}


def _extract(raw):
    return piframe_client.PiFrameClient._extract_sprite_entity(0, raw)


def test_a_good_script_is_kept_whole():
    entity = _extract(_entity())
    assert entity["id"] == "elf"
    assert entity["until"] == T + 13.5
    assert entity["sprite"]["src"] == "file:///mnt/nas/_mural/sprites/peek.png"
    assert entity["motion"] == {"mode": "script", "segments": [
        {"t0": T + 5, "t1": T + 7, "from": [-0.1, 0.5], "to": [0.2, 0.5], "flip": False, "loop": True,
         "sprite": {"kind": "image", "url": "/mnt/nas/_mural/sprites/peek.png",
                    "src": "file:///mnt/nas/_mural/sprites/peek.png", "w": 200.0, "h": 300.0,
                    "anim": {"frames": 4, "fps": 8.0, "cols": 2}}},
        {"t0": T + 8, "t1": T + 10, "from": [0.2, 0.5], "to": [0.2, 0.5], "flip": True, "loop": False,
         "sprite": {"kind": "image", "url": "/mnt/nas/_mural/sprites/wave.png",
                    "src": "file:///mnt/nas/_mural/sprites/wave.png", "w": 200.0, "h": 300.0,
                    "anim": {"frames": 6, "fps": 6.0, "seq": [0, 1, 2, 3, 4, 5, 5]}}},
        {"t0": T + 10, "t1": T + 11.5, "from": [0.2, 0.5], "to": [1.6, -0.4], "flip": True, "loop": True,
         "sprite": {"kind": "image", "url": "/mnt/nas/_mural/sprites/leap.png",
                    "src": "file:///mnt/nas/_mural/sprites/leap.png", "w": 200.0, "h": 300.0}},
    ]}


def test_other_keys_phase_and_fx_are_not_passed_on():
    beats = _beats()
    beats[0]["extra"] = "x"
    raw = _entity(beats, fx={"in": "fade", "out": "fade", "out_at": T + 13})
    raw["motion"]["phase_s"] = 3
    raw["motion"]["flip"] = True
    entity = _extract(raw)
    assert "fx" not in entity
    assert set(entity["motion"]) == {"mode", "segments"}
    assert set(entity["motion"]["segments"][0]) == {"t0", "t1", "from", "to", "flip", "loop", "sprite"}


def test_a_web_picture_beat_is_a_still_like_any_web_sprite():
    beats = _beats()[:1]
    beats[0]["sprite"] = {"kind": "image", "url": "https://cdn.planespotters.net/photo/1.jpg", "w": 100, "h": 60,
                          "anim": {"frames": 4, "fps": 8}}
    seg = _extract(_entity(beats))["motion"]["segments"][0]
    assert seg["sprite"] == {"kind": "image", "url": "https://cdn.planespotters.net/photo/1.jpg",
                             "src": "https://cdn.planespotters.net/photo/1.jpg", "w": 100.0, "h": 60.0}


@pytest.mark.parametrize("value", [None, 1, 0, "true", "yes", [True], {"on": True}])
def test_flip_and_loop_count_only_when_strictly_true(value):
    beats = _beats()
    beats[0]["flip"] = value
    beats[0]["loop"] = value
    seg = _extract(_entity(beats))["motion"]["segments"][0]
    assert seg["flip"] is False and seg["loop"] is False


def test_flip_and_loop_left_out_are_false():
    beats = _beats()
    del beats[1]["flip"], beats[1]["loop"]
    seg = _extract(_entity(beats))["motion"]["segments"][1]
    assert seg["flip"] is False and seg["loop"] is False


def test_bounds_are_inclusive():
    beats = [{"t0": T, "t1": T + 1, "from": [-1, 2], "to": [2, -1], "sprite": _pic("a")},
             {"t0": T + 1, "t1": T + 1.001, "from": [0, 0], "to": [0, 0], "sprite": _pic("a")}]
    segs = _extract(_entity(beats))["motion"]["segments"]
    assert [s["from"] for s in segs] == [[-1.0, 2.0], [0.0, 0.0]]
    assert segs[0]["to"] == [2.0, -1.0]


def test_sixty_four_beats_and_twelve_pictures_are_kept():
    beats = [{"t0": T + i, "t1": T + i + 1, "from": [0.5, 0.5], "to": [0.5, 0.5], "sprite": _pic(f"p{i % 12}")}
             for i in range(64)]
    assert len(_extract(_entity(beats))["motion"]["segments"]) == 64


def _bad_beats(change):
    beats = _beats()
    change(beats)
    return beats


def _set(index, key, value):
    def change(beats):
        beats[index][key] = value
    return change


def _drop(index, key):
    def change(beats):
        del beats[index][key]
    return change


BAD = {
    "no_segments": lambda b: b.clear(),
    "segment_not_object": lambda b: b.__setitem__(1, "beat"),
    "t0_missing": _drop(0, "t0"),
    "t1_missing": _drop(2, "t1"),
    "t0_text": _set(0, "t0", "1700000005"),
    "t0_bool": _set(0, "t0", True),
    "t1_nan": _set(1, "t1", float("nan")),
    "t1_inf": _set(1, "t1", float("inf")),
    "t1_equal_t0": _set(0, "t1", T + 5),
    "t1_before_t0": _set(0, "t1", T + 4),
    "overlap": _set(1, "t0", T + 6.9),
    "out_of_order": lambda b: b.reverse(),
    "from_missing": _drop(0, "from"),
    "from_short": _set(0, "from", [0.1]),
    "from_long": _set(0, "from", [0.1, 0.2, 0.3]),
    "from_text": _set(0, "from", ["0.1", 0.2]),
    "from_bool": _set(0, "from", [True, 0.2]),
    "from_nan": _set(0, "from", [float("nan"), 0.2]),
    "to_object": _set(1, "to", {"x": 0.1, "y": 0.2}),
    "to_left_of_bounds": _set(2, "to", [-1.01, 0.5]),
    "to_right_of_bounds": _set(2, "to", [2.01, 0.5]),
    "to_above_bounds": _set(2, "to", [0.5, -1.5]),
    "to_below_bounds": _set(2, "to", [0.5, 2.5]),
    "sprite_missing": _drop(1, "sprite"),
    "sprite_circle": _set(1, "sprite", {"kind": "circle", "size": 60, "color": "#ffc03c"}),
    "sprite_no_url": _set(1, "sprite", {"kind": "image", "w": 10, "h": 10}),
    "sprite_no_dims": _set(1, "sprite", {"kind": "image", "url": "/mnt/nas/a.png", "w": 0, "h": 10}),
    "sprite_bad_anim": _set(1, "sprite", _pic("wave", anim={"frames": 1, "fps": 6})),
    "sprite_bad_seq": _set(1, "sprite", _pic("wave", anim={"frames": 4, "fps": 6, "seq": [0, 4]})),
    "sprite_other_web_host": _set(1, "sprite", {"kind": "image", "url": "https://example.com/a.png",
                                                 "w": 10, "h": 10}),
}


@pytest.mark.parametrize("name", sorted(BAD))
def test_a_bad_beat_list_drops_that_entity(name, capsys):
    assert _extract(_entity(_bad_beats(BAD[name]))) is None
    out = capsys.readouterr().out
    assert "sprite_entity_invalid" in out and "id=elf" in out


@pytest.mark.parametrize("segments", [None, "beats", {"0": {}}, 3])
def test_segments_that_are_not_a_list_drop_the_entity(segments, capsys):
    raw = _entity()
    raw["motion"]["segments"] = segments
    assert _extract(raw) is None
    assert "reason=script_segments" in capsys.readouterr().out


def test_sixty_five_beats_drop_the_entity(capsys):
    beats = [{"t0": T + i, "t1": T + i + 1, "from": [0.5, 0.5], "to": [0.5, 0.5], "sprite": _pic("a")}
             for i in range(65)]
    assert _extract(_entity(beats)) is None
    assert "reason=script_segments" in capsys.readouterr().out


def test_thirteen_pictures_drop_the_entity(capsys):
    beats = [{"t0": T + i, "t1": T + i + 1, "from": [0.5, 0.5], "to": [0.5, 0.5], "sprite": _pic(f"p{i}")}
             for i in range(13)]
    assert _extract(_entity(beats)) is None
    assert "reason=script_urls" in capsys.readouterr().out


def test_a_bad_beat_sprite_names_its_beat(capsys):
    assert _extract(_entity(_bad_beats(BAD["sprite_bad_anim"]))) is None
    out = capsys.readouterr().out
    assert "reason=anim_frames" in out and "segment=1" in out


def test_a_gap_between_beats_is_allowed():
    beats = _beats()
    beats[1]["t0"] = T + 20
    beats[1]["t1"] = T + 21
    beats[2]["t0"] = T + 30
    beats[2]["t1"] = T + 31
    assert [s["t0"] for s in _extract(_entity(beats))["motion"]["segments"]] == [T + 5, T + 20, T + 30]


def _show(entities):
    return {"epoch": 1.0, "latency_ms": 0,
            "world": {"w": 4000, "h": 1000}, "window": {"x": 0, "y": 0, "w": 500, "h": 1000},
            "entities": entities}


def _fish(entity_id):
    return {"id": entity_id, "sprite": _pic("fish", anim={"frames": 8, "fps": 12}),
            "motion": {"mode": "sweep", "sweep_s": 20, "y_period_s": 15, "y_amp_frac": 0.3, "phase_s": 2}}


def _pinned():
    return {"id": "sun", "sprite": {"kind": "circle", "size": 60, "color": "#ffc03c"},
            "motion": {"mode": "pinned", "x_frac": 0.2, "y_frac": 0.8},
            "until": T + 60, "fx": {"in": "fade", "s": 1}}


def test_a_show_mixing_a_script_with_looping_creatures():
    looping = [_fish("fish-a"), _pinned(), _fish("fish-b")]
    alone = piframe_client.PiFrameClient._extract_sprite_show(_show(copy.deepcopy(looping)))
    mixed = piframe_client.PiFrameClient._extract_sprite_show(
        _show([looping[0], _entity(), looping[1], looping[2]]))
    assert [e["id"] for e in mixed["entities"]] == ["fish-a", "elf", "sun", "fish-b"]
    assert mixed["entities"][1]["motion"]["mode"] == "script"
    # The looping creatures come out exactly as they do without the scripted one.
    assert [e for e in mixed["entities"] if e["id"] != "elf"] == alone["entities"]


def test_a_bad_script_never_takes_the_show_down():
    shown = piframe_client.PiFrameClient._extract_sprite_show(
        _show([_fish("fish-a"), _entity(_bad_beats(BAD["overlap"])), _pinned()]))
    assert [e["id"] for e in shown["entities"]] == ["fish-a", "sun"]


def test_the_status_says_this_frame_plays_scripts():
    assert piframe_client.SPRITE_SCRIPT == 1
    source = Path(piframe_client.__file__).read_text(encoding="utf-8")
    assert '"sprite_script": SPRITE_SCRIPT' in source


def test_the_template_knows_the_mode():
    page = Path(piframe_client.__file__).with_name("browser_renderer_template.py").read_text(encoding="utf-8")
    assert 'motion.mode === "script"' in page
    assert "spriteScriptWarm(spriteState);" in page
