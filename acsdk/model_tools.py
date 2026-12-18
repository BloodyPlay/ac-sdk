"""Model-space parts, mesh simplification and custom collision hulls."""
import copy
from pathlib import Path
import re

import numpy as np

from . import carbase, convert, kn5, effects
from .studio_files import commit, local


def load_source(path):
  from . import blend_source
  if Path(path).suffix.lower()=='.kn5':
    return kn5.read(path)
  return convert.scene_to_kn5(blend_source.load(str(path)))[0]


def bounds(items):
  limits = []
  for n,m,*_ in items:
    if n.is_mesh and len(n.vertices):
      p = n.vertices['pos'] @ m[:3,:3]+m[3,:3]
      limits.append((p.min(0),p.max(0)))
  if not limits or not np.isfinite(limits).all():
    raise ValueError('Select a part with valid geometry.')
  return np.min([x for x,y in limits],0),np.max([y for x,y in limits],0)


def locate(model,node):
  parent = next((p for p,_,_ in model.root.walk() if any(n is node for n in p.children)),None)
  parent_world = next((m for n,m,_ in model.root.walk() if n is parent),np.eye(4))
  return parent,parent_world


def unique(name,used,extension=False):
  stem,suffix = (Path(name).stem,Path(name).suffix) if extension else (name,'')
  i = 1
  while name.casefold() in used:
    name = f'{stem}_part{i}{suffix}'
    i += 1
  used.add(name.casefold())
  return name


def transform(xyz,angles,scale):
  out = np.eye(4)
  for axis,angle in enumerate(np.radians(angles)):
    c,s = np.cos(angle),np.sin(angle)
    turn = np.eye(3)
    a,b = (axis+1)%3,(axis+2)%3
    turn[a,a],turn[b,b],turn[a,b],turn[b,a] = c,c,s,-s
    out[:3,:3] = out[:3,:3] @ turn
  out[:3,:3] *= scale
  out[3,:3] = xyz
  return out


def attach(model,donor,selected,target=None,mode='Add',offset=(0,0,0),angles=(0,0,0),
           scale=1.,fit=False,center=True):
  """Bake only the parent-space conversion. Keep positions, pivots and nested transforms."""
  if not selected or scale<=0:
    raise ValueError('Select one or more donor parts and a positive scale.')
  if mode!='Add' and (not target or target is model.root):
    raise ValueError('Choose a target part in the current car.')
  selected_ids = {id(n) for n in selected}
  parts = []
  def visit(n,parent):
    if id(n) in selected_ids:
      parts.append((copy.deepcopy(n),parent))
      return
    mat = n.matrix @ parent if n.matrix is not None else parent
    for ch in n.children:
      visit(ch,mat)
  visit(donor.root,np.eye(4))
  items = [item for n,w in parts for item in n.walk(w)]
  if any(n.kind==kn5.SKINNED_MESH for n,_,_ in items):
    raise ValueError('Select rigid parts. Skinned meshes require their original skeleton.')
  lo,hi = bounds(items)
  pivot = (lo+hi)*.5
  parent = model.root
  world = model.root.matrix if model.root.matrix is not None else np.eye(4)
  destination = pivot
  if mode!='Add':
    old_parent,old_world = locate(model,target)
    if old_parent is None:
      raise ValueError('The target has changed.')
    parent,world = old_parent,old_world
    if not target.is_mesh:
      parent = target
      world = target.matrix @ old_world if target.matrix is not None else old_world
    if target.is_mesh or any(n.is_mesh for n,_,_ in target.walk()):
      a,b = bounds(target.walk(old_world))
      destination = (a+b)*.5
      if fit:
        scale *= float((b-a).max())/max(float((hi-lo).max()),1.e-7)
    else:
      destination = world[3,:3]
    if not center:
      destination = pivot
  placement = transform(destination+np.array(offset),angles,scale)
  placement[3,:3] -= pivot @ placement[:3,:3]
  placement = placement @ np.linalg.inv(world)
  nodes = {n.name.casefold() for n,_,_ in model.root.walk()}
  materials = {m.name.casefold() for m in model.materials}
  textures = {t.name.casefold() for t in model.textures}
  texmap,matmap = {},{}
  new_mats,new_tex = [],[]
  for n,_,_ in items:
    n.name = unique(n.name or 'Part',nodes)
    if not n.is_mesh:
      continue
    idx = n.material
    if not 0<=idx<len(donor.materials):
      raise ValueError(f'No material on {n.name}')
    if idx not in matmap:
      mat = copy.deepcopy(donor.materials[idx])
      mat.name = unique(mat.name or 'Imported',materials)
      for sampler in mat.samplers:
        key = sampler.texture.casefold()
        if not key:
          continue
        if key not in texmap:
          t = donor.texture(sampler.texture)
          current = model.texture(sampler.texture)
          if t and (current is None or t.data!=current.data):
            out = copy.copy(t)
            out.name = unique(t.name,textures,True)
            new_tex.append(out)
            texmap[key] = out.name
          else:
            texmap[key] = current.name if current else sampler.texture
        sampler.texture = texmap[key]
      matmap[idx] = len(model.materials)+len(new_mats)
      new_mats.append(mat)
    n.material = matmap[idx]
  # Identify the graft when reapplying project settings to a new source tree.
  group_name = 'SDK_PART_ADD'
  if mode=='Replace':
    group_name = 'SDK_PART_REPLACE'
    if target.is_mesh:
      i = 1
      while f'SDK_PART_SWAP{i}_{target.name}'.casefold() in nodes:
        i += 1
      group_name = f'SDK_PART_SWAP{i}_{target.name}'
  group = kn5.Node(kn5.NODE,unique(group_name,nodes),matrix=placement)
  for part,base in parts:
    if part.is_mesh:
      part = kn5.Node(kn5.NODE,unique(part.name+'_pivot',nodes),matrix=base,children=[part])
    else:
      part.matrix = (part.matrix if part.matrix is not None else np.eye(4)) @ base
    group.children.append(part)
  if mode=='Replace':
    if target.is_mesh:
      if len(parts)==1 and parts[0][0].is_mesh:
        parts[0][0].name = target.name
      parent.children = [group if n is target else n for n in parent.children]
    else:
      parent.children = [group]
  else:
    parent.children.append(group)
  model.materials.extend(new_mats)
  model.textures.extend(new_tex)
  return group


def simplify(node,ratio):
  """Collapse short, low-curvature mesh edges in independent batches.

  Never join spatially close but disconnected parts. Lock split seam vertices
  and retain original endpoint UVs, tangents and normals. Reject inverted faces.
  """
  if node.kind!=kn5.MESH or len(node.indices)<48 or ratio>=1:
    return
  vertices = node.vertices
  t = node.indices.astype(np.int64).reshape(-1,3)
  if t.max()>=len(vertices):
    raise ValueError(f'Invalid index on {node.name}')
  target = max(6,round(len(t)*ratio))
  p = vertices['pos'].astype(np.float64)
  norms = vertices['normal'].astype(float)
  if not np.isfinite(p).all():
    raise ValueError(f'Invalid positions on {node.name}')
  order = np.lexsort(p.T)
  dup = np.all(p[order[1:]]==p[order[:-1]],axis=1)
  fixed = np.zeros(len(p),bool)
  fixed[order[1:][dup]] = fixed[order[:-1][dup]] = True
  fixed[p.argmin(0)] = fixed[p.argmax(0)] = True
  size = len(p)
  for _ in range(18):
    if len(t)<=target:
      break
    a,b = t.ravel(),t[:,[1,2,0]].ravel()
    ids,freq = np.unique(np.minimum(a,b)*size+np.maximum(a,b),return_counts=True)
    a,b = ids//size,ids%size
    boundary = np.zeros(size,bool)
    boundary[a[freq==1]] = boundary[b[freq==1]] = True
    movable = (~fixed & ~boundary).astype(int)*2+(~fixed).astype(int)
    swap = movable[a]<movable[b]
    x,y = np.where(swap,b,a),np.where(swap,a,b)
    ok = (freq<=2)&~fixed[x]&(~boundary[x]|(freq==1))&(x!=y)
    x,y = x[ok],y[ok]
    if not len(x):
      break
    edges = p[x]-p[y]
    bend = np.sum((norms[x]-norms[y])**2,axis=1)
    cost = np.sum(edges**2,axis=1)*(1+18*bend+4*boundary[x])
    order = np.argsort(cost,kind='stable')
    rank = np.empty_like(order)
    rank[order] = np.arange(len(order))
    best = np.full(size,len(order))
    np.minimum.at(best,x,rank)
    np.minimum.at(best,y,rank)
    take = order[((best[x]==rank)&(best[y]==rank))[order]][:max(1,(len(t)-target)//2)]
    mapping = np.arange(size)
    mapping[x[take]] = y[take]
    trial = mapping[t]
    def cross(f):
      return np.cross(p[f[:,1]]-p[f[:,0]],p[f[:,2]]-p[f[:,0]])
    def distinct(f):
      return (f[:,0]!=f[:,1])&(f[:,1]!=f[:,2])&(f[:,2]!=f[:,0])
    flipped = distinct(trial)&(np.sum(cross(t)*cross(trial),axis=1)<=0)
    if flipped.any():
      bad = t[flipped]
      fixed[bad[mapping[bad]!=bad]] = True
      mapping[bad] = bad
      trial = mapping[t]
      if np.any(distinct(trial)&(np.sum(cross(t)*cross(trial),axis=1)<0)):
        continue
    trial = trial[distinct(trial)]
    if not len(trial):
      break
    t = trial
  used,indices = np.unique(t.ravel(),return_inverse=True)
  node.vertices = vertices[used].copy()
  node.indices = indices.astype(np.uint16)
  node.bounding_sphere = kn5.bounding_sphere(node.vertices['pos'])


def lod(model,ratio):
  if not 0<ratio<1:
    raise ValueError('Choose a percentage between 1 and 99.')
  out = copy.deepcopy(model)
  for n,_,_ in out.meshes():
    simplify(n,ratio)
  return out


def lod_config(raw,files,distances):
  text,encoding = effects.decode(raw)
  if len({s.casefold() for s in files})!=len(files) or any(
          not s.lower().endswith('.kn5') or s.lower()=='collider.kn5' or ';' in s for s in files):
    raise ValueError('Use distinct model filenames, separate from collider.kn5.')
  if len(files)!=len(distances) or any(a>=b for a,b in zip([0]+distances,distances)):
    raise ValueError('LOD distances must increase.')
  lines = []
  skip = False
  for line in text.splitlines():
    if line.lstrip().startswith('['):
      skip = bool(re.match(r'^\s*\[LOD_\d+\]',line,re.I))
    if not skip:
      lines.append(line)
  for i,name in enumerate(files):
    if Path(name).name!=name or '\n' in name or '\r' in name:
      raise ValueError('Invalid LOD filename.')
    lines.extend(['',f'[LOD_{i}]',f'FILE={name}',f'IN={distances[i-1] if i else 0}',f'OUT={distances[i]}'])
  return (('\r\n' if '\r\n' in text else '\n').join(lines).strip()+'\n').encode(encoding)


def build_lods(folder,model,files,distances,ratios,expected):
  if local(folder,'data.acd').exists():
    raise ValueError('Unpack data.acd before editing lods.ini.')
  if not local(folder,files[0]).is_file() or len(files)!=len(ratios)+1:
    raise ValueError('Save the main model first.')
  ini = 'data/lods.ini'
  config = lod_config(effects.read(local(folder,ini)),files,distances)
  counts = []
  def writer(ratio):
    def write(out):
      reduced = lod(model,ratio)
      counts.append(sum(len(n.indices)//3 for n,_,_ in reduced.meshes()))
      kn5.write_stream(reduced,out)
    return write
  changes = {name:writer(r) for name,r in zip(files[1:],ratios)}
  changes[ini] = config
  backup = commit(folder,changes,expected)
  return counts,backup


def collider(lo,hi,taper):
  """A convex tapered box marked as custom so normal export repairs preserve it."""
  lo,hi = np.asarray(lo),np.asarray(hi)
  if (hi-lo<=.001).any() or not 0<=taper<.5:
    raise ValueError('Invalid collider dimensions.')
  model = kn5.read(carbase.collider_kn5(lo,hi))
  n = model.meshes()[0][0]
  n.name = 'SDK custom hull'
  p = n.vertices['pos']
  center = (hi+lo)/2
  top = p[:,1]>center[1]
  for axis in (0,2):
    p[top,axis] = center[axis]+(p[top,axis]-center[axis])*(1-2*taper)
  for i in range(0,len(p),4):
    a,b,c = p[i:i+3]
    direction = np.cross(c-a,b-a)
    n.vertices['normal'][i:i+4] = direction/np.linalg.norm(direction)
  n.vertices['tangent'] = convert.compute_tangents(p,n.vertices['normal'],n.vertices['uv'],n.indices)
  n.bounding_sphere = kn5.bounding_sphere(p)
  return model
