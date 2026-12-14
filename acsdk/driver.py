"""The driver in a car: where the game puts it, and moving it.

Files involved (car folder):

  data/driver3d.ini       [MODEL] NAME = content/driver/<NAME>.kn5 (skinned),
                          [STEER_ANIMATION] NAME = animations/<file>.ksanim
  driver_base_pos.knh     the driver's skeleton for this car: a tree of
                          (name, 4x4 local matrix) like kn5 nodes
  animations/*.ksanim     keyframes per node. The steer animation also holds
                          DRIVER:DRIVER, the root of the driver, so in the game
                          the root comes from the animation, not from the knh.

Moving the driver = adding the same offset (car model space, metres) to the
DRIVER:DRIVER translation in the knh and in every animation that keys it.
The hands move with the body; the steering wheel does not.

Matrices use the kn5 row-vector convention (p_world = p @ M, translation in
row 3). ksanim v2 frames are quaternion (x, y, z, w), translation, scale.
"""

from __future__ import annotations

import os
import struct
from dataclasses import dataclass, field

import numpy as np

ROOT = 'DRIVER:DRIVER'
KNH = 'driver_base_pos.knh'


# ---------------------------------------------------------------------------
# KNH
# ---------------------------------------------------------------------------

@dataclass
class KnhNode:
  name: str
  matrix: np.ndarray
  children: list = field(default_factory=list)

  def walk(self, parent=None):
    parent = np.identity(4) if parent is None else parent
    world = self.matrix.astype(np.float64) @ parent
    yield self, world, parent
    for c in self.children:
      yield from c.walk(world)


def _string(data, p):
  n = struct.unpack_from('<i', data, p)[0]
  return data[p + 4:p + 4 + n].decode('latin-1'), p + 4 + n


def read_knh(data: bytes) -> KnhNode:
  def node(p):
    name, p = _string(data, p)
    m = np.array(struct.unpack_from('<16f', data, p), np.float32).reshape(4, 4)
    p += 64
    count = struct.unpack_from('<i', data, p)[0]
    p += 4
    n = KnhNode(name, m)
    for _ in range(count):
      child, p = node(p)
      n.children.append(child)
    return n, p
  root, end = node(0)
  if end != len(data):
    raise ValueError(f'KNH: {len(data) - end} unexpected bytes at the end')
  return root


def write_knh(root: KnhNode) -> bytes:
  out = bytearray()

  def node(n):
    name = n.name.encode('latin-1')
    out.extend(struct.pack('<i', len(name)) + name)
    out.extend(np.asarray(n.matrix, '<f4').reshape(16).tobytes())
    out.extend(struct.pack('<i', len(n.children)))
    for c in n.children:
      node(c)
  node(root)
  return bytes(out)


# ---------------------------------------------------------------------------
# KSANIM
# ---------------------------------------------------------------------------

@dataclass
class AnimTrack:
  name: str
  frames: np.ndarray        # v1: (k, 16) matrices; v2: (k, 10) q, t, s


@dataclass
class KsAnim:
  version: int
  tracks: list

  def track(self, name):
    return next((t for t in self.tracks if t.name == name), None)

  def local(self, name, frame):
    """4x4 local matrix of a track at a frame (clamped), or None."""
    t = self.track(name)
    if t is None or not len(t.frames):
      return None
    f = t.frames[min(max(int(frame), 0), len(t.frames) - 1)].astype(np.float64)
    if self.version == 1:
      return f.reshape(4, 4)
    return trs_matrix(f[0:4], f[4:7], f[7:10])

  @property
  def frame_count(self):
    return max((len(t.frames) for t in self.tracks), default=0)


def read_ksanim(data: bytes) -> KsAnim:
  version, count = struct.unpack_from('<ii', data, 0)
  if version not in (1, 2):
    raise ValueError(f'ksanim version {version} is not supported')
  width = 16 if version == 1 else 10
  p = 8
  tracks = []
  for _ in range(count):
    name, p = _string(data, p)
    k = struct.unpack_from('<i', data, p)[0]
    p += 4
    frames = np.frombuffer(data, '<f4', k * width, p).reshape(k, width).copy()
    p += 4 * width * k
    tracks.append(AnimTrack(name, frames))
  if p != len(data):
    raise ValueError(f'ksanim: {len(data) - p} unexpected bytes at the end')
  return KsAnim(version, tracks)


def write_ksanim(anim: KsAnim) -> bytes:
  out = bytearray(struct.pack('<ii', anim.version, len(anim.tracks)))
  for t in anim.tracks:
    name = t.name.encode('latin-1')
    out.extend(struct.pack('<i', len(name)) + name)
    out.extend(struct.pack('<i', len(t.frames)))
    out.extend(np.asarray(t.frames, '<f4').tobytes())
  return bytes(out)


def trs_matrix(q, t, s=(1, 1, 1)):
  x, y, z, w = (float(v) for v in q)
  n = x * x + y * y + z * z + w * w
  if n > 0:
    k = 1 / np.sqrt(n)
    x, y, z, w = x * k, y * k, z * k, w * k
  col = np.array([
    [1 - 2 * (y * y + z * z), 2 * (x * y - z * w), 2 * (x * z + y * w)],
    [2 * (x * y + z * w), 1 - 2 * (x * x + z * z), 2 * (y * z - x * w)],
    [2 * (x * z - y * w), 2 * (y * z + x * w), 1 - 2 * (x * x + y * y)]])
  m = np.identity(4)
  m[:3, :3] = col.T * np.asarray(s, np.float64)[:, None]
  m[3, :3] = t
  return m


# ---------------------------------------------------------------------------
# The driver of a car folder
# ---------------------------------------------------------------------------

def _read_ini(path):
  from .acdata import IniDoc
  return IniDoc.load(path) if os.path.isfile(path) else None


@dataclass
class CarDriver:
  folder: str
  model_name: str = ''
  knh: KnhNode | None = None
  anims: dict = field(default_factory=dict)      # file name -> KsAnim
  steer: str = ''                                # file name of the steer anim
  problems: list = field(default_factory=list)

  @classmethod
  def load(cls, folder):
    d = cls(folder)
    ini = _read_ini(os.path.join(folder, 'data', 'driver3d.ini'))
    if ini is None:
      d.problems.append('data/driver3d.ini is missing: the car has no driver.')
    else:
      d.model_name = (ini.get('MODEL', 'NAME') or '').strip()
      d.steer = (ini.get('STEER_ANIMATION', 'NAME') or '').strip()
    path = os.path.join(folder, KNH)
    if os.path.isfile(path):
      with open(path, 'rb') as fp:
        d.knh = read_knh(fp.read())
    else:
      d.problems.append(f'{KNH} is missing.')
    adir = os.path.join(folder, 'animations')
    if os.path.isdir(adir):
      for name in sorted(os.listdir(adir)):
        if not name.lower().endswith('.ksanim'):
          continue
        try:
          with open(os.path.join(adir, name), 'rb') as fp:
            anim = read_ksanim(fp.read())
        except (OSError, ValueError, struct.error) as exc:
          d.problems.append(f'animations/{name}: {exc}')
          continue
        if any(t.name.startswith('DRIVER:') for t in anim.tracks):
          d.anims[name] = anim
    if d.steer and d.steer not in d.anims and \
        not os.path.isfile(os.path.join(adir, d.steer)):
      d.problems.append(f'animations/{d.steer} is missing (driver3d.ini).')
    return d

  @property
  def ok(self):
    return self.knh is not None

  def steer_anim(self):
    return self.anims.get(self.steer) or next(iter(self.anims.values()), None)

  def _knh_parent_world(self):
    """World matrix of DRIVER:DRIVER's parent in the knh."""
    for n, _w, parent in self.knh.walk():
      if n.name == ROOT:
        return parent
    return np.identity(4)

  def position(self):
    """Where the game puts the driver's root (car model space)."""
    anim = self.steer_anim()
    local = anim.local(ROOT, anim.frame_count // 2) if anim else None
    if local is None and self.knh is not None:
      local = next((n.matrix.astype(np.float64) for n, _w, _p in self.knh.walk()
                    if n.name == ROOT), None)
    if local is None:
      return None
    world = local @ self._knh_parent_world() if self.knh else local
    return world[3, :3].copy()

  def move(self, delta):
    """Adds `delta` (car model space, metres) to the driver's root in the
    knh and in every animation that keys it."""
    delta = np.asarray(delta, np.float64)
    parent = self._knh_parent_world() if self.knh else np.identity(4)
    local_delta = delta @ np.linalg.inv(parent[:3, :3])
    if self.knh is not None:
      for n, _w, _p in self.knh.walk():
        if n.name == ROOT:
          m = n.matrix.astype(np.float64)
          m[3, :3] += local_delta
          n.matrix = m.astype(np.float32)
    for anim in self.anims.values():
      t = anim.track(ROOT)
      if t is None:
        continue
      f = t.frames.astype(np.float64)
      if anim.version == 1:
        f[:, 12:15] += local_delta
      else:
        f[:, 4:7] += local_delta
      t.frames = f.astype(np.float32)

  def moved(self, delta):
    """A copy moved by `delta` (for previews); this one is unchanged."""
    import copy
    out = copy.deepcopy(self)
    out.move(delta)
    return out

  def save(self):
    """Writes the knh and the animations; keeps a .bak of each once."""
    import shutil
    written = []

    def put(path, data):
      if os.path.isfile(path) and not os.path.exists(path + '.bak'):
        shutil.copy2(path, path + '.bak')
      tmp = path + '.tmp'
      with open(tmp, 'wb') as fp:
        fp.write(data)
      os.replace(tmp, path)
      written.append(os.path.relpath(path, self.folder))
    if self.knh is not None:
      put(os.path.join(self.folder, KNH), write_knh(self.knh))
    for name, anim in self.anims.items():
      if anim.track(ROOT) is not None:
        put(os.path.join(self.folder, 'animations', name), write_ksanim(anim))
    return written

  # Pose and skinning ------------------------------------------------------
  def pose(self, driver_model, frame=None):
    """name -> world matrix of every node of the driver model, as the game
    poses it: model matrices, replaced by the knh, replaced by the steer
    animation at `frame` (default: the middle, wheel straight)."""
    from . import kn5
    knh = {}
    if self.knh is not None:
      for n, _w, _p in self.knh.walk():
        knh[n.name] = n.matrix.astype(np.float64)
    anim = self.steer_anim()
    if anim is not None and frame is None:
      frame = anim.frame_count // 2
    world = {}

    def rec(node, parent):
      local = anim.local(node.name, frame) if anim is not None else None
      if local is None:
        local = knh.get(node.name)
      if local is None:
        local = node.matrix.astype(np.float64) \
          if node.kind == kn5.NODE and node.matrix is not None else np.identity(4)
      w = local @ parent if node.kind == kn5.NODE else parent
      world.setdefault(node.name, w)
      for c in node.children:
        rec(c, w)
    rec(driver_model.root, self._wrapper_world())
    return world

  def _wrapper_world(self):
    """The knh nodes above the driver model's own root (identity in every
    file seen, but applied in case they are not)."""
    if self.knh is None:
      return np.identity(4)
    w = np.identity(4)
    for n, _w, _p in self.knh.walk():
      if n.name.startswith(('DRIVER:',)) or n.name.startswith('FBX'):
        break
      w = n.matrix.astype(np.float64) @ w
    return w


def skinned_positions(mesh, world):
  """Vertex positions and normals of a skinned kn5 mesh posed with `world`
  (name -> world matrix). Bones without a pose keep their bind pose."""
  v = mesh.vertices
  pos = np.c_[v['pos'].astype(np.float64), np.ones(len(v))]
  nrm = v['normal'].astype(np.float64)
  tan = v['tangent'].astype(np.float64)
  out_p = np.zeros((len(v), 3))
  out_n = np.zeros((len(v), 3))
  out_t = np.zeros((len(v), 3))
  idx = v['bones'].astype(np.int64)
  wts = v['weights'].astype(np.float64)
  for b, bone in enumerate(mesh.bones):
    inv_bind = np.asarray(bone.matrix, np.float64)
    pose = world.get(bone.name)
    skin = inv_bind @ pose if pose is not None else np.identity(4)
    for k in range(4):
      sel = idx[:, k] == b
      if not sel.any():
        continue
      w = wts[sel, k:k + 1]
      out_p[sel] += w * (pos[sel] @ skin)[:, :3]
      out_n[sel] += w * (nrm[sel] @ skin[:3, :3])
      out_t[sel] += w * (tan[sel] @ skin[:3, :3])
  total = wts.sum(axis=1, keepdims=True)
  out_p = np.where(total > 1e-6, out_p / np.maximum(total, 1e-6), pos[:, :3])
  lens = np.linalg.norm(out_n, axis=1, keepdims=True)
  out_n = np.where(lens > 1e-9, out_n / np.maximum(lens, 1e-9), nrm)
  lens = np.linalg.norm(out_t, axis=1, keepdims=True)
  out_t = np.where(lens > 1e-9, out_t / np.maximum(lens, 1e-9), tan)
  return out_p.astype(np.float32), out_n.astype(np.float32), out_t.astype(np.float32)


def posed_driver(driver_model, car_driver, frame=None):
  """[(mesh node, positions, normals, tangents)] of the driver in car model
  space."""
  from . import kn5
  world = car_driver.pose(driver_model, frame)
  out = []
  for n, _w, _p in driver_model.root.walk():
    if not n.is_mesh or n.vertices is None or not len(n.vertices):
      continue
    if n.kind == kn5.SKINNED_MESH and n.bones:
      p, nr, tg = skinned_positions(n, world)
    else:
      # Rigid mesh: follows its parent node's posed world matrix.
      parent = _parent_name(driver_model.root, n)
      w = world.get(parent, np.identity(4))
      p = (n.vertices['pos'].astype(np.float64) @ w[:3, :3] + w[3, :3]).astype(np.float32)
      nr = (n.vertices['normal'].astype(np.float64) @ w[:3, :3]).astype(np.float32)
      tg = (n.vertices['tangent'].astype(np.float64) @ w[:3, :3]).astype(np.float32)
    out.append((n, p, nr, tg))
  return out


def _parent_name(root, target):
  stack = [(root, None)]
  while stack:
    n, parent = stack.pop()
    if n is target:
      return parent
    for c in n.children:
      stack.append((c, n.name))
  return None


def find_driver_model(ac_dir, name):
  """content/driver/<name>.kn5, falling back to driver.kn5 as the game does
  when the named model is missing. Returns (path, used_fallback)."""
  if not ac_dir:
    return None, False
  folder = os.path.join(ac_dir, 'content', 'driver')
  for n in ([name] if name else []) + ['driver']:
    p = os.path.join(folder, n + '.kn5')
    if os.path.isfile(p):
      return p, n != name
  return None, False
