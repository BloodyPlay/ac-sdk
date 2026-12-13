# HANDOFF — state of ac-sdk

Read this first if you are an AI agent (Codex, Claude, …) or a developer
continuing the work. Keep it updated at the end of every work session.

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
  (planned) validate.py, __main__.py (CLI), ui/ (editor window), viewer.py
tests/         (planned) pytest suite
```

## Status

| Part | State |
|---|---|
| `kn5.py` | Done. Reads/writes versions 5 and 6, meshes, skinned meshes, all flags. Round trip is byte-identical on test files. |
| `fbx.py` | Works on 22/23 assimp sample files (one is a corrupted test file, gives a clean error). Hierarchy, Lcl/pre/post rotation, pivots, geometric transforms, rotation order, axis + unit conversion, normals/UV mapping modes, multi-material, embedded textures (binary and base64 chunks). **Transforms are NOT yet verified against a reference** — see CODEX_TASK.md. |
| `convert.py` | Done (first version). One KN5 NODE per FBX model (with its local matrix), mesh children named `NAME` or `NAME_SUB<i>` per material (ksEditor convention), split above 65535 vertices, tangents computed, bounding spheres. Writes KN5 version 5. |
| `shaders.py` | Done. Default values are reasonable starting points, not taken from the game. |
| `project.py` | Done. Round trip tested (extract -> apply reproduces identical KN5). |
| Validation | Not started (CODEX_TASK.md). |
| CLI | Not started (CODEX_TASK.md). |
| Editor UI | Not started — planned by Claude next (see "UI plan"). |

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

## UI plan (next, Claude)

`acsdk/ui/`: main window with scene tree (nodes/meshes), node panel
(flags, LOD, layer, material), material panel (shader preset combo, blend,
alpha test, depth mode, property table with hints, sampler->texture combos),
textures tab (add/replace/export, preview), 3D viewport (reuse
`kn5_viewer.py` from BloodyPlay/acmm-gui), validation log, File menu:
Open FBX / Open KN5 / Re-import / Save settings / Export KN5.

## Known issues / TODO

- Verify FBX transforms (pivots, pre/post rotation, mirroring) — CODEX_TASK.
- ksEditor's own persistence `.ini` is not read (format not documented here).
- Skinned FBX meshes are imported as static meshes (no bones yet).
- Texture conversion PNG/TGA -> DDS (with mipmaps) on export: not done.
- In `box_embedded_texture_fragmented.fbx` the embedded PNG is imported but
  the viewer does not show it; check the material -> texture link.

## Session log

- 2026-12-13 (Claude): kn5.py, fbx.py, convert.py, shaders.py, project.py;
  smoke-tested FBX -> KN5 -> viewer on assimp samples.
