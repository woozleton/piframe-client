"""A scripted creature's tricks on the picture: the extractor keeps the good ones (a bad trick dropped alone, at most 16,
never on a creature that isn't scripted) and, unlike cues, leaves them on the entity the page gets: the page plays
them, since it owns the picture. The status says so with `sprite_tricks: 3` (every kind, `signal` too)."""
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
    "kind_unknown": (_good(kind="wobble"), "trick_kind"),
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


def test_only_the_first_16_tricks_are_kept(capsys):
    tricks = [_good(t=T + 10 * i) for i in range(19)]
    entity = _extract(_entity(tricks))
    assert [tr["t"] for tr in entity["tricks"]] == [T + 10 * i for i in range(16)]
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
    assert piframe_client.SPRITE_TRICKS == 3
    source = Path(piframe_client.__file__).read_text(encoding="utf-8")
    assert '"sprite_tricks": SPRITE_TRICKS,' in source
    # Beside sprite_sound.
    assert source.index('"sprite_sound": SPRITE_SOUND') < source.index('"sprite_tricks": SPRITE_TRICKS')


# Version 2: shake, drop, suck, paint and crack beside the tilt.

V2_GOOD = {
    "shake": {"t": T + 6, "kind": "shake", "amount": 1.5, "hold": 0.8},
    "drop": {"t": T + 6, "kind": "drop", "hold": 5},
    "suck": {"t": T + 6, "kind": "suck", "x": 0.25, "y": 0.75, "hold": 4},
    "paint": {"t": T + 6, "kind": "paint", "x": 0.5, "y": 0.4, "color": "#E03A2F", "size": 0.5, "hold": 300},
    "crack": {"t": T + 6, "kind": "crack", "x": 0.6, "y": 0.3, "size": 1.2, "hold": 600},
}

V2_KEPT = {
    "shake": {"t": T + 6, "kind": "shake", "amount": 1.5, "hold": 0.8},
    "drop": {"t": T + 6, "kind": "drop", "hold": 5.0},
    "suck": {"t": T + 6, "kind": "suck", "x": 0.25, "y": 0.75, "hold": 4.0},
    "paint": {"t": T + 6, "kind": "paint", "x": 0.5, "y": 0.4, "color": "#e03a2f", "size": 0.5, "hold": 300.0},
    "crack": {"t": T + 6, "kind": "crack", "x": 0.6, "y": 0.3, "size": 1.2, "hold": 600.0},
}


_DROP = object()  # a key to leave out


def _v2(kind, **change):
    trick = dict(V2_GOOD[kind])
    for key, value in change.items():
        if value is _DROP:
            del trick[key]
        else:
            trick[key] = value
    return trick


@pytest.mark.parametrize("kind", sorted(V2_GOOD))
def test_each_new_kind_is_kept_with_only_its_own_fields(kind):
    trick = _v2(kind, deg=8, extra="x")
    entity = _extract(_entity([trick]))
    assert entity["tricks"] == [V2_KEPT[kind]]


@pytest.mark.parametrize(("kind", "size"), [("paint", 0.35), ("crack", 0.6)])
def test_a_mark_without_a_size_takes_the_default(kind, size):
    entity = _extract(_entity([_v2(kind, size=_DROP)]))
    assert entity["tricks"][0]["size"] == size


V2_EDGES = [
    ("shake", "amount", 0.2), ("shake", "amount", 4), ("shake", "hold", 0.2), ("shake", "hold", 10),
    ("drop", "hold", 1), ("drop", "hold", 120),
    ("suck", "x", 0), ("suck", "x", 1), ("suck", "y", 0), ("suck", "y", 1), ("suck", "hold", 1), ("suck", "hold", 120),
    ("paint", "size", 0.1), ("paint", "size", 1), ("paint", "hold", 1), ("paint", "hold", 600),
    ("paint", "color", "#000000"), ("paint", "color", "#ffffff"),
    ("crack", "size", 0.2), ("crack", "size", 1.5), ("crack", "hold", 1), ("crack", "hold", 600),
    ("crack", "x", 0), ("crack", "y", 1),
]


@pytest.mark.parametrize(("kind", "key", "value"), V2_EDGES)
def test_the_edges_of_each_new_field_are_kept(kind, key, value):
    entity = _extract(_entity([_v2(kind, **{key: value})]))
    assert entity["tricks"][0][key] == value


V2_BAD = {
    "shake_amount_missing": (_v2("shake", amount=_DROP), "trick_amount"),
    "shake_amount_small": (_v2("shake", amount=0.1), "trick_amount"),
    "shake_amount_big": (_v2("shake", amount=4.5), "trick_amount"),
    "shake_amount_text": (_v2("shake", amount="1"), "trick_amount"),
    "shake_amount_bool": (_v2("shake", amount=True), "trick_amount"),
    "shake_hold_short": (_v2("shake", hold=0.1), "trick_hold"),
    "shake_hold_long": (_v2("shake", hold=10.5), "trick_hold"),
    "drop_hold_missing": (_v2("drop", hold=_DROP), "trick_hold"),
    "drop_hold_short": (_v2("drop", hold=0.5), "trick_hold"),
    "drop_hold_long": (_v2("drop", hold=121), "trick_hold"),
    "suck_x_missing": (_v2("suck", x=_DROP), "trick_x"),
    "suck_x_negative": (_v2("suck", x=-0.01), "trick_x"),
    "suck_y_big": (_v2("suck", y=1.01), "trick_y"),
    "suck_y_nan": (_v2("suck", y=float("nan")), "trick_y"),
    "suck_hold_long": (_v2("suck", hold=121), "trick_hold"),
    "paint_color_missing": (_v2("paint", color=_DROP), "trick_color"),
    "paint_color_short": (_v2("paint", color="#fff"), "trick_color"),
    "paint_color_name": (_v2("paint", color="red"), "trick_color"),
    "paint_color_no_hash": (_v2("paint", color="e03a2f"), "trick_color"),
    "paint_color_not_hex": (_v2("paint", color="#e03a2g"), "trick_color"),
    "paint_color_newline": (_v2("paint", color="#e03a2f\n"), "trick_color"),
    "paint_color_number": (_v2("paint", color=0xE03A2F), "trick_color"),
    "paint_size_small": (_v2("paint", size=0.05), "trick_size"),
    "paint_size_big": (_v2("paint", size=1.1), "trick_size"),
    "paint_size_null": (_v2("paint", size=None), "trick_size"),
    "paint_hold_long": (_v2("paint", hold=601), "trick_hold"),
    "paint_x_text": (_v2("paint", x="0.5"), "trick_x"),
    "crack_size_small": (_v2("crack", size=0.1), "trick_size"),
    "crack_size_big": (_v2("crack", size=1.6), "trick_size"),
    "crack_size_text": (_v2("crack", size="1"), "trick_size"),
    "crack_hold_short": (_v2("crack", hold=0.9), "trick_hold"),
    "crack_hold_long": (_v2("crack", hold=600.5), "trick_hold"),
    "crack_y_missing": (_v2("crack", y=_DROP), "trick_y"),
}


@pytest.mark.parametrize("name", sorted(V2_BAD))
def test_a_bad_new_trick_is_dropped_alone(name, capsys):
    bad, reason = V2_BAD[name]
    tricks = [V2_GOOD["crack"], bad, V2_GOOD["paint"], _good(t=T + 50)]
    entity = _extract(_entity(tricks))
    assert entity is not None and entity["id"] == "elf"
    assert entity["tricks"] == [V2_KEPT["crack"], V2_KEPT["paint"],
                                {"t": T + 50, "kind": "tilt", "deg": 8.0, "hold": 20.0}]
    out = capsys.readouterr().out
    assert "sprite_trick_invalid" in out and f"reason={reason}" in out and "trick=1" in out


def test_sixteen_of_every_kind_reach_the_page_in_order():
    kinds = sorted(V2_GOOD) + ["tilt"]
    tricks = []
    for i in range(16):
        kind = kinds[i % len(kinds)]
        trick = _good(t=T + i) if kind == "tilt" else _v2(kind, t=T + i)
        tricks.append(trick)
    calls = []
    client = SimpleNamespace(
        _extract_sprite_show=PiFrameClient._extract_sprite_show,
        renderer=SimpleNamespace(set_sprite=calls.append),
        sprite_sound=SimpleNamespace(update=lambda cues, latency_ms: None),
    )
    PiFrameClient._handle_sprite_show(client, {}, _show([_entity(tricks)]))
    (page,) = calls
    sent = page["entities"][0]["tricks"]
    assert [tr["t"] for tr in sent] == [T + i for i in range(16)]
    assert [tr["kind"] for tr in sent] == [kinds[i % len(kinds)] for i in range(16)]


# Version 3: signal, the screen losing its signal for a while (its look and its hold).

def _signal(**change):
    trick = {"t": T + 6, "kind": "signal", "look": "bars", "hold": 8}
    for key, value in change.items():
        if value is _DROP:
            del trick[key]
        else:
            trick[key] = value
    return trick


@pytest.mark.parametrize("look", ["black", "bars", "static"])
def test_a_signal_is_kept_with_only_its_look_and_hold(look):
    entity = _extract(_entity([_signal(look=look, x=0.5, y=0.5, size=1, deg=8, extra="x")]))
    assert entity["tricks"] == [{"t": T + 6, "kind": "signal", "look": look, "hold": 8.0}]


def test_a_signal_without_a_look_is_black():
    entity = _extract(_entity([_signal(look=_DROP)]))
    assert entity["tricks"] == [{"t": T + 6, "kind": "signal", "look": "black", "hold": 8.0}]


@pytest.mark.parametrize("hold", [1, 600, 37.5])
def test_the_edges_of_a_signal_hold_are_kept(hold):
    entity = _extract(_entity([_signal(hold=hold)]))
    assert entity["tricks"][0]["hold"] == hold


SIGNAL_BAD = {
    "hold_missing": (_signal(hold=_DROP), "trick_hold"),
    "hold_short": (_signal(hold=0.9), "trick_hold"),
    "hold_long": (_signal(hold=600.5), "trick_hold"),
    "hold_text": (_signal(hold="8"), "trick_hold"),
    "hold_bool": (_signal(hold=True), "trick_hold"),
    "hold_null": (_signal(hold=None), "trick_hold"),
    "hold_nan": (_signal(hold=float("nan")), "trick_hold"),
    "look_unknown": (_signal(look="snow"), "trick_look"),
    "look_upper": (_signal(look="BARS"), "trick_look"),
    "look_null": (_signal(look=None), "trick_look"),
    "look_number": (_signal(look=1), "trick_look"),
    "look_empty": (_signal(look=""), "trick_look"),
    "t_missing": (_signal(t=_DROP), "trick_t"),
    "kind_old_name": (_signal(kind="dark"), "trick_kind"),
}


@pytest.mark.parametrize("name", sorted(SIGNAL_BAD))
def test_a_bad_signal_is_dropped_alone(name, capsys):
    bad, reason = SIGNAL_BAD[name]
    tricks = [V2_GOOD["crack"], bad, _signal(t=T + 20)]
    entity = _extract(_entity(tricks))
    assert entity is not None and entity["id"] == "elf"
    assert entity["tricks"] == [V2_KEPT["crack"], {"t": T + 20, "kind": "signal", "look": "bars", "hold": 8.0}]
    out = capsys.readouterr().out
    assert "sprite_trick_invalid" in out and f"reason={reason}" in out and "trick=1" in out


def test_a_signal_reaches_the_page():
    calls = []
    client = SimpleNamespace(
        _extract_sprite_show=PiFrameClient._extract_sprite_show,
        renderer=SimpleNamespace(set_sprite=calls.append),
        sprite_sound=SimpleNamespace(update=lambda cues, latency_ms: None),
    )
    tricks = [V2_GOOD["crack"], _signal(t=T + 7, look="static"), _signal(t=T + 9, look=_DROP)]
    PiFrameClient._handle_sprite_show(client, {}, _show([_entity(tricks)]))
    (page,) = calls
    assert page["entities"][0]["tricks"] == [
        V2_KEPT["crack"],
        {"t": T + 7, "kind": "signal", "look": "static", "hold": 8.0},
        {"t": T + 9, "kind": "signal", "look": "black", "hold": 8.0},
    ]
