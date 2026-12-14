# AGENTS.md — instructions for Codex (and any other coding agent)

Read this file, then `HANDOFF.md` (module map, conventions, session log).
`CODEX_TASK.md` is a finished task from 2026-12-13, kept for history only.

## What this is

ac-sdk: an open-source replacement for the Assetto Corsa SDK editor
(ksEditor). Import FBX, set up materials and car structure, write `.kn5`
the game loads, edit car `data/` (physics), preview the car as the game
shows it. Python 3.11+, numpy, Pillow, PySide6, PyOpenGL. Run the editor
with `python ac_sdk_editor.py`.

The user (writes in Russian; answer in Russian) tests on Windows with a
real game install and sends screenshots from the game and the editor. The
car being built: `content/cars/mercedes_amg_sl_roadster` (an FBX from
Blender). Their working copy: `C:\Users\goldi\Documents\ac-sdk`; they
update with `git pull` and restart the editor.

## Rules

- Commit straight to `main` and push when a change is done and its tests
  pass: the user updates with `git pull`. One topic per commit; the commit
  message says what was wrong and what the fix does.
- Fix things in the SDK for every car, never by hand-editing one car.
  Never commit game files, car models, textures or `data.acd` contents.
- Do not write into the user's game folder from your tools. The SDK writes
  there when the user saves; it keeps backups (`.bak`, timestamped KN5
  backups, `data_backup_sdk_*`).
- 2-space indent. Core modules stay importable without Qt; UI only in
  `acsdk/ui/`.
- KN5 matrices are row-vector (`world = local @ parent`, translation in
  row 3). Car space: metres, +Y up, front is usually +Z
  (`carphysics.front_sign_of` decides).
- A preview must show what the game will show. When the viewport and the
  game disagree, find out why (measure pixels in the user's screenshots,
  render the real model headless, read the real files), then change both
  the export and the preview the same way. Say what was verified and what
  was inferred.
- Before claiming a fix works: add a test that fails without it, run the
  whole suite, and when possible run it on the user's real files.

## Tests

```
pip install -r requirements.txt -r requirements-dev.txt
python -m pytest -q                       # core tests; GUI tests skip
```

GUI and OpenGL tests need a display. On Linux:

```
apt-get install -y xvfb libxcb-cursor0    # once
xvfb-run -a -s "-screen 0 1280x1024x24" python -m pytest -q
```

Expected now: 116 passed, 4 skipped (the skips need `ASSIMP_FBX_DIR`).
Under xvfb the real viewport renders (Mesa llvmpipe), so shaders compile
and you can grab frames: build an `Editor` with `Qt.WA_DontShowOnScreen`,
load a KN5, set `view.yaw/pitch/distance/target`, `view.grabFramebuffer()`.

## Where things are (details in HANDOFF.md)

| Area | Files |
|---|---|
| KN5 / FBX / materials | `kn5.py`, `fbx.py`, `convert.py`, `shaders.py`, `pbr.py` |
| Export pipeline | `ui/editor.py` (`save`, `export_kn5`, `_prepare_car_output`), `carbase.prepare_export`, `carfolder.staged_export` / `prune_backups`, `datarepair.py`, `ui/export_report.py` |
| Car structure, wheels | `carcheck.py` (`analyze`, `pivot_plan`, `prepare_wheels`), `carphysics.py` (`layout_from_docs`, `mesh_offsets`) |
| Wheel placement window | `wheelsetup.py`, `ui/wheel_window.py` |
| Driver (knh, ksanim, pose, IK) | `driver.py`, `ui/driver_window.py` |
| Inside-out surfaces | `orient.py` (mirror removal + GPU visibility test) |
| Viewport | `viewer.py` (game-like shading, glass, culling, driver batches) |
| Checks shown in Issues | `validate.py`, `carcheck.py` |

## How the game behaves (learned the hard way; keep in sync with code)

- WHEEL_/SUSP_ pivots go to the physics positions; tyres land wherever
  they sit relative to the pivot. Export moves pivots to the tyre centre
  (`carcheck.pivot_plan`: off-axis > 5 mm, sideways > 20 mm).
- Unbound samplers read 0: MultiMap without `txMaps` = no shine, without
  `txNormal` = bent lighting. Export binds a flat normal everywhere and a
  white `txMaps` only for car paint (`isAdditive` = 1).
- Shading: texture values used as they are (no sRGB decode), ambient about
  as strong as the sun, black materials lifted to grey by sky reflection.
  Fitted to in-game screenshots; `View > Game-like shading` toggles it.
- Glass: alpha only hides what is behind; colour, highlight and reflection
  are added in full, so glass must be dark. A light glass colour = milky.
- Back faces are culled; mirrored node matrices are ambiguous, so
  `Fix inside-out surfaces` bakes mirrors into the geometry first.
- The steer animation (`steer.ksanim`) keys `DRIVER:DRIVER`, so the
  driver's position comes from the animation, not from the knh. Frames map
  linearly to −LOCK…+LOCK (`driver3d.ini [STEER_ANIMATION] LOCK`).

## Open items (ask the user before big changes)

- In-game check still pending for: hand fitting (Driver position), inside-
  out fix, neutral samplers, game-like glass. Ask for screenshots.
- `driver3d.ini` of the test car names `driver_501`, which is not in
  `content/driver`; the SDK previews `driver.kn5`. Unknown what the game
  falls back to.
- The test car has no front windscreen mesh (only side/rear glass).
- Finger curl is not fitted to the wheel (only arm IK).
- Shading constants (`viewer.py`: ambient 1.1, sun 1.6, sheen 0.24) were
  fitted on one track and weather; CSP/Sol will differ.
- Undo/redo is still missing (see HANDOFF "UI: next steps").

## When you finish

Append a short entry to the "Session log" in `HANDOFF.md` (date, what
changed, what was verified and how) and update this file if a rule or a
game behaviour changed.
