"""Project settings: what the user changed on top of an imported FBX.

Saved as `<model>.fbx.acsdk.json` next to the FBX, so re-importing an
updated FBX keeps material and node settings (like ksEditor's persistence
file). Settings are matched by material name and node path.
"""

from __future__ import annotations

import base64
import json
import os

from . import kn5

FORMAT = 1


def settings_path(source_path):
  return source_path + '.acsdk.json'


def _node_paths(model):
  out = {}
  for node, _w, path in model.root.walk():
    out[path] = node
  return out


def extract(model: kn5.KN5) -> dict:
  mats = {}
  for m in model.materials:
    mats[m.name] = {
      'shader': m.shader,
      'blend': m.blend,
      'alpha_tested': m.alpha_tested,
      'depth_mode': m.depth_mode,
      'properties': [
        {'name': p.name, 'a': p.a, 'b': list(p.b), 'c': list(p.c),
         'd': list(p.d)} for p in m.properties
      ],
      'samplers': [
        {'name': s.name, 'slot': s.slot, 'texture': s.texture}
        for s in m.samplers
      ],
    }
  nodes = {}
  for path, n in _node_paths(model).items():
    entry = {'active': n.active}
    if n.is_mesh:
      entry.update({
        'cast_shadows': n.cast_shadows, 'visible': n.visible,
        'transparent': n.transparent, 'renderable': n.renderable,
        'layer': n.layer, 'lod_in': n.lod_in, 'lod_out': n.lod_out,
        'material': model.materials[n.material].name
        if 0 <= n.material < len(model.materials) else None,
      })
    nodes[path] = entry
  return {'format': FORMAT, 'materials': mats, 'nodes': nodes}


def extra_textures(model, imported_names) -> dict:
  """Textures added by hand (not from the FBX), base64-encoded."""
  return {
    t.name: base64.b64encode(t.data).decode('ascii')
    for t in model.textures if t.name not in imported_names
  }


def apply(model: kn5.KN5, settings: dict):
  """Applies saved settings onto a freshly converted model."""
  by_name = {m.name: m for m in model.materials}
  for name, s in settings.get('materials', {}).items():
    m = by_name.get(name)
    if m is None:
      m = kn5.Material(name)
      model.materials.append(m)
      by_name[name] = m
    m.shader = s.get('shader', m.shader)
    m.blend = int(s.get('blend', m.blend))
    m.alpha_tested = bool(s.get('alpha_tested', m.alpha_tested))
    m.depth_mode = int(s.get('depth_mode', m.depth_mode))
    if 'properties' in s:
      m.properties = [
        kn5.MaterialProperty(p['name'], p.get('a', 0.0),
                             tuple(p.get('b', (0, 0))),
                             tuple(p.get('c', (0, 0, 0))),
                             tuple(p.get('d', (0, 0, 0, 0))))
        for p in s['properties']
      ]
    if 'samplers' in s:
      m.samplers = [kn5.Sampler(x['name'], int(x.get('slot', i)),
                                x.get('texture', ''))
                    for i, x in enumerate(s['samplers'])]
  index = {m.name: i for i, m in enumerate(model.materials)}
  for path, n in _node_paths(model).items():
    s = settings.get('nodes', {}).get(path)
    if not s:
      continue
    n.active = bool(s.get('active', n.active))
    if n.is_mesh:
      for key in ('cast_shadows', 'visible', 'transparent', 'renderable'):
        if key in s:
          setattr(n, key, bool(s[key]))
      n.layer = int(s.get('layer', n.layer))
      n.lod_in = float(s.get('lod_in', n.lod_in))
      n.lod_out = float(s.get('lod_out', n.lod_out))
      mname = s.get('material')
      if mname in index:
        n.material = index[mname]
  for name, b64 in settings.get('extra_textures', {}).items():
    if model.texture(name) is None:
      model.textures.append(kn5.Texture(name, base64.b64decode(b64)))


def save(path, model, imported_texture_names=()):
  data = extract(model)
  data['extra_textures'] = extra_textures(model, set(imported_texture_names))
  with open(path, 'w', encoding='utf-8') as fp:
    json.dump(data, fp, indent=1)


def load(path) -> dict | None:
  if not os.path.isfile(path):
    return None
  with open(path, encoding='utf-8') as fp:
    return json.load(fp)
