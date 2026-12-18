"""Project settings: what the user changed on top of an imported FBX.

Saved as `<model>.fbx.acsdk.json` next to the FBX, so re-importing an
updated FBX keeps material and node settings (like ksEditor's persistence
file). Settings are matched by material name and node path.
"""

from __future__ import annotations

import base64
from collections import Counter
import json
import os
import re
import numpy as np

from . import kn5
from .atomic_file import atomic_file

FORMAT = 1


def settings_path(source_path):
  return source_path + '.acsdk.json'


def _node_paths(model):
  out = {}
  for node, _w, path in model.root.walk():
    out[path] = node
  return out


PART = re.compile(r'SDK_PART_(?:(ADD|REPLACE)(?:_part\d+)?|SWAP\d+_(.+))|SDK_DISPLAY_\d+')


def _parts(model,names):
  # Capture the outermost imported subtree. The project already stores the
  # samplers and textures, so avoid copying them once per part.
  parents = {id(child):path for n,_,path in model.root.walk() for child in n.children}
  included = set()
  for node,world,path in model.root.walk():
    if node is model.root or node.is_mesh or id(node) in included or not PART.fullmatch(node.name):
      continue
    included.update(id(n) for n,_,_ in node.walk())
    yield dict(parent=parents[id(node)],world=world.tolist(),
               materials=[names[n.material] for n,_,_ in node.walk() if n.is_mesh],
               tree=base64.b64encode(kn5.write(kn5.KN5(root=node))).decode('ascii'))


def _attach_parts(model,parts,index):
  if not parts:
    return
  paths = {}
  for node,world,path in model.root.walk():
    paths.setdefault(path,[]).append(node)
  for entry in parts:
    group = kn5.read(base64.b64decode(entry['tree'],validate=True)).root
    match = PART.fullmatch(group.name)
    if not match or group.is_mesh:
      raise ValueError('Unrecognized imported group in the project.')
    meshes = [n for n,_,_ in group.walk() if n.is_mesh]
    if len(meshes)!=len(entry['materials']):
      raise ValueError('Missing imported material assignments.')
    for node,name in zip(meshes,entry['materials']):
      node.material = index[name]
    candidates = paths.get(entry['parent'],[])
    if len(candidates)==1 and not candidates[0].is_mesh:
      parent = candidates[0]
    else:
      # The source parent disappeared or is ambiguous. Keep the donor in
      # world space without replacing any unrelated geometry.
      parent = model.root
      group.matrix = np.asarray(entry['world']) @ np.linalg.inv(next(parent.walk())[1])
    if any(n.name==group.name for n in parent.children):
      continue
    if len(candidates)==1 and parent is candidates[0]:
      if match[1]=='REPLACE' and parent is not model.root:
        parent.children = []
      elif match[2]:
        targets = [n for n in parent.children if n.is_mesh and n.name==match[2]]
        if len(targets)==1:
          i = next(i for i,n in enumerate(parent.children) if n is targets[0])
          parent.children[i] = group
          continue
    parent.children.append(group)


def extract(model: kn5.KN5,include_parts=True) -> dict:
  names = [m.name for m in model.materials]
  if include_parts and len(set(names))<len(names):
    # A user can rename an imported material to an existing name after import.
    # Give those IDs distinct project keys without mutating the open KN5.
    counts = Counter(names)
    used = set(names)
    for node,_,path in model.root.walk():
      if (node.is_mesh and 0<=node.material<len(names) and counts[names[node.material]]>1 and
          any(PART.fullmatch(segment) for segment in path.split('/')[:-1])):
        alias = f'{names[node.material]}_part{node.material}'
        while alias in used:
          alias += '_'
        names[node.material] = alias
        used.add(alias)
  mats = {}
  for name,m in zip(names,model.materials):
    mats[name] = {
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
        'material': names[n.material]
        if 0 <= n.material < len(model.materials) else None,
      })
    nodes[path] = entry
  result = {'format': FORMAT, 'materials': mats, 'nodes': nodes}
  if include_parts:
    parts = list(_parts(model,names))
    if parts:
      result['imported_parts'] = parts
  return result


def extra_textures(model, imported_names) -> dict:
  """Textures added by hand (not from the FBX), base64-encoded."""
  return {
    t.name: base64.b64encode(t.data).decode('ascii')
    for t in model.textures if t.name not in imported_names
  }


def apply(model: kn5.KN5, settings: dict):
  """Applies saved settings onto a freshly converted model."""
  if settings.get('imported_parts'):
    counts = Counter(m.name for m in model.materials)
    source = settings.get('source_materials',{})
    restored = any(PART.fullmatch(n.name) for n,_,_ in model.root.walk() if not n.is_mesh)
    for entry in settings['imported_parts']:
      for name in set(entry['materials']):
        if counts[name]>1 or (counts[name] and source and name not in source and not restored):
          raise ValueError(f'Imported part material "{name}" conflicts with the source. Rename it before reimporting.')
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
  _attach_parts(model,settings.get('imported_parts'),index)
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


def save(path, model, imported_texture_names=(), *, extra=None):
  data = extract(model)
  data['extra_textures'] = extra_textures(model, set(imported_texture_names))
  if extra:
    data.update(extra)
  with atomic_file(path, mode='w', encoding='utf-8') as fp:
    json.dump(data, fp, indent=1)


def load(path) -> dict | None:
  if not os.path.isfile(path):
    return None
  with open(path, encoding='utf-8') as fp:
    return json.load(fp)
