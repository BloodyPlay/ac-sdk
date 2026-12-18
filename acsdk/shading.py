"""Non-destructive per-triangle checks in KN5 world space."""
from dataclasses import dataclass

import numpy as np


INVALID, FLAT, NORMAL, REVERSED, UV = 1, 2, 4, 8, 16
CHECKS = (
  (INVALID, 'Invalid index or position', '#ff4759'),
  (FLAT, 'Zero-area triangle', '#ff66ca'),
  (NORMAL, 'Missing or invalid normal', '#ff9147'),
  (REVERSED, 'Normals oppose winding', '#bc83ff'),
  (UV, 'Collapsed or invalid UVs', '#ffdc54'),
)


@dataclass
class Report:
  flags: np.ndarray
  bounds: tuple
  uv_bounds: tuple
  spans: list
  face_ids: np.ndarray
  world: np.ndarray

  @property
  def count(self):
    return int(np.count_nonzero(self.flags))

  def counts(self):
    return [int(np.count_nonzero(self.flags & bit)) for bit,_,_ in CHECKS]


def bounds(values):
  finite = values[np.isfinite(values).all(axis=1)]
  if not len(finite):
    return None
  return finite.min(axis=0),finite.max(axis=0)


def inspect_mesh(node,world):
  v = node.vertices
  idx = node.indices.astype(np.int64)
  faces = idx[:len(idx)//3*3].reshape(-1,3)
  flags = np.full((len(idx)+2)//3,INVALID,dtype=np.uint8)
  vertices = np.zeros((len(v),11),dtype=np.float32)
  with np.errstate(invalid='ignore',over='ignore',divide='ignore'):
    rot = world[:3,:3]
    vertices[:,:3] = v['pos'] @ rot + world[3,:3]
    try:
      normal_matrix = np.linalg.inv(rot).T
    except np.linalg.LinAlgError:
      normal_matrix = np.zeros((3,3))
    n = v['normal'] @ normal_matrix
    lengths = np.linalg.norm(n,axis=1)
    bad = ~np.isfinite(lengths) | (lengths<1.e-10)
    n[bad] = 0.
    n[~bad] /= lengths[~bad,None]
    vertices[:,3:6] = n
    vertices[:,6:8] = v['uv']
    pos,uv = vertices[:,:3].astype(float),vertices[:,6:8].astype(float)
    valid = np.flatnonzero(((faces>=0)&(faces<len(v))).all(axis=1))
    valid = valid[np.isfinite(pos).all(axis=1)[faces[valid]].all(axis=1)]
    tris = faces[valid]
    a,b,c = tris.T
    p,q = pos[b]-pos[a],pos[c]-pos[a]
    geo = np.cross(p,q)
    area = np.linalg.norm(geo,axis=1)
    # Relative test to retain very small, well-shaped details.
    flat = area<=1.e-10*np.linalg.norm(p,axis=1)*np.linalg.norm(q,axis=1)
    bad_n = bad[tris].any(axis=1)
    opposite = (np.einsum('ij,ij->i',geo,n[tris].sum(axis=1)) < -1.e-5*area) & ~flat & ~bad_n
    s,t = uv[b]-uv[a],uv[c]-uv[a]
    det = s[:,0]*t[:,1]-s[:,1]*t[:,0]
    collapsed = ~np.isfinite(det) | (np.abs(det)<=1.e-10*np.linalg.norm(s,axis=1)*np.linalg.norm(t,axis=1))
    flags[valid] = flat*FLAT | bad_n*NORMAL | opposite*REVERSED | collapsed*UV
  # Group triangles by bit mask, retaining original face numbers in flags.
  masks = flags[valid]
  order = np.argsort(masks,kind='stable')
  spans = []
  offset = 0
  for mask,count in zip(*np.unique(masks,return_counts=True)):
    size = int(count)*3
    spans.append((int(mask),offset,size))
    offset += size
  vertices[~np.isfinite(vertices)] = 0
  return (Report(flags,bounds(pos),bounds(uv),spans,valid[order],world),vertices,
          tris[order].astype(np.uint32).ravel())
