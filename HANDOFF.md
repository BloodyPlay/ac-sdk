# HANDOFF — state of ac-sdk

Read this first if you are an AI agent (Codex, Claude, …) or a developer
continuing the work. Keep it updated at the end of every work session.
Agents: rules and how to run the tests are in `AGENTS.md`.

## Goal

A modern, open-source replacement for the Assetto Corsa SDK editor
(ksEditor): import FBX, set up materials and nodes, export `.kn5` that the
game loads, and open/edit existing `.kn5` files. Python 3.11+, PySide6 UI,
numpy, Pillow, PyOpenGL. The game engine itself is closed; only the file
formats are reimplemented.

## Layout

```
acsdk/
  kn5.py       KN5 data model + reader + writer (byte-exact round trip)
  fbx.py       FBX reader (binary 6.1–7.x, ASCII 7.x) -> Scene in AC space
  convert.py   Scene -> KN5 (materials, textures, nodes, tangents, 65535 split)
  shaders.py   AC shader presets (samplers, properties, defaults, hints)
  project.py   Per-model settings saved as <file>.fbx.acsdk.json
  viewer.py    OpenGL viewport. Default "game-like" shading fitted to
               in-game shots (texture values as is, strong ambient, sky
               sheen on non-reflective materials, AC glass: colour added,
               alpha hides what is behind; back-face culling); the older
               physically based look is a View toggle. Also the posed
               driver, ghost tyres, picking. Material values read live.
  ui/editor.py Main window: docks Scene / Materials / Textures / Properties /
               Issues, File actions, import dialog, dark theme
  ui/panels.py NodePanel, MaterialPanel, TexturePanel
  carcheck.py  Car node structure (WHEEL_/SUSP_/STEER_/COCKPIT_), checks, fixes
  carfolder.py Car mod folder: temp folder on import, save to content/cars,
               donor physics, lods.ini, AC detection through Steam
  acdata.py    AC .ini / .lut / .rto editing that keeps comments and layout
  carphysics.py  Where the game puts the wheels (suspensions.ini, car.ini
               GRAPHICS_OFFSET, tyres.ini), like CM's "Align using data";
               the editor polls data/ (mtime+size, 400 ms) and rebuilds on every save;
               QFileSystemWatcher was dropped: on Windows it stops after
               editors replace files a few times
  carbase.py   Car base builder: donor data/ or data.acd → fitted data/ for
               the model (WB/track/tyres/GRAPHICS_OFFSET/rear BASEY, lods,
               drops donor-mesh entries), box collider.kn5, shadows,
               ui_car.json fix; check_folder() = what the game needs
  cleanbase.py Built-in clean base (RWD road car, only required files);
               build_base(donor_dir=None) uses it
  acdfile.py   data.acd reader/writer (vendored from acmm, GPL-2.0, P. Kosarev)
  ui/car_window.py   Car structure window (top view, slots, fixes)
  ui/data_window.py  Car data window (INI form with comment hints, LUT graph)
  ui/save_car.py     Save car mod dialog
  kseditor.py  Reads ksEditor's <model>.fbx.ini (materials, node flags) and
               loads its textures from texture/ next to the FBX
  datarepair.py  Repairs unpacked car data/ at export from fitted defaults
               (missing keys/files, LUT/RTO references, colliders)
  universal.py Universal car base fitted to the model
  wheelsetup.py  Wheel offset / track / BASEY / body offset values
               (car.ini, suspensions.ini) edited in memory, saved with .bak
  driver.py    driver_base_pos.knh + .ksanim read/write (byte-exact), pose
               and skinning of content/driver models, moving the driver,
               hand fitting to STEER_HR (two-bone IK over every frame)
  orient.py    Fix inside-out surfaces: bake mirrored node matrices into
               geometry, GPU visibility test from 42 directions, flip pieces
  pbr.py       Roughness/metallic/… controls mapped onto AC shader values,
               plain-language meanings of shader properties
  ui/wheel_window.py   Car > Wheel placement (live preview)
  ui/driver_window.py  Car > Driver position (move, hands on the wheel)
  ui/export_report.py  Export report dialog
  validate.py  Model checks (Codex)
  __main__.py  CLI: convert / info / validate (Codex)
tests/       pytest suite (116 pass, 4 need ASSIMP_FBX_DIR); GUI/GL tests
             need a display: xvfb-run (see AGENTS.md)
ac_sdk_editor.py   launcher (also: python -m acsdk.ui [file])
```

## Status

| Part | State |
|---|---|
| `kn5.py` | Done. Reads/writes versions 5 and 6, meshes, skinned meshes, all flags. Round trip is byte-identical on test files. |
| `fbx.py` | Works on 22/23 assimp sample files (one is a corrupted test file, gives a clean error). Hierarchy, Lcl/pre/post rotation, pivots, geometric transforms, rotation order, axis + unit conversion, normals/UV mapping modes, multi-material, embedded textures (binary and base64 chunks). Verified: world bounds match ufbx on all 23 readable assimp samples (tests/test_fbx.py). |
| `convert.py` | Done (first version). One KN5 NODE per FBX model (with its local matrix), mesh children named `NAME` or `NAME_SUB<i>` per material (ksEditor convention), split above 65535 vertices, tangents computed, bounding spheres. Writes KN5 version 5. |
| Material import | FBX DiffuseColor/Opacity/Specular/ShininessExponent/ReflectionFactor/Emissive are mapped to AC shaders and values (`convert.material_from_scene`), plus name hints (glass, paint, chrome, metal). Untextured materials get a 4x4 DDS colour texture (`<name>_color.dds`), because AC renders them white otherwise. |
| `shaders.py` | Done. Default values are reasonable starting points, not taken from the game. |
| `project.py` | Done. Round trip tested (extract -> apply reproduces identical KN5). |
| Validation | Done (`acsdk/validate.py`, profiles generic/car/track), used by the editor's Issues panel. |
| CLI | Done: `python -m acsdk convert|info|validate`. |
| Editor UI | First version done and tested headless (open KN5, import FBX with axis/unit options, edit node flags/LOD/material, edit material shader/blend/alpha/depth/properties/texture slots, add/replace/export/remove textures, issues panel, save settings, re-import keeping settings, export KN5, save KN5 in place with .bak). |

## Conventions (important)

- **AC space**: metres, +Y up, right-handed. KN5 matrices are **row-vector**
  (translation in the last row, `world = local @ parent`). In `fbx.py`
  matrices are column-vector until `SceneObject.matrix`, which is stored
  transposed (row-vector) for KN5.
- Mesh nodes in KN5 have **no transform**; their vertices are in the
  parent NODE's space.
- KN5 UV v grows downwards: `v_kn5 = 1 - v_fbx`.
- Max 65535 vertices per mesh (uint16 indices).
- Texture names in KN5 are file basenames; skins override textures by
  file name.
- Indent: 2 spaces. Keep modules importable without Qt (UI only in `ui/`).

## KN5 format summary

See the docstring at the top of `acsdk/kn5.py` (full byte layout).
References used: RaduMC/kn5-converter (C# reader) and
moppius/blender-assetto-corsa-tools (Python writer).

## Test data

- FBX: `git clone --depth 1 --filter=blob:none --sparse https://github.com/assimp/assimp && cd assimp && git sparse-checkout set test/models/FBX`
- KN5: no real game files in the repo (copyright). Use your own AC install,
  or generate small ones with `kn5.write`.

## UI: next steps

- Undo/redo (QUndoStack around panel edits).
- Click-to-select in the viewport (colour-id picking pass).
- Car skin preview (load textures from a skins/ folder like kn5_viewer).
- Texture conversion to DDS with mipmaps on add/export.
- Recent files menu; batch export.

## Known issues / TODO

- ksEditor's own persistence `.ini` is not read (format not documented here).
- Skinned FBX meshes are imported as static meshes (no bones yet).
- Texture conversion PNG/TGA -> DDS (with mipmaps) on export: not done.
- In `box_embedded_texture_fragmented.fbx` the embedded PNG is imported but
  the viewer does not show it; check the material -> texture link.

## Session log

- 2026-12-13 (Claude): kn5.py, fbx.py, convert.py, shaders.py, project.py;
  smoke-tested FBX -> KN5 -> viewer on assimp samples.
- 2026-12-13 (Claude): editor UI (viewer.py, ui/). Codex was given
  CODEX_TASK.md (validation, CLI, tests, FBX transform verification) on
  branch `codex/validation-cli-tests`.
- 2026-12-13 (Codex): Added validation, CLI and tests. World bounds matched
  ufbx on all 23 readable Assimp samples (no importer changes needed).
  Set ASSIMP_FBX_DIR to assimp/test/models/FBX for the four reference tests.
- 2026-12-13 (Claude): merged Codex's patch into main; changed the duplicate
  name rule so a NODE and its mesh may share a name. CODEX_TASK.md is done.
- 2026-12-13 (Claude): AC-style viewport renderer, FBX material mapping,
  colour textures, missing-texture checker, View toggles (lighting, shadows,
  ground, sky).
- 2026-12-13 (Claude): Car menu: car structure window, car mod folder
  (temporary on import, Save asks where, default content/cars), donor
  physics, car data editor (INI/LUT). Import report with placeholders
  (ACSDK_PLACEHOLDER material, checker textures) for missing materials and
  textures. Not done yet: reading ksEditor's <model>.fbx.ini persistence
  (users have these next to their FBX), data.acd unpacking (see
  github.com/philippkosarev/acd), skin editing.
- 2026-12-13 (Claude): live physics preview: wheels placed from car data,
  ghost tyres from tyres.ini, QFileSystemWatcher on data/ (any editor's save
  updates the SDK), model-vs-data comparison in Car structure. Not modelled:
  suspension sag/ROD_LENGTH, camber/toe, GRAPHICS_PITCH_ROTATION.
- 2026-12-13 (Claude): FBX import applies ksEditor's .fbx.ini when present
  (tested on a real 1.2M-triangle car: 81 materials, KN5 133 MB vs 135 MB
  from ksEditor). Skin selector (textures from skins/<name> by file name).
  Ambient light lowered to match AC (ksAmbient-only materials look dark).
  Physics wheel placement checked on the same car: within 5-10 mm on Z;
  Y differs 1-4 cm (no suspension sag / ROD_LENGTH / pitch yet).
  Not done: CSP ext_config.ini material overrides.
- 2026-12-13 (Claude): static spring sag in carphysics (front wheels of the
  real test car now within 2 mm in Y); wheel rotation check only looks at the
  tilt of the node's X axis (90° about X from Blender exports is fine).
- 2026-12-13 (Claude): FIX BASEY sign (wheel centre = CG + BASEY; negative
  = below the CG). Added GRAPHICS_PITCH_ROTATION (model tilt about the CG,
  angle = -pitch) and made spring sag default. On the real test car with the
  offset tuned in Content Manager ("Align using data") the wheel heights now
  match within 2 mm (was 20 cm off: the car looked sunk in the SDK).
- 2026-12-14 (Claude): user's game crashed (Car::Car) on a car saved by the
  SDK without physics (data/ had only CM's car.ini/tyres.ini) + CSP json
  error from ui_car.json "year": null. Added carbase.py (Car › Build car
  base, Ctrl+B; also the donor option in Save car mod as, now accepts
  data.acd), health check on open/save, default year is now a number.
  Verified on the real test car with a VDC BMW E92 data.acd as donor:
  physics wheels match the model's to 0.1 mm. Materials (CSP) postponed.
- 2026-12-14 (Claude): second crash report after Build car base (donor: an
  Audi RS4 data.acd). Physics loaded fine; crash in CarAvatar::initPhysics
  right after the collider. Fixed: damage.ini VISUAL_OBJECT_n entries naming
  donor nodes are dropped/renumbered (most likely cause); colliders.ini used
  CENTER (AC reads CENTRE) and model-space coords — now CENTRE relative to
  the CG, box bottom 10 cm above the tyre contact; ambient_shadows.ini sized
  to the body. Health check also lists data entries naming missing nodes,
  missing .ksanim files and CENTER-only colliders (missing_references()).
- 2026-12-14 (Claude): third crash (same place, after the collider). Real
  cause found in the model: WHEEL_LF was empty, its tyre/rim meshes sat in
  SUSP_LF ("GRAPHICS RADIUS: 0" in log). Added: empty WHEEL_ = error,
  carcheck.move_wheel_meshes / prepare_wheels ("Fix wheels (auto)" in Car
  structure: move meshes, centre WHEEL_ on tyre, SUSP_ on wheel); build_base
  refuses while the model has errors. Added cleanbase.py (clean base, the
  default in Build car base and Save car mod). Collider.kn5 now Kunos-like
  (two NODEs, shader GL, per-face verts); colliders.ini = 10 cm floor plate
  like Kunos. Reference: ks_mazda_miata data.acd/collider read (not stored).
- 2026-12-14 (earlier, before 12:35): viewport picking and bulk material
  assignment, live shader sliders, colour picker for generated diffuse
  textures, universal base, wheel repair before save, data repair and
  legacy collider refit on export, export to LOD_0 with timestamped KN5
  backups (4008fbe). The user confirmed the car loads and drives.
- 2026-12-14 (Claude, 12:35-17:50; 17 commits up to aea9a1c). Verified on
  the user's real files (KN5, data/, driver files staged read-only) and by
  rendering the real model headless under xvfb:
  - Colour edits showed the old colour: the texture decode cache keyed on
    id(bytes), reused for same-size buffers. Now keyed on the bytes.
  - Wheels in game sat 17 cm inside the arches: WHEEL_/SUSP_ pivots were
    169 mm outside the tyre centres and export only repaired cars with an
    empty WHEEL_. Export now moves pivots (carcheck.pivot_plan); the Align
    preview shows the exported result (tyres on physics within 1 mm).
  - Car > Wheel placement (wheelsetup.py): wheel offset, track, BASEY,
    body offset/pitch with live preview.
  - Driver: shown in the viewport (skinned, posed from knh + steer.ksanim),
    Car > Driver position moves it (DRIVER:DRIVER in knh and every
    animation) and fits the hands to STEER_HR (IK, Place on rim, Hold the
    rim). The test car's steer animation was made for another wheel.
  - Paint matte in game: ksPerPixelMultiMap without txMaps reads 0. Export
    binds neutral txNormal everywhere and white txMaps for paint; the
    viewport draws unbound maps like the game.
  - Car > Fix inside-out surfaces (orient.py) and back-face culling in the
    viewport; 82 mirrored nodes on the test car (right wheels).
  - Only the newest 3 timestamped KN5 backups are kept (File menu sets N).
  - Colour dialog: dark colours no longer stuck black; Opacity sliders.
  - Material panel: Simple controls (pbr.py) and a Meaning column; search
    popup in material pickers.
  - Viewport shading fitted to in-game screenshots (gamma-space lighting,
    strong ambient, sky sheen, AC glass); Issues warns about light glass.
  Not yet confirmed in game: hand fitting, inside-out fix, glass. Open
  items are listed in AGENTS.md.
