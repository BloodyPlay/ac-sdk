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


_GLASS = ('glass', 'window', 'windscreen', 'windshield', 'lens', 'visor')
_CHROME = ('chrome', 'mirror', 'polished')
_METAL = ('metal', 'steel', 'alu', 'rim', 'exhaust')
_PAINT = ('paint', 'body', 'carpaint', 'car_paint', 'livery')


def _has(name, words):
  n = name.lower()
  return any(w in n for w in words)


def _safe_name(name):
  out = ''.join(c if c.isalnum() or c in '-_' else '_' for c in name)
  return out.strip('_') or 'material'


def _color_texture(model, mat_name, color, alpha):
  """Adds a tiny DDS texture filled with a colour and returns its name.

  AC renders a material without a diffuse texture as white, so solid
  colours from the FBX are baked into 4x4 textures."""
  import io
  from PIL import Image
  rgba = tuple(int(round(max(0.0, min(1.0, c)) * 255)) for c in color) + \
    (int(round(max(0.0, min(1.0, alpha)) * 255)),)
  name = f'{_safe_name(mat_name)}_color.dds'
  existing = model.texture(name)
  buf = io.BytesIO()
  Image.new('RGBA', (4, 4), rgba).save(
    buf, 'DDS', pixel_format='DXT5' if rgba[3] < 255 else 'DXT1')
  if existing:
    existing.data = buf.getvalue()
  else:
    model.textures.append(kn5.Texture(name, buf.getvalue()))
  return name


def diffuse_colour(model, material):
  """Return RGBA for an empty slot or a solid SDK diffuse, never a bitmap."""
  import io
  from PIL import Image
  name = material.texture('txDiffuse')
  if not name:
    return (255, 255, 255, 255)
  tex = model.texture(name)
  if tex is None:
    return None
  if len(tex.data) == 128 + 64 * 64 // 2 and tex.data == checker_dds():
    return (255, 255, 255, 255)
  # Older FBX imports used one DXT1/5 block. The colour picker writes
  # lossless RGBA under its own suffix. Never infer this from a name alone.
  legacy = name.lower().endswith('_color.dds') and len(tex.data) in (136, 144)
  edited = name.lower().endswith('_sdk_color.dds') and len(tex.data) == 192
  if not (legacy or edited):
    return None
  try:
    with Image.open(io.BytesIO(tex.data)) as image:
      if image.format != 'DDS' or image.size != (4, 4):
        return None
      colours = image.convert('RGBA').getcolors(1)
      return colours[0][1] if colours else None
  except (OSError, ValueError, NotImplementedError):
    return None


def set_diffuse_colour(model, material, rgba):
  """Keep the original FBX texture intact and store the edit as an extra DDS."""
  import io
  from PIL import Image
  if diffuse_colour(model, material) is None:
    raise ValueError('This material has a custom diffuse texture.')
  name = material.texture('txDiffuse') or ''
  shared = any(s.texture.lower() == name.lower()
               for m in model.materials for s in m.samplers
               if m is not material or s.name != 'txDiffuse')
  if shared or not name.lower().endswith('_sdk_color.dds'):
    stem = _safe_name(material.name)
    name = f'{stem}_sdk_color.dds'
    i = 1
    while model.texture(name) is not None:
      i += 1
      name = f'{stem}_{i}_sdk_color.dds'
  buf = io.BytesIO()
  Image.new('RGBA', (4, 4), rgba).save(buf, 'DDS')
  tex = model.texture(name)
  if tex is None:
    tex = kn5.Texture(name, buf.getvalue())
    model.textures.append(tex)
  else:
    tex.data = buf.getvalue()
  material.set_texture('txDiffuse', name)
  return tex


# Samplers the game leaves unbound when a material lacks them: the shader then
# reads 0. A missing txNormal bends the lighting, so export always binds a flat
# one. A missing txMaps means no specular, gloss or reflections (matte): that
# is kept for ordinary materials (a tyre or fabric must not start to shine) and
# shown so in the viewport, but car paint (isAdditive = 1) gets a white txMaps,
# so its shine comes from the material values as in the viewport.
NEUTRAL_SAMPLERS = {
  'txNormal': ('sdk_flat_normal.dds', (128, 128, 255, 255)),
  'txMaps': ('sdk_neutral_maps.dds', (255, 255, 255, 255)),
}


def is_car_paint(material):
  p = material.prop('isAdditive')
  return p is not None and p.a > 0.5


def missing_samplers(material):
  """Samplers the material's shader reads that the material does not have."""
  from . import shaders
  preset = shaders.PRESETS.get(material.shader)
  if not preset:
    return []
  return [n for n in preset['samplers']
          if n in NEUTRAL_SAMPLERS and not material.texture(n)]


def missing_neutral_samplers(material):
  """Of missing_samplers(), the ones export fills with a neutral texture."""
  return [n for n in missing_samplers(material)
          if n != 'txMaps' or is_car_paint(material)]


def maps_default(material):
  """What the viewport uses for txMaps when the material has none: 1 where
  the shader does not read txMaps or export adds a white one, else 0 (the
  game's unbound texture)."""
  if material is None or 'txMaps' not in missing_samplers(material):
    return 1.0
  return 1.0 if is_car_paint(material) else 0.0


def fill_neutral_samplers(model):
  """Returns (model, notes). When a material lacks txNormal/txMaps its shader
  needs, returns a copy (materials and texture list copied, nodes shared)
  with neutral textures bound; otherwise the model itself."""
  import copy
  import dataclasses
  import io
  from PIL import Image
  from . import shaders
  todo = [(i, missing_neutral_samplers(m)) for i, m in enumerate(model.materials)]
  todo = [(i, names) for i, names in todo if names]
  if not todo:
    return model, []
  out = dataclasses.replace(model, materials=list(model.materials),
                            textures=list(model.textures))
  notes = []
  for i, names in todo:
    mat = copy.deepcopy(out.materials[i])
    order = shaders.PRESETS[mat.shader]['samplers']
    for name in names:
      tex_name, rgba = NEUTRAL_SAMPLERS[name]
      if out.texture(tex_name) is None:
        buf = io.BytesIO()
        Image.new('RGBA', (4, 4), rgba).save(buf, 'DDS')
        out.textures.append(kn5.Texture(tex_name, buf.getvalue()))
      used = {s.slot for s in mat.samplers}
      slot = order.index(name)
      while slot in used:
        slot += 1
      mat.samplers.append(kn5.Sampler(name, slot, tex_name))
    out.materials[i] = mat
    what = ' and '.join({'txNormal': 'a flat txNormal',
                         'txMaps': 'a white txMaps (paint shine from the '
                                   'material values)'}[n] for n in names)
    notes.append(f'{mat.name}: added {what}; {mat.shader} reads them and the '
                 'game would leave them empty')
  return out, notes


PLACEHOLDER_MATERIAL = 'ACSDK_PLACEHOLDER'


def checker_dds(size=64, cells=8):
  """Black/magenta checker as DDS: the placeholder for missing textures."""
  import io
  import numpy as np
  from PIL import Image
  y, x = np.mgrid[0:size, 0:size] // (size // cells)
  img = np.zeros((size, size, 3), np.uint8)
  img[(x + y) % 2 == 0] = (255, 0, 220)
  buf = io.BytesIO()
  Image.fromarray(img).save(buf, 'DDS', pixel_format='DXT1')
  return buf.getvalue()


def material_from_scene(sm, model):
  """Builds a KN5 material from an FBX material, choosing a shader and
  property values from its colour, gloss, metalness, opacity, emission
  and name. Returns (material, note or None)."""
  name = sm.name
  has_normal = 'normal' in sm.textures
  glass = sm.opacity < 0.99 or _has(name, _GLASS)
  chrome = _has(name, _CHROME)
  metal = sm.metallic >= 0.5 or chrome or (_has(name, _METAL) and
                                           not _has(name, ('plastic',)))
  paint = _has(name, _PAINT) and not glass
  gloss = max(0.0, min(1.0, sm.shininess / 100.0))
  emissive = max(sm.emissive) > 0.01

  if glass:
    shader, reason = 'ksPerPixelSimpleRefl', 'glass'
  elif paint:
    shader, reason = 'ksPerPixelMultiMap', 'car paint'
  elif metal:
    shader = 'ksPerPixelMultiMap' if has_normal else 'ksPerPixelReflection'
    reason = 'chrome' if chrome else 'metal'
  elif gloss > 0.5:
    # Glossy non-metal (carbon, lacquered plastic): weak reflections
    shader, reason = 'ksPerPixelMultiMap', 'glossy'
  else:
    shader = 'ksPerPixelNM' if has_normal else 'ksPerPixel'
    reason = None
  m = kn5.Material(name)
  shaders.apply_preset(m, shader)

  for role, st in sm.textures.items():
    sampler = shaders.ROLE_TO_SAMPLER.get(role)
    if sampler and sampler in shaders.PRESETS[shader]['samplers']:
      m.set_texture(sampler, st.name)
  alpha = sm.opacity
  if glass and alpha >= 0.99:
    alpha = 0.3
  if not m.texture('txDiffuse'):
    m.set_texture('txDiffuse', _color_texture(model, name, sm.diffuse_color,
                                               alpha))

  spec = 0.05 + 0.6 * gloss * max(sm.specular, 0.3)
  m.set_prop('ksAmbient', 0.4)
  m.set_prop('ksDiffuse', 0.4 if not metal else 0.25)
  m.set_prop('ksSpecular', round(spec, 3))
  m.set_prop('ksSpecularEXP', round(max(4.0, min(250.0, 4 + gloss * 120)), 1))
  if emissive:
    p = m.set_prop('ksEmissive', 1.0)
    p.c = tuple(round(c, 4) for c in sm.emissive)
  if glass:
    m.blend = kn5.BLEND_ALPHA
    m.set_prop('fresnelC', 0.1)
    m.set_prop('fresnelEXP', 3.0)
    m.set_prop('fresnelMaxLevel', 0.8)
    m.set_prop('ksSpecular', 0.6)
    m.set_prop('ksSpecularEXP', 150.0)
  elif paint:
    m.set_prop('isAdditive', 1.0)
    m.set_prop('fresnelC', 0.05)
    m.set_prop('fresnelEXP', 4.0)
    m.set_prop('fresnelMaxLevel', round(0.2 + 0.3 * gloss, 2))
    m.set_prop('ksSpecular', 0.4)
    m.set_prop('ksSpecularEXP', 80.0)
  elif reason == 'glossy':
    m.set_prop('fresnelC', 0.04)
    m.set_prop('fresnelEXP', 5.0)
    m.set_prop('fresnelMaxLevel', 0.35)
  elif metal:
    level = 1.0 if chrome else round(0.3 + 0.5 * max(gloss, sm.metallic), 2)
    m.set_prop('fresnelC', 0.9 if chrome else round(0.2 + 0.4 * gloss, 2))
    m.set_prop('fresnelEXP', 2.0)
    m.set_prop('fresnelMaxLevel', level)
  note = None
  if reason:
    note = f'Material {name!r}: set up as {reason} ({shader}).'
  return m, note


def scene_to_kn5(scene: Scene, root_name=None) -> tuple[kn5.KN5, list]:
  """Returns (model, notes). Notes are human-readable remarks."""
  notes = []
  model = kn5.KN5(version=KN5_VERSION)

  # Textures
  tex_names = {}
  report = {'no_material': [], 'missing_textures': {}, 'placeholders': []}
  missing = set()
  for st in scene.textures:
    data = _texture_bytes(st)
    if data is None:
      # Placeholder with the same name: the game loads, and the checker
      # shows where the real texture belongs. Replace it in Textures.
      missing.add(st.name)
      report['placeholders'].append(st.name)
      data = checker_dds()
    model.textures.append(kn5.Texture(st.name, data))
    tex_names[id(st)] = st.name

  # Materials
  mat_index = {}

  def material_index(sm):
    key = id(sm) if sm is not None else None
    if key in mat_index:
      return mat_index[key]
    if sm is None:
      # Placeholder so the game does not complain about a missing material
      m = kn5.Material(PLACEHOLDER_MATERIAL)
      shaders.apply_preset(m, 'ksPerPixel')
      tex_name = 'acsdk_placeholder.dds'
      if model.texture(tex_name) is None:
        model.textures.append(kn5.Texture(tex_name, checker_dds()))
      m.set_texture('txDiffuse', tex_name)
    else:
      m, note = material_from_scene(sm, model)
      if note:
        notes.append(note)
    model.materials.append(m)
    mat_index[key] = len(model.materials) - 1
    return mat_index[key]

  def build(obj):
    node = kn5.Node(kind=kn5.NODE, name=obj.name,
                    matrix=obj.matrix.astype(np.float32))
    meshes = [m for m in obj.meshes if len(m.indices)]
    if any(sm.material is None for sm in meshes):
      report['no_material'].append(obj.name)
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
  for m in model.materials:
    for smp in m.samplers:
      if smp.texture in missing:
        report['missing_textures'].setdefault(smp.texture, []).append(m.name)
  model.import_report = report
  return model, notes


def report_lines(report):
  """Human-readable lines for an import report (see scene_to_kn5)."""
  lines = []
  if report['no_material']:
    names = ', '.join(report['no_material'][:20])
    more = len(report['no_material']) - 20
    lines.append(f'{len(report["no_material"])} object(s) have no material: '
                 f'{names}{f" … (+{more})" if more > 0 else ""}. '
                 f'They got the placeholder material {PLACEHOLDER_MATERIAL}.')
  for tex, mats in report['missing_textures'].items():
    lines.append(f'Texture {tex!r} was not found (used by '
                 f'{", ".join(mats)}); a placeholder was embedded.')
  return lines
