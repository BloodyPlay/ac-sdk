"""Turns an imported FBX scene into a KN5 model."""

from __future__ import annotations

import os

import numpy as np

from . import kn5, shaders
from .fbx import Scene

KN5_VERSION = 5   # the layout used by ksEditor-era files; no extra header int


def compute_tangents(pos, nrm, uv, idx):
  """Per-vertex tangents from UVs (Lengyel), orthogonalised to normals."""
  tan = np.zeros_like(pos, dtype=np.float64)
  if len(idx) < 3:
    return tan.astype(np.float32)
  tri = idx.reshape(-1, 3)
  p0, p1, p2 = (pos[tri[:, i]].astype(np.float64) for i in range(3))
  t0, t1, t2 = (uv[tri[:, i]].astype(np.float64) for i in range(3))
  e1, e2 = p1 - p0, p2 - p0
  d1, d2 = t1 - t0, t2 - t0
  r = d1[:, 0] * d2[:, 1] - d2[:, 0] * d1[:, 1]
  r = np.where(np.abs(r) < 1e-12, 1.0, 1.0 / np.where(r == 0, 1, r))
  sdir = (e1 * d2[:, 1:2] - e2 * d1[:, 1:2]) * r[:, None]
  for i in range(3):
    np.add.at(tan, tri[:, i], sdir)
  n = nrm.astype(np.float64)
  tan = tan - n * (n * tan).sum(axis=1, keepdims=True)
  lens = np.linalg.norm(tan, axis=1, keepdims=True)
  bad = lens[:, 0] < 1e-9
  # Fallback: any vector perpendicular to the normal
  if bad.any():
    alt = np.cross(n[bad], np.array([0.0, 1.0, 0.0]))
    alt_len = np.linalg.norm(alt, axis=1, keepdims=True)
    alt2 = np.cross(n[bad], np.array([1.0, 0.0, 0.0]))
    alt = np.where(alt_len > 1e-6, alt, alt2)
    tan[bad] = alt
    lens = np.linalg.norm(tan, axis=1, keepdims=True)
  lens[lens == 0] = 1
  return (tan / lens).astype(np.float32)


def split_for_limit(pos, nrm, uv, idx, limit=kn5.MAX_VERTICES):
  """Splits a mesh into parts with at most `limit` vertices each."""
  if len(pos) <= limit:
    return [(pos, nrm, uv, idx)]
  tri = idx.reshape(-1, 3)
  parts = []
  start = 0
  while start < len(tri):
    used = {}
    end = start
    while end < len(tri):
      new = [v for v in tri[end] if v not in used]
      if len(used) + len(new) > limit:
        break
      for v in new:
        used[v] = len(used)
      end += 1
    chunk = tri[start:end]
    remap = np.array(list(used.keys()), dtype=np.int64)
    lookup = {v: i for i, v in enumerate(remap)}
    new_idx = np.vectorize(lookup.get)(chunk).astype(np.uint32).ravel()
    parts.append((pos[remap], nrm[remap], uv[remap], new_idx))
    start = end
  return parts


def make_mesh_node(name, pos, nrm, uv, idx, material_index, transparent=False):
  v = np.zeros(len(pos), kn5.VERTEX_DTYPE)
  v['pos'] = pos
  v['normal'] = nrm
  v['uv'] = uv
  v['tangent'] = compute_tangents(pos, nrm, uv, idx)
  return kn5.Node(
    kind=kn5.MESH, name=name, vertices=v,
    indices=idx.astype(np.uint16), material=material_index,
    transparent=transparent, bounding_sphere=kn5.bounding_sphere(pos),
  )


def _texture_bytes(t):
  if t.data:
    return t.data
  if t.path and os.path.isfile(t.path):
    with open(t.path, 'rb') as fp:
      return fp.read()
  return None


def scene_to_kn5(scene: Scene, root_name=None) -> tuple[kn5.KN5, list]:
  """Returns (model, notes). Notes are human-readable remarks."""
  notes = []
  model = kn5.KN5(version=KN5_VERSION)

  # Textures
  tex_names = {}
  for st in scene.textures:
    data = _texture_bytes(st)
    if data is None:
      notes.append(f'Texture {st.name!r} was not found next to the FBX; '
                   'add it in the Textures tab.')
      continue
    model.textures.append(kn5.Texture(st.name, data))
    tex_names[id(st)] = st.name

  # Materials
  mat_index = {}

  def material_index(sm):
    key = id(sm) if sm is not None else None
    if key in mat_index:
      return mat_index[key]
    if sm is None:
      m = kn5.Material('DEFAULT')
      shaders.apply_preset(m, 'ksPerPixel')
    else:
      m = kn5.Material(sm.name)
      shader = 'ksPerPixelNM' if 'normal' in sm.textures else 'ksPerPixel'
      if sm.opacity < 0.999:
        shader = 'ksPerPixelAlpha'
      shaders.apply_preset(m, shader)
      for role, st in sm.textures.items():
        sampler = shaders.ROLE_TO_SAMPLER.get(role)
        if sampler and sampler in shaders.PRESETS[shader]['samplers']:
          m.set_texture(sampler, st.name)
      if not m.texture('txDiffuse'):
        # AC needs some diffuse texture; a missing one renders white.
        notes.append(f'Material {sm.name!r} has no diffuse texture.')
    model.materials.append(m)
    mat_index[key] = len(model.materials) - 1
    return mat_index[key]

  def build(obj):
    node = kn5.Node(kind=kn5.NODE, name=obj.name,
                    matrix=obj.matrix.astype(np.float32))
    meshes = [m for m in obj.meshes if len(m.indices)]
    for i, sm in enumerate(meshes):
      mi = material_index(sm.material)
      mat = model.materials[mi]
      base = obj.name if len(meshes) == 1 else f'{obj.name}_SUB{i}'
      parts = split_for_limit(sm.positions, sm.normals, sm.uvs, sm.indices)
      if len(parts) > 1:
        notes.append(f'{base}: split into {len(parts)} parts '
                     f'(over {kn5.MAX_VERTICES} vertices).')
      for k, (p, n, u, ix) in enumerate(parts):
        name = base if len(parts) == 1 else f'{base}_{k}'
        mesh = make_mesh_node(name, p, n, u, ix, mi,
                              transparent=mat.blend == kn5.BLEND_ALPHA)
        mesh.visible = obj.visible
        node.children.append(mesh)
    for c in obj.children:
      node.children.append(build(c))
    return node

  root = kn5.Node(kind=kn5.NODE, name=root_name or os.path.splitext(
    os.path.basename(scene.path))[0], matrix=np.identity(4, np.float32))
  for r in scene.roots:
    root.children.append(build(r))
  model.root = root
  if not model.materials:
    model.materials.append(kn5.Material('DEFAULT'))
  return model, notes
