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

- Extend model undo/redo to separate on-disk editing windows if required.
- Click-to-select in the viewport (colour-id picking pass).
- Car skin preview (load textures from a skins/ folder like kn5_viewer).
- Texture conversion to DDS with mipmaps on add/export.
- Recent files menu; batch export.

## Known issues / TODO

- ksEditor's own persistence `.ini` is not read (format not documented here).
- Skinned FBX meshes are imported as static meshes (no bones yet).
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

- 2026-12-14 (Codex, reviewed by Claude): Edit > Undo / Redo (Ctrl+Z /
  Ctrl+Y), 60 steps for model edits including material changes, textures,
  nodes, car structure, inside-out fixes and automatic export repairs.
  ui/history.py tracks replaced fields. Geometry edits must replace arrays
  rather than writing in place. Opening or reimporting resets history.
  Undo changes the in-memory model only. It never rewrites saved files.
  Windows pytest: 124 passed, 4 skipped (ASSIMP_FBX_DIR unavailable).
  Tested keyboard events and KN5 round trips on synthetic models.

- 2026-12-14 (Codex, reviewed by Claude): File > Export KN5 can convert
  PNG/TGA/BMP/JPEG to DXT1/5 with mipmaps, remapping samplers on a copy.
  Car > Lights, CSP and animations opens a separate preview. Supports
  lights.ini, turn/reverse emissives and direct numeric CSP overrides,
  local hinge animation and KSANIM tracks. No CSP runtime, external
  includes or automatic animation triggers. Each Save button writes
  its own file after confirmation and backs up the old one.
  Windows pytest: 131 passed, 4 skipped without ASSIMP_FBX_DIR.
  Checked OpenGL frame changes on synthetic door geometry. In-game
  checks on real assets are still pending.
- 2026-12-14 (Codex): Corrected door names to car_door_L/R.ksanim.
  Animation can apply a legacy door_l/r.ksanim without resampling or deleting it.
  Save and Save As show elapsed time and active stage while background jobs
  handle model checks, backups and writes. Windows pytest 133 passed, 4 skipped
  (ASSIMP_FBX_DIR missing). Tested a 274 MB copy of the SL, including
  byte-identical door migration. Custom Showroom playback still unverified.
- 2026-12-14 (Codex): View > Drift track and reflections reads the local
  drift.kn5 in a background job, positions the scene at AC_PIT_0, renders
  a six-face GL reflection map and receives the car shadow. Physics tyre
  overlays now start hidden. Tuned game shading against four daytime SL
  screenshots. A hood sample was RGB 204/75/83 vs 201/74/85 in game.
  This is a static approximation without Pure/CSP runtime post-processing.
  Added the supplied application icon and Windows taskbar identity.
  Verified four OpenGL views of the installed SL, 136 passed, 4 skipped
  (no ASSIMP_FBX_DIR). No game files written.

- 2026-12-14. F6 toggles the main viewport Showroom panel. Lights reads
  unpacked lights.ini and local CSP emissives. Low beam uses LIGHT_n,
  Rear lights uses BRAKE_n OFF_COLOR on shared stops, and High beam
  uses EMISSIVE_HIGHBEAM_n. Without a high assignment the viewport
  boosts front lamps only. Road beams are approximate. Motion scrubs
  and plays car KSANIMs, with steering/driver preview. View adds orbit,
  presets, exposure and FOV. Preview uses per-range uniforms and VBO
  updates without editing KN5. Verified on the SL with Drift and on a
  shared-material fixture. 139 tests passed, 4 skipped (ASSIMP_FBX_DIR).
  No game files written. CSP includes and expressions remain unsupported.

- 2026-12-14. CarData reads active data.acd in memory before loose data,
  reusing the existing ACD reader and KN5 name fallback. Packed preview
  covers driver, wheel layout, lights, LOD selection, reference checks,
  Ctrl+D and Wheel placement. Packed data is read-only. Save As keeps
  destination archives or keys a new copy to its destination folder.
  Claude Code reviewed archive handling. Glass now resolves solid texels
  before translucent layers. Verified on the SL and a two-layer GL test.
  Retested 15 other cars, 14 rendered with wheel layout and steering
  (12 packed). S15 KN5 failed texture reading. 145 passed, 4 skipped
  (ASSIMP_FBX_DIR unavailable). No writes to game files.

- 2026-12-14. KN5 reader retries short empty texture slots only after
  ambiguous zero flags and a failed normal parse. Writer preserves slots.
  S15 rendered in the main editor, 99 textures, 61 materials, 219 meshes,
  5 of 8 car clips matched. Byte-identical round trip in memory on S15
  and ten stock cars. 148 passed, 4 skipped (ASSIMP_FBX_DIR unavailable).

- 2026-12-14. Car > Auto-fix on import defaults to On and remembers Off.
  Opening KN5 and importing or re-importing FBX checks surface orientation
  before display. Accepting the warning records one undoable command.
  Keep original or a failed GL check leaves geometry intact. The manual
  action remains available. Tested the check on the SL in memory and
  ran the suite (149 passed, 4 skipped without ASSIMP_FBX_DIR).

## Material inspection (F7)
- Car menu and selection/material panels open ui/inspector.py. inspection.py
  contains 11 recipes and Glass, Transparency and Lights heuristics. Presets
  preserve custom bitmaps by default. Per-mesh edits split shared materials.
- White rear light suggestions require four wheel pivots and a unique native
  mesh match. Check plate and reverse assignments manually. Direct CSP rules
  are considered, external includes are not expanded. Packed data is read-only.
  Lamp edits preview in F6, use undo history and save with backup on Ctrl+S.
- 156 passed, 4 skipped without ASSIMP_FBX_DIR. Scanned 16 cars including the
  SL and S15, cycled presets and round-tripped KN5 in memory. No game writes.

## Diffuse sample button
Material properties can now create a fresh solid *_sdk_color.dds from the
colour picker even when txDiffuse uses a bitmap. Other slots and the old
texture are preserved. Tested cancel, undo/redo and KN5 save/reload.

## Diffuse alpha inheritance
Change diffuse color to sample reads the active skin or embedded txDiffuse.
Uniform alpha initializes the picker, missing alpha defaults to 255. Variable
alpha stays at source resolution and picker opacity scales the mask. Generated
masked DDS files are bitmaps. Use the sample button again to recolour them.

## Edit color
Edit color next to the sample button reopens flat and masked SDK diffuse
colours after KN5 reload. Only uniform RGB is editable. Alpha is preserved
at default opacity. Shared textures split on edit. Skin overrides stay locked.

## Preview environments and PSD import
Toolbar Environment switches Showroom, installed Drift and Sky. Neutral
studio illumination, floor and panels are procedural. The game preview
uses shader-aware sampler and reflection selection, revised sky bounce,
highlight compression and tinted glass. This is an approximation. No
car material edits are required. Compared rear views with one camera.
Add/Replace textures and FBX import read compatible 8-bit PSD composites
with Pillow. Added PSDs become PNG, DDS replacement keeps its slot and
uses lossless RGBA DDS. Source files are untouched. No layer editing.
Tests 169 passed, 4 skipped without ASSIMP_FBX_DIR.

## KN5 transparency review
The Mercedes model exported three times byte-for-byte unchanged without DDS
conversion. DDS conversion changed ChromeBMP.jpg to DDS on the first pass
and subsequent outputs matched. The embedded red lens remained unchanged.
Game-like preview now uses the mesh transparent flag and keeps file order
for the transparent pass. Other shading retains the solid texel prepass.
Manual blend changes sync mesh flags. Save/export preserve existing flags.
F7 Transparency and export warnings flag possible solid inserts submitted
after overlapping translucent SDK colours. Fix selected isolates the mesh,
keeps texture and shader and switches it to the opaque pass. Check skins
manually. This is a bounds heuristic, not a full CM renderer simulation.
Three round trips for an in-memory copy retained the correction, lens
material, geometry and textures. 172 tests passed, 4 skipped without FBX
fixtures. The white highlight in CM was not independently reproduced.

## Reflective glass and F7
The insert fix moves solid internals to the opaque pass. It leaves the
cover alone. The stock ksPerPixelSimpleRefl and ksPerPixelReflection
shaders blend alpha towards 1 by the Fresnel factor unless isAdditive is
nonzero. Game shading now uses that coverage with straight-alpha blending.
Absent isAdditive defaults to zero. Daylight colour, exposure and CSP
overrides remain approximations. No automatic changes on load or export.

F7 shows the head-on estimate for highly reflective, uniform-alpha glass
using the embedded texture. Check skins separately. The Fresnel fix lowers
only fresnelC to 0.06 for the selected mesh and splits shared materials.
The separate clear-glass action replaces the diffuse colour.

Verified a byte-identical replay of both insert edits, then tested the
optional glass fixes in the editor with undo, redo and two in-memory KN5
round trips. Car files unchanged. Rendered the sample car and 15 other
cars. All 181 tests passed including the four Assimp FBX fixtures and an
OpenGL transmission test. Compared to the user's Drift screenshot only.

## Custom Showroom viewport, 2026-12-15

The optional Windows x86 host in acsdk/cm runs DarkKn5ObjectRenderer from a
local Content Manager. See README for setup. custom_showroom.py builds the
host and writes a private snapshot including the current skin. ui/cm_view.py
uses shared pixels and one outstanding request. Camera, picking, property
and texture overrides, lights and poses update without saving. Structural
changes reload the private copy. CM refines static frames with 40 samples.
Preview only. No changes to the KN5 writer, car data or F7 material rules.

Tested with CM 0.8.2895.40668, AcTools.Render 1.0.0.9471. The light lens
appearance from CM is reproducible with its own renderer. Track lighting,
CSP and CM profiles can differ. The other three environments and secondary
editing windows retain the SDK renderer. Set ACSDK_TEST_CM to a local car
KN5 to exercise the Direct3D smoke test. 187 pytest tests passed with that
test and the four FBX fixtures. Checked orbit on 15 other cars, plus picking,
lights, material edits and door animation on the Mercedes.

## AC Native screen-space shadows, 2026-12-18

One-pixel depth normals made smooth seats look faceted. Estimate slopes
at multiple scales in reciprocal depth, reject discontinuities and fade
grazing contact rays. Only the editor's screen-space passes changed.

Reproduced on the Mercedes seat. Compared front and oblique close-ups,
wheel and exterior in DX11 with SSAO and contact shadows separately and
together. The new bend test failed on the original shader. Windows suite
with FBX and CM fixtures passed (431 passed, 5 platform skips).

## Saving, KN5 memory and AC Native quality, 2026-12-18

Save car mod as switches subsequent KN5 saves to the new destination.
Merges preserve existing assets and backups. LOD repairs roll back on
failed KN5 publication. FBX settings are written once and replaced
atomically. The streaming KN5 reader halved peak Python allocations on
the Mercedes from 500 to 251 MiB with an exact binary round trip.

AC Native now caches compiled studio shaders, double-buffers Qt frames
and uses per-mesh BVHs for picking. F6 → Quality controls MSAA, optional
half-resolution and temporal SSAO, frustum and occlusion culling and
shadow instancing. Claude Code implemented the new GPU passes, culling,
instancing and regression scenes. Integration added MSAA plane fitting,
bounded idle refinement, buffer release and conservative query reuse.
Occlusion culling reuses visibility only for an unchanged view and depth
state. It is off by default. Camera movement starts a new visibility test.

Windows pytest with the Mercedes and FBX fixtures passed 452 tests, with
five platform skips. Verified 260 identical picks, 140 culling comparisons
within one channel level, both sides of the MSAA threshold and eight
idle refinement frames. Median 4K interior frame including readback and
Qt image preparation fell from 26.1 to 17.5 ms, or 14.2 ms with half SSAO.
These measurements exclude window painting. No in-game testing.
