"""A scripted creature's tricks on the picture: the extractor keeps the good ones (a bad trick dropped alone, at most 8,
never on a creature that isn't scripted) and, unlike cues, leaves them on the entity the page gets: the page plays
them, since it owns the picture. The status says so with `sprite_tricks: 1`."""
from __future__ import annotations

import json
import sys
from pathlib import Path
from types import SimpleNamespace

# Make the repo root importable regardless of how pytest is invoked.
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import pytest  # noqa: E402

import piframe_client  # noqa: E402
from piframe_client import PiFrameClient  # noqa: E402

T = 1700000000.0
ROOT = piframe_client.NAS_ROOT


@pytest.fixture(autouse=True)
def _local_src(monkeypatch):
    # The file:// src is the kiosk's own business (Path.as_uri on the Pi); anything but an absolute path is refused.
    def src(url):
        if not url.startswith("/"):
            raise ValueError(url)
        return "file://" + url

    monkeypatch.setattr(piframe_client, "_media_file_src", src)


def _pic(name):
    return {"kind": "image", "url": f"{ROOT}/_mural/sprites/{name}.png", "w": 200, "h": 300}


def _tricks():
    return [
        {"t": T + 6, "kind": "tilt", "deg": 8, "hold": 20},
        {"t": T + 30, "kind": "tilt", "deg": -4.5, "hold": 1},
        {"t": T + 40, "kind": "tilt", "deg": 15, "hold": 120},
    ]


def _entity(tricks=None, **extra):
    segments = [
        {"t0": T + 5, "t1": T + 8, "from": [0.1, 0.5], "to": [0.3, 0.5], "sprite": _pic("hop")},
        {"t0": T + 8, "t1": T + 11, "from": [0.3, 0.5], "to": [1.5, -0.2], "sprite": _pic("run")},
    ]
    raw = {"id": "elf", "sprite": _pic("hop"), "motion": {"mode": "script", "segments": segments},
           "until": T + 13, **extra}
    raw["tricks"] = _tricks() if tricks is None else tricks
    return raw


def _extract(raw):
    return PiFrameClient._extract_sprite_entity(0, raw)


def test_a_good_trick_list_is_kept():
    tricks = _tricks()
    tricks[0]["extra"] = "x"
    entity = _extract(_entity(tricks))
    assert entity["tricks"] == [
        {"t": T + 6, "kind": "tilt", "deg": 8.0, "hold": 20.0},
        {"t": T + 30, "kind": "tilt", "deg": -4.5, "hold": 1.0},
        {"t": T + 40, "kind": "tilt", "deg": 15.0, "hold": 120.0},
    ]
    # The rest of the creature is exactly what it is without tricks.
    without = _extract(_entity([]))
    assert "tricks" not in without
    assert {k: v for k, v in entity.items() if k != "tricks"} == without


def test_no_tricks_field_leaves_the_creature_as_it_was():
    raw = _entity()
    del raw["tricks"]
    entity = _extract(raw)
    assert entity is not None and "tricks" not in entity


def _good(**change):
    trick = {"t": T + 6, "kind": "tilt", "deg": 8, "hold": 20}
    trick.update(change)
    return trick


def _without(key):
    trick = _good()
    del trick[key]
    return trick


BAD_TRICKS = {
    "not_object": ("tilt", "trick_not_object"),
    "t_missing": (_without("t"), "trick_t"),
    "t_text": (_good(t="1700000006"), "trick_t"),
    "t_bool": (_good(t=True), "trick_t"),
    "t_nan": (_good(t=float("nan")), "trick_t"),
    "t_inf": (_good(t=float("inf")), "trick_t"),
    "kind_missing": (_without("kind"), "trick_kind"),
    "kind_unknown": (_good(kind="shake"), "trick_kind"),
    "kind_number": (_good(kind=1), "trick_kind"),
    "kind_upper": (_good(kind="TILT"), "trick_kind"),
    "deg_missing": (_without("deg"), "trick_deg"),
    "deg_zero": (_good(deg=0), "trick_deg"),
    "deg_too_far": (_good(deg=15.5), "trick_deg"),
    "deg_too_far_left": (_good(deg=-16), "trick_deg"),
    "deg_text": (_good(deg="8"), "trick_deg"),
    "deg_bool": (_good(deg=True), "trick_deg"),
    "deg_nan": (_good(deg=float("nan")), "trick_deg"),
    "hold_missing": (_without("hold"), "trick_hold"),
    "hold_short": (_good(hold=0.5), "trick_hold"),
    "hold_long": (_good(hold=121), "trick_hold"),
    "hold_text": (_good(hold="20"), "trick_hold"),
    "hold_null": (_good(hold=None), "trick_hold"),
    "hold_inf": (_good(hold=float("inf")), "trick_hold"),
}


@pytest.mark.parametrize("name", sorted(BAD_TRICKS))
def test_a_bad_trick_is_dropped_alone(name, capsys):
    bad, reason = BAD_TRICKS[name]
    tricks = _tricks()
    tricks.insert(1, bad)
    entity = _extract(_entity(tricks))
    assert entity is not None and entity["id"] == "elf"
    assert [tr["t"] for tr in entity["tricks"]] == [T + 6, T + 30, T + 40]
    out = capsys.readouterr().out
    assert "sprite_trick_invalid" in out and f"reason={reason}" in out and "trick=1" in out


@pytest.mark.parametrize("deg", [15, -15, 0.1, -0.1])
def test_the_edges_of_deg_are_kept(deg):
    entity = _extract(_entity([_good(deg=deg)]))
    assert entity["tricks"][0]["deg"] == deg


@pytest.mark.parametrize("tricks", ["tilt", {"t": T}, 3])
def test_tricks_that_are_not_a_list_leave_the_creature_without_tricks(tricks, capsys):
    entity = _extract(_entity(tricks))
    assert entity is not None and "tricks" not in entity
    assert "reason=tricks_not_list" in capsys.readouterr().out


def test_only_the_first_8_tricks_are_kept(capsys):
    tricks = [_good(t=T + 10 * i) for i in range(11)]
    entity = _extract(_entity(tricks))
    assert [tr["t"] for tr in entity["tricks"]] == [T + 10 * i for i in range(8)]
    assert "reason=tricks_too_many" in capsys.readouterr().out


def test_a_whole_bad_list_leaves_the_creature_and_no_tricks():
    entity = _extract(_entity([_good(deg=0), _good(kind="shake")]))
    assert entity is not None and "tricks" not in entity


@pytest.mark.parametrize("motion", [
    {"mode": "sweep", "sweep_s": 20, "y_period_s": 15},
    {"mode": "pinned", "x_frac": 0.2, "y_frac": 0.8},
    {"mode": "path", "points": [[0, 0], [1, 1]], "sweep_s": 10},
])
def test_a_creature_that_is_not_scripted_has_no_tricks(motion):
    raw = {"id": "fish", "sprite": _pic("fish"), "motion": motion, "tricks": _tricks()}
    entity = _extract(raw)
    assert entity is not None and "tricks" not in entity


def _show(entities, latency_ms=150):
    return {"epoch": 1.0, "latency_ms": latency_ms, "world": {"w": 4000, "h": 1000},
            "window": {"x": 0, "y": 0, "w": 500, "h": 1000}, "entities": entities}


def test_tricks_reach_the_page_and_never_the_sound_player():
    calls = {"page": [], "sound": []}
    client = SimpleNamespace(
        _extract_sprite_show=PiFrameClient._extract_sprite_show,
        renderer=SimpleNamespace(set_sprite=calls["page"].append),
        sprite_sound=SimpleNamespace(update=lambda cues, latency_ms: calls["sound"].append(cues)),
    )
    fish = {"id": "fish", "sprite": _pic("fish"), "motion": {"mode": "sweep", "sweep_s": 20, "y_period_s": 15}}
    PiFrameClient._handle_sprite_show(client, {}, _show([fish, _entity()]))
    (page,) = calls["page"]
    by_id = {e["id"]: e for e in page["entities"]}
    assert "tricks" not in by_id["fish"]
    assert by_id["elf"]["tricks"] == [
        {"t": T + 6, "kind": "tilt", "deg": 8.0, "hold": 20.0},
        {"t": T + 30, "kind": "tilt", "deg": -4.5, "hold": 1.0},
        {"t": T + 40, "kind": "tilt", "deg": 15.0, "hold": 120.0},
    ]
    assert calls["sound"] == [[]]
    assert '"tricks"' not in json.dumps(calls["sound"])


def test_the_status_says_this_frame_plays_tricks():
    assert piframe_client.SPRITE_TRICKS == 1
    source = Path(piframe_client.__file__).read_text(encoding="utf-8")
    assert '"sprite_tricks": SPRITE_TRICKS,' in source
    # Beside sprite_sound.
    assert source.index('"sprite_sound": SPRITE_SOUND') < source.index('"sprite_tricks": SPRITE_TRICKS')
