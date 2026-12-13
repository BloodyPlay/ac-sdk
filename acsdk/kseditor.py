"""ksEditor persistence files: `<model>.fbx.ini` next to an FBX.

ksEditor (Kunos SDK) saves what the user set up for an FBX in an INI file:

  [MATERIAL_LIST] COUNT=n
  [MATERIAL_i]  NAME, SHADER, ALPHABLEND, ALPHATEST, DEPTHMODE,
                VARCOUNT, VAR_j_NAME, VAR_j_FLOAT1..FLOAT4,
                RESCOUNT, RES_k_NAME (sampler), RES_k_SLOT, RES_k_TEXTURE
  [model_FBX: <file.fbx>_<node>_<child>…]  ACTIVE, PRIORITY, and for meshes
                VISIBLE, TRANSPARENT, CAST_SHADOWS, LOD_IN, LOD_OUT,
                RENDERABLE

Textures are looked up by name in `texture/` next to the FBX, as ksEditor
does. Reading this file makes an FBX import look like the KN5 ksEditor
exported (and like the game).
"""

from __future__ import annotations

import os

from . import kn5
from .acdata import IniDoc



def ini_path(fbx_path):
  p = fbx_path + '.ini'
  return p if os.path.isfile(p) else None


def _floats(v, n):
  try:
    vals = [float(x) for x in str(v).split(',')]
  except (TypeError, ValueError):
    vals = []
  return tuple((vals + [0.0] * n)[:n])


def read_materials(doc):
  out = []
  for sec in doc.sections:
    if not sec.startswith('MATERIAL_') or sec == 'MATERIAL_LIST':
      continue
    name = doc.get(sec, 'NAME')
    if name is None:
      continue
    m = kn5.Material(name.strip())
    m.shader = (doc.get(sec, 'SHADER') or 'ksPerPixel').strip()
    m.blend = int(float(doc.get(sec, 'ALPHABLEND') or 0))
    m.alpha_tested = (doc.get(sec, 'ALPHATEST') or '0').strip() not in ('0', '')
    m.depth_mode = int(float(doc.get(sec, 'DEPTHMODE') or 0))
    for j in range(int(float(doc.get(sec, 'VARCOUNT') or 0))):
      vname = doc.get(sec, f'VAR_{j}_NAME')
      if not vname:
        continue
      m.properties.append(kn5.MaterialProperty(
        vname.strip(), _floats(doc.get(sec, f'VAR_{j}_FLOAT1'), 1)[0],
        _floats(doc.get(sec, f'VAR_{j}_FLOAT2'), 2),
        _floats(doc.get(sec, f'VAR_{j}_FLOAT3'), 3),
        _floats(doc.get(sec, f'VAR_{j}_FLOAT4'), 4)))
    for k in range(int(float(doc.get(sec, 'RESCOUNT') or 0))):
      sname = doc.get(sec, f'RES_{k}_NAME')
      tex = (doc.get(sec, f'RES_{k}_TEXTURE') or '').strip()
      if not sname:
        continue
      if tex.lower() == 'null':
        continue        # ksEditor's empty slot
      slot = int(float(doc.get(sec, f'RES_{k}_SLOT') or k))
      m.samplers.append(kn5.Sampler(sname.strip(), slot, tex))
    out.append(m)
  return out


def read_nodes(doc):
  """{section suffix after 'model_FBX: ': {key: value}}"""
  out = {}
  for sec in doc.sections:
    if sec.startswith('model_FBX: '):
      out[sec[len('model_FBX: '):]] = {
        e.key: e.value for e in doc.section_entries(sec)}
  return out


def _find_texture(name, folders):
  for d in folders:
    p = os.path.join(d, name)
    if os.path.isfile(p):
      return p
  low = name.lower()
  for d in folders:
    try:
      for f in os.listdir(d):
        if f.lower() == low:
          return os.path.join(d, f)
    except OSError:
      pass
  return None


def apply(model: kn5.KN5, ini_file, fbx_path) -> dict:
  """Applies a ksEditor .fbx.ini onto a model converted from that FBX.

  Returns a report: materials applied, nodes applied, textures loaded,
  textures missing ({name: [materials]}).
  """
  from .convert import checker_dds
  doc = IniDoc.load(ini_file)
  fbx_dir = os.path.dirname(os.path.abspath(fbx_path))
  folders = [os.path.join(fbx_dir, 'texture'), fbx_dir]
  report = {'materials': 0, 'nodes': 0, 'textures': 0, 'missing': {},
            'unmatched_materials': []}

  # Materials: replace by name (names in ksEditor match the FBX's)
  by_name = {m.name.strip(): i for i, m in enumerate(model.materials)}
  for km in read_materials(doc):
    i = by_name.get(km.name)
    if i is None:
      report['unmatched_materials'].append(km.name)
      continue
    old = model.materials[i]
    km.name = old.name           # keep the FBX spelling (e.g. trailing space)
    model.materials[i] = km
    report['materials'] += 1

  # Textures used by the materials, from texture/ next to the FBX
  have = {t.name.lower() for t in model.textures}
  for m in model.materials:
    for s in m.samplers:
      name = s.texture
      if not name:
        continue
      if name.lower() in have:
        # Prefer the file on disk over what the FBX embedded/guessed
        p = _find_texture(name, folders)
        if p:
          t = model.texture(name)
          with open(p, 'rb') as fp:
            t.data = fp.read()
        continue
      p = _find_texture(name, folders)
      if p:
        with open(p, 'rb') as fp:
          model.textures.append(kn5.Texture(name, fp.read()))
        report['textures'] += 1
      else:
        model.textures.append(kn5.Texture(name, checker_dds()))
        report['missing'].setdefault(name, []).append(m.name)
      have.add(name.lower())

  # Node flags. ksEditor names nodes "<file>_<parent>_<child>…" from the
  # FBX root, which is our path without the root node.
  nodes = read_nodes(doc)
  if nodes:
    fbx_name = os.path.basename(fbx_path)
    for node, _w, path in model.root.walk():
      parts = path.split('/')[1:]
      key = '_'.join([fbx_name] + parts)
      s = nodes.get(key)
      if s is None:
        continue
      report['nodes'] += 1
      if 'ACTIVE' in s:
        node.active = s['ACTIVE'] != '0'
      if node.is_mesh:
        for ini_key, attr in (('VISIBLE', 'visible'),
                              ('TRANSPARENT', 'transparent'),
                              ('CAST_SHADOWS', 'cast_shadows'),
                              ('RENDERABLE', 'renderable')):
          if ini_key in s:
            setattr(node, attr, s[ini_key] != '0')
        for ini_key, attr in (('LOD_IN', 'lod_in'), ('LOD_OUT', 'lod_out')):
          if ini_key in s:
            try:
              setattr(node, attr, float(s[ini_key]))
            except ValueError:
              pass

  prune_unused_textures(model)
  return report


def prune_unused_textures(model):
  used = {s.texture.lower() for m in model.materials for s in m.samplers
          if s.texture}
  model.textures = [t for t in model.textures if t.name.lower() in used]


def report_lines(report, ini_file):
  name = os.path.basename(ini_file)
  lines = [f'Applied ksEditor settings from {name}: {report["materials"]} '
           f'materials, {report["nodes"]} nodes, {report["textures"]} '
           'textures from the texture folder.']
  for tex, mats in report['missing'].items():
    lines.append(f'ksEditor texture {tex!r} not found in texture/ (used by '
                 f'{", ".join(mats)}); a placeholder was embedded.')
  if report['unmatched_materials']:
    lines.append('Materials in the ksEditor file that the FBX does not use: '
                 + ', '.join(report['unmatched_materials']))
  return lines
