"""Local library of independent rigid assemblies, including their KN5 resources."""
import copy
from datetime import datetime
import json
import os
from pathlib import Path
import tempfile
from uuid import uuid4

import numpy as np

from . import kn5, model_tools, studio_files

CATEGORIES = ('Wheels','Steering wheels','Seats','Body kits','Lights','Interior','Other')


def extract(model,selection):
  """Flatten just the ancestors outside the selection, with row-vector transforms."""
  chosen = {id(n) for n in selection}
  table = list(model.root.walk())
  if not chosen or not chosen.issubset({id(n) for n,_,_ in table}):
    raise ValueError('Select a part on the current model.')
  root = kn5.Node(kn5.NODE,'LIBRARY',matrix=np.eye(4))
  result = kn5.KN5(root=root)
  covered,used,required = set(),set(),{}
  materials = {}
  for node,world,_ in table:
    if id(node) not in chosen or id(node) in covered:
      continue
    covered.update(id(n) for n,_,_ in node.walk())
    item = copy.deepcopy(node)
    if item.is_mesh:
      item = kn5.Node(kn5.NODE,item.name+'_pivot',children=[item])
    item.name = model_tools.unique(item.name or 'Part',used)
    item.matrix = world.copy()
    for n,m,_ in item.walk():
      if not np.isfinite(m).all() or np.linalg.matrix_rank(m[:3,:3])<3:
        raise ValueError(f'Invalid transform on {n.name}.')
      if not n.is_mesh:
        continue
      if n.kind!=kn5.MESH:
        raise ValueError(f'{n.name} is skinned. Select rigid parts without bones.')
      if not 0<=n.material<len(model.materials):
        raise ValueError(f'Missing material on {n.name}.')
      if n.material not in materials:
        materials[n.material] = len(result.materials)
        material = copy.deepcopy(model.materials[n.material])
        result.materials.append(material)
        for slot in material.samplers:
          if slot.texture:
            required[slot.texture.casefold()] = slot.texture
      n.material = materials[n.material]
    root.children.append(item)
  model_tools.bounds(result.meshes())
  for tex in model.textures:
    if required.pop(tex.name.casefold(),None):
      result.textures.append(copy.copy(tex))
  return result,sorted(required.values())


def summary(model):
  meshes = model.meshes()
  lo,hi = model_tools.bounds(meshes)
  return (f'{len(meshes)} meshes   ·   {len(model.materials)} materials   ·   '
          f'{len(model.textures)} textures\n'+
          ' × '.join(f'{v:.0f}' for v in (hi-lo)*1000)+' mm   ·   '+
          f'{sum(len(n.indices)//3 for n,_,_ in meshes):,} triangles')


def model_path(folder):
  path = studio_files.local(folder,'part.kn5')
  if studio_files.linked(folder) or not path.is_file():
    raise ValueError('Part file unavailable.')
  return path


def metadata(folder):
  model_path(folder)
  raw = studio_files.local(folder,'info.json').read_bytes()
  data = json.loads(raw)
  if (not isinstance(data,dict) or data.get('version')!=1 or
      any(not isinstance(data.get(k),str) for k in ('name','category','tags','source','date'))):
    raise ValueError('Invalid entry.')
  return data


def catalog(base):
  items = []
  errors = 0
  if base.is_dir():
    for path in base.iterdir():
      if not path.is_dir() or path.name.startswith('.') or studio_files.linked(path):
        continue
      try:
        items.append((path,metadata(path)))
      except (ValueError,OSError):
        errors += 1
  return sorted(items,key=lambda pair:pair[1]['date'],reverse=True),errors


def save(base,model,name,category,tags,source,missing,preview=None):
  if not name.strip():
    raise ValueError('Name this part first.')
  base = Path(base)
  base.mkdir(parents=True,exist_ok=True)
  key = uuid4().hex
  target = base/key
  data = dict(version=1,name=name.strip(),category=category.strip() or 'Other',
              tags=tags.strip(),source=Path(source).name,date=datetime.now().isoformat(),
              missing=missing)
  with tempfile.TemporaryDirectory(prefix='.saving-',dir=base) as tmp:
    stage = Path(tmp)/key
    stage.mkdir()
    with (stage/'part.kn5').open('wb') as fp:
      kn5.write_stream(model,fp)
    (stage/'info.json').write_text(json.dumps(data,ensure_ascii=False,indent=2),encoding='utf-8')
    if preview:
      (stage/'preview.png').write_bytes(preview)
    os.rename(stage,target)
  return target


def update(folder,before,**fields):
  if not fields.keys()<=set(('name','category','tags','archived')):
    raise ValueError('Unknown library field.')
  if not fields.get('name',before['name']).strip():
    raise ValueError('Enter a part name.')
  content = json.dumps(dict(before,**fields),ensure_ascii=False,indent=2).encode('utf-8')
  path = studio_files.local(folder,'info.json')
  with tempfile.TemporaryDirectory(prefix='.editing-',dir=folder) as temp:
    new = Path(temp)/'info.json'
    new.write_bytes(content)
    if metadata(folder)!=before:
      raise ValueError('Part changed in another window. Refresh the library first.')
    os.replace(new,path)
