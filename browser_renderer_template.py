#!/usr/bin/env python3
"""Browser renderer HTML template for the PiFrame Chromium kiosk."""

from __future__ import annotations

import json


def render_browser_html(
    *,
    rotation_degrees: int,
    show_hud: bool,
    transition_duration_ms: int,
    state_file_uri: str,
    sprite_file_uri: str = "",
    nas_root: str,
    poll_ms: int,
    event_endpoint: str = "",
    butterchurn_lib_uri: str = "",
    butterchurn_presets_uri: str = "",
    visualizer_presets: list | None = None,
) -> str:
    """Render the self-contained Chromium kiosk page."""
    show_hud_css = "block" if show_hud else "none"
    show_hud_js = "true" if show_hud else "false"
    reset_delay_ms = max(transition_duration_ms + 50, 150)
    hidden_cursor = (
        'url("data:image/png;base64,'
        'iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAusB9s0qK1wAAAAASUVORK5CYII=") 0 0, none'
    )
    # Butterchurn vendor script tags. Empty when the bundle isn't
    # deployed; the visualizer JS gracefully no-ops in that case.
    butterchurn_scripts = ""
    if butterchurn_lib_uri and butterchurn_presets_uri:
        butterchurn_scripts = (
            f'<script src="{butterchurn_lib_uri}"></script>\n'
            f'  <script src="{butterchurn_presets_uri}"></script>'
        )
    visualizer_presets_json = json.dumps(list(visualizer_presets or []))
    # When the renderer was rotating CSS by 90/270, the iframe and audio-vis
    # surfaces had to be sized in *pre-rotation* coordinates so that after
    # the rotate() they covered the screen. With rotation_degrees=0 the
    # output is rotated by the compositor instead, so these surfaces should
    # use plain viewport units.
    _rot_norm = rotation_degrees % 360
    _swap_dims = _rot_norm == 90 or _rot_norm == 270
    rotated_full_width = "100vh" if _swap_dims else "100vw"
    rotated_full_height = "100vw" if _swap_dims else "100vh"
    return rf"""<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>PiFrame Browser Renderer</title>
  <style>
    :root {{
      --bg: #050505;
      --fg: #f3f0e8;
      --muted: rgba(243, 240, 232, 0.72);
      --accent: #e0b35b;
      --hidden-cursor: {hidden_cursor};
    }}
    * {{ box-sizing: border-box; }}
    * {{ cursor: var(--hidden-cursor) !important; }}
    html, body {{
      margin: 0;
      width: 100%;
      height: 100%;
      background: var(--bg);
      overflow: hidden;
      color: var(--fg);
      cursor: var(--hidden-cursor);
      font-family: ui-sans-serif, system-ui, -apple-system, BlinkMacSystemFont,
        "Segoe UI", Helvetica, Arial, sans-serif;
    }}
    body {{
      display: grid;
      place-items: center;
    }}
    .frame {{
      position: fixed;
      inset: 0;
      overflow: hidden;
      background: #050505;
    }}
    /* Banner + OSD sit in two slots at the bottom edge, clear of the
       picture: the banner lowest (it can stay up, e.g. "Server
       disconnected" while playback carries on), the OSD just above it so
       the two never overlap. Offsets and widths use rotated_full_* - the
       screen's real extent in either rotation mode. The old 50vw / vh
       units assumed the CSS-rotated landscape page and put both boxes
       over the image once the compositor took over the rotation. */
    .banner {{
      position: fixed;
      top: 50%;
      left: 50%;
      transform: translate(-50%, -50%) rotate({rotation_degrees}deg)
        translateY(calc({rotated_full_height} / 2 - 80px));
      transform-origin: center center;
      z-index: 40;
      min-width: 320px;
      max-width: min(calc({rotated_full_width} * 0.7), 1100px);
      padding: 18px 28px;
      border-radius: 18px;
      background: rgba(20, 16, 10, 0.82);
      color: #fff3d6;
      border: 1px solid rgba(224, 179, 91, 0.35);
      backdrop-filter: blur(8px);
      font-size: 24px;
      font-weight: 600;
      letter-spacing: 0.03em;
      text-align: center;
      opacity: 0;
      pointer-events: none;
      transition: opacity 180ms ease-in-out;
    }}
    .banner.visible {{
      opacity: 1;
    }}
    .banner.error {{
      background: rgba(48, 10, 10, 0.84);
      color: #ffe2e2;
      border-color: rgba(255, 130, 130, 0.4);
    }}
    .osd {{
      position: fixed;
      left: 50%;
      top: 50%;
      z-index: 45;
      min-width: 250px;
      max-width: min(calc({rotated_full_width} * 0.56), 760px);
      padding: 20px 24px 22px;
      border-radius: 24px;
      background:
        linear-gradient(180deg, rgba(26, 24, 20, 0.84), rgba(12, 12, 12, 0.78));
      border: 1px solid rgba(255, 255, 255, 0.09);
      box-shadow:
        0 18px 42px rgba(0, 0, 0, 0.34),
        inset 0 1px 0 rgba(255, 255, 255, 0.06);
      backdrop-filter: blur(14px);
      transform: translate(-50%, -50%) rotate({rotation_degrees}deg)
        translateY(calc({rotated_full_height} / 2 - 200px)) scale(0.92);
      transform-origin: center center;
      opacity: 0;
      pointer-events: none;
      transition:
        opacity 180ms ease-out,
        transform 220ms cubic-bezier(0.2, 0.9, 0.2, 1);
    }}
    .osd.visible {{
      opacity: 1;
      transform: translate(-50%, -50%) rotate({rotation_degrees}deg)
        translateY(calc({rotated_full_height} / 2 - 200px)) scale(1);
    }}
    .osd-head {{
      display: flex;
      align-items: center;
      justify-content: center;
      gap: 14px;
      flex-wrap: nowrap;
      white-space: nowrap;
    }}
    .osd-icon {{
      width: 34px;
      height: 34px;
      display: inline-flex;
      align-items: center;
      justify-content: center;
      color: var(--fg);
      opacity: 0.96;
    }}
    .osd-icon svg {{
      width: 100%;
      height: 100%;
      display: block;
      fill: currentColor;
    }}
    .osd-value {{
      font-size: 22px;
      font-weight: 600;
      letter-spacing: 0.01em;
      color: var(--fg);
    }}
    .osd-label {{
      font-size: 14px;
      font-weight: 500;
      letter-spacing: 0.02em;
      text-transform: uppercase;
      color: var(--muted);
    }}
    .osd-bar {{
      margin-top: 16px;
      height: 12px;
      width: 100%;
      border-radius: 999px;
      overflow: hidden;
      background: rgba(255, 255, 255, 0.11);
      box-shadow: inset 0 1px 3px rgba(0, 0, 0, 0.35);
    }}
    .osd-bar-fill {{
      height: 100%;
      width: 0%;
      border-radius: 999px;
      background: linear-gradient(90deg, #c68f30 0%, #e0b35b 55%, #f5d58e 100%);
      box-shadow: 0 0 18px rgba(224, 179, 91, 0.28);
      transition: width 140ms ease-out;
    }}
    .osd.error {{
      background:
        linear-gradient(180deg, rgba(48, 18, 14, 0.88), rgba(28, 10, 8, 0.84));
      border-color: rgba(255, 140, 120, 0.38);
      box-shadow:
        0 18px 42px rgba(0, 0, 0, 0.4),
        inset 0 1px 0 rgba(255, 200, 190, 0.08);
    }}
    .osd.error .osd-icon {{
      color: #ffb39c;
      width: 38px;
      height: 38px;
    }}
    .osd.error .osd-head {{
      white-space: normal;
      flex-wrap: nowrap;
      align-items: center;
      text-align: left;
      gap: 16px;
    }}
    .osd.error .osd-value {{
      font-size: 19px;
      font-weight: 500;
      letter-spacing: 0.01em;
      line-height: 1.35;
      white-space: normal;
      text-align: left;
      max-width: calc({rotated_full_width} * 0.44);
      color: #fff1ec;
    }}
    .stage {{
      position: absolute;
      inset: 0;
      opacity: 0;
      transition: opacity {transition_duration_ms}ms ease-in-out;
      pointer-events: none;
    }}
    .stage.active {{
      opacity: 1;
    }}
    .backdrop {{
      position: absolute;
      inset: -8%;
      opacity: 0;
      transform: scale(1.06);
      transition: opacity 180ms ease-in-out;
      filter: blur(34px) brightness(0.62) saturate(1.08);
      background: transparent;
    }}
    .backdrop.ready {{
      opacity: 1;
    }}
    .media {{
      position: absolute;
      left: 50%;
      top: 50%;
      width: auto;
      height: auto;
      object-fit: contain;
      transform: translate(-50%, -50%) rotate({rotation_degrees}deg);
      transform-origin: center center;
      filter: drop-shadow(0 0 24px rgba(0,0,0,0.45));
      opacity: 0;
      transition: opacity 180ms ease-in-out;
      background: transparent;
    }}
    .media.ready {{
      opacity: 1;
    }}
    .video {{
      display: none;
    }}
    .html-frame {{
      /* Sized so that after the (optional) CSS rotate() the iframe
         fills the screen exactly. With rotation_degrees=0 these are
         plain viewport units; with 90/270 they are swapped so the
         pre-rotation surface still covers the screen post-rotation. */
      position: absolute;
      left: 50%;
      top: 50%;
      width: {rotated_full_width};
      height: {rotated_full_height};
      border: 0;
      background: transparent;
      transform: translate(-50%, -50%) rotate({rotation_degrees}deg);
      transform-origin: center center;
      display: none;
      opacity: 0;
      transition: opacity 180ms ease-in-out;
    }}
    .html-frame.ready {{
      opacity: 1;
    }}
    .hud {{
      display: {show_hud_css};
      position: fixed;
      left: 20px;
      bottom: 18px;
      padding: 10px 14px;
      background: rgba(0, 0, 0, 0.42);
      border: 1px solid rgba(255,255,255,0.08);
      border-radius: 12px;
      backdrop-filter: blur(8px);
      letter-spacing: 0.03em;
    }}
    .hud strong {{
      color: var(--accent);
      display: block;
      font-size: 14px;
      margin-bottom: 3px;
    }}
    .hud span {{
      display: block;
      color: var(--muted);
      font-size: 12px;
      line-height: 1.3;
    }}
    /* Audio visualizer overlay.
       Fullscreen layer above the stages, only shown while the active
       item carries is_audio=true. Rotates to match the device's
       physical mount orientation (270deg for portrait Pi clients).
       Composition:
         .audio-vis           rotated wrapper, dimensions are the
                              POST-rotation viewport (height=1080 if
                              physical=1920 with 90/270 rotation).
         .audio-vis__art      blurred waveform PNG as background.
                              Scales subtly via Ken Burns animation.
         canvas               FFT bars + bass pulse drawn here.
         .audio-vis__vignette top/bottom soft fade so bars never hit
                              a hard edge. */
    .audio-vis {{
      position: fixed;
      top: 50%;
      left: 50%;
      transform: translate(-50%, -50%) rotate({rotation_degrees}deg);
      transform-origin: center center;
      pointer-events: none;
      opacity: 0;
      transition: opacity .35s ease;
      z-index: 4;
      overflow: hidden;
      /* Width / height land via JS once we know the post-rotation
         dimensions; default fallback fills viewport in landscape. */
      width: 100vw;
      height: 100vh;
      background: #060410;
    }}
    .audio-vis.is-active {{
      opacity: 1;
    }}
    .audio-vis__art {{
      position: absolute;
      inset: -8%;
      width: 116%;
      height: 116%;
      background-position: center;
      background-repeat: no-repeat;
      background-size: cover;
      filter: blur(36px) saturate(135%) brightness(0.7);
      opacity: 0;
      transition: opacity .8s ease, background-image 0s;
      transform: scale(1);
      animation: audio-vis-pan 24s ease-in-out infinite alternate;
    }}
    .audio-vis__art.is-loaded {{
      opacity: 1;
    }}
    @keyframes audio-vis-pan {{
      from {{ transform: scale(1.0); }}
      to   {{ transform: scale(1.12); }}
    }}
    .audio-vis canvas {{
      position: absolute;
      inset: 0;
      display: block;
      width: 100%;
      height: 100%;
    }}
    .audio-vis__vignette {{
      display: none;
    }}
    /* Track-name OSD. Shown for ~5s when a new audio item starts.
       Soft glassy pill, system serif/sans for a polished look (NOT
       monospace - the operator wanted something that doesn't read
       as a debug overlay). Letter-spacing tight, generous padding. */
    .audio-vis__track-name {{
      position: absolute;
      left: 50%;
      bottom: 8%;
      transform: translate(-50%, 12px);
      max-width: min(82%, 800px);
      padding: 14px 26px;
      background: rgba(10, 8, 18, 0.62);
      -webkit-backdrop-filter: blur(14px) saturate(140%);
      backdrop-filter: blur(14px) saturate(140%);
      color: rgba(255, 255, 255, 0.96);
      font-family:
        ui-rounded, "SF Pro Rounded", "SF Pro Display",
        -apple-system, BlinkMacSystemFont, "Segoe UI", system-ui, sans-serif;
      font-size: 22px;
      font-weight: 500;
      letter-spacing: 0.005em;
      border: 1px solid rgba(255, 255, 255, 0.08);
      border-radius: 14px;
      box-shadow: 0 12px 32px rgba(0, 0, 0, 0.45);
      pointer-events: none;
      opacity: 0;
      transition: opacity .55s ease, transform .55s ease;
      white-space: nowrap;
      overflow: hidden;
      text-overflow: ellipsis;
      text-align: center;
    }}
    .audio-vis__track-name.is-visible {{
      opacity: 1;
      transform: translate(-50%, 0);
    }}
    /* Mural sprite overlay (Road B). A POOL of compositor-friendly boxes
       (one per entity, created lazily, max 16) moved by translate3d from a
       single rAF loop; nothing else about the page changes while it runs.
       Stacking: the pool's container carries z-index 30, which puts every
       box ABOVE the media stages (z auto, inside .frame) and above the
       audio-visualizer layer (z 4), but BELOW the banner (40) and the OSD
       (45) so an error banner or a volume pop is never hidden by a passing
       creature. The container sits outside .frame so its z-index competes
       in the root stacking context with those two - .frame itself is z
       auto, so the sprites always win against everything inside it.
       The container is a zero-size, non-transformed anchor on purpose:
       the boxes are position:fixed and must stay anchored to the VIEWPORT,
       and any transform / filter / will-change on an ancestor would make
       it their containing block instead and break the mapping.
       visibility (not display) is used for the off-window state: it
       keeps the layer promoted and costs no layout.
       The radius / background here are only the circle-kind defaults -
       spriteFrame() rewrites border-radius, background-color and
       background-image per kind whenever an entity's config changes. */
    .sprite-layer {{
      position: fixed;
      left: 0;
      top: 0;
      width: 0;
      height: 0;
      pointer-events: none;
      z-index: 30;
    }}
    .sprite {{
      position: fixed;
      left: 0;
      top: 0;
      width: 0;
      height: 0;
      border-radius: 50%;
      background-color: transparent;
      background-repeat: no-repeat;
      pointer-events: none;
      visibility: hidden;
      will-change: transform;
      transform: translate3d(0, 0, 0);
    }}
    /* A scripted creature's tricks: marks. Paint lives in a stage (so it
       moves with the picture and goes with it); cracks on the glass layer,
       above everything else the page draws (z 60: over the sprites, the
       banner and the OSD), never transformed. Each mark is a zero-size
       anchor at its point, turned to the viewer's upright. */
    .trick-paint {{
      position: absolute;
      inset: 0;
      overflow: hidden;
      pointer-events: none;
    }}
    .trick-glass {{
      position: fixed;
      left: 0;
      top: 0;
      width: 0;
      height: 0;
      pointer-events: none;
      z-index: 60;
    }}
    .trick-mark, .trick-land {{
      position: absolute;
      left: 0;
      top: 0;
      width: 0;
      height: 0;
    }}
    .trick-splat, .trick-crack {{
      position: absolute;
      left: 0;
      top: 0;
      overflow: visible;
    }}
    .trick-drip {{
      position: absolute;
      overflow: hidden;
    }}
    .trick-drip > div {{
      position: absolute;
      left: 0;
      top: 0;
      width: 100%;
    }}
    .trick-drip i {{
      position: absolute;
      top: 0;
      display: block;
    }}
    /* The lost signal (a "signal" trick): one sheet over the stages, their
       paint and the visualizer (z 4), under the creatures and the
       flyovers' banner and card (z 30) and the glass (z 60). Black under
       its look; the look (test card or snow) is drawn in a box turned to
       the viewer's upright. The sheet's blinks animate only its opacity. */
    .trick-signal {{
      position: fixed;
      inset: 0;
      overflow: hidden;
      background: #000;
      opacity: 0;
      visibility: hidden;
      pointer-events: none;
      z-index: 20;
    }}
    .trick-signal-view {{
      position: absolute;
      left: 50%;
      top: 50%;
      overflow: hidden;
    }}
    .trick-signal-view > div {{
      position: absolute;
    }}
    .trick-bars-row {{
      left: 0;
      width: 100%;
      display: flex;
    }}
    .trick-bars-row > i {{
      flex: 1 1 0;
      display: block;
    }}
    .trick-signal-band {{
      left: 0;
      top: 0;
      width: 100%;
      height: 34%;
      will-change: transform;
    }}
    .trick-snow {{
      will-change: transform;
      background-repeat: repeat;
    }}
    .trick-flash {{
      position: absolute;
      border-radius: 50%;
      opacity: 0;
      background: radial-gradient(circle, rgba(255, 255, 255, 0.95) 0%, rgba(255, 255, 255, 0.55) 16%,
        rgba(240, 246, 255, 0.18) 38%, rgba(255, 255, 255, 0) 62%);
    }}
  </style>
</head>
<body>
  <div class="frame">
    <div id="stage0" class="stage active">
      <img id="bgImage0" class="backdrop" alt="">
      <img id="image0" class="media image" alt="">
      <video id="video0" class="media video" muted playsinline preload="auto"></video>
      <iframe id="html0" class="html-frame" sandbox="allow-scripts allow-same-origin"></iframe>
    </div>
    <div id="stage1" class="stage">
      <img id="bgImage1" class="backdrop" alt="">
      <img id="image1" class="media image" alt="">
      <video id="video1" class="media video" muted playsinline preload="auto"></video>
      <iframe id="html1" class="html-frame" sandbox="allow-scripts allow-same-origin"></iframe>
    </div>
    <!-- Audio companion: hidden <audio> element that plays a
         background queue in parallel with whatever visual is on
         stage. Polled out of state.companion. Positioned offscreen
         instead of display:none because some Chromium builds skip
         loading or autoplay on display:none media elements. -->
    <audio id="companionAudio" preload="auto"
           style="position:absolute; left:-9999px; width:1px; height:1px;"></audio>
    <!-- Audio visualizer overlay. Hidden by default; the renderer
         flips .is-active when the current item is_audio=true. The
         layer is itself rotated to match the device mount; canvas
         + art live inside the rotated coordinate space so the
         visualization reads upright on a portrait-mounted screen. -->
    <div id="audioVis" class="audio-vis" aria-hidden="true">
      <div id="audioVisArt" class="audio-vis__art"></div>
      <canvas id="audioVisCanvas"></canvas>
      <div class="audio-vis__vignette"></div>
      <div id="audioVisTrackName" class="audio-vis__track-name" aria-hidden="true"></div>
    </div>
  </div>
  <!-- Mural sprite overlay (Road B): a pool of boxes (one per entity,
       appended lazily by the sprite module) driven by the shared wall
       clock and drawn over whatever the stages are showing. Outside
       .frame so it stacks against the banner / OSD directly. -->
  <!-- A scripted creature's "signal": the screen loses its signal, above
       the picture and below the creatures. -->
  <div id="trickSignal" class="trick-signal" aria-hidden="true"></div>
  <div id="spriteLayer" class="sprite-layer" aria-hidden="true"></div>
  <div id="banner" class="banner"></div>
  <div id="osd" class="osd">
    <div class="osd-head">
      <div id="osdIcon" class="osd-icon"></div>
      <div id="osdValue" class="osd-value"></div>
      <div id="osdLabel" class="osd-label"></div>
    </div>
    <div id="osdBar" class="osd-bar">
      <div id="osdBarFill" class="osd-bar-fill"></div>
    </div>
  </div>
  <!-- A scripted creature's cracks on the screen's glass: above
       everything else, never moved with the picture. -->
  <div id="trickGlass" class="trick-glass" aria-hidden="true"></div>
  <div class="hud">
    <strong id="playlistName">Starting…</strong>
    <span id="fileName"></span>
    <span id="timing"></span>
  </div>
  <!-- Vendor scripts: Butterchurn (MilkDrop port) + its preset
       bundle. Loaded by file:// from /tmp/ alongside the HTML so
       same-origin same-disk - no CORS, no network. Empty when the
       vendor bundle isn't deployed; audioVis falls back to disabled. -->
  {butterchurn_scripts}
  <script>
    const stateUrl = {json.dumps(state_file_uri)};
    // The mural creatures' own file, read only when the state's sprite_seq
    // changes (piframe_client set_sprite).
    const spriteUrl = {json.dumps(sprite_file_uri)};
    const eventEndpoint = {json.dumps(event_endpoint)};
    const hiddenCursor = getComputedStyle(document.documentElement)
      .getPropertyValue('--hidden-cursor')
      .trim() || 'none';
    const stages = [
      {{
        root: document.getElementById("stage0"),
        bgImage: document.getElementById("bgImage0"),
        image: document.getElementById("image0"),
        video: document.getElementById("video0"),
        html: document.getElementById("html0"),
        // The moving picture on this stage (prepareMoving), or null.
        moving: null,
        // The tilt on this stage (trickTiltStart), or null.
        trick: null,
      }},
      {{
        root: document.getElementById("stage1"),
        bgImage: document.getElementById("bgImage1"),
        image: document.getElementById("image1"),
        video: document.getElementById("video1"),
        html: document.getElementById("html1"),
        // The moving picture on this stage (prepareMoving), or null.
        moving: null,
        // The tilt on this stage (trickTiltStart), or null.
        trick: null,
      }},
    ];
    const playlistEl = document.getElementById("playlistName");
    const fileEl = document.getElementById("fileName");
    const timingEl = document.getElementById("timing");
    const bannerEl = document.getElementById("banner");
    const osdEl = document.getElementById("osd");
    const osdIconEl = document.getElementById("osdIcon");
    const osdValueEl = document.getElementById("osdValue");
    const osdLabelEl = document.getElementById("osdLabel");
    const osdBarEl = document.getElementById("osdBar");
    const osdBarFillEl = document.getElementById("osdBarFill");
    let currentSignature = "";
    let currentControlToken = -1;
    let activeState = null;
    let activeIndex = 0;
    // The creatures as last read from their file, and its number then.
    let spriteSeq = null;
    let spriteState = null;
    let intervalHandle = null;
    // Clock-synced slideshow (params.sync.mode === "clock"). This path
    // owns a wall-clock boundary timer that is distinct from the
    // free-running intervalHandle so the two never fight over a slot.
    let syncTimeoutHandle = null;
    let syncPaused = false;
    // Src of the image currently painted on screen. The sync path
    // repaints only when the clock slot resolves to a genuinely
    // different image (a lap row-swap or a manual next/prev "peek" can
    // otherwise leave the wrong one showing).
    let lastPaintedSrc = null;
    // Mural (clock-slaved single video, sync.mode === "clock_video").
    // Owns a 500ms discipline interval that nudges the active <video>'s
    // playbackRate (or hard-seeks on gross drift) toward the shared
    // wall-clock playhead. Distinct from the slideshow syncTimeoutHandle
    // above so the two clock modes never fight over the same element.
    let videoSyncHandle = null;
    let videoSyncLastSeekMs = 0;
    let videoSyncOutOfBand = 0;
    let activeStageIndex = 0;
    let pendingAdvanceToken = 0;
    // Bumped at the top of every renderItem() call. An image render
    // waits on a decode promise before activating its stage; if a newer
    // renderItem() runs first (a fast advance, a peek, a lap swap) this
    // token no longer matches when the older decode settles, so the
    // stale activation is dropped instead of clobbering the new one.
    let renderToken = 0;
    // The latest state's nas_ok: true / false from the client's NAS watch,
    // null until known. Read by itemErrorMessage only; kept out of the
    // render signature, so a change repaints nothing.
    let latestNasOk = null;
    let osdTimer = null;
    let lastVolume = null;
    let lastMuted = null;
    let lastReportedSlideIndex = -1;
    let lastReportedPaused = null;
    // Sources we've already determined to be unplayable on this device.
    // Cleared when a state update brings a different items list, so a
    // legitimate retry (new content) gets a fresh attempt.
    const failedSrcs = new Set();
    const failedSrcReasons = new Map();
    // How many image slots ahead of the current index preloadAhead()
    // warms. Keyed-by-src so re-visiting a slot (repeat / clock-sync
    // wrap) reuses the already-decoding Image instead of restarting it.
    const PRELOAD_AHEAD = 3;
    const preloadedImages = new Map();
    // Cap on how long renderItem() waits for a fresh image to decode
    // before activating its stage anyway. A cold image can still land
    // after this on a clock-sync flip - late but on the correct slot,
    // and self-healing at the next boundary.
    const DECODE_WAIT_MS = 1500;
    // The prepared clip of the moving picture painted on screen (see
    // item.moving), or null: with lastPaintedSrc, what tells a repaint is due.
    let lastPaintedClip = null;
    // When the free-running interval was armed and its period, so a moving
    // picture knows how much of its turn is left (see movingTurnEndMs).
    let imageAdvanceStartMs = 0;
    let imageAdvancePeriodMs = 0;
    function notifySlideChange(idx) {{
      if (!eventEndpoint || idx === lastReportedSlideIndex) return;
      lastReportedSlideIndex = idx;
      try {{
        fetch(eventEndpoint, {{
          method: "POST",
          headers: {{"Content-Type": "application/json"}},
          body: JSON.stringify({{type: "slideshow_index", index: idx}}),
          keepalive: true,
        }}).catch(() => {{}});
      }} catch (_) {{ /* ignore */ }}
    }}
    function notifyPauseState(paused) {{
      const flag = !!paused;
      if (!eventEndpoint || flag === lastReportedPaused) return;
      lastReportedPaused = flag;
      try {{
        fetch(eventEndpoint, {{
          method: "POST",
          headers: {{"Content-Type": "application/json"}},
          body: JSON.stringify({{type: "pause_state", paused: flag}}),
          keepalive: true,
        }}).catch(() => {{}});
      }} catch (_) {{ /* ignore */ }}
    }}

    function showBanner(message, level = "warning") {{
      if (!message) {{
        bannerEl.textContent = "";
        bannerEl.classList.remove("visible", "error");
        return;
      }}
      bannerEl.textContent = message;
      bannerEl.classList.toggle("error", level === "error");
      bannerEl.classList.add("visible");
    }}

    // The banners one item raises (the client's first-item check, or a
    // slot's own onerror below). They speak for that item only, so the
    // next item that loads and shows takes them down; any other banner
    // ("Server disconnected") is left alone. A list where every file is
    // missing never loads one, so its banner simply stays up.
    const ITEM_BANNER_MESSAGES = new Set([
      "Media file missing", "NAS unavailable", "Content unavailable", "Website unavailable",
      // A looping slideshow video that fails says so here, quietly, like a
      // picture (see failVideo).
      "This video format isn't supported on this display",
      "This video can't be decoded on this display",
      "This video can't be played on this display",
    ]);
    function clearItemBanner() {{
      if (bannerEl.classList.contains("visible") && ITEM_BANNER_MESSAGES.has(bannerEl.textContent)) {{
        showBanner("");
      }}
    }}

    function itemErrorMessage(item) {{
      if (!item || !item.src) {{
        return "Content unavailable";
      }}
      if (item.src.startsWith("file://")) {{
        // The share itself only when the client's NAS watch says it isn't
        // answering; otherwise this one file is gone.
        if (item.src.includes("{nas_root}/") && latestNasOk === false) {{
          return "NAS unavailable";
        }}
        return "Media file missing";
      }}
      if (item.src.startsWith("http://") || item.src.startsWith("https://")) {{
        return "Website unavailable";
      }}
      return "Content unavailable";
    }}

    // A NAS file's "Media file missing" went up before the client's NAS
    // watch noticed the share had stopped answering (a file can fail a few
    // seconds ahead of the watch): say what it was.
    function relabelMissingAsNas() {{
      if (!bannerEl.classList.contains("visible") || bannerEl.textContent !== "Media file missing") {{
        return;
      }}
      const item = activeState && activeState.items ? activeState.items[activeIndex] : null;
      if (item && item.src && item.src.startsWith("file://") && item.src.includes("{nas_root}/")) {{
        showBanner("NAS unavailable", "error");
      }}
    }}

    function describeVideoError(video, item) {{
      const err = video && video.error;
      const code = err ? err.code : 0;
      // MEDIA_ERR_SRC_NOT_SUPPORTED — codec/container the browser flat-out
      // refuses (e.g. HEVC on stock Chromium).
      if (code === 4) {{
        return "This video format isn't supported on this display";
      }}
      // MEDIA_ERR_DECODE — accepted the source but the decoder gave up
      // partway (e.g. 4K H.264 saturating CPU on the Pi 5).
      if (code === 3) {{
        return "This video can't be decoded on this display";
      }}
      // MEDIA_ERR_NETWORK — file became unreachable mid-load.
      if (code === 2) {{
        return itemErrorMessage(item);
      }}
      // MEDIA_ERR_ABORTED or no error object (watchdog path) — generic.
      return "This video can't be played on this display";
    }}

    function hideOsd() {{
      if (osdTimer) {{
        window.clearTimeout(osdTimer);
        osdTimer = null;
      }}
      osdEl.classList.remove("visible");
    }}

    function osdIconSvg(kind) {{
      if (kind === "pause") {{
        return '<svg viewBox="0 0 24 24" aria-hidden="true"><rect x="6" y="4" width="4" height="16" rx="1.5"></rect><rect x="14" y="4" width="4" height="16" rx="1.5"></rect></svg>';
      }}
      if (kind === "mute") {{
        return '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M14.5 4.5a1 1 0 0 1 1.7.7v13.6a1 1 0 0 1-1.7.7L9.7 15H6a2 2 0 0 1-2-2V11a2 2 0 0 1 2-2h3.7l4.8-4.5ZM18.2 8.4l1.4 1.4-2.1 2.2 2.1 2.2-1.4 1.4-2.2-2.1-2.2 2.1-1.4-1.4 2.1-2.2-2.1-2.2 1.4-1.4 2.2 2.1 2.2-2.1Z"></path></svg>';
      }}
      if (kind === "error") {{
        return '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M12 2.4c.62 0 1.2.34 1.5.88l8.7 15.4c.6 1.07-.16 2.4-1.5 2.4H3.3c-1.34 0-2.1-1.33-1.5-2.4L10.5 3.28c.3-.54.88-.88 1.5-.88Zm0 5.6a1.05 1.05 0 0 0-1.05 1.05v5.1a1.05 1.05 0 1 0 2.1 0v-5.1A1.05 1.05 0 0 0 12 8Zm0 9.1a1.3 1.3 0 1 0 0 2.6 1.3 1.3 0 0 0 0-2.6Z"></path></svg>';
      }}
      return '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M14.5 4.5a1 1 0 0 1 1.7.7v13.6a1 1 0 0 1-1.7.7L9.7 15H6a2 2 0 0 1-2-2V11a2 2 0 0 1 2-2h3.7l4.8-4.5Zm3.9 1.8a1 1 0 0 1 1.4 0 8 8 0 0 1 0 11.4 1 1 0 1 1-1.4-1.4 6 6 0 0 0 0-8.6 1 1 0 0 1 0-1.4Zm-2.8 2.8a1 1 0 0 1 1.4 0 4 4 0 0 1 0 5.7 1 1 0 0 1-1.4-1.4 2 2 0 0 0 0-2.9 1 1 0 0 1 0-1.4Z"></path></svg>';
    }}

    function showOsd(kind, value = "", label = "", percent = null, durationMs = 1000) {{
      // An active error OSD is sticky — routine pause / volume / mute
      // toasts must not displace it, otherwise the user loses the
      // explanation for why playback stopped.
      if (osdEl.classList.contains("error") && kind !== "error") {{
        return;
      }}
      if (osdTimer) {{
        window.clearTimeout(osdTimer);
        osdTimer = null;
      }}
      osdIconEl.innerHTML = osdIconSvg(kind);
      osdValueEl.textContent = value || "";
      osdLabelEl.textContent = label || "";
      // Hide empty slots so the flex gap doesn't push the icon off-center
      // when only the icon is shown (pause / play overlays).
      osdValueEl.style.display = value ? "" : "none";
      osdLabelEl.style.display = label ? "" : "none";
      osdEl.classList.toggle("error", kind === "error");
      const hasBar = typeof percent === "number";
      osdBarEl.style.display = hasBar ? "block" : "none";
      if (hasBar) {{
        const bounded = Math.max(0, Math.min(100, percent));
        osdBarFillEl.style.width = `${{bounded}}%`;
      }}
      osdEl.classList.add("visible");
      if (durationMs > 0) {{
        osdTimer = window.setTimeout(() => {{
          osdEl.classList.remove("visible");
          osdTimer = null;
        }}, durationMs);
      }}
    }}

    function hideCursor() {{
      document.documentElement.style.cursor = hiddenCursor;
      document.body.style.cursor = hiddenCursor;
      bannerEl.style.cursor = hiddenCursor;
      osdEl.style.cursor = hiddenCursor;
      osdEl.querySelector('.osd-head').style.cursor = hiddenCursor;
      osdIconEl.style.cursor = hiddenCursor;
      osdValueEl.style.cursor = hiddenCursor;
      osdLabelEl.style.cursor = hiddenCursor;
      osdBarEl.style.cursor = hiddenCursor;
      osdBarFillEl.style.cursor = hiddenCursor;
      playlistEl.style.cursor = hiddenCursor;
      fileEl.style.cursor = hiddenCursor;
      timingEl.style.cursor = hiddenCursor;
      for (const stage of stages) {{
        stage.root.style.cursor = hiddenCursor;
        stage.bgImage.style.cursor = hiddenCursor;
        stage.image.style.cursor = hiddenCursor;
        stage.video.style.cursor = hiddenCursor;
      }}
    }}

    function fitMedia(element, naturalWidth, naturalHeight, fitMode = "contain") {{
      const viewportWidth = window.innerWidth || 1;
      const viewportHeight = window.innerHeight || 1;
      const rot = (({rotation_degrees} % 360) + 360) % 360;
      const swap = (rot === 90 || rot === 270);
      const usableWidth = swap ? viewportHeight : viewportWidth;
      const usableHeight = swap ? viewportWidth : viewportHeight;
      const fitFn = fitMode === "cover" ? Math.max : Math.min;
      const scale = fitFn(usableWidth / naturalWidth, usableHeight / naturalHeight);
      element.style.width = `${{Math.max(1, naturalWidth * scale)}}px`;
      element.style.height = `${{Math.max(1, naturalHeight * scale)}}px`;
    }}

    function setHud(item, state, perItemSeconds) {{
      if ({show_hud_js} !== true) {{
        return;
      }}
      playlistEl.textContent = state.playlist_name || "PiFrame";
      fileEl.textContent = item ? item.label : "";
      timingEl.textContent = `mode ${{state.mode}} | per-item ${{perItemSeconds.toFixed(3)}}s | rotate {rotation_degrees}deg`;
    }}

    function preloadAhead() {{
      if (!activeState || !activeState.items || activeState.items.length < 2) {{
        return;
      }}
      const itemCount = activeState.items.length;
      const wrap = !!activeState.repeat || syncActive();
      const wantedSrcs = new Set();
      for (let offset = 1; offset <= PRELOAD_AHEAD; offset++) {{
        let idx = activeIndex + offset;
        if (wrap) {{
          idx = ((idx % itemCount) + itemCount) % itemCount;
        }} else if (idx >= itemCount) {{
          break;
        }}
        const candidate = activeState.items[idx];
        if (!candidate || candidate.kind !== "image") {{
          continue;
        }}
        wantedSrcs.add(candidate.src);
        if (!preloadedImages.has(candidate.src)) {{
          const preload = new Image();
          preload.src = candidate.src;
          preloadedImages.set(candidate.src, preload);
        }}
      }}
      // Drop entries that have fallen behind the current index (or off
      // the end of a non-wrapping playlist) so the map doesn't grow
      // unbounded over a long-running slideshow.
      for (const src of preloadedImages.keys()) {{
        if (!wantedSrcs.has(src)) {{
          preloadedImages.delete(src);
        }}
      }}
    }}

    function stopTimers() {{
      window.clearInterval(intervalHandle);
      intervalHandle = null;
      clearSyncTimer();
      pendingAdvanceToken += 1;
    }}

    function resetStage(stage) {{
      movingRelease(stage);
      trickReset(stage);
      if (stage.firstFrameWatchdog) {{
        window.clearTimeout(stage.firstFrameWatchdog);
        stage.firstFrameWatchdog = null;
      }}
      if (stage.progressWatchdog) {{
        window.clearInterval(stage.progressWatchdog);
        stage.progressWatchdog = null;
      }}
      if (stage.errorTimer) {{
        window.clearTimeout(stage.errorTimer);
        stage.errorTimer = null;
      }}
      stage.bgImage.onload = null;
      stage.image.onload = null;
      stage.video.onloadedmetadata = null;
      stage.video.onloadeddata = null;
      stage.video.onended = null;
      stage.video.onerror = null;
      stage.video.onseeked = null;
      stage.bgImage.classList.remove("ready");
      stage.image.classList.remove("ready");
      stage.video.classList.remove("ready");
      stage.html.classList.remove("ready");
      stage.bgImage.style.display = "none";
      stage.image.style.display = "none";
      stage.video.style.display = "none";
      stage.html.style.display = "none";
      stage.video.pause();
      stage.video.removeAttribute("src");
      stage.video.load();
      stage.html.onload = null;
      stage.html.onerror = null;
      // about:blank releases the previous document; setting src="" leaves
      // the prior page visible during the cross-fade.
      stage.html.src = "about:blank";
    }}

    function getActiveStage() {{
      return stages[activeStageIndex];
    }}

    function getInactiveStage() {{
      return stages[(activeStageIndex + 1) % stages.length];
    }}

    function activateStage(stage) {{
      const nextIndex = stages.indexOf(stage);
      if (nextIndex === -1) {{
        return;
      }}
      if (stages[activeStageIndex] !== stage) trickLeave(stages[activeStageIndex]);
      stages[activeStageIndex].root.classList.remove("active");
      stage.root.classList.add("active");
      activeStageIndex = nextIndex;
    }}

    function showIdle(item) {{
      // Preserve a visible error message across the fall-back to idle so
      // the user still sees why playback stopped.
      if (!osdEl.classList.contains("error")) {{
        hideOsd();
      }}
      if (!item) {{
        // Audio visualizer only kills itself inside renderItem(); the
        // no-idle-media branch skips renderItem entirely, so we have
        // to stop the visualizer here too. Without this, the
        // visualizer keeps painting + the silent analyser keeps
        // decoding after the playlist ends.
        try {{ audioVis.stop(); }} catch (_) {{}}
        for (const stage of stages) {{
          resetStage(stage);
          stage.root.classList.remove("active");
        }}
        return;
      }}
      renderItem(item, {{
        playlist_name: "Idle",
        mode: "idle",
        muted: activeState ? activeState.muted : true,
        volume: activeState ? activeState.volume : 0,
        loop: true,
      }}, 0);
    }}

    function scheduleImageAdvance(perItemSeconds) {{
      window.clearInterval(intervalHandle);
      intervalHandle = null;
      // A 1-item repeating playlist has nothing to advance to - the
      // image is already painted. Re-arming the interval would just
      // re-render the same item every tick and the cross-fade between
      // stages reads as a barely-visible flicker.
      if (
        activeState &&
        Array.isArray(activeState.items) &&
        activeState.items.length === 1 &&
        activeState.repeat
      ) {{
        return;
      }}
      const token = pendingAdvanceToken;
      imageAdvanceStartMs = Date.now();
      imageAdvancePeriodMs = perItemSeconds * 1000;
      intervalHandle = window.setInterval(() => {{
        if (token !== pendingAdvanceToken) {{
          return;
        }}
        advancePlaylist(1);
      }}, perItemSeconds * 1000);
    }}

    // A one-video list that repeats loops in the element itself.
    function isSingleRepeatingVideoList(state) {{
      return state.mode === "playlist" &&
        !!state.repeat &&
        Array.isArray(state.items) &&
        state.items.length === 1;
    }}

    // A slideshow whose videos are moving pictures (video_mode "loop"):
    // each is muted, loops, and holds its slot for exactly a picture's
    // time (the clock slot, or the interval when free-running). Ending or
    // failing never moves the list. "once" and no video_mode play a video
    // to its end as before.
    function loopVideoMode(state) {{
      return !!state && state.mode === "playlist" && state.video_mode === "loop";
    }}

    // The video_mode two states carry, with absent and null the same.
    function sameVideoMode(a, b) {{
      return ((a && a.video_mode) || null) === ((b && b.video_mode) || null);
    }}

    function prepareStage(stage, item, state, perItemSeconds) {{
      if (stage.resetHandle) {{
        window.clearTimeout(stage.resetHandle);
        stage.resetHandle = null;
      }}
      resetStage(stage);
      // Set only in the image branch and for a looping slideshow video
      // below - the promise renderItem() waits on before activating this
      // stage. undefined for other video and html, which keep activating
      // synchronously.
      let readyPromise;
      if (item.kind === "html") {{
        stage.html.style.display = "block";
        stage.html.onload = () => {{
          stage.html.classList.add("ready");
          if (state.mode !== "idle" && osdEl.classList.contains("error")) {{
            hideOsd();
          }}
        }};
        stage.html.onerror = () => {{
          showBanner(itemErrorMessage(item), "error");
        }};
        stage.html.src = item.src;
      }} else if (item.kind === "video") {{
        // The list this video plays in. Its handlers read it from here,
        // not from the closure, so continueOnScreen() can hand a playing
        // video a new list without reloading it.
        stage.playState = state;
        const fillMode = state.video_fill_mode || "contain";
        stage.video.style.display = "block";
        // video_mute_override is set by set_companion when the
        // companion is active AND mute_visual is on. Treat it as
        // "force-mute" on top of the user's state.muted toggle so
        // the override path doesn't have to re-fire after every
        // video transition.
        // A looping slideshow video is a moving picture: always silent,
        // whatever the frame's mute or volume (applyLiveAudioState and
        // stagePlay keep it so).
        const loopSlide = loopVideoMode(state);
        const forceMute = !!state.video_mute_override || loopSlide;
        const userMuted = !!state.muted || loopSlide;
        stage.video.dataset.desiredMuted = userMuted.toString();
        stage.video.dataset.desiredVolume = loopSlide ? "0" : Math.max(0, Math.min(1, (state.volume || 0) / 100)).toString();
        stage.video.muted = userMuted || forceMute;
        stage.video.volume = forceMute ? 0 : Math.max(0, Math.min(1, (state.volume || 0) / 100));
        stage.video.loop = loopSlide || (state.mode === "single" ? !!state.loop : isSingleRepeatingVideoList(state));
        stage.video.preload = "auto";
        // A looping slideshow video waits for its first frame before its
        // stage activates (as a picture waits for its decode), so the
        // cross-fade never reveals black; settled by loadeddata, by a
        // failure, or after DECODE_WAIT_MS.
        let firstFrameReady = null;
        if (loopSlide) {{
          readyPromise = new Promise((resolve) => {{
            let settled = false;
            firstFrameReady = () => {{
              if (settled) return;
              settled = true;
              resolve();
            }};
            window.setTimeout(firstFrameReady, DECODE_WAIT_MS);
          }});
        }}
        const failVideo = (reason) => {{
          if (stage.errorTimer) {{
            // already failing — don't double-trigger
            return;
          }}
          if (stage.firstFrameWatchdog) {{
            window.clearTimeout(stage.firstFrameWatchdog);
            stage.firstFrameWatchdog = null;
          }}
          if (stage.progressWatchdog) {{
            window.clearInterval(stage.progressWatchdog);
            stage.progressWatchdog = null;
          }}
          stage.video.pause();
          if (loopVideoMode(stage.playState)) {{
            // A moving picture that fails is a failed picture: a quiet
            // banner, and its slot keeps its time (the clock or the
            // interval moves on, never this). No sticky error, no skip.
            showBanner(reason, "error");
            if (firstFrameReady) firstFrameReady();
            return;
          }}
          if (item && item.src) {{
            failedSrcs.add(item.src);
            failedSrcReasons.set(item.src, reason);
          }}
          // durationMs=0 → persists; cleared only by an explicit user
          // action or a state update that brings new content.
          showOsd("error", reason, "", null, 0);
          stage.errorTimer = window.setTimeout(() => {{
            stage.errorTimer = null;
            // Looping a fundamentally unplayable single video would just
            // retry forever, so always fall back to idle in single mode.
            if (stage.playState.mode === "single") {{
              showIdle(stage.playState.idle_item);
            }} else {{
              advancePlaylist(1);
            }}
          }}, 3500);
        }};
        stage.video.onloadedmetadata = () => {{
          // Metadata is necessary for fit calculations, but it isn't proof
          // that the codec actually decodes — Chromium fires this for
          // HEVC even though no frame will ever appear. Don't add .ready
          // here; wait for loadeddata.
          const foregroundMode = fillMode === "cover" ? "cover" : "contain";
          fitMedia(stage.video, stage.video.videoWidth || 1, stage.video.videoHeight || 1, foregroundMode);
        }};
        stage.video.onloadeddata = () => {{
          // First frame was actually decoded — the codec works.
          if (stage.firstFrameWatchdog) {{
            window.clearTimeout(stage.firstFrameWatchdog);
            stage.firstFrameWatchdog = null;
          }}
          stage.video.classList.add("ready");
          if (firstFrameReady) firstFrameReady();
          if (state.mode !== "idle" && osdEl.classList.contains("error")) {{
            hideOsd();
          }}
          if (state.mode !== "idle") {{
            clearItemBanner();
          }}
          // Progress watchdog — catches videos that decode their first
          // frame but then can't keep up (e.g. 4K H.264 saturating CPU
          // on the Pi 5). Sample every 1.5s; two consecutive stalls →
          // give up (~3s).
          let lastSampledTime = stage.video.currentTime;
          let stalledChecks = 0;
          // One watchdog per stage, even when a replaced element
          // (recreateMutedVideo) loads its first frame again.
          if (stage.progressWatchdog) {{
            window.clearInterval(stage.progressWatchdog);
          }}
          stage.progressWatchdog = window.setInterval(() => {{
            const v = stage.video;
            if (v.paused || v.ended) {{
              lastSampledTime = v.currentTime;
              stalledChecks = 0;
              return;
            }}
            // Moving either way is progress: a looping video jumps back to
            // its start without ever firing ended, so a short loop (a 12 s
            // cartoon) read as a stall at its first wrap.
            if (Math.abs(v.currentTime - lastSampledTime) > 0.05) {{
              lastSampledTime = v.currentTime;
              stalledChecks = 0;
              return;
            }}
            stalledChecks += 1;
            if (stalledChecks >= 2) {{
              failVideo(describeVideoError(v, item));
            }}
          }}, 1500);
        }};
        stage.video.onerror = () => {{
          failVideo(describeVideoError(stage.video, item));
        }};
        stage.video.onended = () => {{
          const playState = stage.playState;
          if (playState.mode === "single" && !playState.loop) {{
            showIdle(playState.idle_item);
            return;
          }}
          if (isSingleRepeatingVideoList(playState) || loopVideoMode(playState)) {{
            // A looping slideshow video never moves the list by ending:
            // the clock or the interval does.
            return;
          }}
          advancePlaylist(1);
        }};
        // First-frame watchdog — if no frame is decoded within 7s
        // (Chromium silently rejecting the codec, decoder hung, etc.),
        // treat it as unsupported. readyState < HAVE_CURRENT_DATA (2)
        // means nothing has actually been decoded yet.
        stage.firstFrameWatchdog = window.setTimeout(() => {{
          stage.firstFrameWatchdog = null;
          if (stage.video.readyState < 2) {{
            failVideo(describeVideoError(stage.video, item));
          }}
        }}, 7000);
        stage.video.src = item.src;
        stage.video.currentTime = 0;
      }} else if (movingSpecOf(item)) {{
        // A moving picture rests on its prepared clip's first frame; if the
        // clip cannot show it in time, this showing is the plain still.
        readyPromise = prepareMoving(stage, item, () => prepareStill(stage, item, state));
      }} else {{
        readyPromise = prepareStill(stage, item, state);
      }}
      setHud(item, state, perItemSeconds);
      return readyPromise;
    }}

    // A picture on the stage's <img>. Returns the promise renderItem()
    // waits on before activating the stage.
    function prepareStill(stage, item, state) {{
        let readyPromise;
        stage.image.style.display = "block";
        stage.image.onload = () => {{
          fitMedia(stage.image, stage.image.naturalWidth || 1, stage.image.naturalHeight || 1, "contain");
          stage.image.classList.add("ready");
          if (state.mode !== "idle" && osdEl.classList.contains("error")) {{
            hideOsd();
          }}
          // Loaded after its decode wait ran out: it is on screen now.
          // (Loaded in time, renderItem's activate takes the banner down.)
          if (state.mode !== "idle" && stage === getActiveStage()) {{
            clearItemBanner();
          }}
        }};
        stage.image.onerror = () => {{
          showBanner(itemErrorMessage(item), "error");
        }};
        stage.image.src = item.src;
        // Wait for the image to actually decode before renderItem()
        // activates the stage, so the cross-fade never reveals a blank
        // frame while a multi-MB image is still arriving. Settles on
        // decode() (falling back to the load/error events above on
        // browsers without it), on error, or after DECODE_WAIT_MS -
        // whichever comes first. A preloaded image (see preloadAhead())
        // typically resolves immediately.
        readyPromise = new Promise((resolve) => {{
          let settled = false;
          const finish = () => {{
            if (settled) return;
            settled = true;
            resolve();
          }};
          window.setTimeout(finish, DECODE_WAIT_MS);
          if (typeof stage.image.decode === "function") {{
            stage.image.decode().then(finish).catch(finish);
          }} else {{
            stage.image.addEventListener("load", finish, {{ once: true }});
            stage.image.addEventListener("error", finish, {{ once: true }});
          }}
        }});
        return readyPromise;
    }}

    /* =================================================================
       Moving pictures (item.moving: {{clip, segments, gap, random,
       shuffle, sound}}).
       ----------------------------------------------------------------
       A picture with a moving version has ONE prepared file holding each
       of its clips as a segment: the still held, a dissolve into the
       clip, the clip, a dissolve back, the still held; every hold shows
       the same still. The picture rests on that file's <video> PAUSED ON
       A STILL FRAME (time 0 at first), never on the separate still (its
       pixels differ slightly from a video frame). To come alive it picks
       a segment, seeks to its start (a still frame, so the seek cannot
       be seen), plays, and pauses at its stop (a still frame in the
       closing hold). The item is timed exactly like a picture (the clock
       slot, or the interval); a play never moves the list. The waits
       (gap / random) run only while the item is shown and not paused,
       and a play starts only with the segment's length plus 3 s of the
       turn left. Muted at rest; with sound on, a play is heard under the
       frame's own rules (its mute and volume, the music's
       video_mute_override). The state lives on the stage (stage.moving),
       so a lap swap or a list that carries on with the item on screen
       leaves the file and its timers untouched.
       ================================================================= */
    const MOVING_MARGIN_MS = 3000;
    const MOVING_ALWAYS_FIRST_MS = 1000;
    const MOVING_ALWAYS_NEXT_MS = 500;
    const MOVING_DEFAULT_GAP_S = 60;
    // A seek that never reports seeked is taken as landed after this long,
    // so the plays never stop for it.
    const MOVING_SEEK_WAIT_MS = 1000;
    // Where requestVideoFrameCallback is missing, the playhead is read this
    // often during a play, so a pause at a segment's stop overshoots by at
    // most this (the stop is 0.25 s inside a still hold).
    const MOVING_WATCH_MS = 40;
    // A play that has not reached its stop this long after it should have
    // (a stalled decoder) is paused where it is.
    const MOVING_PLAY_GUARD_MS = 5000;
    let movingSoundRefusalLogged = false;
    // The segment last played for each prepared file (by its path), while
    // the page lives: "in order" carries on from it on a later turn, and
    // "shuffle" never plays it twice in a row.
    const movingLastSegment = new Map();

    // A moving version's segments: [start, stop] pairs of seconds with
    // 0 <= start < stop. Unusable pairs are left out.
    function movingSegmentsOf(spec) {{
      if (!spec || !Array.isArray(spec.segments)) return [];
      const out = [];
      for (const pair of spec.segments) {{
        if (!Array.isArray(pair) || pair.length !== 2) continue;
        const start = pair[0];
        const stop = pair[1];
        if (typeof start !== "number" || typeof stop !== "number") continue;
        if (!isFinite(start) || !isFinite(stop) || start < 0 || stop <= start) continue;
        out.push([start, stop]);
      }}
      return out;
    }}

    // The item's moving version, or null (a plain picture): it needs a
    // file and at least one usable segment.
    function movingSpecOf(item) {{
      if (!item || item.kind !== "image" || !item.moving || typeof item.moving !== "object") return null;
      const clip = item.moving.clip;
      if (typeof clip !== "string" || !clip) return null;
      return movingSegmentsOf(item.moving).length ? item.moving : null;
    }}

    function movingClipOf(item) {{
      const spec = movingSpecOf(item);
      return spec ? spec.clip : null;
    }}

    // The same picture, moving or not alike: one showing, not two. (A new
    // file or new segments for it reload at rest; see movingAdoptOnScreen.)
    function sameShowing(a, b) {{
      return !!a && !!b && a.src === b.src && !!movingSpecOf(a) === !!movingSpecOf(b);
    }}

    function sameSegments(a, b) {{
      return JSON.stringify(a) === JSON.stringify(b);
    }}

    // The settings, read defensively; a change applies from the next wait
    // (or the next play, for sound and the choice of segment).
    function movingAdopt(m, item) {{
      const spec = movingSpecOf(item) || {{}};
      const gap = spec.gap;
      if (gap === "turn") {{
        m.gap = "turn";
      }} else if (typeof gap === "number" && isFinite(gap) && gap >= 0) {{
        m.gap = gap;
      }} else {{
        m.gap = MOVING_DEFAULT_GAP_S;
      }}
      m.random = spec.random !== false;
      m.shuffle = spec.shuffle !== false;
      m.sound = spec.sound === true;
      m.item = item;
    }}

    // A list that carries on with the moving picture on screen hands it
    // its (possibly new) settings without touching the file. A new file or
    // new segments (a clip added or removed) reload at rest, never in the
    // middle of a play.
    function movingAdoptOnScreen(item) {{
      const m = getActiveStage().moving;
      const spec = movingSpecOf(item);
      if (!m || !spec) return;
      movingAdopt(m, item);
      lastPaintedClip = spec.clip;
      const segments = movingSegmentsOf(spec);
      const target = m.reloadTo || {{ clip: m.clip, segments: m.segments }};
      if (spec.clip === target.clip && sameSegments(segments, target.segments)) return;
      if (spec.clip === m.clip && !m.reloadTo) {{
        // The same file with other segments: nothing to load.
        m.segments = segments;
        m.nextSegment = null;
        return;
      }}
      m.reloadTo = {{ clip: spec.clip, segments }};
      movingSwap(m);
    }}

    // Which segment plays next (the contract's rule): the only one; at
    // random among the others than the one just played; or the next in
    // order after the one last played for this file, from the first.
    function movingChooseSegment(m) {{
      const n = m.segments.length;
      if (n <= 1) return 0;
      const last = movingLastSegment.has(m.clip) ? movingLastSegment.get(m.clip) : -1;
      if (!m.shuffle) return (last + 1) % n;
      if (last < 0 || last >= n) return Math.min(n - 1, Math.floor(Math.random() * n));
      const pick = Math.min(n - 2, Math.floor(Math.random() * (n - 1)));
      return pick >= last ? pick + 1 : pick;
    }}

    // The segment the next play uses, chosen once and kept until it plays
    // (so "Once a turn" times the play by the segment that will play).
    function movingNextSegment(m) {{
      if (m.nextSegment === null || m.nextSegment >= m.segments.length) {{
        m.nextSegment = movingChooseSegment(m);
      }}
      return m.nextSegment;
    }}

    function movingLengthMs(m, index) {{
      const seg = m.segments[index];
      return seg ? (seg[1] - seg[0]) * 1000 : null;
    }}

    function movingUniform(lo, hi) {{
      return lo + Math.random() * Math.max(0, hi - lo);
    }}

    // When the turn of the item on screen ends (a Date.now() time), or
    // Infinity when nothing will move it on (a one-picture list). Synced:
    // the next clock boundary, carried on through the slots ahead that
    // hold the same showing. Free-running: the interval's next tick.
    function movingTurnEndMs(item) {{
      const now = Date.now();
      if (syncActive()) {{
        const items = activeState.items;
        const ms = syncIntervalMs();
        let end = (Math.floor(now / ms) + 1) * ms;
        const slot = syncClockSlot();
        if (!sameShowing(items[slot], item)) return end;
        for (let k = 1; k < items.length; k++) {{
          if (!sameShowing(items[(slot + k) % items.length], item)) return end;
          end += ms;
        }}
        return Infinity;
      }}
      if (!intervalHandle || !(imageAdvancePeriodMs > 0)) return Infinity;
      const elapsed = Math.max(0, now - imageAdvanceStartMs);
      return imageAdvanceStartMs + (Math.floor(elapsed / imageAdvancePeriodMs) + 1) * imageAdvancePeriodMs;
    }}

    // The wait before the first play of a showing (null: no play).
    function movingFirstWaitMs(m) {{
      if (m.gap === "turn") {{
        // One play per showing, somewhere between 3 s in and late enough
        // that the chosen segment ends 3 s before the turn does.
        const length = movingLengthMs(m, movingNextSegment(m));
        if (length === null) return null;
        const end = movingTurnEndMs(m.item);
        const turnMs = isFinite(end)
          ? end - Date.now()
          : (Number(activeState && activeState.interval) || 5) * 1000;
        const lo = MOVING_MARGIN_MS;
        const hi = turnMs - length - MOVING_MARGIN_MS;
        if (hi < lo) return null;
        return m.random ? movingUniform(lo, hi) : (lo + hi) / 2;
      }}
      if (m.gap === 0) return MOVING_ALWAYS_FIRST_MS;
      const gapMs = m.gap * 1000;
      if (!m.random) return gapMs;
      const lo = Math.max(MOVING_MARGIN_MS, 0.3 * gapMs);
      return movingUniform(lo, Math.max(lo, gapMs));
    }}

    // The wait after a play has ended (null: no more plays this showing).
    function movingNextWaitMs(m) {{
      if (m.gap === "turn") return null;
      if (m.gap === 0) return MOVING_ALWAYS_NEXT_MS;
      const gapMs = m.gap * 1000;
      return m.random ? movingUniform(0.5 * gapMs, 1.5 * gapMs) : gapMs;
    }}

    function movingRunning(m) {{
      return !!m && m.stage.moving === m && m.shown && !m.frozen && !m.left;
    }}

    // Arms a wait of ms, or, while the item is paused or not yet shown,
    // holds it until it can run.
    function movingWait(m, ms) {{
      if (m.timer) {{
        window.clearTimeout(m.timer);
        m.timer = null;
      }}
      m.waitMs = ms;
      if (ms === null || !movingRunning(m)) return;
      m.dueAt = Date.now() + ms;
      m.timer = window.setTimeout(() => {{
        m.timer = null;
        m.waitMs = null;
        movingPlay(m);
      }}, ms);
    }}

    // Muted at rest and whenever sound is off; with sound on, a play is
    // heard as any video on this frame would be.
    function movingSetSound(m, state) {{
      const v = m.stage.video;
      const s = state || activeState || {{}};
      const heard = m.playing && m.sound && !m.soundRefused && !s.muted && !s.video_mute_override;
      v.dataset.desiredMuted = "true";
      v.dataset.desiredVolume = "0";
      v.muted = !heard;
      v.volume = heard ? Math.max(0, Math.min(1, (s.volume || 0) / 100)) : 0;
    }}

    function logMovingSoundRefused() {{
      if (movingSoundRefusalLogged) return;
      movingSoundRefusalLogged = true;
      const detail = "play with sound refused; played muted";
      try {{ console.warn("[moving-picture] " + detail); }} catch (_) {{}}
      if (!eventEndpoint) return;
      try {{
        fetch(eventEndpoint, {{
          method: "POST",
          headers: {{"Content-Type": "application/json"}},
          body: JSON.stringify({{type: "moving_picture", detail: detail}}),
          keepalive: true,
        }}).catch(() => {{}});
      }} catch (_) {{ /* ignore */ }}
    }}

    function movingStopWatch(m) {{
      m.watchToken += 1;
      if (m.watchHandle) {{
        window.clearInterval(m.watchHandle);
        m.watchHandle = null;
      }}
      if (m.guard) {{
        window.clearTimeout(m.guard);
        m.guard = null;
      }}
    }}

    // Watches the playhead during a play and pauses it at the segment's
    // stop: on every frame Chromium presents (requestVideoFrameCallback),
    // else every MOVING_WATCH_MS (timeupdate alone can be 250 ms apart).
    // A guard pauses a play that stalls short of its stop.
    function movingWatch(m) {{
      movingStopWatch(m);
      const v = m.stage.video;
      const token = m.watchToken;
      const stop = m.segments[m.playingSegment][1];
      const reached = (t) => {{
        if (token !== m.watchToken || !m.playing) return true;
        if (t >= stop) {{
          movingStopped(m);
          return true;
        }}
        return false;
      }};
      if (typeof v.requestVideoFrameCallback === "function") {{
        const onFrame = (_now, meta) => {{
          const t = meta && typeof meta.mediaTime === "number" ? meta.mediaTime : v.currentTime;
          if (!reached(t) && token === m.watchToken) v.requestVideoFrameCallback(onFrame);
        }};
        v.requestVideoFrameCallback(onFrame);
      }} else {{
        m.watchHandle = window.setInterval(() => {{ reached(v.currentTime); }}, MOVING_WATCH_MS);
      }}
      const leftMs = Math.max(0, (stop - (Number(v.currentTime) || 0)) * 1000);
      m.guard = window.setTimeout(() => {{
        m.guard = null;
        if (token === m.watchToken && m.playing) movingStopped(m);
      }}, leftMs + MOVING_PLAY_GUARD_MS);
    }}

    function movingStartPlayback(m) {{
      const v = m.stage.video;
      const started = v.play();
      noteSound(v);
      if (started && typeof started.catch === "function") {{
        started.catch(() => movingPlayRefused(m, v));
      }}
      movingWatch(m);
    }}

    // play() was refused: with sound, Chromium's autoplay rules; play it
    // muted instead (logged once). Refused muted too: skip this play, the
    // waits carry on. Never stalls.
    function movingPlayRefused(m, v) {{
      if (m.stage.moving !== m || m.stage.video !== v || !m.playing) return;
      if (!v.muted) {{
        logMovingSoundRefused();
        m.soundRefused = true;
        v.muted = true;
        v.volume = 0;
        const again = v.play();
        if (again && typeof again.catch === "function") {{
          again.catch(() => movingPlayRefused(m, v));
        }}
        return;
      }}
      movingStopWatch(m);
      m.playing = false;
      m.soundRefused = false;
      movingWait(m, movingNextWaitMs(m));
    }}

    function movingSeekTo(m, seconds) {{
      const v = m.stage.video;
      m.seeking = true;
      if (m.seekTimer) window.clearTimeout(m.seekTimer);
      m.seekTimer = window.setTimeout(() => movingSeeked(m), MOVING_SEEK_WAIT_MS);
      v.currentTime = seconds;
    }}

    // A play: the chosen segment, from its start (a still frame) to its
    // stop (a still frame). The seek happens paused, and Chromium keeps the
    // frame it shows until the seek has its own, so nothing changes on
    // screen until the play does.
    function movingPlay(m) {{
      if (!movingRunning(m) || m.playing || m.broken) return;
      if (m.seeking || m.swapping) {{
        // On a still frame (or on the new element) first.
        m.playWhenSettled = true;
        return;
      }}
      const index = movingNextSegment(m);
      const length = movingLengthMs(m, index);
      // Too little of the turn left for a whole play: none this showing
      // (any later moment would have even less).
      if (length === null || movingTurnEndMs(m.item) - Date.now() < length + MOVING_MARGIN_MS) return;
      const v = m.stage.video;
      const start = m.segments[index][0];
      m.playing = true;
      m.playingSegment = index;
      m.nextSegment = null;
      m.soundRefused = false;
      movingLastSegment.set(m.clip, index);
      if (Math.abs((Number(v.currentTime) || 0) - start) < 0.001) {{
        movingSetSound(m);
        movingStartPlayback(m);
      }} else {{
        movingSeekTo(m, start);
      }}
    }}

    // The playhead reached the segment's stop: pause there (a still
    // frame) and rest. Muted again at once.
    function movingStopped(m) {{
      if (m.stage.moving !== m || !m.playing) return;
      movingStopWatch(m);
      try {{ m.stage.video.pause(); }} catch (_) {{}}
      m.playing = false;
      m.soundRefused = false;
      m.plays += 1;
      movingSetSound(m);
      if (m.swapPending || m.reloadTo) movingSwap(m);
      movingWait(m, movingNextWaitMs(m));
    }}

    // The file ended before the segment's stop: back to time 0 (a still
    // frame), paused.
    function movingEnded(m) {{
      if (m.stage.moving !== m) return;
      const v = m.stage.video;
      const wasPlaying = m.playing;
      movingStopWatch(m);
      m.playing = false;
      m.soundRefused = false;
      if (wasPlaying) m.plays += 1;
      movingSetSound(m);
      try {{ v.pause(); }} catch (_) {{}}
      movingSeekTo(m, 0);
      movingWait(m, movingNextWaitMs(m));
    }}

    function movingSeeked(m) {{
      if (m.seekTimer) {{
        window.clearTimeout(m.seekTimer);
        m.seekTimer = null;
      }}
      if (!m.seeking || m.stage.moving !== m) return;
      m.seeking = false;
      if (m.playing) {{
        // On the segment's start: play (unless paused meanwhile; the
        // thaw starts it).
        if (!m.frozen) {{
          movingSetSound(m);
          movingStartPlayback(m);
        }}
        return;
      }}
      if (m.swapPending || m.reloadTo) {{
        movingSwap(m);
      }} else if (m.playWhenSettled) {{
        m.playWhenSettled = false;
        movingPlay(m);
      }}
    }}

    // The item is on screen (its stage just activated): the first wait
    // starts now, held if the slideshow is paused (a peek while paused).
    function movingShow(stage) {{
      const m = stage.moving;
      if (!m || m.shown) return;
      m.shown = true;
      m.frozen = syncActive() && syncPaused;
      movingWait(m, movingFirstWaitMs(m));
    }}

    // The item left the screen (another stage took over): no more plays.
    // A play in flight still stops at its segment's stop under the
    // cross-fade; resetStage frees it.
    function movingLeave(stage) {{
      const m = stage && stage.moving;
      if (!m) return;
      m.left = true;
      if (m.timer) {{
        window.clearTimeout(m.timer);
        m.timer = null;
      }}
    }}

    function movingRelease(stage) {{
      const m = stage.moving;
      if (!m) return;
      stage.moving = null;
      m.left = true;
      movingStopWatch(m);
      if (m.timer) window.clearTimeout(m.timer);
      if (m.seekTimer) window.clearTimeout(m.seekTimer);
      m.timer = null;
      m.seekTimer = null;
      if (m.swapAbort) m.swapAbort();
    }}

    // The person's pause: the waits and a play in flight stop where they
    // are; movingThaw carries on from there.
    function movingFreeze(stage) {{
      const m = stage && stage.moving;
      if (!m || m.frozen) return;
      m.frozen = true;
      if (m.timer) {{
        window.clearTimeout(m.timer);
        m.timer = null;
        m.waitMs = Math.max(0, m.dueAt - Date.now());
      }}
      if (m.playing) {{
        movingStopWatch(m);
        try {{ stage.video.pause(); }} catch (_) {{}}
      }}
    }}

    function movingThaw(stage) {{
      const m = stage && stage.moving;
      if (!m || !m.frozen) return;
      m.frozen = false;
      if (!m.shown || m.left) return;
      if (m.playing) {{
        // Still seeking to the start: seeked starts it.
        if (m.seeking) return;
        movingSetSound(m);
        movingStartPlayback(m);
      }} else {{
        movingWait(m, m.waitMs);
      }}
    }}

    function movingFrozen(stage) {{
      return !!(stage && stage.moving && stage.moving.frozen);
    }}

    // The <video> handlers a moving file carries (moved to a replacement).
    const MOVING_VIDEO_HANDLERS = ["onloadedmetadata", "onloadeddata", "onended", "onerror", "onseeked"];

    // Replaces the stage's element with a new one, at rest only (a play in
    // flight finishes first). Two reasons: the music's override turned on
    // while a file that has played with sound is on screen (only a new
    // element frees Chromium's audio sink; see recreateMutedVideo), or the
    // item's file changed (m.reloadTo: a clip added or removed). Without a
    // jump: the new element loads its file on time 0 (a still frame) UNDER
    // the old one, which stays on top showing the same still until the new
    // one has painted; then the old one goes. The handlers, timers and
    // resting state carry on unchanged.
    function movingSwap(m) {{
      const stage = m.stage;
      if (stage.moving !== m || m.swapping) return;
      if (m.playing || m.seeking) {{
        m.swapPending = true;
        return;
      }}
      m.swapPending = false;
      const old = stage.video;
      const target = m.reloadTo;
      const src = target ? target.clip : (old.currentSrc || old.src || "");
      if (!src || !old.parentNode) {{
        m.reloadTo = null;
        return;
      }}
      m.swapping = true;
      const fresh = document.createElement("video");
      fresh.id = old.id;
      fresh.className = old.className;
      fresh.muted = true;
      fresh.volume = 0;
      fresh.playsInline = true;
      fresh.setAttribute("playsinline", "");
      fresh.preload = "auto";
      fresh.loop = false;
      fresh.style.cssText = old.style.cssText;
      fresh.style.display = "block";
      fresh.dataset.desiredMuted = "true";
      fresh.dataset.desiredVolume = "0";
      let guard = null;
      const drop = () => {{
        fresh.onloadedmetadata = null;
        fresh.onloadeddata = null;
        fresh.onerror = null;
        try {{ fresh.pause(); }} catch (_) {{}}
        fresh.removeAttribute("src");
        try {{ fresh.load(); }} catch (_) {{}}
        if (fresh.parentNode) {{
          try {{ fresh.parentNode.removeChild(fresh); }} catch (_) {{}}
        }}
      }};
      const done = (ok) => {{
        if (!m.swapping) return;
        m.swapping = false;
        m.swapAbort = null;
        if (guard) window.clearTimeout(guard);
        if (m.reloadTo === target) m.reloadTo = null;
        if (!ok || stage.moving !== m || stage.video !== old) {{
          // Not in time (or the item left): keep the old element and file.
          drop();
        }} else {{
          fresh.onloadedmetadata = null;
          fresh.onloadeddata = null;
          fresh.onerror = null;
          for (const name of MOVING_VIDEO_HANDLERS) {{
            fresh[name] = old[name] || null;
            old[name] = null;
          }}
          stage.video = fresh;
          if (target) {{
            m.clip = target.clip;
            m.segments = target.segments;
            m.nextSegment = null;
          }}
          try {{ old.pause(); }} catch (_) {{}}
          old.removeAttribute("src");
          try {{ old.load(); }} catch (_) {{}}
          if (old.parentNode) {{
            try {{ old.parentNode.removeChild(old); }} catch (_) {{}}
          }}
          try {{ audioVis.swapVideo(old, fresh); }} catch (_) {{}}
        }}
        if (stage.moving !== m) return;
        if (m.reloadTo) {{
          // A newer file arrived meanwhile.
          movingSwap(m);
        }} else if (m.playWhenSettled) {{
          m.playWhenSettled = false;
          movingPlay(m);
        }}
      }};
      m.swapAbort = () => done(false);
      guard = window.setTimeout(() => done(false), 7000);
      fresh.onloadedmetadata = () => {{
        fitMedia(fresh, fresh.videoWidth || 1, fresh.videoHeight || 1, "contain");
      }};
      fresh.onloadeddata = () => {{
        window.requestAnimationFrame(() => window.requestAnimationFrame(() => done(true)));
      }};
      fresh.onerror = () => done(false);
      old.parentNode.insertBefore(fresh, old);
      fresh.src = src;
      fresh.currentTime = 0;
    }}

    // Puts the prepared file on the stage's <video>, muted, not looping,
    // paused at time 0 (a still frame). The promise settles once that frame
    // is decoded and has had two frames to reach the screen, so the
    // cross-fade shows it; on an error or after DECODE_WAIT_MS this showing
    // falls back to the plain still (fallback()), quietly.
    function prepareMoving(stage, item, fallbackToStill) {{
      const v = stage.video;
      const spec = movingSpecOf(item);
      const m = {{
        stage, item, clip: spec.clip, segments: movingSegmentsOf(spec),
        gap: MOVING_DEFAULT_GAP_S, random: true, shuffle: true, sound: false,
        timer: null, waitMs: null, dueAt: 0, shown: false, left: false, frozen: false,
        playing: false, playingSegment: null, nextSegment: null,
        seeking: false, seekTimer: null, watchHandle: null, watchToken: 0, guard: null,
        soundRefused: false, playWhenSettled: false,
        swapPending: false, swapping: false, swapAbort: null, reloadTo: null, broken: false, plays: 0,
      }};
      movingAdopt(m, item);
      stage.moving = m;
      v.style.display = "block";
      v.loop = false;
      v.preload = "auto";
      v.dataset.desiredMuted = "true";
      v.dataset.desiredVolume = "0";
      v.muted = true;
      v.volume = 0;
      return new Promise((resolve) => {{
        let settled = false;
        const fallback = () => {{
          if (settled) return;
          settled = true;
          window.clearTimeout(waitHandle);
          if (stage.moving !== m) {{
            resolve();
            return;
          }}
          movingRelease(stage);
          for (const name of MOVING_VIDEO_HANDLERS) v[name] = null;
          try {{ v.pause(); }} catch (_) {{}}
          v.removeAttribute("src");
          try {{ v.load(); }} catch (_) {{}}
          v.classList.remove("ready");
          v.style.display = "none";
          fallbackToStill().then(resolve, resolve);
        }};
        const ready = () => {{
          if (settled) return;
          settled = true;
          window.clearTimeout(waitHandle);
          resolve();
        }};
        const waitHandle = window.setTimeout(fallback, DECODE_WAIT_MS);
        v.onloadedmetadata = () => {{
          const el = stage.video;
          fitMedia(el, el.videoWidth || 1, el.videoHeight || 1, "contain");
        }};
        v.onloadeddata = () => {{
          if (settled) return;
          stage.video.classList.add("ready");
          window.requestAnimationFrame(() => window.requestAnimationFrame(ready));
        }};
        v.onerror = () => {{
          if (!settled) {{
            fallback();
            return;
          }}
          // Failed after it showed: it stays on the frame it has, with no
          // more plays this showing. No error on screen.
          m.broken = true;
          m.playing = false;
          movingStopWatch(m);
          if (m.timer) {{
            window.clearTimeout(m.timer);
            m.timer = null;
          }}
          movingSetSound(m);
        }};
        v.onended = () => movingEnded(m);
        v.onseeked = () => movingSeeked(m);
        v.src = m.clip;
        v.currentTime = 0;
      }});
    }}

    /* =================================================================
       Audio visualizer (Butterchurn / MilkDrop port).
       ----------------------------------------------------------------
       Drives a WebGL canvas via Butterchurn, fed by a silent <audio>
       element decoding the same source as the audible <video>. The
       audible audio is still produced by the existing <video>; the
       silent decode path exists purely to feed FFT data into
       Butterchurn's AnalyserNode hookup.
       ----------------------------------------------------------------
       Why parallel decode rather than tapping the <video>:
         createMediaElementSource on a <video> seizes the element's
         audio output - we'd lose audibility. A second silent decoder
         is the canonical workaround. Drift between the two streams
         is <150ms on Pi 5; we resync every 1.5s if it grows.
       ----------------------------------------------------------------
       Rotation: the wrapper is rotated via CSS. Butterchurn paints
       in the wrapper's post-rotation coordinate space, so a portrait
       Pi gets a portrait visualization with no extra math.
       ----------------------------------------------------------------
       Preset cycling: a curated subset of the bundled presets that
       skips the GPU-heaviest. Cycles every 45s + on track change.
       ================================================================= */
    const audioVis = (() => {{
      const root = document.getElementById("audioVis");
      const canvas = document.getElementById("audioVisCanvas");
      const artEl = document.getElementById("audioVisArt");
      const trackNameEl = document.getElementById("audioVisTrackName");
      let trackNameTimer = null;

      // Pretty filename: drop the extension, swap underscores for
      // spaces, trim leading "NN. " or "NN - " track-number prefixes.
      // Falls back to the raw label if anything's wrong.
      function prettyTrackName(label) {{
        if (!label || typeof label !== "string") return "";
        let s = label.replace(/\.[a-z0-9]{{1,5}}$/i, "");  // drop extension
        s = s.replace(/_/g, " ");
        s = s.replace(/^\s*\d{{1,3}}\s*[\.\-_]\s*/, "");   // strip "01. " / "12 - "
        return s.trim() || label;
      }}

      function showTrackName(label) {{
        if (!trackNameEl) return;
        trackNameEl.textContent = prettyTrackName(label);
        trackNameEl.classList.add("is-visible");
        if (trackNameTimer) {{
          window.clearTimeout(trackNameTimer);
        }}
        trackNameTimer = window.setTimeout(() => {{
          if (trackNameEl) trackNameEl.classList.remove("is-visible");
          trackNameTimer = null;
        }}, 5000);
      }}

      function hideTrackName() {{
        if (trackNameTimer) {{
          window.clearTimeout(trackNameTimer);
          trackNameTimer = null;
        }}
        if (trackNameEl) trackNameEl.classList.remove("is-visible");
      }}

      let audioCtx = null;
      let analyserAudio = null;
      let analyserSrc = null;
      let viz = null;
      let presets = null;
      let presetNames = [];
      let presetIdx = 0;
      let presetCycleHandle = null;
      const PRESET_CYCLE_MS = 5000;

      let active = false;
      let videoEl = null;
      let item = null;
      let rafHandle = null;
      // Performance scaffolding. Pi 5 GPU runs simple presets fine
      // at 1:1, but heavy shader presets stall to single digits FPS.
      // Render at a fixed lower resolution and upscale via CSS - cuts
      // shader work proportionally to the area ratio. The canvas
      // CSS size still fills the wrapper so the visual is fullscreen.
      const RENDER_SCALE = 0.4;     // 40% of viewport pixels (~16% of native shader work)
      const TARGET_FPS = 60;
      // Butterchurn warp/comp mesh density. Default is 48; 16 cuts
      // vertex-shader work to ~11% of default. Milkdrop's coarser
      // warp grid is visually indistinguishable from 24 or 48 once
      // CSS upscaling is applied on top, so we trade vertices for
      // headroom on 4K targets.
      const VIZ_MESH_SIZE = 16;
      // Absolute cap on the visualizer's backing-store pixel count.
      // On a 1080p frame, viewport * dpr * RENDER_SCALE already lands
      // under this (~330k pixels at dpr=1). On a 4K frame (43" TVs)
      // the uncapped math runs to ~6M pixels at dpr=2 - way above
      // the V3D core's sustainable Butterchurn shader budget. 854x480
      // (~410k pixels) keeps the cap below the 1080p case so even
      // the 4K frames stay in the same shader-work envelope. CSS
      // upscales the canvas back to fullscreen and the blur is
      // invisible against Milkdrop's already-blurry feedback patterns.
      const VIZ_MAX_PIXELS = 854 * 480;

      // Compute the visualizer canvas backing-store size for the
      // current viewport, applying both the RENDER_SCALE downscale
      // and the absolute pixel cap. Returns an object with w/h
      // (backing-store), viewW/viewH (CSS layout, rotation-aware),
      // and dpr.
      function computeVizCanvasSize() {{
        const dpr = Math.min(window.devicePixelRatio || 1, 2);
        const rot = (({rotation_degrees} % 360) + 360) % 360;
        const viewW = (rot === 90 || rot === 270) ? window.innerHeight : window.innerWidth;
        const viewH = (rot === 90 || rot === 270) ? window.innerWidth : window.innerHeight;
        let w = Math.max(1, Math.round(viewW * dpr * RENDER_SCALE));
        let h = Math.max(1, Math.round(viewH * dpr * RENDER_SCALE));
        const product = w * h;
        if (product > VIZ_MAX_PIXELS) {{
          const factor = Math.sqrt(VIZ_MAX_PIXELS / product);
          w = Math.max(1, Math.round(w * factor));
          h = Math.max(1, Math.round(h * factor));
        }}
        return {{ w, h, viewW, viewH, dpr }};
      }}
      const FRAME_MIN_MS = 1000 / TARGET_FPS;
      let lastFrameTime = 0;
      // FPS sampling - measured over a 4-second window after each
      // preset load and reported to journalctl. No auto-blacklist;
      // the operator picks which presets to keep based on the logs.
      const FPS_SAMPLE_MS = 4000;
      let presetSampleStart = 0;
      let presetFrameCount = 0;

      function libAvailable() {{
        return !!(window.butterchurn && window.butterchurnPresets);
      }}


      // Maintenance chord: Ctrl+Alt+Backspace twice within 3s asks the
      // client to stop the kiosk units (piframe-vnc + piframe-client)
      // so the frame drops to the tty1 login prompt for a plugged-in
      // keyboard. cage swallows the VT-switch keys, so this is the
      // only way to reach a console on-device while the kiosk is up.
      // Double-press guards against a stray keypress; the first press
      // shows a short on-screen hint. Handled in piframe_client.py's
      // _BrowserEventHandler ("maintenance_console").
      let maintenanceArmedAt = 0;
      function showMaintenanceHint(text) {{
        let el = document.getElementById("maintenanceHint");
        if (!el) {{
          el = document.createElement("div");
          el.id = "maintenanceHint";
          el.style.cssText = "position:fixed;left:50%;top:50%;transform:translate(-50%,-50%);"
            + "padding:16px 24px;background:rgba(0,0,0,0.8);color:#fff;font:600 28px/1.3 sans-serif;"
            + "border-radius:12px;z-index:99999;text-align:center;pointer-events:none;";
          document.body.appendChild(el);
        }}
        el.textContent = text;
        el.style.display = "block";
        clearTimeout(showMaintenanceHint._t);
        showMaintenanceHint._t = setTimeout(() => {{ el.style.display = "none"; }}, 3000);
      }}
      window.addEventListener("keydown", (ev) => {{
        if (!(ev.ctrlKey && ev.altKey && ev.key === "Backspace")) return;
        ev.preventDefault();
        const now = Date.now();
        if (now - maintenanceArmedAt > 3000) {{
          maintenanceArmedAt = now;
          showMaintenanceHint("Press Ctrl+Alt+Backspace again to stop the kiosk");
          return;
        }}
        maintenanceArmedAt = 0;
        showMaintenanceHint("Stopping kiosk - console on tty1");
        if (!eventEndpoint) return;
        try {{
          fetch(eventEndpoint, {{
            method: "POST",
            headers: {{"Content-Type": "application/json"}},
            body: JSON.stringify({{ type: "maintenance_console" }}),
            keepalive: true,
          }}).catch(() => {{}});
        }} catch (_) {{}}
      }}, true);

      function vizDiag(stage, detail) {{
        // Surface visualizer init / runtime status to the parent
        // process so we can diagnose blue-screen failures over the
        // existing browser-event channel.
        const payload = {{
          type: "audio_visualizer_status",
          stage: String(stage || ""),
          detail: detail == null ? "" : String(detail),
          has_butterchurn: !!window.butterchurn,
          has_presets: !!window.butterchurnPresets,
          ua: navigator.userAgent,
        }};
        try {{ console.log("[audioVis]", payload); }} catch (_) {{}}
        if (!eventEndpoint) return;
        try {{
          fetch(eventEndpoint, {{
            method: "POST",
            headers: {{"Content-Type": "application/json"}},
            body: JSON.stringify(payload),
            keepalive: true,
          }}).catch(() => {{}});
        }} catch (_) {{}}
      }}

      function paintVizError(message) {{
        // When init fails, paint the failure reason onto the canvas
        // (using its 2D context separately from any GL context that
        // may already be lost). Operators see it on screen instead
        // of a silent blue.
        if (!canvas) return;
        try {{
          const c = canvas.getContext("2d");
          if (!c) return;
          const dpr = Math.min(window.devicePixelRatio || 1, 2);
          const rot = (({rotation_degrees} % 360) + 360) % 360;
          const w = (rot === 90 || rot === 270) ? window.innerHeight : window.innerWidth;
          const h = (rot === 90 || rot === 270) ? window.innerWidth : window.innerHeight;
          canvas.width = Math.round(w * dpr);
          canvas.height = Math.round(h * dpr);
          c.setTransform(dpr, 0, 0, dpr, 0, 0);
          c.fillStyle = "#080612";
          c.fillRect(0, 0, w, h);
          c.fillStyle = "rgba(255,255,255,0.85)";
          c.font = "16px system-ui, sans-serif";
          c.textAlign = "center";
          c.textBaseline = "middle";
          c.fillText("Audio visualizer unavailable", w / 2, h / 2 - 14);
          c.fillStyle = "rgba(255,255,255,0.55)";
          c.font = "12px monospace";
          c.fillText(String(message || ""), w / 2, h / 2 + 14);
        }} catch (_) {{}}
      }}

      function pickPresetNames(allMap) {{
        // Curated calm allow-list, hand-matched against the actual
        // butterchurn-presets v2.4.7 bundle (~85 presets). Names
        // chosen on two signals:
        //   - "calm" thematic words in the filename (drift, frosty,
        //     glass, stormy sea, organic, glowsticks, songflower,
        //     reaction diffusion, etc.).
        //   - Author trends: Eo.S. + Amandio C. consistently calm;
        //     Martin's slower titles (excluding "extreme heat"-type
        //     names); Geiss's reaction-diffusion + radial work.
        // Specific titles excluded that match an author prefix but
        // are clearly fast (e.g. martin's "extreme heat", "disco
        // mix", "acid wiring", "chain breaker", "fruit machine").
        // Fall back to all-presets if the bundle has shifted under
        // us so the visualizer never goes silent.
        // Operator's hand-picked favorites injected by the Python
        // template (single source of truth via piframe_client.py
        // AUDIO_VISUALIZER_PRESETS - same list also reported to the
        // orchestrator in the heartbeat). Falls back to all presets
        // if the bundle has shifted under us so the visualizer never
        // goes silent.
        const NAMED_ALLOW = {visualizer_presets_json};
        const all = Object.keys(allMap);
        const curated = all.filter((n) => {{
          const low = n.toLowerCase();
          for (const allow of NAMED_ALLOW) {{
            if (low.includes(allow.toLowerCase())) return true;
          }}
          return false;
        }});
        return curated.length ? curated : all;
      }}

      function ensureViz() {{
        if (viz) return true;
        if (!libAvailable()) {{
          vizDiag("lib_missing", "butterchurn or presets bundle didn't load");
          paintVizError("vendor scripts didn't load");
          return false;
        }}
        // Probe WebGL availability up front so we get a useful error
        // message instead of "createVisualizer threw." Also report
        // which renderer Chromium picked - SwiftShader / ANGLE
        // software fallbacks are valid WebGL contexts but render on
        // CPU at fractional speed, so the diag log distinguishes
        // hardware paths from software ones.
        try {{
          const probe = document.createElement("canvas");
          const gl = probe.getContext("webgl2") || probe.getContext("webgl");
          if (!gl) {{
            vizDiag("webgl_unavailable", "no WebGL context");
            paintVizError("WebGL unavailable on this device");
            return false;
          }}
          let rendererInfo = "unknown";
          try {{
            const dbg = gl.getExtension("WEBGL_debug_renderer_info");
            if (dbg) {{
              const vendor = gl.getParameter(dbg.UNMASKED_VENDOR_WEBGL);
              const renderer = gl.getParameter(dbg.UNMASKED_RENDERER_WEBGL);
              rendererInfo = String(vendor || "?") + " | " + String(renderer || "?");
            }} else {{
              rendererInfo = "vendor=" + gl.getParameter(gl.VENDOR)
                + " renderer=" + gl.getParameter(gl.RENDERER);
            }}
          }} catch (_) {{}}
          vizDiag("webgl_renderer", rendererInfo);
        }} catch (probeErr) {{
          vizDiag("webgl_probe_threw", probeErr && probeErr.message);
          paintVizError("WebGL probe failed: " + (probeErr && probeErr.message || ""));
          return false;
        }}
        try {{
          const Ctx = window.AudioContext || window.webkitAudioContext;
          if (!Ctx) {{
            vizDiag("audio_ctx_missing", "no AudioContext constructor");
            paintVizError("AudioContext unavailable");
            return false;
          }}
          audioCtx = new Ctx();
          analyserAudio = document.createElement("audio");
          analyserAudio.crossOrigin = "anonymous";
          // CRITICAL: do NOT set muted=true or volume=0. Chromium's
          // MediaElementAudioSourceNode skips actual decoding when the
          // element has no audible destination, which makes the
          // AnalyserNode read all zeros (every reactivity_heartbeat
          // sample landed at max=0 with this on). The element's
          // audio output is already diverted away from the default
          // sink the moment we connect it to a Web Audio source node
          // - Chromium stops routing it to speakers automatically.
          // No redundant muting needed.
          analyserAudio.preload = "auto";
          analyserAudio.style.display = "none";
          document.body.appendChild(analyserAudio);
          analyserSrc = audioCtx.createMediaElementSource(analyserAudio);

          const sz = computeVizCanvasSize();
          root.style.width = sz.viewW + "px";
          root.style.height = sz.viewH + "px";
          // Backing-store size driven by computeVizCanvasSize so the
          // VIZ_MAX_PIXELS cap kicks in on 4K frames. CSS scales the
          // canvas back up to fill its wrapper.
          canvas.width = sz.w;
          canvas.height = sz.h;
          const dpr = sz.dpr;

          // The vendored butterchurn UMD wraps its export under
          // `.default` (webpack's namespace marker). We tolerate
          // either shape so a future bundle change doesn't break us.
          const Butterchurn = (window.butterchurn && window.butterchurn.default)
            || window.butterchurn;
          if (!Butterchurn || typeof Butterchurn.createVisualizer !== "function") {{
            vizDiag("api_shape_unexpected",
              "shape=" + (Butterchurn ? Object.keys(Butterchurn).join(",") : "null"));
            paintVizError("Butterchurn API mismatch");
            return false;
          }}
          // pixelRatio: 1 is intentional. We've already applied the
          // device-pixel-ratio in computeVizCanvasSize when sizing the
          // canvas backing store; passing dpr here a second time made
          // Butterchurn inflate its internal render targets by another
          // factor of dpr (so a 854x480 canvas on a 4K screen with
          // dpr=2 ended up with 1708x960 internal buffers - quietly
          // undoing the VIZ_MAX_PIXELS cap). The canvas itself IS the
          // final render target as far as Butterchurn is concerned.
          viz = Butterchurn.createVisualizer(audioCtx, canvas, {{
            width: canvas.width,
            height: canvas.height,
            pixelRatio: 1,
            meshWidth: VIZ_MESH_SIZE,
            meshHeight: VIZ_MESH_SIZE,
          }});
          viz.connectAudio(analyserSrc);

          // Presets bundle exports the class directly (CommonJS path)
          // but we accept either shape for symmetry.
          const Presets = (window.butterchurnPresets && window.butterchurnPresets.default)
            || window.butterchurnPresets;
          if (!Presets || typeof Presets.getPresets !== "function") {{
            vizDiag("presets_api_shape_unexpected",
              "shape=" + (Presets ? Object.keys(Presets).join(",") : "null"));
            paintVizError("Butterchurn presets API mismatch");
            return false;
          }}
          presets = Presets.getPresets();
          presetNames = pickPresetNames(presets);
          loadPresetByIdx(Math.floor(Math.random() * presetNames.length));
          vizDiag("ready", "preset_count=" + presetNames.length);
          return true;
        }} catch (err) {{
          viz = null;
          audioCtx = null;
          vizDiag("init_threw", err && (err.stack || err.message) || "(unknown)");
          paintVizError("init failed: " + (err && err.message || "unknown"));
          return false;
        }}
      }}

      function loadPresetByIdx(idx) {{
        if (!viz || !presets || !presetNames.length) return;
        presetIdx = ((idx % presetNames.length) + presetNames.length) % presetNames.length;
        const name = presetNames[presetIdx];
        const preset = presets[name];
        if (preset) {{
          // Shorter blend (0.6s) since the cycle interval is short -
          // a longer dissolve makes consecutive presets all look
          // like the same dissolving mush.
          viz.loadPreset(preset, 0.6);
          // Start sampling AFTER the blend completes so the blend
          // dissolve doesn't get charged against the new preset's
          // FPS budget.
          presetSampleStart = 0;
          window.setTimeout(() => {{
            if (!active) return;
            presetSampleStart = performance.now();
            presetFrameCount = 0;
          }}, 800);
        }}
      }}

      function nextPreset() {{
        loadPresetByIdx(presetIdx + 1);
      }}

      function startAnalyser(src) {{
        if (!analyserAudio) return;
        try {{
          if (audioCtx && audioCtx.state === "suspended") {{
            audioCtx.resume().then(
              () => vizDiag("audio_ctx_resumed", "state=" + audioCtx.state),
              (e) => vizDiag("audio_ctx_resume_failed", e && e.message)
            );
          }}
          if (analyserAudio.src !== src) {{
            analyserAudio.src = src;
            analyserAudio.load();
          }}
          analyserAudio.play().then(
            () => vizDiag("analyser_playing", "src=" + (src || "").slice(-40)),
            (err) => vizDiag("analyser_play_rejected", err && err.message || "(unknown)")
          );
        }} catch (err) {{
          vizDiag("analyser_start_threw", err && err.message);
        }}
      }}

      // Pause/resume the silent analyser to mirror the audible
      // <video>'s pause state. Without this, visual reactivity
      // continues while the music is paused (analyser keeps
      // decoding) and looks broken.
      function setAnalyserPaused(paused) {{
        if (!analyserAudio) return;
        try {{
          if (paused) {{
            analyserAudio.pause();
          }} else {{
            if (audioCtx && audioCtx.state === "suspended") {{
              audioCtx.resume().catch(() => {{}});
            }}
            analyserAudio.play().catch(() => {{}});
          }}
        }} catch (_) {{}}
      }}


      function stopAnalyser() {{
        if (analyserAudio) {{
          try {{ analyserAudio.pause(); }} catch (_) {{}}
          try {{ analyserAudio.removeAttribute("src"); analyserAudio.load(); }} catch (_) {{}}
        }}
      }}

      function syncAnalyserToVideo() {{
        if (!analyserAudio || !videoEl) return;
        if (!Number.isFinite(videoEl.currentTime)) return;
        const drift = Math.abs(analyserAudio.currentTime - videoEl.currentTime);
        if (drift > 0.4) {{
          try {{ analyserAudio.currentTime = videoEl.currentTime; }} catch (_) {{}}
        }}
      }}

      function resize() {{
        if (!viz || !root || !canvas) return;
        const sz = computeVizCanvasSize();
        root.style.width = sz.viewW + "px";
        root.style.height = sz.viewH + "px";
        canvas.width = sz.w;
        canvas.height = sz.h;
        viz.setRendererSize(canvas.width, canvas.height);
      }}

      function render(now) {{
        if (!active || !viz) return;
        // FPS cap. rAF can fire >60 times/s on some Chromium builds;
        // skipping draws when we haven't accumulated FRAME_MIN_MS
        // keeps GPU load down and prevents heavy presets from
        // melting the V3D core trying to draw 60fps.
        if (now - lastFrameTime < FRAME_MIN_MS) {{
          rafHandle = window.requestAnimationFrame(render);
          return;
        }}
        lastFrameTime = now;
        viz.render();
        // FPS measurement only - we report a sample to journalctl so
        // the operator can decide which presets to keep / drop. No
        // auto-blacklist; the curated list is small enough that
        // manual evaluation works better than a heuristic.
        if (presetSampleStart > 0) {{
          presetFrameCount++;
          const elapsed = now - presetSampleStart;
          if (elapsed >= FPS_SAMPLE_MS) {{
            const fps = (presetFrameCount * 1000) / elapsed;
            presetSampleStart = 0;
            vizDiag("preset_fps",
              "name=" + (presetNames[presetIdx] || "?") + " fps=" + fps.toFixed(1));
          }}
        }}
        rafHandle = window.requestAnimationFrame(render);
      }}

      // Per-playlist visualizer pick. 'none' suppresses the overlay
      // entirely, 'random' picks a random preset and cycles every
      // PRESET_CYCLE_MS, anything else is treated as a preset name
      // to lock onto with no cycling. applyChoice() is called by the
      // state-poll loop whenever state.visualizer changes mid-stream.
      let currentChoice = "random";

      function applyChoice(choice) {{
        const next = (choice || "random").toString().trim() || "random";
        if (next === currentChoice && active) return;
        currentChoice = next;
        // If we're not currently active there's nothing to act on -
        // start() will pick up currentChoice the next time it runs.
        if (!active || !viz) return;
        rewireForChoice();
      }}

      function rewireForChoice() {{
        // Clear any existing cycle / heartbeat - they get rebuilt
        // below if the new choice wants them.
        if (presetCycleHandle) {{
          window.clearInterval(presetCycleHandle);
          presetCycleHandle = null;
        }}
        if (currentChoice === "none") {{
          // Tear down the overlay so the page reads as "no visual."
          if (root) {{
            root.classList.remove("is-active");
            root.setAttribute("aria-hidden", "true");
          }}
          if (artEl) artEl.classList.remove("is-loaded");
          return;
        }}
        // Active overlay (random or named).
        if (root) {{
          root.classList.add("is-active");
          root.setAttribute("aria-hidden", "false");
        }}
        if (artEl) artEl.classList.add("is-loaded");
        if (currentChoice === "random") {{
          if (presetNames.length) {{
            loadPresetByIdx(Math.floor(Math.random() * presetNames.length));
          }}
          presetCycleHandle = window.setInterval(nextPreset, PRESET_CYCLE_MS);
        }} else {{
          // Named preset: find by case-insensitive substring match
          // against the curated list, fall back to first preset.
          const wanted = currentChoice.toLowerCase();
          let idx = presetNames.findIndex((n) => n.toLowerCase().includes(wanted));
          if (idx < 0) idx = 0;
          loadPresetByIdx(idx);
        }}
      }}

      function start(itemRef, video) {{
        item = itemRef;
        videoEl = video;
        // 'none' = skip ensureViz entirely so we don't even spin up
        // the WebGL context for surfaces that don't want a visual.
        if (currentChoice === "none") {{
          active = true;  // mark active so applyChoice can react if it flips
          if (root) {{
            root.classList.remove("is-active");
            root.setAttribute("aria-hidden", "true");
          }}
          return;
        }}
        if (!ensureViz()) {{
          if (root) {{
            root.classList.add("is-active");
            root.setAttribute("aria-hidden", "false");
          }}
          return;
        }}
        active = true;
        rewireForChoice();
        if (itemRef && itemRef.src) startAnalyser(itemRef.src);
        // Track-name OSD: show the (prettified) filename for ~5s on
        // every new audio item. Re-triggers on each renderItem call,
        // so playlist advance / next press always pulses the name.
        showTrackName(itemRef && itemRef.label);
        if (start.syncTimer) window.clearInterval(start.syncTimer);
        start.syncTimer = window.setInterval(syncAnalyserToVideo, 1500);
        if (rafHandle == null) {{
          rafHandle = window.requestAnimationFrame(render);
        }}
      }}

      function stop() {{
        active = false;
        item = null;
        videoEl = null;
        if (root) {{
          root.classList.remove("is-active");
          root.setAttribute("aria-hidden", "true");
        }}
        if (artEl) artEl.classList.remove("is-loaded");
        hideTrackName();
        stopAnalyser();
        if (start.syncTimer) {{
          window.clearInterval(start.syncTimer);
          start.syncTimer = null;
        }}
        if (presetCycleHandle) {{
          window.clearInterval(presetCycleHandle);
          presetCycleHandle = null;
        }}
        if (rafHandle != null) {{
          window.cancelAnimationFrame(rafHandle);
          rafHandle = null;
        }}
      }}

      window.addEventListener("resize", () => {{
        if (active) resize();
      }});

      // recreateMutedVideo replaced the element it follows: follow the new one.
      function swapVideo(oldEl, newEl) {{
        if (videoEl === oldEl) videoEl = newEl;
      }}

      return {{ start, stop, applyChoice, setPaused: setAnalyserPaused, swapVideo }};
    }})();

    function renderItem(item, state, perItemSeconds) {{
      if (!item) {{
        return;
      }}
      // Claim this render before any async wait below so a superseding
      // renderItem() call (fast advance, peek, lap swap) can tell a
      // stale pending activation apart from the current one.
      const token = ++renderToken;
      lastPaintedSrc = item.src || null;
      lastPaintedClip = movingClipOf(item);
      const targetStage = getInactiveStage();
      // prepareStage() activates video/html synchronously (it returns
      // undefined for those kinds); for an image, or a looping slideshow
      // video, it returns a promise that settles once the image has
      // decoded or the video's first frame is in (or timed out), so the
      // activation below runs asynchronously in those cases only.
      const readyPromise = prepareStage(targetStage, item, state, perItemSeconds);
      const activate = () => {{
        if (token !== renderToken) {{
          // A newer render superseded this one before the image
          // finished decoding - drop it, the newer call owns the stage.
          return;
        }}
        activateStage(targetStage);
        // Audio items: paint the visualizer over the (otherwise blank)
        // <video>. Video / image items: kill the visualizer.
        if (item && item.is_audio) {{
          audioVis.start(item, targetStage.video);
        }} else {{
          audioVis.stop();
        }}
        const previousStage = getInactiveStage();
        // A moving picture going off screen plays no more.
        movingLeave(previousStage);
        if (previousStage.resetHandle) {{
          window.clearTimeout(previousStage.resetHandle);
        }}
        previousStage.resetHandle = window.setTimeout(() => {{
          previousStage.resetHandle = null;
          resetStage(previousStage);
        }}, {reset_delay_ms});
        if (item.kind === "video" && loopVideoMode(state)) {{
          // A moving picture: timed like a picture. Clock-synced, the
          // boundary timer flips it (a peek while paused stays paused);
          // free-running, the interval advances it.
          if (syncActive() && syncPaused) {{
            window.clearInterval(intervalHandle);
            intervalHandle = null;
          }} else {{
            stagePlay(targetStage.video);
          }}
          if (!syncActive()) {{
            scheduleImageAdvance(perItemSeconds);
          }}
          preloadAhead();
        }} else if (item.kind === "video") {{
          stagePlay(targetStage.video);
        }} else if (item.kind === "html") {{
          // HTML idles are static iframes - no interval, no preload.
          stopTimers();
        }} else {{
          // Clock-synced mode arms its own wall-clock boundary timer
          // (scheduleSyncFlip, driven from the sync entry / soft-swap /
          // boundary paths), so don't start the free-running interval
          // here. A manual next/prev "peek" repaints through renderItem
          // but must leave that boundary timer untouched.
          if (!syncActive()) {{
            scheduleImageAdvance(perItemSeconds);
          }}
          preloadAhead();
          // A moving picture's waits start now (after the interval is
          // armed: they read how much of the turn is left).
          movingShow(targetStage);
          // A picture that loaded is showing now: an earlier slot's
          // missing-file banner goes. (A broken one is complete with no
          // width, so a run of missing files keeps it up.)
          if (
            state.mode !== "idle" &&
            (targetStage.moving ||
              (targetStage.image.complete && targetStage.image.naturalWidth > 0))
          ) {{
            clearItemBanner();
          }}
        }}
        hideCursor();
      }};
      if (readyPromise && typeof readyPromise.then === "function") {{
        readyPromise.then(activate);
      }} else {{
        activate();
      }}
    }}

    function stagePlay(video) {{
      window.clearInterval(intervalHandle);
      intervalHandle = null;
      video.muted = video.dataset.desiredMuted === "true";
      video.volume = Number.parseFloat(video.dataset.desiredVolume || "0.75");
      video.play().catch(() => {{}});
      noteSound(video);
    }}

    // Marks an element that has played with its sound on: from then on it
    // holds an OS audio sink (see recreateMutedVideo), whatever it plays
    // next. A stage's element is reused across items, so the mark stays
    // with the element until it is replaced; a fresh element has none.
    function noteSound(video) {{
      if (video && !video.muted && !video.paused) {{
        video.dataset.soundOpened = "true";
      }}
    }}

    // The handlers prepareStage() set on a stage's <video>. They read the
    // element through stage.video, so moving them to a replacement keeps
    // the item's end, failure and watchdog paths on the element on screen.
    const VIDEO_HANDLERS = ["onloadedmetadata", "onloadeddata", "onended", "onerror"];

    /* When mid-stream OVR-on is requested, swap the <video> element
       for a freshly-created one that's muted from creation. Replacing
       the element is what actually frees Chromium's OS audio sink -
       removeAttribute('src') + load() leaves the sink attached to
       the existing element. The new element takes over the old one's
       handlers, so it ends, fails and is watched exactly as the old one
       would have been. */
    function recreateMutedVideo(stage) {{
      const old = stage.video;
      if (!old) return;
      const src = old.currentSrc || old.src || "";
      const t = Number.isFinite(old.currentTime) ? old.currentTime : 0;
      const wasPlaying = !old.paused;
      const fresh = document.createElement("video");
      fresh.id = old.id;
      fresh.className = old.className;
      fresh.muted = true;
      fresh.volume = 0;
      fresh.playsInline = true;
      fresh.setAttribute("playsinline", "");
      fresh.preload = "auto";
      fresh.loop = old.loop;
      // Carry over the inline style (width / height / object-fit set
      // by fitMedia) so the new element renders at the same size.
      fresh.style.cssText = old.style.cssText;
      fresh.dataset.desiredMuted = "true";
      fresh.dataset.desiredVolume = "0";
      // The item's handlers move to the new element; the old one, being
      // emptied below, must fire none of them.
      for (const name of VIDEO_HANDLERS) {{
        fresh[name] = old[name] || null;
        old[name] = null;
      }}
      // The new element reloads: its loadeddata starts a fresh progress
      // watchdog, and a reload must not read as a stall meanwhile. A
      // pending first-frame watchdog already reads stage.video.
      if (stage.progressWatchdog) {{
        window.clearInterval(stage.progressWatchdog);
        stage.progressWatchdog = null;
      }}
      // And, as for any video, a reload that never shows a frame fails
      // over after 7 s (the item's own onerror path; loadeddata clears it).
      if (stage.firstFrameWatchdog) {{
        window.clearTimeout(stage.firstFrameWatchdog);
        stage.firstFrameWatchdog = null;
      }}
      if (src && fresh.onerror) {{
        stage.firstFrameWatchdog = window.setTimeout(() => {{
          stage.firstFrameWatchdog = null;
          if (stage.video === fresh && fresh.readyState < 2 && fresh.onerror) {{
            fresh.onerror();
          }}
        }}, 7000);
      }}
      // Drop the old element first so its audio sink is fully
      // released before the new element opens its own muted output.
      try {{ old.pause(); }} catch (_) {{}}
      old.removeAttribute("src");
      try {{ old.load(); }} catch (_) {{}}
      old.parentNode.replaceChild(fresh, old);
      stage.video = fresh;
      try {{ audioVis.swapVideo(old, fresh); }} catch (_) {{}}
      if (src) {{
        // Defer the src + play() so the replaceChild lands first.
        setTimeout(() => {{
          try {{
            fresh.src = src;
            fresh.currentTime = t;
            if (wasPlaying) fresh.play().catch(() => {{}});
          }} catch (_) {{ /* best-effort */ }}
        }}, 50);
      }}
    }}

    let lastForceMute = false;
    function applyLiveAudioState(state) {{
      const forceMute = !!state.video_mute_override;
      const userMuted = !!state.muted;
      const userVol = Math.max(0, Math.min(1, (state.volume || 0) / 100));
      const forceMuteJustEnabledMidStream = forceMute && !lastForceMute;
      lastForceMute = forceMute;
      // Companion audio is produced by a separate mpv sidecar
      // process, mixed by PulseAudio/PipeWire at the OS level. The
      // <video> element only needs to be muted when forceMute is on.
      for (const stage of stages) {{
        // A moving picture: muted at rest, heard during a play with sound
        // on under the same rules as here.
        if (stage.moving) {{
          movingSetSound(stage.moving, state);
          noteSound(stage.video);
          continue;
        }}
        // A looping slideshow video stays silent whatever the frame's
        // mute or volume.
        const silent = loopVideoMode(stage.playState);
        stage.video.dataset.desiredMuted = (userMuted || silent).toString();
        stage.video.dataset.desiredVolume = silent ? "0" : userVol.toString();
        stage.video.muted = userMuted || forceMute || silent;
        stage.video.volume = forceMute || silent ? 0 : userVol;
        noteSound(stage.video);
      }}
      // Mid-stream OVR-on: setting muted=true (or even reloading the
      // source) doesn't fully tear down Chromium's audio output - the
      // <video> element retains its audio sink and keeps occupying
      // the OS mixer slot, which drowns out mpv's companion stream.
      // The only thing that reliably frees the sink is replacing the
      // element entirely with a fresh <video muted> created from
      // scratch. Brief flash on the video frame at OVR-toggle time;
      // operator is choosing to switch audio sources, so the cost is
      // acceptable.
      if (forceMuteJustEnabledMidStream) {{
        for (const stage of stages) {{
          if (!stage.video || stage.video.style.display !== "block") continue;
          // A moving picture's element is replaced only if it has opened
          // sound, and in its own way (no jump, its timers carried on).
          if (stage.moving) {{
            if (stage.video.dataset.soundOpened === "true") movingSwap(stage.moving);
            continue;
          }}
          // A looping slideshow video has been muted since it was
          // prepared: if its element never played with sound (it is reused
          // across items, so an earlier item may have), there is no sink
          // to free, and a swap would only flash.
          if (loopVideoMode(stage.playState) && stage.video.dataset.soundOpened !== "true") continue;
          recreateMutedVideo(stage);
        }}
      }}
      const nextVolume = Number(state.volume || 0);
      const nextMuted = !!state.muted;
      if (lastVolume !== null && (nextVolume !== lastVolume || nextMuted !== lastMuted)) {{
        const kind = nextMuted || nextVolume <= 0 ? "mute" : "volume";
        const value = nextMuted || nextVolume <= 0 ? "" : `${{Math.round(nextVolume)}}%`;
        const label = nextMuted || nextVolume <= 0 ? "Muted" : "";
        // 2500ms gives a TV-style "I see the change" window without
        // lingering. Earlier 1000ms was so short rapid +/- presses
        // would let the OSD vanish between bumps.
        showOsd(kind, value, label, nextMuted ? 0 : nextVolume, 2500);
      }}
      lastVolume = nextVolume;
      lastMuted = nextMuted;
    }}

    function advancePlaylist(step) {{
      if (!activeState || !activeState.items || !activeState.items.length) {{
        return;
      }}
      const itemCount = activeState.items.length;
      let nextIndex = activeIndex + step;
      if (activeState.mode === "playlist") {{
        if (activeState.repeat) {{
          nextIndex = (nextIndex + itemCount) % itemCount;
        }} else {{
          if (nextIndex >= itemCount) {{
            showIdle(activeState.idle_item);
            return;
          }}
          if (nextIndex < 0) {{
            nextIndex = 0;
          }}
        }}
      }} else {{
        nextIndex = 0;
      }}
      activeIndex = nextIndex;
      const perItemSeconds = activeState.interval || 5.0;
      renderItem(activeState.items[activeIndex], activeState, perItemSeconds);
      notifySlideChange(activeIndex);
    }}

    // Drop the failed-src cache when the items list itself changes, so
    // a genuinely new piece of content always gets a fresh attempt.
    function noteItemList(state) {{
      const newItemSrcs = (state.items || []).map(i => i && i.src).join("|");
      if (newItemSrcs !== startFromState.lastItemSrcs) {{
        failedSrcs.clear();
        failedSrcReasons.clear();
        startFromState.lastItemSrcs = newItemSrcs;
      }}
    }}

    // A new free-running list whose first item is the one on screen
    // carries on from it instead of restarting: the video keeps playing
    // where it is (no reload, no seek, no flash), a picture keeps its
    // remaining time, and the list goes on from there. The manager's
    // prune after a delete or archive sends exactly that (the list
    // minus the gone files, rotated to start where the frame is).
    // Anything clock-synced, a failing video, a paused or one-picture
    // slideshow, or a different first item returns false and takes
    // startFromState() as before.
    function continueOnScreen(prevState, state) {{
      if (!prevState || !Array.isArray(prevState.items) || !Array.isArray(state.items) || !state.items.length) {{
        return false;
      }}
      if (prevState.sync || state.sync || prevState.mode === "idle" || state.mode === "idle") {{
        return false;
      }}
      // A new video_mode is a new way to play the list: start it afresh.
      if (!sameVideoMode(prevState, state)) {{
        return false;
      }}
      const onScreen = prevState.items[activeIndex];
      const first = state.items[0];
      if (!onScreen || !first || !first.src || onScreen.src !== first.src || onScreen.kind !== first.kind) {{
        return false;
      }}
      if (lastPaintedSrc !== first.src) {{
        return false;
      }}
      // A picture whose moving version appeared or went is repainted (a new
      // file for one that stays moving reloads at rest instead).
      if (!!movingClipOf(onScreen) !== !!movingClipOf(first) || !!lastPaintedClip !== !!movingClipOf(first)) {{
        return false;
      }}
      const stage = getActiveStage();
      if (first.kind === "video") {{
        if (stage.video.style.display !== "block" || stage.errorTimer || !stage.playState) {{
          return false;
        }}
        // A looping slideshow video is timed like a picture: only a
        // running timer has remaining time to keep.
        if (loopVideoMode(state) && (!intervalHandle || Number(prevState.interval) !== Number(state.interval))) {{
          return false;
        }}
      }} else if (first.kind === "image") {{
        // Only a running timer has remaining time to keep.
        if (!intervalHandle || Number(prevState.interval) !== Number(state.interval)) {{
          return false;
        }}
      }} else {{
        return false;
      }}
      noteItemList(state);
      activeState = state;
      activeIndex = 0;
      // A moving picture carries on: its clip and timers untouched, its
      // settings from the new list.
      movingAdoptOnScreen(first);
      showBanner(state.banner ? state.banner.message : "", state.banner ? state.banner.level : "warning");
      let paused = false;
      if (first.kind === "video" && !loopVideoMode(state)) {{
        stage.playState = state;
        stage.video.loop = state.mode === "single" ? !!state.loop : isSingleRepeatingVideoList(state);
        paused = stage.video.paused;
      }} else {{
        if (first.kind === "video") {{
          // Still looping, still silent; the running interval moves on.
          stage.playState = state;
        }}
        // The running interval reads activeState at each tick, so it
        // carries on into the new list. A one-picture repeating list has
        // nothing to advance to (as in scheduleImageAdvance).
        if (state.items.length === 1 && state.repeat) {{
          window.clearInterval(intervalHandle);
          intervalHandle = null;
        }}
        preloadAhead();
      }}
      setHud(first, state, state.interval || 5.0);
      // The client cleared its reported index and paused flag on the new
      // command; report both again for the new list.
      lastReportedSlideIndex = -1;
      notifySlideChange(0);
      lastReportedPaused = null;
      notifyPauseState(paused);
      return true;
    }}

    function startFromState(state) {{
      noteItemList(state);
      activeState = state;
      activeIndex = 0;
      lastReportedSlideIndex = -1;
      // Preserve a sticky error across benign re-renders (banner change,
      // volume change, etc.) — it'll only clear via user action or
      // genuinely new content above.
      // A mural start is an explicit operator action - always retry the
      // src even if an earlier attempt got it stall-flagged (e.g. the
      // discipline loop destabilized a cold decoder before the seek
      // cooldown existed).
      if (videoSyncConfigValid(state) && state.items && state.items[0]) {{
        failedSrcs.delete(state.items[0].src);
        failedSrcReasons.delete(state.items[0].src);
      }}
      const startingOnFailedVideo =
        state.items && state.items.length === 1 &&
        state.items[0].kind === "video" &&
        failedSrcs.has(state.items[0].src);
      if (!osdEl.classList.contains("error")) {{
        hideOsd();
      }}
      stopTimers();
      // Any hard state application drops a prior mural discipline; the
      // mural branch below re-arms it when the new state is clock_video.
      stopVideoSync();
      if (!state.items || !state.items.length) {{
        showIdle(state.idle_item);
        notifyPauseState(false);
        return;
      }}
      showBanner(state.banner ? state.banner.message : "", state.banner ? state.banner.level : "warning");
      if (startingOnFailedVideo) {{
        // Re-show the cached error message so it survives even if some
        // intervening OSD cleared it (defensive — sticky guard should
        // already prevent that).
        const reason = failedSrcReasons.get(state.items[0].src)
          || "This video can't be played on this display";
        showOsd("error", reason, "", null, 0);
        showIdle(state.idle_item);
        notifyPauseState(false);
        return;
      }}
      const perItemSeconds = state.interval || 5.0;
      // Clock-synced slideshow: drive flips off the wall clock and paint
      // the current clock slot rather than restarting at index 0. A
      // malformed sync object (bad length / interval) falls through to
      // the normal free-running path and is logged once.
      if (state.sync) {{
        if (syncConfigValid(state)) {{
          startSync();
          notifyPauseState(false);
          return;
        }}
        // A clock_video (mural) sync is disciplined below after the single
        // video renders - it isn't a slideshow fallback, so don't log one.
        // Anything else that failed slideshow validation still falls
        // through to the free-running path and is logged once.
        if (!videoSyncConfigValid(state)) {{
          logSyncFallback(state);
        }}
      }}
      renderItem(state.items[activeIndex], state, perItemSeconds);
      // Mural: arm the clock discipline once the <video> element exists.
      if (videoSyncConfigValid(state)) {{
        startVideoSync();
      }}
      notifySlideChange(activeIndex);
      notifyPauseState(false);
    }}
    startFromState.lastItemSrcs = null;

    /* ================================================================
       Clock-synced slideshow (params.sync.mode === "clock").
       ----------------------------------------------------------------
       Every screen in the fleet holds the full playlist as its own
       server-authored row and displays
         items[floor(now / interval) % length]
       flipping exactly at wall-clock multiples of interval. The index
       is ALWAYS recomputed from the clock at each flip - never
       incremented - so a pause, a hang, a reboot, a GC pause, or a
       missed lap push self-heals on the very next boundary. No runtime
       coordination: everything derives from the NTP-synced wall clock.
       ================================================================ */
    function syncConfigValid(state) {{
      const s = state && state.sync;
      if (!s || s.mode !== "clock") return false;
      // "once" lets a video play to its end, which no clock slot holds
      // (the client drops such a sync; this is the page's own guard).
      if (state.video_mode === "once") return false;
      const items = state.items;
      if (!Array.isArray(items) || !items.length) return false;
      const len = s.length;
      if (typeof len !== "number" || !Number.isInteger(len) || len <= 0) return false;
      if (len !== items.length) return false;
      const interval = Number(state.interval);
      if (!isFinite(interval) || interval <= 0) return false;
      return true;
    }}

    function syncActive() {{
      return syncConfigValid(activeState);
    }}

    function syncIntervalMs() {{
      // Only ever called on an activeState already validated by
      // syncActive() / syncConfigValid().
      return Math.max(1, Number(activeState.interval) * 1000);
    }}

    function syncClockSlot() {{
      // floor(now / intervalMs) % length is identical to
      // floor(now / 1000 / interval) % length from the wire contract.
      return Math.floor(Date.now() / syncIntervalMs()) % activeState.items.length;
    }}

    function clearSyncTimer() {{
      if (syncTimeoutHandle !== null) {{
        window.clearTimeout(syncTimeoutHandle);
        syncTimeoutHandle = null;
      }}
    }}

    function scheduleSyncFlip() {{
      clearSyncTimer();
      if (!syncActive() || syncPaused) return;
      const intervalMs = syncIntervalMs();
      const now = Date.now();
      // Next wall-clock multiple of the interval. Recomputed from
      // Date.now() every time, so re-arming after a peek or a lap swap
      // always lands on the true boundary.
      const nextBoundary = (Math.floor(now / intervalMs) + 1) * intervalMs;
      syncTimeoutHandle = window.setTimeout(onSyncBoundary, Math.max(0, nextBoundary - now));
    }}

    function paintSyncSlot(slot) {{
      const items = activeState.items;
      if (!items || !items.length) return;
      const bounded = ((slot % items.length) + items.length) % items.length;
      const item = items[bounded];
      const nextSrc = item ? (item.src || null) : null;
      activeIndex = bounded;
      // Repaint only when the on-screen image actually changes - a lap
      // swap or a peek can resolve back to what's already showing, and a
      // needless cross-fade of the same file reads as a flicker.
      // renderItem records lastPaintedSrc + preloads the next slot.
      // A picture whose moving version appeared or went repaints too; one
      // that stays moving carries on, with the new row's settings (a new
      // file reloads at rest; see movingAdoptOnScreen).
      if (nextSrc !== lastPaintedSrc || !!movingClipOf(item) !== !!lastPaintedClip) {{
        renderItem(item, activeState, Number(activeState.interval) || 5.0);
      }} else {{
        movingAdoptOnScreen(item);
      }}
      notifySlideChange(bounded);
    }}

    function onSyncBoundary() {{
      syncTimeoutHandle = null;
      if (!syncActive() || syncPaused) return;
      // Always recompute from the clock; never assume exactly one slot
      // elapsed. An oversleep / long paint simply lands on the correct
      // current slot.
      paintSyncSlot(syncClockSlot());
      scheduleSyncFlip();
    }}

    function startSync() {{
      // Enter clock-synced mode: paint the current clock slot (not index
      // 0) and arm the boundary timer. Force the entry paint so the
      // correct slide always shows on a fresh start / mode change.
      syncPaused = false;
      lastPaintedSrc = null;
      paintSyncSlot(syncClockSlot());
      scheduleSyncFlip();
    }}

    function isSameSyncPlaylist(prevState, state) {{
      // A re-sent row of a new length that is still the same synced
      // playlist:
      // - a pruned row: shorter, every item one the previous row had
      //   (pictures left the playlist), or
      // - a row under the same non-empty playlist_name that still holds
      //   the picture on screen (pictures were added, or added and
      //   removed in one burst; the manager pins the on-screen picture
      //   at the current clock slot).
      // Any other row of a new length is other content and takes
      // startFromState(), which also ends a pause (as the client does
      // for new content).
      if (state.items.length < prevState.items.length) {{
        const had = new Set(prevState.items.map((i) => i && i.src));
        if (state.items.every((i) => i && had.has(i.src))) return true;
      }}
      const name = state.playlist_name;
      if (typeof name !== "string" || !name || name !== prevState.playlist_name) return false;
      if (!lastPaintedSrc) return false;
      return state.items.some((i) => i && i.src === lastPaintedSrc);
    }}

    function softSwapSyncRow(state) {{
      // Lap rollover or the same playlist changed: the server re-sent the
      // synced playlist at the same interval with a fresh row, of the
      // same length, a shorter one (pictures left the playlist) or a
      // longer one (pictures were added). Swap the row in place and
      // recompute the clock slot against the NEW row (its own length) -
      // no restart at 0, no white flash. paintSyncSlot repaints only if
      // the current slot's image actually changed, using the normal
      // cross-fade.
      activeState = state;
      showBanner(
        state.banner ? state.banner.message : "",
        state.banner ? state.banner.level : "warning"
      );
      if (syncPaused) {{
        // Frozen: keep the new row for when we resume but don't repaint
        // or re-arm. Resume snaps to the clock slot in this new row. The
        // held index must stay inside the new row (a manual next/prev
        // while paused steps from it): a shorter row must not leave it
        // past its end.
        if (activeIndex >= state.items.length) {{
          activeIndex = activeIndex % state.items.length;
        }}
        return;
      }}
      paintSyncSlot(syncClockSlot());
      // The slots ahead belong to the new row: warm them even when the
      // current picture stayed (no repaint, so renderItem did not).
      preloadAhead();
      scheduleSyncFlip();
    }}

    function logSyncFallback(state) {{
      // A sync object was present but failed validation (needs a positive
      // integer length equal to the row length + a valid interval). We
      // fall back to the free-running slideshow; surface why. Chromium's
      // own console isn't captured, so also POST to the event server
      // (piframe_client logs it via _log), mirroring the visualizer's
      // diagnostic path.
      const s = state && state.sync;
      const detail = "sync ignored: mode=" + (s && s.mode)
        + " length=" + (s && s.length)
        + " items=" + ((state && state.items) ? state.items.length : 0)
        + " interval=" + (state && state.interval);
      try {{ console.warn("[slideshow-sync] " + detail); }} catch (_) {{}}
      if (!eventEndpoint) return;
      try {{
        fetch(eventEndpoint, {{
          method: "POST",
          headers: {{"Content-Type": "application/json"}},
          body: JSON.stringify({{type: "slideshow_sync", detail: detail}}),
          keepalive: true,
        }}).catch(() => {{}});
      }} catch (_) {{ /* ignore */ }}
    }}

    /* ================================================================
       Mural: clock-slaved single video (state.sync.mode === "clock_video").
       ----------------------------------------------------------------
       Separate from the slideshow clock-sync above (own timer, own
       guards - the two never share state). One looping video per screen;
       every screen disciplines its own <video> playhead toward the
       shared NTP wall clock so pre-cropped views of one master play in
       lockstep. No start coordination and no waiting for epoch: a late
       or stalled start converges within ~1-2s.

         target = ((now - epoch + latency) mod duration)
         err    = ((target - playhead + D/2) mod D) - D/2   // loop-seam safe
         |err| <= 0.04s : rate 1.0             (deadband)
         |err| <= 0.5s  : rate 1 +/- <=3%      (invisible nudge)
         |err|  > 0.5s  : hard seek to target  (rare - join / gross stall)

       The tick reads epoch/duration/latency from the LIVE activeState on
       every pass, so a re-dispatch with a new epoch converges without a
       re-render (pollState soft-swaps the state in place; .src is never
       touched). Muted like every other kiosk video; the loop wrap is
       seam-free because the modular math spans the boundary.
       ================================================================ */
    function videoSyncMod(x, m) {{
      return ((x % m) + m) % m;
    }}

    function videoSyncClamp(v, lo, hi) {{
      return Math.max(lo, Math.min(hi, v));
    }}

    function videoSyncConfigValid(state) {{
      const s = state && state.sync;
      if (!s || s.mode !== "clock_video") return false;
      if (state.mode !== "single") return false;
      const items = state.items;
      if (!Array.isArray(items) || items.length !== 1) return false;
      const item = items[0];
      if (!item || item.kind !== "video") return false;
      const duration = Number(s.duration);
      if (!isFinite(duration) || duration <= 0) return false;
      const epoch = Number(s.epoch);
      if (!isFinite(epoch) || epoch <= 0) return false;
      return true;
    }}

    function videoSyncActive() {{
      return videoSyncConfigValid(activeState);
    }}

    function sameSingleVideoSrc(a, b) {{
      const as = a && a.items && a.items[0] && a.items[0].src;
      const bs = b && b.items && b.items[0] && b.items[0].src;
      return !!as && as === bs;
    }}

    function videoSyncTick() {{
      // Discipline only a valid, on-screen, playing, metadata-loaded
      // video; any failed guard no-ops this pass (the interval keeps
      // running and converges once the condition clears). An operator
      // pause leaves video.paused true -> no-op -> resume converges for
      // free. Numbers are read from the LIVE activeState every tick.
      if (!videoSyncActive()) return;
      const stage = getActiveStage();
      const video = stage && stage.video;
      if (!video) return;
      if (video.style.display !== "block") return;
      if (video.paused) return;
      if (video.readyState < 1) return;
      const s = activeState.sync;
      const D = Number(s.duration);
      if (!isFinite(D) || D <= 0) return;
      const epoch = Number(s.epoch);
      const latencyRaw = Number(s.latency_ms);
      const latency = isFinite(latencyRaw) ? latencyRaw : 0;
      const nowS = Date.now() / 1000;
      const target = videoSyncMod(nowS - epoch + latency / 1000, D);
      const err = videoSyncMod(target - video.currentTime + D / 2, D) - D / 2;
      const absErr = Math.abs(err);
      if (absErr <= 0.04) {{
        // Locked. Hold exactly 1.0 and only assign it on a real change -
        // every playbackRate write restarts Chromium's frame pacing, and
        // smoothly moving content shows each restart as a stutter.
        videoSyncOutOfBand = 0;
        if (video.playbackRate !== 1.0) video.playbackRate = 1.0;
      }} else if (absErr <= 0.5) {{
        // Chatter guard: currentTime is frame-quantized (~33ms at 30fps)
        // and the tick adds its own jitter, so the measured err wobbles
        // around the deadband edge even when the video is perfectly on
        // the clock. Never start a correction for that noise - only for
        // a sustained, clearly-real error (>0.12s on 3 consecutive
        // ticks). Once nudging, keep correcting until back inside the
        // deadband, where the branch above re-locks 1.0.
        const nudging = video.playbackRate !== 1.0;
        if (nudging) {{
          video.playbackRate = 1 + videoSyncClamp(0.25 * err, -0.03, 0.03);
        }} else if (absErr > 0.12) {{
          videoSyncOutOfBand += 1;
          if (videoSyncOutOfBand >= 3) {{
            video.playbackRate = 1 + videoSyncClamp(0.25 * err, -0.03, 0.03);
          }}
        }} else {{
          videoSyncOutOfBand = 0;
        }}
      }} else {{
        // Hard seek - but gently. The Pi 5 software-decodes H.264, so a
        // currentTime seek takes real time to settle; seeking again every
        // 500ms tick while it settles starves playback entirely (seek
        // storm), which trips the kiosk stall watchdog and gets the src
        // flagged as failed. Seek only once the decoder is warm
        // (readyState >= 3) and at most once per 3s; between allowed
        // seeks hold the max nudge so the playhead still creeps the
        // right way and the watchdog sees progress.
        const nowMs = Date.now();
        if (video.readyState >= 3 && nowMs - videoSyncLastSeekMs >= 3000) {{
          videoSyncLastSeekMs = nowMs;
          videoSyncOutOfBand = 0;
          video.currentTime = Math.min(target, D - 0.05);
          video.playbackRate = 1.0;
        }} else {{
          video.playbackRate = 1 + videoSyncClamp(err, -0.03, 0.03);
        }}
      }}
    }}

    function startVideoSync() {{
      // Idempotent: a re-dispatch (new epoch, same video) must not stack
      // intervals. One immediate pass starts convergence without waiting
      // the first 500ms (no-ops if the video isn't ready yet).
      if (videoSyncHandle !== null) return;
      videoSyncHandle = window.setInterval(videoSyncTick, 500);
      videoSyncTick();
    }}

    function stopVideoSync() {{
      if (videoSyncHandle !== null) {{
        window.clearInterval(videoSyncHandle);
        videoSyncHandle = null;
      }}
      videoSyncLastSeekMs = 0;
      videoSyncOutOfBand = 0;
      // Reset the rate on BOTH stages so a video that left mural mid-nudge
      // (or its cross-fade partner) never keeps a fractional playbackRate.
      for (const stage of stages) {{
        try {{ if (stage.video) stage.video.playbackRate = 1.0; }} catch (_) {{}}
      }}
    }}

    function softSwapVideoSync(state) {{
      // Mural re-dispatch: same video src, new epoch/duration/latency.
      // Swap the live state so videoSyncTick reads the new numbers next
      // pass; never touch <video>.src - a reload would reset the playhead
      // and defeat the clock-slave. Discipline stays armed (idempotent).
      activeState = state;
      showBanner(
        state.banner ? state.banner.message : "",
        state.banner ? state.banner.level : "warning"
      );
      startVideoSync();
    }}

    /* ================================================================
       Mural sprite overlay (Road B) - state.sprite.
       ----------------------------------------------------------------
       An INDEPENDENT layer over whatever the stages are showing: it
       never touches items / mode / either clock-sync path, and it is not
       part of the render signature in pollState, so slideshow flips and
       content changes leave it running untouched.

       The descriptor is a shared ENVELOPE (world / window / latency_ms /
       epoch) plus a list of ENTITIES, each with its own sprite box and
       its own motion. Every screen knows the shared world size, its own
       window rect in that world, and each entity's parametric motion, and
       derives that entity's world position from the NTP wall clock on
       every animation frame (spriteW / spriteH are the entity's world
       dimensions - w/h for an image, size for both on a circle; for an
       animated image they are the dimensions of ONE frame):

         t_e(t)    = t + phase_s
         frac      = mod(t_e / sweep_s, 1); reverse flips it to 1 - frac
                     (and mirrors the art with scaleX(-1))
         worldX(t) = frac * (world.w + spriteW) - spriteW
         worldY(t) = (world.h - spriteH) / 2
                     + world.h * y_amp_frac * sin(2 * PI * t_e / y_period_s)

       A PINNED entity (motion.mode == "pinned") skips the sweep and bob:
       x_frac/y_frac locate its CENTER in the world
       (worldX = x_frac * world.w - spriteW/2, same for Y) and only the
       strip keeps stepping. `flip` mirrors the art independently of
       travel (net mirror = reverse XOR flip; a pinned sprite has no
       travel, so flip alone decides which way it faces).

       A PATH entity (motion.mode == "path") walks a polyline of 2..64
       world-fraction points instead, at constant speed, one lap every
       sweep_s, wrapping from the last point back to the first:

         frac      = mod(t_e / sweep_s, 1); reverse flips it to 1 - frac
         P[i]      = (points[i][0] * world.w, points[i][1] * world.h)
         cum[0]    = 0; cum[i+1] = cum[i] + |P[i+1] - P[i]|; L = cum[n-1]
         d         = frac * L
         k         = first i with cum[i+1] > d, else n-2  (last eats d == L)
         u         = seg[k] > 0 ? clamp((d - cum[k]) / seg[k], 0, 1) : 0
         worldX(t) = P[k].x + (P[k+1].x - P[k].x) * u - spriteW/2  (same Y)
         dirX      = (P[k+1].x - P[k].x) * (reverse ? -1 : 1)

       Segment lengths are re-measured every frame - stateless like the
       other two modes, and 64 points is nothing. A route's facing follows
       the segment it is walking: net mirror = (dirX < 0) XOR flip, so a
       vertical segment (dirX == 0) faces forward.

       A SCRIPT entity (motion.mode == "script") plays a timed run of
       BEATS once instead of looping: motion.segments is 1..64 beats in
       time order that never overlap, each {{t0, t1, from, to, flip, loop,
       sprite}} with its own image sprite. On the same shifted clock t
       (no phase_s, no fx):

         beat k    = the one with t0 <= t < t1; none before the first t0,
                     in a gap or from the last t1 on (nothing drawn)
         u         = (t - t0) / (t1 - t0)
         center    = from + (to - from) * u   (world fractions, -1..2)
         tick      = floor((t - t0) * fps)
         cell      = loop ? seq[tick mod len] : seq[min(tick, len - 1)]
                     (frames for len without a seq)

       and the art is mirrored when the beat's flip is true. A beat's
       picture swaps in on the creature's one box (boxKey). The pictures
       load one at a time in the order the beats first show them, the
       first beat's first, from the moment the cast is read
       (spriteScriptWarm); one that fails hides only its own beats. A beat
       whose picture is not decoded yet keeps the picture the box shows
       (the last good cell, at its own size) where the beat puts the
       creature, and switches the moment it is: a late picture never blanks
       a creature once it has been drawn.

       (both are the ball path from scripts/mural/make_test_master.py, so
       sprite runs and pre-rendered masters describe the same motion.)
       t is the wall clock plus this surface's optional latency_ms/1000,
       so a POSITIVE latency renders the sprites FURTHER ALONG their paths
       - the compensation for a display that presents late. phase_s is the
       per-entity offset on top of that, which is what lets one wire spread
       a school of fish along the same path.
       World lengths map to screen pixels with scaleX = vw / window.w,
       scaleY = vh / window.h, and a box is hidden whenever it does not
       intersect this screen's window. No screen ever talks to another -
       the wall clock is the only shared state, exactly like the
       clock-synced slideshow.

       Coordinates are plain viewport pixels: rotation is applied at the
       compositor (BROWSER_ROTATION_DEGREES = 0), so the viewport already
       is the physical, upright screen. If CSS rotation is ever
       reintroduced, this mapping needs the same rotate() the media
       elements get.

       Two sprite kinds: `circle` (size + color, drawn with a background
       color and a 50% radius) and `image` (w/h + a file:// src, or an
       https one from the client's SPRITE_WEB_HOSTS, painted
       as a background-image scaled to the box). An image may also carry
       `anim` {{frames, fps, cols?, seq?}}: the src is then a SHEET of
       equal cells, `cols` to a row (one row without cols), painted by
       stretching the background to cols * boxW by rows * boxH and moving
       background-position one cell at a time: the cell at tick
       floor(t_e * fps) is seq[tick mod seq.length], or tick mod frames
       without a seq. Every entity stays a single div either way -
       background-image keeps the compositor path and needs no load-event
       plumbing.

       Pooling: one div per entity, created lazily into #spriteLayer, at
       most SPRITE_MAX_ENTITIES of them, claimed BY ENTITY ID and released
       (hidden) the first frame their id stops appearing in the live
       state. There is exactly ONE rAF loop no matter how many entities
       run. A later entity in the cast draws on top of an earlier one
       (each box's z-index is its place in the cast, written only when it
       changes): a reused box sits anywhere in the DOM, so DOM order alone
       would not keep a flyover card's photo above the card.

       An entity may carry `until` (epoch seconds, a finite number > 0;
       the client drops anything else): once the wall clock reaches it
       (Date.now(), never shifted by latency_ms) the entity counts as gone
       from the cast exactly as if a re-send had left it out - its box is
       released and hidden, it takes no place in the entity cap, and a
       cast whose every entity has ended is no cast (spriteConfigValid,
       so the loop stops). A flyover guest carries its own end this way,
       so a take-off that never arrives can't leave it crossing forever,
       even after a reload with the cast still on disk. One number
       comparison per entity that has one, nothing for the rest.

       An entity may carry `fx` {{in, out, s, dy, out_at}} (the client keeps
       a whole valid one or none): how it comes in and goes out, a flyover
       card fading or sliding. It changes only how the box is DRAWN - its
       opacity and an offset down, folded into the same per-frame
       transform write as its place - never the place itself, so a card
       and the photo pinned over it with the same fx move as one, pixel
       for pixel. `in` plays over `s` seconds from the frame its id first
       claims a box, on the page's own monotonic clock (performance.now):
       a re-send of the same id finds its box held and so keeps its
       progress, and a card never comes in twice when another guest joins.
       "fade" is opacity 0 to 1 (linear, p); "slide" also starts `dy` world
       units below its place (scaled like h) and eases up to it
       (dy * (1 - p)^3). `out` runs over the last `s` seconds before
       `out_at` on the clock `until` is read on, back the same way (1 - q,
       dy * q^3); from `out_at` the box is hidden until a re-send takes the
       entity off. An `out` without `out_at` (or the other way round) is
       no way out and no hiding; no `s` is 0.6. The Virtual Window and
       the projected screens draw the same curves. No CSS transitions: one would race
       the transform this loop writes every frame.

       Cheapness: per entity the loop writes only `transform` (compositor
       path), `background-position-x` when an animation frame actually
       flips, `opacity` while an fx plays, and `visibility` - and only
       when the value changed; while an
       entity is off-window it does no DOM writes at all. Config is read
       from the LIVE polled state every frame, so a re-send with new
       parameters - including added / removed entities, a kind switch or a
       swapped image url - converges with no re-render and no restart.
       ================================================================ */
    const spriteLayer = document.getElementById("spriteLayer");
    const SPRITE_MAX_ENTITIES = 256;
    // Pool slots: {{ el, id, visible, boxKey, boxW, boxH, frameIndex, isAnim,
    // touched, z, bornMs, alpha, scriptBeat }}.
    // id === null means the slot is free for the next new entity.
    const spriteSlots = [];
    // The slots by entity id and the free ones, so an entity finds its box
    // in one lookup however many there are.
    const spriteSlotById = new Map();
    const spriteFreeSlots = [];
    // Distinct image srcs already warmed, so a school of identical fish
    // costs exactly one preload.
    const spritePreloaded = Object.create(null);
    let spriteRafHandle = null;
    let spriteViewportW = window.innerWidth;
    let spriteViewportH = window.innerHeight;

    function spriteMod(x, m) {{
      return ((x % m) + m) % m;
    }}

    function spriteNum(value) {{
      const n = Number(value);
      return isFinite(n) ? n : NaN;
    }}

    function spriteAnimOf(box) {{
      // Normalized {{frames, fps}} for a sprite-sheet entity, else null.
      // A junk anim degrades to a STATIC paint rather than dropping the
      // creature - the client-side validator is the real gatekeeper here,
      // and a still fish beats a missing one.
      if (!box || box.kind !== "image") return null;
      const anim = box.anim;
      if (!anim || typeof anim !== "object") return null;
      const frames = Math.floor(spriteNum(anim.frames));
      const fps = spriteNum(anim.fps);
      if (!(frames >= 2) || !(fps > 0)) return null;
      // A sheet's cells to a row (all in one row without) and its play
      // order; junk degrades to one row played straight through.
      let cols = Math.floor(spriteNum(anim.cols));
      if (!(cols >= 1 && cols <= frames)) cols = frames;
      let seq = null;
      if (Array.isArray(anim.seq) && anim.seq.length >= 2 &&
          anim.seq.every(function (i) {{ return Number.isInteger(i) && i >= 0 && i < frames; }})) {{
        seq = anim.seq;
      }}
      return {{ frames: frames, fps: fps, cols: cols, seq: seq }};
    }}

    function spriteEntityValid(ent) {{
      if (!ent || typeof ent !== "object") return false;
      if (typeof ent.id !== "string" || !ent.id) return false;
      const motion = ent.motion;
      const box = ent.sprite;
      if (!motion || !box) return false;
      // NaN fails every comparison, so these cover missing / junk values.
      // FOUR motion modes, each with its own required fields: a sweeping
      // entity needs positive periods, a PINNED one carries x/y anchors
      // and deliberately no periods at all, a PATH one a polyline and a
      // lap time, a SCRIPT one its beats. Gating them all on "sweep" would
      // drop every pinned, routed or scripted creature here - and blank
      // the whole overlay via spriteConfigValid when a cast holds nothing
      // else.
      if (motion.mode === "pinned") {{
        if (!isFinite(spriteNum(motion.x_frac))) return false;
        if (!isFinite(spriteNum(motion.y_frac))) return false;
      }} else if (motion.mode === "path") {{
        if (!Array.isArray(motion.points) || motion.points.length < 2) return false;
        if (!(spriteNum(motion.sweep_s) > 0)) return false;
      }} else if (motion.mode === "script") {{
        // Each beat is checked as it comes up (spriteScriptBeat), so this
        // stays one test a frame however many beats there are.
        if (!Array.isArray(motion.segments) || !motion.segments.length) return false;
      }} else if (motion.mode === "sweep") {{
        if (!(spriteNum(motion.sweep_s) > 0)) return false;
        if (!(spriteNum(motion.y_period_s) > 0)) return false;
      }} else {{
        return false;
      }}
      if (box.kind === "circle") {{
        if (!(spriteNum(box.size) > 0)) return false;
        if (typeof box.color !== "string" || !box.color) return false;
        return true;
      }}
      if (box.kind === "image") {{
        // src is built client-side (a file:// URI, or an allowed https
        // address as sent); w/h are world units.
        if (typeof box.src !== "string" || !box.src) return false;
        if (!(spriteNum(box.w) > 0) || !(spriteNum(box.h) > 0)) return false;
        return true;
      }}
      return false;
    }}

    function spriteEnded(ent, nowS) {{
      // Past its own `until`: treated as no longer in the cast.
      return typeof ent.until === "number" && nowS >= ent.until;
    }}

    function spriteConfigValid(sp, nowS) {{
      if (!sp || typeof sp !== "object") return false;
      const world = sp.world;
      const win = sp.window;
      if (!world || !win) return false;
      // NaN fails every comparison, so these cover missing / junk values.
      if (!(spriteNum(world.w) > 0) || !(spriteNum(world.h) > 0)) return false;
      if (!isFinite(spriteNum(win.x)) || !isFinite(spriteNum(win.y))) return false;
      if (!(spriteNum(win.w) > 0) || !(spriteNum(win.h) > 0)) return false;
      const list = sp.entities;
      if (!Array.isArray(list) || !list.length) return false;
      // One usable entity is enough to keep the layer running; the frame
      // loop skips the rest individually. An ended one is not usable.
      for (let i = 0; i < list.length; i++) {{
        if (spriteEntityValid(list[i]) && !spriteEnded(list[i], nowS)) return true;
      }}
      return false;
    }}

    function spritePreload(box) {{
      // A brand-new image url takes a moment to fetch and background-image
      // simply pops in when it lands - no load event, no half-drawn frame.
      // Warming the cache the moment a new src appears (which is typically
      // while the sprite is still off this screen's window) makes the pop
      // invisible in practice. One map lookup per entity per frame
      // otherwise, and each distinct src is warmed exactly once.
      if (!box || box.kind !== "image") return;
      if (typeof box.src !== "string" || !box.src) return;
      if (spritePreloaded[box.src]) return;
      spritePreloaded[box.src] = true;
      const warm = new Image();
      warm.src = box.src;
    }}

    // A scripted creature's pictures by src, each {{ img, loaded, ready,
    // failed }}: the Image asked for it (null until its turn; then kept, so
    // its decoded picture stays at hand while the cast lasts), whether its
    // file is in, whether it is decoded (a beat draws it only then) and
    // whether it failed. Chromium keeps a failed load for as long as the
    // page runs, so asking again would never help: a failed picture stays
    // failed until a cast without it lets it go, and hides only the beats
    // that show it.
    const spriteScriptPics = new Map();
    // Their srcs in the order the beats first show them: the order they load.
    let spriteScriptOrder = [];

    function spriteScriptWarm(cast) {{
      // Run once per cast read from its file, never per frame: every
      // scripted creature's pictures are put in the order its beats first
      // show them (by that beat's t0, so the first beat's first), those no
      // longer in the cast are let go, and they load ONE AT A TIME in that
      // order (spriteScriptNext). Asked for all at once they shared the
      // link, and the first beat's picture came in no sooner than the
      // last one's. A cast without one asks for nothing and lets the last
      // ones go.
      const first = new Map();
      const list = cast && Array.isArray(cast.entities) ? cast.entities : [];
      for (let i = 0; i < list.length; i++) {{
        const motion = list[i] && list[i].motion;
        if (!motion || motion.mode !== "script" || !Array.isArray(motion.segments)) continue;
        for (let j = 0; j < motion.segments.length; j++) {{
          const seg = motion.segments[j];
          const box = seg && seg.sprite;
          if (!box || typeof box.src !== "string" || !box.src) continue;
          const t0 = spriteNum(seg.t0);
          const at = isFinite(t0) ? t0 : Infinity;
          if (!first.has(box.src) || at < first.get(box.src)) first.set(box.src, at);
        }}
      }}
      for (const src of spriteScriptPics.keys()) {{
        if (!first.has(src)) spriteScriptPics.delete(src);
      }}
      spriteScriptOrder = Array.from(first.keys()).sort((a, b) => first.get(a) - first.get(b));
      for (let i = 0; i < spriteScriptOrder.length; i++) {{
        if (!spriteScriptPics.has(spriteScriptOrder[i])) {{
          spriteScriptPics.set(spriteScriptOrder[i], {{ img: null, loaded: false, ready: false, failed: false }});
        }}
      }}
      spriteScriptNext();
    }}

    function spriteScriptNext() {{
      // Asks for the first picture in spriteScriptOrder not asked for yet,
      // once every one before it is in (its file loaded, or failed): one
      // picture on the link at a time, and each one's decode runs while
      // the next one loads.
      for (let i = 0; i < spriteScriptOrder.length; i++) {{
        const pic = spriteScriptPics.get(spriteScriptOrder[i]);
        if (!pic) continue;
        if (pic.img === null) {{
          spriteScriptAsk(spriteScriptOrder[i], pic);
          return;
        }}
        if (!pic.loaded && !pic.failed) return;
      }}
    }}

    function spriteScriptAsk(src, pic) {{
      const img = new Image();
      pic.img = img;
      const canDecode = typeof img.decode === "function";
      img.onload = () => {{
        pic.loaded = true;
        // Without a decode to wait for (or after one refused for a passing
        // reason) a loaded picture is ready as it is.
        if (!canDecode || pic.refused) pic.ready = true;
        spriteScriptNext();
      }};
      img.onerror = () => {{
        pic.failed = true;
        spriteScriptNext();
      }};
      img.src = src;
      if (canDecode) {{
        // Ready once decoded, so the beat that switches to it draws it at
        // once. A refused decode counts as a failure only when the picture
        // really is broken (complete with no width), never for a passing
        // reason: then it is ready all the same, as soon as it is loaded.
        img.decode().then(() => {{ pic.ready = true; }}, () => {{
          if (img.complete && img.naturalWidth === 0) pic.failed = true;
          else if (pic.loaded) pic.ready = true;
          else pic.refused = true;
        }});
      }}
    }}

    function spriteScriptReady(src) {{
      // Whether a beat's picture is decoded and so can be drawn; one the
      // cast never listed is drawn as it is.
      const pic = spriteScriptPics.get(src);
      return !pic || pic.ready === true;
    }}

    function spriteScriptBeat(slot, segs, t) {{
      // The beat the shifted clock t falls in (t0 <= t < t1), or null before
      // the first, in a gap, from the last t1 on, and on a beat whose
      // picture failed to load. Beats are in time order and never overlap,
      // so the search starts at the beat this box drew last and only walks
      // forward (from the first again when the clock went back or a new
      // cast came): one or two comparisons a frame, never a scan.
      const n = segs.length;
      let k = slot.scriptBeat;
      if (!(k >= 0 && k < n) || !segs[k] || !(segs[k].t0 <= t)) k = 0;
      while (k < n && segs[k] && t >= segs[k].t1) k++;
      slot.scriptBeat = k;
      const seg = k < n ? segs[k] : null;
      if (!seg || !(t >= seg.t0)) return null;
      // The client checked every beat; this only keeps junk from throwing.
      const box = seg.sprite;
      if (!box || box.kind !== "image" || typeof box.src !== "string" || !box.src) return null;
      if (!(spriteNum(box.w) > 0) || !(spriteNum(box.h) > 0)) return null;
      if (!Array.isArray(seg.from) || !Array.isArray(seg.to)) return null;
      const pic = spriteScriptPics.get(box.src);
      if (pic && pic.failed) return null;
      return seg;
    }}

    function spriteSetVisible(slot, visible) {{
      const flag = !!visible;
      if (flag === slot.visible) return;
      slot.visible = flag;
      slot.el.style.visibility = flag ? "visible" : "hidden";
    }}

    function spriteResetSlot(slot) {{
      // Forget the painted look so the next entity to use this box
      // repaints from scratch instead of inheriting the last one's.
      slot.boxKey = "";
      slot.frameIndex = -1;
      slot.isAnim = false;
    }}

    function spriteClaimSlot(id, frameMs) {{
      const held = spriteSlotById.get(id);
      if (held) return held;
      const reused = spriteFreeSlots.pop();
      if (reused) {{
        reused.id = id;
        // A new id: its fx `in` starts now (alpha stays what the box
        // really has, so the first draw rewrites it only if it differs).
        reused.bornMs = frameMs;
        spriteResetSlot(reused);
        spriteSlotById.set(id, reused);
        return reused;
      }}
      if (spriteSlots.length >= SPRITE_MAX_ENTITIES) return null;
      const el = document.createElement("div");
      el.className = "sprite";
      el.setAttribute("aria-hidden", "true");
      spriteLayer.appendChild(el);
      const slot = {{
        el: el,
        id: id,
        visible: null,
        boxKey: "",
        // The box's size in pixels as its look was last written (boxKey):
        // a scripted creature's late beat keeps it.
        boxW: 0,
        boxH: 0,
        frameIndex: -1,
        isAnim: false,
        touched: false,
        z: -1,
        bornMs: frameMs,
        // The box's opacity as written (CSS starts it at 1).
        alpha: 1,
        // A scripted creature's beat drawn last (spriteScriptBeat's start).
        scriptBeat: 0
      }};
      spriteSlots.push(slot);
      spriteSlotById.set(id, slot);
      return slot;
    }}

    function spriteReleaseSlot(slot) {{
      // An entity that stopped arriving in the live state: hide its box
      // and hand the slot back. Cheap no-op once already free.
      if (slot.id === null) return;
      spriteSlotById.delete(slot.id);
      slot.id = null;
      spriteResetSlot(slot);
      spriteSetVisible(slot, false);
      spriteFreeSlots.push(slot);
    }}

    function spriteHideAll() {{
      for (let i = 0; i < spriteSlots.length; i++) {{
        spriteSetVisible(spriteSlots[i], false);
      }}
    }}

    function spriteRunning() {{
      return spriteRafHandle !== null;
    }}

    // A route's running lengths in world units, measured once per route and
    // world: the points array is the key, and it stays the same object until
    // the cast is sent again (its own file, read only when it changes).
    function spriteRouteLengths(pts, worldW, worldH) {{
      const cache = spriteRouteLengths.cache || (spriteRouteLengths.cache = new WeakMap());
      const hit = cache.get(pts);
      if (hit && hit.w === worldW && hit.h === worldH) return hit.cum;
      const cum = [0];
      for (let j = 1; j < pts.length; j++) {{
        cum[j] = cum[j - 1] + Math.hypot(
          (Number(pts[j][0]) - Number(pts[j - 1][0])) * worldW,
          (Number(pts[j][1]) - Number(pts[j - 1][1])) * worldH);
      }}
      cache.set(pts, {{ w: worldW, h: worldH, cum }});
      return cum;
    }}

    // What an entity's fx does to it this frame: its opacity, how far down
    // (world units) it is drawn from its place, and whether it has gone
    // out for good. Module scratch rather than a returned object, so the
    // loop allocates nothing per entity.
    let spriteFxAlpha = 1;
    let spriteFxDown = 0;
    let spriteFxGone = false;

    function spriteFxLook(fx, bornMs, frameMs, nowS) {{
      spriteFxAlpha = 1;
      spriteFxDown = 0;
      spriteFxGone = false;
      if (!fx || typeof fx !== "object") return;
      // No `s` is the usual 0.6 s; a wrong one is no fx at all.
      const s = fx.s === undefined ? 0.6 : spriteNum(fx.s);
      if (!(s > 0 && s <= 5)) return;
      const dyRaw = spriteNum(fx.dy);
      const dy = dyRaw > 0 ? dyRaw : 0;
      const kin = fx.in;
      if (kin === "fade" || kin === "slide") {{
        const p = (frameMs - bornMs) / 1000 / s;
        if (p < 1) {{
          const q = p > 0 ? p : 0;
          spriteFxAlpha = q;
          // Eases out: quick off the edge, settling into its place.
          if (kin === "slide") spriteFxDown = dy * Math.pow(1 - q, 3);
        }}
      }}
      const kout = fx.out;
      const outAt = spriteNum(fx.out_at);
      if ((kout === "fade" || kout === "slide") && outAt > 0) {{
        if (nowS >= outAt) {{
          spriteFxGone = true;
          return;
        }}
        const q = (nowS - (outAt - s)) / s;
        if (q > 0) {{
          // The way in played backwards: easing in, gone at out_at. A
          // way out that starts before the way in has ended (a short
          // show): the lower opacity wins and the two offsets add, as on
          // every other kind of screen.
          spriteFxAlpha = Math.min(spriteFxAlpha, 1 - q);
          if (kout === "slide") spriteFxDown += dy * q * q * q;
        }}
      }}
    }}

    function spriteDrawEntity(slot, sp, ent, tBase, nowS, frameMs) {{
      const motion = ent.motion;
      // A scripted creature draws the beat this moment falls in, with that
      // beat's own picture, place and facing, and nothing outside its beats.
      const seg = motion.mode === "script" ? spriteScriptBeat(slot, motion.segments, tBase) : null;
      if (motion.mode === "script" && !seg) {{
        spriteSetVisible(slot, false);
        return;
      }}
      // A beat whose picture is not decoded yet HOLDS the look the box has
      // (the picture the creature was last drawn with, its last cell, at
      // its own size), carried where the beat puts it; with none yet,
      // nothing.
      const held = seg !== null && !spriteScriptReady(seg.sprite.src);
      if (held && !slot.boxKey) {{
        spriteSetVisible(slot, false);
        return;
      }}
      const box = seg ? seg.sprite : ent.sprite;
      const isImage = box.kind === "image";
      // A scripted creature's pictures load in their own order
      // (spriteScriptWarm), never all at once here.
      if (!seg) spritePreload(box);
      // Per-entity time: the shared, latency-compensated clock plus this
      // entity's phase offset. Missing / junk phase degrades to 0, which
      // simply puts the entity in step with an unphased one. A scripted
      // creature has no phase: its beats are on the shared clock itself.
      const phaseRaw = Number(motion.phase_s);
      const t = tBase + (!seg && isFinite(phaseRaw) ? phaseRaw : 0);
      // World dimensions per kind: a circle is square (size drives both),
      // an image carries independent w/h (of a SINGLE frame when it is a
      // sprite sheet). Width feeds the offscreen sweep bounds, height the
      // vertical centering - identical math after this.
      const spriteW = isImage ? Number(box.w) : Number(box.size);
      const spriteH = isImage ? Number(box.h) : Number(box.size);
      const worldW = Number(sp.world.w);
      const worldH = Number(sp.world.h);
      let worldX, worldY;
      // Only a routed entity has a travel direction of its own; the other
      // two modes leave this at 0 and never read it.
      let dirX = 0;
      if (motion.mode === "pinned") {{
        // Anchored: x/y_frac locate the sprite's CENTER in the world.
        // No sweep, no bob - only the strip keeps stepping below.
        worldX = Number(motion.x_frac) * worldW - spriteW / 2;
        worldY = Number(motion.y_frac) * worldH - spriteH / 2;
      }} else if (motion.mode === "path") {{
        // A freehand ROUTE: the CENTER walks the polyline at constant
        // speed, one lap every sweep_s, wrapping last point -> first.
        // Re-measured every frame, so the loop stays stateless.
        const pts = motion.points;
        let spriteFrac = spriteMod(t / Number(motion.sweep_s), 1);
        if (motion.reverse === true) spriteFrac = 1 - spriteFrac;
        const n = pts.length;
        const cum = spriteRouteLengths(pts, worldW, worldH);
        const d = spriteFrac * cum[n - 1];
        // The FIRST segment whose far end is past d owns the sprite; the
        // last one absorbs d === L (and a zero-length route, which the
        // manager rejects but which must never divide here).
        let k = n - 2;
        for (let j = 0; j < n - 1; j++) {{
          if (cum[j + 1] > d) {{ k = j; break; }}
        }}
        const seg = cum[k + 1] - cum[k];
        const u = seg > 0 ? Math.min(1, Math.max(0, (d - cum[k]) / seg)) : 0;
        const ax = Number(pts[k][0]) * worldW;
        const ay = Number(pts[k][1]) * worldH;
        const bx = Number(pts[k + 1][0]) * worldW;
        const by = Number(pts[k + 1][1]) * worldH;
        worldX = ax + (bx - ax) * u - spriteW / 2;
        worldY = ay + (by - ay) * u - spriteH / 2;
        dirX = (bx - ax) * (motion.reverse === true ? -1 : 1);
      }} else if (seg) {{
        // A beat: the CENTER goes in a straight line from `from` at t0 to
        // `to` at t1 (world fractions; from == to stands still).
        const u = (t - seg.t0) / (seg.t1 - seg.t0);
        worldX = (seg.from[0] + (seg.to[0] - seg.from[0]) * u) * worldW - spriteW / 2;
        worldY = (seg.from[1] + (seg.to[1] - seg.from[1]) * u) * worldH - spriteH / 2;
      }} else {{
        // reverse === true sweeps right-to-left (frac mirrored) and flips
        // the art below, so the creature faces where it is going.
        let spriteFrac = spriteMod(t / Number(motion.sweep_s), 1);
        if (motion.reverse === true) spriteFrac = 1 - spriteFrac;
        worldX = spriteFrac * (worldW + spriteW) - spriteW;
        const ampRaw = Number(motion.y_amp_frac);
        const amp = isFinite(ampRaw) ? ampRaw : 0;
        worldY =
          (worldH - spriteH) / 2 +
          worldH * amp * Math.sin((2 * Math.PI * t) / Number(motion.y_period_s));
      }}
      const scaleX = spriteViewportW / Number(sp.window.w);
      const scaleY = spriteViewportH / Number(sp.window.h);
      const boxW = spriteW * scaleX;
      const boxH = spriteH * scaleY;
      let x = (worldX - Number(sp.window.x)) * scaleX;
      let y = (worldY - Number(sp.window.y)) * scaleY;
      // A held look keeps its own box, centered where the beat's box is.
      const drawnW = held ? slot.boxW : boxW;
      const drawnH = held ? slot.boxH : boxH;
      if (held) {{
        x += (boxW - drawnW) / 2;
        y += (boxH - drawnH) / 2;
      }}
      // Edge-churn guard: track and show the sprite from ONE SPRITE-WIDTH
      // outside the window, not from first pixel contact. All the state
      // flips (visibility, compositor layer promotion / re-clipping, the
      // first transform write after an approach) then happen fully
      // offscreen, so crossing the visible edge is a plain smooth slide -
      // no entry hitch, no repaint churn while straddling the boundary
      // (the field-observed edge stutter). Beyond the margin the slot
      // hides and writes nothing, so rooms-away entities still cost zero.
      const near =
        x + drawnW > -drawnW && x < spriteViewportW + drawnW &&
        y + drawnH > -drawnH && y < spriteViewportH + drawnH;
      if (!near) {{
        spriteSetVisible(slot, false);
        return;
      }}
      spriteFxLook(seg ? null : ent.fx, slot.bornMs, frameMs, nowS);
      if (spriteFxGone) {{
        spriteSetVisible(slot, false);
        return;
      }}
      // Held: the look and its cell stay exactly as they are.
      const anim = held ? null : spriteAnimOf(box);
      // Change detection covers kind + look as well as the box size, so a
      // mid-show circle <-> image switch, a swapped url or a strip whose
      // frame count changed repaints once.
      const boxKey =
        boxW.toFixed(1) + "x" + boxH.toFixed(1) + "|" + box.kind + "|" +
        (isImage ? box.src : box.color) + (anim ? "|a" + anim.frames + "c" + anim.cols : "");
      if (!held && boxKey !== slot.boxKey) {{
        slot.boxKey = boxKey;
        slot.boxW = boxW;
        slot.boxH = boxH;
        slot.el.style.width = boxW.toFixed(1) + "px";
        slot.el.style.height = boxH.toFixed(1) + "px";
        if (isImage) {{
          // JSON.stringify quotes + escapes the url for the CSS string.
          slot.el.style.backgroundImage = "url(" + JSON.stringify(box.src) + ")";
          if (anim) {{
            // The sheet is stretched so ONE cell fills the box exactly;
            // background-position then moves it a cell at a time.
            slot.el.style.backgroundSize =
              (anim.cols * boxW).toFixed(1) + "px " +
              (Math.ceil(anim.frames / anim.cols) * boxH).toFixed(1) + "px";
            // The box just changed, so the offset must be rewritten below
            // even if the cell itself did not move.
            slot.frameIndex = -1;
          }} else {{
            slot.el.style.backgroundSize = "100% 100%";
            // Always, not only after a strip of this entity's own: a box
            // handed back by a creature that stepped through a sheet has
            // forgotten it was one (spriteResetSlot) but still carries
            // that sheet's last offset, and a still picture painted at it
            // lies outside its own box - nothing shows.
            slot.el.style.backgroundPosition = "0px 0px";
          }}
          slot.el.style.backgroundColor = "transparent";
          slot.el.style.borderRadius = "0";
        }} else {{
          slot.el.style.backgroundImage = "none";
          if (slot.isAnim) slot.el.style.backgroundPosition = "0px 0px";
          slot.el.style.backgroundColor = box.color;
          slot.el.style.borderRadius = "50%";
        }}
        slot.isAnim = !!anim;
      }}
      if (anim) {{
        // Cell off the same per-entity clock as the position, so the walk
        // cycle is in phase across screens by construction. A beat counts
        // its cells from its own t0, and one that plays once holds its last.
        const tick = Math.floor((seg ? t - seg.t0 : t) * anim.fps);
        const once = seg !== null && seg.loop !== true;
        const index = once
          ? (anim.seq ? anim.seq[Math.min(tick, anim.seq.length - 1)] : Math.min(tick, anim.frames - 1))
          : anim.seq
            ? anim.seq[spriteMod(tick, anim.seq.length)]
            : spriteMod(tick, anim.frames);
        if (index !== slot.frameIndex) {{
          slot.frameIndex = index;
          slot.el.style.backgroundPosition =
            (-((index % anim.cols) * boxW)).toFixed(1) + "px " +
            (-(Math.floor(index / anim.cols) * boxH)).toFixed(1) + "px";
        }}
      }}
      // Facing: travel mirrors the art (reverse), flip mirrors it again
      // independently - a pinned sprite has no travel, so flip alone rules,
      // and a route's travel is whichever segment it is walking. A beat's
      // own flip alone decides a scripted creature's facing.
      const mirrored = seg ? seg.flip === true : motion.mode === "pinned"
        ? motion.flip === true
        : (motion.mode === "path"
          ? (dirX < 0) !== (motion.flip === true)
          : (motion.reverse === true) !== (motion.flip === true));
      // The fx's offset rides in the one transform write; the place (x, y)
      // is the motion's alone.
      const yDrawn = y + spriteFxDown * scaleY;
      slot.el.style.transform =
        "translate3d(" + x.toFixed(1) + "px," + yDrawn.toFixed(1) + "px,0)" +
        (mirrored ? " scaleX(-1)" : "");
      // Three decimals: smooth enough, and a steady entity writes nothing.
      const alpha = Math.round(spriteFxAlpha * 1000) / 1000;
      if (alpha !== slot.alpha) {{
        slot.alpha = alpha;
        slot.el.style.opacity = alpha === 1 ? "" : String(alpha);
      }}
      spriteSetVisible(slot, true);
    }}

    function spriteFrame() {{
      // Re-arm first so every early return keeps the loop alive; only
      // stopSprite() ever cancels it.
      spriteRafHandle = window.requestAnimationFrame(spriteFrame);
      const sp = activeState && activeState.sprite;
      // The wall clock, unshifted: what each entity's `until` is read against.
      const nowS = Date.now() / 1000;
      if (!spriteConfigValid(sp, nowS)) {{
        spriteHideAll();
        return;
      }}
      // Per-surface display-lag compensation, read LIVE every frame like
      // every other sprite parameter: a POSITIVE latency_ms renders the
      // sprites FURTHER ALONG their paths, compensating a display that
      // presents late. Missing / junk (an older manager, which never sends
      // it) degrades to 0 - uncompensated, never broken.
      const spriteLatencyRaw = Number(sp.latency_ms);
      const spriteLatency = isFinite(spriteLatencyRaw) ? spriteLatencyRaw : 0;
      const tBase = nowS + spriteLatency / 1000;
      // The page's own monotonic clock, once a frame: what an fx's way in
      // runs on (a wall clock stepped by NTP would cut it short or hold it).
      const frameMs = performance.now();
      for (let i = 0; i < spriteSlots.length; i++) spriteSlots[i].touched = false;
      const list = sp.entities;
      let drawn = 0;
      for (let i = 0; i < list.length && drawn < SPRITE_MAX_ENTITIES; i++) {{
        const ent = list[i];
        if (!spriteEntityValid(ent)) continue;
        // Ended: left untouched, so the sweep below releases its box.
        if (spriteEnded(ent, nowS)) continue;
        const slot = spriteClaimSlot(ent.id, frameMs);
        if (!slot) continue;
        slot.touched = true;
        if (slot.z !== i) {{
          slot.z = i;
          slot.el.style.zIndex = String(i);
        }}
        drawn += 1;
        spriteDrawEntity(slot, sp, ent, tBase, nowS, frameMs);
      }}
      // Anything the live state stopped mentioning disappears this frame.
      for (let i = 0; i < spriteSlots.length; i++) {{
        if (!spriteSlots[i].touched) spriteReleaseSlot(spriteSlots[i]);
      }}
    }}

    function startSprite() {{
      // Idempotent: a re-send must never stack a second rAF loop.
      if (spriteRafHandle !== null) return;
      spriteViewportW = window.innerWidth;
      spriteViewportH = window.innerHeight;
      spriteRafHandle = window.requestAnimationFrame(spriteFrame);
    }}

    function stopSprite() {{
      if (spriteRafHandle !== null) {{
        window.cancelAnimationFrame(spriteRafHandle);
        spriteRafHandle = null;
      }}
      for (let i = 0; i < spriteSlots.length; i++) {{
        const slot = spriteSlots[i];
        slot.id = null;
        spriteResetSlot(slot);
        spriteSetVisible(slot, false);
      }}
      spriteSlotById.clear();
      spriteFreeSlots.length = 0;
      spriteFreeSlots.push(...spriteSlots);
      for (const src in spritePreloaded) delete spritePreloaded[src];
    }}

    window.addEventListener("resize", () => {{
      spriteViewportW = window.innerWidth;
      spriteViewportH = window.innerHeight;
    }}, {{ passive: true }});

    /* ================================================================
       A scripted creature's tricks on the picture - entity.tricks.
       ----------------------------------------------------------------
       Up to 16 per scripted entity (the client checked each), each
       {{t, kind, hold, ...}} with t on the SAME shifted clock as its beats
       (wall clock + latency_ms/1000). Two families:

       Picture tricks move the picture on screen (the active stage's
       root: the backdrop and the picture as one thing), one at a time:
       - "tilt": knocked to `deg` (clockwise when more than 0) about the
         middle of its top edge as the viewer sees it, like a framed
         picture on one nail: at t it swings there in about half a
         second, a little past and back; it stays until t + hold; then it
         swings back to straight in 1.5 s, past straight and back.
       - "shake": a hard knock, jolting sideways (at most `amount` percent
         of the screen's width) and a little up and down, dying away to
         rest exactly straight at t + hold.
       - "drop": it comes off its nail and falls straight down out of the
         screen (0.6 s, speeding up), stays gone until t + hold, then is
         drawn back up into place (1 s, a small settle).
       - "suck": it is pulled into the point (x, y): it narrows toward it,
         stretches and shrinks into it with a twist (0.8 s, slow then
         fast), stays gone until t + hold, then bursts back out (0.5 s, a
         little too big, then to rest).
       Marks are put on something, several at once:
       - "paint": a splat of thick paint on the PICTURE at (x, y), `size`
         screen-widths across, drops flung round it, drips running down.
         It lives in the stage (so it moves with a picture trick and sits
         under the creatures) and goes with the stage's content. Up to 8.
       - "crack": the screen's GLASS cracks at (x, y), about `size`
         screen-widths out. It lives on its own layer above everything
         the page draws (the creatures, the banners, the OSD), does not
         move with the picture, shows over a video too and stays when the
         content changes. Up to 6. The bigger it is the worse it looks:
         its lines heavier (about twice the weight at 1.5 as at 0.5),
         more rays and branches, a bigger web and bruise at the point,
         and past 0.7 black ink bleeding from it (past 1.1 dead columns).
       - "signal": the screen loses its signal. Whatever it shows flickers
         (a few quick uneven blinks, about half a second, the last one
         fading) and gives way to its `look`: "black", "bars" (an old
         television's color test card, a faint bright band drifting down
         it) or "static" (snow: one small seeded noise tile, made once,
         tiled on a layer that jumps between offsets 60 times a second on
         the compositor, a faint band drifting). One sheet above the
         stages (their paint, a video, the visualizer) and below the
         creatures, the flyovers' banner and card and the glass. It stays
         when the content changes and through a sprite_stop; at t + hold
         the same blinks run the other way and its look is taken down
         (nothing runs once it is gone). One at a time: a signal that
         comes while one is on replaces its look and takes the later of
         the two ends.
       A mark lasts until t + hold, then fades in a second; past its cap
       the oldest goes. x and y are shares of the screen as the viewer
       sees it, and "down" is the viewer's down, whatever the mount's
       rotation. A mark's shape comes from its own numbers (a seeded
       generator on entity id, t, x, y): the same trick always looks the
       same.

       What a picture trick moves is the active stage's root (.stage): it
       holds exactly the backdrop and the picture (or the moving
       picture's video), it carries no transform of its own (only the
       opacity of the cross-fade), and it is an ancestor of neither the
       sprite layer, the banner nor the OSD, so those stay put. The
       picture's own translate / rotate() for the mount and the
       backdrop's scale stay on their own elements, inside the moved box,
       untouched. A tilt from rest turns about its pivot (the picture's
       top middle as the viewer sees it, worked out from its fitted size
       and the mount rotation, no layout read); every other picture trick
       (and a tilt that takes over from one) is a matrix about the page's
       top-left, so a new trick can ease out of whatever pose the one
       before left the picture in.

       Cheapness: each picture trick is one Web Animation of `transform`
       on that element (the compositor runs it; no script per frame), its
       keyframes sampled once when it starts. A mark is drawn once (inline
       SVG made here, a few paths); only its landing, its drips and its
       fade are Web Animations, and nothing runs while it just sits there.
       A trick waiting for its t holds one timeout for the earliest; none
       waits, no timer. A cast without tricks costs one pass over its
       entities when it is read.

       Rules (the same on every kind of screen):
       - Once: a trick is (entity id, t, kind); one waiting, started or
         done is never started again when the same show comes again.
       - Late: one whose t is more than 0.5 s past when its cast is read
         is skipped.
       - Dropped: one not started when a cast arrives without it (or
         without its entity, or no cast at all: sprite_stop), or whose
         entity's `until` passed first.
       - Only a still picture (all but the crack and the signal): a video, a page or
         nothing on screen at t skips it, never started late.
       - Outlives him: one that has started runs on whatever the cast
         does next (a sprite_stop leaves marks on screen too).
       - Content change: when another stage takes the screen a picture
         trick is over; the outgoing picture stays as it was while it
         fades out (with its paint) and is straightened and cleaned when
         its stage is reset. The new content is straight and clean.
       - One at a time: a new picture trick replaces the one on, starting
         from where the picture is.
       ================================================================ */
    const TRICK_LATE_S = 0.5;
    const TRICK_KNOCK_S = 0.8;
    const TRICK_SWING_S = 1.5;
    const TRICK_STEP_S = 1 / 40;
    // The knock: an underdamped spring, about 13% past `deg` at 0.29 s and
    // settled by half a second.
    const TRICK_KNOCK_DAMP = 7.15;
    const TRICK_KNOCK_FREQ = 10.86;
    // The swing back: let go from rest, a pendulum dying away (40% past
    // straight on the first swing), landing exactly straight at 1.5 s.
    const TRICK_SWING_DAMP = 3.0;
    const TRICK_SWING_FREQ = 10.5;
    const TRICK_MAX = 16;
    const TRICK_KINDS = ["tilt", "shake", "drop", "suck", "paint", "crack", "signal"];
    // A picture trick that takes over eases out of the pose the one before
    // left the picture in over this long.
    const TRICK_BLEND_S = 0.25;
    // The shake's rattle (Hz) and how finely it is sampled.
    const TRICK_SHAKE_HZ = 9;
    const TRICK_SHAKE_STEP_S = 1 / 90;
    const TRICK_MOVE_STEP_S = 1 / 60;
    const TRICK_PAINT_MAX = 8;
    const TRICK_CRACK_MAX = 6;
    const TRICK_FADE_MS = 1000;
    // Every trick seen by key -> its t, so a re-sent show starts nothing
    // twice; forgotten once long past.
    const trickSeen = new Map();
    // Tricks waiting for their t, in time order: {{key, kind, t, hold, eid,
    // until, latencyS, ...the kind's fields}}.
    let trickWaiting = [];
    let trickTimer = null;
    // The marks on screen, oldest first: {{el, stage, timer}}.
    const trickPaints = [];
    const trickCracks = [];
    const trickGlassEl = document.getElementById("trickGlass");
    let trickMarkSeq = 0;
    // The lost signal: its sheet, when it comes back on (ms, Date.now()
    // clock; null unless one is on), its timer and its running blink.
    const TRICK_SIGNAL_LOOKS = ["black", "bars", "static"];
    const trickSignalEl = document.getElementById("trickSignal");
    let trickSignalEndMs = null;
    let trickSignalTimer = null;
    let trickSignalAnim = null;
    let trickSignalLook = "";
    // The snow's noise tile (a data URL), made once on first use.
    let trickSnowTile = null;
    const TRICK_SNOW_TILE = 256;
    // A new place every frame of a 60 Hz screen, as a tube's snow is new
    // every field (at 14 a second it read as choppy); the round of jumps
    // repeats every second and a half.
    const TRICK_SNOW_JUMPS = 90;
    const TRICK_SNOW_HZ = 60;
    const TRICK_SIGNAL_BLINK_MS = 560;
    // The blinks as the signal goes (opacity of the sheet): out, back,
    // out longer, back dimmer, then the last one fading out. Coming back
    // plays them backwards.
    const TRICK_SIGNAL_BLINKS = [
      {{ opacity: 0, offset: 0 }}, {{ opacity: 1, offset: 0.04 }}, {{ opacity: 1, offset: 0.11 }},
      {{ opacity: 0.04, offset: 0.14 }}, {{ opacity: 0.04, offset: 0.25 }}, {{ opacity: 1, offset: 0.28 }},
      {{ opacity: 1, offset: 0.41 }}, {{ opacity: 0.22, offset: 0.44 }}, {{ opacity: 0.3, offset: 0.52 }},
      {{ opacity: 1, offset: 0.55 }}, {{ opacity: 1, offset: 0.6 }}, {{ opacity: 0.5, offset: 0.63, easing: "ease-in" }},
      {{ opacity: 1, offset: 1 }},
    ];

    function trickKnock(e) {{
      // 0 at the knock, 1 at rest at `deg` (past 1 on the way).
      if (e >= TRICK_KNOCK_S) return 1;
      const env = Math.exp(-TRICK_KNOCK_DAMP * e);
      return 1 - env * (Math.cos(TRICK_KNOCK_FREQ * e) +
        (TRICK_KNOCK_DAMP / TRICK_KNOCK_FREQ) * Math.sin(TRICK_KNOCK_FREQ * e));
    }}

    function trickAngle(rec, e) {{
      // The picture's turn (degrees) e seconds after the trick's t.
      if (e <= 0) return rec.a0;
      if (e < rec.hold) return rec.a0 + (rec.deg - rec.a0) * trickKnock(e);
      const u = e - rec.hold;
      if (u >= TRICK_SWING_S) return 0;
      const a = rec.a0 + (rec.deg - rec.a0) * trickKnock(rec.hold);
      const w = 1 - Math.pow(u / TRICK_SWING_S, 3);
      return a * w * Math.exp(-TRICK_SWING_DAMP * u) * (Math.cos(TRICK_SWING_FREQ * u) +
        (TRICK_SWING_DAMP / TRICK_SWING_FREQ) * Math.sin(TRICK_SWING_FREQ * u));
    }}

    function trickNowS(latencyS) {{
      return Date.now() / 1000 + latencyS;
    }}

    function trickFields(tr) {{
      // {{kind, hold, ...the kind's fields}} or null. The client checked
      // every trick; this only keeps junk from throwing.
      const kind = tr && tr.kind;
      if (TRICK_KINDS.indexOf(kind) < 0) return null;
      const hold = spriteNum(tr.hold);
      const inside = (n, lo, hi) => n >= lo && n <= hi;
      const out = {{ kind, hold }};
      if (kind === "tilt") {{
        out.deg = spriteNum(tr.deg);
        return Math.abs(out.deg) > 0 && Math.abs(out.deg) <= 15 && inside(hold, 1, 120) ? out : null;
      }}
      if (kind === "shake") {{
        out.amount = spriteNum(tr.amount);
        return inside(out.amount, 0.2, 4) && inside(hold, 0.2, 10) ? out : null;
      }}
      if (kind === "drop") return inside(hold, 1, 120) ? out : null;
      if (kind === "signal") {{
        out.look = tr.look === undefined ? "black" : tr.look;
        return TRICK_SIGNAL_LOOKS.indexOf(out.look) >= 0 && inside(hold, 1, 600) ? out : null;
      }}
      out.x = spriteNum(tr.x);
      out.y = spriteNum(tr.y);
      if (!inside(out.x, 0, 1) || !inside(out.y, 0, 1)) return null;
      if (kind === "suck") return inside(hold, 1, 120) ? out : null;
      out.size = tr.size === undefined ? (kind === "paint" ? 0.35 : 0.6) : spriteNum(tr.size);
      if (kind === "paint") {{
        out.color = typeof tr.color === "string" && /^#[0-9a-fA-F]{{6}}$/.test(tr.color) ? tr.color : "";
        return out.color && inside(out.size, 0.1, 1) && inside(hold, 1, 600) ? out : null;
      }}
      return inside(out.size, 0.2, 1.5) && inside(hold, 1, 600) ? out : null;
    }}

    function spriteTricksRead(cast) {{
      // Run once per cast read from its file (or cleared), never per frame.
      const nowS = Date.now() / 1000;
      const latencyRaw = cast ? Number(cast.latency_ms) : NaN;
      const latencyS = isFinite(latencyRaw) ? latencyRaw / 1000 : 0;
      const shiftedS = nowS + latencyS;
      const waitingKeys = new Set(trickWaiting.map((w) => w.key));
      const next = [];
      const list = cast && Array.isArray(cast.entities) ? cast.entities : [];
      for (let i = 0; i < list.length; i++) {{
        const ent = list[i];
        if (!ent || typeof ent.id !== "string" || !ent.id || !Array.isArray(ent.tricks)) continue;
        if (!ent.motion || ent.motion.mode !== "script" || spriteEnded(ent, nowS)) continue;
        for (let j = 0; j < ent.tricks.length && j < TRICK_MAX; j++) {{
          const tr = ent.tricks[j];
          const fields = trickFields(tr);
          const t = fields ? spriteNum(tr.t) : NaN;
          if (!fields || !isFinite(t)) continue;
          const key = ent.id + "|" + t + "|" + fields.kind;
          if (trickSeen.has(key) && !waitingKeys.has(key)) continue;
          if (!waitingKeys.has(key) && t < shiftedS - TRICK_LATE_S) {{
            trickSeen.set(key, t);
            continue;
          }}
          if (next.some((w) => w.key === key)) continue;
          trickSeen.set(key, t);
          next.push(Object.assign(fields, {{ key, t, eid: ent.id, until: ent.until, latencyS }}));
        }}
      }}
      // A waiting trick the new cast does not carry is dropped, and may
      // come back as new in a later one.
      const kept = new Set(next.map((w) => w.key));
      for (const key of waitingKeys) {{
        if (!kept.has(key)) trickSeen.delete(key);
      }}
      for (const [key, t] of trickSeen) {{
        if (t < shiftedS - 600 && !kept.has(key)) trickSeen.delete(key);
      }}
      next.sort((a, b) => a.t - b.t);
      trickWaiting = next;
      trickArm();
    }}

    function trickArm() {{
      if (trickTimer !== null) {{
        window.clearTimeout(trickTimer);
        trickTimer = null;
      }}
      if (!trickWaiting.length) return;
      const first = trickWaiting[0];
      const delayMs = Math.max(0, (first.t - trickNowS(first.latencyS)) * 1000);
      trickTimer = window.setTimeout(trickDue, delayMs);
    }}

    function trickDue() {{
      trickTimer = null;
      while (trickWaiting.length) {{
        const rec = trickWaiting[0];
        const shiftedS = trickNowS(rec.latencyS);
        // A timeout may fire a hair early: anything within 4 ms is due.
        if (rec.t > shiftedS + 0.004) break;
        trickWaiting.shift();
        const gone = typeof rec.until === "number" && Date.now() / 1000 >= rec.until;
        if (!gone) trickStart(rec, Math.max(0, shiftedS - rec.t));
      }}
      trickArm();
    }}

    function trickStart(rec, elapsedS) {{
      if (rec.kind === "tilt") trickTiltStart(rec, elapsedS);
      else if (rec.kind === "paint") trickPaintStart(rec, elapsedS);
      else if (rec.kind === "crack") trickCrackStart(rec, elapsedS);
      else if (rec.kind === "signal") trickSignalStart(rec, elapsedS);
      else trickMoveStart(rec, elapsedS);
    }}

    function trickStillStage() {{
      // The active stage when it shows a still picture (a moving picture
      // counts: it is a picture that now and then moves), else null.
      const stage = getActiveStage();
      if (!stage || !stage.root.classList.contains("active")) return null;
      if (stage.moving) return stage;
      if (stage.image.style.display === "block" && stage.video.style.display !== "block" &&
          stage.html.style.display !== "block") return stage;
      return null;
    }}

    function trickPivotXY(stage) {{
      // The top middle of the picture as the viewer sees it, in the
      // stage's (viewport) pixels: the picture is centered, sized by
      // fitMedia, and turned by the mount's rotate(), so its "up" is that
      // rotation of the screen's up.
      const el = stage.moving ? stage.video : stage.image;
      const vw = window.innerWidth || 1;
      const vh = window.innerHeight || 1;
      const rot = (({rotation_degrees} % 360) + 360) % 360;
      const swap = (rot === 90 || rot === 270);
      let h = parseFloat(el.style.height);
      if (!(h > 0)) h = swap ? vw : vh;
      const r = rot * Math.PI / 180;
      return [vw / 2 + (h / 2) * Math.sin(r), vh / 2 - (h / 2) * Math.cos(r)];
    }}

    function trickPivot(stage) {{
      const p = trickPivotXY(stage);
      return p[0].toFixed(1) + "px " + p[1].toFixed(1) + "px";
    }}

    function trickTiltStart(rec, elapsedS) {{
      const stage = trickStillStage();
      if (!stage || elapsedS >= rec.hold) return;
      // One at a time: from where the picture is now.
      let a0 = 0;
      let pivot;
      const on = stage.trick;
      if (on && on.anim && on.anim.playState !== "finished") {{
        // Another kind (or a tilt that took over from one) holds the
        // picture in a pose of its own: this tilt eases out of it.
        if (on.pose) {{
          trickMoveStart(rec, elapsedS);
          return;
        }}
        a0 = trickAngle(on, trickNowS(on.latencyS) - on.t);
        pivot = on.pivot;
        on.anim.cancel();
      }} else {{
        pivot = trickPivotXY(stage);
        stage.root.style.transformOrigin = trickPivot(stage);
      }}
      const tilt = {{ kind: "tilt", t: rec.t, deg: rec.deg, hold: rec.hold, latencyS: rec.latencyS, a0, pivot,
        anim: null }};
      const total = rec.hold + TRICK_SWING_S;
      const frames = [];
      const push = (e) => frames.push({{
        offset: Math.min(1, e / total),
        transform: "rotate(" + trickAngle(tilt, e).toFixed(3) + "deg)"
      }});
      frames.push({{ offset: 0, transform: "rotate(" + a0.toFixed(3) + "deg)" }});
      const knockEnd = Math.min(TRICK_KNOCK_S, rec.hold);
      for (let e = TRICK_STEP_S; e < knockEnd; e += TRICK_STEP_S) push(e);
      push(rec.hold);
      for (let u = TRICK_STEP_S; u < TRICK_SWING_S; u += TRICK_STEP_S) push(rec.hold + u);
      frames.push({{ offset: 1, transform: "rotate(0deg)" }});
      const anim = stage.root.animate(frames, {{ duration: total * 1000, fill: "none" }});
      anim.currentTime = elapsedS * 1000;
      tilt.anim = anim;
      stage.trick = tilt;
      anim.onfinish = () => {{
        if (stage.trick !== tilt) return;
        stage.trick = null;
        stage.root.style.transformOrigin = "";
      }};
    }}

    /* ---- Picture tricks as matrices (3x3, row-major, about the page's
       top-left; a projective one only for the suck's narrowing). ---- */
    function tmMul(a, b) {{
      const m = new Array(9);
      for (let i = 0; i < 3; i++) {{
        for (let j = 0; j < 3; j++) {{
          m[i * 3 + j] = a[i * 3] * b[j] + a[i * 3 + 1] * b[3 + j] + a[i * 3 + 2] * b[6 + j];
        }}
      }}
      return m;
    }}

    function tmChain(...ms) {{
      return ms.reduce(tmMul);
    }}

    function tmT(x, y) {{
      return [1, 0, x, 0, 1, y, 0, 0, 1];
    }}

    function tmR(deg) {{
      const a = deg * Math.PI / 180;
      const c = Math.cos(a);
      const s = Math.sin(a);
      return [c, -s, 0, s, c, 0, 0, 0, 1];
    }}

    function tmAbout(x, y, m) {{
      return tmChain(tmT(x, y), m, tmT(-x, -y));
    }}

    function tmNorm(m) {{
      const k = m[8];
      return m.map((n) => n / k);
    }}

    function tmLerp(a, b, k) {{
      const p = tmNorm(a);
      const q = tmNorm(b);
      return p.map((n, i) => n + (q[i] - n) * k);
    }}

    function tmCss(m) {{
      const n = tmNorm(m);
      const f = (x) => (Math.abs(x) < 1e-12 ? 0 : +x.toPrecision(9));
      if (Math.abs(n[6]) < 1e-12 && Math.abs(n[7]) < 1e-12) {{
        return "matrix(" + [n[0], n[3], n[1], n[4], n[2], n[5]].map(f).join(",") + ")";
      }}
      return "matrix3d(" + [n[0], n[3], 0, n[6], n[1], n[4], 0, n[7], 0, 0, 1, 0, n[2], n[5], 0, 1]
        .map(f).join(",") + ")";
    }}

    function trickEaseOut(u) {{
      return 1 - Math.pow(1 - u, 3);
    }}

    function trickSmooth(u) {{
      return u <= 0 ? 0 : (u >= 1 ? 1 : u * u * (3 - 2 * u));
    }}

    function trickView() {{
      // The screen as the viewer sees it: page size, their width and
      // height, and their right (c, s) / down (-s, c) in page pixels.
      const vw = window.innerWidth || 1;
      const vh = window.innerHeight || 1;
      const rot = (({rotation_degrees} % 360) + 360) % 360;
      const r = rot * Math.PI / 180;
      const swap = (rot === 90 || rot === 270);
      return {{ vw, vh, rot, c: Math.round(Math.cos(r) * 1e9) / 1e9, s: Math.round(Math.sin(r) * 1e9) / 1e9,
        w: swap ? vh : vw, h: swap ? vw : vh }};
    }}

    function trickPoint(v, x, y) {{
      // A share of the screen as the viewer sees it -> page pixels.
      const dx = (x - 0.5) * v.w;
      const dy = (y - 0.5) * v.h;
      return [v.vw / 2 + dx * v.c - dy * v.s, v.vh / 2 + dx * v.s + dy * v.c];
    }}

    function trickRng(text) {{
      // A small seeded generator (FNV-1a of the text, then mulberry32):
      // the same numbers always give the same shape.
      let h = 2166136261 >>> 0;
      for (let i = 0; i < text.length; i++) {{
        h ^= text.charCodeAt(i);
        h = Math.imul(h, 16777619) >>> 0;
      }}
      return () => {{
        h = (h + 0x6D2B79F5) >>> 0;
        let z = h;
        z = Math.imul(z ^ (z >>> 15), z | 1);
        z ^= z + Math.imul(z ^ (z >>> 7), z | 61);
        return ((z ^ (z >>> 14)) >>> 0) / 4294967296;
      }};
    }}

    function trickMotion(rec, stage, v) {{
      // A picture trick: its pose of the picture e seconds after t, its
      // length, and where its keyframes are sampled ([from, to, step]
      // spans; a still span is sampled at its two ends only).
      const rnd = trickRng(rec.key);
      const cx = v.vw / 2;
      const cy = v.vh / 2;
      const side = rnd() < 0.5 ? -1 : 1;
      if (rec.kind === "tilt") {{
        const p = trickPivotXY(stage);
        const swing = {{ deg: rec.deg, hold: rec.hold, a0: 0 }};
        return {{
          total: rec.hold + TRICK_SWING_S,
          spans: [[0, Math.min(TRICK_KNOCK_S, rec.hold), TRICK_STEP_S],
            [rec.hold, rec.hold + TRICK_SWING_S, TRICK_STEP_S]],
          pose: (e) => tmAbout(p[0], p[1], tmR(trickAngle(swing, e))),
        }};
      }}
      if (rec.kind === "shake") {{
        // A hard knock: the first jolt peaks in under 30 ms, then a rattle
        // that dies away to exactly straight at t + hold.
        const amp = rec.amount / 100 * v.w;
        const roll = side * Math.min(1.2, 0.4 * rec.amount);
        return {{
          total: rec.hold,
          spans: [[0, rec.hold, TRICK_SHAKE_STEP_S]],
          pose: (e) => {{
            const u = Math.min(1, e / rec.hold);
            const env = Math.pow(1 - u, 2) * Math.exp(-1.8 * u);
            const w = 2 * Math.PI * TRICK_SHAKE_HZ * e;
            const dx = side * amp * env * Math.sin(w);
            const dy = -0.3 * amp * env * Math.sin(1.41 * w);
            return tmChain(tmT(dx * v.c - dy * v.s, dx * v.s + dy * v.c),
              tmAbout(cx, cy, tmR(roll * env * Math.sin(0.77 * w))));
          }},
        }};
      }}
      if (rec.kind === "drop") {{
        // Off the nail: a little hop up, then it falls (speeding up, a
        // slight lean) clean out of the bottom; later it is drawn back up
        // and settles with one small bounce past its place.
        const far = v.h * 1.35;
        const lean = side * (2 + 2 * rnd());
        const top = trickPoint(v, 0.5, 0);
        const at = (d, deg) => tmChain(tmT(-v.s * d, v.c * d), tmAbout(top[0], top[1], tmR(deg)));
        return {{
          total: rec.hold + 1,
          spans: [[0, 0.7, TRICK_MOVE_STEP_S], [0.7, rec.hold, rec.hold], [rec.hold, rec.hold + 1, TRICK_MOVE_STEP_S]],
          pose: (e) => {{
            if (e < 0.06) return at(-0.006 * v.h * Math.sin(Math.PI * e / 0.06), 0);
            if (e < 0.66) {{
              const q = (e - 0.06) / 0.6;
              return at(far * q * q, lean * q * q);
            }}
            if (e < rec.hold) return at(far, lean);
            const u = Math.min(1, e - rec.hold);
            const k = Math.exp(-8.4 * u) * (Math.cos(6 * u) + 1.4 * Math.sin(6 * u)) * (1 - Math.pow(u, 4));
            return at(far * k, lean * k);
          }},
        }};
      }}
      // "suck": about the point, along the axis from it to the screen's
      // middle. The picture narrows toward the point (a projective taper:
      // the far side stays wide), stretches along the axis and shrinks
      // into it with a twist.
      const p = trickPoint(v, rec.x, rec.y);
      let ax = cx - p[0];
      let ay = cy - p[1];
      const len = Math.hypot(ax, ay);
      if (len < 1) {{
        ax = v.s;
        ay = -v.c;
      }} else {{
        ax /= len;
        ay /= len;
      }}
      // The farthest the picture (with the backdrop's overhang) reaches
      // from the point along the axis: the taper stays finite inside it.
      let reach = 1;
      for (const [qx, qy] of [[-0.15, -0.15], [1.15, -0.15], [-0.15, 1.15], [1.15, 1.15]]) {{
        reach = Math.max(reach, (qx * v.vw - p[0]) * ax + (qy * v.vh - p[1]) * ay);
      }}
      const twist = side * (14 + 10 * rnd());
      const basis = [ax, -ay, 0, ay, ax, 0, 0, 0, 1];
      const back = [ax, ay, 0, -ay, ax, 0, 0, 0, 1];
      const at = (s, along, across, taper, deg) => tmChain(tmT(p[0], p[1]), tmR(deg), basis,
        [s * along, 0, 0, 0, s * across, 0, 0, 0, 1], [1, 0, 0, 0, 1, 0, -taper / reach, 0, 1], back, tmT(-p[0], -p[1]));
      const tiny = 1e-4;
      return {{
        total: rec.hold + 0.5,
        spans: [[0, 0.8, TRICK_MOVE_STEP_S], [0.8, rec.hold, rec.hold], [rec.hold, rec.hold + 0.5, TRICK_MOVE_STEP_S]],
        pose: (e) => {{
          if (e < 0.8) {{
            const pull = Math.pow(e / 0.8, 2.3);
            const r = Math.sqrt(pull);
            return at(Math.max(tiny, 1 - pull), 1 + 0.8 * r, 1 - 0.45 * r, 0.8 * r, twist * pull);
          }}
          if (e < rec.hold) return at(tiny, 1, 1, 0, twist);
          const u = Math.min(1, (e - rec.hold) / 0.5);
          const s = u < 0.55 ? 1.08 * trickEaseOut(u / 0.55) : 1.08 - 0.08 * trickSmooth((u - 0.55) / 0.45);
          return at(Math.max(tiny, s), 1, 1, 0, twist * (1 - trickEaseOut(u)));
        }},
      }};
    }}

    function trickPoseOf(on, e) {{
      // Where a running picture trick holds the picture e s after its t.
      if (on.pose) return on.pose(Math.max(0, Math.min(on.total, e)));
      return tmAbout(on.pivot[0], on.pivot[1], tmR(trickAngle(on, e)));
    }}

    function trickMoveStart(rec, elapsedS) {{
      // shake, drop, suck, and a tilt that takes over from one of them.
      const stage = trickStillStage();
      if (!stage || elapsedS >= rec.hold) return;
      const v = trickView();
      let from = null;
      const on = stage.trick;
      if (on && on.anim && on.anim.playState !== "finished") {{
        from = trickPoseOf(on, trickNowS(on.latencyS) - on.t);
        on.anim.cancel();
      }}
      const mv = trickMotion(rec, stage, v);
      // The new motion at full strength at once, over what is left of the
      // old pose (eased out to nothing in TRICK_BLEND_S).
      const rest = [1, 0, 0, 0, 1, 0, 0, 0, 1];
      const pose = (e) => {{
        const m = mv.pose(e);
        return from && e < TRICK_BLEND_S ? tmMul(m, tmLerp(from, rest, trickSmooth(e / TRICK_BLEND_S))) : m;
      }};
      const spans = mv.spans.slice();
      if (from) spans.push([0, TRICK_BLEND_S, TRICK_STEP_S]);
      const times = [];
      for (const [a, b, step] of spans) {{
        for (let e = a; e < b; e += step) times.push(e);
        times.push(b);
      }}
      times.sort((a, b) => a - b);
      const frames = [{{ offset: 0, transform: tmCss(pose(0)) }}];
      let last = 0;
      for (const e of times) {{
        if (e <= last + 1e-6 || e >= mv.total - 1e-6) continue;
        frames.push({{ offset: e / mv.total, transform: tmCss(pose(e)) }});
        last = e;
      }}
      frames.push({{ offset: 1, transform: tmCss(pose(mv.total)) }});
      stage.root.style.transformOrigin = "0px 0px";
      const anim = stage.root.animate(frames, {{ duration: mv.total * 1000, fill: "none" }});
      anim.currentTime = elapsedS * 1000;
      const move = {{ kind: rec.kind, t: rec.t, latencyS: rec.latencyS, total: mv.total, pose, anim }};
      stage.trick = move;
      anim.onfinish = () => {{
        if (stage.trick !== move) return;
        stage.trick = null;
        stage.root.style.transformOrigin = "";
      }};
    }}

    /* ---- Marks: paint on the picture, cracks on the glass. ---- */
    function trickShade(color, k) {{
      // #rrggbb mixed toward white (k > 0) or black (k < 0) by |k|.
      const n = parseInt(color.slice(1), 16);
      const ch = [(n >> 16) & 255, (n >> 8) & 255, n & 255]
        .map((c) => Math.round(k >= 0 ? c + (255 - c) * k : c * (1 + k)));
      return "rgb(" + ch.join(",") + ")";
    }}

    function trickPx(n) {{
      return n.toFixed(1);
    }}

    function trickBlobPath(pts) {{
      // A closed smooth outline through the points (Catmull-Rom as cubics).
      const n = pts.length;
      const P = (i) => pts[(i + n) % n];
      let d = "M" + trickPx(pts[0][0]) + " " + trickPx(pts[0][1]);
      for (let i = 0; i < n; i++) {{
        const p0 = P(i - 1);
        const p1 = P(i);
        const p2 = P(i + 1);
        const p3 = P(i + 2);
        d += "C" + trickPx(p1[0] + (p2[0] - p0[0]) / 6) + " " + trickPx(p1[1] + (p2[1] - p0[1]) / 6) + " " +
          trickPx(p2[0] - (p3[0] - p1[0]) / 6) + " " + trickPx(p2[1] - (p3[1] - p1[1]) / 6) + " " +
          trickPx(p2[0]) + " " + trickPx(p2[1]);
      }}
      return d + "Z";
    }}

    function trickMarkRemove(list, mark) {{
      const i = list.indexOf(mark);
      if (i >= 0) list.splice(i, 1);
      if (mark.timer !== null) window.clearTimeout(mark.timer);
      mark.timer = null;
      if (mark.el.parentNode) mark.el.parentNode.removeChild(mark.el);
    }}

    function trickMarkPlace(list, cap, el, stage, rec, elapsedS) {{
      // On screen until t + hold, then a one-second fade; the oldest goes
      // past the cap.
      while (list.length >= cap) trickMarkRemove(list, list[0]);
      const mark = {{ el, stage, timer: null }};
      list.push(mark);
      mark.timer = window.setTimeout(() => {{
        mark.timer = null;
        const fade = el.animate([{{ opacity: 1 }}, {{ opacity: 0 }}], {{ duration: TRICK_FADE_MS, fill: "forwards" }});
        fade.onfinish = () => trickMarkRemove(list, mark);
      }}, Math.max(0, (rec.hold - elapsedS) * 1000));
      return mark;
    }}

    function trickSplatHtml(rec, v) {{
      // The splat in the viewer's upright about its middle: a lobed blob
      // with fingers ending in beads, drops flung round it, a soft gloss,
      // and drips (each its own element, run by a Web Animation).
      const rnd = trickRng(rec.eid + "|" + rec.t + "|" + rec.x + "|" + rec.y);
      // R: the rim's mean radius is 0.8 R, so the blobby middle is `size` screen-widths across.
      const R = rec.size * v.w / 1.6;
      const col = rec.color;
      const light = trickShade(col, 0.4);
      const dark = trickShade(col, -0.45);
      const id = "trickPaint" + (++trickMarkSeq);
      const pts = [];
      const beads = [];
      const drops = [];
      const polar = (a, r) => pts.push([Math.cos(a) * r, Math.sin(a) * r]);
      // Drips hang from the lower rim (the viewer's down): the rim swells
      // where each leaves, then a run with a round bead at its end.
      const hangs = [];
      const count = 2 + Math.floor(rnd() * 3);
      for (let i = 0; i < count; i++) {{
        const a = Math.PI * (0.25 + 0.5 * (i + 0.15 + 0.7 * rnd()) / count);
        const wid = R * (0.08 + 0.06 * rnd());
        hangs.push([a, wid, R * (0.35 + 1.0 * rnd())]);
      }}
      const swell = (a) => {{
        let out = 0;
        for (const [ha, wid] of hangs) {{
          const d = Math.atan2(Math.sin(a - ha), Math.cos(a - ha)) * R / (wid * 1.6);
          out += wid * 1.3 * Math.exp(-d * d);
        }}
        return out;
      }};
      // A lumpy rim (a few slow waves and some noise) with fingers thrown
      // out at a few places, never two side by side.
      const lobes = 26 + Math.floor(rnd() * 8);
      const turn = rnd() * Math.PI * 2;
      const ph = [rnd() * 6.3, rnd() * 6.3, rnd() * 6.3];
      const fingers = new Set();
      const want = 4 + Math.floor(rnd() * 4);
      for (let tries = 0; fingers.size < want && tries < 60; tries++) {{
        const i = Math.floor(rnd() * lobes);
        if (!fingers.has(i - 1) && !fingers.has(i + 1) && !fingers.has(i)) fingers.add(i);
      }}
      for (let i = 0; i < lobes; i++) {{
        const a = turn + (i + (rnd() - 0.5) * 0.4) * 2 * Math.PI / lobes;
        if (fingers.has(i)) {{
          // A finger of paint: wide where it leaves the blob, a thin neck,
          // a round bead at its end, now and then a drop beyond it.
          const tip = R * (1.12 + 0.6 * rnd());
          const hw = R * (0.035 + 0.035 * rnd());
          polar(a - 0.7 * hw / R, R * 0.97);
          polar(a - 1.15 * hw / tip, tip - hw * 0.5);
          polar(a, tip + hw * 0.95);
          polar(a + 1.15 * hw / tip, tip - hw * 0.5);
          polar(a + 0.7 * hw / R, R * 0.97);
          beads.push([Math.cos(a) * tip, Math.sin(a) * tip, hw]);
          if (rnd() < 0.55) {{
            const r = tip + hw * 3 + R * 0.15 * rnd();
            drops.push([Math.cos(a) * r, Math.sin(a) * r, hw * (0.6 + 0.35 * rnd()), a]);
          }}
        }} else {{
          polar(a, R * (0.8 + 0.08 * Math.sin(3 * a + ph[0]) + 0.06 * Math.sin(5 * a + ph[1]) +
            0.04 * Math.sin(9 * a + ph[2]) + 0.12 * (rnd() - 0.5)) + swell(a));
        }}
      }}
      const flung = 8 + Math.floor(rnd() * 6);
      for (let i = 0; i < flung; i++) {{
        const a = rnd() * Math.PI * 2;
        const far = 1.25 + 1.0 * rnd();
        drops.push([Math.cos(a) * R * far, Math.sin(a) * R * far, R * Math.max(0.015, 0.085 - 0.06 * (far - 1.25)), a]);
      }}
      const body = trickBlobPath(pts);
      let dropsSvg = "";
      let glints = "";
      for (const [x, y, r, a] of drops) {{
        dropsSvg += "<ellipse cx='" + trickPx(x) + "' cy='" + trickPx(y) + "' rx='" + trickPx(r * 1.35) + "' ry='" +
          trickPx(r) + "' transform='rotate(" + (a * 180 / Math.PI).toFixed(1) + " " + trickPx(x) + " " + trickPx(y) +
          ")'/>";
        if (r > R * 0.035) {{
          glints += "<circle cx='" + trickPx(x - r * 0.35) + "' cy='" + trickPx(y - r * 0.4) + "' r='" +
            trickPx(r * 0.28) + "'/>";
        }}
      }}
      for (const [x, y, hw] of beads) {{
        glints += "<circle cx='" + trickPx(x - hw * 0.35) + "' cy='" + trickPx(y - hw * 0.4) + "' r='" +
          trickPx(hw * 0.3) + "'/>";
      }}
      const B = R * 3.6;
      const svg = "<svg class='trick-splat' width='" + trickPx(2 * B) + "' height='" + trickPx(2 * B) +
        "' viewBox='" + trickPx(-B) + " " + trickPx(-B) + " " + trickPx(2 * B) + " " + trickPx(2 * B) +
        "' style='left:" + trickPx(-B) + "px;top:" + trickPx(-B) + "px'><defs>" +
        "<radialGradient id='" + id + "b' cx='0.4' cy='0.36' r='0.72'><stop offset='0' stop-color='" + light +
        "'/><stop offset='0.5' stop-color='" + col + "'/><stop offset='1' stop-color='" + dark + "'/></radialGradient>" +
        "<radialGradient id='" + id + "g' cx='0.5' cy='0.5' r='0.5'><stop offset='0' stop-color='#fff' " +
        "stop-opacity='0.75'/><stop offset='1' stop-color='#fff' stop-opacity='0'/></radialGradient></defs>" +
        "<g fill='rgba(0,0,0,0.32)' transform='translate(" + trickPx(R * 0.025) + " " + trickPx(R * 0.05) + ")'>" +
        "<path d='" + body + "'/>" + dropsSvg + "</g>" +
        "<g fill='url(#" + id + "b)' stroke='" + dark + "' stroke-opacity='0.55' stroke-width='" +
        trickPx(Math.max(1, R * 0.02)) + "'><path d='" + body + "'/>" + dropsSvg + "</g>" +
        "<ellipse cx='" + trickPx(-R * 0.3) + "' cy='" + trickPx(-R * 0.32) + "' rx='" + trickPx(R * 0.42) +
        "' ry='" + trickPx(R * 0.2) + "' transform='rotate(-32 " + trickPx(-R * 0.3) + " " + trickPx(-R * 0.32) +
        ")' fill='url(#" + id + "g)'/>" +
        "<ellipse cx='" + trickPx(-R * 0.4) + "' cy='" + trickPx(-R * 0.43) + "' rx='" + trickPx(R * 0.1) +
        "' ry='" + trickPx(R * 0.05) + "' transform='rotate(-32 " + trickPx(-R * 0.4) + " " + trickPx(-R * 0.43) +
        ")' fill='#fff' fill-opacity='0.8'/>" +
        "<g fill='#fff' fill-opacity='0.6'>" + glints + "</g></svg>";
      // Each drip runs behind the blob from its swelling: a column that
      // narrows a little, with a round bead at its end, uncovered as its
      // runner slides down, slowing as it goes.
      let drips = "";
      const runs = [];
      for (const [a, wid, len] of hangs) {{
        const x0 = Math.cos(a) * R * 0.74;
        const y0 = Math.sin(a) * R * 0.74;
        const W = wid * 1.5;
        const col0 = wid;
        const bead = wid * 1.38;
        drips += "<div class='trick-drip' style='left:" + trickPx(x0 - W / 2) + "px;top:" + trickPx(y0) +
          "px;width:" + trickPx(W) + "px;height:" + trickPx(len + W) + "px'><div style='height:" +
          trickPx(len + W) + "px'><i style='left:" + trickPx((W - col0) / 2) + "px;width:" + trickPx(col0) +
          "px;height:" + trickPx(len + W / 2) + "px;clip-path:polygon(0 0,100% 0,90% 100%,10% 100%);" +
          "background:linear-gradient(90deg," + dark + "," + col + " 26%," + trickShade(col, 0.22) + " 40%," + col +
          " 58%," + dark + ")'></i><i style='left:" + trickPx((W - bead) / 2) + "px;top:" +
          trickPx(len + W / 2 - bead * 0.62) + "px;width:" + trickPx(bead) + "px;height:" + trickPx(bead * 1.1) +
          "px;border-radius:50%;background:radial-gradient(circle at 36% 30%," + light + "," + col + " 42%," +
          dark + ")'></i></div></div>";
        runs.push([len, 3000 + 1500 * rnd(), 200 + 500 * rnd()]);
      }}
      return {{ html: drips + svg, runs }};
    }}

    function trickPaintStart(rec, elapsedS) {{
      const stage = trickStillStage();
      if (!stage || elapsedS >= rec.hold) return;
      const v = trickView();
      const p = trickPoint(v, rec.x, rec.y);
      if (!stage.paint) {{
        stage.paint = document.createElement("div");
        stage.paint.className = "trick-paint";
        stage.root.appendChild(stage.paint);
      }}
      const splat = trickSplatHtml(rec, v);
      const el = document.createElement("div");
      el.className = "trick-mark";
      el.style.left = trickPx(p[0]) + "px";
      el.style.top = trickPx(p[1]) + "px";
      el.style.transform = "rotate(" + v.rot + "deg)";
      el.innerHTML = "<div class='trick-land'>" + splat.html + "</div>";
      stage.paint.appendChild(el);
      trickMarkPlace(trickPaints, TRICK_PAINT_MAX, el, stage, rec, elapsedS);
      if (elapsedS > 0.3) return;
      // It lands: thrown on, a little too big, then flat.
      el.firstChild.animate([
        {{ transform: "scale(0.3)", opacity: 0 }},
        {{ transform: "scale(1.1)", opacity: 1, offset: 0.4 }},
        {{ transform: "scale(0.97)", offset: 0.72 }},
        {{ transform: "scale(1)" }},
      ], {{ duration: 280, easing: "ease-out" }});
      const runners = el.querySelectorAll(".trick-drip > div");
      runners.forEach((runner, i) => {{
        const [len, ms, delay] = splat.runs[i];
        runner.animate([{{ transform: "translateY(" + trickPx(-len) + "px)" }}, {{ transform: "translateY(0px)" }}],
          {{ duration: ms, delay, easing: "cubic-bezier(0.3, 0.55, 0.4, 1)", fill: "backwards" }});
      }});
    }}

    function trickCrackSvg(rec, v, p) {{
      // Broken glass in the viewer's upright about the point: a dozen
      // long uneven cracks (thicker near the point), a branch or two, a
      // tight web of short lines round the point, chips at its heart and
      // a faint whitish bruise. Each line is drawn bright over a darker
      // twin beside it, so it shows on any picture.
      const rnd = trickRng(rec.eid + "|" + rec.t + "|" + rec.x + "|" + rec.y);
      const L = rec.size * v.w;
      // The weight follows the size: 1 at the default 0.6, about 0.9 at
      // 0.5 and 1.8 at 1.5 (twice as heavy), so a bigger hit looks worse.
      const heavy = Math.pow(rec.size / 0.6, 0.63);
      const u = Math.max(1, v.w / 1280) * heavy;
      const line = (pts) => "M" + pts.map((q) => trickPx(q[0]) + " " + trickPx(q[1])).join("L");
      const thick = [];
      const thin = [];
      const fine = [];
      const rays = [];
      // More rays and branches the bigger it is (11 to 14 at 0.6).
      const count = Math.round(7 + 7 * rec.size) + Math.floor(rnd() * 4);
      const branchChance = [Math.min(0.9, 0.3 + 0.5 * rec.size), Math.min(0.6, 0.22 * rec.size / 0.6),
        Math.max(0, 0.45 * (rec.size - 0.8))];
      const turn = rnd() * Math.PI * 2;
      for (let i = 0; i < count; i++) {{
        const a = turn + (i + (rnd() - 0.5) * 0.7) * 2 * Math.PI / count;
        const len = L * (0.3 + 0.7 * Math.pow(rnd(), 0.6));
        const steps = 5 + Math.floor(rnd() * 4);
        let dir = a;
        let x = Math.cos(a) * L * 0.006;
        let y = Math.sin(a) * L * 0.006;
        const pts = [[x, y]];
        const dirs = [];
        for (let k = 0; k < steps; k++) {{
          dir += (rnd() - 0.5) * 0.42 + (a - dir) * 0.3;
          const seg = len / steps * (0.65 + 0.7 * rnd());
          // A small zigzag halfway along each piece.
          const kink = (rnd() - 0.5) * seg * 0.16;
          pts.push([x + Math.cos(dir) * seg * 0.5 - Math.sin(dir) * kink, y + Math.sin(dir) * seg * 0.5 + Math.cos(dir) * kink]);
          x += Math.cos(dir) * seg;
          y += Math.sin(dir) * seg;
          pts.push([x, y]);
          dirs.push(dir);
        }}
        const half = 2 * Math.ceil(steps / 2);
        thick.push(line(pts.slice(0, half + 1)));
        thin.push(line(pts.slice(half)));
        rays.push(pts);
        for (let b = 0; b < 3; b++) {{
          if (b === 2 && !branchChance[2]) break;
          if (rnd() > branchChance[b]) continue;
          const k = 1 + Math.floor(rnd() * (steps - 2));
          let bd = dirs[k] + (rnd() < 0.5 ? -1 : 1) * (0.35 + 0.5 * rnd());
          let [bx, by] = pts[2 * k + 2];
          const blen = len * (0.12 + 0.3 * rnd());
          const branch = [[bx, by]];
          for (let s = 0; s < 3; s++) {{
            bd += (rnd() - 0.5) * 0.5;
            bx += Math.cos(bd) * blen / 3;
            by += Math.sin(bd) * blen / 3;
            branch.push([bx, by]);
          }}
          thin.push(line(branch));
        }}
      }}
      // A ray's point at a distance from the middle (along its polyline).
      const at = (pts, r) => {{
        for (let k = 1; k < pts.length; k++) {{
          const d0 = Math.hypot(pts[k - 1][0], pts[k - 1][1]);
          const d1 = Math.hypot(pts[k][0], pts[k][1]);
          if (d1 >= r) {{
            const f = d1 > d0 ? (r - d0) / (d1 - d0) : 0;
            return [pts[k - 1][0] + (pts[k][0] - pts[k - 1][0]) * f, pts[k - 1][1] + (pts[k][1] - pts[k - 1][1]) * f];
          }}
        }}
        return null;
      }};
      const order = rays.slice().sort((p1, p2) => Math.atan2(p1[1][1], p1[1][0]) - Math.atan2(p2[1][1], p2[1][0]));
      // The web round the point; a bigger hit adds wider, fuller rings.
      const more = Math.max(0, rec.size - 0.6);
      const rings = [[0.015, 1], [0.03, 0.97], [0.065, 0.85], [0.11, Math.min(0.9, 0.6 + 0.4 * more)],
        [0.17, Math.min(0.8, 0.3 + 0.5 * more)]];
      if (more > 0) rings.push([0.24, Math.min(0.6, 0.6 * more)], [0.33, Math.min(0.4, 0.4 * Math.max(0, rec.size - 0.9))]);
      for (const [share, chance] of rings) {{
        const rr = Math.max(8 * u, L * share);
        for (let i = 0; i < order.length; i++) {{
          if (rnd() > chance) continue;
          const q1 = at(order[i], rr * (0.85 + 0.3 * rnd()));
          const q2 = at(order[(i + 1) % order.length], rr * (0.85 + 0.3 * rnd()));
          if (!q1 || !q2) continue;
          const bow = 0.88 + 0.24 * rnd();
          fine.push(line([q1, [(q1[0] + q2[0]) / 2 * bow, (q1[1] + q2[1]) / 2 * bow], q2]));
        }}
      }}
      const chips = Math.round(5 + 7 * rec.size);
      for (let i = 0; i < chips; i++) {{
        const a = rnd() * Math.PI * 2;
        const r0 = L * 0.012 * rnd();
        const r1 = r0 + L * (0.008 + 0.018 * rnd());
        const b = a + (rnd() - 0.5) * 0.8;
        fine.push(line([[Math.cos(a) * r0, Math.sin(a) * r0], [Math.cos(b) * r1, Math.sin(b) * r1]]));
      }}
      const id = "trickCrack" + (++trickMarkSeq);
      const bruise = Math.max(16 * u, L * 0.07);
      // A heavy hit breaks the panel under the glass too: a blot of black
      // ink at the point (none at 0.7 or less, full at 1.5) with smaller
      // blots round it, and from about 1.1 a few dead columns of colored
      // pixels running the screen's height. Its own generator, so the
      // lines above keep their shapes.
      const ink = Math.min(1, Math.max(0, (rec.size - 0.7) / 0.8));
      let inkSvg = "";
      if (ink > 0) {{
        const irnd = trickRng(rec.eid + "|" + rec.t + "|" + rec.x + "|" + rec.y + "|ink");
        const blot = (cx, cy, R, n) => {{
          const pts = [];
          for (let i = 0; i < n; i++) {{
            const a = (i + (irnd() - 0.5) * 0.6) * 2 * Math.PI / n;
            const r = R * (irnd() < 0.2 ? 1.3 + 0.9 * irnd() : 0.55 + 0.5 * irnd());
            pts.push([cx + Math.cos(a) * r, cy + Math.sin(a) * r]);
          }}
          return "<path d='" + trickBlobPath(pts) + "' fill='url(#" + id + "i)'/>";
        }};
        const R = L * 0.035 * (0.4 + 0.6 * ink);
        // Dead pieces of the panel between the rays, ending at a crack
        // line, darkest at the point (the ink's gradient is about it).
        const reachInk = L * (0.035 + 0.045 * ink);
        for (let i = 0; i < order.length; i++) {{
          if (irnd() > 0.25 + 0.5 * ink) continue;
          const a = order[i];
          const b = order[(i + 1) % order.length];
          const r1 = reachInk * (0.45 + 0.55 * irnd());
          const r2 = reachInk * (0.45 + 0.55 * irnd());
          const pts = [[0, 0]];
          for (const f of [0.35, 0.7, 1]) pts.push(at(a, r1 * f));
          const ea = pts[pts.length - 1];
          const eb = at(b, r2);
          if (pts.some((q) => !q) || !eb) continue;
          // A ragged edge between the two rays: the ink seeping on.
          const a1 = Math.atan2(ea[1], ea[0]);
          let a2 = Math.atan2(eb[1], eb[0]);
          if (a2 < a1) a2 += 2 * Math.PI;
          if (a2 - a1 > Math.PI) continue;
          for (let s = 1; s < 6; s++) {{
            const f = s / 6;
            const r = (r1 + (r2 - r1) * f) * (0.72 + 0.5 * irnd());
            pts.push([Math.cos(a1 + (a2 - a1) * f) * r, Math.sin(a1 + (a2 - a1) * f) * r]);
          }}
          for (const f of [1, 0.7, 0.35]) pts.push(at(b, r2 * f));
          if (pts.some((q) => !q)) continue;
          inkSvg += "<path d='" + trickBlobPath(pts) + "' fill='url(#" + id + "w)'/>";
        }}
        inkSvg += blot(0, 0, R, 16);
        const cols = rec.size >= 1.1 ? Math.round(1 + 4 * (rec.size - 1.1) / 0.4) : 0;
        const hues = ["#ff2bd6", "#22e4ff", "#f4f4f4", "#3dff6a", "#ffe23d"];
        const far = 2 * Math.max(v.vw, v.vh);
        for (let i = 0; i < cols; i++) {{
          const x = (irnd() - 0.5) * R * 3;
          inkSvg += "<path d='M" + trickPx(x) + " " + trickPx(-far) + "V" + trickPx(far) + "' stroke='" +
            hues[Math.floor(irnd() * hues.length)] + "' stroke-opacity='" + (0.55 + 0.35 * irnd()).toFixed(2) +
            "' stroke-width='" + trickPx(Math.max(1, v.w / 1280) * (1 + 2 * irnd())) + "'/>";
        }}
      }}
      const paths = (widths) =>
        "<path d='" + thick.join("") + "' stroke-width='" + trickPx(widths[0]) + "'/>" +
        "<path d='" + thin.join("") + "' stroke-width='" + trickPx(widths[1]) + "'/>" +
        "<path d='" + fine.join("") + "' stroke-width='" + trickPx(widths[2]) + "'/>";
      return "<svg class='trick-crack' width='" + v.vw + "' height='" + v.vh + "'><defs><radialGradient id='" + id +
        "'><stop offset='0' stop-color='#fff' stop-opacity='0.7'/><stop offset='0.45' stop-color='#eef4ff' " +
        "stop-opacity='0.25'/><stop offset='1' stop-color='#fff' stop-opacity='0'/></radialGradient>" +
        "<radialGradient id='" + id + "i'><stop offset='0' stop-color='#000' stop-opacity='0.97'/>" +
        "<stop offset='0.62' stop-color='#07030d' stop-opacity='0.9'/><stop offset='0.85' stop-color='#1a0830' " +
        "stop-opacity='0.55'/><stop offset='1' stop-color='#000' stop-opacity='0'/></radialGradient>" +
        "<radialGradient id='" + id + "w' gradientUnits='userSpaceOnUse' cx='0' cy='0' r='" +
        trickPx(Math.max(1, L * (0.035 + 0.045 * ink) * 1.1)) + "'><stop offset='0' stop-color='#000' " +
        "stop-opacity='0.96'/><stop offset='0.5' stop-color='#05020a' stop-opacity='0.88'/><stop offset='0.8' " +
        "stop-color='#1b0a2e' stop-opacity='0.5'/><stop offset='1' stop-color='#2a1040' stop-opacity='0'/>" +
        "</radialGradient></defs>" +
        "<g transform='translate(" + trickPx(p[0]) + " " + trickPx(p[1]) + ") rotate(" + v.rot + ")'>" +
        "<circle r='" + trickPx(bruise) + "' fill='url(#" + id + ")'/>" + inkSvg +
        "<g fill='none' stroke='rgba(0,0,0,0.6)' stroke-linejoin='round' stroke-linecap='round' transform='translate(" +
        trickPx(1.1 * u) + " " + trickPx(1.3 * u) + ")'>" + paths([3.6 * u, 2.6 * u, 2.0 * u]) + "</g>" +
        "<g fill='none' stroke='rgba(205,228,255,0.28)' stroke-linejoin='round' stroke-linecap='round'>" +
        "<path d='" + thick.join("") + "' stroke-width='" + trickPx(5.5 * u) + "'/></g>" +
        "<g fill='none' stroke='rgba(255,255,255,0.93)' stroke-linejoin='round' stroke-linecap='round'>" +
        paths([2.3 * u, 1.45 * u, 1.1 * u]) + "</g>" +
        "<circle r='" + trickPx(2.2 * u) + "' fill='#fff' fill-opacity='0.9'/></g></svg>";
    }}

    function trickCrackStart(rec, elapsedS) {{
      // On the glass: whatever is on screen, even a video or nothing.
      if (elapsedS >= rec.hold || !trickGlassEl) return;
      const v = trickView();
      const p = trickPoint(v, rec.x, rec.y);
      const el = document.createElement("div");
      el.className = "trick-mark";
      el.innerHTML = trickCrackSvg(rec, v, p);
      trickGlassEl.appendChild(el);
      trickMarkPlace(trickCracks, TRICK_CRACK_MAX, el, null, rec, elapsedS);
      if (elapsedS > 0.3) return;
      // The hit: a short white flash at the point.
      const size = v.w * (0.3 + 0.3 * rec.size);
      const flash = document.createElement("div");
      flash.className = "trick-flash";
      flash.style.left = trickPx(p[0] - size / 2) + "px";
      flash.style.top = trickPx(p[1] - size / 2) + "px";
      flash.style.width = trickPx(size) + "px";
      flash.style.height = trickPx(size) + "px";
      trickGlassEl.appendChild(flash);
      const pop = flash.animate([
        {{ opacity: 0, transform: "scale(0.4)" }},
        {{ opacity: 1, transform: "scale(0.8)", offset: 0.15 }},
        {{ opacity: 0, transform: "scale(1.15)" }},
      ], {{ duration: 280, easing: "ease-out", fill: "forwards" }});
      pop.onfinish = () => {{
        if (flash.parentNode) flash.parentNode.removeChild(flash);
      }};
    }}

    function trickSnowMake() {{
      // One small tile of television snow, made once from a seeded
      // generator: grey grains, a little streaky along each line.
      if (trickSnowTile !== null) return trickSnowTile;
      trickSnowTile = "";
      try {{
        const n = TRICK_SNOW_TILE;
        const canvas = document.createElement("canvas");
        canvas.width = n;
        canvas.height = n;
        const ctx = canvas.getContext("2d");
        const img = ctx.createImageData(n, n);
        const rnd = trickRng("snow");
        for (let y = 0; y < n; y++) {{
          let prev = rnd();
          for (let x = 0; x < n; x++) {{
            const r = rnd();
            prev = prev * 0.3 + r * 0.7;
            const g = Math.max(0, Math.min(255, Math.round((prev - 0.5) * 1.6 * 255 + 116)));
            const i = (y * n + x) * 4;
            img.data[i] = g;
            img.data[i + 1] = g;
            img.data[i + 2] = g;
            img.data[i + 3] = 255;
          }}
        }}
        ctx.putImageData(img, 0, 0);
        trickSnowTile = canvas.toDataURL("image/png");
      }} catch (_) {{
        trickSnowTile = "";
      }}
      return trickSnowTile;
    }}

    function trickSignalBand(view, background, seconds, delayS) {{
      // A faint band drifting slowly down the screen, on the compositor.
      const band = document.createElement("div");
      band.className = "trick-signal-band";
      band.style.background = background;
      view.appendChild(band);
      band.animate([{{ transform: "translateY(-100%)" }}, {{ transform: "translateY(300%)" }}],
        {{ duration: seconds * 1000, delay: -delayS * 1000, iterations: Infinity }});
    }}

    function trickSignalShow(look) {{
      // Puts up the look (black needs nothing but the sheet), in a box the
      // size of the screen as the viewer sees it, turned upright to them.
      trickSignalLook = look;
      trickSignalEl.innerHTML = "";
      if (look === "black") return;
      const v = trickView();
      const view = document.createElement("div");
      view.className = "trick-signal-view";
      view.style.width = v.w + "px";
      view.style.height = v.h + "px";
      view.style.transform = "translate(-50%, -50%) rotate(" + v.rot + "deg)";
      if (look === "bars") {{
        // An old television's test card, simplified: seven bars, a short
        // row of their opposites, a strip of dark blocks (the bottom
        // blocks' widths in 28ths, the bars being 4 each).
        const row = (top, height, cells) => "<div class='trick-bars-row' style='top:" + top + "%;height:" + height +
          "%'>" + cells.map((c) => "<i style='background:" + c[0] + ";flex-grow:" + c[1] + "'></i>").join("") +
          "</div>";
        const bars = ["#bfbfbf", "#bfbf00", "#00bfbf", "#00bf00", "#bf00bf", "#bf0000", "#0000bf"];
        const under = ["#0000bf", "#131313", "#bf00bf", "#131313", "#00bfbf", "#131313", "#bfbfbf"];
        view.innerHTML = row(0, 67, bars.map((c) => [c, 1])) + row(67, 8, under.map((c) => [c, 1])) +
          row(75, 25, [["#00214c", 5], ["#f2f2f2", 5], ["#32006a", 5], ["#131313", 5], ["#090909", 1.333],
            ["#131313", 1.333], ["#1d1d1d", 1.334], ["#131313", 4]]) +
          // A tube's lines and its darker corners.
          "<div style='inset:0;background:repeating-linear-gradient(0deg,rgba(0,0,0,0.14) 0,rgba(0,0,0,0.14) 1px," +
          "rgba(0,0,0,0) 1px,rgba(0,0,0,0) 3px)'></div>" +
          "<div style='inset:0;background:radial-gradient(ellipse at center,rgba(0,0,0,0) 55%,rgba(0,0,0,0.38) 100%)'></div>";
        trickSignalBand(view, "linear-gradient(rgba(255,255,255,0),rgba(255,255,255,0.1),rgba(255,255,255,0))", 7, 2);
      }} else {{
        // Snow: the tile, tiled over a layer a tile bigger than the screen
        // (it starts a tile up and left), jumped between seeded offsets TRICK_SNOW_HZ times a
        // second (a stepped transform: the compositor moves it; it is
        // never redrawn).
        // (A grain is about a 480th of the screen's width, an old tube's
        // own: 2 px on a 1080 px screen, so it reads from across a room.)
        const scale = Math.max(1, Math.round(v.w / 480));
        const span = TRICK_SNOW_TILE * scale;
        const snow = document.createElement("div");
        snow.className = "trick-snow";
        snow.style.left = -span + "px";
        snow.style.top = -span + "px";
        snow.style.width = (v.w + span) + "px";
        snow.style.height = (v.h + span) + "px";
        snow.style.backgroundImage = "url(" + trickSnowMake() + ")";
        snow.style.backgroundSize = span + "px " + span + "px";
        snow.style.imageRendering = "pixelated";
        view.appendChild(snow);
        const rnd = trickRng("snow jumps");
        const jumps = [];
        for (let i = 0; i < TRICK_SNOW_JUMPS; i++) {{
          jumps.push({{ transform: "translate(" + Math.floor(rnd() * span) + "px," + Math.floor(rnd() * span) + "px)",
            offset: i / TRICK_SNOW_JUMPS, easing: "steps(1, end)" }});
        }}
        jumps.push(Object.assign({{}}, jumps[0], {{ offset: 1 }}));
        snow.animate(jumps, {{ duration: TRICK_SNOW_JUMPS / TRICK_SNOW_HZ * 1000, iterations: Infinity }});
        trickSignalBand(view, "linear-gradient(rgba(255,255,255,0),rgba(255,255,255,0.09),rgba(255,255,255,0))", 5, 1);
        trickSignalBand(view, "linear-gradient(rgba(0,0,0,0),rgba(0,0,0,0.22),rgba(0,0,0,0))", 9, 4);
      }}
      trickSignalEl.appendChild(view);
    }}

    function trickSignalBlink(on, skip) {{
      // Runs the blinks (the signal going when `on`, coming back when
      // not); `skip` starts with the sheet already where the blinks end.
      // Once it is back, the look is taken down: nothing runs.
      if (trickSignalAnim) {{
        trickSignalAnim.onfinish = null;
        trickSignalAnim.cancel();
        trickSignalAnim = null;
      }}
      const done = () => {{
        trickSignalEl.style.visibility = "hidden";
        trickSignalEl.innerHTML = "";
        trickSignalLook = "";
      }};
      trickSignalEl.style.visibility = "visible";
      trickSignalEl.style.opacity = on ? "1" : "0";
      if (!on && skip) done();
      if (skip) return;
      const anim = trickSignalEl.animate(TRICK_SIGNAL_BLINKS,
        {{ duration: TRICK_SIGNAL_BLINK_MS, direction: on ? "normal" : "reverse" }});
      trickSignalAnim = anim;
      anim.onfinish = () => {{
        if (trickSignalAnim !== anim) return;
        trickSignalAnim = null;
        // The sheet rests at its own opacity, no animation kept.
        anim.cancel();
        if (!on) done();
      }};
    }}

    function trickSignalArm() {{
      if (trickSignalTimer !== null) window.clearTimeout(trickSignalTimer);
      trickSignalTimer = window.setTimeout(() => {{
        trickSignalTimer = null;
        trickSignalEndMs = null;
        trickSignalBlink(false, false);
      }}, Math.max(0, trickSignalEndMs - Date.now()));
    }}

    function trickSignalStart(rec, elapsedS) {{
      // On the screen itself: whatever it shows, even a video or nothing.
      if (elapsedS >= rec.hold || !trickSignalEl) return;
      const endMs = Date.now() + (rec.hold - elapsedS) * 1000;
      if (trickSignalEndMs !== null) {{
        // One is on: this one's look takes its place, and the later of
        // the two ends stands.
        if (rec.look !== trickSignalLook) trickSignalShow(rec.look);
        if (endMs > trickSignalEndMs) {{
          trickSignalEndMs = endMs;
          trickSignalArm();
        }}
        return;
      }}
      trickSignalEndMs = endMs;
      trickSignalShow(rec.look);
      trickSignalBlink(true, elapsedS > TRICK_SIGNAL_BLINK_MS / 1000);
      trickSignalArm();
    }}

    function trickLeave(stage) {{
      // Another stage took the screen: this one's trick is over; it holds
      // where it is while it fades out.
      const on = stage && stage.trick;
      if (on && on.anim && on.anim.playState === "running") on.anim.pause();
    }}

    function trickReset(stage) {{
      // The stage is being cleared: straight again, no trick and no paint
      // on it.
      for (let i = trickPaints.length - 1; i >= 0; i--) {{
        if (trickPaints[i].stage === stage) trickMarkRemove(trickPaints, trickPaints[i]);
      }}
      const on = stage.trick;
      if (!on) return;
      stage.trick = null;
      if (on.anim) on.anim.cancel();
      stage.root.style.transformOrigin = "";
    }}

    function applyControl(control) {{
      if (!control) {{
        return;
      }}
      if (control.action === "next") {{
        advancePlaylist(1);
      }} else if (control.action === "previous") {{
        advancePlaylist(-1);
      }} else if (control.action === "pause") {{
        const activeStage = getActiveStage();
        // A moving picture pauses as a picture does; its clip and waits
        // freeze with it (movingFreeze / movingThaw).
        const movingShown = !!activeStage.moving;
        const videoVisible = activeStage.video.style.display === "block" && !movingShown;
        const wasPaused = activeStage.video.paused;
        // A looping slideshow video pauses as a picture does (the clock
        // or the interval stops with it); any other video pauses alone.
        const loopSlide = videoVisible && loopVideoMode(activeState);
        if (videoVisible && !loopSlide) {{
          if (wasPaused) {{
            activeStage.video.play().catch(() => {{}});
            noteSound(activeStage.video);
            hideOsd();
            notifyPauseState(false);
            try {{ audioVis.setPaused(false); }} catch (_) {{}}
          }} else {{
            activeStage.video.pause();
            showOsd("pause", "", "", null, 1000);
            notifyPauseState(true);
            try {{ audioVis.setPaused(true); }} catch (_) {{}}
          }}
        }} else if (syncActive()) {{
          // Clock-synced slideshow: pause freezes the current image by
          // stopping the wall-clock boundary timer; resume snaps to the
          // clock slot and re-arms. Reporting goes through the same
          // plumbing as every other path (notifyPauseState -> event
          // server -> BROWSER_EVENT_STATE.set_paused).
          if (!syncPaused) {{
            syncPaused = true;
            clearSyncTimer();
            if (loopSlide) activeStage.video.pause();
            movingFreeze(activeStage);
            showOsd("pause", "", "", null, 1000);
            notifyPauseState(true);
          }} else {{
            syncPaused = false;
            const before = renderToken;
            paintSyncSlot(syncClockSlot());
            // The clock slot still holds the video on screen: it plays on.
            // (A new slot's item plays as it renders.)
            if (renderToken === before) {{
              const shown = getActiveStage();
              if (shown.moving) {{
                movingThaw(shown);
              }} else if (shown.video.style.display === "block" && loopVideoMode(activeState)) {{
                stagePlay(shown.video);
              }}
            }}
            scheduleSyncFlip();
            hideOsd();
            notifyPauseState(false);
          }}
        }} else {{
          const running = movingShown
            ? !movingFrozen(activeStage)
            : (loopSlide ? !wasPaused : intervalHandle);
          if (running) {{
            stopTimers();
            if (loopSlide) activeStage.video.pause();
            movingFreeze(activeStage);
            showOsd("pause", "", "", null, 1000);
            notifyPauseState(true);
          }} else {{
            // stagePlay clears the interval, so it goes first.
            if (loopSlide) stagePlay(activeStage.video);
            scheduleImageAdvance(activeState ? (activeState.interval || 5.0) : 5.0);
            // After the interval: the turn's end is read from it.
            movingThaw(activeStage);
            hideOsd();
            notifyPauseState(false);
          }}
        }}
      }}
    }}

    async function pollState() {{
      try {{
        const response = await fetch(`${{stateUrl}}?ts=${{Date.now()}}`, {{ cache: "no-store" }});
        const state = await response.json();
        // Remembered on every poll, before anything below can paint and
        // raise a banner; deliberately NOT in the signature.
        const nasWasOk = latestNasOk;
        latestNasOk = typeof state.nas_ok === "boolean" ? state.nas_ok : null;
        if (latestNasOk === false && nasWasOk !== false) {{
          relabelMissingAsNas();
        }}
        // The creatures ride in their own file, read again only when its
        // number changes: a cast of hundreds parsed four times a second
        // would cost the frame a hitch each time. The same object stays in
        // place between reads, so the per-route lengths stay measured.
        if (state.sprite_seq !== spriteSeq) {{
          if (state.sprite_seq === undefined || state.sprite_seq === null) {{
            spriteState = null;
            spriteSeq = state.sprite_seq;
            spriteTricksRead(null);
          }} else {{
            try {{
              const spriteResponse = await fetch(`${{spriteUrl}}?ts=${{Date.now()}}`, {{ cache: "no-store" }});
              spriteState = await spriteResponse.json();
              spriteSeq = state.sprite_seq;
              spriteScriptWarm(spriteState);
              spriteTricksRead(spriteState);
            }} catch (error) {{
              // The next poll reads it again; the last cast plays meanwhile.
            }}
          }}
        }}
        state.sprite = spriteState;
        const signature = JSON.stringify({{
          mode: state.mode,
          playlist_name: state.playlist_name,
          items: state.items,
          repeat: state.repeat,
          loop: state.loop,
          interval: state.interval,
          shuffle: state.shuffle,
          // Included so toggling clock-sync on/off over an otherwise
          // identical row re-applies (a plain items match wouldn't fire).
          sync: state.sync,
          // So a new video_mode over the same list is applied.
          video_mode: state.video_mode || null,
          transition: state.transition,
          transition_duration_ms: state.transition_duration_ms,
          video_fill_mode: state.video_fill_mode,
          idle_item: state.idle_item,
          banner: state.banner,
        }});
        if (signature !== currentSignature) {{
          const prevState = activeState;
          currentSignature = signature;
          currentControlToken = state.control ? state.control.token : -1;
          // A clock-sync re-send of the same playlist at the same interval
          // (a lap's freshly shuffled row, the list minus pictures that
          // left it, or the list with pictures added; see
          // isSameSyncPlaylist): swap the row in place instead of
          // restarting at index 0, so the clock index carries over, a
          // pause holds, and the picture on screen changes only if the
          // new row's current slot differs (then with a normal soft
          // cross-fade).
          if (
            syncConfigValid(state) &&
            syncConfigValid(prevState) &&
            Number(prevState.interval) === Number(state.interval) &&
            sameVideoMode(prevState, state) &&
            (prevState.sync.length === state.sync.length || isSameSyncPlaylist(prevState, state))
          ) {{
            softSwapSyncRow(state);
          }} else if (
            videoSyncConfigValid(state) &&
            videoSyncConfigValid(prevState) &&
            sameSingleVideoSrc(prevState, state)
          ) {{
            // Mural re-dispatch (new epoch, same video): update the live
            // numbers in place so the playhead never resets - the
            // discipline tick reads the new epoch/duration/latency on its
            // next pass. Re-rendering would reload the <video> and defeat
            // the clock-slave.
            softSwapVideoSync(state);
          }} else if (continueOnScreen(prevState, state)) {{
            // The item on screen leads the new list: it carries on
            // where it is (see continueOnScreen).
          }} else {{
            startFromState(state);
          }}
        }} else if (state.control && state.control.token !== currentControlToken) {{
          currentControlToken = state.control.token;
          applyControl(state.control);
        }}
        activeState = state;
        // Sprite overlay: deliberately NOT part of the signature above,
        // so it never triggers a re-render and a re-render never
        // disturbs it. Only the appeared / disappeared edges need
        // handling here - a changed config is picked up by the rAF loop
        // itself, which reads activeState.sprite every frame.
        const spriteWanted = spriteConfigValid(state.sprite, Date.now() / 1000);
        if (spriteWanted && !spriteRunning()) {{
          startSprite();
        }} else if (!spriteWanted && spriteRunning()) {{
          stopSprite();
        }}
        applyLiveAudioState(state);
        applyCompanionState(state);
        // Per-playlist visualizer pick lives on the state file. Apply
        // every poll - applyChoice short-circuits if the value hasn't
        // changed, so this is cheap on idle ticks and active mid-
        // stream toggles flip the visual without stopping audio.
        try {{ audioVis.applyChoice(state.visualizer || "random"); }} catch (_) {{}}
      }} catch (error) {{
        // ignore transient read errors while state file is being replaced
      }}
    }}

    /* ============================================================
       Audio companion playback. Hidden <audio> element that loops
       through state.companion.items when companion.active is true.
       Falls back to muting the visual when companion.mute_visual is
       set (override-embedded-audio path).
       ============================================================ */
    let companionToken = -1;
    let companionQueueIndex = 0;
    let companionItems = [];
    let companionRepeat = true;

    function applyCompanionState(state) {{
      const companionAudio = document.getElementById("companionAudio");
      if (!companionAudio) return;
      const comp = state.companion || null;
      const newToken = comp && typeof comp.token === "number" ? comp.token : -1;
      const wantActive = !!(comp && comp.active && Array.isArray(comp.items) && comp.items.length);

      // Video muting for the override path is handled by
      // startFromState + applyLiveAudioState reading
      // state.video_mute_override (set by BrowserController.
      // set_companion). Companion JS only manages the <audio>
      // element here.

      // Volume: companion follows the surface's volume + user mute,
      // so the volume slider on the operator's UI always controls
      // what they hear regardless of which element is playing.
      const userMuted = !!state.muted;
      const userVolume = Math.max(0, Math.min(1, (state.volume || 0) / 100));
      companionAudio.muted = userMuted;
      companionAudio.volume = userVolume;

      if (newToken !== companionToken) {{
        companionToken = newToken;
        companionItems = wantActive ? comp.items.map((it) => it.src || "").filter(Boolean) : [];
        companionRepeat = !!(comp && comp.repeat !== false);
        companionQueueIndex = 0;
        if (companionItems.length) {{
          companionAudio.src = companionItems[0];
          companionAudio.loop = false;
          companionAudio.load();
          companionAudio.play().catch(() => {{ /* best-effort */ }});
        }} else {{
          try {{ companionAudio.pause(); }} catch (_) {{}}
          companionAudio.removeAttribute("src");
          companionAudio.load();
        }}
      }} else if (wantActive && companionAudio.paused) {{
        companionAudio.play().catch(() => {{}});
      }} else if (!wantActive && !companionAudio.paused) {{
        try {{ companionAudio.pause(); }} catch (_) {{}}
      }}
    }}

    document.getElementById("companionAudio").addEventListener("ended", function () {{
      if (!companionItems.length) return;
      companionQueueIndex = (companionQueueIndex + 1) % companionItems.length;
      if (companionQueueIndex === 0 && !companionRepeat) {{
        return;
      }}
      this.src = companionItems[companionQueueIndex];
      this.play().catch(() => {{}});
    }});

    window.addEventListener("resize", () => {{
      const activeStage = getActiveStage();
      if (activeStage.video.style.display === "block") {{
        // A moving picture fits like a picture.
        const fillMode = activeStage.moving ? "contain" : (activeState ? (activeState.video_fill_mode || "contain") : "contain");
        fitMedia(
          activeStage.video,
          activeStage.video.videoWidth || 1,
          activeStage.video.videoHeight || 1,
          fillMode === "cover" ? "cover" : "contain"
        );
      }} else if (activeStage.image.style.display === "block") {{
        fitMedia(activeStage.image, activeStage.image.naturalWidth || 1, activeStage.image.naturalHeight || 1);
      }}
    }});
    window.addEventListener("mousemove", hideCursor, {{ passive: true }});
    window.addEventListener("pointermove", hideCursor, {{ passive: true }});
    window.addEventListener("focus", hideCursor);
    window.setInterval(hideCursor, 1000);
    hideCursor();
    pollState();
    window.setInterval(pollState, {poll_ms});
  </script>
</body>
</html>
"""
