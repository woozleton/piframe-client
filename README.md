# PiFrame Client

`piframe_client.py` is the client that connects to the PiFrame Manager server (the `pfm/` side of [woozlescape](https://github.com/woozleton/woozlescape), the only manager the frames talk to) over WebSocket and renders all media through a single Chromium kiosk session running under `cage`.

This client now uses one browser-based renderer for:

- single videos
- video playlists
- image slideshows
- mixed image/video playlists
- idle fallback media

## Files

- `piframe_client.py` - WebSocket client + browser orchestrator + audio companion sidecar
- `audio_sync.py` - whole-house synced audio: verbatim mirror of woozlescape `core/audio_sync.py`'s timeline math (see [Synced companion audio](#synced-companion-audio-whole-house))
- `browser_renderer_template.py` - Chromium kiosk HTML/JS template
- `piframe_cec.py` - TV power over HDMI-CEC for Home Assistant (own unit; see [TV Power (HDMI-CEC)](#tv-power-hdmi-cec))
- `vendor/butterchurn/` - Butterchurn (MilkDrop port) + preset bundle for the audio visualizer overlay
- `vendor/h264ify/` - bundled Chromium extension that forces video sites
  off AV1 in webview mode (see [Remote Control](#remote-control-vnc))
- `update.sh` - in-place self-updater (see Self-update below)
- `tests/` - unit tests (`python -m pytest tests -q`, no Pi/mpv/network required); `test_kiosk_page.py` runs the kiosk page's script in Node (`kiosk_page_harness.js`, a fake DOM and fake timers) and is skipped where Node isn't installed
- `.gitattributes` - pins shell + Python files to LF endings
- `requirements.txt`
- `scripts/bootstrap_pi.sh`
- `scripts/piframe_firstboot.sh` - installed as `/usr/local/sbin/piframe-firstboot` + `piframe-firstboot.service`; gives a cloned or moved card its own identity (see [Cloning a frame](#cloning-a-frame-sd-image))
- `frames.conf` - known Pi board serial -> hostname (a re-flashed frame keeps its name; unlisted boards become `piclient-<MAC suffix>`)
- `scripts/piframe_netwatch.sh` - installed as `/usr/local/sbin/piframe-netwatch` + `piframe-netwatch.timer` (every minute); brings the frame back onto Wi-Fi without rebooting - see [Network self-heal](#network-self-heal)
- `scripts/asoundrc_for_hdmi.sh` - the kiosk unit's `ExecStartPre`; points ALSA at whichever HDMI port has the TV
- `scripts/test_webview.sh` - manual webview-mode test driver (see [Remote Control](#remote-control-vnc))
- `idle.jpg`, `idle.html` - idle fallback (HTML preferred when present)
- `/etc/systemd/system/piframe-client.service` (installed by bootstrap)
- `/etc/systemd/system/piframe-vnc.service` (installed by bootstrap; runs `wayvnc` against the cage Wayland session)
- `/etc/systemd/system/piframe-cec.service` + `/etc/piframe/cec.env` (installed by bootstrap; the env file is root-only and holds the MQTT login)
- `/etc/sudoers.d/020_piframe` (installed by bootstrap; passwordless `systemctl` for the three piframe units only)
- `/etc/systemd/system/mnt-nas.mount` (installed by bootstrap; the NAS share - a native mount unit, deliberately not an `/etc/fstab` line, see [OS packages](#os-packages-dont-apt-upgrade-the-frames))
- `/usr/local/sbin/piframe-wifi-migrate` + `/var/log/piframe-wifi-migrate.log` (written by bootstrap only when an imager netplan Wi-Fi profile is found; see [OS packages](#os-packages-dont-apt-upgrade-the-frames))

## How It Works

At startup, the client:

1. connects to the server over WebSocket
2. starts a single Chromium kiosk session under `cage`
3. writes a local HTML renderer to `/tmp/piframe_browser.html`
4. writes browser state to `/tmp/piframe_browser_state.json` (and a mural's
   creatures to `/tmp/piframe_browser_sprite.json`)
5. updates that state whenever the server sends a playback command
6. binds a tiny loopback HTTP server on `127.0.0.1:18888` (configurable via
   `PIFRAME_BROWSER_EVENT_PORT`) that the kiosk JS POSTs to whenever it
   advances a slide or toggles pause - lets the manager UI reflect the
   actual on-screen state instead of guessing from playback timestamps.
   The same endpoint also accepts manager-shaped commands at
   `POST /control` for local automation (see
   [Remote Control](#remote-control-vnc))
7. starts a sibling `wayvnc` instance (separate systemd unit) that
   attaches to the same cage Wayland session, so an operator can
   drive the screen with mouse/keyboard from any VNC viewer on the
   LAN (see [Remote Control](#remote-control-vnc))

The browser polls the state file and renders media fullscreen on the
attached display. State changes (pause / resume / slide rotation) wake
the status loop immediately so the manager sees them within ~one network
round-trip instead of the periodic 2-second backstop.

## Supported Commands

The client currently handles these server-side commands:

- `play`
- `sync_video` (mural / clock-synced video; see [below](#mural--clock-synced-video))
- `video_playlist`
- `audio_playlist` (direct audio + companion mode via `is_companion: true`)
- `slideshow`
- `pause`
- `next`
- `previous`
- `stop` (also accepts `is_companion: true` to halt only the companion)
- `volume`
- `update_self` (see Self-update below)
- `webview_open` (optional `url` field; see [Remote Control](#remote-control-vnc))
- `webview_close`
- `sprite_show` / `sprite_stop` (mural sprite overlay; see [below](#sprite-overlay-mural-road-b))

Single-video note:

- the server may normalize a bare `play` request into a one-item `video_playlist`
- the client detects that one-item video playlist case and renders it locally as a true single video

New list led by what's on screen:

- a `video_playlist` (or `play`) whose first item is the video on screen keeps it playing where it is (no reload, no seek; a paused one stays paused) and goes on through the new list from there; the manager's prune after a delete or archive sends exactly that
- a free-running `slideshow` (no `sync`) whose first item is the picture on screen keeps it and its remaining time, if the interval is the same and the slideshow is running (a paused one restarts as before); a looping slide video (`video_mode: "loop"`) is kept the same way, and a video playing to its end keeps playing where it is, if the `video_mode` is the same (see [Videos in a slideshow](#videos-in-a-slideshow))
- a list led by anything else starts from its first item, as before; clock-synced rows and murals keep their own paths

Audio companion note:

- when `audio_playlist` arrives with `is_companion: true`, the client routes the audio to a sidecar `mpv` process instead of replacing the visual content
- the visual `<video>` is muted (when `mute_visual: true`) so the companion is the only audio source the operator hears
- see [Audio](#audio) for the OS-level audio mixer requirement

## Clock-Synced Slideshows

The `slideshow` command may carry an additive `sync` object:

```json
{ "images": ["... full playlist, server-authored order ..."],
  "interval": 8.0,
  "shuffle": false,
  "sync": { "mode": "clock", "length": 45 } }
```

When present and valid (`mode == "clock"`, `length` a positive integer equal
to the row length, valid interval), the kiosk runs the slideshow in
wall-clock lockstep instead of free-running:

- the displayed index is ALWAYS `floor(Date.now() / 1000 / interval) % length`,
  recomputed at every flip (never incremented), so a pause, hang, reboot,
  or missed server push self-heals at the next boundary
- flips happen exactly at wall-clock multiples of `interval` (the fleet's
  screens advance together; each screen holds a different server-authored
  permutation of the same playlist, so no two screens ever show the same
  image at the same moment)
- the server re-sends a freshly shuffled row each lap
  (`length * interval` seconds); the client swaps the row in place with a
  normal cross-fade - no restart at index 0. If the push never arrives
  (server down), the client keeps indexing its old row by the clock:
  still collision-free, just repeating the same lap order
- when a picture leaves the playlist (deleted or archived) the server
  sends the same list without it: a shorter row, built so each screen's
  current slot holds the picture it is showing. The client swaps that in
  place too, so the picture on screen stays and the next flip is on time
- when pictures join the playlist while it plays, the server sends a
  longer row, again with each screen's current slot holding the picture
  it is showing (only to frames whose status lists `"grow_row"` in
  `features`). The client swaps that in place as well
- the rule (`isSameSyncPlaylist`): a re-sent row at the same interval is
  the same playlist when it has the same length, is pruned (shorter, every
  item was in the previous row), or carries the same non-empty
  `playlist_name` as the row before and still holds the picture on screen
  (pictures added, or added and removed in one burst). A swapped-in row
  repaints only if the picture at the current slot changed, and a paused
  frame stays paused (resume snaps to the clock slot in the new row). Any
  other row of a new length is other content: it starts the sync afresh
  and ends a pause. The page's `playlist_name` is the manager's
  (`Mixed Playlist` when the command names none)
- `shuffle` is always `false` in sync mode - the row order is
  authoritative and is never reordered client-side
- `next`/`previous` show the adjacent item as a momentary "peek"; the next
  wall-clock boundary snaps back to the clock slot. `pause` freezes the
  current image; resume snaps to the clock
- a malformed `sync` object is dropped (logged as `slideshow_sync_ignored`)
  and the slideshow free-runs exactly as it does for servers that never
  send the key

Requires NTP-synced clocks (standard Raspberry Pi OS setup). The
server-side model (timetable generation, dedup registry, degradation
ladder) is documented in the woozlescape repo at
`docs/subsystems/display-sync.md`.

### Videos in a slideshow

A slideshow's `images` may hold videos too (same path form as pictures).
How a video takes its turn is the optional `video_mode`:

```json
{ "images": ["/mnt/nas/garden/a.jpg", "/mnt/nas/garden/rain.mp4"],
  "interval": 8.0, "video_mode": "loop",
  "sync": { "mode": "clock", "length": 2 } }
```

- `"loop"`: a video is a moving picture. It is always muted (whatever the
  frame's mute or volume), loops, and stays exactly a picture's time: its
  clock slot with `sync`, else `interval`. Ending never moves the list.
  Pause and resume work as for a picture (a synced one resumes on the
  clock slot); the same video in the next slot just keeps looping. Its
  stage waits for the first frame (at most 1.5 s, like a picture's
  decode), so the cross-fade never shows black. A video that fails shows a
  quiet banner and keeps its slot's time: no error overlay, no skip, the
  order unchanged
- `"once"`: a picture stays `interval`, a video plays once to its end
  with the frame's normal sound (the music's `mute_visual` still mutes
  it), then the list moves on. Never clock-synced: a `sync` sent with it
  is dropped (logged as `slideshow_sync_ignored`) and the list free-runs
- absent, or any other value: as before (a free-running slideshow plays a
  video to its end, like `"once"`); another value is logged as
  `slideshow_video_mode_ignored`

A change of `video_mode` for the same list starts it afresh (a synced one
on its clock slot); an unchanged re-send still swaps in place. The frame
lists `slide_video` in `features` when it can do this; the manager sends
videos in a slideshow only then.

### Moving pictures

A picture in a slideshow may have a moving version: one or more clips of
it, which the manager joins into one prepared file. Each clip is a
segment of that file: the still held, a dissolve into the clip, the clip,
a dissolve back, the still held; every hold shows the same still. The
optional `moving` maps an entry of `images` (exactly as sent) to that file,
its segments (`[start, stop]` in seconds, both inside still holds) and how
it plays:

```json
{ "images": ["/mnt/nas/portraits/a.jpg", "/mnt/nas/portraits/b.jpg"],
  "interval": 300.0,
  "moving": { "/mnt/nas/portraits/a.jpg":
    { "clip": "/mnt/nas/_moving/a.mp4", "segments": [[0.1, 4.35], [4.6, 10.85]],
      "gap": 60, "random": true, "shuffle": true, "sound": false } } }
```

The picture is still a picture: it takes a picture's turn (its clock slot
with `sync`, else `interval`), and a play never moves the list. While it
rests the frame shows the file paused on a still frame (time 0 at first;
never the separate still, whose pixels differ slightly from a video
frame), cross-faded in only once that frame is decoded and painted. A play
picks a segment, seeks to its `start` while paused (a still frame, so the
seek cannot be seen), plays, and pauses at its `stop` (a still frame
again). The playhead is read on every frame Chromium presents
(`requestVideoFrameCallback`), or every 40 ms without it. A file that ends
first goes back to time 0, paused.

Which segment: with one, that one; with `shuffle` on, any but the one just
played; off, the next in order after the last one played (remembered for
that file while the page lives, so the next turn carries on). How often
is `gap`:

- seconds (3 to 3600): with `random` off, every wait is exactly `gap`;
  on, the first wait is between 0.3 and 1 times `gap` (at least 3 s),
  each later one between 0.5 and 1.5 times
- `0` (Always): it plays 1 s after it shows, then 0.5 s after each stop
- `"turn"` (Once a turn): one play each time it is shown, between 3 s in
  and the turn's end less the segment less 3 s (`random` off: the middle;
  no play when that range is empty)

A synced picture's turn runs on through the slots after it that hold the
same picture; a picture nothing moves on (a one-picture list) has no end
to its turn, and `"turn"` counts `interval` as its length.

The first wait runs from the moment it shows, the rest from the end of the
previous play, and only while not paused. A play starts only with its
segment's length plus 3 s of the turn left. Pause freezes a play and the
waits; next / previous, a lap row and a list that carries on with it treat
it as a picture: the same picture staying on screen keeps its file and its
timers, a new `gap`, `random`, `shuffle` or `sound` applies from the next
wait or play, a new `clip` (a clip added or removed makes a new file)
loads at rest, never in a play, under the old element until it is painted
(not painted within 7 s: the old file stays), and new `segments` for the
same file apply from the next play.
The file is muted at rest. With `sound` on, a play is heard as any video on
the frame would be (the frame's mute and volume, the music's
`mute_visual`), and is muted again when it pauses; if Chromium refuses the
sound, it plays muted (logged once as `moving_picture_sound_refused`). A
file that fails or shows no frame within 1.5 s gives that showing the
plain still, with nothing on screen; one that fails after it showed stays
on the frame it has, with no more plays that showing. The file is fitted
like a picture (`contain`), whatever the video fill mode.

A missing or bad `gap` counts as 60, `random` and `shuffle` as on, `sound`
as off. Unusable segments are left out (`0 <= start < stop`); a value with
none, or with no file, is dropped and the picture is an ordinary still, as
are keys not in `images` (logged as `slideshow_moving_ignored`, as is a
`moving` that is not an object). A new pairing, file or setting for the
same list is applied; an unchanged re-send still swaps in place. The frame
lists `moving_picture` in `features` when it can do this; the manager
sends `moving` only then.

## Mural / Clock-Synced Video

The `sync_video` command plays one looping video slaved to the same NTP
wall clock the slideshow timetable uses, so several screens can each show
a pre-cropped view of a single master video in lockstep (a creature
crosses seamlessly from one screen to the next). It is a sibling of
`play`, not a slideshow mode - the two clock paths are deliberately kept
separate (`sync.mode == "clock_video"` here vs `"clock"` for slideshows).

```json
{ "cmd": "sync_video",
  "params": { "url": "/mnt/nas/_mural/test/frame-livingroom-left.mp4",
              "duration": 60.0, "epoch": 1785300000.0,
              "latency_ms": 0, "show": "test" } }
```

- `url` - the per-surface video (normalized like `play`); always looped
- `duration` - master video length in seconds (must equal the file's)
- `epoch` - wall-clock UNIX epoch (float) the show "started"; may be in
  the past and is never waited on
- `latency_ms` - per-screen display-lag compensation (either sign,
  default `0`)
- `show` - display name; labels the surface as `Mural: <show>`

Every 500ms the kiosk disciplines the active `<video>` toward
`target = ((now - epoch + latency_ms / 1000) mod duration)`:

- `|err| <= 0.04s`: playback rate `1.0` (deadband)
- `0.04 < |err| <= 0.5s`: rate nudged within +-3% (invisible)
- `|err| > 0.5s`: hard seek to `target` (rare - only at join or after a
  gross stall)

`err` is measured loop-seam-safe, so the wrap at the loop point never
triggers a spurious seek. There is no start coordination: a screen that
joins late or stalls converges onto the shared clock within ~1-2s, and a
dropped frame never accumulates error. A re-dispatch with a new `epoch`
converges without re-loading the video. An operator `pause` freezes the
video and the discipline no-ops; resume converges for free. A malformed
command (bad `duration`/`epoch`/`url`) is dropped (logged as
`sync_video_invalid`) and playback is left untouched. Any other playback
command (`play`, `slideshow`, `stop`, `webview_open`, ...) exits mural
mode.

While mural is active the client reports `playback_state: "mural"` in its
heartbeat (the manager's schedule / companion guards key on it). Requires
NTP-synced clocks, exactly like the clock-synced slideshow above. The
server-side model is documented in the woozlescape repo at
`docs/plans/mural.md`.

### Sprite overlay (mural Road B)

Chromium's `<video>` path on these Pis presents at ~3fps regardless of
codec, resolution or frame rate, while the same kiosk composites
canvas/rAF content at ~40fps. So the mural creature can also cross the
frames as a **sprite drawn inside the kiosk page**, over whatever is
already on screen:

```json
{ "cmd": "sprite_show",
  "params": { "epoch": 1785300000.0,
              "world":  { "w": 3904, "h": 1080 },
              "window": { "x": 0, "y": 0, "w": 608, "h": 1080 },
              "motion": { "mode": "sweep", "sweep_s": 20,
                          "y_period_s": 15, "y_amp_frac": 0.3 },
              "sprite": { "kind": "circle", "size": 120,
                          "color": "#ffc03c" },
              "latency_ms": 0 } }

{ "cmd": "sprite_stop", "params": {} }
```

- `world` - the shared world (master-video pixel space) every screen
  shares; `window` - this screen's rectangle inside it. Both come from
  the manager's `data/mural/layout.json`
- `motion` - `sweep` is the only mode: a full horizontal crossing every
  `sweep_s` seconds plus a vertical sine of period `y_period_s` and
  amplitude `y_amp_frac * world.h`
- `sprite.size` is in WORLD units and is scaled like any other world
  length; `color` must be `#rrggbb`
- `epoch` is informational - the motion is pure `mod(t)` against the wall
  clock, so a screen that joins late is instantly in phase
- `latency_ms` - per-screen display-lag compensation (either sign,
  optional, default `0`), the same knob the `sync_video` path takes. The
  sprite position is evaluated at `Date.now()/1000 + latency_ms/1000`, so
  a POSITIVE value renders the sprite FURTHER ALONG its path -
  compensating a display that presents late. It is read live every frame,
  so a re-sent `sprite_show` retimes the screen with no restart; a
  missing or malformed value degrades to `0` (uncompensated) rather than
  dropping the command

**Sprite kinds.** `circle` is the built-in primitive above. `image`
paints a media file instead, with independent world width / height:

```json
"sprite": { "kind": "image",
            "url": "/mnt/nas/_mural/sprites/fish.png",
            "w": 240, "h": 140 }
```

- `url` is an ordinary NAS media path (UNC / IP-style paths are mapped to
  the local mount by the same normalizer the playback commands use); the
  client turns it into the `file://` src the kiosk loads, exactly like a
  playlist item
- `url` may instead be a web picture, but only an `https://` address on
  `SPRITE_WEB_HOSTS` (`t.plnspttrs.net`, `cdn.planespotters.net`, or a
  subdomain of either; no credentials, no port): it is kept exactly as sent
  as both `url` and `src`, and the kiosk loads it itself (Planespotters.net's
  terms: its photos load straight from the address it returns, on the device
  that shows them; a flyover card's aircraft photo is pinned over the card's
  window this way). It is always a still (an `anim` is ignored), a picture
  that never loads leaves its box empty, and any other web address drops the
  entity (`sprite_url_unusable`). The status reports `"sprite_web": 1`
- stacking: a later entity in `entities` draws on top of an earlier one
- an entity may carry `until`, the wall-clock time in epoch seconds after
  which it is not drawn (a flyover guest carries its own end, so a take-off
  the manager never gets to send can't leave it crossing again and again).
  Past it, the kiosk treats the entity as gone from the cast: its box is
  released, it takes no place in the cap, and a cast that has all ended is
  no cast. The clock is the plain `Date.now()`, never shifted by
  `latency_ms`. Anything but a finite number greater than 0 is left off
  (the entity is kept, with no end of its own). The status reports
  `"sprite_until": 1`
- an entity may carry `fx`, how it comes in and goes out (a flyover card
  fading or sliding): `{"in": "fade" | "slide", "out": "fade" | "slide",
  "s": 0.6, "dy": 400, "out_at": <epoch seconds>}`. `in` plays over `s`
  seconds from the frame the kiosk first draws that id (a re-send of the
  same id doesn't play it again); `out` over the last `s` seconds before
  `out_at`, on the clock `until` is read on, and from `out_at` it is hidden
  until it is taken off (an `out` without `out_at`, or the other way round,
  is no way out). "fade" is opacity alone, linear; "slide" also comes up
  from `dy` world units below its place (`dy * (1 - p)^3`) and goes back
  down (`dy * q^3`), the same curves the Virtual Window and the projected
  screens draw. Only the drawing changes, never the place, so a card and
  its photo with the same `fx` move as one. `s` is 0.6 when left out, and
  must be over 0 and at most 5, `dy` 0 to 20000; anything wrong in it drops
  the whole `fx` and the entity is drawn as it always was. The status
  reports `"sprite_fx": 1`
- convention: sprite art lives in `<nas>/_mural/sprites/*.png` as
  **transparent PNGs** - the sprite box has no background of its own, so
  the alpha channel is what makes the creature read as a creature
- `w` / `h` are WORLD units, so the artwork is stretched to that box
  (`background-size: 100% 100%`) - author the PNG at the intended aspect
  ratio
- kinds can be swapped mid-show: a re-sent `sprite_show` with a different
  kind or url repaints in place, with no re-render and no restart of the
  animation loop
- a new image url pops in as soon as Chromium has fetched it; the kiosk
  pre-warms the cache the moment a new src appears, normally while the
  sprite is still off-window

**Animation.** An image may carry `"anim": {"frames", "fps", "cols"?,
"seq"?}`: the url is then a SHEET of `frames` equal cells, `cols` to a row
(all in one row without `cols`), left to right then top to bottom, and
`w` / `h` are ONE cell's world size. The cell at tick
`floor(t * fps)` is `seq[tick mod len(seq)]`, or `tick mod frames`
without a `seq` (a hold is one cell repeated in `seq`). There is no most
on `frames` (the manager keeps every sheet within what a Pi 5 draws well:
4096 px a side and 8.4 MP, measured 2026-10-23); `fps` is 0.5 to 30. A
present but broken `anim` drops that entity alone (`anim_frames`,
`anim_fps`, `anim_cols`, `anim_seq`). The status reports
`"sprite_sheets": 1`; a kiosk from before it gets the old one-row strip
of at most 32 frames from the manager instead.

**How many.** A `sprite_show` carries up to 256 entities
(`SPRITE_MAX_ENTITIES`); one more refuses the whole command
(`entities_too_many`). The status reports `"sprite_entities": 256`, and a
manager sends a kiosk from before it at most 16. Only the creatures near
this screen cost it anything to draw: the rest have their place worked out
each frame (a route's lengths measured once, `spriteRouteLengths`) and do
no DOM writes, and a creature finds its pooled box by id in one lookup.
The cast is written to a file of its own, `/tmp/piframe_browser_sprite.json`,
before the state file names its new `sprite_seq`; the page reads the state
four times a second but the cast only when that number changes (a cast of
hundreds is a few hundred KB). What a frame draws smoothly was measured on
frame-office-side on 2026-10-23 (woozlescape `docs/subsystems/mural.md`,
"How many creatures"): about 8 big or 32 small creatures on its screen at
once, and a whole-house mural of 256.

Every animation frame the kiosk computes (`spriteW` / `spriteH` are the
sprite's world dimensions - `w` / `h` for an image, `size` for both on a
circle)

```
t      = Date.now()/1000 + latency_ms/1000
frac   = mod(t / sweep_s, 1)            (motion.reverse flips it to 1 - frac
                                         and mirrors the art with scaleX(-1))
worldX = frac * (world.w + spriteW) - spriteW
worldY = (world.h - spriteH) / 2 + world.h * y_amp_frac * sin(2*PI*t / y_period_s)
```

A pinned entity (`motion.mode == "pinned"`) skips the sweep and bob -
`x_frac`/`y_frac` locate its center (`worldX = x_frac * world.w -
spriteW/2`, same for Y) and only its strip keeps stepping.
`motion.flip` mirrors the art independently of travel (net mirror =
reverse XOR flip; a pinned sprite has no travel, so flip alone decides
its facing).

A path entity (`motion.mode == "path"`) follows a drawn ROUTE:
`motion.points` is 2 to 64 `[x, y]` pairs, each a fraction of the shared
world (the same space as `x_frac`/`y_frac`), locating the sprite's
center. The center walks that polyline at CONSTANT SPEED, covering the
whole line once every `sweep_s` seconds, and the lap WRAPS - the last
point joins back to the first, so a route drawn back to its own start is
a seamless cycle. `motion.reverse` walks it backwards. Facing follows
travel: the art is mirrored when the segment being walked runs right to
left, netted against `flip` (a vertical segment faces forward). There is
no bob and there are no anchors in this mode. A pre-OTA kiosk does not
know the mode and drops such an entity IN ISOLATION
(`sprite_entity_invalid` / `motion_mode`), so the rest of the show plays
on unchanged.

A scripted entity (`motion.mode == "script"`) plays a timed run of beats
ONCE instead of looping a route (a character that peeks in at an edge,
sneaks to the middle, waves and leaps off):

```json
"motion": { "mode": "script",
            "segments": [
              { "t0": 1785300005.0, "t1": 1785300007.0,
                "from": [-0.05, 0.6], "to": [0.3, 0.6],
                "flip": false, "loop": true,
                "sprite": { "kind": "image", "url": "/mnt/nas/_mural/sprites/sneak.png",
                            "w": 200, "h": 300,
                            "anim": { "frames": 8, "fps": 10, "cols": 4 } } },
              { "t0": 1785300007.0, "t1": 1785300009.0,
                "from": [0.3, 0.6], "to": [0.3, 0.6],
                "flip": true, "loop": false,
                "sprite": { "kind": "image", "url": "/mnt/nas/_mural/sprites/wave.png",
                            "w": 200, "h": 300,
                            "anim": { "frames": 6, "fps": 6 } } } ] }
```

- `segments` is 1 to 64 beats in time order: `t1 > t0` (epoch seconds),
  and a beat never starts before the one before it ends (a gap between
  two is allowed). `from` / `to` are the sprite's CENTER at `t0` and at
  `t1` as fractions of the world, any finite number from -1 to 2 (a
  creature may stand outside the world or half past a screen's edge);
  `from == to` stands still. Each beat's `sprite` is an image sprite with
  the same checks as an entity's own (`url`, `w`, `h`, `anim`), at most 12
  different pictures in one script. `flip` and `loop` count only when
  strictly `true`. The entity's own `sprite` is the first beat's, and its
  `until` is the last `t1` plus 2
- anything wrong in the beats drops that entity alone
  (`sprite_entity_invalid`: `script_segments`, `script_segment`,
  `script_times`, `script_point`, `script_sprite`, `script_urls`, or the
  sprite's own reason with the beat's `segment` number); `phase_s` and
  `fx` mean nothing on it and are left off
- the kiosk places it on the same clock as every other creature
  (`Date.now()/1000 + latency_ms/1000`): before the first `t0`, in a gap
  and from the last `t1` on nothing is drawn; inside a beat the center is
  the straight blend of `from` and `to` by `(t - t0) / (t1 - t0)`, the
  picture is that beat's at its own `w` x `h`, mirrored when `flip`. The
  cell is `floor((t - t0) * fps)` counted from the beat's own start: round
  and round (`mod`) when `loop`, else played once and held on the last
  (`seq` read the same way when there is one)
- the beats' pictures load ONE AT A TIME in the order the beats first
  show them (by that beat's `t0`, the first beat's first), from the moment
  the cast is read, each once the one before it is in; its decode runs
  while the next one loads. Asked for all at once they shared the link,
  the first beat's picture came in no sooner than the last one's, and
  Chromium painted a sheet still arriving down to the rows it had (the
  creature in pieces). The manager sends the show at least 5 s ahead, and
  longer when its pictures are big
- a beat is drawn with its own picture only once that picture is decoded.
  Until then the box keeps the picture it last showed (the cell it was on,
  at that picture's own size), centered where the beat puts the creature
  and facing the beat's way, and switches the moment its own is decoded
  (the cell counted from the beat's own `t0` as ever). With none drawn yet
  nothing shows. So a late picture costs a frozen pose, never a blank or
  torn frame
- a picture that fails to load hides only its own beats (Chromium keeps a
  failed load for as long as the page runs, so it is not asked for again)
- the status reports `"sprite_script": 1`; the manager sends a scripted
  creature only to a frame that says so

**Sounds.** A scripted entity may also carry `cues`, the sounds this frame
plays as the creature does something on it (a giggle as it peeks, a boing
as it hops). The manager puts a cue only in the copy of the entity for the
screen the creature is on at that moment; a frame plays every cue it gets:

```json
"cues": [ { "t": 1785300005.0, "url": "/mnt/nas/_mural/sounds/giggle.wav", "gain": 1 },
          { "t": 1785300007.0, "url": "/mnt/nas/_mural/sounds/boing.wav" } ]
```

- `t` is on the same clock as the beats' `t0` / `t1` (a cue whose `t` is a
  beat's `t0` is heard as that beat appears); `url` is a `.wav` under the
  media root, mapped like a sprite's url; `gain` (0 to 2, 1 when left out,
  held within that) multiplies the sound's amplitude
- 0 to 32 of them (`SPRITE_CUES_MAX`): past that only the first 32. A bad
  cue (no finite `t`, a `url` outside the media root or not `.wav`, a
  `gain` that is not a number) is dropped alone, never the entity
  (`sprite_cue_invalid`: `cue_not_object`, `cue_t`, `cue_url`, `cue_gain`,
  `cues_not_list`, `cues_too_many`). A creature that is not scripted has
  no cues
- the cues never reach the page: the client takes them off the cast before
  writing it and plays them itself (see [A scripted creature's
  sounds](#a-scripted-creatures-sounds)), so the creature is drawn the same
  whether or not they play
- the status reports `"sprite_sound": 1` while `paplay` and `pacat` are
  installed (0 otherwise); the manager sends cues only to a frame that says
  so

**Tricks.** A scripted entity may also carry `tricks`, mischief it does to
the picture this frame shows. There are two families. **Picture tricks**
move the picture itself (with its blurred backdrop, as one thing): one at a
time, a new one replacing the one on and starting from where the picture
is. **Marks** are put on something (paint on the picture, a crack on the
screen's glass), and several can be on at once. The manager puts a trick
only in the copy of the entity for the screen the creature is on at that
moment:

```json
"tricks": [
  { "t": 1785300006.0, "kind": "tilt", "deg": 6, "hold": 20 },
  { "t": 1785300009.0, "kind": "paint", "x": 0.4, "y": 0.35, "color": "#d8262a", "hold": 120 },
  { "t": 1785300012.0, "kind": "crack", "x": 0.6, "y": 0.3, "size": 0.8, "hold": 300 }
]
```

| kind | fields | what it does |
| --- | --- | --- |
| `tilt` | `deg` (-15 to 15, never 0), `hold` (1 to 120) | picture trick: knocked crooked about the middle of its top edge, like a framed picture on one nail; at `t` it swings to `deg` (more than 0 is clockwise) in about half a second, a little past and back; it stays until `t + hold`, then swings back to straight in 1.5 s, past straight and back, smaller each time |
| `shake` | `amount` (0.2 to 4), `hold` (0.2 to 10) | picture trick: a hard knock; it jolts sideways (at most `amount` percent of the screen's width) and a little up and down, dying away to rest exactly straight at `t + hold` |
| `drop` | `hold` (1 to 120) | picture trick: it comes off its nail and falls straight down out of the screen (about 0.6 s, speeding up; the page's dark background shows), stays gone until `t + hold`, then is drawn back up into place (about 1 s, one small settle) |
| `suck` | `x`, `y`, `hold` (1 to 120) | picture trick: it is pulled into the point, narrowing toward it, stretching and shrinking into it with a slight twist (about 0.8 s, slow then fast), stays gone until `t + hold`, then bursts back out of the point (about 0.5 s, a little too big, then to rest) |
| `paint` | `x`, `y`, `color` (`#rrggbb`), `size` (0.1 to 1, 0.35 when left out), `hold` (1 to 600) | mark on the picture: a splat of thick wet paint, its blobby middle `size` screen-widths across, fingers and drops flung round it, drips that run down for about 4 s; it moves with a picture trick, sits under the creatures and goes when what is on screen changes; up to 8 at once (a ninth takes the oldest's place) |
| `crack` | `x`, `y`, `size` (0.2 to 1.5, 0.6 when left out), `hold` (1 to 600) | mark on the glass: a short white flash, then a dozen long jagged cracks reaching about `size` screen-widths out, with branches and a tight web round the point, bright lines with a dark twin beside each so they show on any picture; above everything the page draws (the creatures, the banners, the OSD), it does not move with the picture, shows over a video too and stays when what is on screen changes; up to 6 at once (a seventh takes the oldest's place). The bigger it is the worse it looks: about twice the line weight at 1.5 as at 0.5, more rays and branches, a bigger web and bruise, and from about 0.7 black ink bleeding from the point (from 1.1 a few dead columns of coloured pixels too) |
| `signal` | `look` (`black`, `bars` or `static`; `black` when left out), `hold` (1 to 600) | mark on the screen: it loses its signal; whatever it shows flickers (a few quick uneven blinks over about half a second, the last one fading) and gives way to the look: `black`, `bars` (an old television's color test card: seven bars, a short row under them, a strip of dark blocks, a faint bright band drifting down) or `static` (snow, about 14 changes a second, faint bands drifting); it covers the picture, its paint, a video and everything else the screen shows except the creatures, the flyovers' banner and card and the cracks; it stays when what is on screen changes and through a `sprite_stop`; at `t + hold` the same blinks run the other way. One at a time: a `signal` that comes while one is on replaces its look and takes the later of the two ends |

- `t` is on the same clock as the beats' `t0` / `t1`; `x` and `y` are
  shares of the screen as the viewer sees it (0 to 1, from its left and top
  edges), and "down" is the viewer's down, whatever the mount's rotation
- 0 to 16 of them (`SPRITE_TRICKS_MAX`): past that only the first 16. A bad
  trick (no finite `t`, an unknown `kind`, a field of its kind missing, not
  a number or out of range, a `color` that is not `#rrggbb`) is dropped
  alone, never the entity (`sprite_trick_invalid`: `trick_not_object`,
  `trick_t`, `trick_kind`, `trick_deg`, `trick_amount`, `trick_x`,
  `trick_y`, `trick_color`, `trick_look`, `trick_size`, `trick_hold`, `tricks_not_list`,
  `tricks_too_many`). Only the kind's own fields are passed on (`color`
  lowercase). A creature that is not scripted has no tricks
- unlike cues, tricks stay on the cast the page reads: the page plays them,
  since it owns the picture
- a mark lasts until `t + hold`, then fades in about a second. Its shape
  comes from its own numbers (the entity id, `t`, `x`, `y`), so the same
  trick always looks the same
- only a still picture (a moving picture counts), for every kind but the
  crack and the signal: when a video, a page or nothing is on screen at `t` the trick is
  skipped, never started late. A trick whose `t` is more than 0.5 s past
  when its cast is read is skipped
- when what is on screen changes (the next slide, a video, a stop) a
  picture trick is over and the paint goes: the new content is straight and
  clean, with no swing (the outgoing picture fades out as it was, paint and
  all). A crack and a signal stay
- a trick that has started runs its whole `hold` even after the creature
  has left the cast (he runs off and the picture stays crooked, the paint
  wet, the glass cracked); one not started is dropped when a cast arrives
  without it or its creature, when its creature's `until` passes first, or
  on `sprite_stop`
- a trick is (entity id, `t`, `kind`): the same show arriving again never
  starts it twice
- layers: a picture trick moves the active stage (the box holding the
  backdrop and the picture) with one Web Animation of its `transform`, run
  by the compositor; paint is drawn in a layer inside that box; cracks on a
  layer of their own above everything else; the signal is one sheet above
  the picture and below the creatures (its blinks animate only its
  opacity; the snow is one small noise tile made once, moved in steps by
  the compositor). Marks are inline SVG made by
  the page (a few paths each; nothing fetched), and only a mark's landing,
  its drips and its fade animate. Nothing runs per frame in script, and no
  timer runs unless a trick is waiting or a mark is on screen
- the status reports `"sprite_tricks": 3` (every kind above; 1 meant
  `tilt` only, 2 every kind but `signal`); the manager sends tricks only to a frame that says so, and
  only the kinds it says it plays

maps it with `scaleX = viewportWidth / window.w`,
`scaleY = viewportHeight / window.h`, moves the element with
`translate3d` (compositor path, no layout), and hides it while it does
not intersect this screen's window.

**Overlay semantics:** `sprite_show` does NOT interrupt playback. It
touches no playback state at all - `playback_state`, the current video /
slideshow and both clock-sync descriptors are left alone, so a slideshow
keeps flipping underneath and the manager's schedule / companion guards
see no change (a scripted creature's tricks move the picture on screen
but changes no playback state either). The overlay also survives content changes and re-renders:
it lives in a file of its own (the state file's `sprite_seq` names its
version), outside the renderer's re-render signature. Only `sprite_stop` clears it. A
malformed command is dropped (logged as `sprite_show_invalid` with a
reason) and nothing on screen changes.

Requires NTP-synced clocks, like every other clock-driven mode here. The
server-side model lives in the woozlescape repo at `docs/plans/mural.md`.

## Display Features

Current browser renderer features include:

- compositor-level rotation for portrait-mounted displays (`wlr-randr`
  applied to cage at startup, see [Remote Control](#remote-control-vnc))
- crossfade-style transitions using double-buffered stages
- mixed-media playlist support
- hidden cursor via compositor-level pointer parking with `wlrctl`
- idle fallback image when nothing is playing
- top-of-screen status banner for runtime issues
- bottom OSD for pause / volume / mute state
- audio visualizer overlay (Butterchurn / MilkDrop) during audio
  playback, with per-playlist preset selection and a track-name
  OSD pulse on each new song

Playlist items are not stat'ed individually any more when a new
slideshow dispatches - the client checks the NAS mount once and
classifies only the first item, and the renderer's per-slot `onerror`
path covers every other item's missing-file case. The renderer also
preloads three slots ahead and waits for each image to decode (capped
at 1.5s) before the cross-fade activates it, so a slide's first frame
is never blank while a multi-MB image is still arriving.

## TV Power (HDMI-CEC)

Home Assistant switches each frame's TV on and off over HDMI-CEC, sent
by `piframe_cec.py` running as `piframe-cec.service`. It is a separate
unit from the kiosk on purpose: a kiosk restart never touches the TV,
and screen control keeps working when the kiosk is broken. Nothing is
per-frame - it opens every `/dev/cec*`, uses whichever HDMI port has a
TV, and learns the TV input from the TV, so any Pi port and any TV
input work.

In Home Assistant each frame appears via MQTT discovery (broker: the
Mosquitto add-on, login from `/etc/piframe/cec.env`) as a device named
after the hostname, with `switch.<host>_screen` and a diagnostic
`sensor.<host>_tv_power` (the raw CEC report). Topics:
`piframe/<host>/screen/set` (ON/OFF, retained - the broker holds the
desired state), `.../screen/state`, `.../tv_power`, `.../availability`.

What it sends (field-tested 2026-09-22):

- **on**: `<Image View On>` then broadcast `<Active Source>`.
- **off**: broadcast `<Active Source>`, then `<Standby>`. A Samsung
  ignored a bare standby; announcing the source first fixed it.
- **status**: only a report of `on` means on. TVs report off as
  `standby`, `to-on` or `to-standby` depending on the model.
- **Power returns** (the TV's physical address comes back after 5s+
  gone) or **the Pi just booted**, and the screen is meant to be on:
  wake it. A plain service restart (OTA) never changes the TV. The
  desired state is also cached in `/var/lib/piframe-cec` so a power cut
  recovers before Home Assistant is back.
- Answers the TV's `<Request Active Source>` so a TV woken by its own
  remote lands on the kiosk. TV-remote key passthrough is deliberately
  off (keys must not reach the kiosk browser).

Per TV, once: enable HDMI-CEC (Samsung: **Anynet+**) and, on Samsung
Frames, set **Power Button Option = On/Off** so standby turns the TV
off instead of into Art Mode. Bootstrap ends with a read-only CEC check
that warns when the TV doesn't answer. Exceptions are handled in Home
Assistant, not here: the 3fl-mirror's rebuilt Vizio ignores standby and
always reports `on`, so its off is a smart plug and this service only
wakes it when mains power returns.

Hand checks (safe alongside the running service):

```bash
~/piframe_client/api-env/bin/python ~/piframe_client/piframe_cec.py --probe   # read-only
~/piframe_client/api-env/bin/python ~/piframe_client/piframe_cec.py --on      # or --off
journalctl -u piframe-cec -f
```

## Remote Control (VNC)

Each Pi runs a `wayvnc` instance attached to the cage Wayland session
so an operator can drive the kiosk screen with mouse and keyboard
from any VNC viewer on the LAN. This is useful for:

- interacting with arbitrary websites loaded into the kiosk
- nudging Chromium when a page needs a click to recover
- debugging what the kiosk is actually rendering, in real time

### Architecture

- `wayvnc` runs under the same user as `cage` (e.g. `woozleton`) so
  it captures the active kiosk output instead of starting a headless
  session of its own
- managed by a dedicated systemd unit (`piframe-vnc.service`) so it
  starts at boot alongside `piframe-client.service`
- listens on `0.0.0.0:5900` by default
- the Raspberry Pi OS package ships its own `wayvnc.service` running
  as user `vnc` against a private runtime dir; bootstrap masks that
  unit because it would not capture the kiosk

### Why compositor-side rotation

The kiosk renderer used to apply a 270-degree CSS rotation so a
portrait-mounted display read upright while cage produced a landscape
framebuffer. That worked for the Pi's HDMI output, but VNC clients
mirror what cage actually produces - so a remote viewer would see a
landscape framebuffer with sideways content, and most VNC clients
(RealVNC Viewer, TigerVNC, macOS Screen Sharing, Remmina) do not
expose a client-side rotation toggle.

Rotating at the compositor instead (`wlr-randr --transform 90` on
the cage output) makes the framebuffer itself portrait, so:

- the physical TV reads upright
- VNC viewers see the screen upright with no client-side rotation
- the renderer no longer applies a CSS rotation
  (`BROWSER_ROTATION_DEGREES = 0`)

The transform direction (90, 180, 270) is configurable via the
`PIFRAME_OUTPUT_TRANSFORM` environment variable. Default is `90`.

`display_watch.py` runs inside the cage session for the kiosk's lifetime
and keeps the output right once a second: it re-applies the transform
when a TV suspend drops it, and it recovers from a TV whose EDID was
unreadable when the HDMI link came up. Without an EDID the kernel offers
only fallback modes, cage settles on 1024x768, and the 16:9 TV stretches
that 4:3 page (pictures squished between dark bars). While a connected
port has no EDID the watcher asks the kernel to read it again every 30s;
once the TV answers it replugs the port in software if the compositor's
mode list is behind the kernel's (wlroots only rebuilds it on a
reconnect) and switches to the TV's mode. A TV that identifies itself
normally - a Frame or any other make - is never touched beyond the
rotation: the resolution only changes while recovering or together with
a rotation re-apply, and a replug happens at most once per recovery.
Some TVs stay silent until they power-cycle (office-back's Samsung), and
the Pi's CEC address comes from the EDID too, so CEC can't cycle them.
So while a TV answers, the watcher keeps a copy of its EDID
(`~/.local/state/piframe/edid-<port>.bin`, rewritten only when it
changes); once a TV has stayed silent for a minute, it hands that copy to
the kernel (debugfs `edid_override`) and recovers as if the TV had
answered - the TV's modes, sound and CEC address come back with it. The
copy stays loaded until the port disconnects (the TV asleep, unplugged or
swapped) or a reboot; the next connection asks the TV first again. A
frame whose TV has never answered has no copy and only keeps asking.
`PIFRAME_DISPLAY_RECOVERY=0` in the service's `Environment=` turns the
EDID recovery off and leaves just the rotation watch.
Its log lines (`[display_watch] ...`) land in `/tmp/piframe_browser.log`.

### Connecting

Any VNC viewer that speaks RFB will work. Tested setups:

- iPhone: RealVNC Viewer (App Store) - point it at
  `<pi-ip>:5900`, no password by default
- macOS: Finder -> `Cmd+K` -> `vnc://<pi-ip>:5900`
- Linux desktop: TigerVNC, Remmina
- Windows: TightVNC, RealVNC

### Auth and trust posture

V1 ships with `enable_auth=false` to match the existing LAN-trust
posture: the manager -> client WebSocket has no per-device tokens
either. Do not expose `5900/tcp` outside the LAN.

To turn on authentication later, edit
`/home/<user>/.config/wayvnc/config` and follow `man wayvnc` -
`enable_auth=true` requires TLS keys + a username/password (the
packaged `wayvnc-generate-keys.sh` covers the keys).

### Useful checks

```bash
systemctl status piframe-vnc --no-pager
journalctl -u piframe-vnc -f
ss -ltnp | grep 5900
```

### Compositor compatibility

Cage exposes the wlroots protocols `wayvnc` requires
(`wlr-screencopy-unstable-v1`, `wlr-virtual-pointer-unstable-v1`,
`virtual-keyboard-unstable-v1`). Verified on cage 0.x running on
Raspberry Pi OS Trixie with the Pi 5's V3D path.

### Webview mode (operator-driven web browsing)

VNC alone only lets you click on whatever the kiosk happens to be
showing - and the kiosk normally renders its own self-generated
HTML, which has nothing meaningful to click. Webview mode swaps the
kiosk Chromium for a windowed Chromium with chrome (address bar +
tabs) so an operator on VNC can browse arbitrary websites.

Switching modes restarts Chromium under cage with a different arg
set; `--kiosk` is mutually exclusive with showing chrome, so a
process restart is the only way to toggle. The TV shows ~2-3s blank
during each transition.

Commands:

- `webview_open` (optional `url`) - tear down the kiosk Chromium,
  start a windowed Chromium pointed at the URL (or `about:blank` so
  the operator types it via VNC). Stops the audio companion as a
  side effect since the operator's intent is a clean web session.
- `webview_close` - tear down the windowed Chromium, restart the
  kiosk renderer, return to idle. Playback does not auto-resume -
  the operator picks the next item from the manager.

Heartbeat fields the manager reads to reflect mode:

- `browser_mode` - `"kiosk"` or `"webview"`
- `webview_url` - the URL the windowed Chromium loaded (null in
  kiosk mode)
- `playback_state` - reads `"webview"` while in webview mode

Notes:

- The Chromium user data dir is shared across modes, so cookies,
  history, bookmarks, and saved passwords persist when toggling
- The compositor-side rotation stays applied in webview mode, so
  websites render in the same portrait orientation as the kiosk
  (Chromium's chrome adapts; most modern sites adapt; a few will
  look awkward in portrait)
- The VNC viewer disconnects briefly during the mode swap and most
  clients auto-reconnect. Connecting only after the mode change
  avoids the disconnect entirely.
- A bundled Chromium extension at `vendor/h264ify/` is auto-loaded
  in webview mode (only). It overrides
  `MediaSource.isTypeSupported` to return false for AV1, so video
  sites (YouTube, Vimeo, Twitch, etc.) fall back to VP9 / H.264.
  Measured impact on a Pi 5 playing YouTube 1080p60: CPU went
  from ~80% (AV1 / libdav1d) to ~60% (VP9), and the visual
  experience is meaningfully smoother. The Pi 5 has no AV1 / VP9
  / H.264 hardware decode block at all (only HEVC), so all video
  decode is on the CPU; AV1 is just the most expensive of the
  three. 1080p60 is still software-bound after the swap and
  YouTube's "dropped frames" counter remains high - if smoothness
  matters more than 60fps, prefer 1080p30 sources. Kiosk mode
  does not load the extension because NAS-sourced playlist
  content is never AV1.

### Loopback control endpoint

The browser-event server on `127.0.0.1:18888` also accepts
manager-shaped commands at `POST /control`. Same in-process
dispatcher the manager WebSocket uses, so it's the fast path
(~700ms total mode swap on a Pi 5, measured) - no service
restart, no cage cold start.

Example:

```bash
curl -H 'Content-Type: application/json' \
  -d '{"cmd":"webview_open","params":{"url":"https://example.com"}}' \
  http://127.0.0.1:18888/control
curl -H 'Content-Type: application/json' \
  -d '{"cmd":"webview_close"}' \
  http://127.0.0.1:18888/control
```

Loopback-only (`127.0.0.1`), no auth - same security posture as
the existing browser-event endpoint. Useful for local automation
and for the test script below.

### Testing webview mode without the manager

`scripts/test_webview.sh` posts `webview_open` to the loopback
control endpoint and on Ctrl-C posts `webview_close`. Lets you
exercise the same in-process fast path the manager would use,
without needing the manager wired up.

```bash
sudo ./scripts/test_webview.sh                       # about:blank
sudo ./scripts/test_webview.sh https://youtube.com   # specific URL
sudo ./scripts/test_webview.sh --close               # close any active webview and exit
```

Requires `piframe-client.service` to be running. Mode swap takes
~700ms (same as the manager-driven path).

## Media Guidance

For this Raspberry Pi 5 browser renderer, the practical house format is:

- `1080p`
- `H.264`
- moderate bitrate
- audio supported through the Pi's active HDMI ALSA output

What we observed in testing:

- `1080p` playback is solid
- Chromium-based mixed-media rendering is efficient enough for production use
- `4K` video is not a good fit for this Pi in the Chromium kiosk path and can saturate CPU

If you need to keep 4K masters in the library, the recommended approach is to generate playback-optimized derivatives for the Pi clients.

What the kiosk's Chromium plays (measured on a frame on 2026-10-25): H.264
and AV1 smoothly at 1080p, 4K only in AV1 (and choppy), VP8 / VP9 in
Chromium's own software decoders; no HEVC at all (no decoder in this build:
the screen just sits still), nor MPEG-4, MPEG-2, WMV or ProRes. It opens
MP4 / M4V / MOV / MKV / WebM files, not AVI / WMV / FLV. (Asked directly on
2026-11-22, the kiosk's Chromium 153 answers `canPlayType` the same way:
yes to H.264, VP8, VP9 and AV1, no to HEVC, MPEG-4, AVI, WMV and FLV.) Every status
heartbeat says so, the same whatever is playing, so the manager stops
sending a frame what it can't play:

```json
"video_support": {
  "codecs": ["av1", "h264", "vp8", "vp9"],
  "containers": ["m4v", "mkv", "mov", "mp4", "webm"],
  "max_edge": 1920,
  "max_edge_by_codec": {"av1": 3840}
}
```

The facts live as constants next to `VIDEO_EXTENSIONS` in
`piframe_client.py`. `.avi`, `.wmv` and `.flv` still count as video there
(never in `containers`), so one that reaches a frame gets the page's
"This video format isn't supported on this display" rather than a broken
picture.

## Service

Two units are installed by `bootstrap_pi.sh`:

- [piframe-client.service](/etc/systemd/system/piframe-client.service) - the main client
- [piframe-vnc.service](/etc/systemd/system/piframe-vnc.service) - `wayvnc` attached to the cage session (see [Remote Control](#remote-control-vnc))

Current `piframe-client.service` shape:

```ini
[Unit]
Description=PiFrame Client
After=network-online.target mnt-nas.mount
Wants=network-online.target mnt-nas.mount

[Service]
User=woozleton
WorkingDirectory=/home/woozleton/piframe_client
ExecStart=/home/woozleton/piframe_client/api-env/bin/python /home/woozleton/piframe_client/piframe_client.py
Restart=always
RestartSec=5
Environment=PYTHONUNBUFFERED=1
Environment=XDG_RUNTIME_DIR=/run/user/1000
Environment=PIFRAME_SERVER=ws://...
Environment=PIFRAME_NAS_ROOT=/mnt/nas
Environment=PIFRAME_OUTPUT_TRANSFORM=90

[Install]
WantedBy=multi-user.target
```

The `Wants=` (vs `Requires=`) on `network-online.target` and the NAS
mount unit lets the service come up at boot even when those have a
slow / degraded start. The client itself reconnects on its own retry
loop and tolerates a briefly-unavailable NAS, so soft dependencies
are the right shape.

User lingering must be enabled for the service user so
`/run/user/<uid>` exists at boot for cage / Chromium's Wayland
socket. `bootstrap_pi.sh` runs `loginctl enable-linger <user>`
automatically. On a Pi bootstrapped before that change was added,
run it manually once:

```bash
sudo loginctl enable-linger $USER
```

Useful commands:

```bash
sudo systemctl restart piframe-client
sudo systemctl status piframe-client --no-pager
journalctl -u piframe-client -f
```

### Black screen while the manager says "slideshow"

Check the NAS mount first. Every slide is loaded over `file://` from
`/mnt/nas`, so an unmounted share means a black page while the client
still reports the playlist as playing. The mount unit is `nofail` by
design, so the failure is silent at boot.

```bash
mountpoint /mnt/nas
systemctl status mnt-nas.mount --no-pager
grep /mnt/nas /etc/fstab
```

`mount error(2): No such file or directory` with a reachable NAS means
the share path in fstab no longer exists on the NAS (the media folder
was renamed once; a frame that was offline at the time kept the old
name). Compare against a working frame's fstab line, fix, then
`sudo systemctl daemon-reload && sudo systemctl start mnt-nas.mount`.
Re-running bootstrap performs this check and prints the fix.

Also remember the idle page is black on black: through mirror glass a
frame on the idle page looks switched off. Play something to it first.

### Getting a console on the frame (maintenance chord)

cage is launched with `-s` (allow VT switching), so with a keyboard
plugged into the frame **Ctrl+Alt+F2** switches to a getty console
while the kiosk keeps running on tty1; Ctrl+Alt+F1 returns to it.
This works in webview mode too. Set `PIFRAME_CAGE_VT_SWITCH=0` in the
unit environment to lock it back down. (Ctrl+Alt+Esc powers the Pi
off via logind - not a console.)

To stop the kiosk outright instead, press **Ctrl+Alt+Backspace twice
within 3 seconds**. The kiosk page
shows a hint on the first press, and on the second it POSTs
`{"type": "maintenance_console"}` to the loopback event endpoint; the
client runs `sudo systemctl stop piframe-vnc piframe-client`, cage
releases the screen, and tty1's login prompt appears (sideways on
portrait frames - it still works). It is a plain `stop`, so the next
reboot brings the kiosk back; to return without rebooting:

```bash
sudo systemctl start piframe-client piframe-vnc
```

The chord only works while the kiosk page is rendering (not in
webview mode, not while the client is crash-looping); Ctrl+Alt+F2
works whenever cage is up. If neither gets you in, use Ethernet + SSH,
or append
`systemd.mask=piframe-client.service systemd.mask=piframe-vnc.service`
to `cmdline.txt` on the boot partition.

`piframe-vnc.service` deliberately has only `After=piframe-client`
(no `Wants=`): wayvnc restarts every 2s with no start-limit cap, and
a `Wants=` there re-pulled a stopped kiosk unit on every restart.
Frames bootstrapped before that fix carry the old line; drop it with:

```bash
sudo sed -i '/^Wants=piframe-client.service/d' /etc/systemd/system/piframe-vnc.service
sudo systemctl daemon-reload
```

## Self-update

The server's System tab has a "Client updates" card that pushes
`git pull` + service restart to any connected Pi over the existing
WebSocket. There is no SSH or per-Pi credential involved - the Pi
authenticates to GitHub directly to fetch from `origin/main`.

Flow:

1. operator clicks Update in the manager UI
2. server sends an `update_self` WebSocket command
3. client spawns `update.sh` detached and continues running until
   systemd restarts it
4. `update.sh` archives any local drift into its logfile and clobbers
   it (`git clean -fd`, sparing ignored state like `api-env/` and
   `client_settings.json` - this checkout is a deployment artifact,
   not a workspace), runs `git fetch origin main` (bounded by
   `timeout 45` so a dead network path fails loudly instead of
   hanging) `&& git reset --hard origin/main`, writes a marker file
   describing what changed, then restarts: `sudo -n systemctl restart
   piframe-client` when passwordless sudo exists, otherwise it sends
   the running client SIGTERM and lets the unit's `Restart=always`
   respawn it (the cgroup takes cage/chromium/mpv down with it)
5. systemd respawns the client; on boot it reads the marker file,
   ships it home in the next status heartbeat, and deletes it

The client passes `PIFRAME_RUNNING_SHA` (the commit it is actually
running, read once at its boot) and `PIFRAME_CLIENT_PID` to
`update.sh`. The restart fires when the checkout moved OR when the
running commit differs from HEAD - so a run whose restart failed (no
sudo, killed mid-way) is repaired by the next click instead of every
later run reporting "already up to date, skipping restart" while the
old process lives on. That exact loop is what kept three frames on an
old build for a day on 2026-09-21/22.

The marker carries:

- from/to short SHAs
- list of changed files
- one-line subjects for each new commit
- `noop=true` flag if before==after AND the running client is already
  on that commit (skips the restart entirely)

Marker location:

- `/tmp/piframe_last_update.json` (consumed by client on first read)

Update script log (every run, even silent failures):

- `/tmp/piframe_update.log`

Heartbeat fields the server cares about:

- `client_version` - short SHA, computed once at boot
- `features` - what this client can do (`CLIENT_FEATURES`), also sent
  in `register`: `grow_row` (a longer synced row for the same playlist
  swaps in place; see the clock-synced slideshow above) and `slide_video`
  (a slideshow may hold videos and carry `video_mode`; see
  [Videos in a slideshow](#videos-in-a-slideshow)) and `moving_picture`
  (a slideshow may carry `moving`; see [Moving pictures](#moving-pictures))
- `last_update` - whatever the marker contained, echoed every tick
  until the server's TTL clears the result UI-side

### What self-update does NOT do

Self-update is `git pull` + service restart. It does not re-run
`scripts/bootstrap_pi.sh`, so changes that live outside the repo
checkout don't roll out via this path:

- new apt packages (e.g. `wayvnc`, `wlr-randr` introduced in the
  remote-control work)
- new systemd unit files (e.g. `piframe-vnc.service`)
- changes to the `piframe-client.service` unit itself (e.g. new
  `Environment=` lines like `PIFRAME_OUTPUT_TRANSFORM`)
- masking or unmasking system services (e.g. the packaged
  `wayvnc.service` we mask in favor of our own)
- generated config files like `~/.config/wayvnc/config`

When a release adds infrastructure of that shape, every existing
Pi needs `bootstrap_pi.sh` re-run once via SSH to pick it up.
After that, future code-only releases can be self-update only.

The bootstrap is idempotent: re-running on a configured Pi
overwrites the unit files in place, preserves
`PIFRAME_OUTPUT_TRANSFORM` from the existing service file (so the
operator's orientation choice survives), and skips the wayvnc
config write if one already exists. It does restart
`piframe-client`, `piframe-vnc` and `piframe-cec` at the end so
there's a brief blank screen. The MQTT login in
`/etc/piframe/cec.env` is reused on re-runs; a first install takes it
from `PIFRAME_MQTT_PASSWORD` or a prompt.

### Sudoers prerequisite

`update.sh` and the Restart action prefer `sudo -n systemctl restart
piframe-client` (a clean cgroup restart) and fall back to exiting the
client so systemd's `Restart=always` respawns it, so OTA and Restart
work without sudo. The maintenance chord runs `sudo systemctl stop
piframe-vnc piframe-client` and has no fallback - stopping a unit
needs root.
`bootstrap_pi.sh` writes `/etc/sudoers.d/020_piframe` (validated with
`visudo -c`) granting exactly those `systemctl restart|stop|start`
forms for the kiosk units and `piframe-cec`, under both `/bin` and
`/usr/bin` spellings. `update.sh` restarts `piframe-cec` before the
client (the client restart kills the updater with its cgroup).

Don't rely on Raspberry Pi OS's `010_pi-nopasswd` (`NOPASSWD: ALL`)
for this: it belongs to `raspberrypi-sys-mods`, and on 2026-09-20 an
interrupted upgrade of that package removed it on three frames. OTA
then "succeeded" (git pull fine) but the restart failed with `sudo: a
password is required`, so the old process kept running and kept
reporting the old SHA. Symptom to recognize: `/tmp/piframe_update.log`
ends in that sudo error. Fix: `sudo dpkg --configure -a`, then re-run
bootstrap (or restore the file) and `sudo systemctl restart
piframe-client`.

### OS packages: don't apt upgrade the frames

Policy: the frames are not `apt-get upgrade`d as routine hygiene. They
are single-purpose kiosks on a trusted LAN, and the client code ships
through self-update without apt. Only upgrade for a concrete reason
(a Chromium playback bug, a fix you actually need).

Why: the 2026-09-20 Trixie upgrade (`network-manager 1.52.1-1+rpt4`
netplan sync + `netplan.io 1.1.2-7+rpt1`) regenerated the imager-
written netplan Wi-Fi profile (`/etc/netplan/90-NM-<uuid>.yaml`,
"preconfigured") without its key - every frame failed with
`no-secrets` after reboot - and because Wi-Fi dropped mid-run, three
frames were left with 150+ packages unpacked-but-unconfigured.

Bootstrap now hardens both: a package-state preflight (`dpkg --audit`
-> `dpkg --configure -a`, completing an interrupted transaction, not
upgrading; it runs as the transient unit `piframe-dpkg-preflight`, log
`/var/log/piframe-dpkg-preflight.log`, because configuring
`network-manager` restarts NetworkManager and drops an SSH-over-Wi-Fi
session mid-dpkg - if that happens, wait for the log to stop growing,
reconnect, and re-run bootstrap; never power-cycle a frame while dpkg
is configuring) and a Wi-Fi migration that copies the live netplan-derived
profile to a native keyfile in `/etc/NetworkManager/system-connections`
(PSK stored, autoconnect on), activates it, and deletes the netplan
one, with originals under `/root/wifi-backup`. The migration runs as a
detached unit (`piframe-wifi-migrate`, log
`/var/log/piframe-wifi-migrate.log`) because switching connections
drops an SSH-over-Wi-Fi session for a few seconds. If you ever do
upgrade: run bootstrap first so the profile is already native, upgrade
ONE frame, reboot it, check `dpkg --audit` is empty and
`/etc/sudoers.d/020_piframe` still exists, then do the rest.

**Why the NAS is a mount unit, not an fstab line.** On
`network-manager 1.52.1-1+rpt4`, every NetworkManager restart runs
`netplan generate`, which runs `systemctl daemon-reload` while Wi-Fi is
down. The reload's `systemd-fstab-generator` then hung in the kernel on
the CIFS `/mnt/nas` fstab entry for systemd's full 90s generator
timeout (journal: `Failed to fork off sandboxing environment for
executing generators` / `Reloading finished in 90192 ms`), and
NetworkManager, waiting on that reload, couldn't bring Wi-Fi back. The
Raspberry Pi OS hardware watchdog (60s) reset the board first. That was
the real reason stairs and both living-room frames stayed
half-configured from 2026-09-20 to 09-22: configuring network-manager
restarts it. Boot-time starts were fine (the share isn't mounted yet).
Generators never read unit files, so bootstrap writes
`/etc/systemd/system/mnt-nas.mount` and comments out any fstab line
(backup `/etc/fstab.piframe-bak`). With it, the same restart reloads in
~0.3s. Don't try to fix this with a longer watchdog: on these Pi 5s a
runtime change reset a frame (systemd 257.8) and a 3-minute drop-in
boot-looped one (257.13).

### Line-ending guard

`.gitattributes` pins `*.sh` and `*.py` to LF. Without it, a commit
from a Windows checkout (where `core.autocrlf=true` is the default)
rewrites the script with CRLF on commit; the Pi checks it back out
with LF and `git status --porcelain` then reports `update.sh` as
permanently "modified" (historically that aborted every self-update;
today it just triggers the archive-and-clobber path, but the pin
keeps the noise out of the update log). The script also runs
`git config --local core.autocrlf input` defensively on each
invocation.

## Replicating To Another Pi

```bash
sudo apt-get update
sudo apt-get install -y gh git
```

Then clone and bootstrap:

```bash
git clone https://github.com/woozleton/piframe-client.git /home/<user>/piframe_client
cd /home/<user>/piframe_client
sudo ./scripts/bootstrap_pi.sh --user <user> --server ws://<manager-ip>:8080/ws
```

Re-running bootstrap on a configured frame is safe and is the
supported way to apply bootstrap changes: orientation and output mode
are inherited from the existing unit, apt runs with `--no-upgrade`
(missing packages only), the sudoers file and units are rewritten
idempotently, the Wi-Fi migration is a no-op without a netplan
profile, and the dpkg preflight only acts on an interrupted install.
Side effects: both units restart (screen blanks for a few seconds)
and the HDMI sink volume is pinned back to 50%.

What it does:

- finishes any interrupted apt/dpkg transaction (`dpkg --audit` ->
  `dpkg --configure -a`) before touching anything else
- installs `gh` and `git`
- installs required apt packages (chromium, cage, seatd, wlrctl,
  wlr-randr, wayvnc, alsa-utils, mpv for the audio companion)
- installs and enables `seatd`
- installs `wlrctl` for compositor-level cursor parking
- installs `wlr-randr` so the client can rotate the cage output to
  match the physical mount (see [Remote Control](#remote-control-vnc))
- installs `wayvnc` and writes the `piframe-vnc.service` unit so the
  kiosk display is reachable from a VNC viewer on the LAN
- masks the packaged `wayvnc.service` (it runs as a separate `vnc`
  user against a private headless session, which would not capture
  the kiosk)
- creates `/home/<user>/piframe_client/api-env`
- installs Python requirements from `requirements.txt`
- writes `/etc/systemd/system/piframe-client.service`
- writes `/etc/systemd/system/piframe-vnc.service`
- writes `/etc/sudoers.d/020_piframe` (see [Sudoers prerequisite](#sudoers-prerequisite))
- checks the NAS mount: retries `mnt-nas.mount` once and, if the share
  is still not mounted, warns with the fstab line, the unit's last log
  lines and a fix hint when the path drifted from the fleet's
  (`NAS_SHARE_EXPECTED` at the top of the script). Never fatal.
- migrates an imager-written netplan Wi-Fi profile to a native
  NetworkManager keyfile, detached, when one exists
- writes `/home/<user>/.config/wayvnc/config` (only if absent, so
  later edits survive re-runs)
- enables user lingering via `loginctl enable-linger` so
  `/run/user/<uid>` exists at boot for cage / Chromium's Wayland
  socket
- points `systemd-timesyncd` at the manager's LAN NTP server
  (default `192.168.100.100`; override with `PIFRAME_NTP_SERVER=<ip>`,
  or set it empty to skip). The mural's cross-screen sync needs every
  frame to agree with the MANAGER's clock - it is the show's clock
  authority - and LAN sync holds offsets near 1ms vs internet NTP's
  5-50ms
- enables and restarts both services

Audio mixer (one-time, recommended):

```bash
sudo apt install pipewire pipewire-pulse wireplumber
systemctl --user --now enable pipewire pipewire-pulse wireplumber
```

Without a userspace mixer, the audio companion stays silent while
the surface is showing video. See [Audio](#audio).

Useful flags:

- `--nas-root /mnt/nas`
- `--mount-unit mnt-nas.mount`
- `--orientation <name>` - one of `landscape`, `portrait` (default
  on first run), `portrait-ccw`, `upside-down`. If omitted the
  bootstrap prompts on first run and reuses the existing setting
  from the installed service file on re-runs.
- `--output-mode <mode>` - cage framebuffer mode (`wlr-randr --mode`).
  Default `auto`: at every kiosk start the client reads the connected
  TV's preferred mode and drops anything bigger than 1080p to
  `1920x1080@60` (the visualizer + Chromium composite at 1/4 the
  pixels; the TV's scaler upsamples) and leaves the rest native - so
  the unit is the same on every frame. `native` or an explicit
  `1920x1080@60` pin it. Re-runs without the flag inherit the existing
  value; pass `--output-mode auto` to move a pinned frame onto auto.
- `--alsa-device plughw:X,Y` - pin the audio device. Default: follow
  whichever HDMI port has the TV, re-checked at every kiosk start.
- `--skip-apt`

## Network self-heal

On 2026-09-23 an access point went down and four frames never rejoined
after it came back; frames that could see a second AP roamed within
seconds. Bootstrap now sets every Wi-Fi profile to retry forever
(`connection.autoconnect-retries 0`; NetworkManager's default gives up
after 4 attempts), and `piframe-netwatch.timer` runs
`/usr/local/sbin/piframe-netwatch` every minute. "Online" means the
default gateway answers a ping. After 5 minutes offline it alternates
two fixes - a Wi-Fi radio off/on, then a `brcmfmac` driver reload with
`wpa_supplicant` + NetworkManager restarted - one every 10 minutes, and
each ends with `nmcli connection up` for the frame's Wi-Fi profile. That
last step matters: after failed WPA3 handshakes NetworkManager holds the
profile back (it takes them for a wrong password), and a radio off/on
alone doesn't change that; an explicit "up" does. It never reboots; the
kiosk keeps running. Every action and recovery goes to
`/var/lib/piframe-netwatch/log` (persistent, last 500 lines), so the
next outage shows which step brought a frame back.

The watchdog is installed by bootstrap (`/usr/local/sbin/piframe-netwatch`),
not run from the checkout, so a change to it reaches a frame when
bootstrap is re-run there, not on a self-update.

Wi-Fi power save is off on every frame (since 2026-11-02), so the radio
never dozes between beacons. Bootstrap writes
`/etc/NetworkManager/conf.d/default-wifi-powersave-off.conf`
(`wifi.powersave = 2`) and turns it off at once with `iw`. It lives in
its own file rather than in the Wi-Fi profile: office-side's old profile
had `powersave=2`, and the 2026-09-22 profile swap dropped it.
`iw dev wlan0 get power_save` shows it.

## Cloning a frame (SD image)

Every frame runs the same SD contents; per-TV differences (output
mode, audio port, CEC input) are decided at runtime. To make a new
frame, copy any working frame's card:

1. Shut the frame down, take its SD card out, image it (e.g. Win32
   Disk Imager *Read*), optionally shrink it (PiShrink, default
   auto-expand), and put the card back.
2. Write the image to the new card (Raspberry Pi Imager: *Use custom*,
   **no** OS customisation).
3. Put the card in the new Pi and power it on.

That's all. `piframe-firstboot` runs on every boot and compares the
Pi's board serial with the one recorded on the card
(`/etc/piframe/owner-serial`, written by bootstrap). In a different
board it gives the card a new machine-id and SSH host keys, takes the
board's name from `frames.conf` (unlisted boards become
`piclient-<last 6 of the Wi-Fi MAC>`), forgets the old frame's CEC
screen state and reboots once (PiShrink's expansion adds one more
reboot). The frame then registers in the manager and Home Assistant
under that name; the display name can be changed in the manager. On
its own board a card never changes, so the original card goes
straight back in.

Re-flashing an existing frame from the template keeps its identity:
its board is in `frames.conf`, so it comes back under its old
hostname (the manager's groups, arrangement and schedules and its
Home Assistant entities key on it). To name a new frame permanently,
add its serial (`tr -d '\0' < /sys/firmware/devicetree/base/serial-number`)
to `frames.conf`; the name applies the next time a card is moved to
that board. Per TV, once: HDMI-CEC on (Samsung: Anynet+) and Power
Button Option = On/Off; `piframe_cec.py --probe` confirms. Machines
that SSH to frames will see a changed host key for the new frame's
address: `ssh-keygen -R <ip>`.

Deliberately not systemd's own "first boot" mode (an empty
`/etc/machine-id`): on Raspberry Pi OS that runs
`systemd-firstboot --prompt-*`, which can wait on the console for a
keyboard.

## Logging

The client writes structured operational logs to `journalctl`.

Typical events include:

- `client_starting` (carries `audio_server=` so you can see the
  detected mixer at a glance)
- `audio_mixer_warning` (only when no mixer detected)
- `registered`
- `play_command`
- `video_playlist_command`
- `audio_playlist_command` / `audio_companion_command`
- `slideshow_command`
- `companion_mpv_started` / `companion_mpv_loaded` /
  `companion_mpv_stopped`
- `sound_cue_started` / `sound_cue_stopped` / `sound_cue_late` /
  `sound_cue_muted` / `sound_cues_stopped` and `sound_awake_opened` /
  `sound_awake_closed` (a scripted creature's sounds)
- `browser_state_updated`
- `renderer_transition`
- `websocket_closed`

Chromium and `cage` output is redirected away from `journalctl` into:

- `/tmp/piframe_browser.log`

That browser log rotates by size:

- active log: `/tmp/piframe_browser.log`
- backups: `/tmp/piframe_browser.log.1`, `.2`, `.3`

Default rotation settings:

- max size: `5 MB`
- backups kept: `3`

Self-update output (every run, append-only):

- `/tmp/piframe_update.log`

Useful when an update appears to silently fail - the client spawns
`update.sh` with stdout/stderr piped to `/dev/null`, so this is the
only place to see what the script actually did.

## Audio

The client uses these audio paths:

- **Visual content audio** (video, direct audio playback) plays
  through Chromium's `<video>` element straight to the OS audio
  device.
- **Audio companion** plays through a sidecar `mpv` process the
  client spawns on demand. Companion items run in parallel with
  whatever visual content is on screen so the operator hears music
  over images / silent videos / muted videos.
- **A scripted creature's sounds** play as short `paplay` streams of
  their own, beside both (see [A scripted creature's
  sounds](#a-scripted-creatures-sounds)).

### Why a separate mpv process

Chromium on Pi keeps the OS audio device locked while a `<video>`
element is playing - even when muted. An in-page `<audio>` element
can't claim the device in that state, which made the original
companion implementation silent in mid-stream toggles. mpv opens
its own audio stream which the OS audio server mixes with
Chromium's at the kernel level.

### Required: PipeWire + pipewire-pulse

The companion path requires three pieces that work together:

```bash
sudo apt install pipewire pipewire-pulse wireplumber pulseaudio-utils
systemctl --user --now enable pipewire pipewire-pulse wireplumber
```

What each piece does:

- `pipewire` + `wireplumber` - the actual audio server that mixes
  multiple streams into one HDMI output. Without this, bare ALSA
  is single-stream and the second process opening the device gets
  silence.
- `pipewire-pulse` - the PulseAudio compatibility layer. mpv is
  configured to use `--ao=pulse` so it goes through this layer
  (which auto-routes the stream to the default sink). Without it
  mpv connects to PipeWire as a "raw" producer that isn't routed
  to any sink and the companion stays inaudible.
- `pulseaudio-utils` - provides `pactl`, used by the client to
  mute Chromium's sink-input when the override-embedded-audio
  toggle is on. Without `pactl` the helper bails silently and
  Chromium's video audio drowns out the companion.

PulseAudio classic also works as a substitute for `pipewire +
pipewire-pulse + wireplumber`, but PipeWire is the modern default
on Raspberry Pi OS.

The client logs the detected mixer on startup under `audio_server=`.
If it logs `audio_server=alsa-only`, an `audio_mixer_warning`
follows explaining what to install. `pactl` availability is
checked at mute time; missing-pactl shows up as
`companion_chromium_mute_failed` events.

### Companion mpv

- binary: `mpv` (path overridable via `PIFRAME_COMPANION_MPV_BIN`)
- IPC socket: `/tmp/piframe_companion_mpv.sock` (overridable via
  `PIFRAME_COMPANION_MPV_SOCKET`)
- log: `/tmp/piframe_companion_mpv.log`
- volume: tracks the surface volume the operator sets via the
  manager UI (forwarded on every `volume` command)
- audio output: `--ao=pulse` so PipeWire's auto-router connects
  it to the default HDMI sink. Without this flag mpv decodes
  audio but it's not wired to any sink (visible in `pw-link -l`
  - mpv's output ports show no `|->` connection)

### Override-embedded-audio path

When the operator toggles "Companion replaces video sound":

1. server marks the surface with `override_embedded_audio: true`,
   re-evaluates the routing, sends `audio_playlist` with
   `is_companion: true, mute_visual: true`
2. Pi-side `_set_companion_state` writes `video_mute_override`
   to the renderer state (so `<video>.muted` becomes true) AND
   calls `_set_chromium_sink_input_mute(true)` which runs
   `pactl set-sink-input-mute` against Chromium's PipeWire stream
3. companion mpv plays into HDMI via the same mixer

Both mute actions are needed:

- `<video>.muted = true` alone isn't enough because Chromium's
  PipeWire node stays connected to the sink and emits decoded
  samples that compete with mpv in the mixer
- `pactl set-sink-input-mute` alone isn't enough because future
  videos load with their own audio that competes until the next
  re-evaluation runs

When the override turns on while a video is on screen, the page also
replaces that `<video>` element with a fresh muted one (only a new
element frees Chromium's audio sink). The new element carries on as the
old one would have: it advances the list at its end, and fails over and
is watched the same way. A looping slideshow video (`video_mode:
"loop"`) is left alone, since it has been silent all along, unless its
element played another video with sound earlier. A moving picture's file
(see [Moving pictures](#moving-pictures)) is replaced only if it has
played with sound, and only at rest: the new element loads the same file
on a still frame under the old one, which goes once the new one has it.

### Chromium sink-input drift correction

The user-facing volume slider in the manager controls
`<video>.volume` in the kiosk renderer (software gain applied to
the HTML5 media element). PipeWire's per-stream sink-input volume
for Chromium is supposed to stay at 100% so the renderer's
`<video>.volume` is the only attenuation in the chain. In
practice, the sink-input can drift below 100% from several
sources:

- PipeWire's `module-stream-restore` remembering an older session
  where the stream was at a lower level
- Media keys (volume-down) forwarded over VNC, which most
  compositors deliver to the active sink-input rather than the sink
- Stray `pactl set-sink-input-volume` commands during debugging

When Chromium's sink-input drifts below 100%, every Pi is quieter
than nominal even though the manager slider says "100%". The
status heartbeat loop reasserts the Chromium sink-input back to
100% every ~30 seconds in kiosk mode (`_set_chromium_sink_input_volume`).
Webview mode skips the reassertion because there the sink-input
IS the operator's volume control.

To inspect the current state on a Pi:

```bash
sudo -u woozleton XDG_RUNTIME_DIR=/run/user/1000 \
  pactl list sink-inputs | grep -B 8 -A 1 'application.name = "Chromium"'
```

The reassertion logs at info level only when it actually changes
something - quiet during normal operation.

### Per-Pi setup

- ALSA default output must point at the active HDMI device when
  using bare ALSA (not needed with PipeWire/PA, which auto-route)
- on this Pi the historical setup uses `/home/woozleton/.asoundrc`
  with `plughw:0,0`

If video is playing but audio is missing, verify the audio mixer
state in this order:

```bash
systemctl --user status pipewire pipewire-pulse 2>&1 | head
pactl info 2>&1 | head
aplay -l
```

If the audio companion is silent while video plays:

```bash
# Is mpv's stream wired into the HDMI sink?
pw-link -l | grep -E "mpv|hdmi"
# Expected: mpv:output_FL/FR have |-> arrows pointing at
# alsa_output...hdmi.hdmi-stereo:playback_FL/FR

# Is mpv's stream muted at the PA layer?
pactl list sink-inputs | grep -B 2 -A 10 -i "mpv" | head -30
# Look for Volume:/Mute: lines

# Is pactl finding Chromium when override is on?
journalctl -u piframe-client -b | grep companion_chromium_mute
# Expected: count=1 muted=True (when override on),
#           count=1 muted=False (when override off / cleared)
```

### Synced companion audio (whole-house)

Companion playlists can carry an additive `sync` block so this
frame's companion mpv locks to the same shared timeline as every
other frame plus the Virtual Window, instead of free-running:

```json
{"cmd": "audio_playlist", "params": {"items": [...], "is_companion": true,
  "sync": {"session": "<12-hex id>", "epoch": <server time.time() when track 0 starts>,
           "durations": [<seconds per item, aligned with items>], "latency_ms": <int>}}}
```

No `sync` key (old server) - or a structurally invalid one (bad
types, a `durations` list that doesn't line up with `items`, a
non-positive cycle length) - falls back to today's free-running
companion playback unchanged (`_extract_audio_sync` logs
`audio_sync_ignored` with the reason). A synced start that matches
the ALREADY-loaded session (same `session` id, same `items`, mpv
still running) never reloads - only `latency_ms` refreshes - so a
visual swap or companion re-route that re-sends the same queue
doesn't restart the music.

`audio_sync.py` at the repo root is a byte-for-byte mirror of the
pure timeline math in woozlescape's `core/audio_sync.py` (the
constants block plus `cycle_pos` / `locate` / `signed_error` /
`discipline_action` / `clock_offset` / etc.) - woozlescape's
`tests/test_audio_sync.py` pins it against this file, so change both
together.

#### Clock sync

Every connected frame estimates the server's clock over the existing
WebSocket: it sends `{"type": "time_ping", "t0": time.time()}` and
the server echoes back `{"type": "time_pong", "cmd": "time_pong",
"t0": <echoed>, "server_time": <float>}`. `ClockSync` (in
`piframe_client.py`) keeps the last `CLOCK_WINDOW` `(offset, rtt)`
samples and estimates the offset as the median of the `CLOCK_BEST`
lowest-RTT ones (a slow round trip is an asymmetric one, so it's the
least trustworthy). Ping cadence is `CLOCK_PING_S` (1s) while a
synced session is loaded, `CLOCK_IDLE_PING_S` (10s) otherwise - only
while connected. Before the first sample, offset is 0.

#### Discipline loop

`MpvCompanion` runs a background thread (`companion-discipline`,
started lazily on the first synced `load()`, stopped in
`shutdown()`) that re-checks every `CADENCE_S` (0.5s):

- reads mpv's actual `pause` property; if it's true and the
  discipline loop didn't set it itself (an operator pause via the
  existing pause-toggle command), it reports action `"paused"` and
  backs off untouched
- computes where the shared timeline should be right now
  (`server_now + latency_ms/1000`) and compares it to mpv's actual
  `(playlist-pos, playback-time)`, read together over one persistent
  Unix-socket connection (`_CompanionIPCReader`) so replies correlate
  by `request_id` instead of racing the fire-and-forget command
  socket `_send_command` already uses for writes
- inside `BOUNDARY_GUARD_S` of a track edge, or with a null
  `playback-time` (mpv between files - NEVER treated as 0), it skips
  the tick rather than correcting on stale data
- small drift gets a tiny `speed` nudge (pitch-correction is off for
  a synced session, so this resamples instead of time-stretching -
  inaudible on ambience); gross drift pauses, seeks `ARM_LEAD_S`
  ahead of the timeline, and releases exactly on the wall-clock mark
  (`_resync`) - a session that isn't armed yet (first load, or just
  joined mid-play) always takes this path once regardless of the
  current error

Every `load()` / `stop()` bumps a generation counter; a resync that
finds the generation stale after any wait aborts without unpausing -
a newer load already redefined what "the session" means.

#### Live latency + heartbeat

`{"cmd": "audio_sync_latency", "params": {"latency_ms": <int>}}`
updates the loaded session's delay in place (no reload) and clears
the discipline error window. The `status_update` heartbeat's
`audio_sync` field is `null` when no synced session is loaded, else
`{"session", "err_ms", "action", "rate", "offset_ms", "rtt_ms",
"latency_ms"}` - `action` is one of `none | nudge | resync | hold |
skip | arming | paused`.

### A scripted creature's sounds

A scripted creature's `cues` (see [Sprite overlay](#sprite-overlay-mural-road-b))
are played by `SpriteSound`, beside `MpvCompanion`, never by the kiosk
page (the client mutes Chromium's whole stream while the companion
plays). Each sound is its own `paplay` stream, which the sound server
mixes with the music and the video sound:

- **When.** A cue starts at `t - latency_ms/1000 - lead` on the system
  clock (the clock the page places the creature with), `lead` being
  `paplay`'s own start time (`PIFRAME_SOUND_LEAD_MS`, default 80; with the
  sink awake a 0.10 s file runs 0.227 s from start to exit, within 3 ms).
  One worker thread (`sprite-sound`) does the timing, only while something
  is scheduled or playing. A cue already more than 0.25 s late when it
  arrives, or when its moment comes, is skipped, never played late.
- **Once.** A cue is the triple (entity id, `t`, `url`): one already
  scheduled, playing or played is never started again when the same show
  arrives again (a guest joining the screen, a reconnect).
- **Gone means quiet.** A show without that entity or that cue drops it
  and stops it if it is playing; so does `sprite_stop` for every cue,
  opening a web page (`webview_open`), and the entity's own `until`
  passing.
- **Awake.** A silent stream (`pacat --playback --raw` fed zeros) opens
  2 s before a cue (at once when it is nearer) and closes once no sound
  plays and none is that near: a TV drops the start of sound that follows
  silence, and an idle HDMI sink takes a moment to wake. One at a time.
- **Loudness.** The frame's own volume and mute (the renderer's: saved
  across restarts, the ones the status reports) when the sound starts:
  muted or volume 0, nothing is started. Otherwise the cue's amplitude is
  `volume/100 * gain`, at most 1: as loud as a video's sound at that
  volume (`<video>.volume` is the same plain factor). PulseAudio turns a
  stream volume into amplitude on a cubic curve, so
  `paplay --volume = 65536 * (volume/100 * gain)^(1/3)`. The companion
  music is on mpv's own cubic curve, far quieter at a low volume: a cue
  matches the video sound, not it.
- **Together.** At most 4 sounds at once: a fifth stops the oldest. Every
  process is reaped (one that will not stop is killed after 1 s) and the
  client's shutdown ends any still running; if the client dies, the
  silent stream's pipe closes and `pacat` ends with it.
- A file missing when its moment comes is skipped and logged once
  (`sound_file_missing`). Without `paplay` or `pacat` nothing plays,
  `sprite_sound_unavailable` is logged once at start, and the status
  reports `"sprite_sound": 0`.

## Audio Visualizer

When an audio playlist plays, the renderer overlays a Butterchurn
(WebGL port of MilkDrop) visualization on top of the otherwise-blank
`<video>` element. The vendored bundle ships with the client under
`vendor/butterchurn/`; `_write_html` copies the two minified scripts
to `/tmp/` next to the kiosk HTML and references them via `file://`.

### Curated preset list

`piframe_client.py` defines `AUDIO_VISUALIZER_PRESETS` - the source
of truth for which presets the renderer offers. The list is
advertised to the orchestrator in every heartbeat
(`status.visualizer_presets`) so the orchestrator can populate a
per-playlist visualizer dropdown without hard-coding the list itself.
Adding / removing a preset is a one-line change in this constant
plus a friendly-name entry in the orchestrator's
`visualizerDisplayName` map.

### Per-playlist pick

Audio playlists carry a `visualizer` field (string, default
`"random"`). The orchestrator forwards this on the `audio_playlist`
WebSocket command; the Pi reads it and applies one of:
- `"none"` - visualizer overlay suppressed entirely
- `"random"` - random pick + 5s cycle (legacy behavior)
- `"<preset name>"` - lock to that preset, no cycling

The renderer's `audioVis.applyChoice()` is also called on every
state-poll tick, so changing the dropdown mid-playback flips the
visual within ~250ms without dropping audio.

### Reactivity (silent parallel decode)

The visualizer needs FFT data, but `createMediaElementSource()` on
the audible `<video>` would seize its audio output. So the renderer
spins up a second silent `<audio>` element decoding the same source
and routes it through an `AnalyserNode` purely for FFT samples. The
silent element does NOT have `muted=true` / `volume=0` set -
Chromium's `MediaElementAudioSourceNode` short-circuits decode on
muted elements, leaving the analyser reading all zeros. The element
stays inaudible because we never connect the analyser to
`audioCtx.destination`. Drift between the audible / analyser streams
is corrected every 1.5s via a sync timer.

### Pause/stop sync

`applyControl("pause")` calls `audioVis.setPaused(true/false)` so
the analyser tracks the audible video's state. Without this the
visualizer keeps reacting while the music is paused. `showIdle()`
calls `audioVis.stop()` when the playlist ends with no idle media
(otherwise the visualizer kept painting indefinitely).

### Performance knobs

Two constants in `browser_renderer_template.py` control the GPU
budget: `RENDER_SCALE` (canvas size as fraction of viewport;
default 0.4 = 16% of native shader work) and `VIZ_MESH_SIZE`
(Butterchurn warp/comp grid; default 24, vs Butterchurn's default
of 48 = 25% of default vertex work).

Chromium's vsync is disabled (`--disable-gpu-vsync` +
`--disable-frame-rate-limit`) since cage+wayland's compositor caps
real fps at ~40 with vsync on, masking the actual render budget.
With both off, light presets reach 60+ and heavier ones drop
honestly to whatever they can sustain.

The init path probes WebGL via `WEBGL_debug_renderer_info` and logs
the renderer string under `audio_visualizer_status stage=webgl_renderer`
so it's verifiable that the V3D hardware path is active (vs a
SwiftShader software fallback). Per-preset FPS is sampled over a
4-second window and logged under `stage=preset_fps name=<...>
fps=<X>` for ongoing curation.

### Track-name OSD

When a new audio item starts, a glassy bottom-anchored pill shows
the prettified filename (extension dropped, underscores -> spaces,
leading "01. " / "12 - " track-number prefixes stripped). Auto-
hides after ~5s. Re-triggers on playlist advance / next press.

## Persisted Client Settings

The client remembers the most recent local volume/mute state across service restarts and reboots.

Persisted settings file:

- `/home/woozleton/piframe_client/client_settings.json`

Currently persisted:

- `volume`
- `muted`

Explicit manager volume commands still override the saved value.

## Git / GitHub

This project folder is intended to be self-contained for source control:

- source lives in `/home/woozleton/piframe_client`
- the local Python runtime also lives in this folder as `api-env/`
- `api-env/` should not be committed

Tracked files:

- `piframe_client.py`
- `browser_renderer_template.py`
- `audio_sync.py` (the shared-clock music math, a mirror of the server's)
- `display_watch.py` (keeps the display's rotation and resolution)
- `piframe_cec.py` (the TV's power over HDMI-CEC, its own service)
- `update.sh`
- `frames.conf` (known boards and their names, read at first boot)
- `.gitattributes`, `.gitignore`
- `requirements.txt`
- `scripts/bootstrap_pi.sh`
- `scripts/piframe_firstboot.sh`
- `scripts/piframe_netwatch.sh`
- `scripts/asoundrc_for_hdmi.sh`
- `scripts/test_webview.sh`
- `vendor/butterchurn/` (the audio visualizer bundle)
- `vendor/h264ify/` (the AV1-disable extension for webview mode)
- `idle.html`
- `README.md`, `CLAUDE.md`

Ignored:

- `api-env/` (local Python venv)
- `client_settings.json` (per-device runtime state)
- `__pycache__/` and Python bytecode
- local `*.log` files

## On-Screen Status Banner

The browser renderer can show a top-of-screen banner for important runtime issues without taking over the entire display.

Current banner cases include:

- `NAS unavailable`
- `Media file missing`
- `Website unavailable`
- `Server disconnected`

Behavior:

- the banner overlays current content
- it clears automatically when valid content resumes: an item's banner (`Media file missing`, `NAS unavailable`, `Website unavailable`, `Content unavailable`) goes as soon as the next picture or video loads and shows; a list where every file is missing keeps it up steadily (it never flashes off between failures); `Server disconnected` is untouched by loads
- `NAS unavailable` means the share itself isn't answering, never just one
  gone file (that's `Media file missing`). The client's NAS watch reads the
  share's folder every 15 s or so in a thread of its own (a mount check plus
  its first entry: a dropped Wi-Fi leaves the CIFS share mounted with reads
  that hang, so a read not back within 3 s counts as not answering, and no
  second read starts while one hangs). It runs from the status loop while
  connected and from the reconnect loop while not. Each change of answer
  goes into the page's state as `nas_ok` (`true` / `false`, `null` before
  the first answer); the page only remembers it - it is not in the render
  signature, so it never repaints or restarts anything - and a file under
  the NAS folder that fails to load says `NAS unavailable` only while the
  latest `nas_ok` is `false`. A file can fail a few seconds before the
  watch notices: a `Media file missing` banner on a NAS file is renamed
  when `nas_ok` then turns `false` (`relabelMissingAsNas`). The
  dispatch-time check (a mount check when content arrives) still raises
  `NAS unavailable` itself.
- `Server disconnected` does NOT stop playback: the frame keeps its
  current playlist (slides come from the NAS mount, clock-slot sync
  keys off wall-clock time) and the banner clears on reconnect. The
  manager does not replay manual plays on reconnect, so this is what
  keeps a manager restart from blanking the fleet. Before 2026-09-21
  the client dropped to the idle page on disconnect instead. Only when
  the renderer itself is dead does a disconnect fall back to idle.
- it is sized for the post-rotation viewport (the compositor rotates
  the framebuffer; the renderer treats the canvas as native portrait
  on a portrait-mounted Pi)

## On-Screen Display

The browser renderer also shows a transient bottom OSD for playback controls.

Current OSD cases include:

- pause
- volume changes
- mute

Behavior:

- uses inline SVG icons
- animates in/out
- auto-hides after about 1 second

## Important Environment Variables

These can be set in the service file or shell environment.

### Core

- `PIFRAME_SERVER`
- `PIFRAME_NAS_ROOT`
- `PIFRAME_IDLE_MEDIA`
- `PIFRAME_CHROMIUM_BIN`
- `PIFRAME_CAGE_BIN`
- `PIFRAME_CAGE_VT_SWITCH` (default `1`) - launch cage with `-s` so
  Ctrl+Alt+F2 reaches a console on the frame; `0` locks it down.
- `PIFRAME_WLR_RANDR_BIN` (default `wlr-randr`) - used to apply
  `PIFRAME_OUTPUT_TRANSFORM` to the cage output at startup
- `PIFRAME_OUTPUT_TRANSFORM` (default `90`) - cage output rotation,
  applied via `wlr-randr --transform`. Accepts `normal`, `90`,
  `180`, `270`, `flipped`, `flipped-90`, `flipped-180`,
  `flipped-270`. The bootstrap's `--orientation` flag covers the
  four common orientations (landscape / portrait / portrait-ccw /
  upside-down); the `flipped*` values are only reachable by setting
  this env var directly. See [Remote Control](#remote-control-vnc).
- `PIFRAME_OUTPUT_MODE` (default empty) - optional cage framebuffer
  mode, applied via `wlr-randr --mode` alongside the transform.
  Empty = honor the TV's EDID-native mode (typical). Set to a
  `WIDTHxHEIGHT` or `WIDTHxHEIGHT@RATE` string to override - e.g.
  `1920x1080@60` on 4K TVs so the kiosk + Butterchurn visualizer
  composite at 1/4 the pixels (the TV's scaler upsamples to native
  with no perceptible loss at typical viewing distance). The
  rotation watcher reapplies BOTH the transform and the mode on
  drift (after TV suspend/resume) so the framebuffer can't land in
  a half-fixed state. Bootstrap's `--output-mode` flag covers the
  common case; setting this env var directly works for unusual
  modes the TV's EDID still exposes.
- `PIFRAME_COMPANION_MPV_BIN` (default `mpv`) - sidecar binary for the audio companion
- `PIFRAME_COMPANION_MPV_SOCKET` (default `/tmp/piframe_companion_mpv.sock`)
- `PIFRAME_SOUND_LEAD_MS` (default `80`) - how long before its moment a scripted creature's sound starts its `paplay`

### Self-update

- `PIFRAME_SERVICE_NAME` (default `piframe-client`) - the systemd
  unit `update.sh` restarts after a successful pull
- `PIFRAME_LAST_UPDATE_FILE` (default `/tmp/piframe_last_update.json`)
- `PIFRAME_UPDATE_LOG` (default `/tmp/piframe_update.log`)

### Browser Renderer

- `PIFRAME_BROWSER_SHOW_HUD`
- `PIFRAME_BROWSER_TRANSITION`
- `PIFRAME_BROWSER_TRANSITION_DURATION_MS`
- `PIFRAME_BROWSER_VIDEO_FILL_MODE`
- `PIFRAME_BROWSER_LOG_MAX_BYTES`
- `PIFRAME_BROWSER_LOG_BACKUPS`
- `PIFRAME_BROWSER_EVENT_PORT` (default `18888`) - loopback port for
  the kiosk JS to POST slide-change / pause events to (so the
  manager sees them in real time), and for the local control
  endpoint at `POST /control` (see [Remote Control](#remote-control-vnc))

### Current Useful Values

`PIFRAME_BROWSER_VIDEO_FILL_MODE`:

- `contain`
- `cover`

`PIFRAME_BROWSER_TRANSITION`:

- currently implemented and used as `fade`

## Notes

- This client expects the NAS to be mounted before the service starts.
- The service currently depends on `mnt-nas.mount`.
- Browser state and runtime files live in `/tmp`.
- The renderer is intentionally lightweight and avoids desktop-session dependencies beyond what `cage` and Chromium need.
- The Python runtime is kept inside the project folder at `/home/woozleton/piframe_client/api-env`.
- The stable video fill mode is `contain`.

## Troubleshooting

If nothing appears on screen:

1. check service logs:

```bash
journalctl -u piframe-client -f
```

2. check browser-side logs:

```bash
tail -f /tmp/piframe_browser.log
```

3. verify the service environment:

- `XDG_RUNTIME_DIR=/run/user/1000`
- NAS mount is available
- Chromium and `cage` are installed

4. verify user lingering is enabled (cage needs `/run/user/<uid>`
   at boot for the Wayland socket):

```bash
loginctl show-user $USER --property=Linger
# expected: Linger=yes
sudo loginctl enable-linger $USER  # if not yes
```

If you see `cage[<defunct>]` in `ps` and `Unable to open Wayland
socket: Invalid argument` in `/tmp/piframe_browser.log`, lingering
is missing.

5. restart the service:

```bash
sudo systemctl restart piframe-client
```

If audio companion is silent while video plays:

1. check the detected mixer in the boot log:

```bash
journalctl -u piframe-client -b | grep audio_server
```

2. if it reads `audio_server=alsa-only`, install PipeWire (see
   [Audio](#audio)).

3. confirm mpv companion is being spawned:

```bash
journalctl -u piframe-client -b | grep companion_mpv
# expect: companion_mpv_started, companion_mpv_loaded events
tail -50 /tmp/piframe_companion_mpv.log
```
