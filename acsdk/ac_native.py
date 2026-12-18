"""AC Native scene export and build. No game executable or CSP DLL is loaded."""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import struct
import subprocess
import tempfile

import numpy as np

from . import custom_showroom as cm, csp_rules, shaders, car_paint

SOURCE = Path(__file__).with_name('native')
LIGHTS = ['Studio', 'Daylight', 'Night studio']


def prepare():
  folder = cm.prepare().parent  # local SlimDX and Newtonsoft.Json
  source = SOURCE/'NativeHost.cs'
  key = hashlib.sha256(source.read_bytes()).hexdigest()[:16]
  exe = folder/f'ACNative-{key}.exe'
  if not exe.exists():
    compiler = Path(os.environ['SystemRoot'])/'Microsoft.NET/Framework/v4.0.30319/csc.exe'
    with tempfile.TemporaryDirectory(dir=folder) as temp:
      target = Path(temp)/exe.name
      result = subprocess.run([compiler, '/nologo', '/target:exe', '/platform:x86', '/unsafe',
                               '/optimize+', '/nowarn:0649', '/r:SlimDX.dll', '/r:Newtonsoft.Json.dll',
                               '/out:'+str(target), source], cwd=folder, capture_output=True,
                              timeout=60, creationflags=subprocess.CREATE_NO_WINDOW)
      if result.returncode:
        raise OSError((result.stdout + result.stderr).decode(errors='replace')[:3000])
      # LARGEADDRESSAWARE for large models in the 32-bit SlimDX process.
      image = bytearray(target.read_bytes())
      header = struct.unpack_from('<I', image, 60)[0]
      if image[header:header+4] != b'PE\0\0':
        raise ValueError('Invalid AC Native build')
      image[header+22] |= 0x20
      target.write_bytes(image)
      os.replace(target, exe)
  return exe


def library(root):
  if not root:
    raise OSError('Choose the Assetto Corsa folder first.')
  result = {}
  for folder in (Path(root)/'system/shaders/win', SOURCE/'csp'):
    for path in folder.glob('*_vs.fxo'):
      name = path.name[:-7]
      if folder == SOURCE/'csp' and name not in shaders.CSP_SAMPLERS:
        continue
      if not (folder/(name+'_ps.fxo')).is_file():
        continue
      if name.startswith(('ksPost', 'ksShadowGen', 'GL', 'ksSkinnedMesh')):
        continue
      result[name.casefold()] = str(folder/name)
  if 'ksperpixel' not in result:
    raise OSError('Original Assetto Corsa shaders missing in system/shaders/win.')
  return result


def describe_materials(model, car_folder, ac_dir, *, config=None, nodes=None, controls=()):
  """Resolve only shaders in the installed game and bundled CSP library."""
  library_by_name = library(ac_dir)
  config = config or csp_rules.Config(car_folder, ac_dir)
  if nodes is None:
    nodes = [(n.name,n.material) for n,_,_ in model.meshes()]
  variants, sources, bindings, locked = config.resolve(model.materials,nodes,controls)
  materials, missing, needed = [], set(), set()
  for i, mat in enumerate(variants):
    shader = library_by_name.get(mat.shader.casefold())
    if not shader:
      missing.add(mat.shader)
      shader = library_by_name['ksperpixel']
    props = {p.name: [p.a, list(p.b), list(p.c), list(p.d)] for p in mat.properties}
    slots = {s.name: s.texture for s in mat.samplers}
    needed.update(t.casefold() for t in slots.values())
    materials.append(dict(shader=shader, blend=mat.blend, depth=mat.depth_mode,
                          alphaTested=mat.alpha_tested,
                          slots=slots, props=props, source=sources[i], locked=sorted(locked[i])))
    if not locked[i]:
      finish = car_paint.read(model,mat)
      if finish:
        materials[-1]['finish'] = finish.gpu()
  return dict(materials=materials, bindings=bindings, skipped=sorted(missing),
              adjustments=sum(map(len,locked)), ignored=config.skipped,
              fallback=library_by_name['ksperpixel']), needed


def write_scene(folder, model, skins, car_folder, ac_dir, *, config=None, controls=()):
  """Private snapshot. Paths passed to the renderer never come from the model."""
  config = config or csp_rules.Config(car_folder, ac_dir)
  doc, needed = describe_materials(model, car_folder, ac_dir, config=config, controls=controls)
  textures = []
  for tex in model.textures:
    if tex.name.casefold() in needed:
      data = skins[tex.name].read_bytes() if tex.name in skins else tex.data
      (folder/f'{len(textures)}.image').write_bytes(data)
      textures.append(tex.name)
  for name, data in config.images.items():
    if name in needed:
      (folder/f'{len(textures)}.image').write_bytes(data)
      textures.append(name)
  meshes = write_geometry(folder/'geometry.bin', mesh_inputs(model), doc['bindings'])
  doc.update(meshes=meshes, textures=textures, studio=str(SOURCE/'Studio.hlsl'))
  (folder/'scene.json').write_text(json.dumps(doc, allow_nan=False), encoding='utf8')
  return doc


def mesh_inputs(model):
  """Freeze transforms and retain the copy-on-write arrays used by the GPU."""
  inactive = set()
  def visibility(node, enabled):
    enabled = enabled and node.active
    if node.is_mesh and not (enabled and node.visible and node.renderable):
      inactive.add(id(node))
    for child in node.children:
      visibility(child, enabled)
  if model.root:
    visibility(model.root, True)
  result = []
  for node, world, _ in model.meshes():
    verts, idx = node.vertices, node.indices
    valid = (id(node) not in inactive and verts is not None and len(verts)
             and idx is not None and len(idx) and 0 <= node.material < len(model.materials))
    result.append((verts, idx, world.copy(), node.name, node.cast_shadows, node.transparent)
                  if valid else None)
  return result


def same_buffers(a, b):
  return a is not None and b is not None and a[0] is b[0] and a[1] is b[1]


def geometry_changed(before, after):
  return len(before)!=len(after) or any(
      a is not b and (not same_buffers(a,b) or not np.array_equal(a[2],b[2]))
      for a,b in zip(before,after))


def write_geometry(path, inputs, bindings, previous=()):
  """Only send vertex and index bytes for meshes that need new buffers."""
  meshes = []
  with path.open('wb') as fp:
    for i, item in enumerate(inputs):
      if item is None:
        meshes.append(None)
        continue
      verts, idx, world, name, shadow, transparent = item
      size, count = len(verts), len(idx)
      meshes.append(dict(name=name, vertices=size, indices=count, mat=bindings[i],
                         shadow=shadow, transparent=transparent,
                         world=world.reshape(-1).tolist()))
      if i < len(previous) and same_buffers(previous[i],item):
        meshes[-1]['reuse'] = True
        continue
      if idx.max() >= size or size > 65535:
        raise ValueError(f'Bad triangle index on {name}')
      # Static bind pose for skinned meshes. KN5's first 44 bytes use the standard layout.
      packed = np.ascontiguousarray(verts).view('u1').reshape(size, -1)[:, :44].copy()
      fp.write(packed)
      fp.write(np.ascontiguousarray(idx, dtype='<u2'))
  return meshes


def build(model, skins, car_folder, ac_dir, controls=()):
  exe = prepare()
  folder = tempfile.TemporaryDirectory(prefix='acsdk-native-', ignore_cleanup_errors=True)
  try:
    folder.config = csp_rules.Config(car_folder,ac_dir)
    doc = write_scene(Path(folder.name),model,skins,car_folder,ac_dir,
                      config=folder.config,controls=controls)
    folder.loaded = set(doc['textures'])
    folder.uploaded = {i for i,m in enumerate(doc['meshes']) if m is not None}
    folder.variants = {}
    folder.previous = doc['materials']
    folder.inputs = folder.config.controls.intersection(controls)
  except Exception:
    folder.cleanup()
    raise
  return exe, folder


if __name__ == '__main__':
  print(prepare())
