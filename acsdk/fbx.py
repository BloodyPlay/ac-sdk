"""FBX reader: binary (6.1 to 7.x) and ASCII (7.x) files.

`load(path)` returns a `Scene` with models (hierarchy, local transforms),
triangulated meshes split by material slot, materials and textures, all
converted to Assetto Corsa space: metres, +Y up, right-handed.

Transform maths follow the FBX SDK documentation:
  World = ParentWorld * T * Roff * Rp * Rpre * R * Rpost^-1 * Rp^-1
          * Soff * Sp * S * Sp^-1
  Geometry is additionally transformed by the "geometric" T * R * S,
  which is not inherited by children.
"""

from __future__ import annotations

import math
import hashlib
from pathlib import Path
import os
import re
import struct
import zlib
from dataclasses import dataclass, field

import numpy as np


class FBXError(Exception):
  pass


# ---------------------------------------------------------------------------
# Low-level node tree
# ---------------------------------------------------------------------------

class FBXNode:
  __slots__ = ('name', 'props', 'children')

  def __init__(self, name, props=None, children=None):
    self.name = name
    self.props = props if props is not None else []
    self.children = children if children is not None else []

  def find(self, name):
    for c in self.children:
      if c.name == name:
        return c
    return None

  def find_all(self, name):
    return [c for c in self.children if c.name == name]

  def value(self, name, default=None):
    c = self.find(name)
    if c is None or not c.props:
      return default
    return c.props[0]

  def __repr__(self):
    return f'<FBXNode {self.name} props={len(self.props)} children={len(self.children)}>'


_ARRAY_TYPES = {
  ord('f'): '<f4', ord('d'): '<f8', ord('l'): '<i8', ord('i'): '<i4',
  ord('b'): '<u1', ord('c'): '<u1',
}


def _parse_binary(data: bytes) -> FBXNode:
  version = struct.unpack_from('<I', data, 23)[0]
  wide = version >= 7500
  head = struct.Struct('<QQQB' if wide else '<IIIB')
  null_len = head.size
  pos = 27
  root = FBXNode('')

  def read_props(p, count):
    props = []
    for _ in range(count):
      t = data[p]
      p += 1
      if t == ord('Y'):
        props.append(struct.unpack_from('<h', data, p)[0]); p += 2
      elif t == ord('C'):
        props.append(bool(data[p])); p += 1
      elif t == ord('I'):
        props.append(struct.unpack_from('<i', data, p)[0]); p += 4
      elif t == ord('F'):
        props.append(struct.unpack_from('<f', data, p)[0]); p += 4
      elif t == ord('D'):
        props.append(struct.unpack_from('<d', data, p)[0]); p += 8
      elif t == ord('L'):
        props.append(struct.unpack_from('<q', data, p)[0]); p += 8
      elif t in _ARRAY_TYPES:
        n, enc, clen = struct.unpack_from('<III', data, p)
        p += 12
        raw = data[p:p + clen]
        p += clen
        if enc == 1:
          raw = zlib.decompress(raw)
        props.append(np.frombuffer(raw, _ARRAY_TYPES[t], n))
      elif t in (ord('S'), ord('R')):
        n = struct.unpack_from('<I', data, p)[0]
        p += 4
        raw = data[p:p + n]
        p += n
        if t == ord('S'):
          props.append(raw.decode('utf-8', 'replace'))
        else:
          props.append(bytes(raw))
      else:
        raise FBXError('Damaged or unsupported binary FBX file '
                       f'(unknown property type {chr(t)!r}).')
    return props, p

  def read_node(p):
    end, nprops, plen, nlen = head.unpack_from(data, p)
    if end == 0:
      return None, p + null_len
    p += head.size
    name = data[p:p + nlen].decode('ascii', 'replace')
    p += nlen
    props, p2 = read_props(p, nprops)
    p = p + plen
    node = FBXNode(name, props)
    while p < end:
      child, p = read_node(p)
      if child is None:
        break
      node.children.append(child)
    return node, end

  while pos < len(data) - null_len:
    node, pos = read_node(pos)
    if node is None:
      break
    root.children.append(node)
  return root


_ASCII_TOKEN = re.compile(
  r'\s*(?:;[^\n]*\n?|"((?:[^"\\]|\\.)*)"|([A-Za-z_][\w|]*\s*:)'
  r'|(\*\d+)|([-+]?(?:\d+\.?\d*|\.\d+)(?:[eE][-+]?\d+)?)|([{},])'
  r'|([A-Za-z_][\w.]*))', re.S)


def _parse_ascii(text: str) -> FBXNode:
  root = FBXNode('')
  stack = [root]
  current = None   # node whose properties are being read
  for m in _ASCII_TOKEN.finditer(text):
    string, key, count, number, punct, word = m.groups()
    if key is not None:
      name = key[:-1].strip()
      current = FBXNode(name)
      stack[-1].children.append(current)
    elif string is not None:
      if current is not None:
        current.props.append(string)
    elif number is not None:
      if current is not None:
        v = float(number) if any(c in number for c in '.eE') else int(number)
        current.props.append(v)
    elif word is not None:
      if current is not None:
        current.props.append(word)
    elif punct == '{':
      if current is None:
        current = FBXNode('')
        stack[-1].children.append(current)
      stack.append(current)
      current = None
    elif punct == '}':
      node = stack.pop() if len(stack) > 1 else root
      # Convert "a: ..." array children into numpy arrays
      a = node.find('a')
      if a is not None and len(node.children) == 1:
        node.props.append(np.array(a.props, dtype=np.float64))
        node.children = []
      current = None
  return root


def parse(path) -> FBXNode:
  with open(path, 'rb') as fp:
    data = fp.read()
  if data.startswith(b'Kaydara FBX Binary'):
    try:
      return _parse_binary(data)
    except FBXError:
      raise
    except Exception as exc:
      raise FBXError(f'Damaged or unsupported binary FBX file ({exc}).')
  text = data.decode('utf-8', 'replace')
  if 'FBXHeaderExtension' not in text[:4096] and 'Objects' not in text:
    raise FBXError('Not an FBX file.')
  if re.search(r'FBXVersion:\s*6', text[:4096]):
    raise FBXError('ASCII FBX 6.x is not supported. Export as FBX 2013 or '
                   'newer (binary is best).')
  return _parse_ascii(text)


# ---------------------------------------------------------------------------
# Scene
# ---------------------------------------------------------------------------

@dataclass
class SceneTexture:
  name: str            # file basename, used as the KN5 texture name
  path: str | None     # resolved file on disk, if any
  data: bytes | None   # embedded content, if any


@dataclass
class SceneMaterial:
  name: str
  diffuse_color: tuple = (0.8, 0.8, 0.8)
  opacity: float = 1.0
  textures: dict = field(default_factory=dict)   # role -> SceneTexture
  specular: float = 0.5        # specular strength 0..1
  shininess: float = 20.0      # Phong exponent (Blender: from roughness)
  metallic: float = 0.0        # FBX ReflectionFactor (Blender: metallic)
  emissive: tuple = (0.0, 0.0, 0.0)   # colour * strength
  blender: bool = False
  roughness: float | None = None
  transmission: float = 0.
  strength: float = 1.
  ao_factor: float = 1.
  coat: float = 0.
  coat_roughness: float = .1
  emission_strength: float = 0.
  channels: dict = field(default_factory=dict)
  uv_transform: tuple | None = None


@dataclass
class SceneMesh:
  """Triangles of one model, for one material slot (node-local space)."""
  material: SceneMaterial | None
  positions: np.ndarray
  normals: np.ndarray
  uvs: np.ndarray
  indices: np.ndarray       # uint32 triangles


@dataclass
class SceneObject:
  name: str
  kind: str                         # 'Mesh', 'Null', 'LimbNode', ...
  matrix: np.ndarray                # local, row vectors, AC space
  children: list = field(default_factory=list)
  meshes: list = field(default_factory=list)   # SceneMesh per material
  visible: bool = True


@dataclass
class Scene:
  path: str
  roots: list
  materials: list
  textures: list
  unit_scale: float          # metres per file unit (after overrides)
  up_axis: str               # as detected, e.g. '+Y'
  warnings: list = field(default_factory=list)

  def walk(self):
    def rec(o, depth):
      yield o, depth
      for c in o.children:
        yield from rec(c, depth + 1)
    for r in self.roots:
      yield from rec(r, 0)


def _props70(node):
  out = {}
  p70 = node.find('Properties70') or node.find('Properties60')
  if p70 is None:
    return out
  for p in p70.children:
    if p.props and isinstance(p.props[0], str):
      vals = p.props[4:] if p.name == 'P' else p.props[3:]
      out[p.props[0]] = vals[0] if len(vals) == 1 else tuple(vals)
  return out


def _split_name(raw):
  """Object name and class from 'Name\\x00\\x01Class' or 'Class::Name'."""
  if '\x00\x01' in raw:
    name, cls = raw.split('\x00\x01', 1)
    return name, cls
  if '::' in raw:
    cls, name = raw.split('::', 1)
    return name, cls
  return raw, ''


def _vec(props, key, default):
  v = props.get(key)
  if v is None:
    return np.array(default, dtype=np.float64)
  return np.array([float(x) for x in v], dtype=np.float64)


def _rot(deg, order=0):
  """Euler rotation (degrees) to a 4x4 column-vector matrix."""
  x, y, z = (math.radians(a) for a in deg)
  cx, sx, cy, sy, cz, sz = (math.cos(x), math.sin(x), math.cos(y),
                            math.sin(y), math.cos(z), math.sin(z))
  rx = np.array([[1, 0, 0], [0, cx, -sx], [0, sx, cx]])
  ry = np.array([[cy, 0, sy], [0, 1, 0], [-sy, 0, cy]])
  rz = np.array([[cz, -sz, 0], [sz, cz, 0], [0, 0, 1]])
  seq = {0: (rx, ry, rz), 1: (rx, rz, ry), 2: (ry, rz, rx),
         3: (ry, rx, rz), 4: (rz, rx, ry), 5: (rz, ry, rx)}.get(order,
                                                                  (rx, ry, rz))
  m3 = seq[2] @ seq[1] @ seq[0]   # first rotation applied first
  m = np.identity(4)
  m[:3, :3] = m3
  return m


def _tr(v):
  m = np.identity(4)
  m[:3, 3] = v
  return m


def _sc(v):
  return np.diag([v[0], v[1], v[2], 1.0])


def _local_matrix(props):
  """FBX local transform (column vectors)."""
  order = int(props.get('RotationOrder', 0) or 0)
  t = _vec(props, 'Lcl Translation', (0, 0, 0))
  r = _vec(props, 'Lcl Rotation', (0, 0, 0))
  s = _vec(props, 'Lcl Scaling', (1, 1, 1))
  roff = _vec(props, 'RotationOffset', (0, 0, 0))
  rp = _vec(props, 'RotationPivot', (0, 0, 0))
  soff = _vec(props, 'ScalingOffset', (0, 0, 0))
  sp = _vec(props, 'ScalingPivot', (0, 0, 0))
  pre = _vec(props, 'PreRotation', (0, 0, 0))
  post = _vec(props, 'PostRotation', (0, 0, 0))
  return (_tr(t) @ _tr(roff) @ _tr(rp) @ _rot(pre) @ _rot(r, order)
          @ np.linalg.inv(_rot(post)) @ _tr(-rp) @ _tr(soff) @ _tr(sp)
          @ _sc(s) @ _tr(-sp))


def _geometric_matrix(props):
  t = _vec(props, 'GeometricTranslation', (0, 0, 0))
  r = _vec(props, 'GeometricRotation', (0, 0, 0))
  s = _vec(props, 'GeometricScaling', (1, 1, 1))
  return _tr(t) @ _rot(r) @ _sc(s)


def _axis_basis(settings, force_up=None):
  """Matrix taking file axes to AC axes (X right, Y up, right-handed)."""
  up = int(settings.get('UpAxis', 1))
  up_sign = int(settings.get('UpAxisSign', 1))
  front = int(settings.get('FrontAxis', 2))
  front_sign = int(settings.get('FrontAxisSign', 1))
  coord = int(settings.get('CoordAxis', 0))
  coord_sign = int(settings.get('CoordAxisSign', 1))
  if force_up == 'Y':
    up, up_sign, front, front_sign, coord, coord_sign = 1, 1, 2, 1, 0, 1
  elif force_up == 'Z':
    up, up_sign, front, front_sign, coord, coord_sign = 2, 1, 1, -1, 0, 1
  if len({up, front, coord}) != 3:
    up, up_sign, front, front_sign, coord, coord_sign = 1, 1, 2, 1, 0, 1
  # Columns: where the file's X, Y, Z go
  src = np.zeros((3, 3))
  src[:, coord] = [coord_sign, 0, 0]
  src[:, up] = [0, up_sign, 0]
  src[:, front] = [0, 0, front_sign]
  # In FBX "front" is the parity axis; AC is right-handed with +Z towards
  # the viewer, so keep the file's handedness: if the result is mirrored,
  # flip Z (front) so the scene is not mirrored.
  if np.linalg.det(src) < 0:
    src[2, :] *= -1
  m = np.identity(4)
  m[:3, :3] = src
  axis_name = f"{'+' if up_sign > 0 else '-'}{'XYZ'[up]}"
  return m, axis_name


def _layer(geom, name, field_name, index_name, n_cp, poly_starts,
           cp_idx, n_corners, width):
  """Returns per-corner values (n_corners, width) or None."""
  el = geom.find(name)
  if el is None:
    return None
  vals = el.value(field_name)
  if vals is None:
    return None
  vals = np.asarray(vals, dtype=np.float64).reshape(-1, width)
  mapping = el.value('MappingInformationType', 'ByPolygonVertex')
  ref = el.value('ReferenceInformationType', 'Direct')
  if ref in ('IndexToDirect', 'Index'):
    idx = el.value(index_name)
    if idx is not None:
      idx = np.asarray(idx, dtype=np.int64)
      idx = np.clip(idx, 0, max(len(vals) - 1, 0))
      vals = vals[idx]
  if mapping in ('ByPolygonVertex',):
    if len(vals) < n_corners:
      return None
    return vals[:n_corners]
  if mapping in ('ByVertice', 'ByVertex', 'ByControlPoint'):
    if len(vals) < n_cp:
      return None
    return vals[cp_idx]
  if mapping == 'ByPolygon':
    counts = np.diff(np.append(poly_starts, n_corners))
    return np.repeat(vals[:len(poly_starts)], counts, axis=0)
  if mapping == 'AllSame':
    return np.repeat(vals[:1], n_corners, axis=0)
  return None


def _build_geometry(geom, geo_matrix, basis, scale):
  """Returns list of (slot, positions, normals, uvs, indices) in AC space."""
  verts = geom.value('Vertices')
  pvi = geom.value('PolygonVertexIndex')
  if verts is None or pvi is None:
    return []
  cps = np.asarray(verts, dtype=np.float64).reshape(-1, 3)
  pvi = np.asarray(pvi, dtype=np.int64)
  if not len(pvi):
    return []
  ends = pvi < 0
  cp_idx = np.where(ends, -pvi - 1, pvi)
  n_corners = len(cp_idx)
  end_pos = np.nonzero(ends)[0]
  poly_starts = np.concatenate([[0], end_pos[:-1] + 1]) if len(end_pos) else np.array([0])
  n_cp = len(cps)
  cp_idx = np.clip(cp_idx, 0, n_cp - 1)

  normals = _layer(geom, 'LayerElementNormal', 'Normals', 'NormalsIndex',
                   n_cp, poly_starts, cp_idx, n_corners, 3)
  uvs = _layer(geom, 'LayerElementUV', 'UV', 'UVIndex',
               n_cp, poly_starts, cp_idx, n_corners, 2)
  mats = None
  me = geom.find('LayerElementMaterial')
  if me is not None and me.value('Materials') is not None:
    mvals = np.asarray(me.value('Materials'), dtype=np.int64)
    if me.value('MappingInformationType') == 'ByPolygon' and \
        len(mvals) >= len(poly_starts):
      mats = mvals[:len(poly_starts)]
    elif len(mvals):
      mats = np.full(len(poly_starts), mvals[0])
  if mats is None:
    mats = np.zeros(len(poly_starts), dtype=np.int64)

  # Triangulate (fan)
  poly_ends = np.append(poly_starts[1:], n_corners)
  tri_corners = []
  tri_slot = []
  counts = poly_ends - poly_starts
  for k in range(3, int(counts.max()) + 1 if len(counts) else 3):
    sel = np.nonzero(counts >= k)[0]
    if not len(sel):
      break
    s = poly_starts[sel]
    tri_corners.append(np.stack([s, s + k - 2, s + k - 1], axis=1))
    tri_slot.append(mats[sel])
  if not tri_corners:
    return []
  tri_corners = np.concatenate(tri_corners)
  tri_slot = np.concatenate(tri_slot)

  # Transform to AC space: p' = basis * S * G * p
  full = basis @ np.diag([scale, scale, scale, 1.0]) @ geo_matrix
  pos_all = (np.c_[cps, np.ones(n_cp)] @ full.T)[:, :3]
  nmat = np.linalg.inv(full[:3, :3]).T
  flip = np.linalg.det(full[:3, :3]) < 0

  if normals is None:
    # Smooth normals per control point from the triangles
    acc = np.zeros((n_cp, 3))
    a, b, c = (cp_idx[tri_corners[:, i]] for i in range(3))
    fn = np.cross(cps[b] - cps[a], cps[c] - cps[a])
    for idx in (a, b, c):
      np.add.at(acc, idx, fn)
    normals = acc[cp_idx]
  n_all = normals @ nmat.T
  lens = np.linalg.norm(n_all, axis=1, keepdims=True)
  lens[lens == 0] = 1
  n_all = n_all / lens
  if uvs is None:
    uvs = np.zeros((n_corners, 2))
  uv_all = np.c_[uvs[:, 0], 1.0 - uvs[:, 1]]

  out = []
  for slot in np.unique(tri_slot):
    tris = tri_corners[tri_slot == slot]
    if flip:
      tris = tris[:, [0, 2, 1]]
    corners = tris.ravel()
    # Deduplicate identical corners
    key = np.c_[cp_idx[corners], np.round(n_all[corners], 5),
                np.round(uv_all[corners], 6)]
    _, first, inverse = np.unique(key, axis=0, return_index=True,
                                  return_inverse=True)
    uc = corners[first]
    out.append((
      int(slot),
      pos_all[cp_idx[uc]].astype(np.float32),
      n_all[uc].astype(np.float32),
      uv_all[uc].astype(np.float32),
      inverse.ravel().astype(np.uint32),
    ))
  return out


class TextureLibrary:
  """Resolve moved assets and keep distinct files with the same KN5 basename."""
  def __init__(self,path,extra=None):
    p = Path(path).absolute()
    self.base = p.parent
    self.stem = p.stem.lower()
    self.folders = [self.base/d for d in (p.stem+'.fbm','texture','textures','tex','Textures')]
    if extra:
      self.folders.insert(0,Path(extra))
    self.index = None
    self.same = {}
    self.sources = {}
    self.names = set()

  def resolve(self,name,*paths):
    for path in paths:
      if not path:
        continue
      path = str(path).replace('\\','/')
      if path.startswith('//'):
        continue
      p = self.base/path
      if p.is_file():
        return str(p)
    if (self.base/name).is_file():
      return str(self.base/name)
    if self.index is None:
      self.index = {}
      for folder in dict.fromkeys(self.folders):
        if not folder.is_dir():
          continue
        for root,dirs,files in os.walk(folder):
          dirs[:] = [d for d in dirs if not d.startswith(('.', 'sound_backup_sdk_', 'data_backup_sdk_'))
                     and not getattr(Path(root)/d,'is_junction',lambda:False)()]
          for file in files:
            self.index.setdefault(file.lower(),set()).add(Path(root)/file)
    hits = self.index.get(name.lower(),set())
    if len(hits)>1:
      for path in paths:
        if path:
          parts = str(path).replace('\\','/').lower().split('/')
          for length in range(len(parts),1,-1):
            exact = [p for p in hits if p.as_posix().lower().endswith('/'+'/'.join(parts[-length:]))]
            if len(exact)==1:
              return str(exact[0])
      # A versioned source can live beside several exports of the same model.
      matches = [p for p in hits if p.parent.suffix.lower()=='.fbm' and
                 (self.stem==p.parent.stem.lower() or self.stem.startswith(p.parent.stem.lower()+' '))]
      if len(matches)==1:
        return str(matches[0])
      # Copies in several export folders are safe when the bytes agree.
      key = name.lower()
      if key not in self.same:
        self.same[key] = None
        if len({p.stat().st_size for p in hits})==1:
          digests = set()
          for p in hits:
            with p.open('rb') as fp:
              digest = hashlib.sha256()
              for block in iter(lambda:fp.read(1024*1024),b''):
                digest.update(block)
              digests.add(digest.digest())
            if len(digests)>1:
              break
          if len(digests)==1:
            self.same[key] = str(min(hits))
      return self.same[key]
    return str(next(iter(hits))) if len(hits)==1 else None

  def texture(self,base,data,*paths):
    base = re.split(r'[\\/]',base)[-1] or 'image.png'
    resolved = None if data else self.resolve(base,*paths)
    key = (base.lower(),hashlib.sha256(data).digest() if data else
           os.path.normcase(os.path.abspath(resolved)) if resolved else tuple(paths))
    if key not in self.sources:
      stem,ext = os.path.splitext(base)
      name = base
      i = 1
      while name.lower() in self.names:
        i += 1
        name = f'{stem}_{i}{ext}'
      self.names.add(name.lower())
      self.sources[key] = SceneTexture(name,resolved,data)
    return self.sources[key]


def _texture_role(prop,blender):
  p = prop.lower().replace(' ','').replace('_','')
  if 'normal' in p or 'bump' in p:
    return 'normal'
  if 'transparent' in p or 'opacity' in p or p=='alpha' or (blender and 'transparency' in p):
    return 'alpha'
  if 'emiss' in p:
    return 'emissive'
  if blender:
    if 'rough' in p or 'shininess' in p:
      return 'roughness'
    if 'metal' in p or 'reflection' in p:
      return 'metallic'
    if 'specular' in p:
      return 'specular'
    if 'diffuse' not in p and 'basecolor' not in p and p:
      return None
  if 'specular' in p or 'reflection' in p or 'shininess' in p:
    return 'maps'
  return 'diffuse'


def _blender_uv(props):
  # Blender's FBX exporter stores reciprocal scales and negated rotations.
  translation = _vec(props,'Translation',(0.,0.,0.))
  x,y,_ = _vec(props,'Scaling',(1.,1.,1.))
  angle = -_vec(props,'Rotation',(0.,0.,0.))[2]
  c,s = math.cos(angle),math.sin(angle)
  x,y = x or 1.,y or 1.
  return (c/x,-s/y,s/x,c/y,translation[0],translation[1])


def load(path, force_up=None, scale_override=None, *, materials='auto', texture_dir=None) -> Scene:
  """Loads an FBX file. `force_up` may be 'Y' or 'Z' to override the
  file's axis settings; `scale_override` sets metres per file unit."""
  root = parse(path)
  header = root.find('FBXHeaderExtension')
  creator = root.value('Creator') or (header and header.value('Creator')) or ''
  blender = materials=='blender' or (materials=='auto' and 'blender' in str(creator).lower())
  objects = root.find('Objects')
  if objects is None:
    raise FBXError('The FBX file has no objects.')
  gs = root.find('GlobalSettings')
  settings = _props70(gs) if gs is not None else {}
  unit = float(settings.get('UnitScaleFactor', 1.0) or 1.0)
  scale = scale_override if scale_override else unit / 100.0
  basis, axis_name = _axis_basis(settings, force_up)

  by_id = {}
  for o in objects.children:
    if not o.props:
      continue
    oid = o.props[0]
    if isinstance(oid, float):
      oid = int(oid)
    by_id[oid] = o
  parent_of = {}
  children_of = {}
  op_links = {}   # child -> [(parent, prop)]
  conns = root.find('Connections')
  for c in (conns.children if conns is not None else []):
    if len(c.props) < 3:
      continue
    kind, child, parent = c.props[0], c.props[1], c.props[2]
    child = int(child) if isinstance(child, float) else child
    parent = int(parent) if isinstance(parent, float) else parent
    if kind == 'OO':
      children_of.setdefault(parent, []).append(child)
      parent_of.setdefault(child, []).append(parent)
    elif kind == 'OP' and len(c.props) > 3:
      op_links.setdefault(child, []).append((parent, c.props[3]))
      children_of.setdefault(parent, []).append(child)

  warnings = []

  # Textures
  textures = {}
  library = TextureLibrary(path,texture_dir)

  def texture_for(tid):
    if tid in textures:
      return textures[tid]
    node = by_id[tid]
    fname = node.value('FileName') or node.value('Filename') or ''
    rel = node.value('RelativeFilename') or ''
    data = None
    for vid in children_of.get(tid, []):
      v = by_id.get(vid)
      if v is not None and v.name == 'Video':
        cnode = v.find('Content')
        content = cnode.props if cnode is not None else []
        if content and isinstance(content[0], (bytes, bytearray)):
          if len(content[0]):
            data = bytes(content[0])
        elif content and all(isinstance(x, str) for x in content):
          import base64
          try:
            # Large files are split into separately encoded chunks
            data = b''.join(base64.b64decode(x) for x in content if x)
            data = data or None
          except Exception:
            data = None
        if not fname:
          fname = v.value('FileName') or v.value('Filename') or ''
        rel = rel or v.value('RelativeFilename') or ''
    base = re.split(r'[\\/]', fname or rel)[-1] or _split_name(node.props[1])[0]
    t = library.texture(base,data,rel,fname)
    textures[tid] = t
    return t

  # Materials
  materials = {}

  def material_for(mid):
    if mid in materials:
      return materials[mid]
    node = by_id[mid]
    name = _split_name(node.props[1])[0] if len(node.props) > 1 else str(mid)
    props = _props70(node)
    col = props.get('DiffuseColor') or props.get('Diffuse') or (0.8, 0.8, 0.8)
    try:
      col = tuple(float(x) for x in col[:3])
    except TypeError:
      col = (0.8, 0.8, 0.8)
    op = props.get('Opacity')
    tf = props.get('TransparencyFactor')
    opacity = float(op) if isinstance(op, (int, float)) else (
      1.0 - float(tf) if isinstance(tf, (int, float)) else 1.0)
    def num(key, default):
      v = props.get(key)
      return float(v) if isinstance(v, (int, float)) else default

    def rgb(key, default):
      v = props.get(key)
      try:
        return tuple(float(x) for x in v[:3])
      except (TypeError, ValueError):
        return default
    dfac = num('DiffuseFactor', 1.0)
    col = tuple(max(0.0, min(1.0, c * dfac)) for c in col)
    m = SceneMaterial(name or f'material_{len(materials)}', col, opacity)
    spec_col = rgb('SpecularColor', (1.0, 1.0, 1.0))
    m.specular = max(0.0, min(1.0, num('SpecularFactor', 0.5) *
                              sum(spec_col) / 3))
    m.shininess = max(0.0, num('ShininessExponent', num('Shininess', 20.0)))
    m.metallic = max(0.0, min(1.0, num('ReflectionFactor', 0.0)))
    efac = num('EmissiveFactor', 0.0)
    m.emissive = tuple(c * efac for c in rgb('EmissiveColor', (0, 0, 0)))
    if blender:
      m.blender = True
      m.specular = min(1.,max(0.,num('SpecularFactor',.5)))
      m.roughness = max(0.,1.-math.sqrt(m.shininess/100.))
      m.emission_strength = efac
      m.strength = num('BumpFactor',1.)
    transforms = set()
    for cid in children_of.get(mid, []):
      cn = by_id.get(cid)
      if cn is None or cn.name != 'Texture':
        continue
      links = [prop for parent,prop in op_links.get(cid,[]) if parent==mid]
      for prop in links or ['']:
        role = _texture_role(prop,blender)
        if role:
          m.textures.setdefault(role,texture_for(cid))
          if blender:
            transforms.add(_blender_uv(_props70(cn)))
    if len(transforms)==1:
      uv = transforms.pop()
      if uv!=(1.,0.,0.,1.,0.,0.):
        m.uv_transform = uv
    elif transforms:
      warnings.append(f'{m.name} · Different texture transforms need baking to one UV set.')
    materials[mid] = m
    return m

  # Models
  objects_out = {}

  def build_model(mid):
    node = by_id[mid]
    name, _ = _split_name(node.props[1]) if len(node.props) > 1 else (str(mid), '')
    kind = node.props[2] if len(node.props) > 2 and isinstance(node.props[2], str) else ''
    props = _props70(node)
    local = _local_matrix(props)
    # Convert to AC space: conjugate with basis and scale
    conv = basis @ np.diag([scale, scale, scale, 1.0])
    local_ac = conv @ local @ np.linalg.inv(conv)
    obj = SceneObject(name or f'object_{mid}', kind, local_ac.T.copy())
    vis = props.get('Visibility')
    if isinstance(vis, (int, float)) and vis == 0:
      obj.visible = False
    mat_ids = [c for c in children_of.get(mid, [])
               if c in by_id and by_id[c].name == 'Material']
    mats = [material_for(c) for c in mat_ids]
    geo = _geometric_matrix(props)
    for gid in children_of.get(mid, []):
      g = by_id.get(gid)
      if g is None or g.name != 'Geometry':
        continue
      if len(g.props) > 2 and g.props[2] not in ('Mesh', ''):
        continue
      # Geometry is in model space; convert it (with the geometric
      # transform) to AC space, without the model's own transform.
      parts = _build_geometry(g, geo, basis, scale)
      for slot, pos, nrm, uv, idx in parts:
        mat = mats[slot] if 0 <= slot < len(mats) else (mats[0] if mats else None)
        if mat is None:
          warnings.append(f'{obj.name}: no material assigned')
        obj.meshes.append(SceneMesh(mat, pos, nrm, uv, idx))
    objects_out[mid] = obj
    for cid in children_of.get(mid, []):
      c = by_id.get(cid)
      if c is not None and c.name == 'Model':
        obj.children.append(build_model(cid))
    return obj

  roots = []
  for oid, o in by_id.items():
    if o.name != 'Model':
      continue
    parents = parent_of.get(oid, [])
    if not any(p in by_id and by_id[p].name == 'Model' for p in parents):
      roots.append(build_model(oid))
  if not roots:
    raise FBXError('The FBX file contains no models.')
  return Scene(
    path=path, roots=roots,
    materials=list({id(m): m for m in materials.values()}.values()),
    textures=list(library.sources.values()), unit_scale=scale,
    up_axis=axis_name, warnings=warnings,
  )
