#!/usr/bin/env python3
"""
PiFrame client: WebSocket bridge that drives Chromium kiosk playback.

Keeps a single long-lived Chromium process alive under `cage` and updates a
local browser state file to switch between videos, video playlists, image
slideshows, and a looping idle placeholder. This provides one renderer for all
media types and keeps the display owned by the browser instead of bouncing
between specialized viewers.
"""

from __future__ import annotations

import argparse
import functools
import json
import math
import os
import posixpath
import random
import re
import shlex
import shutil
import signal
import socket
import subprocess
import sys
import threading
import time
import uuid
from collections import deque
from dataclasses import dataclass
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple
from urllib.parse import urlsplit

import websocket
from browser_renderer_template import render_browser_html

# Shared whole-house-audio timeline math - verbatim mirror of
# woozlescape core/audio_sync.py's pure-function section (module
# docstring there explains the mirror relationship; woozlescape's
# tests/test_audio_sync.py pins this file's constants + math).
import audio_sync

try:
    import psutil  # type: ignore
except ImportError:  # pragma: no cover
    psutil = None

# ---------------------------------------------------------------------------
# Configuration defaults (env overrides where noted)
# ---------------------------------------------------------------------------
STATUS_UPDATE_INTERVAL = 2  # seconds; periodic backstop in case events are lost
SERVER_DEFAULT = os.environ.get("PIFRAME_SERVER", "ws://192.168.100.100:8080/ws")
NAS_ROOT = os.environ.get("PIFRAME_NAS_ROOT", "/mnt/nas").rstrip("/") or "/mnt/nas"
CHROMIUM_BIN = os.environ.get("PIFRAME_CHROMIUM_BIN", "chromium").strip() or "chromium"
CAGE_BIN = os.environ.get("PIFRAME_CAGE_BIN", "cage").strip() or "cage"
# -d: no client-side decorations. -s: allow VT switching, so
# Ctrl+Alt+F2..F6 on a plugged-in keyboard reaches a getty console
# while the kiosk (or a webview) is on screen - cage swallows the chord
# otherwise. Set PIFRAME_CAGE_VT_SWITCH=0 to lock it back down.
CAGE_ARGS = ["-d"] + (
    ["-s"] if os.environ.get("PIFRAME_CAGE_VT_SWITCH", "1").strip() != "0" else []
)
WLRCTL_BIN = os.environ.get("PIFRAME_WLRCTL_BIN", "wlrctl").strip() or "wlrctl"
WLR_RANDR_BIN = os.environ.get("PIFRAME_WLR_RANDR_BIN", "wlr-randr").strip() or "wlr-randr"
# Output rotation is applied at the compositor (cage) via wlr-randr so the
# framebuffer is natively portrait. This makes VNC viewers see the screen
# upright without any client-side rotation, which most VNC clients don't
# support. Set BROWSER_ROTATION_DEGREES to 0 because the renderer's CSS
# rotation would double-rotate against the compositor transform.
OUTPUT_TRANSFORM = os.environ.get("PIFRAME_OUTPUT_TRANSFORM", "90").strip() or "90"
# Optional framebuffer-mode override applied alongside the transform.
# Empty string = honor the TV's native mode (EDID-detected). Set to a
# `WIDTHxHEIGHT` or `WIDTHxHEIGHT@RATE` string (matching `wlr-randr`'s
# --mode argument) to force a lower output resolution. The intended
# use case is dropping 4K (3840x2160) TVs to 1080p so Chromium / the
# Butterchurn visualizer composite at 1/4 the pixels, letting the TV's
# built-in scaler upsample to native. Big win on the V3D core; loss
# of sharpness on photo content is acceptable at typical viewing
# distances.
# "auto" (bootstrap's default) decides per kiosk start from the
# connected TV's preferred mode: bigger than 1080p -> AUTO_4K_MODE,
# otherwise native. That keeps the unit file identical on every frame
# (and in a cloned SD image) whatever TV it drives.
OUTPUT_MODE = os.environ.get("PIFRAME_OUTPUT_MODE", "").strip()
DISPLAY_WATCH_SCRIPT = Path(__file__).resolve().parent / "display_watch.py"
# display_watch.py's EDID recovery (re-read a missing EDID, replug, switch
# to the TV's mode). PIFRAME_DISPLAY_RECOVERY=0 leaves only the rotation
# watch - for a TV that misbehaves under it.
DISPLAY_RECOVERY = os.environ.get("PIFRAME_DISPLAY_RECOVERY", "1").strip().lower() not in (
    "0", "false", "no", "off"
)
AUTO_4K_MODE = "1920x1080@60"


def _resolve_output_mode(value: str) -> str:
    """Resolve PIFRAME_OUTPUT_MODE=auto against the connected HDMI TV.

    The first line of a DRM connector's `modes` file is the panel's
    preferred (EDID-native) mode. A disconnected TV (e.g. unpowered at
    kiosk start) resolves to native, which is always safe."""
    if value.lower() == "native":
        return ""
    if value.lower() != "auto":
        return value
    for status in sorted(Path("/sys/class/drm").glob("card*-HDMI-A-*/status")):
        try:
            if status.read_text().strip() != "connected":
                continue
            width, height = (int(v) for v in (status.parent / "modes").read_text().split()[0].split("x")[:2])
        except (OSError, ValueError, IndexError):
            continue
        return AUTO_4K_MODE if width * height > 1920 * 1080 else ""
    return ""
BROWSER_ROTATION_DEGREES = 0
# Kiosk vsync policy. Default (unset/0): vsync ON so rAF locks to the
# panel's refresh - the mural sprite overlay and any UI motion get even
# 60Hz frame pacing. Set to 1 to restore the historical unbounded-fps
# behavior (--disable-frame-rate-limit + --disable-gpu-vsync), which
# lets Butterchurn render past its ~40fps-under-vsync budget at the
# cost of irregular presentation pacing for everything else.
UNBOUNDED_FPS = os.environ.get("PIFRAME_UNBOUNDED_FPS", "").strip().lower() in (
    "1", "true", "yes"
)
# Bundled Chromium extension that forces video sites off AV1.
# Loaded only in webview mode (kiosk renderer's content is from
# the NAS and never AV1, so kiosk mode runs without it). The Pi 5
# has no AV1 hardware decode and libdav1d on the CPU caps 1080p60
# AV1 at ~50% delivered frames; H.264 / VP9 are dramatically
# lighter here.
H264IFY_EXTENSION_DIR = Path(__file__).resolve().parent / "vendor" / "h264ify"
BROWSER_STATE_FILE = Path("/tmp/piframe_browser_state.json")
# The mural creatures, in a file of their own: the page reads the state file
# four times a second but this one only when `sprite_seq` in it changes.
BROWSER_SPRITE_FILE = Path("/tmp/piframe_browser_sprite.json")
BROWSER_HTML_FILE = Path("/tmp/piframe_browser.html")
BROWSER_PROFILE_DIR = Path("/tmp/piframe_chromium_profile")
BROWSER_CACHE_DIR = Path("/tmp/piframe_chromium_cache")
BROWSER_LOG_FILE = Path("/tmp/piframe_browser.log")
CLIENT_SETTINGS_FILE = Path(__file__).resolve().parent / "client_settings.json"
BROWSER_LOG_MAX_BYTES = int(
    float(os.environ.get("PIFRAME_BROWSER_LOG_MAX_BYTES", str(5 * 1024 * 1024)))
)
BROWSER_LOG_BACKUPS = max(1, int(os.environ.get("PIFRAME_BROWSER_LOG_BACKUPS", "3")))
BROWSER_MIN_ITEM_DURATION = 1.0
BROWSER_STATE_POLL_MS = 250
# Loopback channel the browser POSTs to when it advances a slide. Status
# loop reads the latest reported index and forwards it to the manager.
BROWSER_EVENT_HOST = "127.0.0.1"
BROWSER_EVENT_PORT = int(os.environ.get("PIFRAME_BROWSER_EVENT_PORT", "18888"))
# Audio companion sidecar - separate mpv process so the audio device is
# decoupled from Chromium's <video>. Chromium on Pi keeps the audio
# device locked while a video plays (even muted), which prevents an
# in-page <audio> element from claiming HDMI. mpv opens its own audio
# stream via PulseAudio/PipeWire (or ALSA dmix), so the audio server
# mixes them at the OS level.
COMPANION_MPV_BIN = os.environ.get("PIFRAME_COMPANION_MPV_BIN", "mpv").strip() or "mpv"
COMPANION_MPV_SOCKET = Path(os.environ.get("PIFRAME_COMPANION_MPV_SOCKET", "/tmp/piframe_companion_mpv.sock"))
COMPANION_MPV_LOG_FILE = Path("/tmp/piframe_companion_mpv.log")
BROWSER_TRANSITION = os.environ.get("PIFRAME_BROWSER_TRANSITION", "fade").strip() or "fade"
BROWSER_TRANSITION_DURATION_MS = max(
    0,
    int(float(os.environ.get("PIFRAME_BROWSER_TRANSITION_DURATION_MS", "600"))),
)
BROWSER_VIDEO_FILL_MODE = (
    os.environ.get("PIFRAME_BROWSER_VIDEO_FILL_MODE", "contain").strip() or "contain"
)
BROWSER_SHOW_HUD = (
    os.environ.get("PIFRAME_BROWSER_SHOW_HUD", "").strip().lower()
    in {"1", "true", "t", "yes", "y", "on"}
)
IDLE_MEDIA_ENV = "PIFRAME_IDLE_MEDIA"
# Bundled locally so idle display doesn't depend on the NAS being reachable.
# Priority: HTML page > animated mp4 > still png > still jpg.
_IDLE_MEDIA_DIR = Path(__file__).resolve().parent
IDLE_MEDIA_DEFAULT_CANDIDATES = (
    str(_IDLE_MEDIA_DIR / "idle.html"),
    str(_IDLE_MEDIA_DIR / "idle.mp4"),
    str(_IDLE_MEDIA_DIR / "idle.png"),
    str(_IDLE_MEDIA_DIR / "idle.jpg"),
)

# Audio visualizer presets the bundle ships with. Heartbeat reports
# this list to the orchestrator so the audio-playlist inspector can
# offer a per-playlist visualizer dropdown sourced from each Pi's
# capabilities (vs hard-coding on the server). Source of truth here -
# browser_renderer_template.py uses this same list to filter the
# Butterchurn preset map at runtime.
AUDIO_VISUALIZER_PRESETS = [
    "martin - reflections on black tiles",
    "flexi + amandio c - organic12-3d-2",
    "Eo.S. + Zylot - skylight",
    "Flexi + amandio c - piercing 05",
    "flexi + geiss - pogo cubes vs. tokamak vs. game of life",
    "Flexi, martin + geiss - dedicated to the sherwin maxawow",
    "martin - disco mix 4",
    "martin - mandelbox explorer",
    "martin - mucus cervix",
    "suksma - heretical crosscut playpen",
]


def _default_idle_media() -> str:
    for candidate in IDLE_MEDIA_DEFAULT_CANDIDATES:
        try:
            if Path(candidate).exists():
                return candidate
        except OSError:
            continue
    # No bundled idle file present; return the jpg path as a last-resort
    # placeholder (the renderer treats a missing idle as "blank").
    return IDLE_MEDIA_DEFAULT_CANDIDATES[-1]


IMAGE_EXTENSIONS = {
    ".jpg",
    ".jpeg",
    ".png",
    ".webp",
    ".bmp",
    ".gif",
    ".tif",
    ".tiff",
    ".heic",
    ".avif",
}
# What the kiosk's Chromium on a Pi 5 plays, measured on a frame on
# 2026-10-25 and written up in the manager's docs. H.264 and AV1 play
# smoothly at 1080p; 4K plays only in AV1 (and choppy). HEVC does not play
# at all (this Chromium build has no HEVC decoder: the screen just sits
# still). VP8 / VP9 are Chromium's own software decoders. Anything else
# (MPEG-4, MPEG-2, WMV, ProRes) it cannot decode. It opens MP4 / M4V / MOV /
# MKV / WebM files and not AVI / WMV / FLV. Reported in every status as
# `video_support` (see _video_support), so the manager stops sending this
# screen what it can't play.
VIDEO_PLAYABLE_EXTENSIONS = {".mp4", ".mkv", ".webm", ".mov", ".m4v"}
VIDEO_CODECS = ("av1", "h264", "vp8", "vp9")  # ffprobe codec names
VIDEO_MAX_EDGE = 1920  # longest edge it plays, any codec
VIDEO_MAX_EDGE_BY_CODEC = {"av1": 3840}  # codecs it plays past that
# Video files the library accepts that this Chromium can't open. Still
# video to the frame, so the page tries its <video> and says the format
# isn't supported instead of showing a broken picture, but never reported
# as playable.
VIDEO_UNPLAYABLE_EXTENSIONS = {".avi", ".wmv", ".flv"}
VIDEO_EXTENSIONS = VIDEO_PLAYABLE_EXTENSIONS | VIDEO_UNPLAYABLE_EXTENSIONS
AUDIO_EXTENSIONS = {".mp3", ".m4a", ".wav", ".flac", ".aac", ".ogg", ".opus"}

# Mural sprite overlay (Road B) wire limits. The kiosk keeps one pooled
# div per entity and one rAF loop, and only the creatures near its own
# screen cost it anything to draw; the renderer enforces the same number.
# Matches the manager's cap (woozlescape pfm/routes/mural.py _MAX_ENTITIES),
# measured on frame-office-side (its docs/subsystems/mural.md, "How many
# creatures"), and reported in the status as `sprite_entities`: a manager
# sends a frame that doesn't say so at most 16.
SPRITE_MAX_ENTITIES = 256
# Sprite-sheet animation bounds. `frames` is how many equal cells the sheet
# holds (no most: the manager keeps a sheet within what a frame draws well),
# `cols` how many to a row (all in one row without), `seq` the cell for each
# tick when present, and `fps` how fast the kiosk ticks.
SPRITE_ANIM_MIN_FRAMES = 2
SPRITE_ANIM_MIN_FPS = 0.5
SPRITE_ANIM_MAX_FPS = 30.0
# Reported in the status: this kiosk reads sprite SHEETS (a grid, a play
# order, any number of frames). The manager sends a frame that doesn't say
# so the old one-row strip instead.
SPRITE_SHEETS = 1
# The only web hosts a sprite image may come from (a host equal to one, or a
# subdomain of one), always https. Planespotters.net's terms: its photos load
# straight from the address it returns, unchanged, on the device that shows
# them, so a flyover card's aircraft photo is fetched by the kiosk itself.
SPRITE_WEB_HOSTS = ("t.plnspttrs.net", "cdn.planespotters.net")
# Reported in the status: this kiosk shows web sprite images from those hosts.
SPRITE_WEB = 1
# Reported in the status: this kiosk stops drawing an entity once its own
# `until` (epoch seconds) has passed, with no take-off from the manager.
SPRITE_UNTIL = 1
# An entity's `fx`: how it comes in and goes out (only how it is drawn; its
# place is the motion's). The kinds, the most seconds one may take, and the
# most world units a slide may travel.
SPRITE_FX_KINDS = ("fade", "slide")
SPRITE_FX_MAX_S = 5.0
SPRITE_FX_DEFAULT_S = 0.6
SPRITE_FX_MAX_DY = 20000.0
# Reported in the status: this kiosk plays an entity's `fx`.
SPRITE_FX = 1
# A scripted creature (`motion.mode == "script"`): a timed run of beats played
# once on the clock, each beat with its own picture. At most this many beats
# and this many different pictures, and each beat's start and end center a
# world fraction within these bounds (a creature may stand outside the world).
SPRITE_SCRIPT_MAX_SEGMENTS = 64
SPRITE_SCRIPT_MAX_URLS = 12
SPRITE_SCRIPT_MIN_FRAC = -1.0
SPRITE_SCRIPT_MAX_FRAC = 2.0
# Reported in the status: this kiosk plays scripted creatures. The manager
# sends one only to a frame that says so.
SPRITE_SCRIPT = 1
# A scripted creature's `cues`: timed sounds this frame plays as the creature
# does something on it (a giggle as it peeks, a boing as it hops). At most this
# many per entity (the first ones; more are dropped), each a `.wav` under the
# media root, its `gain` an amplitude factor within 0..SPRITE_CUE_MAX_GAIN.
SPRITE_CUES_MAX = 32
SPRITE_CUE_MAX_GAIN = 2.0
# Reported in the status (while `paplay` and `pacat` are installed): this
# frame plays a scripted creature's cues. The manager sends cues only to a
# frame that says so.
SPRITE_SOUND = 1
# A scripted creature's `tricks`: timed mischief the PAGE plays on the
# picture it shows. Picture tricks move the picture (`tilt` knocks it
# crooked about the middle of its top edge, `shake` jolts it, `drop` lets it
# fall off its nail, `suck` pulls it into a point); marks are put on it
# (`paint`, a splat on the picture) or on the screen's glass (`crack`), or
# the screen loses its signal for a while (`signal`: black, a test card or
# snow). At
# most this many per entity (the first ones). `deg` within
# +-SPRITE_TRICK_MAX_DEG and never 0; each kind's `hold` within its own
# range (SPRITE_TRICK_HOLD_S); `x` / `y` shares of the screen as the viewer
# sees it.
SPRITE_TRICKS_MAX = 16
SPRITE_TRICK_KINDS = ("tilt", "shake", "drop", "suck", "paint", "crack", "signal")
SPRITE_TRICK_MAX_DEG = 15.0
SPRITE_TRICK_MIN_HOLD_S = 1.0
SPRITE_TRICK_MAX_HOLD_S = 120.0
SPRITE_TRICK_HOLD_S = {
    "tilt": (SPRITE_TRICK_MIN_HOLD_S, SPRITE_TRICK_MAX_HOLD_S),
    "shake": (0.2, 10.0),
    "drop": (1.0, 120.0),
    "suck": (1.0, 120.0),
    "paint": (1.0, 600.0),
    "crack": (1.0, 600.0),
    "signal": (1.0, 600.0),
}
# A `signal` trick's looks; left out it is "black".
SPRITE_TRICK_SIGNAL_LOOKS = ("black", "bars", "static")
SPRITE_TRICK_SHAKE_AMOUNT = (0.2, 4.0)
# (min, max, default when left out) of a mark's `size`, in screen widths.
SPRITE_TRICK_SIZE = {"paint": (0.1, 1.0, 0.35), "crack": (0.2, 1.5, 0.6)}
# Reported in the status: this frame plays a scripted creature's tricks,
# every kind above (1 meant `tilt` only, 2 every kind but `signal`). The
# manager sends tricks only to a frame that says so.
SPRITE_TRICKS = 3
# The cue player (SpriteSound). Each sound is its own `paplay`, started this
# long before its moment: what `paplay` takes from start to sound with the
# sink awake (measured on a frame: a 0.10 s file runs 0.227 s start to exit).
try:
    SOUND_LEAD_S = max(0.0, float(os.environ.get("PIFRAME_SOUND_LEAD_MS", "80"))) / 1000.0
except ValueError:
    SOUND_LEAD_S = 0.08
SOUND_PLAYER_BIN = "paplay"
SOUND_AWAKE_BIN = "pacat"
# A cue already later than this when it arrives (or when its moment is
# reached) is skipped, never played late.
SOUND_LATE_S = 0.25
# The silent keep-awake stream opens this long before a cue's start (at once
# when the cue is nearer) and closes once no sound plays and none is that near:
# a TV drops the start of sound that follows silence, and an idle sink takes a
# moment to wake.
SOUND_AWAKE_BEFORE_S = 2.0
# Sounds heard at once; one more stops the oldest.
SOUND_MAX_PLAYING = 4
# How often the player looks at its running sounds while any plays, and how
# long a stopped one has to exit before it is killed.
SOUND_POLL_S = 0.05
SOUND_STOP_GRACE_S = 1.0
# A cue started or skipped is remembered this long (from its start moment) so
# the same show arriving again never starts it twice.
SOUND_FORGET_S = 120.0
# PulseAudio's 100% stream volume (PA_VOLUME_NORM).
PA_VOLUME_NORM = 65536
# What this client can do, sent when it registers and in every status report.
# "grow_row": a re-sent clock-synced slideshow row that is longer but the same
# playlist (same playlist_name, still holding the picture on screen) swaps in
# place on the page: no repaint unless the current slot's picture changed, and
# a pause holds. The manager sends a longer row only to frames that list it.
# "slide_video": a slideshow may hold videos and carry `video_mode`: "loop"
# (each video muted and looping for a picture's turn, clock-synced or not)
# or "once" (each plays to its end, free-running). The manager sends a video
# in a slideshow only to frames that list it.
# "moving_picture": a slideshow may carry `moving`, a picture's prepared file
# (each of its clips as a segment between holds of the still, `segments`) with
# how often it plays (`gap`, `random`), which clip (`shuffle`) and whether it
# is heard (`sound`). The picture rests on a still frame of the file and now
# and then plays one segment, timed like a picture. The manager sends
# `moving` only to frames that list it.
CLIENT_FEATURES = ("grow_row", "slide_video", "moving_picture")
# The slideshow's `video_mode` values; anything else counts as absent.
SLIDESHOW_VIDEO_MODES = ("loop", "once")
# A moving picture's `gap`: 0 (plays again right after it ends), "turn" (once
# each time it is shown), or seconds between plays (MOVING_GAP_MIN_S to
# MOVING_GAP_MAX_S). Missing or anything else: MOVING_GAP_DEFAULT_S.
MOVING_GAP_DEFAULT_S = 60
MOVING_GAP_MIN_S = 3
MOVING_GAP_MAX_S = 3600
_SPRITE_WEB_HOST_CHARS = frozenset("abcdefghijklmnopqrstuvwxyz0123456789.-")


# ---------------------------------------------------------------------------
# Helper utilities
# ---------------------------------------------------------------------------
def _normalize_media_url(url: Optional[str]) -> Optional[str]:
    """Map UNC/IP-style paths to the configured NAS mount for Linux clients."""
    if not url:
        return url
    value = url.strip()
    if value.startswith(f"{NAS_ROOT}/") or value == NAS_ROOT:
        return value

    if value.startswith("//") or value.startswith("\\\\") or value.startswith("/192."):
        normalized = value.replace("\\", "/").lstrip("/ ")
        parts = [p for p in normalized.split("/") if p]
        if len(parts) >= 3:
            start_idx = 2  # drop host + share
            third = parts[2].lower().replace(" ", "")
            if third in {"piframemedia", "frametv"}:
                start_idx = 3  # also drop known container folder
            remaining = "/".join(parts[start_idx:])
            return f"{NAS_ROOT}/{remaining}" if remaining else NAS_ROOT
    return value


def _video_support() -> Dict[str, Any]:
    """The status's `video_support`: what videos this screen plays (see
    VIDEO_PLAYABLE_EXTENSIONS). Always the same, whatever is playing."""
    return {
        "codecs": sorted(VIDEO_CODECS),
        "containers": sorted(ext.lstrip(".") for ext in VIDEO_PLAYABLE_EXTENSIONS),
        "max_edge": VIDEO_MAX_EDGE,
        "max_edge_by_codec": dict(VIDEO_MAX_EDGE_BY_CODEC),
    }


def _media_file_src(path_str: str) -> str:
    """Return the browser-loadable src for a local media path.

    The kiosk page is itself a local file, so every media element is fed a
    `file://` URI. This is the single place that mapping lives - playlist
    items (`_make_item`) and the mural sprite overlay share it, so a sprite
    image loads exactly like any other library file. Raises ValueError for
    a non-absolute path (Path.as_uri's contract); callers that take remote
    input must guard."""
    return Path(path_str).as_uri()


def _sprite_web_url(value: Any) -> bool:
    """True when `value` is an https address on one of SPRITE_WEB_HOSTS: no
    credentials, no port, a plain host name. The address is then used exactly
    as given. A backslash, space or control character anywhere refuses it
    (a browser reads `\\` as `/`, so the host Python sees would not be the one
    Chromium fetches from)."""
    if not isinstance(value, str) or not value.startswith("https://"):
        return False
    if any(ch <= " " or ch in "\\\x7f" for ch in value):
        return False
    try:
        parts = urlsplit(value)
    except ValueError:
        return False
    host = parts.hostname or ""
    if not host or parts.netloc.lower() != host:
        return False  # credentials, a port, or brackets
    if not set(host) <= _SPRITE_WEB_HOST_CHARS:
        return False
    return any(host == allowed or host.endswith("." + allowed) for allowed in SPRITE_WEB_HOSTS)


def _sprite_cue_path(value: Any) -> Optional[str]:
    """A sound cue's `url` as a file path, or None when it is unusable.

    Mapped exactly as a sprite's url is (`_normalize_media_url`, the share's
    UNC form onto NAS_ROOT), then kept only when it is a `.wav` inside
    NAS_ROOT in its plain form: `paplay` reads it straight off the mount, so
    a `..`, a doubled slash or anything outside the media root is refused."""
    if not isinstance(value, str):
        return None
    path = (_normalize_media_url(value) or "").strip()
    if not path.startswith(f"{NAS_ROOT}/") or posixpath.normpath(path) != path:
        return None
    if not path.lower().endswith(".wav"):
        return None
    return path


def _finite_number(value: Any) -> Optional[float]:
    """Return `value` as a float when it is a real finite number, else None.

    bool is rejected on purpose: it is an int subclass, so a bare
    isinstance((int, float)) guard would let True/False through as 1/0."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    if not math.isfinite(value):
        return None
    return float(value)


def _sprite_fx(raw: Any) -> Optional[Dict[str, Any]]:
    """An entity's `fx`, normalized, or None for no transition at all.

    {in, out: "fade" | "slide", s: seconds (0 < s <= SPRITE_FX_MAX_S, else
    SPRITE_FX_DEFAULT_S when left out), dy: world units (0..SPRITE_FX_MAX_DY),
    out_at: epoch seconds}. Any key may be left out; one that is there and
    wrong drops the whole fx, so the entity is drawn as it always was. Other
    keys are not passed on. One with neither `in` nor `out` has nothing to
    play and is left off."""
    if not isinstance(raw, dict):
        return None
    s = _finite_number(raw["s"]) if "s" in raw else SPRITE_FX_DEFAULT_S
    if s is None or not 0 < s <= SPRITE_FX_MAX_S:
        return None
    fx: Dict[str, Any] = {"s": s}
    for key in ("in", "out"):
        if key in raw:
            if raw[key] not in SPRITE_FX_KINDS:
                return None
            fx[key] = raw[key]
    if "in" not in fx and "out" not in fx:
        return None
    if "dy" in raw:
        dy = _finite_number(raw["dy"])
        if dy is None or not 0 <= dy <= SPRITE_FX_MAX_DY:
            return None
        fx["dy"] = dy
    if "out_at" in raw:
        out_at = _finite_number(raw["out_at"])
        if out_at is None or out_at <= 0:
            return None
        fx["out_at"] = out_at
    return fx


def _is_hex_color(value: Any) -> bool:
    """True for a '#rrggbb' string - the sprite overlay's only color form."""
    return (
        isinstance(value, str)
        and len(value) == 7
        and value[0] == "#"
        and all(ch in "0123456789abcdefABCDEF" for ch in value[1:])
    )


def _coerce_bool(value: Any, *, default: bool = False) -> bool:
    """Best-effort bool coercion for JSON-ish inputs (bool/int/str)."""
    if value is None:
        return default
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return bool(value)
    if isinstance(value, str):
        text = value.strip().lower()
        if text in {"1", "true", "t", "yes", "y", "on"}:
            return True
        if text in {"0", "false", "f", "no", "n", "off", ""}:
            return False
    return default


def get_system_info() -> Dict[str, str]:
    """Gather basic system identification details."""
    info: Dict[str, str] = {}

    try:
        info["os"] = f"{os.uname().sysname} {os.uname().release}"
        info["platform"] = os.uname().version
    except Exception:
        info["os"] = "Unknown"
        info["platform"] = "Unknown"

    try:
        mac = ":".join(
            [f"{(uuid.getnode() >> shift) & 0xFF:02x}" for shift in range(0, 2 * 6, 2)][
                ::-1
            ]
        )
        info["mac_address"] = mac
    except Exception:
        info["mac_address"] = "Unknown"

    try:
        temp_socket = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        temp_socket.connect(("8.8.8.8", 80))
        info["ip_address"] = temp_socket.getsockname()[0]
        temp_socket.close()
    except Exception:
        info["ip_address"] = "Unknown"

    return info


def _collect_system_metrics() -> Dict[str, Any]:
    """Collect lightweight system metrics for status reporting (best-effort)."""
    metrics: Dict[str, Any] = {}

    if psutil:
        try:
            metrics["cpu_percent"] = psutil.cpu_percent(interval=None)
        except Exception:
            pass
        try:
            vm = psutil.virtual_memory()
            metrics.update(
                {
                    "memory_percent": vm.percent,
                    "memory_used_bytes": int(vm.used),
                    "memory_total_bytes": int(vm.total),
                }
            )
        except Exception:
            pass
        try:
            du = psutil.disk_usage("/")
            metrics.update(
                {
                    "storage_percent": du.percent,
                    "storage_used_bytes": int(du.used),
                    "storage_total_bytes": int(du.total),
                }
            )
        except Exception:
            pass

    if "storage_total_bytes" not in metrics:
        try:
            stat = os.statvfs("/")
            total = stat.f_frsize * stat.f_blocks
            available = stat.f_frsize * stat.f_bavail
            used = total - available
            metrics["storage_total_bytes"] = int(total)
            metrics["storage_used_bytes"] = int(used)
            if total:
                metrics["storage_percent"] = (used / total) * 100.0
        except Exception:
            pass

    if "cpu_percent" not in metrics:
        try:
            load1, _, _ = os.getloadavg()
            cpu_count = os.cpu_count() or 1
            metrics["cpu_percent"] = max(0.0, min(100.0, (load1 / cpu_count) * 100.0))
        except Exception:
            pass

    if "memory_total_bytes" not in metrics:
        try:
            meminfo: Dict[str, str] = {}
            with open("/proc/meminfo", "r", encoding="utf-8") as mem_file:
                for line in mem_file:
                    if ":" not in line:
                        continue
                    key, value = line.split(":", 1)
                    meminfo[key.strip()] = value.strip()
            total_kb = float(meminfo.get("MemTotal", "0 kB").split()[0])
            available_kb = float(meminfo.get("MemAvailable", "0 kB").split()[0])
            used_kb = max(total_kb - available_kb, 0.0)
            metrics["memory_total_bytes"] = int(total_kb * 1024)
            metrics["memory_used_bytes"] = int(used_kb * 1024)
            if metrics["memory_total_bytes"]:
                metrics["memory_percent"] = (
                    metrics["memory_used_bytes"]
                    / metrics["memory_total_bytes"]
                    * 100.0
                )
        except Exception:
            pass

    if "temperature_c" not in metrics:
        try:
            for temp_path in Path("/sys/class/thermal").glob("thermal_zone*/temp"):
                try:
                    raw = temp_path.read_text(encoding="utf-8").strip()
                    temp = float(raw) / 1000.0
                    metrics["temperature_c"] = temp
                    metrics["temperature_f"] = temp * 9.0 / 5.0 + 32.0
                    break
                except Exception:
                    continue
        except Exception:
            pass

    return metrics


def _log(event: str, **fields: Any) -> None:
    """Emit compact structured logs that stay readable in journalctl."""
    timestamp = time.strftime("%Y-%m-%d %H:%M:%S")
    parts = [f"[{timestamp}]", event]
    for key, value in fields.items():
        if value is None:
            continue
        parts.append(f"{key}={value}")
    print(" | ".join(parts), flush=True)


LAST_UPDATE_FILE = Path(
    os.environ.get("PIFRAME_LAST_UPDATE_FILE", "/tmp/piframe_last_update.json")
)


def _read_and_consume_last_update() -> Optional[Dict[str, Any]]:
    """Read the marker file dropped by update.sh after a successful
    pull, then delete it so the same record isn't re-reported every
    boot. Returned dict is shipped home in the next status_update
    heartbeat so the server's System tab can confirm a restart took
    and show what changed.

    Returns None if the file is missing, malformed, or unreadable. We
    swallow errors aggressively here - this is a nice-to-have signal,
    not a correctness requirement."""
    try:
        if not LAST_UPDATE_FILE.exists():
            return None
        data = json.loads(LAST_UPDATE_FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    finally:
        try:
            if LAST_UPDATE_FILE.exists():
                LAST_UPDATE_FILE.unlink()
        except OSError:
            pass
    return data if isinstance(data, dict) else None


def _read_client_version() -> Optional[str]:
    """Best-effort: short git SHA of the running checkout. Surfaced in
    status_update heartbeats so the server's System tab can show the
    operator which commit each Pi is running. Returns None when git
    isn't available or the directory isn't a checkout (e.g. unzipped
    tarball install)."""
    repo_dir = Path(__file__).resolve().parent
    git_bin = shutil.which("git")
    if not git_bin:
        return None
    try:
        result = subprocess.run(
            [git_bin, "-C", str(repo_dir), "rev-parse", "--short", "HEAD"],
            capture_output=True,
            text=True,
            timeout=3,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    sha = (result.stdout or "").strip()
    return sha or None


def _detect_audio_server() -> str:
    """Return one of: 'pipewire', 'pulseaudio', 'alsa-only'.

    Bare ALSA is single-stream by default - whichever process opens
    the audio device first holds it exclusive. The audio companion
    (mpv sidecar) won't be audible while Chromium's <video> is
    playing through the same device. PA / PipeWire add a userspace
    mixer that splits one audio device across N processes.

    Detection order:
      1. pactl (PA CLI) - succeeds when either real PA or
         pipewire-pulse is running. Output mentions "PipeWire" when
         it's the latter.
      2. pgrep for the daemon names directly.
      3. /run/user/<uid>/{pulse,pipewire-0} sockets - lighter than
         spawning subprocesses.
    """
    pactl = shutil.which("pactl")
    if pactl:
        try:
            result = subprocess.run(
                [pactl, "info"],
                capture_output=True, text=True, timeout=2, check=False,
            )
            if result.returncode == 0:
                if "PipeWire" in (result.stdout or ""):
                    return "pipewire"
                return "pulseaudio"
        except (OSError, subprocess.SubprocessError):
            pass
    for name in ("pipewire", "pipewire-pulse", "wireplumber"):
        if shutil.which("pgrep"):
            try:
                if subprocess.run(
                    ["pgrep", "-x", name],
                    capture_output=True, timeout=2, check=False,
                ).returncode == 0:
                    return "pipewire"
            except (OSError, subprocess.SubprocessError):
                pass
    if shutil.which("pgrep"):
        try:
            if subprocess.run(
                ["pgrep", "-x", "pulseaudio"],
                capture_output=True, timeout=2, check=False,
            ).returncode == 0:
                return "pulseaudio"
        except (OSError, subprocess.SubprocessError):
            pass
    try:
        uid = os.geteuid()
        runtime = Path(f"/run/user/{uid}")
        if (runtime / "pipewire-0").exists():
            return "pipewire"
        if (runtime / "pulse" / "native").exists():
            return "pulseaudio"
    except Exception:
        pass
    return "alsa-only"


def _set_chromium_sink_input_mute(mute: bool) -> None:
    """Mute (or unmute) Chromium's audio at the PipeWire/PulseAudio
    sink-input level so the companion mpv is audible underneath.

    Why: setting <video>.muted in the renderer only silences that
    element's contribution to Chromium's per-process audio node.
    Chromium's PipeWire node stays connected to the sink and can
    still emit decoded samples, which compete with mpv's stream in
    the mixer (companion audio gets drowned out). Muting at the
    sink-input level cuts Chromium out of the mix cleanly.

    Uses pactl (works against either real PulseAudio or
    pipewire-pulse). Best-effort - returns silently if pactl is
    missing or no Chromium sink-input is found (e.g. nothing is
    playing yet)."""
    pactl = shutil.which("pactl")
    if not pactl:
        return
    try:
        result = subprocess.run(
            [pactl, "list", "sink-inputs", "short"],
            capture_output=True, text=True, timeout=2, check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return
    if result.returncode != 0:
        return
    chromium_ids: list[str] = []
    for line in (result.stdout or "").splitlines():
        # `pactl list sink-inputs short` is whitespace-separated and
        # doesn't include the application.process.binary name. We
        # need the verbose listing to identify which input is
        # Chromium - fall through to the long form.
        pass
    try:
        long_result = subprocess.run(
            [pactl, "list", "sink-inputs"],
            capture_output=True, text=True, timeout=2, check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return
    if long_result.returncode != 0:
        return
    current_id: Optional[str] = None
    for raw in (long_result.stdout or "").splitlines():
        line = raw.strip()
        if line.startswith("Sink Input #"):
            current_id = line.split("#", 1)[1].strip()
            continue
        # Match either application.name = "Chromium" or
        # application.process.binary = "chromium" or node.name with
        # a Chromium prefix (covers chromium / chromium-browser /
        # chrome forks).
        lower = line.lower()
        if current_id is not None and (
            'application.name = "chromium' in lower
            or 'application.process.binary = "chromium' in lower
            or 'node.name = "chromium' in lower
        ):
            chromium_ids.append(current_id)
            current_id = None  # avoid double-matching the same block
    flag = "1" if mute else "0"
    for sid in chromium_ids:
        try:
            subprocess.run(
                [pactl, "set-sink-input-mute", sid, flag],
                capture_output=True, timeout=2, check=False,
            )
        except (OSError, subprocess.SubprocessError):
            continue
    _log("companion_chromium_mute", count=len(chromium_ids), muted=bool(mute))


def _set_chromium_sink_input_volume(level: float) -> None:
    """Set Chromium's sink-input volume to ``level`` (0-100).

    Used in webview mode where the operator drives volume from the
    woozlescape NP tile but the kiosk's renderer state file path
    (``ChromiumRenderer.set_volume`` -> JS reads + applies via
    ``<video>.volume``) doesn't run because Chromium is loading the
    operator URL, not the kiosk HTML.

    Mirrors ``_set_chromium_sink_input_mute`` exactly for the discovery
    walk; only the final pactl command differs. Best-effort - returns
    silently if pactl is missing or no Chromium sink-input has been
    spawned yet (Chromium creates the sink-input lazily on first audio
    frame, so a vol- on a silent page is a no-op until audio plays).
    """
    pactl = shutil.which("pactl")
    if not pactl:
        return
    try:
        long_result = subprocess.run(
            [pactl, "list", "sink-inputs"],
            capture_output=True, text=True, timeout=2, check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return
    if long_result.returncode != 0:
        return
    chromium_ids: list[str] = []
    # Capture current volume per Chromium sink-input so we can skip
    # the pactl set call when the stream is already at the target.
    # Avoids journal spam from the heartbeat-loop drift-correction
    # path that re-checks every ~30s.
    current_volumes: Dict[str, int] = {}
    current_id: Optional[str] = None
    for raw in (long_result.stdout or "").splitlines():
        line = raw.strip()
        if line.startswith("Sink Input #"):
            current_id = line.split("#", 1)[1].strip()
            continue
        lower = line.lower()
        # Volume line shape:
        #   Volume: front-left: 65536 / 100% / 0.00 dB,   front-right: ...
        # We only need to know percent; grab the first occurrence.
        if current_id is not None and line.startswith("Volume:") and current_id not in current_volumes:
            try:
                pct_token = line.split("/", 2)[1].strip()  # "100%"
                current_volumes[current_id] = int(pct_token.rstrip("%"))
            except (IndexError, ValueError):
                pass
        if current_id is not None and (
            'application.name = "chromium' in lower
            or 'application.process.binary = "chromium' in lower
            or 'node.name = "chromium' in lower
        ):
            chromium_ids.append(current_id)
            current_id = None
    clamped = max(0.0, min(100.0, float(level)))
    target_pct = int(round(clamped))
    pct = f"{target_pct}%"
    changed = 0
    for sid in chromium_ids:
        if current_volumes.get(sid) == target_pct:
            continue
        try:
            subprocess.run(
                [pactl, "set-sink-input-volume", sid, pct],
                capture_output=True, timeout=2, check=False,
            )
            changed += 1
        except (OSError, subprocess.SubprocessError):
            continue
    if changed:
        _log("chromium_volume_set", count=changed, level=clamped)


def _load_client_settings(path: Path) -> Dict[str, Any]:
    """Load small persisted client settings from disk."""
    try:
        if not path.exists():
            return {}
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def _save_client_settings(path: Path, payload: Dict[str, Any]) -> None:
    """Persist small client settings atomically."""
    try:
        tmp_path = path.with_suffix(".tmp")
        tmp_path.write_text(json.dumps(payload, indent=2, sort_keys=True), encoding="utf-8")
        tmp_path.replace(path)
    except Exception as exc:
        _log("settings_save_failed", path=path, error=exc)


def _rotate_log(path: Path, *, max_bytes: int, backups: int) -> None:
    """Rotate a log file in-place when it exceeds the configured size."""
    try:
        if not path.exists() or path.stat().st_size < max_bytes:
            return
    except Exception:
        return

    oldest = path.with_name(f"{path.name}.{backups}")
    try:
        if oldest.exists():
            oldest.unlink()
    except Exception:
        pass

    for index in range(backups - 1, 0, -1):
        src = path.with_name(f"{path.name}.{index}")
        dst = path.with_name(f"{path.name}.{index + 1}")
        try:
            if src.exists():
                src.replace(dst)
        except Exception:
            continue

    try:
        path.replace(path.with_name(f"{path.name}.1"))
    except Exception:
        pass


def _clear_stale_wayland_sockets(runtime_dir: str) -> None:
    """Remove leftover wayland-N / wayland-N.lock from a prior crashed cage.

    wlroots fails with "Unable to open Wayland socket: Invalid argument" when
    a stale lockfile is present, so cage exits 1 on every restart until the
    runtime dir is cleaned up.
    """
    try:
        entries = list(Path(runtime_dir).glob("wayland-*"))
    except OSError:
        return
    removed = []
    for entry in entries:
        try:
            entry.unlink()
            removed.append(entry.name)
        except OSError:
            continue
    if removed:
        _log("wayland_sockets_cleared", runtime_dir=runtime_dir, removed=",".join(removed))


def _suppress_chromium_crash_dialog(profile_dir: Path) -> None:
    """Tell Chromium it shut down cleanly so the next launch doesn't show
    the "Restore session?" dialog. piframe-client kills Chromium with
    SIGTERM on every mode swap, which Chromium records as a crash in
    Preferences.exit_type. The flags --disable-session-crashed-bubble
    and --hide-crash-restore-bubble suppress some variants of the
    dialog but not all - the canonical fix is rewriting exit_type +
    exited_cleanly in the profile's Preferences JSON before launch.
    """
    prefs_path = profile_dir / "Default" / "Preferences"
    if not prefs_path.exists():
        return
    try:
        prefs = json.loads(prefs_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return
    profile = prefs.setdefault("profile", {})
    changed = False
    if profile.get("exit_type") != "Normal":
        profile["exit_type"] = "Normal"
        changed = True
    if profile.get("exited_cleanly") is not True:
        profile["exited_cleanly"] = True
        changed = True
    if not changed:
        return
    try:
        prefs_path.write_text(json.dumps(prefs), encoding="utf-8")
    except OSError as exc:
        _log("chromium_prefs_rewrite_failed", error=str(exc))


# ---------------------------------------------------------------------------
# Data structures
# ---------------------------------------------------------------------------
@dataclass
class ClientConfig:
    server: str
    client_id: str
    name: str
    group: str = "default"


NAS_CHECK_INTERVAL = 15.0  # seconds between reads of the NAS folder
NAS_CHECK_TIMEOUT = 3.0  # a read that hasn't answered by then: not answering


def _read_nas_folder(root: str) -> None:
    """One read of the NAS folder; raises when the share doesn't answer.

    os.path.ismount alone is not enough: when the Wi-Fi drops, the CIFS
    share stays mounted and a read hangs. So it takes the folder's first
    entry too (an empty folder that reads fine is answering). The mount
    check comes first because an unmounted /mnt/nas is a plain empty local
    folder that would read fine (the share is a native mount unit, never an
    automount, so the read is not what mounts it)."""
    if not os.path.ismount(root):
        raise OSError(f"{root} is not mounted")
    with os.scandir(root) as entries:
        next(entries, None)


class NasWatch:
    """Does the NAS folder answer? True / False, or None before the first
    read has answered.

    poll() never blocks: called from loops the program already runs, it
    starts a timed read in a daemon thread at most every `interval`
    seconds. A read that answers within `timeout` sets the answer; one that
    raises, or hasn't answered by then (a hung CIFS read), makes it False.
    Never more than one read in flight: while one hangs the answer stays
    False and no new read starts; once it finally returns or fails, the
    next poll starts a fresh one (a late answer only frees the slot - the
    fresh read decides). `on_change(value)` runs when the answer changes,
    from the read's thread or its timeout timer. `read` and `clock` are
    injectable for the tests; `start_thread` / `start_timer` too, so a test
    can run them by hand."""

    def __init__(
        self,
        root: str,
        *,
        read=_read_nas_folder,
        clock=time.monotonic,
        interval: float = NAS_CHECK_INTERVAL,
        timeout: float = NAS_CHECK_TIMEOUT,
        on_change=None,
        start_thread=None,
        start_timer=None,
    ) -> None:
        self.root = root
        self._read = read
        self._clock = clock
        self._interval = interval
        self._timeout = timeout
        self._on_change = on_change
        self._start_thread = start_thread or self._daemon_thread
        self._start_timer = start_timer or self._daemon_timer
        self._lock = threading.Lock()
        self._ok: Optional[bool] = None
        self._read_id = 0  # the read in flight, or the last one
        self._in_flight = False
        self._last_start: Optional[float] = None

    @property
    def ok(self) -> Optional[bool]:
        with self._lock:
            return self._ok

    @staticmethod
    def _daemon_thread(target) -> None:
        threading.Thread(target=target, daemon=True, name="nas-watch").start()

    @staticmethod
    def _daemon_timer(seconds: float, target) -> None:
        timer = threading.Timer(seconds, target)
        timer.daemon = True
        timer.start()

    def poll(self) -> Optional[bool]:
        """Start a read if one is due and none is in flight; the answer."""
        with self._lock:
            now = self._clock()
            if self._in_flight:
                # The timer normally gets here first; this is the backstop.
                if now - self._last_start >= self._timeout:
                    self._set_locked(False)
                return self._ok
            if self._last_start is not None and now - self._last_start < self._interval:
                return self._ok
            self._read_id += 1
            read_id = self._read_id
            self._in_flight = True
            self._last_start = now
        try:
            self._start_thread(self._run)
        except Exception as exc:  # no thread: the next due poll tries again
            _log("nas_watch_start_failed", error=str(exc))
            with self._lock:
                self._in_flight = False
            return self.ok
        try:
            self._start_timer(self._timeout, lambda: self._expire(read_id))
        except Exception as exc:  # poll() still times the read out
            _log("nas_watch_timer_failed", error=str(exc))
        return self.ok

    def _run(self) -> None:
        try:
            self._read(self.root)
            answered = True
        except Exception:
            answered = False
        with self._lock:
            # Only ever the read in flight: no other starts until this frees it.
            self._in_flight = False
            if self._clock() - self._last_start < self._timeout:
                self._set_locked(answered)

    def _expire(self, read_id: int) -> None:
        with self._lock:
            if self._in_flight and read_id == self._read_id:
                self._set_locked(False)

    def _set_locked(self, value: bool) -> None:
        if value == self._ok:
            return
        self._ok = value
        _log("nas_watch", root=self.root, answering=value)
        if self._on_change is not None:
            try:
                self._on_change(value)
            except Exception as exc:
                _log("nas_watch_notify_failed", error=str(exc))


class BrowserController:
    """
    Drives a single Chromium kiosk session under cage and updates a local JSON
    state file that the browser polls to render images/videos/playlists.
    """

    def __init__(self, rotation_degrees: int = BROWSER_ROTATION_DEGREES) -> None:
        self.rotation_degrees = rotation_degrees
        self.process: Optional[subprocess.Popen[Any]] = None
        self.slideshow_active = False
        self.slideshow_images: List[str] = []
        self.last_command: str = ""
        # Browser mode toggles between the kiosk renderer and a windowed
        # Chromium with chrome visible (address bar + tabs) for ad-hoc
        # web browsing via VNC. Switching modes restarts the browser
        # process under cage with a different arg set.
        self._browser_mode: str = "kiosk"
        self._webview_url: Optional[str] = None
        self._settings_path = CLIENT_SETTINGS_FILE
        self._last_volume: float = 75.0
        self._last_mute: bool = False
        self._load_persisted_audio_state()
        self._control_token = 0
        self._sprite_seq = 0
        self._state_lock = threading.Lock()
        self._state: Dict[str, Any] = {
            "mode": "idle",
            "playlist_name": "",
            "items": [],
            "repeat": True,
            "loop": True,
            "interval": 5.0,
            "shuffle": False,
            "transition": BROWSER_TRANSITION,
            "transition_duration_ms": BROWSER_TRANSITION_DURATION_MS,
            "video_fill_mode": BROWSER_VIDEO_FILL_MODE,
            "control": None,
            "volume": self._last_volume,
            "muted": self._last_mute,
            "idle_item": None,
            "banner": None,
            # Does the NAS folder answer (NasWatch)? None until known. The
            # page only remembers it, for a failed file's message: it is
            # not in the page's render signature and repaints nothing.
            "nas_ok": None,
        }
        self._write_html()
        self._write_state()

    @property
    def is_running(self) -> bool:
        return self.process is not None and self.process.poll() is None

    def shutdown(self) -> None:
        if self.process and self.process.poll() is None:
            self.process.terminate()
            try:
                self.process.wait(timeout=3)
            except subprocess.TimeoutExpired:
                self.process.kill()
        self.process = None

    def _load_persisted_audio_state(self) -> None:
        settings = _load_client_settings(self._settings_path)
        volume = settings.get("volume")
        muted = settings.get("muted")
        try:
            if volume is not None:
                self._last_volume = self._clamp_volume(float(volume))
        except (TypeError, ValueError):
            self._last_volume = 75.0
        self._last_mute = _coerce_bool(muted, default=self._last_volume <= 0)
        _log(
            "settings_loaded",
            path=self._settings_path,
            volume=f"{self._last_volume:.1f}",
            muted=self._last_mute,
        )

    def _persist_audio_state(self) -> None:
        _save_client_settings(
            self._settings_path,
            {"volume": self._last_volume, "muted": self._last_mute},
        )

    @staticmethod
    def _clamp_volume(level: float) -> float:
        return max(0.0, min(100.0, float(level)))

    def _write_html(self) -> None:
        # Butterchurn (audio visualizer) ships as two minified UMD
        # bundles in vendor/butterchurn/. Copy them next to the HTML
        # in /tmp/ and reference via file:// - inlining tripped over
        # f-string brace escapes in the renderer template. Same-
        # origin file:// loads keep us out of CORS entirely. Missing
        # files just disable the visualizer at runtime.
        vendor_dir = Path(__file__).resolve().parent / "vendor" / "butterchurn"
        bc_lib = vendor_dir / "butterchurn.min.js"
        bc_presets = vendor_dir / "butterchurnPresets.min.js"
        bc_lib_uri = ""
        bc_presets_uri = ""
        try:
            if bc_lib.exists():
                dest = BROWSER_HTML_FILE.parent / "piframe_butterchurn.min.js"
                shutil.copyfile(bc_lib, dest)
                bc_lib_uri = dest.as_uri()
            if bc_presets.exists():
                dest = BROWSER_HTML_FILE.parent / "piframe_butterchurnPresets.min.js"
                shutil.copyfile(bc_presets, dest)
                bc_presets_uri = dest.as_uri()
        except OSError as exc:
            _log("butterchurn_vendor_copy_failed", error=str(exc))
        html = render_browser_html(
            rotation_degrees=self.rotation_degrees,
            show_hud=BROWSER_SHOW_HUD,
            transition_duration_ms=BROWSER_TRANSITION_DURATION_MS,
            state_file_uri=BROWSER_STATE_FILE.as_uri(),
            sprite_file_uri=BROWSER_SPRITE_FILE.as_uri(),
            nas_root=NAS_ROOT,
            poll_ms=BROWSER_STATE_POLL_MS,
            event_endpoint=f"http://{BROWSER_EVENT_HOST}:{BROWSER_EVENT_PORT}/browser-event",
            butterchurn_lib_uri=bc_lib_uri,
            butterchurn_presets_uri=bc_presets_uri,
            visualizer_presets=AUDIO_VISUALIZER_PRESETS,
        )
        BROWSER_HTML_FILE.write_text(html, encoding="utf-8")

    def _start_browser(self) -> bool:
        _log(
            "browser_starting",
            cage=CAGE_BIN,
            chromium=CHROMIUM_BIN,
            html=BROWSER_HTML_FILE,
            state=BROWSER_STATE_FILE,
            mode=self._browser_mode,
            webview_url=self._webview_url or "",
        )
        runtime_dir = os.environ.get("XDG_RUNTIME_DIR", f"/run/user/{os.getuid()}")
        _log("browser_runtime", xdg_runtime_dir=runtime_dir)
        _clear_stale_wayland_sockets(runtime_dir)
        BROWSER_PROFILE_DIR.mkdir(parents=True, exist_ok=True)
        BROWSER_CACHE_DIR.mkdir(parents=True, exist_ok=True)
        _suppress_chromium_crash_dialog(BROWSER_PROFILE_DIR)
        _rotate_log(
            BROWSER_LOG_FILE,
            max_bytes=BROWSER_LOG_MAX_BYTES,
            backups=BROWSER_LOG_BACKUPS,
        )
        # Args common to both kiosk and webview modes. Mode-specific
        # bits (--kiosk, target URL) are added below.
        chromium_args = [
            CHROMIUM_BIN,
            "--ozone-platform=wayland",
            "--enable-features=UseOzonePlatform",
            "--no-first-run",
            "--no-default-browser-check",
            f"--user-data-dir={BROWSER_PROFILE_DIR}",
            f"--disk-cache-dir={BROWSER_CACHE_DIR}",
            "--disk-cache-size=268435456",
            "--disable-session-crashed-bubble",
            "--hide-crash-restore-bubble",
            "--disable-infobars",
            "--noerrdialogs",
            "--disable-background-networking",
            "--disable-backgrounding-occluded-windows",
            "--disable-breakpad",
            "--disable-component-update",
            "--disable-default-apps",
            "--disable-domain-reliability",
            "--disable-features=AutofillServerCommunication,CertificateTransparencyComponentUpdater,MediaRouter,OptimizationHints",
            "--disable-pings",
            "--disable-renderer-backgrounding",
            "--disable-sync",
            "--metrics-recording-only",
            "--password-store=basic",
            "--allow-file-access-from-files",
            "--autoplay-policy=no-user-gesture-required",
            # WebGL flags: the second probe (after the first round of
            # diagnostics) confirmed Chromium can produce a hardware
            # WebGL context once we drop --use-gl=egl and let
            # Chromium's default ANGLE path negotiate. Keep
            # ignore-gpu-blocklist + gpu-rasterization since the Pi's
            # V3D driver shows up in the blocklist by default.
            "--ignore-gpu-blocklist",
            "--enable-gpu-rasterization",
        ]
        if self._browser_mode == "webview":
            # Windowed Chromium with chrome (address bar + tabs) so an
            # operator on VNC can navigate freely. --start-maximized
            # ensures it fills the cage output without --kiosk hiding
            # the chrome we want visible. Vsync stays at Chromium's
            # default in webview mode - the kiosk's vsync overrides
            # are tuned for Butterchurn and stutter HTML5 video.
            chromium_args.append("--start-maximized")
            # Load h264ify so YouTube / Vimeo / etc. stop advertising
            # AV1. Conditional on the vendor dir being present so a
            # half-checked-out tree doesn't crash Chromium.
            if (H264IFY_EXTENSION_DIR / "manifest.json").exists():
                chromium_args.append(f"--load-extension={H264IFY_EXTENSION_DIR}")
            chromium_args.append(self._webview_url or "about:blank")
        else:
            # Kiosk mode. Vsync stays ON by default so rAF is locked to
            # the panel's 60Hz - the mural sprite overlay needs even
            # frame pacing, and with vsync disabled rAF free-runs and
            # presents unevenly. The historical unbounded-fps flags
            # (kept behind PIFRAME_UNBOUNDED_FPS=1) let Butterchurn
            # render past the ~40fps it manages under vsync, but that
            # cap is Butterchurn's own frame cost missing vsync
            # deadlines - cheap content like the sprite hits a clean 60
            # with vsync on.
            if UNBOUNDED_FPS:
                chromium_args.append("--disable-frame-rate-limit")
                chromium_args.append("--disable-gpu-vsync")
            chromium_args.append("--kiosk")
            chromium_args.append(BROWSER_HTML_FILE.as_uri())
        wlrctl_path = shutil.which(WLRCTL_BIN)
        wlr_randr_path = shutil.which(WLR_RANDR_BIN)
        rotate_cmd = ""
        rotate_watch_cmd = ""
        # OUTPUT_TRANSFORM=="normal" + no OUTPUT_MODE means there's
        # nothing to enforce; skip the whole wlr-randr machinery.
        needs_transform = bool(OUTPUT_TRANSFORM) and OUTPUT_TRANSFORM != "normal"
        output_mode = _resolve_output_mode(OUTPUT_MODE)
        if output_mode != OUTPUT_MODE:
            _log("output_mode_resolved", configured=OUTPUT_MODE, mode=output_mode or "native")
        needs_mode = bool(output_mode)
        if wlr_randr_path and (needs_transform or needs_mode):
            # Apply the compositor-side rotation + (optional) framebuffer
            # mode override to every output cage exposes. wlr-randr's
            # plain output starts each output with its name at column 0,
            # indented detail lines follow. Mode + transform are applied
            # in the same wlr-randr call so they take effect atomically
            # - splitting them caused a brief landscape flash between
            # the two invocations on suspend/resume.
            apply_args = ""
            if needs_transform:
                apply_args += f" --transform {shlex.quote(OUTPUT_TRANSFORM)}"
            if needs_mode:
                apply_args += f" --mode {shlex.quote(output_mode)}"
            rotate_cmd = (
                f"{shlex.quote(wlr_randr_path)} 2>/dev/null | "
                "awk '/^[^ \\t]/ { print $1 }' | "
                f"while read o; do {shlex.quote(wlr_randr_path)} "
                f"--output \"$o\"{apply_args} "
                ">/dev/null 2>&1 || true; done"
            )
        # Keep rotation AND resolution right for the kiosk's lifetime
        # (display_watch.py): a TV suspend drops the HDMI link and cage
        # forgets the transform; a TV whose EDID was unreadable when the
        # link came up leaves cage on a 1024x768 fallback the 16:9 TV
        # stretches. The watcher re-applies the transform, keeps asking the
        # kernel for the EDID and switches to the TV's mode once it answers.
        if wlr_randr_path:
            rotate_watch_cmd = shlex.join([
                sys.executable, str(DISPLAY_WATCH_SCRIPT),
                "--wlr-randr", wlr_randr_path,
                "--transform", OUTPUT_TRANSFORM if needs_transform else "",
                "--mode", OUTPUT_MODE or "native",
                *([] if DISPLAY_RECOVERY else ["--no-recover"]),
            ])
        if wlrctl_path:
            park_cursor_cmd = shlex.join([wlrctl_path, "pointer", "move", "-100000", "100000"])
            launcher_lines = ["set -eu"]
            if rotate_cmd:
                launcher_lines.append(rotate_cmd)
            if rotate_watch_cmd:
                launcher_lines.append(f"({rotate_watch_cmd}) &")
            launcher_lines.extend(
                [
                    f"{shlex.join(chromium_args)} &",
                    "pid=$!",
                    "(",
                    "  sleep 1",
                    f"  {park_cursor_cmd} >/dev/null 2>&1 || true",
                    "  sleep 2",
                    f"  {park_cursor_cmd} >/dev/null 2>&1 || true",
                    ") &",
                    "wait \"$pid\"",
                ]
            )
            launcher_script = "\n".join(launcher_lines)
            args = [CAGE_BIN, *CAGE_ARGS, "--", "/bin/bash", "-lc", launcher_script]
        elif rotate_cmd:
            lines = ["set -eu", rotate_cmd]
            if rotate_watch_cmd:
                lines.append(f"({rotate_watch_cmd}) &")
            lines.append(f"exec {shlex.join(chromium_args)}")
            launcher_script = "\n".join(lines)
            args = [CAGE_BIN, *CAGE_ARGS, "--", "/bin/bash", "-lc", launcher_script]
        else:
            args = [CAGE_BIN, *CAGE_ARGS, "--", *chromium_args]
        try:
            child_env = os.environ.copy()
            child_env["XDG_RUNTIME_DIR"] = runtime_dir
            child_env["WLR_NO_HARDWARE_CURSORS"] = "1"
            child_env["XCURSOR_THEME"] = "Adwaita"
            child_env["XCURSOR_SIZE"] = "1"
            browser_log = BROWSER_LOG_FILE.open("ab")
            self.process = subprocess.Popen(
                args,
                env=child_env,
                stdout=browser_log,
                stderr=browser_log,
            )
        except Exception as exc:
            _log("browser_start_failed", error=exc)
            self.process = None
            return False
        time.sleep(0.5)
        if self.process.poll() is not None:
            _log("browser_exited_early", code=self.process.returncode)
        return self.is_running

    def _ensure_running(self) -> bool:
        if self.is_running:
            return True
        return self._start_browser()

    def set_browser_mode(self, mode: str, webview_url: Optional[str] = None) -> bool:
        """Switch between kiosk and webview modes.

        Tearing down + relaunching cage+Chromium is the only way to
        toggle --kiosk; Chromium does not expose a runtime flag for
        this. The blank screen between teardown and respawn is brief
        (~2-3s) and only happens on operator-triggered mode changes.
        """
        if mode not in ("kiosk", "webview"):
            _log("browser_mode_invalid", mode=mode)
            return False
        normalized_url = webview_url.strip() if webview_url else None
        if (
            mode == self._browser_mode
            and normalized_url == self._webview_url
            and self.is_running
        ):
            return True
        _log(
            "browser_mode_change",
            from_mode=self._browser_mode,
            to_mode=mode,
            webview_url=normalized_url or "",
        )
        self._browser_mode = mode
        self._webview_url = normalized_url
        t0 = time.time()
        self.shutdown()
        t1 = time.time()
        ok = self._start_browser()
        t2 = time.time()
        _log(
            "browser_mode_timing",
            shutdown_s=f"{t1 - t0:.2f}",
            start_s=f"{t2 - t1:.2f}",
            total_s=f"{t2 - t0:.2f}",
            ok=ok,
        )
        return ok

    @property
    def browser_mode(self) -> str:
        return self._browser_mode

    @property
    def webview_url(self) -> Optional[str]:
        return self._webview_url

    @staticmethod
    def _pick_existing_idle_media(idle_url: str) -> str:
        idle_url = (idle_url or "").strip()
        if not idle_url:
            return ""
        candidate = idle_url.replace("\\", "/")
        candidates = [candidate]
        # The .jpg fallback only makes sense for image/video idle media;
        # an idle.html has no still-image twin to recover to.
        suffix = Path(candidate).suffix.lower()
        if suffix not in {".html", ".htm"}:
            try:
                candidates.append(str(Path(candidate).with_suffix(".jpg")))
            except Exception:
                pass
        for path in candidates:
            try:
                if path and Path(path).exists():
                    return path
            except Exception:
                continue
        return ""

    @staticmethod
    def _item_kind(path_str: str) -> str:
        # Audio files are tagged as "video" for the browser-side
        # renderer because Chromium's <video> element plays mp3/m4a/
        # flac/etc just fine - the audio routes through ALSA to HDMI
        # the same way embedded video audio does, and the existing
        # video-branch logic (onended -> advancePlaylist, repeat,
        # next/previous) works unchanged. The browser doesn't need to
        # know the file is audio-only; v1 ships with the default
        # black-frame visual and Phase 11 layers on a "now playing"
        # overlay. The orchestrator-side kind is still tracked
        # separately for status reporting.
        ext = Path(path_str.split("?", 1)[0].split("#", 1)[0]).suffix.lower()
        if ext in VIDEO_EXTENSIONS or ext in AUDIO_EXTENSIONS:
            return "video"
        if ext in {".html", ".htm"}:
            return "html"
        return "image"

    @staticmethod
    def _is_audio_only(path_str: str) -> bool:
        """True when the path is an audio-only file. Used by status
        reporting to distinguish 'audio_playing' from 'playing' (video)
        - the browser renderer treats them the same."""
        ext = Path(path_str.split("?", 1)[0].split("#", 1)[0]).suffix.lower()
        return ext in AUDIO_EXTENSIONS

    @staticmethod
    def _is_web_url(path_str: str) -> bool:
        lowered = (path_str or "").strip().lower()
        return lowered.startswith("http://") or lowered.startswith("https://")

    @staticmethod
    def _make_banner(message: str, *, level: str = "warning") -> Dict[str, str]:
        return {"message": message, "level": level}

    def _classify_item_issue(self, path_str: str) -> Optional[Dict[str, str]]:
        if not path_str:
            return self._make_banner("Content unavailable")
        if self._is_web_url(path_str):
            return None
        normalized = _normalize_media_url(path_str) or path_str
        try:
            path = Path(normalized)
        except Exception:
            return self._make_banner("Content unavailable")

        try:
            if str(path).startswith(f"{NAS_ROOT}/") or str(path) == NAS_ROOT:
                if not os.path.ismount(NAS_ROOT):
                    return self._make_banner("NAS unavailable")
        except Exception:
            pass

        try:
            if not path.exists():
                return self._make_banner("Media file missing")
        except Exception:
            return self._make_banner("Content unavailable")
        return None

    def _make_item(self, path_str: str) -> Dict[str, Any]:
        ext = Path(path_str.split("?", 1)[0].split("#", 1)[0]).suffix.lower()
        return {
            "src": _media_file_src(path_str),
            "label": Path(path_str).name,
            "kind": self._item_kind(path_str),
            # is_audio is the renderer's hook for the audio visualization
            # overlay. The kind stays "video" so playback / next-prev /
            # repeat logic works unchanged through the existing
            # <video> path; this flag just tells the browser to paint
            # the audio overlay on top of the (otherwise blank) video.
            "is_audio": ext in AUDIO_EXTENSIONS,
        }

    def _make_slide_item(self, path_str: str, moving: Optional[Dict[str, Dict[str, Any]]]) -> Dict[str, Any]:
        """_make_item, plus a picture's moving version when the slideshow
        carries one for it (`moving`: normalized picture path -> {"clip":
        normalized path of the prepared file, "segments", "gap", "random",
        "shuffle", "sound"}). The item stays a picture: its kind and its src
        (the still, the page's fallback) are unchanged; `moving.clip` is the
        prepared file's URI."""
        item = self._make_item(path_str)
        spec = (moving or {}).get(path_str)
        if spec and item["kind"] == "image":
            try:
                clip_src = _media_file_src(spec["clip"])
            except ValueError:
                return item
            item["moving"] = {
                "clip": clip_src,
                "segments": [list(pair) for pair in spec["segments"]],
                "gap": spec["gap"],
                "random": spec["random"],
                "shuffle": spec["shuffle"],
                "sound": spec["sound"],
            }
        return item

    def _write_state(self) -> None:
        tmp_path = BROWSER_STATE_FILE.with_suffix(".tmp")
        with tmp_path.open("w", encoding="utf-8") as handle:
            json.dump(self._state, handle)
        tmp_path.replace(BROWSER_STATE_FILE)

    def set_banner(self, message: Optional[str], *, level: str = "warning") -> None:
        with self._state_lock:
            self._state["banner"] = self._make_banner(message, level=level) if message else None
            self._write_state()

    def set_nas_ok(self, value: Optional[bool]) -> None:
        """Tell the page whether the NAS folder answers (NasWatch's
        on_change). Touches this one key, like set_banner; _set_items_state
        leaves it in place, so content changes keep the latest answer."""
        with self._state_lock:
            if self._state.get("nas_ok") == value:
                return
            self._state["nas_ok"] = value
            self._write_state()

    def _set_control(self, action: str) -> None:
        # Under the lock like every other writer: the NAS watch writes the
        # state from its own thread, and two writers share one .tmp file.
        with self._state_lock:
            self._control_token += 1
            self._state["control"] = {"action": action, "token": self._control_token}
            self._write_state()

    def _set_items_state(
        self,
        *,
        mode: str,
        playlist_name: str,
        items: List[str],
        interval: float,
        repeat: bool,
        loop: bool,
        shuffle: bool,
        idle_media: str,
        sync: Optional[Dict[str, Any]] = None,
        video_mode: Optional[str] = None,
        moving: Optional[Dict[str, Dict[str, Any]]] = None,
    ) -> bool:
        if not self._ensure_running():
            _log(
                "renderer_apply_failed",
                mode=mode,
                playlist=playlist_name,
            )
            return False
        idle_item = self._make_item(idle_media) if idle_media else None
        # Classifying every item here would run Path.exists() per item -
        # each a network round trip against the NAS mount, done serially,
        # so N stats scale with playlist length (a 343-image dispatch
        # spent seconds here before anything changed on screen). Instead:
        # check the mount ONCE if any item resolves under NAS_ROOT, and
        # classify only the FIRST item (one stat) so the existing "Media
        # file missing" banner still fires for the common single-item /
        # first-item case. Every other item is left to the renderer's
        # per-slot onerror path, which already raises that banner when
        # that slot comes up.
        banner = None
        try:
            normalized_items = [_normalize_media_url(item) or item for item in items]
            if any(n.startswith(f"{NAS_ROOT}/") or n == NAS_ROOT for n in normalized_items):
                if not os.path.ismount(NAS_ROOT):
                    banner = self._make_banner("NAS unavailable")
        except Exception:
            pass
        if banner is None and items:
            banner = self._classify_item_issue(items[0])
        with self._state_lock:
            self._state.update(
                {
                    "mode": mode,
                    "playlist_name": playlist_name,
                    "items": [self._make_slide_item(item, moving) for item in items],
                    "repeat": repeat,
                    "loop": loop,
                    "interval": max(float(interval), BROWSER_MIN_ITEM_DURATION),
                    "shuffle": shuffle,
                    # Additive clock-sync descriptor. None for every
                    # non-synced mode (idle / single / video-playlist /
                    # ad-hoc slideshow); the browser ignores a null sync
                    # and free-runs. Old kiosk templates ignore the field.
                    "sync": sync,
                    # A slideshow's videos: "loop" (muted, looping, a
                    # picture's turn), "once" (played to their end) or
                    # None (as before). Old kiosk templates ignore it.
                    "video_mode": video_mode,
                    "transition": BROWSER_TRANSITION,
                    "transition_duration_ms": BROWSER_TRANSITION_DURATION_MS,
                    "video_fill_mode": BROWSER_VIDEO_FILL_MODE,
                    "control": None,
                    "volume": self._last_volume,
                    "muted": self._last_mute,
                    "idle_item": idle_item,
                    "banner": banner,
                }
            )
            self._write_state()
        _log(
            "browser_state_updated",
            mode=mode,
            playlist=playlist_name,
            items=len(items),
            repeat=repeat,
            loop=loop,
            interval=f"{float(interval):.3f}",
            video_fill_mode=BROWSER_VIDEO_FILL_MODE,
        )
        first_item = Path(items[0]).name if items else None
        _log(
            "renderer_transition",
            mode=mode,
            playlist=playlist_name,
            first_item=first_item,
            item_count=len(items),
            repeat=repeat,
            loop=loop,
            shuffle=shuffle,
            video_fill_mode=BROWSER_VIDEO_FILL_MODE,
        )
        return True

    def ensure_idle(self, idle_url: str) -> bool:
        if self.is_running and "(idle)" in self.last_command:
            return True
        return self.show_idle(idle_url)

    def show_idle(self, idle_url: str) -> bool:
        resolved = self._pick_existing_idle_media(idle_url)
        items = [resolved] if resolved else []
        if not self._set_items_state(
            mode="idle",
            playlist_name="Idle",
            items=items,
            interval=5.0,
            repeat=True,
            loop=True,
            shuffle=False,
            idle_media=resolved,
        ):
            return False
        self.slideshow_active = False
        self.slideshow_images = []
        self.last_command = f"browser idle {resolved or '(blank)'}"
        return True

    def play_single_video(
        self,
        url: str,
        *,
        loop: bool = True,
        sync: Optional[Dict[str, Any]] = None,
    ) -> bool:
        # sync is the additive clock descriptor. None for an ordinary
        # single video; a {"mode": "clock_video", ...} dict for a mural
        # (clock-slaved) video, threaded through to the browser state the
        # same way play_slideshow threads its slideshow sync. mode stays
        # "single" either way.
        if not self._set_items_state(
            mode="single",
            playlist_name="Single Video",
            items=[url],
            interval=5.0,
            repeat=loop,
            loop=loop,
            shuffle=False,
            idle_media=self._pick_existing_idle_media(_default_idle_media()),
            sync=sync,
        ):
            return False
        self.slideshow_active = False
        self.slideshow_images = []
        self.last_command = f"browser single-video {Path(url).name} loop={loop}"
        return True

    def play_slideshow(
        self,
        items: List[str],
        interval: float,
        *,
        shuffle: bool = False,
        sync: Optional[Dict[str, Any]] = None,
        playlist_name: str = "",
        video_mode: Optional[str] = None,
        moving: Optional[Dict[str, Dict[str, Any]]] = None,
    ) -> bool:
        if not items:
            return False
        play_items = list(items)
        # In clock-sync mode the row order is authoritative (the server
        # already shuffled it and sends shuffle=False), so never reorder
        # it here. The shuffle guard already covers that, but keep the
        # invariant explicit.
        if shuffle and not sync:
            random.shuffle(play_items)
        if not self._set_items_state(
            mode="playlist",
            # The manager's playlist name: the page swaps a longer synced
            # row in place only under the same name (isSameSyncPlaylist).
            playlist_name=playlist_name or "Mixed Playlist",
            items=play_items,
            interval=interval,
            repeat=True,
            loop=False,
            shuffle=shuffle,
            idle_media=self._pick_existing_idle_media(_default_idle_media()),
            sync=sync,
            video_mode=video_mode,
            moving=moving,
        ):
            return False
        self.slideshow_active = True
        self.slideshow_images = list(play_items)
        self.last_command = (
            f"browser mixed-playlist count={len(play_items)} interval={float(interval):.3f} shuffle={shuffle}"
        )
        return True

    def play_video_playlist(
        self,
        items: List[str],
        *,
        repeat: bool = True,
    ) -> bool:
        if not items:
            return False
        if not self._set_items_state(
            mode="playlist",
            playlist_name="Video Playlist",
            items=items,
            interval=5.0,
            repeat=repeat,
            loop=False,
            shuffle=False,
            idle_media=self._pick_existing_idle_media(_default_idle_media()),
        ):
            return False
        self.slideshow_active = True
        self.slideshow_images = list(items)
        self.last_command = f"browser video-playlist count={len(items)} repeat={repeat}"
        return True

    def playlist_next(self) -> None:
        if self.is_running:
            self._set_control("next")

    def playlist_previous(self) -> None:
        if self.is_running:
            self._set_control("previous")

    def toggle_pause(self) -> None:
        if self.is_running:
            self._set_control("pause")

    def set_volume(self, level: float) -> None:
        self._last_volume = self._clamp_volume(level)
        self._last_mute = self._last_volume <= 0
        with self._state_lock:
            self._state["volume"] = self._last_volume
            self._state["muted"] = self._last_mute
            self._write_state()
        self._persist_audio_state()

    def set_video_mute_override(self, mute: bool) -> None:
        """Surface the override-mute flag for the renderer's <video>
        element AND mute Chromium's PipeWire/PulseAudio stream
        directly so the companion mpv is audible underneath.

        Why both: setting <video>.muted in JS only stops Chromium
        from sending samples FROM that element, but Chromium's
        per-process audio node stays connected to the PA sink and
        whatever it's playing (including the muted-but-still-decoded
        audio track) competes with mpv's stream. Muting at the
        sink-input level cuts Chromium out of the mix cleanly so the
        companion is audible.

        state.muted is the user mute toggle and shouldn't be touched
        here. video_mute_override is its own flag, ORed onto state.
        muted in startFromState + applyLiveAudioState."""
        if not self._ensure_running():
            return
        with self._state_lock:
            self._state["video_mute_override"] = bool(mute)
            self._write_state()
        try:
            _set_chromium_sink_input_mute(bool(mute))
        except Exception as exc:
            _log("companion_chromium_mute_failed", error=str(exc))

    def set_visualizer(self, choice: str) -> None:
        """Per-playlist visualizer pick: 'none' / 'random' / preset name.

        Stamps the choice onto the browser state file so the renderer's
        audioVis module reads it on the next play. Default ('random')
        preserves the existing cycle-every-5s behavior. 'none' skips
        the overlay entirely. Anything else is treated as a literal
        preset name to lock onto.
        """
        if not self._ensure_running():
            return
        normalized = (choice or "random").strip() or "random"
        with self._state_lock:
            self._state["visualizer"] = normalized
            self._write_state()

    def set_sprite(self, value: Optional[Dict[str, Any]]) -> None:
        """Publish (or clear) the mural sprite-overlay descriptor.

        One value carries the whole overlay - the shared envelope (world /
        window / epoch / latency_ms) plus every entity - so the renderer
        always sees a consistent set and a re-send is a single atomic swap.

        The sprite is an INDEPENDENT layer drawn over whatever is already
        on stage, so this touches exactly one key and nothing else - same
        lock + atomic-write pattern as set_banner / set_visualizer. No
        _ensure_running() call: an overlay must never be the thing that
        spawns the browser (the renderer is already up whenever there is
        anything to overlay, and the key is picked up on the next poll).

        Survival across content changes is by construction:
        _set_items_state does `self._state.update({...})` with an explicit
        key list that does NOT include "sprite", so a slideshow / video /
        idle transition leaves the sprite descriptor in place - which is
        exactly what Road B wants (the creature crosses screens OVER a
        running slideshow). Only sprite_stop clears it.

        A cast of hundreds is a few hundred KB, so it goes in its own file
        (BROWSER_SPRITE_FILE), written before the state file names its new
        `sprite_seq`: the page reads the state four times a second, and this
        only when the number changes."""
        with self._state_lock:
            self._sprite_seq += 1
            if value is None:
                self._state.pop("sprite_seq", None)
            else:
                tmp_path = BROWSER_SPRITE_FILE.with_suffix(".tmp")
                with tmp_path.open("w", encoding="utf-8") as handle:
                    json.dump(value, handle)
                tmp_path.replace(BROWSER_SPRITE_FILE)
                self._state["sprite_seq"] = self._sprite_seq
            self._write_state()


class ClockSync:
    """Rolling estimate of ``server_time - this Pi's time.time()``.

    Fed by ``time_pong`` replies to our own ``time_ping`` messages (see
    ``PiFrameClient._handle_time_pong`` / ``_clock_ping_loop``). The
    companion discipline loop and the status heartbeat both read
    ``offset()`` / ``server_now()``; before the first sample both
    return offset 0, matching the shared contract ("Before the first
    sample, use offset 0")."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._samples = deque(maxlen=audio_sync.CLOCK_WINDOW)

    def add_sample(self, t0: float, server_time: float, t3: float) -> None:
        sample = audio_sync.clock_sample(t0, server_time, t3)
        with self._lock:
            self._samples.append(sample)

    def estimate(self) -> Optional[tuple[float, float]]:
        """``(offset, rtt)`` in seconds, or None before the first sample."""
        with self._lock:
            samples = list(self._samples)
        return audio_sync.clock_offset(samples)

    def offset(self) -> float:
        est = self.estimate()
        return est[0] if est else 0.0

    def server_now(self) -> float:
        return time.time() + self.offset()


class _CompanionIPCReader:
    """Persistent Unix-socket connection to the companion mpv's JSON
    IPC, owned exclusively by ``MpvCompanion``'s discipline thread.

    Separate from ``MpvCompanion._send_command`` (which opens a fresh
    one-shot socket per fire-and-forget write from the WS thread): the
    discipline loop needs REPLIES (``get_property``) correlated to the
    request that asked for them, so this keeps one connection open and
    matches ``request_id``s, skipping any event lines mpv pushes
    unprompted. Reconnects lazily on the next call after any error."""

    def __init__(self, socket_path: Path) -> None:
        self._socket_path = socket_path
        self._sock: Optional[socket.socket] = None
        self._buf = b""
        self._next_id = 1

    def close(self) -> None:
        if self._sock is not None:
            try:
                self._sock.close()
            except Exception:
                pass
            self._sock = None
        self._buf = b""

    def _ensure_connected(self) -> bool:
        if self._sock is not None:
            return True
        try:
            sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            sock.settimeout(1.0)
            sock.connect(str(self._socket_path))
        except Exception:
            return False
        self._sock = sock
        self._buf = b""
        return True

    def command(self, cmd: List[Any]) -> bool:
        """Fire-and-forget write on the persistent connection (no reply
        wait) - the discipline loop's own set_property / seek /
        playlist-play-index writes."""
        if not self._ensure_connected():
            return False
        try:
            self._sock.sendall(json.dumps({"command": cmd}).encode("utf-8") + b"\n")
            return True
        except Exception:
            self.close()
            return False

    def get_property(self, name: str, timeout: float = 1.0) -> Any:
        """Query one mpv property; None on timeout, IPC failure, OR a
        genuinely null property value (``playback-time`` while mpv is
        between files) - callers must never treat None as zero."""
        return self._request(["get_property", name], timeout)

    def _request(self, command: List[Any], timeout: float) -> Any:
        if not self._ensure_connected():
            return None
        req_id = self._next_id
        self._next_id += 1
        try:
            self._sock.sendall(
                json.dumps({"command": command, "request_id": req_id}).encode("utf-8") + b"\n"
            )
        except Exception:
            self.close()
            return None
        deadline = time.monotonic() + timeout
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return None
            try:
                self._sock.settimeout(remaining)
                chunk = self._sock.recv(4096)
            except socket.timeout:
                return None
            except Exception:
                self.close()
                return None
            if not chunk:
                self.close()
                return None
            self._buf += chunk
            while b"\n" in self._buf:
                line, self._buf = self._buf.split(b"\n", 1)
                if not line.strip():
                    continue
                try:
                    obj = json.loads(line)
                except ValueError:
                    continue
                if obj.get("request_id") != req_id:
                    continue  # event line, or a stale reply - keep reading
                if obj.get("error") == "success":
                    return obj.get("data")
                return None


class MpvCompanion:
    """Sidecar mpv process for companion audio playback.

    Why a separate process: Chromium on Pi keeps the audio device
    locked while a <video> is playing, even with muted+volume=0. An
    in-page <audio> element can't claim HDMI in that state, so the
    companion never produces sound when override-mute is on. Spinning
    up a separate mpv process opens its own audio stream through
    PulseAudio/PipeWire (or ALSA dmix), which the audio server mixes
    with the Chromium output.

    Lifecycle: spawned on first load(), kept warm afterward, IPC over
    a Unix socket. Shutdown() during PiFrameClient teardown.

    Mirrors vwm/audio_companion.py from the woozlescape repo - same
    one-mpv-per-pipe pattern, just on Linux instead of Windows.

    Whole-house synced audio: a companion `load()` carrying a shape-
    valid `sync` block (session id + epoch + per-track durations, see
    audio_sync.py's module docstring) is disciplined toward that
    shared timeline by a dedicated background thread instead of just
    played back free-running. `_sync` / `_loaded_items` / `_armed` /
    `_generation` / `_err_window` are that thread's state, guarded by
    `_sync_lock` since `load()` / `stop()` / `set_latency()` run on the
    WS message thread while the discipline thread reads them every
    CADENCE_S. `_generation` is bumped on every load()/stop() so an
    in-flight resync() started under a since-replaced session aborts
    instead of releasing mpv into a stale position."""

    def __init__(self, clock: ClockSync) -> None:
        self.process: Optional[subprocess.Popen] = None
        self._lock = threading.Lock()
        self._last_volume: float = 75.0
        self._last_muted: bool = False
        # Tracked for the toggle path - the WS 'pause' command is a
        # toggle (browser flips its own state on each press), so the
        # companion mirrors by flipping this flag too.
        self._paused: bool = False
        # --- synced-session state (see class docstring) -----------------
        self._clock = clock
        self._sync_lock = threading.Lock()
        self._sync: Optional[Dict[str, Any]] = None
        self._loaded_items: List[str] = []
        self._generation: int = 0
        self._armed: bool = False
        # True only while THIS class is deliberately holding mpv paused
        # (initial load, or mid-resync) - distinguishes that from an
        # operator-issued pause so the discipline loop can tell them
        # apart by reading mpv's actual `pause` property.
        self._self_paused: bool = False
        self._last_resync: float = 0.0
        self._err_window = deque(maxlen=audio_sync.ERR_WINDOW)
        self._last_set_speed: float = 1.0
        self._last_rate: float = 1.0
        self._last_action: str = "none"
        self._ipc = _CompanionIPCReader(COMPANION_MPV_SOCKET)
        self._discipline_thread: Optional[threading.Thread] = None
        self._discipline_running: bool = False

    def _is_running(self) -> bool:
        if self.process is None:
            return False
        return self.process.poll() is None

    def _ensure_running(self) -> bool:
        with self._lock:
            if self._is_running():
                return True
            # Sweep any orphan companion mpv that might still hold the
            # socket. Without this, a previously-crashed mpv keeps the
            # socket file alive and the new mpv exits with "Couldn't
            # bind socket" - mirrors the orphan-sweep pattern in
            # vwm/audio_companion.py.
            try:
                if COMPANION_MPV_SOCKET.exists():
                    COMPANION_MPV_SOCKET.unlink()
            except Exception:
                pass
            mpv_path = shutil.which(COMPANION_MPV_BIN)
            if not mpv_path:
                _log("companion_mpv_missing", binary=COMPANION_MPV_BIN)
                return False
            args = [
                mpv_path,
                "--no-config",
                "--idle=yes",
                "--no-video",
                "--no-osc",
                "--no-osd-bar",
                "--no-input-default-bindings",
                "--ytdl=no",
                "--cache=no",
                "--keep-open=yes",
                # Force the PulseAudio/PipeWire output and an
                # explicit default-sink routing. Without this,
                # PipeWire's module-stream-restore remembers the
                # first sink the stream connected to (which on a
                # cold-boot Pi is sometimes no sink at all) and
                # pins all future mpv companion runs to that
                # broken state - the stream connects, plays
                # decoded audio, but never reaches the HDMI sink.
                "--ao=pulse",
                "--audio-device=pulse",
                # Clear any role-based stream-restore memory so the
                # companion always uses the current default sink.
                "--audio-stream-silence=no",
                f"--input-ipc-server={COMPANION_MPV_SOCKET}",
                "--msg-level=all=info",
                f"--log-file={COMPANION_MPV_LOG_FILE}",
            ]
            try:
                self.process = subprocess.Popen(
                    args,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    start_new_session=True,
                )
            except Exception as exc:
                _log("companion_mpv_spawn_failed", error=str(exc))
                return False
            # Wait briefly for the socket to come up so the next
            # send_command() doesn't race the spawn.
            deadline = time.monotonic() + 5.0
            while time.monotonic() < deadline:
                if COMPANION_MPV_SOCKET.exists():
                    _log("companion_mpv_started", pid=self.process.pid)
                    return True
                if self.process.poll() is not None:
                    _log("companion_mpv_exited_during_spawn", code=self.process.returncode)
                    self.process = None
                    return False
                time.sleep(0.05)
            _log("companion_mpv_socket_timeout")
            return False

    def _send_command(self, cmd: List[Any]) -> bool:
        """One-shot JSON command send via Unix socket. Best-effort -
        callers shouldn't depend on the return value beyond logging."""
        if not self._ensure_running():
            return False
        return self._send_raw(cmd)

    def _send_raw(self, cmd: List[Any]) -> bool:
        """The send itself, to an mpv the caller knows is running. It takes
        no lock, so a caller that already holds `_lock` (shutdown) can use
        it: `_send_command` goes through `_ensure_running`, which takes
        `_lock`, and that lock is not re-entrant."""
        try:
            sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            sock.settimeout(2.0)
            sock.connect(str(COMPANION_MPV_SOCKET))
            payload = json.dumps({"command": cmd}).encode("utf-8") + b"\n"
            sock.sendall(payload)
            try:
                sock.recv(4096)  # drain reply, ignore content
            except (socket.timeout, OSError):
                pass
            sock.close()
            return True
        except Exception as exc:
            _log("companion_mpv_ipc_failed", cmd=str(cmd[:1]), error=str(exc))
            return False

    def load(
        self,
        items: List[str],
        *,
        repeat: bool = True,
        sync: Optional[Dict[str, Any]] = None,
    ) -> bool:
        """Replace the queue with `items` and start playback.

        `sync` is the shape-valid companion clock-sync descriptor built
        by `PiFrameClient._extract_audio_sync` (None for plain unsynced
        playback - today's behavior, unchanged). A synced load whose
        session + items match what's already loaded (mpv still running)
        is a re-route of the SAME queue - the server re-sends the start
        message often (visual swaps, companion re-routes) - so it must
        NOT reload the music; only `latency_ms` is refreshed."""
        items = [s for s in items if s]
        if not items:
            self.stop()
            return False
        if sync is not None:
            with self._sync_lock:
                same_session = (
                    self._sync is not None
                    and sync["session"] == self._sync["session"]
                    and items == self._loaded_items
                    and self._is_running()
                )
                if same_session:
                    self._sync["latency_ms"] = sync["latency_ms"]
            if same_session:
                _log(
                    "companion_sync_latency_updated",
                    session=sync["session"],
                    latency_ms=sync["latency_ms"],
                )
                return True
        if not self._ensure_running():
            return False
        was_synced = self._clear_sync()
        # Fresh content always starts with no operator-pause carried
        # over. Without this, a stale _paused=True from an earlier
        # pause-toggle would silence the newly-loaded queue and the
        # operator would think nothing was playing.
        self._paused = False
        if sync is None:
            self._send_command(["set_property", "loop-file", "no"])
            self._send_command(["set_property", "loop-playlist", "inf" if repeat else "no"])
            self._send_command(["set_property", "volume", float(self._last_volume)])
            self._send_command(["set_property", "mute", bool(self._last_muted)])
            if was_synced:
                # Leaving a synced queue: undo the discipline loop's
                # nudges so plain playback isn't left pitch-corrected
                # off / at a non-1.0 speed.
                self._send_command(["set_property", "speed", 1.0])
                self._send_command(["set_property", "audio-pitch-correction", "yes"])
            self._send_command(["set_property", "pause", False])
            self._send_command(["loadfile", items[0], "replace"])
            for path in items[1:]:
                self._send_command(["loadfile", path, "append"])
            _log("companion_mpv_loaded", count=len(items), repeat=repeat)
            return True
        # Synced load: audio-pitch-correction off so speed nudges resample
        # instead of time-stretch (no audible warble); gapless + prefetch
        # so the track-boundary gap the discipline loop guards around
        # stays tiny; one-item queues loop the file itself (there's no
        # "next" item for loop-playlist to rotate to). Starts paused -
        # the discipline loop's first tick arms + releases it on the
        # timeline (see _resync).
        self._send_command(["set_property", "audio-pitch-correction", "no"])
        self._send_command(["set_property", "gapless-audio", "yes"])
        self._send_command(["set_property", "prefetch-playlist", "yes"])
        if len(items) == 1:
            self._send_command(["set_property", "loop-file", "inf"])
            self._send_command(["set_property", "loop-playlist", "no"])
        else:
            self._send_command(["set_property", "loop-file", "no"])
            self._send_command(["set_property", "loop-playlist", "inf"])
        self._send_command(["set_property", "volume", float(self._last_volume)])
        self._send_command(["set_property", "mute", bool(self._last_muted)])
        self._send_command(["set_property", "pause", True])
        self._self_paused = True
        self._send_command(["loadfile", items[0], "replace"])
        for path in items[1:]:
            self._send_command(["loadfile", path, "append"])
        with self._sync_lock:
            self._sync = dict(sync)
            self._loaded_items = list(items)
        self._ensure_discipline_thread()
        _log(
            "companion_sync_loaded",
            session=sync["session"],
            items=len(items),
            repeat=repeat,
        )
        return True

    def stop(self) -> None:
        """Drop the queue + leave mpv idle. Keeps the process warm
        for the next load (avoids spawn cost). Always clears any
        synced-session state first - every companion-stop path in
        PiFrameClient routes through here (directly or via load([]))
        so this is the one place that guarantees the discipline loop
        lets go, even if mpv itself isn't currently running."""
        was_synced = self._clear_sync()
        if not self._is_running():
            return
        self._send_command(["stop"])
        if was_synced:
            self._send_command(["set_property", "speed", 1.0])
            self._send_command(["set_property", "audio-pitch-correction", "yes"])
        _log("companion_mpv_stopped")

    def is_synced(self) -> bool:
        with self._sync_lock:
            return self._sync is not None

    def set_latency(self, latency_ms: int) -> None:
        """Live per-surface audio-delay change for the loaded session -
        no reload. Clears the error window so the next discipline tick
        doesn't react to error accumulated under the OLD latency."""
        with self._sync_lock:
            if self._sync is None:
                return
            self._sync["latency_ms"] = int(latency_ms)
            self._err_window.clear()
        _log("companion_sync_latency_set", latency_ms=latency_ms)

    def sync_heartbeat(self) -> Optional[Dict[str, Any]]:
        """The `audio_sync` status heartbeat field: None when no synced
        session is loaded, else the live discipline snapshot."""
        with self._sync_lock:
            if self._sync is None:
                return None
            session = self._sync["session"]
            latency_ms = self._sync["latency_ms"]
            err = audio_sync.median(self._err_window)
        est = self._clock.estimate()
        return {
            "session": session,
            "err_ms": err * 1000.0 if err is not None else None,
            "action": self._last_action,
            "rate": self._last_rate,
            "offset_ms": est[0] * 1000.0 if est else None,
            "rtt_ms": est[1] * 1000.0 if est else None,
            "latency_ms": latency_ms,
        }

    def _clear_sync(self) -> bool:
        """Reset all synced-session bookkeeping and bump the generation
        counter so any in-flight `_resync()` abandons its wait instead
        of releasing mpv into a now-stale position. Returns True if a
        session was actually loaded (callers use this to decide whether
        the speed/pitch-correction undo is needed)."""
        with self._sync_lock:
            had_sync = self._sync is not None
            self._sync = None
            self._loaded_items = []
            self._armed = False
            self._generation += 1
            self._err_window.clear()
        if had_sync:
            self._self_paused = False
            self._last_action = "none"
            self._last_rate = 1.0
        return had_sync

    # --- discipline thread ------------------------------------------------

    def _ensure_discipline_thread(self) -> None:
        """Start the discipline thread once, lazily, on first synced
        use. Left running for the life of the process (companion
        re-routes happen often) - it no-ops every tick that no synced
        session is loaded, so idling it is cheap."""
        if self._discipline_thread and self._discipline_thread.is_alive():
            return
        self._discipline_running = True
        self._discipline_thread = threading.Thread(
            target=self._discipline_loop, daemon=True, name="companion-discipline"
        )
        self._discipline_thread.start()

    def _discipline_loop(self) -> None:
        while self._discipline_running:
            try:
                self._discipline_tick()
            except Exception as exc:
                _log("companion_discipline_error", error=str(exc))
            time.sleep(audio_sync.CADENCE_S)

    def _discipline_tick(self) -> None:
        """One discipline pass. Never raises - `_discipline_loop` also
        guards it, but keeping this method itself defensive means a
        unit test can call it directly without a running thread."""
        with self._sync_lock:
            sync = dict(self._sync) if self._sync else None
            generation = self._generation
        if sync is None:
            return
        reader = self._ipc
        epoch = sync["epoch"]
        durations = sync["durations"]
        latency_s = sync["latency_ms"] / 1000.0

        pause_val = reader.get_property("pause")
        if pause_val is True and not self._self_paused:
            # Operator pause (toggle_pause/set_paused) - not ours. Leave
            # mpv exactly as the operator left it and clear the error
            # window so resuming doesn't react to stale drift.
            with self._sync_lock:
                self._err_window.clear()
            self._last_action = "paused"
            return

        now = self._clock.server_now()
        tl = now + latency_s
        pos = audio_sync.cycle_pos(epoch, durations, tl)
        if pos < 0 or not self._armed:
            self._resync(sync, generation, label="arming")
            return
        if audio_sync.near_boundary(durations, pos):
            with self._sync_lock:
                self._err_window.clear()
            self._last_action = "skip"
            return

        t_before = time.time()
        playlist_pos = reader.get_property("playlist-pos")
        playback_time = reader.get_property("playback-time")
        t_after = time.time()
        if (
            playback_time is None
            or not isinstance(playlist_pos, int)
            or isinstance(playlist_pos, bool)
        ):
            # Never treat a null playhead (or a timed-out playlist-pos)
            # as 0 - it's null while mpv is idle/between files, not "at
            # the start of the file / queue".
            self._last_action = "skip"
            return
        t_mid = (t_before + t_after) / 2.0
        pos_mid = audio_sync.cycle_pos(epoch, durations, t_mid + self._clock.offset() + latency_s)
        actual = audio_sync.player_cycle_pos(durations, playlist_pos, float(playback_time))
        if audio_sync.near_boundary(durations, actual):
            self._last_action = "skip"
            return

        cyc = audio_sync.cycle_length(durations)
        err = audio_sync.signed_error(pos_mid, actual, cyc)
        with self._sync_lock:
            self._err_window.append(err)
            e = audio_sync.median(self._err_window) or 0.0
        action, rate = audio_sync.discipline_action(e, now - self._last_resync)
        self._last_rate = rate
        if action == "none":
            if self._last_set_speed != 1.0:
                reader.command(["set_property", "speed", 1.0])
                self._last_set_speed = 1.0
            self._last_action = "none"
        elif action == "nudge":
            reader.command(["set_property", "speed", rate])
            self._last_set_speed = rate
            self._last_action = "nudge"
        elif action == "hold":
            self._last_action = "hold"
        elif action == "resync":
            self._resync(sync, generation, label="resync")

    def _resync(self, sync: Dict[str, Any], generation: int, *, label: str) -> None:
        """Pause, seek to the timeline, and release exactly on the mark.

        `label` is "arming" for the pre-roll/not-yet-armed first call
        and "resync" for a mid-stream gross-error correction - same
        mechanics, only the heartbeat action name differs. Aborts
        (leaving mpv paused) if `generation` goes stale mid-wait - a
        newer load()/stop() has already redefined what "the session"
        means - or if the discipline thread is being shut down."""
        self._last_action = label
        reader = self._ipc
        epoch = sync["epoch"]
        durations = sync["durations"]
        latency_s = sync["latency_ms"] / 1000.0

        reader.command(["set_property", "pause", True])
        self._self_paused = True

        def _target(mark: float) -> tuple[int, float]:
            return audio_sync.locate(durations, audio_sync.cycle_pos(epoch, durations, mark + latency_s))

        def _stale() -> bool:
            return self._generation != generation or not self._discipline_running

        mark = self._clock.server_now() + audio_sync.ARM_LEAD_S
        idx, off = _target(mark)
        if idx == 0 and off < 0:
            # Pre-roll: release exactly when track 0 should start.
            idx, off = 0, 0.0
            mark = epoch - latency_s

        if _stale():
            return

        if reader.get_property("playlist-pos") != idx:
            reader.command(["playlist-play-index", idx])
        # Always wait for the target file to be loaded, not only after a
        # switch: the first arming tick can land while load()'s loadfile
        # is still opening the file off the share, and a seek before
        # playback initializes fails - releasing at 0:00 instead.
        deadline = time.monotonic() + 3.0
        while time.monotonic() < deadline:
            if _stale():
                return
            if (
                reader.get_property("playlist-pos") == idx
                and reader.get_property("playback-time") is not None
            ):
                break
            time.sleep(0.05)

        if _stale():
            return

        if mark - self._clock.server_now() < 0.1:
            mark = self._clock.server_now() + audio_sync.ARM_LEAD_S
            idx, off = _target(mark)
            if idx == 0 and off < 0:
                idx, off = 0, 0.0
                mark = epoch - latency_s
            if reader.get_property("playlist-pos") != idx:
                reader.command(["playlist-play-index", idx])

        reader.command(["seek", off, "absolute+exact"])

        while True:
            if _stale():
                return
            remaining = mark - self._clock.server_now()
            if remaining <= 0:
                break
            # Short sleeps (capped at 50ms) that shrink to the exact
            # remainder near the mark, so the last leg is a sub-5ms
            # sleep rather than a CPU-spinning busy-wait.
            time.sleep(min(remaining, 0.05))

        if _stale():
            return

        reader.command(["set_property", "pause", False])
        reader.command(["set_property", "speed", 1.0])
        self._last_set_speed = 1.0
        self._last_rate = 1.0
        self._self_paused = False
        with self._sync_lock:
            self._err_window.clear()
        self._last_resync = self._clock.server_now()
        self._armed = True
        self._last_action = label

    def set_volume(self, level: float) -> None:
        """Forward a volume change to the running mpv. mpv expects
        0-100. The companion follows the surface volume so the
        operator's slider always controls what they hear."""
        try:
            v = max(0.0, min(100.0, float(level)))
        except (TypeError, ValueError):
            return
        self._last_volume = v
        if self._is_running():
            self._send_command(["set_property", "volume", v])

    def set_muted(self, muted: bool) -> None:
        self._last_muted = bool(muted)
        if self._is_running():
            self._send_command(["set_property", "mute", bool(muted)])

    def toggle_pause(self) -> None:
        """Flip mpv's `pause` property. Mirrors the browser's pause
        toggle so the companion stops/resumes alongside the visual.
        No-op when mpv isn't running (companion not started yet)."""
        if not self._is_running():
            return
        self._paused = not self._paused
        self._send_command(["set_property", "pause", bool(self._paused)])

    def set_paused(self, paused: bool) -> None:
        """Explicit-state variant of toggle_pause for callers that
        already know which state to land in (e.g. recovering from a
        drift between browser-toggle count and companion state)."""
        self._paused = bool(paused)
        if self._is_running():
            self._send_command(["set_property", "pause", bool(paused)])

    def shutdown(self) -> None:
        """Kill the mpv process entirely. Used during PiFrameClient
        teardown so we don't leave orphan companions running."""
        self._clear_sync()
        self._discipline_running = False
        if self._discipline_thread and self._discipline_thread.is_alive():
            self._discipline_thread.join(timeout=2.0)
        self._discipline_thread = None
        self._ipc.close()
        with self._lock:
            if not self._is_running():
                self.process = None
                return
            # `_send_raw`, never `_send_command`: this holds `_lock`, which
            # `_send_command` would wait on forever (the client then hung
            # at shutdown whenever music was playing, until it was killed).
            self._send_raw(["quit"])
            try:
                self.process.wait(timeout=2.0)
            except subprocess.TimeoutExpired:
                self.process.kill()
                try:
                    self.process.wait(timeout=2.0)
                except subprocess.TimeoutExpired:
                    pass
            self.process = None
            try:
                if COMPANION_MPV_SOCKET.exists():
                    COMPANION_MPV_SOCKET.unlink()
            except Exception:
                pass


def _paplay_volume(volume: float, gain: float) -> int:
    """The `paplay --volume` (0..PA_VOLUME_NORM) that makes a cue of `gain`
    about as loud as a video's sound at the frame's `volume` (0-100).

    The kiosk page plays a video at `<video>.volume = volume / 100`, a plain
    amplitude factor, so a cue's amplitude is `volume / 100 * gain`.
    PulseAudio (and PipeWire's pulse server) turn a stream volume into
    amplitude on a cubic curve ((v / PA_VOLUME_NORM) ** 3), so the stream
    volume is that amplitude's cube root. Never past 100%: a louder stream
    than that would clip. (The companion music is on mpv's own cubic curve,
    far quieter at a low volume: a cue matches the video sound, not it.)"""
    level = max(0.0, min(100.0, float(volume))) / 100.0
    amplitude = min(1.0, level * max(0.0, min(SPRITE_CUE_MAX_GAIN, float(gain))))
    return int(round(PA_VOLUME_NORM * amplitude ** (1.0 / 3.0)))


class SpriteSound:
    """Plays a scripted creature's timed sound cues (a giggle as it peeks, a
    boing as it hops), each as its own `paplay` stream that the sound server
    mixes with the companion music and the video sound, never instead of
    them. The kiosk page's own sound is no use for this: Chromium's stream is
    muted at the sound server while the companion plays.

    `update()` is handed every cue the current show wants (on each
    sprite_show) and `stop_all()` drops them all (sprite_stop). A cue is
    the triple (entity id, t, url): one already scheduled, playing or played
    is never started twice; one no longer wanted is dropped, and stopped if
    it is playing. It starts at `t - latency_ms/1000 - SOUND_LEAD_S` on the
    system clock (the clock the page places the creature with), or not at
    all when it is more than SOUND_LATE_S late. A silent keep-awake stream
    (`pacat` fed zeros) runs from SOUND_AWAKE_BEFORE_S before a cue until
    the last sound has ended, then closes. At most SOUND_MAX_PLAYING sounds
    at once (one more stops the oldest); every process is reaped, and
    shutdown() ends any still running.

    One worker thread (`sprite-sound`) does the timing; it runs only while
    something is scheduled or playing and never on the socket's thread. All
    state is guarded by `_cond`. `clock`, `popen`, `which`, `exists` and
    `start_thread` are seams for the tests (no real sound, no real sleep).
    `levels()` returns the frame's (volume 0-100, muted) at the moment a
    sound starts."""

    def __init__(
        self,
        levels: Callable[[], tuple],
        *,
        clock: Callable[[], float] = time.time,
        popen: Callable[..., Any] = subprocess.Popen,
        which: Callable[[str], Optional[str]] = shutil.which,
        exists: Callable[[str], bool] = os.path.isfile,
        start_thread: Optional[Callable[[Callable[[], None], str], None]] = None,
    ) -> None:
        self._levels = levels
        self._clock = clock
        self._popen = popen
        self._exists = exists
        self._start_thread = start_thread or self._daemon_thread
        self._cond = threading.Condition()
        # key (id, t, url) -> {"key", "url", "gain", "start_at", "until"}
        self._scheduled: Dict[tuple, Dict[str, Any]] = {}
        # Sounds playing, oldest first: {"key", "proc", "until"}.
        self._playing: List[Dict[str, Any]] = []
        # Stopped processes not yet exited: {"proc", "deadline"}.
        self._stopping: List[Dict[str, Any]] = []
        # Every cue started (playing or played) or skipped -> its start moment.
        self._done: Dict[tuple, float] = {}
        # The keep-awake stream: {"proc", "stop": threading.Event} or None.
        self._awake: Optional[Dict[str, Any]] = None
        # True once the keep-awake stream failed while wanted; tried again
        # only after it is no longer wanted.
        self._awake_spent = False
        self._missing_logged: set = set()
        self._worker_on = False
        self._closed = False
        self._player_bin = which(SOUND_PLAYER_BIN)
        self._awake_bin = which(SOUND_AWAKE_BIN)
        self.available = bool(self._player_bin and self._awake_bin)
        if not self.available:
            _log(
                "sprite_sound_unavailable",
                missing=",".join(
                    name
                    for name, found in (
                        (SOUND_PLAYER_BIN, self._player_bin),
                        (SOUND_AWAKE_BIN, self._awake_bin),
                    )
                    if not found
                ),
            )

    @staticmethod
    def _daemon_thread(target: Callable[[], None], name: str) -> None:
        threading.Thread(target=target, name=name, daemon=True).start()

    def update(self, cues: List[Dict[str, Any]], latency_ms: float) -> None:
        """The cues the show wants now: [{"id", "t", "url", "gain",
        "until"}] (`until` the entity's own end or None), with the show's
        `latency_ms`. Anything scheduled or playing that is not in it is
        dropped / stopped."""
        if not self.available:
            return
        with self._cond:
            if self._closed or (not cues and not self._scheduled and not self._playing):
                return
            now = self._clock()
            shift = latency_ms / 1000.0
            wanted = set()
            for cue in cues:
                key = (cue["id"], cue["t"], cue["url"])
                wanted.add(key)
                entry = {
                    "key": key,
                    "url": cue["url"],
                    "gain": cue["gain"],
                    "start_at": cue["t"] - shift - SOUND_LEAD_S,
                    "until": cue.get("until"),
                }
                if key in self._scheduled:
                    # Kept; a changed latency moves its moment.
                    self._scheduled[key] = entry
                    continue
                if key in self._done:
                    continue
                late = now - entry["start_at"]
                if late > SOUND_LATE_S:
                    self._done[key] = entry["start_at"]
                    _log("sound_cue_late", id=key[0], file=Path(key[2]).name, late_ms=int(late * 1000))
                    continue
                self._scheduled[key] = entry
            for key in [k for k in self._scheduled if k not in wanted]:
                del self._scheduled[key]
            for item in [p for p in self._playing if p["key"] not in wanted]:
                self._stop_playing(item, now)
            self._kick()

    def stop_all(self, reason: str) -> None:
        """Drop every cue and stop every sound (the show is over)."""
        with self._cond:
            if not (self._scheduled or self._playing or self._awake):
                return
            now = self._clock()
            dropped = len(self._scheduled)
            stopped = len(self._playing)
            self._scheduled.clear()
            for item in list(self._playing):
                self._stop_playing(item, now)
            self._keep_awake(now)
            _log("sound_cues_stopped", reason=reason, dropped=dropped, stopped=stopped)
            self._kick()

    def tick(self) -> Optional[float]:
        """Do what is due now; return when next to look (None: nothing left)."""
        with self._cond:
            return self._tick_locked(self._clock())

    def shutdown(self) -> None:
        """End every sound and the keep-awake stream (client teardown)."""
        with self._cond:
            self._closed = True
            self._scheduled.clear()
            procs = [p["proc"] for p in self._playing] + [p["proc"] for p in self._stopping]
            if self._awake is not None:
                self._awake["stop"].set()
                procs.append(self._awake["proc"])
            self._playing.clear()
            self._stopping.clear()
            self._awake = None
            self._cond.notify_all()
        for proc in procs:
            try:
                proc.terminate()
            except Exception:
                pass
        for proc in procs:
            try:
                proc.wait(timeout=SOUND_STOP_GRACE_S)
            except Exception:
                try:
                    proc.kill()
                    proc.wait(timeout=SOUND_STOP_GRACE_S)
                except Exception:
                    pass

    # --- internals (called with _cond held) ------------------------------
    def _kick(self) -> None:
        if not self._worker_on:
            self._worker_on = True
            self._start_thread(self._run, "sprite-sound")
        self._cond.notify_all()

    def _run(self) -> None:
        with self._cond:
            while True:
                wake = None if self._closed else self._tick_locked(self._clock())
                if wake is None:
                    self._worker_on = False
                    return
                self._cond.wait(timeout=max(0.0, wake - self._clock()))

    def _tick_locked(self, now: float) -> Optional[float]:
        # Reap what has ended; kill what would not stop.
        self._playing = [p for p in self._playing if p["proc"].poll() is None]
        for item in list(self._stopping):
            if item["proc"].poll() is not None:
                self._stopping.remove(item)
            elif now >= item["deadline"]:
                try:
                    item["proc"].kill()
                except Exception:
                    pass
                item["deadline"] = now + SOUND_STOP_GRACE_S
        # A creature past its own `until` is gone from the page: quiet too.
        for key, entry in list(self._scheduled.items()):
            if entry["until"] is not None and now >= entry["until"]:
                del self._scheduled[key]
        for item in list(self._playing):
            if item["until"] is not None and now >= item["until"]:
                self._stop_playing(item, now)
        for key, start_at in list(self._done.items()):
            if now - start_at > SOUND_FORGET_S:
                del self._done[key]
        # The keep-awake stream first, so it runs before a sound due now.
        self._keep_awake(now)
        due = sorted(
            (e for e in self._scheduled.values() if e["start_at"] <= now),
            key=lambda e: e["start_at"],
        )
        for entry in due:
            del self._scheduled[entry["key"]]
            self._done[entry["key"]] = entry["start_at"]
            late = now - entry["start_at"]
            if late > SOUND_LATE_S:
                _log("sound_cue_late", id=entry["key"][0], file=Path(entry["url"]).name, late_ms=int(late * 1000))
                continue
            self._start_sound(entry, now)
        self._keep_awake(now)
        times: List[float] = []
        for entry in self._scheduled.values():
            times.append(entry["start_at"])
            if self._awake is None and entry["start_at"] - SOUND_AWAKE_BEFORE_S > now:
                times.append(entry["start_at"] - SOUND_AWAKE_BEFORE_S)
            if entry["until"] is not None:
                times.append(entry["until"])
        if self._playing or self._stopping:
            times.append(now + SOUND_POLL_S)
        return min(times) if times else None

    def _keep_awake(self, now: float) -> None:
        awake = self._awake
        if awake is not None and awake["proc"].poll() is not None:
            _log("sound_awake_exited", code=awake["proc"].poll())
            awake["stop"].set()
            self._awake = None
            self._awake_spent = True
        want = bool(self._playing) or any(
            e["start_at"] - now <= SOUND_AWAKE_BEFORE_S for e in self._scheduled.values()
        )
        if not want:
            self._awake_spent = False
            if self._awake is not None:
                self._close_awake(now)
            return
        if self._awake is not None or self._awake_spent:
            return
        volume, muted = self._levels()
        if muted or volume <= 0:
            return
        try:
            proc = self._popen(
                [
                    self._awake_bin,
                    "--playback",
                    "--raw",
                    "--format=s16le",
                    "--rate=48000",
                    "--channels=2",
                    "--client-name=piframe-sound",
                    "--stream-name=keep-awake",
                ],
                stdin=subprocess.PIPE,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
        except Exception as exc:
            _log("sound_awake_spawn_failed", error=str(exc))
            self._awake_spent = True
            return
        stop = threading.Event()
        self._awake = {"proc": proc, "stop": stop}
        self._start_thread(functools.partial(self._feed_silence, proc, stop), "sprite-sound-silence")
        _log("sound_awake_opened", pid=getattr(proc, "pid", None))

    def _close_awake(self, now: float) -> None:
        awake = self._awake
        self._awake = None
        awake["stop"].set()
        try:
            awake["proc"].terminate()
        except Exception:
            pass
        self._stopping.append({"proc": awake["proc"], "deadline": now + SOUND_STOP_GRACE_S})
        _log("sound_awake_closed")

    @staticmethod
    def _feed_silence(proc: Any, stop: threading.Event) -> None:
        """Feed the keep-awake `pacat` zeros (0.1 s at a time; the writes
        block at its pace) until told to stop or it goes away. If the client
        dies, the pipe closes and `pacat` ends with it."""
        chunk = bytes(19200)  # 0.1 s of 48 kHz stereo s16le
        try:
            while not stop.is_set():
                proc.stdin.write(chunk)
                proc.stdin.flush()
        except Exception:
            pass
        finally:
            try:
                proc.stdin.close()
            except Exception:
                pass

    def _stop_playing(self, item: Dict[str, Any], now: float) -> None:
        self._playing.remove(item)
        try:
            item["proc"].terminate()
        except Exception:
            pass
        self._stopping.append({"proc": item["proc"], "deadline": now + SOUND_STOP_GRACE_S})
        _log("sound_cue_stopped", id=item["key"][0], file=Path(item["key"][2]).name)

    def _start_sound(self, entry: Dict[str, Any], now: float) -> None:
        key = entry["key"]
        volume, muted = self._levels()
        if muted or volume <= 0:
            _log("sound_cue_muted", id=key[0], file=Path(entry["url"]).name)
            return
        level = _paplay_volume(volume, entry["gain"])
        if level <= 0:
            return
        if not self._exists(entry["url"]):
            if entry["url"] not in self._missing_logged:
                self._missing_logged.add(entry["url"])
                _log("sound_file_missing", id=key[0], url=entry["url"])
            return
        while len(self._playing) >= SOUND_MAX_PLAYING:
            self._stop_playing(self._playing[0], now)
        try:
            proc = self._popen(
                [self._player_bin, f"--volume={level}", "--client-name=piframe-sound", entry["url"]],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
        except Exception as exc:
            _log("sound_cue_spawn_failed", id=key[0], error=str(exc))
            return
        self._playing.append({"key": key, "proc": proc, "until": entry["until"]})
        _log(
            "sound_cue_started",
            id=key[0],
            file=Path(entry["url"]).name,
            volume=level,
            late_ms=int((now - entry["start_at"]) * 1000),
        )


def _adopt_saved_levels(companion: Any, renderer: Any) -> None:
    """Start the companion music where the frame's own volume and mute were
    saved (the renderer loads them from the client's settings when it is
    made), instead of at the companion's default. A volume of 0 counts as
    muted, as a volume command does. Junk leaves the companion as it was."""
    try:
        volume = float(renderer._last_volume)
        muted = bool(renderer._last_mute)
    except (AttributeError, TypeError, ValueError):
        return
    companion.set_volume(volume)
    companion.set_muted(muted or volume <= 0)


class _BrowserEventState:
    """Thread-safe holder for the latest events the browser pushes back to
    Python. Tracks slideshow index + paused flag so the status payload to
    the manager reflects the kiosk's actual on-screen state. Owns a
    wakeup Event the status loop waits on so state changes propagate to
    the manager within ~one round-trip instead of waiting for the next
    periodic tick."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._slideshow_index: Optional[int] = None
        self._slideshow_index_at: float = 0.0
        self._paused: bool = False
        self.wakeup = threading.Event()

    def set_slideshow_index(self, index: int) -> None:
        with self._lock:
            changed = self._slideshow_index != int(index)
            self._slideshow_index = int(index)
            self._slideshow_index_at = time.time()
        if changed:
            self.wakeup.set()

    def clear_slideshow_index(self) -> None:
        with self._lock:
            self._slideshow_index = None
            self._slideshow_index_at = 0.0
        self.wakeup.set()

    def slideshow_index(self) -> Optional[int]:
        with self._lock:
            return self._slideshow_index

    def set_paused(self, paused: bool) -> None:
        with self._lock:
            changed = self._paused != bool(paused)
            self._paused = bool(paused)
        if changed:
            self.wakeup.set()

    def is_paused(self) -> bool:
        with self._lock:
            return self._paused


# Module-level singleton so the HTTP handler (which has no app context)
# can stash events for the PiFrameClient instance to read.
BROWSER_EVENT_STATE = _BrowserEventState()

# Module-level reference to the PiFrameClient so the loopback HTTP
# control endpoint (POST /control) can dispatch commands without going
# through the manager WebSocket. Used by test scripts and for any
# local automation that wants to drive the kiosk without standing up
# a fake manager.
_CLIENT_REF: Optional[Any] = None


class _BrowserEventHandler(BaseHTTPRequestHandler):
    """Tiny POST endpoint the kiosk fetch()es on every slide change."""

    # Quiet the default access log; chatty at 1+ POST/sec per slide.
    def log_message(self, fmt: str, *args: Any) -> None:  # noqa: D401
        return

    def _send(self, status: int = 204) -> None:
        self.send_response(status)
        self.send_header("Content-Length", "0")
        self.send_header("Cache-Control", "no-store")
        self.end_headers()

    def _handle_control(self) -> None:
        """Dispatch a Woozlescape-shaped command into the running client.

        Lets local tools (test_webview.sh, debugging shells) drive the
        kiosk without needing a manager WebSocket connection. Same
        in-process fast path as the manager - no service restart, no
        cage teardown beyond what the command itself does.
        """
        try:
            length = int(self.headers.get("Content-Length", "0"))
        except (TypeError, ValueError):
            length = 0
        body = self.rfile.read(length) if length > 0 else b""
        try:
            payload = json.loads(body.decode("utf-8") or "{}")
        except (ValueError, UnicodeDecodeError):
            payload = {}
        client = _CLIENT_REF
        if client is None:
            self._send(503)
            return
        try:
            client.on_message(None, json.dumps(payload))
            self._send(204)
        except Exception as exc:
            _log("control_dispatch_failed", error=str(exc))
            self._send(500)

    def do_OPTIONS(self) -> None:  # noqa: N802 (BaseHTTPRequestHandler API)
        # CORS preflight - browser fetch() to a different origin (file:// page
        # to http://127.0.0.1) treats this as cross-origin.
        self.send_response(204)
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Methods", "POST, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "Content-Type")
        self.send_header("Content-Length", "0")
        self.end_headers()

    def do_POST(self) -> None:  # noqa: N802
        if self.path == "/control":
            self._handle_control()
            return
        if self.path != "/browser-event":
            self._send(404)
            return
        try:
            length = int(self.headers.get("Content-Length", "0"))
        except (TypeError, ValueError):
            length = 0
        body = self.rfile.read(length) if length > 0 else b""
        try:
            payload = json.loads(body.decode("utf-8") or "{}")
        except (ValueError, UnicodeDecodeError):
            payload = {}
        kind = (payload.get("type") or "").strip()
        if kind == "slideshow_index":
            try:
                idx = int(payload.get("index"))
            except (TypeError, ValueError):
                idx = -1
            if idx >= 0:
                BROWSER_EVENT_STATE.set_slideshow_index(idx)
        elif kind == "pause_state":
            BROWSER_EVENT_STATE.set_paused(bool(payload.get("paused")))
        elif kind == "audio_visualizer_status":
            # Forward to the regular log so init failures / runtime
            # warnings show up in journalctl instead of being swallowed
            # by the kiosk Chromium (which has no console output by
            # default).
            _log(
                "audio_visualizer_status",
                stage=str(payload.get("stage") or ""),
                detail=str(payload.get("detail") or "")[:200],
                has_butterchurn=bool(payload.get("has_butterchurn")),
                has_presets=bool(payload.get("has_presets")),
            )
        elif kind == "maintenance_console":
            # Kiosk page saw the Ctrl+Alt+Backspace double-press. Stop
            # both units (VNC first - systemctl reverses the After=
            # order) so cage releases the seat and tty1's getty gets the
            # screen. A plain stop, not disable: the next reboot brings
            # the kiosk back on its own. Passwordless sudo for systemctl
            # is already required by update.sh (README "Sudoers").
            _log("maintenance_console_requested")
            try:
                subprocess.Popen(
                    ["sudo", "systemctl", "stop", "piframe-vnc", "piframe-client"],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    start_new_session=True,
                )
            except OSError as exc:
                _log("maintenance_console_spawn_failed", error=str(exc))
        elif kind == "moving_picture":
            # A moving picture's play with sound was refused (Chromium's
            # autoplay rules); the page played it muted instead. Sent once.
            _log(
                "moving_picture_sound_refused",
                detail=str(payload.get("detail") or "")[:200],
            )
        elif kind == "slideshow_sync":
            # Browser dropped a malformed clock-sync object and fell back
            # to the free-running slideshow; surface why in journalctl
            # (Chromium's own console is not captured).
            _log(
                "slideshow_sync_ignored",
                source="browser",
                detail=str(payload.get("detail") or "")[:200],
            )
        # Always return 204; CORS header lets the browser stop spamming
        # console errors when it crosses the file:// -> http:// boundary.
        self.send_response(204)
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Content-Length", "0")
        self.end_headers()


class PiFrameClient:
    """Minimal WebSocket-to-browser bridge with basic status/volume updates."""

    def __init__(self, config: ClientConfig) -> None:
        self.config = config
        self.ws_connection: Optional[websocket.WebSocketApp] = None
        self.renderer = BrowserController()
        # Does the NAS folder answer? Polled from the status loop while
        # connected and from the reconnect loop in run() while not (a Wi-Fi
        # drop takes both the manager and the share away); each answer
        # change rewrites the page's state as `nas_ok`.
        self.nas_watch = NasWatch(NAS_ROOT, on_change=self.renderer.set_nas_ok)
        # Rolling server-clock offset estimate (time_ping/time_pong) -
        # shared by the companion discipline loop and the status
        # heartbeat. Fed by _handle_time_pong; sent by _clock_ping_loop.
        self.clock = ClockSync()
        self.companion_mpv = MpvCompanion(self.clock)
        # The music starts where the frame's volume and mute were saved.
        # (It used to start every client start at 75, whatever the frame
        # had saved and reported, until the next volume command.)
        _adopt_saved_levels(self.companion_mpv, self.renderer)
        # A scripted creature's timed sounds, at the frame's own volume
        # and mute: the renderer's, which are saved across restarts and are
        # what the status reports.
        self.sprite_sound = SpriteSound(
            lambda: (float(self.renderer._last_volume), bool(self.renderer._last_mute))
        )
        self.current_playlist_name: str = ""
        self.current_playlist_id: str = ""
        self.current_video: str = ""
        self.current_slideshow: List[str] = []
        self.current_interval: float = 0.0
        self.current_shuffle: bool = False
        # Clock-synced slideshow descriptor for the active playlist
        # ({"mode": "clock", "length": N}) or None for a free-running /
        # ad-hoc slideshow. Tracked so a lap re-send (same synced
        # playlist, freshly shuffled row) is recognized and treated as
        # continuous instead of an ad-hoc restart.
        self.current_sync: Optional[Dict[str, Any]] = None
        # The active slideshow's video_mode ("loop" / "once" / None), so a
        # re-send that changes only the mode is applied, not skipped.
        self.current_video_mode: Optional[str] = None
        # The active slideshow's moving pictures (see _extract_moving), so a
        # re-send that changes only a pairing or its settings is applied.
        self.current_moving: Dict[str, Dict[str, Any]] = {}
        # Mural (clock-slaved single video) descriptor
        # ({"mode": "clock_video", "epoch": s, "duration": s,
        # "latency_ms": n}) or None. Set by _handle_sync_video, cleared
        # everywhere current_sync is cleared so any other content command
        # exits mural mode. Distinct from current_sync (the slideshow
        # clock descriptor) so the two routers never collide.
        self.current_video_sync: Optional[Dict[str, Any]] = None
        # Wall-clock timestamp (epoch seconds, float) when the current
        # slideshow started rotating. Manager UI uses this + current_interval
        # to project which slide is on screen right now without needing the
        # browser to push per-rotation events.
        self.slideshow_started_at: Optional[float] = None
        self.playback_state: str = "stopped"
        self.status_thread: Optional[threading.Thread] = None
        self.status_running = False
        # Companion clock-sync ping thread, started/stopped alongside
        # the status thread (see _start_status_updates).
        self.clock_ping_thread: Optional[threading.Thread] = None
        # Loopback HTTP server the kiosk POSTs slide-change events to.
        # Started alongside the status loop in _start_status_updates().
        self.browser_event_server: Optional[HTTPServer] = None
        self.browser_event_thread: Optional[threading.Thread] = None
        self.system_info = get_system_info()
        # Computed once at boot; surfaced in the status heartbeat so the
        # server's System tab can show per-device git SHA. After an
        # update_self -> systemctl restart, the new SHA shows up
        # automatically on the next reconnect.
        self.client_version: Optional[str] = _read_client_version()
        # Marker file written by update.sh after a successful pull.
        # Read once and consumed (deleted) so we don't keep reporting
        # the same update across every restart - it should only land
        # in the heartbeat once, on the boot that immediately follows
        # the update.
        self.last_update: Optional[Dict[str, Any]] = _read_and_consume_last_update()

    def run(self) -> None:
        mpv_found = shutil.which(COMPANION_MPV_BIN)
        audio_server = _detect_audio_server()
        _log(
            "client_starting",
            client_id=self.config.client_id,
            name=self.config.name,
            server=self.config.server,
            group=self.config.group,
            companion_mpv=mpv_found or "missing",
            audio_server=audio_server,
        )
        if audio_server == "alsa-only":
            _log(
                "audio_mixer_warning",
                msg=(
                    "Neither PulseAudio nor PipeWire detected. Bare ALSA "
                    "is single-stream: the audio companion will not be "
                    "audible while a Chromium <video> is playing through "
                    "the same device. Install pipewire+pipewire-pulse OR "
                    "configure ~/.asoundrc with a dmix plugin."
                ),
            )
        while True:
            # Never blocks: starts a timed read when one is due (see NasWatch).
            self.nas_watch.poll()
            try:
                app = websocket.WebSocketApp(
                    self.config.server,
                    on_message=self.on_message,
                    on_error=self.on_error,
                    on_close=self.on_close,
                )
                app.on_open = self.on_open
                self.ws_connection = app
                # Ping the manager every 20s; no pong within 10s ends
                # run_forever and the loop below reconnects. Without it
                # a connection that dies silently (Wi-Fi drop, AP
                # reboot, the route's interface vanishing - an unplugged
                # Ethernet cable on 2026-09-22) left the frame blocked
                # on a dead socket, never reconnecting, while the
                # manager (which pings its side) marked it offline.
                app.run_forever(ping_interval=20, ping_timeout=10)
            except KeyboardInterrupt:
                raise
            except Exception as exc:
                _log("connection_error", error=exc)
            self.ws_connection = None
            _log("reconnecting", delay_seconds=5)
            time.sleep(5)

    def on_open(self, ws) -> None:  # pylint: disable=unused-argument
        payload = {
            "type": "register",
            "cmd": "register",
            "client_id": self.config.client_id,
            "name": self.config.name,
            "group": self.config.group,
            "os": self.system_info.get("os", "Unknown"),
            "mac_address": self.system_info.get("mac_address", "Unknown"),
            "ip_address": self.system_info.get("ip_address", "Unknown"),
            "features": list(CLIENT_FEATURES),
        }
        try:
            metrics = _collect_system_metrics()
            if metrics:
                payload["system_metrics"] = metrics
                payload["hardware"] = metrics
            ws.send(json.dumps(payload))
            _log("registered", name=self.config.name)
        except Exception as exc:
            _log("register_failed", error=exc)
        self._start_status_updates()
        self.renderer.set_banner(None)
        # Ensure the screen is always owned by the browser renderer -
        # but only start it when it's NOT running. A reconnect must not
        # replace content that survived the disconnect (see on_close);
        # ensure_idle() would, because its "(idle)" check never matches
        # the "browser idle ..." command string and it always re-shows
        # idle. That always-idle behaviour is what webview_close wants,
        # so it is left alone there.
        if not self.renderer.is_running:
            self.renderer.show_idle(self._get_idle_media())

    def on_message(self, ws, message: str) -> None:  # pylint: disable=unused-argument
        try:
            data = json.loads(message)
        except json.JSONDecodeError:
            _log("invalid_json", payload=message)
            return

        params = data.get("params") or {}
        cmd = (data.get("cmd") or data.get("type") or "").strip()
        handler = {
            "play": self._handle_play,
            "sync_video": self._handle_sync_video,
            "video_playlist": self._handle_video_playlist,
            "audio_playlist": self._handle_audio_playlist,
            "pause": self._handle_pause,
            "next": self._handle_next,
            "previous": self._handle_previous,
            "stop": self._handle_stop,
            "slideshow": self._handle_slideshow,
            "volume": self._handle_volume,
            "update_self": self._handle_update_self,
            "restart_service": self._handle_restart_service,
            "webview_open": self._handle_webview_open,
            "webview_close": self._handle_webview_close,
            "sprite_show": self._handle_sprite_show,
            "sprite_stop": self._handle_sprite_stop,
            "time_pong": self._handle_time_pong,
            "audio_sync_latency": self._handle_audio_sync_latency,
        }.get(cmd)
        if handler:
            handler(data, params)

    @staticmethod
    def _playlist_context(
        data: Dict[str, Any], params: Dict[str, Any]
    ) -> tuple[str, str]:
        return (
            params.get("playlist_name") or data.get("playlist_name", ""),
            params.get("playlist_id") or data.get("playlist_id", ""),
        )

    @staticmethod
    def _normalized_items(*sources: Any) -> List[str]:
        for source in sources:
            if source:
                return [_normalize_media_url(item) for item in source if item]
        return []

    def _handle_play(self, data: Dict[str, Any], params: Dict[str, Any]) -> None:
        playlist_name, playlist_id = self._playlist_context(data, params)
        url = _normalize_media_url(data.get("url") or params.get("url"))
        loop_flag = _coerce_bool(params.get("loop", data.get("loop", True)), default=True)
        self.current_playlist_name = playlist_name
        self.current_playlist_id = playlist_id
        if not url:
            return
        _log(
            "play_command",
            item=Path(url).name,
            loop=loop_flag,
            playlist=playlist_name or "",
            playlist_id=playlist_id or "",
        )
        self.current_video = url
        self.current_slideshow = []
        # A plain single video replaces any mural in progress. current_sync
        # (slideshow) is left as the slideshow paths manage it; current_video_sync
        # is cleared so the mural mirror never latches past this content command.
        self.current_video_sync = None
        self.playback_state = "playing"
        if self.renderer.play_single_video(url, loop=loop_flag):
            self._send_render_command()

    @staticmethod
    def _extract_video_sync(
        url: Optional[str],
        duration: Any,
        epoch: Any,
        latency_ms: Any,
    ) -> Optional[Dict[str, Any]]:
        """Return a shape-valid clock_video (mural) sync descriptor or None.

        Mirrors _extract_sync's defensive style for the `sync_video`
        command. The browser discipline loop needs a positive-finite
        duration + epoch; latency_ms is optional and defaults to 0. bool
        is rejected wherever a number is required (bool is an int
        subclass, so a bare guard would let True/False through). A
        malformed set logs `sync_video_invalid` with the precise reason
        and returns None so the caller leaves playback untouched - the
        kiosk never enters a half-configured mural state."""
        if not url:
            _log("sync_video_invalid", reason="url")
            return None
        if (
            isinstance(duration, bool)
            or not isinstance(duration, (int, float))
            or not math.isfinite(duration)
            or duration <= 0
        ):
            _log("sync_video_invalid", reason="duration", duration=str(duration))
            return None
        if (
            isinstance(epoch, bool)
            or not isinstance(epoch, (int, float))
            or not math.isfinite(epoch)
            or epoch <= 0
        ):
            _log("sync_video_invalid", reason="epoch", epoch=str(epoch))
            return None
        # latency_ms is a soft field: a missing / bool / non-finite value
        # is treated as the documented default (0), never a hard reject -
        # a latency typo must not stop the whole show.
        if (
            isinstance(latency_ms, bool)
            or not isinstance(latency_ms, (int, float))
            or not math.isfinite(latency_ms)
        ):
            latency = 0.0
        else:
            latency = float(latency_ms)
        return {
            "mode": "clock_video",
            "epoch": float(epoch),
            "duration": float(duration),
            "latency_ms": latency,
        }

    def _handle_sync_video(
        self, data: Dict[str, Any], params: Dict[str, Any]
    ) -> None:
        """Mural: one looping video slaved to the shared NTP wall clock.

        Sibling of _handle_play. The server pushes a per-surface
        pre-cropped video plus the shared show clock; every screen
        disciplines its own playhead toward
        ``target = (now - epoch + latency) mod duration`` so the views
        play in lockstep (browser-side discipline lives in
        browser_renderer_template.py, sync.mode == "clock_video"). The
        video always loops; the modular math handles the seam. Distinct
        playback_state "mural" (frozen) the server's schedule/companion
        guards key on - the heartbeat keeps reporting it while active."""
        url = _normalize_media_url(data.get("url") or params.get("url"))
        duration = params.get("duration", data.get("duration"))
        epoch = params.get("epoch", data.get("epoch"))
        latency_ms = params.get("latency_ms", data.get("latency_ms", 0))
        show = params.get("show", data.get("show"))
        if not isinstance(show, str) or not show.strip():
            show = "mural"
        sync = self._extract_video_sync(url, duration, epoch, latency_ms)
        if sync is None:
            # _extract_video_sync already logged sync_video_invalid with the
            # precise reason; leave playback exactly as it was.
            return
        _log(
            "sync_video_command",
            item=Path(url).name,
            duration=f"{sync['duration']:.3f}",
            epoch=f"{sync['epoch']:.3f}",
            latency_ms=sync["latency_ms"],
            show=show,
        )
        self.current_playlist_name = f"Mural: {show}"
        self.current_playlist_id = None
        self.current_video = url
        self.current_slideshow = []
        # Slideshow clock descriptor off; mural descriptor on.
        self.current_sync = None
        self.current_video_sync = sync
        self.playback_state = "mural"
        self.slideshow_started_at = None
        BROWSER_EVENT_STATE.clear_slideshow_index()
        BROWSER_EVENT_STATE.set_paused(False)
        # Mural video always loops; thread the sync object into the browser
        # state so the discipline loop can read epoch/duration/latency.
        if self.renderer.play_single_video(url, loop=True, sync=sync):
            self._send_render_command()

    def _handle_video_playlist(
        self, data: Dict[str, Any], params: Dict[str, Any]
    ) -> None:
        playlist_name, playlist_id = self._playlist_context(data, params)
        items = self._normalized_items(
            params.get("items"),
            params.get("videos"),
            data.get("items"),
            data.get("videos"),
        )
        repeat = _coerce_bool(params.get("repeat", data.get("repeat", True)), default=True)
        self.current_playlist_name = playlist_name
        self.current_playlist_id = playlist_id
        _log(
            "video_playlist_command",
            items=len(items),
            repeat=repeat,
            playlist=playlist_name or "",
            playlist_id=playlist_id or "",
        )
        handled = False
        if len(items) == 1:
            handled = self.renderer.play_single_video(items[0], loop=repeat)
        elif items:
            handled = self.renderer.play_video_playlist(items, repeat=repeat)
        if handled:
            self.current_slideshow = list(items)
            self.current_video = items[0] if len(items) == 1 else ""
            self.playback_state = "playing" if len(items) == 1 else "slideshow"
            # Video playlists rotate too, but the manager doesn't render
            # per-video tile previews from the playlist - leave the
            # slideshow timer null for video playback.
            self.slideshow_started_at = None
            self.current_sync = None
            self.current_video_sync = None
            BROWSER_EVENT_STATE.clear_slideshow_index()
            BROWSER_EVENT_STATE.set_paused(False)
            self._send_render_command()

    @staticmethod
    def _extract_audio_sync(
        items: List[str], data: Dict[str, Any], params: Dict[str, Any]
    ) -> Optional[Dict[str, Any]]:
        """Return a shape-valid companion clock-sync descriptor or None.

        Mirrors _extract_sync / _extract_video_sync's defensive style
        for the whole-house-audio `sync` block (see audio_sync.py's
        module docstring for the wire shape). A missing `sync` key is
        the normal case for an old server or a plain unsynced companion
        - silent None, no log. A `sync` key that IS present but
        structurally wrong (bad types, a `durations` list that doesn't
        line up with `items`, or a non-positive cycle length) logs
        `audio_sync_ignored` with the reason and returns None so the
        caller falls back to today's free-running companion playback."""
        raw = params.get("sync", data.get("sync"))
        if raw is None:
            return None
        if not isinstance(raw, dict):
            _log("audio_sync_ignored", reason="not_dict")
            return None
        session = raw.get("session")
        if not isinstance(session, str) or not session.strip():
            _log("audio_sync_ignored", reason="session")
            return None
        epoch = raw.get("epoch")
        if isinstance(epoch, bool) or not isinstance(epoch, (int, float)):
            _log("audio_sync_ignored", reason="epoch")
            return None
        raw_durations = raw.get("durations")
        if (
            not isinstance(raw_durations, list)
            or len(raw_durations) != len(items)
            or any(isinstance(d, bool) for d in raw_durations)
        ):
            _log("audio_sync_ignored", reason="durations")
            return None
        try:
            durations = [float(d) for d in raw_durations]
        except (TypeError, ValueError):
            _log("audio_sync_ignored", reason="durations")
            return None
        if audio_sync.cycle_length(durations) <= 0:
            _log("audio_sync_ignored", reason="cycle")
            return None
        try:
            latency_ms = int(round(float(raw.get("latency_ms", 0))))
        except (TypeError, ValueError, OverflowError):
            _log("audio_sync_ignored", reason="latency")
            return None
        return {
            "session": session.strip(),
            "epoch": float(epoch),
            "durations": durations,
            "latency_ms": latency_ms,
        }

    def _handle_audio_playlist(
        self, data: Dict[str, Any], params: Dict[str, Any]
    ) -> None:
        """Audio playlist dispatch. Two distinct cases keyed by the
        `is_companion` flag:

        - is_companion=False (default): direct audio playback.
          Replaces the visual content with the audio output.
          Treats audio files the same way the video-playlist path
          treats videos - the renderer's play_video_playlist accepts
          any media URL Chromium can play through its <video> element,
          which includes the common audio formats.

        - is_companion=True: background audio that plays in parallel
          with whatever visual content is on screen. Routed to the
          renderer's separate <audio> element so the visual content
          (image or silent video) keeps playing. Empty items signals
          "stop the companion."

        The orchestrator-side `target` field (default "hdmi") is
        reserved for future per-target audio routing; v1 always plays
        through the browser's default ALSA -> HDMI audio path.
        """
        playlist_name, playlist_id = self._playlist_context(data, params)
        items = self._normalized_items(
            params.get("items"),
            data.get("items"),
        )
        repeat = _coerce_bool(params.get("repeat", data.get("repeat", True)), default=True)
        target = (params.get("target") or data.get("target") or "hdmi")
        visualizer = (
            params.get("visualizer")
            or data.get("visualizer")
            or "random"
        )
        if not isinstance(visualizer, str):
            visualizer = "random"
        is_companion = _coerce_bool(
            params.get("is_companion", data.get("is_companion", False)),
            default=False,
        )
        mute_visual = _coerce_bool(
            params.get("mute_visual", data.get("mute_visual", False)),
            default=False,
        )

        if is_companion:
            sync = self._extract_audio_sync(items, data, params)
            self._set_companion_state(items, repeat=repeat, mute_visual=mute_visual, sync=sync)
            _log(
                "audio_companion_command",
                items=len(items),
                repeat=repeat,
                mute_visual=mute_visual,
                target=target,
                playlist=playlist_name or "",
                playlist_id=playlist_id or "",
                sync=bool(sync),
            )
            return

        self.current_playlist_name = playlist_name
        self.current_playlist_id = playlist_id
        _log(
            "audio_playlist_command",
            items=len(items),
            repeat=repeat,
            target=target,
            visualizer=visualizer,
            playlist=playlist_name or "",
            playlist_id=playlist_id or "",
        )
        # Apply the visualizer pick BEFORE starting playback so the
        # renderer's state file already carries the right value when
        # the new audio item activates and the visualizer hooks fire.
        self.renderer.set_visualizer(visualizer)
        handled = False
        if len(items) == 1:
            handled = self.renderer.play_single_video(items[0], loop=repeat)
        elif items:
            handled = self.renderer.play_video_playlist(items, repeat=repeat)
        if handled:
            self.current_slideshow = list(items)
            self.current_video = items[0] if len(items) == 1 else ""
            # Distinct playback_state value so the orchestrator can
            # distinguish "currently playing audio" from "currently
            # playing video" without sniffing the file extension. The
            # browser renderer doesn't need to know the difference.
            self.playback_state = "audio_playing"
            self.slideshow_started_at = None
            self.current_sync = None
            self.current_video_sync = None
            BROWSER_EVENT_STATE.clear_slideshow_index()
            BROWSER_EVENT_STATE.set_paused(False)
            # Starting direct audio playback supersedes any companion
            # that was running - the surface is now an audio device.
            self._set_companion_state([], repeat=False, mute_visual=False)
            self._send_render_command()

    def _set_companion_state(
        self,
        items: List[str],
        *,
        repeat: bool,
        mute_visual: bool,
        sync: Optional[Dict[str, Any]] = None,
    ) -> None:
        """Drive the audio companion. Audio plays through the
        MpvCompanion sidecar (separate process - Chromium on Pi
        locks the audio device while a video plays, so an in-page
        <audio> element can't claim HDMI). The renderer's
        video_mute_override flag handles the visual side of the
        override-mute path. `sync` (see _extract_audio_sync) drives
        whole-house synced playback; every stop path here - `items`
        empty - routes through `companion_mpv.stop()`, which is the
        one place that clears any synced-session state."""
        if items:
            self.companion_mpv.load(items, repeat=repeat, sync=sync)
        else:
            self.companion_mpv.stop()
        # Visual side: video_mute_override applies only while companion
        # is actually playing AND mute_visual is on. Off otherwise so
        # the video resumes audio cleanly when override flips off or
        # the companion is cleared.
        self.renderer.set_video_mute_override(bool(items) and bool(mute_visual))

    def _handle_pause(self, data: Dict[str, Any], params: Dict[str, Any]) -> None:
        playlist_name, playlist_id = self._playlist_context(data, params)
        _log("pause_command", playlist=playlist_name or "", playlist_id=playlist_id or "")
        # Toggle is browser-side; the real paused/playing state comes back
        # via the /browser-event channel and overrides playback_state in
        # the next status_update. self.playback_state stays as the
        # underlying media kind (slideshow / playing / stopped).
        self.renderer.toggle_pause()
        self._send_render_command(action="pause")
        # Companion plays alongside visual content, so it pauses with
        # the visual. Toggle mirrors the browser's toggle - both flip
        # on each press, so they stay in lockstep without us needing
        # to know the resulting state.
        try:
            self.companion_mpv.toggle_pause()
        except Exception as exc:
            _log("companion_pause_error", error=str(exc))

    def _handle_next(self, data: Dict[str, Any], params: Dict[str, Any]) -> None:
        playlist_name, playlist_id = self._playlist_context(data, params)
        _log("next_command", playlist=playlist_name or "", playlist_id=playlist_id or "")
        self.renderer.playlist_next()

    def _handle_previous(self, data: Dict[str, Any], params: Dict[str, Any]) -> None:
        playlist_name, playlist_id = self._playlist_context(data, params)
        _log(
            "previous_command", playlist=playlist_name or "", playlist_id=playlist_id or ""
        )
        self.renderer.playlist_previous()

    def _handle_stop(self, data: Dict[str, Any], params: Dict[str, Any]) -> None:
        playlist_name, playlist_id = self._playlist_context(data, params)
        is_companion = _coerce_bool(
            params.get("is_companion", data.get("is_companion", False)),
            default=False,
        )
        _log(
            "stop_command",
            playlist=playlist_name or "",
            playlist_id=playlist_id or "",
            is_companion=is_companion,
        )
        if is_companion:
            # Companion-only stop: halt the background audio without
            # disturbing the visual. Used when the routing rule flips
            # from "companion plays" to "companion off" mid-content
            # (e.g. transitioning from image to video-with-audio).
            self._set_companion_state([], repeat=False, mute_visual=False)
            return
        if self.renderer.last_command:
            self._send_render_command(action="stop")
        self.renderer.show_idle(self._get_idle_media())
        self.current_video = ""
        self.current_slideshow = []
        self.current_sync = None
        self.current_video_sync = None
        self.current_playlist_name = ""
        self.current_playlist_id = ""
        self.playback_state = "stopped"
        self.slideshow_started_at = None
        BROWSER_EVENT_STATE.clear_slideshow_index()
        BROWSER_EVENT_STATE.set_paused(False)
        # Full stop also halts any running companion - the surface is
        # idle now.
        self._set_companion_state([], repeat=False, mute_visual=False)

    @staticmethod
    def _extract_sync(
        data: Dict[str, Any], params: Dict[str, Any]
    ) -> Optional[Dict[str, Any]]:
        """Return a shape-valid clock-sync descriptor or None.

        The slideshow command gained an additive `sync` object:
        ``{"mode": "clock", "length": <int == len(images)>}``. Only the
        SHAPE is validated here (dict, mode == "clock", length a positive
        int) - the length-vs-row cross-check lives browser-side where the
        actually-loaded row is authoritative. A malformed sync is dropped
        so the client free-runs exactly as it does for old servers that
        never send the key."""
        raw = params.get("sync", data.get("sync"))
        if raw is None:
            return None
        if not isinstance(raw, dict):
            _log("slideshow_sync_ignored", reason="not_dict")
            return None
        mode = raw.get("mode")
        if mode != "clock":
            _log("slideshow_sync_ignored", reason="mode", mode=str(mode))
            return None
        length = raw.get("length")
        # bool is an int subclass; reject it so a stray True/False length
        # can't masquerade as a valid count.
        if isinstance(length, bool) or not isinstance(length, int) or length <= 0:
            _log("slideshow_sync_ignored", reason="length", length=str(length))
            return None
        return {"mode": "clock", "length": int(length)}

    @staticmethod
    def _extract_video_mode(data: Dict[str, Any], params: Dict[str, Any]) -> Optional[str]:
        """The slideshow's `video_mode`: "loop", "once", or None (absent, or
        any other value, which plays the list as before)."""
        raw = params.get("video_mode", data.get("video_mode"))
        if raw is None:
            return None
        if isinstance(raw, str) and raw in SLIDESHOW_VIDEO_MODES:
            return raw
        _log("slideshow_video_mode_ignored", video_mode=str(raw)[:40])
        return None

    @staticmethod
    def _moving_gap(raw: Any) -> Any:
        """A moving picture's `gap`: 0, "turn", or seconds between plays;
        anything else is MOVING_GAP_DEFAULT_S."""
        if raw == "turn":
            return "turn"
        if isinstance(raw, bool) or not isinstance(raw, (int, float)):
            return MOVING_GAP_DEFAULT_S
        if raw == 0:
            return 0
        if MOVING_GAP_MIN_S <= raw <= MOVING_GAP_MAX_S:
            return int(raw) if float(raw).is_integer() else float(raw)
        return MOVING_GAP_DEFAULT_S

    @staticmethod
    def _moving_segments(raw: Any) -> List[List[float]]:
        """A moving version's `segments`: the [start, stop] pairs of seconds
        in its prepared file with 0 <= start < stop, in order. Pairs that are
        not that are left out; anything that is not a list gives none."""
        if not isinstance(raw, list):
            return []
        segments: List[List[float]] = []
        for pair in raw:
            if not isinstance(pair, (list, tuple)) or len(pair) != 2:
                continue
            start, stop = pair
            if any(isinstance(x, bool) or not isinstance(x, (int, float)) for x in (start, stop)):
                continue
            if not (math.isfinite(start) and math.isfinite(stop)) or start < 0 or stop <= start:
                continue
            segments.append([float(start), float(stop)])
        return segments

    @classmethod
    def _extract_moving(
        cls, data: Dict[str, Any], params: Dict[str, Any], raw_images: Any
    ) -> Dict[str, Dict[str, Any]]:
        """The slideshow's `moving`: an entry of `images` (exactly as sent)
        -> its prepared file, the file's segments and the settings, re-keyed
        by the normalized picture path, the file's path normalized like any
        media path. Each value is {"clip": path, "segments": [[start, stop],
        ...], "gap": 0 | seconds | "turn", "random": bool, "shuffle": bool,
        "sound": bool}; a missing or bad setting is its default (gap 60,
        random on, shuffle on, sound off). Keys not in `images`, and values
        with no file or no usable segment (a bare string has none), are
        dropped: that picture is an ordinary still. A `moving` that is not an
        object counts as absent."""
        raw = params.get("moving", data.get("moving"))
        if raw is None:
            return {}
        if not isinstance(raw, dict):
            _log("slideshow_moving_ignored", reason="not_dict")
            return {}
        sent = set()
        if isinstance(raw_images, list):
            sent = {entry for entry in raw_images if isinstance(entry, str) and entry}
        moving: Dict[str, Dict[str, Any]] = {}
        dropped = 0
        for key, value in raw.items():
            if not isinstance(key, str) or key not in sent:
                dropped += 1
                continue
            clip = value.get("clip") if isinstance(value, dict) else None
            if not isinstance(clip, str) or not clip.strip():
                dropped += 1
                continue
            segments = cls._moving_segments(value.get("segments"))
            if not segments:
                dropped += 1
                continue
            random_flag = value.get("random", True)
            shuffle_flag = value.get("shuffle", True)
            sound_flag = value.get("sound", False)
            moving[_normalize_media_url(key)] = {
                "clip": _normalize_media_url(clip),
                "segments": segments,
                "gap": cls._moving_gap(value.get("gap", MOVING_GAP_DEFAULT_S)),
                "random": random_flag if isinstance(random_flag, bool) else True,
                "shuffle": shuffle_flag if isinstance(shuffle_flag, bool) else True,
                "sound": sound_flag if isinstance(sound_flag, bool) else False,
            }
        if dropped:
            _log("slideshow_moving_ignored", reason="entries", count=dropped)
        return moving

    def _handle_slideshow(self, data: Dict[str, Any], params: Dict[str, Any]) -> None:
        playlist_name, playlist_id = self._playlist_context(data, params)
        images = self._normalized_items(params.get("images"), data.get("images"))
        moving = self._extract_moving(data, params, params.get("images") or data.get("images"))
        interval_raw = params.get("interval", data.get("interval", 5))
        shuffle_flag = _coerce_bool(
            params.get("shuffle", data.get("shuffle", False)), default=False
        )
        sync = self._extract_sync(data, params)
        video_mode = self._extract_video_mode(data, params)
        if video_mode == "once" and sync:
            # "once" lets each video play to its end, which a clock slot
            # cannot hold: free-run, as for any sync that cannot apply.
            _log("slideshow_sync_ignored", reason="video_mode_once")
            sync = None
        _log(
            "slideshow_command",
            images=len(images),
            interval=params.get("interval", data.get("interval", "?")),
            shuffle=shuffle_flag,
            sync=bool(sync),
            video_mode=video_mode or "",
            moving=len(moving),
            playlist_id=playlist_id or "",
        )
        try:
            interval = float(interval_raw)
        except (TypeError, ValueError):
            interval = 5.0
        # Snapshot the prior slideshow identity BEFORE overwriting it so
        # the identical-re-send and lap-re-send checks below compare
        # against it.
        prev_sync = self.current_sync
        prev_interval = self.current_interval
        prev_playlist_id = self.current_playlist_id
        prev_video_mode = self.current_video_mode
        self.current_playlist_name = playlist_name
        self.current_playlist_id = playlist_id
        if (
            not shuffle_flag
            and not self.current_shuffle
            and self.playback_state == "slideshow"
            and self.renderer.slideshow_active
            and images == self.current_slideshow
            and float(interval) == float(self.current_interval)
            and playlist_id == prev_playlist_id
            and sync == self.current_sync
            and video_mode == prev_video_mode
            and moving == self.current_moving
        ):
            return
        if images and self.renderer.play_slideshow(
            images,
            interval,
            shuffle=shuffle_flag,
            sync=sync,
            playlist_name=playlist_name,
            video_mode=video_mode,
            moving=moving,
        ):
            self.current_slideshow = list(self.renderer.slideshow_images) or images
            self.current_video = ""
            self.playback_state = "slideshow"
            self.current_interval = float(interval)
            self.current_shuffle = shuffle_flag
            self.current_sync = sync
            self.current_video_mode = video_mode
            self.current_moving = moving
            # Starting a slideshow leaves mural mode; drop the mural mirror
            # (the renderer state now carries the slideshow clock sync, not
            # the clock_video one).
            self.current_video_sync = None
            # A clock-sync re-send is the SAME synced playlist with a fresh
            # row (a lap's reshuffle, or pictures removed or added: its
            # length is deliberately not compared) - the slideshow is
            # continuous, not restarted. Preserve the start time, the
            # reported index, and the paused flag so the manager doesn't
            # blink to "restarted" every lap; the browser recomputes the
            # on-screen slide from the wall clock and re-reports the index
            # itself (and keeps a pause; see isSameSyncPlaylist). A changed
            # `moving` alone is still the same show: the page swaps that row
            # in place too (a pairing that appears or changes repaints only
            # its own picture; a setting applies to the next wait).
            is_sync_resend = (
                bool(sync)
                and bool(prev_sync)
                and playlist_id == prev_playlist_id
                and float(interval) == float(prev_interval)
                and video_mode == prev_video_mode
            )
            if not is_sync_resend:
                self.slideshow_started_at = time.time()
                # Reset to None - browser will POST the actual index as
                # soon as it shows the first slide, so the manager doesn't
                # lock onto the previous slideshow's last-known index
                # during the gap.
                BROWSER_EVENT_STATE.clear_slideshow_index()
                BROWSER_EVENT_STATE.set_paused(False)
            self._send_render_command()

    def _handle_volume(self, data: Dict[str, Any], params: Dict[str, Any]) -> None:
        level = params.get("level", data.get("level", 75))
        try:
            level = float(level)
        except (TypeError, ValueError):
            level = 75
        _log("volume_command", level=level)
        self.renderer.set_volume(level)
        # Companion mpv tracks the same volume so the operator's slider
        # controls what they hear regardless of which output is active.
        self.companion_mpv.set_volume(level)
        self.companion_mpv.set_muted(level <= 0)
        # In webview mode the renderer state file isn't read (Chromium
        # is loading the operator URL, not BROWSER_HTML_FILE), so the
        # set_volume call above is a no-op. Drive Chromium's master
        # sink-input directly via pactl. NP-tile Mute arrives here as
        # level=0, so this single guard covers volume + mute both.
        if self.playback_state == "webview":
            try:
                _set_chromium_sink_input_volume(level)
                _set_chromium_sink_input_mute(level <= 0)
            except Exception as exc:
                _log("chromium_volume_failed", error=exc)
        # Immediately wake the heartbeat loop so the orchestrator sees
        # the new volume in ~50ms (network round-trip) instead of
        # waiting up to STATUS_UPDATE_INTERVAL seconds. Same channel
        # the heartbeat already uses; just ticks it now.
        try:
            BROWSER_EVENT_STATE.wakeup.set()
        except Exception:
            pass

    def _handle_restart_service(self, data: Dict[str, Any], params: Dict[str, Any]) -> None:  # pylint: disable=unused-argument
        """Server-pushed `Settings -> Clients -> Restart` action. Just
        runs `sudo systemctl restart piframe-client`; systemd kills
        this process and respawns it on the same SHA. No git pull -
        for that the operator uses Update self (which routes through
        update.sh and ends with the same restart). Detached so the
        restart doesn't have to wait for the WS reader thread to
        unwind before systemd can exec."""
        _log("restart_service_starting")

        def _go() -> None:
            # sudo -n: fail fast when there is no passwordless rule
            # instead of hanging on a prompt we can never answer. On
            # success systemd kills this process mid-call; we only get
            # past run() when the restart did NOT happen.
            try:
                rc = subprocess.run(
                    ["sudo", "-n", "systemctl", "restart", "piframe-client"],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    timeout=30,
                    check=False,
                ).returncode
            except Exception as exc:  # OSError, TimeoutExpired
                _log("restart_service_sudo_error", error=exc)
                rc = -1
            if rc != 0:
                # No sudo. Exit instead: the unit has Restart=always, so
                # systemd respawns us (and reaps cage/chromium/mpv with
                # the cgroup). Same fallback update.sh uses.
                _log("restart_service_sudo_unavailable_exiting", rc=rc)
                os.kill(os.getpid(), signal.SIGTERM)

        threading.Thread(target=_go, name="restart-service", daemon=True).start()

    def _handle_update_self(self, data: Dict[str, Any], params: Dict[str, Any]) -> None:  # pylint: disable=unused-argument
        """Server-pushed in-place update. Spawns `update.sh` from the
        repo root (which archives + clobbers any local drift, does git
        fetch + reset --hard origin/main, then execs `sudo systemctl
        restart piframe-client`). The current process gets killed by the
        restart and systemd respawns us with the new code. If
        `update.sh` is missing or the fetch fails/times out the script
        exits non-zero; we log it and stay running on the old
        version."""
        repo_dir = Path(__file__).resolve().parent
        script = repo_dir / "update.sh"
        if not script.exists():
            _log("update_self_missing_script", path=str(script))
            return
        _log("update_self_starting", repo=str(repo_dir))
        try:
            # Detached so we don't block the WS reader thread, and so
            # the systemctl restart doesn't have to kill our parent
            # before it can exec.
            env = dict(os.environ)
            # Tell update.sh what we are actually RUNNING and who we are,
            # so it restarts when HEAD != running code even if the
            # checkout is already current, and can ask us to exit when
            # sudo is unavailable (systemd Restart=always respawns us).
            env["PIFRAME_RUNNING_SHA"] = self.client_version or ""
            env["PIFRAME_CLIENT_PID"] = str(os.getpid())
            subprocess.Popen(
                ["/bin/bash", str(script)],
                cwd=str(repo_dir),
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                start_new_session=True,
                env=env,
            )
        except OSError as exc:
            _log("update_self_spawn_failed", error=exc)

    def _handle_webview_open(
        self, data: Dict[str, Any], params: Dict[str, Any]
    ) -> None:
        """Switch the kiosk into a windowed Chromium with chrome
        visible (address bar + tabs) so an operator on VNC can browse.
        Optional `url` field jumps straight to that page; without it
        Chromium opens to about:blank and the operator types in the
        address bar via VNC."""
        url = (params.get("url") or data.get("url") or "").strip() or None
        _log("webview_open_command", url=url or "")
        # Stop any audio companion first - the operator's expectation
        # when "open URL" is clicked is a clean web session, not
        # background music continuing to play.
        self._set_companion_state([], repeat=False, mute_visual=False)
        # A web page replaces the kiosk page, so no creature is drawn:
        # its sounds stop too.
        self.sprite_sound.stop_all("webview")
        self.playback_state = "webview"
        self.current_video = ""
        self.current_slideshow = []
        self.current_sync = None
        self.current_video_sync = None
        self.current_playlist_name = ""
        self.current_playlist_id = ""
        self.slideshow_started_at = None
        BROWSER_EVENT_STATE.clear_slideshow_index()
        BROWSER_EVENT_STATE.set_paused(False)
        self.renderer.set_browser_mode("webview", url)
        BROWSER_EVENT_STATE.wakeup.set()

    def _handle_webview_close(
        self, data: Dict[str, Any], params: Dict[str, Any]
    ) -> None:  # pylint: disable=unused-argument
        """Return from webview mode to the kiosk renderer. Playback
        does not auto-resume - the operator picks the next thing to
        play from the manager. Same shape as `_handle_stop` for the
        post-mode state."""
        _log("webview_close_command")
        self.playback_state = "stopped"
        self.current_video = ""
        self.current_slideshow = []
        self.current_sync = None
        self.current_video_sync = None
        self.renderer.set_browser_mode("kiosk", None)
        # Once the kiosk renderer is back up, show idle so the screen
        # has something to display rather than a blank page.
        self.renderer.ensure_idle(self._get_idle_media())
        BROWSER_EVENT_STATE.wakeup.set()

    @staticmethod
    def _extract_sprite_entity(index: int, raw: Any) -> Optional[Dict[str, Any]]:
        """Return one normalized sprite entity, or None if it is malformed.

        Entity failures are ISOLATED: the reason is logged as
        `sprite_entity_invalid` and only this entity is dropped, so one bad
        creature never takes the whole show down with it. The per-field
        rules are exactly the single-sprite validator's, plus the optional
        sprite-sheet `anim` block on the image kind."""

        def _bad(reason: str, **fields: Any) -> None:
            _log("sprite_entity_invalid", index=index, reason=reason, **fields)

        if not isinstance(raw, dict):
            _bad("entity_not_object")
            return None

        entity_id = raw.get("id")
        if not isinstance(entity_id, str) or not entity_id.strip():
            _bad("entity_id", id=str(entity_id))
            return None
        entity_id = entity_id.strip()

        sprite = raw.get("sprite")
        motion = raw.get("motion")
        for name, obj in (("sprite", sprite), ("motion", motion)):
            if not isinstance(obj, dict):
                _bad(f"{name}_missing", id=entity_id)
                return None

        mode = motion.get("mode")
        if mode not in ("sweep", "pinned", "path", "script"):
            _bad("motion_mode", id=entity_id, mode=str(mode))
            return None
        # phase_s is soft in both modes: a missing / malformed phase
        # degrades to 0 (in step with the other entities) rather than
        # dropping the creature. (_finite_number rejects bool too.)
        phase_s = _finite_number(motion.get("phase_s"))
        if phase_s is None:
            phase_s = 0.0
        # flip is soft too: strict True mirrors the art independently of
        # travel (the renderer nets it against reverse); anything else
        # leaves the art as drawn.
        flip = motion.get("flip") is True
        if mode == "script":
            # A timed run of beats played once (phase_s and flip mean
            # nothing here; each beat carries its own facing).
            motion_payload = PiFrameClient._extract_sprite_script(entity_id, motion, _bad)
            if motion_payload is None:
                return None
        elif mode == "pinned":
            # Anchored at a fixed world point - no sweep, no bob, frames
            # still stepping on the shared clock. The x/y anchors locate
            # the sprite's CENTER as world fractions; soft fields, mid-world
            # when missing, clamped so junk can't fling it into the void.
            x_frac = _finite_number(motion.get("x_frac"))
            y_frac = _finite_number(motion.get("y_frac"))
            motion_payload: Dict[str, Any] = {
                "mode": "pinned",
                "x_frac": min(1.0, max(0.0, 0.5 if x_frac is None else x_frac)),
                "y_frac": min(1.0, max(0.0, 0.5 if y_frac is None else y_frac)),
                "phase_s": phase_s,
                "flip": flip,
            }
        elif mode == "path":
            # A freehand ROUTE: the sprite's CENTER walks a polyline of
            # world fractions, one lap every sweep_s, wrapping from the
            # last point back to the first. Individual points are soft
            # (an unusable pair drops, a wild one clamps into the world),
            # but a route left with fewer than two points has no line to
            # walk at all - that drops the entity, in isolation like every
            # other per-entity failure.
            raw_points = motion.get("points")
            raw_points = raw_points if isinstance(raw_points, (list, tuple)) else ()
            points: List[List[float]] = []
            for point in raw_points:
                if not isinstance(point, (list, tuple)) or len(point) != 2:
                    continue
                px = _finite_number(point[0])
                py = _finite_number(point[1])
                if px is None or py is None:
                    continue
                points.append([min(1.0, max(0.0, px)), min(1.0, max(0.0, py))])
            if len(points) < 2:
                _bad("motion_path", id=entity_id)
                return None
            sweep_s = _finite_number(motion.get("sweep_s"))
            if sweep_s is None or sweep_s <= 0:
                _bad("motion_periods", id=entity_id)
                return None
            motion_payload = {
                "mode": "path",
                "points": points,
                "sweep_s": sweep_s,
                "phase_s": phase_s,
                # Soft like the sweep branch: anything but strict True
                # walks the route forwards.
                "reverse": motion.get("reverse") is True,
                "flip": flip,
            }
        else:
            sweep_s = _finite_number(motion.get("sweep_s"))
            y_period_s = _finite_number(motion.get("y_period_s"))
            if sweep_s is None or sweep_s <= 0 or y_period_s is None or y_period_s <= 0:
                _bad("motion_periods", id=entity_id)
                return None
            # y_amp_frac is soft: a missing / malformed amplitude degrades
            # to a flat sweep.
            y_amp_frac = _finite_number(motion.get("y_amp_frac"))
            if y_amp_frac is None:
                y_amp_frac = 0.0
            # reverse is soft too: strict True flips the sweep right-to-left
            # (and mirrors the art); anything else swims forward.
            reverse = motion.get("reverse") is True
            motion_payload = {
                "mode": "sweep",
                "sweep_s": sweep_s,
                "y_period_s": y_period_s,
                "y_amp_frac": y_amp_frac,
                "phase_s": phase_s,
                "reverse": reverse,
                "flip": flip,
            }

        sprite_payload = PiFrameClient._extract_sprite_payload(entity_id, sprite, _bad)
        if sprite_payload is None:
            return None

        entity_payload: Dict[str, Any] = {
            "id": entity_id,
            "sprite": sprite_payload,
            "motion": motion_payload,
        }
        # A guest carries its own end: `until` is the wall-clock time
        # (epoch seconds) after which the kiosk no longer draws it, so a
        # take-off that never arrives can't leave it crossing forever.
        # Soft like phase_s: anything but a finite number > 0 is left off
        # and the entity simply has no end of its own.
        until = _finite_number(raw.get("until"))
        if until is not None and until > 0:
            entity_payload["until"] = until
        # How it comes in and goes out (a flyover card fading or sliding).
        # All or nothing: one bad key leaves the entity drawn exactly as
        # without it, never with half a transition. A scripted creature
        # has none: its beats are its whole way in and out.
        fx = _sprite_fx(raw.get("fx")) if mode != "script" else None
        if fx is not None:
            entity_payload["fx"] = fx
        # A scripted creature's timed sounds (SpriteSound plays them; the
        # sprite_show handler takes them off before the page gets the
        # cast). Any other creature has none.
        if mode == "script":
            cues = PiFrameClient._extract_sprite_cues(entity_id, raw.get("cues"))
            if cues:
                entity_payload["cues"] = cues
            # Its tricks on the picture: unlike cues, these stay on the
            # entity, since the page owns the picture and plays them.
            tricks = PiFrameClient._extract_sprite_tricks(entity_id, raw.get("tricks"))
            if tricks:
                entity_payload["tricks"] = tricks
        return entity_payload

    @staticmethod
    def _extract_sprite_payload(
        entity_id: str, sprite: Dict[str, Any], _bad: Callable[..., None]
    ) -> Optional[Dict[str, Any]]:
        """Return one normalized sprite (`circle` or `image`, with an image's
        optional `anim`), or None after `_bad(reason, ...)` when it is
        malformed. An entity's own sprite and each beat of a scripted
        creature go through these same checks."""

        # Two sprite kinds. `circle` is the built-in primitive (one size,
        # one color); `image` paints a media file (transparent PNGs from
        # <nas>/_mural/sprites/) with independent world w/h. The stored
        # image payload carries both the normalized NAS path (`url`, for
        # logging / debugging, mirroring current_video) and the ready-to-use
        # browser `src`, built the same way playlist items are.
        kind = sprite.get("kind")
        if kind == "circle":
            size = _finite_number(sprite.get("size"))
            if size is None or size <= 0:
                _bad("sprite_size", id=entity_id)
                return None
            color = sprite.get("color")
            if not _is_hex_color(color):
                _bad("sprite_color", id=entity_id, color=str(color))
                return None
            sprite_payload: Dict[str, Any] = {
                "kind": "circle",
                "size": size,
                "color": color,
            }
        elif kind == "image" and _sprite_web_url(sprite.get("url")):
            # A web picture (SPRITE_WEB_HOSTS): `url` and `src` are the
            # address exactly as sent, and it is always a still - an `anim`
            # is ignored, never a reason to drop it.
            sprite_w = _finite_number(sprite.get("w"))
            sprite_h = _finite_number(sprite.get("h"))
            if sprite_w is None or sprite_w <= 0 or sprite_h is None or sprite_h <= 0:
                _bad("sprite_dims", id=entity_id)
                return None
            web_url = sprite["url"]
            sprite_payload = {
                "kind": "image",
                "url": web_url,
                "src": web_url,
                "w": sprite_w,
                "h": sprite_h,
            }
        elif kind == "image":
            raw_url = sprite.get("url")
            normalized_url = _normalize_media_url(raw_url) if isinstance(raw_url, str) else None
            normalized_url = normalized_url.strip() if isinstance(normalized_url, str) else ""
            if not normalized_url:
                _bad("sprite_url", id=entity_id, url=str(raw_url))
                return None
            sprite_w = _finite_number(sprite.get("w"))
            sprite_h = _finite_number(sprite.get("h"))
            if sprite_w is None or sprite_w <= 0 or sprite_h is None or sprite_h <= 0:
                _bad("sprite_dims", id=entity_id)
                return None
            try:
                src = _media_file_src(normalized_url)
            except Exception:
                # as_uri() rejects anything non-absolute (and a web URL is
                # not a local file); better to drop the entity than ship
                # the kiosk a background-image it can never fetch.
                _bad("sprite_url_unusable", id=entity_id, url=normalized_url)
                return None
            sprite_payload = {
                "kind": "image",
                "url": normalized_url,
                "src": src,
                "w": sprite_w,
                "h": sprite_h,
            }
            # Optional sprite-sheet animation. The url then points at a
            # SHEET of `frames` equal cells, `cols` to a row (all in one
            # row without cols), and w/h are the world dimensions of ONE
            # cell; `seq`, when present, names the cell for each tick.
            # anim is optional, but a PRESENT-and-broken anim invalidates
            # the entity: silently painting the whole sheet in a one-frame
            # box would look like a rendering bug, not a dropped creature.
            anim = sprite.get("anim")
            if anim is not None:
                if not isinstance(anim, dict):
                    _bad("anim_not_object", id=entity_id)
                    return None
                frames = anim.get("frames")
                if (
                    isinstance(frames, bool)
                    or not isinstance(frames, int)
                    or frames < SPRITE_ANIM_MIN_FRAMES
                ):
                    _bad("anim_frames", id=entity_id, frames=str(frames))
                    return None
                fps = _finite_number(anim.get("fps"))
                if fps is None or fps < SPRITE_ANIM_MIN_FPS or fps > SPRITE_ANIM_MAX_FPS:
                    _bad("anim_fps", id=entity_id, fps=str(anim.get("fps")))
                    return None
                cols = anim.get("cols", frames)
                if isinstance(cols, bool) or not isinstance(cols, int) or not 1 <= cols <= frames:
                    _bad("anim_cols", id=entity_id, cols=str(cols))
                    return None
                seq = anim.get("seq")
                if seq is not None and (
                    not isinstance(seq, list)
                    or len(seq) < 2
                    or any(
                        isinstance(i, bool) or not isinstance(i, int) or not 0 <= i < frames
                        for i in seq
                    )
                ):
                    _bad("anim_seq", id=entity_id)
                    return None
                sprite_payload["anim"] = {"frames": int(frames), "fps": fps}
                if cols != frames:
                    sprite_payload["anim"]["cols"] = int(cols)
                if seq is not None:
                    sprite_payload["anim"]["seq"] = [int(i) for i in seq]
        else:
            _bad("sprite_kind", id=entity_id, kind=str(kind))
            return None
        return sprite_payload

    @staticmethod
    def _extract_sprite_script(
        entity_id: str, motion: Dict[str, Any], _bad: Callable[..., None]
    ) -> Optional[Dict[str, Any]]:
        """Return a scripted creature's motion, or None after `_bad(...)`.

        `segments` is 1 to SPRITE_SCRIPT_MAX_SEGMENTS beats in time order,
        each {t0, t1: epoch seconds (t1 > t0, t0 never before the beat
        before's t1; a gap is allowed), from, to: [x, y] world fractions of
        the sprite's center within SPRITE_SCRIPT_MIN_FRAC..MAX_FRAC, flip,
        loop: booleans (only strict True counts), sprite: an image sprite
        with the same checks as an entity's own}, at most
        SPRITE_SCRIPT_MAX_URLS different pictures. Anything else wrong drops
        the whole entity; other keys are not passed on."""
        raw_segments = motion.get("segments")
        if not isinstance(raw_segments, list) or not 1 <= len(raw_segments) <= SPRITE_SCRIPT_MAX_SEGMENTS:
            count = len(raw_segments) if isinstance(raw_segments, list) else None
            _bad("script_segments", id=entity_id, count=count)
            return None
        segments: List[Dict[str, Any]] = []
        srcs = set()
        last_t1: Optional[float] = None
        for k, seg in enumerate(raw_segments):
            if not isinstance(seg, dict):
                _bad("script_segment", id=entity_id, segment=k)
                return None
            t0 = _finite_number(seg.get("t0"))
            t1 = _finite_number(seg.get("t1"))
            if t0 is None or t1 is None or t1 <= t0 or (last_t1 is not None and t0 < last_t1):
                _bad("script_times", id=entity_id, segment=k)
                return None
            ends: List[List[float]] = []
            for key in ("from", "to"):
                point = seg.get(key)
                xy = (
                    [_finite_number(point[0]), _finite_number(point[1])]
                    if isinstance(point, (list, tuple)) and len(point) == 2
                    else [None, None]
                )
                if any(
                    v is None or not SPRITE_SCRIPT_MIN_FRAC <= v <= SPRITE_SCRIPT_MAX_FRAC for v in xy
                ):
                    _bad("script_point", id=entity_id, segment=k, end=key)
                    return None
                ends.append(xy)
            sprite = seg.get("sprite")
            if not isinstance(sprite, dict) or sprite.get("kind") != "image":
                _bad("script_sprite", id=entity_id, segment=k)
                return None
            sprite_payload = PiFrameClient._extract_sprite_payload(
                entity_id, sprite, functools.partial(_bad, segment=k)
            )
            if sprite_payload is None:
                return None
            srcs.add(sprite_payload["src"])
            if len(srcs) > SPRITE_SCRIPT_MAX_URLS:
                _bad("script_urls", id=entity_id, max=SPRITE_SCRIPT_MAX_URLS)
                return None
            segments.append({
                "t0": t0,
                "t1": t1,
                "from": ends[0],
                "to": ends[1],
                "flip": seg.get("flip") is True,
                "loop": seg.get("loop") is True,
                "sprite": sprite_payload,
            })
            last_t1 = t1
        return {"mode": "script", "segments": segments}

    @staticmethod
    def _extract_sprite_cues(entity_id: str, raw: Any) -> List[Dict[str, Any]]:
        """Return a scripted creature's sound cues, [{t, url, gain}].

        Each cue is {t: epoch seconds on the segments' clock, url: a `.wav`
        under the media root (_sprite_cue_path), gain: an amplitude factor,
        1 when left out, held within 0..SPRITE_CUE_MAX_GAIN}. A bad cue is
        dropped alone (`sprite_cue_invalid`), never the entity; past
        SPRITE_CUES_MAX only the first ones are kept; other keys are not
        passed on."""
        if raw is None:
            return []
        if not isinstance(raw, list):
            _log("sprite_cue_invalid", id=entity_id, reason="cues_not_list")
            return []
        if len(raw) > SPRITE_CUES_MAX:
            _log("sprite_cue_invalid", id=entity_id, reason="cues_too_many", count=len(raw), max=SPRITE_CUES_MAX)
            raw = raw[:SPRITE_CUES_MAX]
        cues: List[Dict[str, Any]] = []
        for k, cue in enumerate(raw):
            reason = None
            if not isinstance(cue, dict):
                reason = "cue_not_object"
            else:
                t = _finite_number(cue.get("t"))
                url = _sprite_cue_path(cue.get("url"))
                gain = _finite_number(cue["gain"]) if "gain" in cue else 1.0
                if t is None:
                    reason = "cue_t"
                elif url is None:
                    reason = "cue_url"
                elif gain is None:
                    reason = "cue_gain"
            if reason is not None:
                _log("sprite_cue_invalid", id=entity_id, cue=k, reason=reason)
                continue
            cues.append({"t": t, "url": url, "gain": min(SPRITE_CUE_MAX_GAIN, max(0.0, gain))})
        return cues

    @staticmethod
    def _extract_sprite_tricks(entity_id: str, raw: Any) -> List[Dict[str, Any]]:
        """Return a scripted creature's tricks, [{t, kind, ...its fields}].

        Each trick is {t: epoch seconds on the segments' clock, kind: one of
        SPRITE_TRICK_KINDS, hold: seconds from t, within the kind's
        SPRITE_TRICK_HOLD_S range} plus its kind's own fields: `tilt` deg
        (clockwise when more than 0, within +-SPRITE_TRICK_MAX_DEG, never
        0); `shake` amount (percent of the screen's width, within
        SPRITE_TRICK_SHAKE_AMOUNT); `suck` x, y; `paint` x, y, color
        ("#rrggbb", passed on lowercase), size; `crack` x, y, size; `signal`
        look (one of SPRITE_TRICK_SIGNAL_LOOKS, "black" when left out). x and y
        are shares of the screen (0 to 1); a left-out size takes its kind's
        default from SPRITE_TRICK_SIZE. A bad trick is dropped alone
        (`sprite_trick_invalid`), never the entity; past SPRITE_TRICKS_MAX
        only the first ones are kept; other keys are not passed on."""
        if raw is None:
            return []
        if not isinstance(raw, list):
            _log("sprite_trick_invalid", id=entity_id, reason="tricks_not_list")
            return []
        if len(raw) > SPRITE_TRICKS_MAX:
            _log("sprite_trick_invalid", id=entity_id, reason="tricks_too_many", count=len(raw), max=SPRITE_TRICKS_MAX)
            raw = raw[:SPRITE_TRICKS_MAX]
        tricks: List[Dict[str, Any]] = []
        for k, trick in enumerate(raw):
            reason = "trick_not_object"
            kept = None
            if isinstance(trick, dict):
                reason, kept = PiFrameClient._check_sprite_trick(trick)
            if reason is not None:
                _log("sprite_trick_invalid", id=entity_id, trick=k, reason=reason)
                continue
            tricks.append(kept)
        return tricks

    @staticmethod
    def _check_sprite_trick(trick: Dict[str, Any]) -> Tuple[Optional[str], Optional[Dict[str, Any]]]:
        """Return (None, the trick as passed on) or (the reason it is bad, None)."""
        t = _finite_number(trick.get("t"))
        kind = trick.get("kind")
        if t is None:
            return "trick_t", None
        if not isinstance(kind, str) or kind not in SPRITE_TRICK_KINDS:
            return "trick_kind", None
        out: Dict[str, Any] = {"t": t, "kind": kind}
        if kind == "tilt":
            deg = _finite_number(trick.get("deg"))
            if deg is None or deg == 0 or abs(deg) > SPRITE_TRICK_MAX_DEG:
                return "trick_deg", None
            out["deg"] = deg
        elif kind == "shake":
            amount = _finite_number(trick.get("amount"))
            low, high = SPRITE_TRICK_SHAKE_AMOUNT
            if amount is None or not low <= amount <= high:
                return "trick_amount", None
            out["amount"] = amount
        if kind in ("suck", "paint", "crack"):
            for axis in ("x", "y"):
                value = _finite_number(trick.get(axis))
                if value is None or not 0.0 <= value <= 1.0:
                    return "trick_" + axis, None
                out[axis] = value
        if kind == "paint":
            color = trick.get("color")
            if not isinstance(color, str) or not re.fullmatch(r"#[0-9a-fA-F]{6}", color):
                return "trick_color", None
            out["color"] = color.lower()
        if kind == "signal":
            look = trick.get("look", "black")
            if not isinstance(look, str) or look not in SPRITE_TRICK_SIGNAL_LOOKS:
                return "trick_look", None
            out["look"] = look
        if kind in SPRITE_TRICK_SIZE:
            low, high, default = SPRITE_TRICK_SIZE[kind]
            size = _finite_number(trick["size"]) if "size" in trick else default
            if size is None or not low <= size <= high:
                return "trick_size", None
            out["size"] = size
        hold = _finite_number(trick.get("hold"))
        low, high = SPRITE_TRICK_HOLD_S[kind]
        if hold is None or not low <= hold <= high:
            return "trick_hold", None
        out["hold"] = hold
        return None, out

    @classmethod
    def _extract_sprite_show(cls, params: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        """Return a shape-valid multi-entity sprite descriptor or None.

        Mirrors _extract_video_sync's defensive style: every field is
        validated and a malformed set logs `sprite_show_invalid` with the
        precise reason, so a half-configured overlay never reaches the
        renderer. All lengths are WORLD units (master-video pixels); the
        kiosk maps them to screen pixels itself, per frame.

        Envelope (world / window / epoch / latency_ms) is all-or-nothing:
        it is what makes any entity placeable, so a broken one drops the
        command. The entity list is per-item tolerant - each entity is
        validated on its own and a bad one is dropped with a
        `sprite_entity_invalid` log; only a list with ZERO survivors fails
        the command."""
        world = params.get("world")
        window = params.get("window")
        for name, obj in (("world", world), ("window", window)):
            if not isinstance(obj, dict):
                _log("sprite_show_invalid", reason=f"{name}_missing")
                return None

        world_w = _finite_number(world.get("w"))
        world_h = _finite_number(world.get("h"))
        if world_w is None or world_w <= 0 or world_h is None or world_h <= 0:
            _log("sprite_show_invalid", reason="world_dims")
            return None

        win_x = _finite_number(window.get("x"))
        win_y = _finite_number(window.get("y"))
        win_w = _finite_number(window.get("w"))
        win_h = _finite_number(window.get("h"))
        if win_x is None or win_y is None:
            _log("sprite_show_invalid", reason="window_origin")
            return None
        if win_w is None or win_w <= 0 or win_h is None or win_h <= 0:
            _log("sprite_show_invalid", reason="window_dims")
            return None

        raw_entities = params.get("entities")
        if not isinstance(raw_entities, list) or not raw_entities:
            _log("sprite_show_invalid", reason="entities_missing")
            return None
        if len(raw_entities) > SPRITE_MAX_ENTITIES:
            # Over the frozen wire's cap: a server bug, not a partial show.
            # Rejecting keeps whatever is already on screen instead of
            # silently painting an arbitrary subset.
            _log(
                "sprite_show_invalid",
                reason="entities_too_many",
                count=len(raw_entities),
                max=SPRITE_MAX_ENTITIES,
            )
            return None

        entities: List[Dict[str, Any]] = []
        seen_ids = set()
        for index, raw_entity in enumerate(raw_entities):
            entity = cls._extract_sprite_entity(index, raw_entity)
            if entity is None:
                continue
            if entity["id"] in seen_ids:
                # The kiosk pools its divs BY id, so two entities sharing
                # one id would fight over a single box. Keep the first.
                _log(
                    "sprite_entity_invalid",
                    index=index,
                    reason="entity_id_duplicate",
                    id=entity["id"],
                )
                continue
            seen_ids.add(entity["id"])
            entities.append(entity)
        if not entities:
            _log("sprite_show_invalid", reason="entities_all_invalid")
            return None

        # epoch is informational - the motion is pure mod(t) against the
        # wall clock - so a missing/odd value defaults instead of failing.
        epoch = _finite_number(params.get("epoch"))

        # latency_ms is a soft field, exactly like the sync_video path's:
        # a missing / bool / non-finite value degrades to 0 (no
        # compensation) rather than dropping the overlay. A POSITIVE value
        # makes this screen render the sprites FURTHER ALONG their paths,
        # compensating a display that presents late.
        # (_finite_number rejects bool as well as junk, so both land on 0.)
        latency_ms = _finite_number(params.get("latency_ms"))
        if latency_ms is None:
            latency_ms = 0.0

        return {
            "epoch": epoch if epoch is not None else 0.0,
            "latency_ms": latency_ms,
            "world": {"w": world_w, "h": world_h},
            "window": {"x": win_x, "y": win_y, "w": win_w, "h": win_h},
            "entities": entities,
        }

    def _handle_sprite_show(
        self, data: Dict[str, Any], params: Dict[str, Any]
    ) -> None:  # pylint: disable=unused-argument
        """Mural Road B: clock-driven sprites painted OVER the current
        content instead of replacing it.

        This screen knows the shared world size, its own window rect in
        that world, and a parametric motion PER ENTITY; it derives every
        entity's world position from the NTP wall clock on every animation
        frame and draws each only where it intersects its own window. Zero
        runtime coordination between screens - same architecture as the
        clock-synced slideshow.

        Pure overlay: playback_state, current_video, current_slideshow,
        current_sync and current_video_sync are all deliberately left
        untouched, so whatever is playing keeps playing and the server's
        schedule / companion guards see no change."""
        payload = self._extract_sprite_show(params if isinstance(params, dict) else {})
        if payload is None:
            # _extract_sprite_show already logged sprite_show_invalid (and
            # any per-entity sprite_entity_invalid) with the precise
            # reason; leave the screen exactly as it was.
            return
        # One compact per-entity summary rather than a field explosion:
        # "e0:circle #ffc03c" / "e1:image fish.png 8f@12fps".
        summary = []
        for entity in payload["entities"]:
            box = entity["sprite"]
            if box["kind"] == "image":
                anim = box.get("anim")
                tail = f" {anim['frames']}f@{anim['fps']:g}fps" if anim else ""
                if anim and "cols" in anim:
                    tail += f" {anim['cols']}cols"
                if anim and "seq" in anim:
                    tail += f" {len(anim['seq'])}ticks"
                summary.append(
                    f"{entity['id']}:image {Path(box['url']).name} "
                    f"{box['w']:.0f}x{box['h']:.0f}{tail}"
                )
            else:
                summary.append(
                    f"{entity['id']}:circle {box['color']} {box['size']:.0f}"
                )
        _log(
            "sprite_show_command",
            world=f"{payload['world']['w']:.0f}x{payload['world']['h']:.0f}",
            window=(
                f"{payload['window']['x']:.0f},{payload['window']['y']:.0f} "
                f"{payload['window']['w']:.0f}x{payload['window']['h']:.0f}"
            ),
            entities=len(payload["entities"]),
            sprites="; ".join(summary),
            latency_ms=payload["latency_ms"],
        )
        # A scripted creature's sounds are played here, never by the page:
        # taken off the cast before it is written.
        cues = []
        for entity in payload["entities"]:
            for cue in entity.pop("cues", ()):
                cues.append({"id": entity["id"], "until": entity.get("until"), **cue})
        self.renderer.set_sprite(payload)
        self.sprite_sound.update(cues, payload["latency_ms"])

    def _handle_sprite_stop(
        self, data: Dict[str, Any], params: Dict[str, Any]
    ) -> None:  # pylint: disable=unused-argument
        """Clear the sprite overlay (and its sounds). Content underneath is
        untouched."""
        _log("sprite_stop_command")
        self.renderer.set_sprite(None)
        self.sprite_sound.stop_all("sprite_stop")

    def _handle_time_pong(
        self, data: Dict[str, Any], params: Dict[str, Any]
    ) -> None:
        """Reply to our own time_ping (see _clock_ping_loop). Feeds the
        estimator the companion discipline loop and the status
        heartbeat both read. Malformed fields drop silently - an old
        server that never sends this just leaves the estimate at its
        last value (offset 0 before the first good sample)."""
        t0 = params.get("t0", data.get("t0"))
        server_time = params.get("server_time", data.get("server_time"))
        try:
            t0 = float(t0)
            server_time = float(server_time)
        except (TypeError, ValueError):
            return
        self.clock.add_sample(t0, server_time, time.time())

    def _handle_audio_sync_latency(
        self, data: Dict[str, Any], params: Dict[str, Any]
    ) -> None:
        """Live per-surface audio-delay change for the loaded companion
        session - updates in place, no reload (mirrors the same-session
        guard's own latency-only path in MpvCompanion.load)."""
        latency_raw = params.get("latency_ms", data.get("latency_ms"))
        try:
            latency_ms = int(round(float(latency_raw)))
        except (TypeError, ValueError, OverflowError):
            _log("audio_sync_latency_ignored", reason="latency")
            return
        self.companion_mpv.set_latency(latency_ms)

    def on_close(self, ws, close_status_code, close_msg) -> None:  # pylint: disable=unused-argument
        """Manager connection lost. Keep playing.

        Whatever is on screen stays there with a "Server disconnected"
        banner over it. Slides come from the NAS mount and clock-slot
        sync keys off wall-clock time, so a frame needs nothing from the
        manager to keep flipping in step with its neighbours. Until
        2026-09-21 this dropped to the idle page instead - which meant
        every manager restart, crash or network blip blanked the whole
        fleet, and since the manager does not replay manual plays on
        reconnect, the screens stayed blank until someone noticed.

        The playback bookkeeping is deliberately left intact: the next
        heartbeat after reconnect reports the slideshow that is still
        genuinely running. Only when the renderer itself is gone (cage
        died) do we fall back to idle and clear state, so the manager
        never sees PLAYING against a dead screen."""
        _log("websocket_closed", code=close_status_code, message=close_msg)
        self.ws_connection = None
        self._stop_status_updates()
        if not self.renderer.is_running:
            self.renderer.show_idle(self._get_idle_media())
            self.current_video = ""
            self.current_slideshow = []
            self.current_sync = None
            self.current_video_sync = None
            self.current_playlist_name = ""
            self.current_playlist_id = ""
            self.playback_state = "stopped"
            self.slideshow_started_at = None
            BROWSER_EVENT_STATE.clear_slideshow_index()
            BROWSER_EVENT_STATE.set_paused(False)
        self.renderer.set_banner("Server disconnected", level="error")

    def on_error(self, ws, error: Exception) -> None:  # pylint: disable=unused-argument
        _log("websocket_error", error=error)

    def shutdown(self) -> None:
        self.renderer.shutdown()
        try:
            self.sprite_sound.shutdown()
        except Exception:
            pass
        try:
            self.companion_mpv.shutdown()
        except Exception:
            pass
        self._stop_status_updates()
        self._stop_browser_event_server()

    @staticmethod
    def _get_idle_media() -> str:
        idle_media = os.environ.get(IDLE_MEDIA_ENV) or _default_idle_media()
        return _normalize_media_url(idle_media) or idle_media

    def _send_render_command(self, action: Optional[str] = None) -> None:
        """Notify manager of the exact render command used for playback."""
        if not self.ws_connection or not self.renderer.last_command:
            return
        try:
            payload = {
                "type": "render_command",
                "cmd": "render_command",
                "command": self.renderer.last_command,
                "action": action or "update",
            }
            self.ws_connection.send(json.dumps(payload))
        except Exception:
            pass

    def _start_status_updates(self) -> None:
        if self.status_thread and self.status_thread.is_alive():
            return
        self._start_browser_event_server()
        self.status_running = True
        self.status_thread = threading.Thread(target=self._status_loop, daemon=True)
        self.status_thread.start()
        self.clock_ping_thread = threading.Thread(
            target=self._clock_ping_loop, daemon=True, name="clock-ping"
        )
        self.clock_ping_thread.start()

    def _stop_status_updates(self) -> None:
        self.status_running = False
        # Kick the loop out of its wakeup.wait() instead of letting it
        # idle for up to STATUS_UPDATE_INTERVAL seconds.
        BROWSER_EVENT_STATE.wakeup.set()
        if self.status_thread and self.status_thread.is_alive():
            self.status_thread.join(timeout=2.0)
        self.status_thread = None
        if self.clock_ping_thread and self.clock_ping_thread.is_alive():
            self.clock_ping_thread.join(timeout=2.0)
        self.clock_ping_thread = None

    def _clock_ping_loop(self) -> None:
        """Periodic time_ping so ClockSync keeps a live offset estimate.
        Faster cadence while a synced companion session is loaded
        (tighter discipline needs a fresher estimate); slower otherwise
        just to keep it warm. Only sends while connected - on_close
        already drops self.ws_connection to None on disconnect."""
        # Re-checks the cadence every 0.25s (rather than sleeping a whole
        # interval) so the first ping goes out right away and a synced
        # load switches to the fast cadence immediately, not up to
        # CLOCK_IDLE_PING_S later.
        last_ping = 0.0
        while self.status_running:
            interval = (
                audio_sync.CLOCK_PING_S
                if self.companion_mpv.is_synced()
                else audio_sync.CLOCK_IDLE_PING_S
            )
            if self.ws_connection and time.monotonic() - last_ping >= interval:
                last_ping = time.monotonic()
                try:
                    self.ws_connection.send(json.dumps({"type": "time_ping", "t0": time.time()}))
                except Exception:
                    pass
            time.sleep(0.25)

    def _start_browser_event_server(self) -> None:
        if getattr(self, "browser_event_server", None) is not None:
            return
        try:
            server = HTTPServer((BROWSER_EVENT_HOST, BROWSER_EVENT_PORT), _BrowserEventHandler)
        except OSError as exc:
            _log("browser_event_server_bind_failed", error=str(exc), port=BROWSER_EVENT_PORT)
            self.browser_event_server = None
            self.browser_event_thread = None
            return
        self.browser_event_server = server
        self.browser_event_thread = threading.Thread(
            target=server.serve_forever, daemon=True, name="browser-event-server"
        )
        self.browser_event_thread.start()
        _log("browser_event_server_started", host=BROWSER_EVENT_HOST, port=BROWSER_EVENT_PORT)

    def _stop_browser_event_server(self) -> None:
        server = getattr(self, "browser_event_server", None)
        if server is not None:
            try:
                server.shutdown()
            except Exception:
                pass
            try:
                server.server_close()
            except Exception:
                pass
        self.browser_event_server = None
        thread = getattr(self, "browser_event_thread", None)
        if thread and thread.is_alive():
            thread.join(timeout=2.0)
        self.browser_event_thread = None

    def _status_loop(self) -> None:
        # Periodic counter for the Chromium sink-input volume reassertion
        # below. Every ~30s in kiosk mode we force the per-stream volume
        # back to 100% to catch drift from any source (PipeWire
        # stream-restore picking up a stale value at session start,
        # media keys forwarded over VNC, manual pactl, etc). The user-
        # visible volume control is <video>.volume from the renderer
        # state file; the sink-input shouldn't be doing any attenuation.
        sink_input_pin_counter = 0
        while self.status_running:
            # Wake on either the periodic tick OR an explicit event from
            # the browser (pause toggle, slide change). Lets state changes
            # land on the manager within ~one network round-trip instead
            # of waiting up to STATUS_UPDATE_INTERVAL seconds.
            BROWSER_EVENT_STATE.wakeup.wait(timeout=STATUS_UPDATE_INTERVAL)
            BROWSER_EVENT_STATE.wakeup.clear()
            # Never blocks: starts a timed read at most every
            # NAS_CHECK_INTERVAL seconds (see NasWatch).
            self.nas_watch.poll()
            if not self.status_running or not self.ws_connection:
                continue
            # Reassert kiosk Chromium's sink-input volume to 100% every
            # ~30 seconds (15 ticks * 2s). Skipped in webview mode where
            # the sink-input IS the operator's volume control. Best-effort
            # via pactl; silent no-op if no Chromium sink-input exists
            # yet (e.g. idle screen with no audio).
            sink_input_pin_counter += 1
            if sink_input_pin_counter >= 15:
                sink_input_pin_counter = 0
                if self.playback_state != "webview":
                    try:
                        _set_chromium_sink_input_volume(100)
                    except Exception:
                        pass
            # Pick up an update marker dropped by update.sh while we're
            # running. The boot path already reads + consumes the file
            # in __init__, but the noop case (before==after) doesn't
            # restart the service, so the only way the marker reaches
            # the server is for the running process to notice it.
            if self.last_update is None:
                marker = _read_and_consume_last_update()
                if marker is not None:
                    self.last_update = marker
            # If the browser reports paused, surface that to the manager
            # while leaving the underlying media kind in self.playback_state
            # untouched. Stopped state is never overridden (a paused flag
            # left over from a prior slideshow shouldn't mask "stopped").
            # audio_playing belongs in the pause-eligible set too -
            # without it, the orchestrator's tile flips back to
            # "playing" on the next heartbeat tick (~2-3s) even when
            # the browser is genuinely paused.
            reported_paused = BROWSER_EVENT_STATE.is_paused()
            effective_state = (
                "paused"
                if reported_paused and self.playback_state in ("playing", "slideshow", "audio_playing")
                else self.playback_state
            )
            # Pull current audio level from the renderer. The Pi tracks
            # _last_volume / _last_mute on every set_volume / set_muted
            # call; surfacing them in the heartbeat lets the
            # orchestrator persist + display real values across page
            # refreshes (without these the UI shows default 100% / 50%
            # for the 0-2s window after a refresh).
            try:
                renderer_volume = float(self.renderer._last_volume)
            except Exception:
                renderer_volume = None
            try:
                renderer_muted = bool(self.renderer._last_mute)
            except Exception:
                renderer_muted = None
            status: Dict[str, Any] = {
                "current_video": self.current_video,
                "current_slideshow": self.current_slideshow,
                "current_playlist": self.current_playlist_name,
                "current_playlist_id": self.current_playlist_id,
                "playback_state": effective_state,
                "browser_mode": self.renderer.browser_mode,
                "webview_url": self.renderer.webview_url,
                "shuffle": self.current_shuffle,
                "volume": renderer_volume,
                "muted": renderer_muted,
                "slideshow_active": self.renderer.slideshow_active,
                "last_render_cmd": self.renderer.last_command or None,
                # Manager UI projects the current slide locally from these
                # two fields: index = floor((now - started_at) / interval) % length
                "slideshow_started_at": (
                    int(self.slideshow_started_at * 1000)
                    if self.slideshow_started_at is not None
                    else None
                ),
                "current_interval": self.current_interval if self.current_interval > 0 else None,
                # Authoritative index reported by the browser via the local
                # event server; manager UI prefers this over its own
                # time-based projection. None when browser hasn't pushed
                # yet (older kiosk template, or no slideshow active).
                "slideshow_index": BROWSER_EVENT_STATE.slideshow_index(),
                "client_version": self.client_version,
                # What this client can do (see CLIENT_FEATURES).
                "features": list(CLIENT_FEATURES),
                "last_update": self.last_update,
                # Bundle-curated visualizer preset names so the
                # orchestrator can populate a per-playlist picker.
                # Static across the lifetime of this client; cheap to
                # ship every heartbeat (small list).
                "visualizer_presets": list(AUDIO_VISUALIZER_PRESETS),
                # This kiosk reads sprite sheets: the manager sends it the
                # grid and play order instead of the old one-row strip.
                "sprite_sheets": SPRITE_SHEETS,
                # And draws up to this many creatures (the manager sends
                # one that doesn't say at most 16).
                "sprite_entities": SPRITE_MAX_ENTITIES,
                # And shows sprite images from SPRITE_WEB_HOSTS over https.
                "sprite_web": SPRITE_WEB,
                # And stops drawing an entity once its `until` has passed.
                "sprite_until": SPRITE_UNTIL,
                # And plays an entity's fx (fading or sliding in and out).
                "sprite_fx": SPRITE_FX,
                # And plays a scripted creature (motion mode "script").
                "sprite_script": SPRITE_SCRIPT,
                # And plays a scripted creature's sound cues (while paplay
                # and pacat are installed).
                "sprite_sound": SPRITE_SOUND if self.sprite_sound.available else 0,
                # And plays a scripted creature's tricks on the picture
                # (the page does: a tilt knocks the picture crooked).
                "sprite_tricks": SPRITE_TRICKS,
                # What videos this screen plays: the manager doesn't send
                # it the ones it can't (see VIDEO_PLAYABLE_EXTENSIONS).
                "video_support": _video_support(),
                # None when no synced companion session is loaded, else
                # the live discipline snapshot (session/err_ms/action/
                # rate/offset_ms/rtt_ms/latency_ms) - see MpvCompanion.
                "audio_sync": self.companion_mpv.sync_heartbeat(),
            }
            metrics = _collect_system_metrics()
            if metrics:
                status["system_metrics"] = metrics
                status.setdefault("hardware", metrics)
            snapshot = {"type": "status_update", "status": status}
            try:
                self.ws_connection.send(json.dumps(snapshot))
            except Exception:
                pass
            else:
                # One-shot delivery: drop the marker after a successful
                # send so a second update click doesn't see this stale
                # record and resolve the new attempt against an old SHA.
                # The server stamps update_result + last_updated_at on
                # receipt, so we don't need to keep echoing it.
                if self.last_update is not None:
                    self.last_update = None


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------
def parse_args() -> ClientConfig:
    parser = argparse.ArgumentParser(description="Minimal PiFrame Client")
    parser.add_argument("--server", default=SERVER_DEFAULT, help="WebSocket server URL")
    parser.add_argument(
        "--id",
        dest="client_id",
        default=socket.gethostname(),
        help="Client ID (default: hostname)",
    )
    parser.add_argument(
        "--name", default=None, help="Client display name (default: client ID)"
    )
    parser.add_argument("--group", default="default", help="Client group name")
    args = parser.parse_args()
    return ClientConfig(
        server=args.server,
        client_id=args.client_id,
        name=args.name or args.client_id,
        group=args.group,
    )


def main() -> None:
    global _CLIENT_REF
    config = parse_args()
    client = PiFrameClient(config)
    _CLIENT_REF = client
    try:
        client.run()
    except KeyboardInterrupt:
        _log("client_stopping")
    finally:
        _CLIENT_REF = None
        client.shutdown()


if __name__ == "__main__":
    main()
