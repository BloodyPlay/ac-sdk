# Task for Codex: verify FBX import, add validation, CLI and tests

Read `HANDOFF.md` first. The editor UI already uses `acsdk.validate` when
it exists (`acsdk/ui/editor.py: run_validation`), falling back to
`basic_issues` otherwise — keep the `validate(model)` signature. Claude is working on the editor UI (`acsdk/ui/`)
at the same time, so **only touch the files listed below** to avoid
conflicts.

You own: `acsdk/fbx.py` (fixes only, keep the public API), new
`acsdk/validate.py`, new `acsdk/__main__.py`, new `tests/`, and
`requirements-dev.txt`. Do not edit `acsdk/ui/`, `kn5.py`'s public API, or
`README.md`. Append a short entry to the "Session log" in `HANDOFF.md`
when done.

## 1. Verify FBX transforms (most important)

`acsdk/fbx.py` implements the FBX transform chain, axis conversion and
unit scale, but nothing checks it against a reference yet. Suspicious
results seen on the assimp samples:

- `cubes_with_mirroring_and_pivot.fbx`: whole scene is ~0.2 m while each
  cube's geometry is ~1.4 m — scaling/pivots may be wrong.
- `spider.fbx`: world size ~150 m although meshes are ~1.5 m each.

Do:
1. Get the samples (see HANDOFF.md, "Test data").
2. Compute reference world-space vertex positions with a trusted loader,
   e.g. `pip install assimp-py` / `pyassimp`, or Blender's FBX importer
   (`bpy` wheel), or `trimesh` if it supports the file. Compare per-mesh
   world bounding boxes against ours (`Node.walk()` world matrix applied
   to the mesh vertices after `convert.scene_to_kn5`). Remember our output
   is metres, +Y up (convert the reference the same way).
3. Fix `fbx.py` until all samples match within 1e-3 relative.
4. Turn the comparison into a pytest that runs on a few small files.
   Do not commit the assimp files; download them in a fixture, or skip
   the test when they are absent.

## 2. `acsdk/validate.py`

`validate(model: kn5.KN5, profile: str = 'generic') -> list[Issue]`,
`Issue(level: 'error'|'warning'|'info', message: str, target: str)`.
Checks:
- error: mesh over 65535 vertices; mesh index out of range; material index
  out of range; sampler references a texture not in `model.textures`.
- warning: texture is not DDS; texture larger than 4096; duplicate node
  names (count NODEs and meshes separately: a NODE and its mesh child
  sharing one name is the normal ksEditor layout); non-ASCII node/material/texture names; mesh without triangles;
  material without `txDiffuse`; shader not in `shaders.PRESETS`.
- profile `car`: warn when `WHEEL_LF`, `WHEEL_RF`, `WHEEL_LR`, `WHEEL_RR`
  nodes are missing.
- profile `track`: warn when there is no `AC_START_0`, `AC_PIT_0`,
  `AC_TIME_0_L`/`AC_TIME_0_R`; info listing physical surface meshes
  (names starting with a digit, e.g. `1ROAD`).

## 3. CLI: `python -m acsdk`

```
python -m acsdk convert model.fbx out.kn5 [--settings model.fbx.acsdk.json]
                                          [--up Y|Z] [--scale 0.01]
python -m acsdk info file.kn5|file.fbx     # tree, materials, textures, counts
python -m acsdk validate file.kn5 [--profile car|track]
```
`convert` applies saved settings via `project.apply` when the JSON exists
next to the FBX. Exit code 1 when validation finds errors.

## 4. Tests (`tests/`)

- KN5 round trip (write -> read -> write is byte-identical) on a model
  built in the test.
- `convert.split_for_limit` keeps every triangle and respects the limit.
- `compute_tangents` returns unit vectors orthogonal to normals.
- `project.extract`/`apply` round trip.
- validate: one test per rule.

Done = `pytest` passes, CLI works on the assimp samples, HANDOFF.md
updated.
