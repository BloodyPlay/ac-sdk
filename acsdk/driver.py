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

import math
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
    from .cardata import CarData
    source = CarData(folder)
    ini = source.ini('driver3d.ini')
    if ini is None:
      d.problems.append(source.error or 'driver3d.ini is missing: the car has no driver.')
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


def posed_driver(driver_model, car_driver, frame=None, *, world=None):
  """[(mesh node, positions, normals, tangents)] of the driver in car model
  space."""
  from . import kn5
  if world is None:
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


# ---------------------------------------------------------------------------
# Hands on the steering wheel (two-bone IK over the steer animation)
# ---------------------------------------------------------------------------

ARM_CHAIN = {side: (f'DRIVER:RIG_Arm_{side}', f'DRIVER:RIG_ForeArm_{side}',
                    f'DRIVER:RIG_ForeArm_END_{side}', f'DRIVER:RIG_HAND_{side}')
             for side in 'LR'}


@dataclass
class Wheel:
  """The steering wheel as the animation turns it: centre, orientation
  (rows = local X across, Y up the wheel, Z the steering axis), the
  animation's lock (driver3d.ini [STEER_ANIMATION] LOCK, degrees each way)
  and the turning direction of the frames."""
  centre: np.ndarray
  axes: np.ndarray
  lock: float = 360.0
  sign: float = 1.0

  def angle(self, frame, frames):
    if frames <= 1:
      return 0.0
    return self.sign * math.radians(-self.lock + 2 * self.lock * frame / (frames - 1))

  def rotation(self, frame, frames):
    """Row-vector rotation of the wheel at `frame` relative to straight."""
    return _axis_rotation(self.axes[2], self.angle(frame, frames) -
                          self.angle((frames - 1) / 2, frames))


def _axis_rotation(axis, angle):
  a = np.asarray(axis, np.float64)
  a = a / (np.linalg.norm(a) or 1.0)
  x, y, z = a
  c, s = math.cos(angle), math.sin(angle)
  col = np.array([[c + x * x * (1 - c), x * y * (1 - c) - z * s, x * z * (1 - c) + y * s],
                  [y * x * (1 - c) + z * s, c + y * y * (1 - c), y * z * (1 - c) - x * s],
                  [z * x * (1 - c) - y * s, z * y * (1 - c) + x * s, c + z * z * (1 - c)]])
  return col.T


def _min_rotation(u, v):
  """Row-vector rotation taking direction u to direction v (shortest)."""
  u = np.asarray(u, np.float64) / (np.linalg.norm(u) or 1.0)
  v = np.asarray(v, np.float64) / (np.linalg.norm(v) or 1.0)
  axis = np.cross(u, v)
  s = np.linalg.norm(axis)
  c = float(np.clip(np.dot(u, v), -1.0, 1.0))
  if s < 1e-9:
    if c > 0:
      return np.identity(3)
    perp = np.cross(u, [1, 0, 0]) if abs(u[0]) < 0.9 else np.cross(u, [0, 1, 0])
    return _axis_rotation(perp, math.pi)
  return _axis_rotation(axis / s, math.atan2(s, c))


def _quaternion(rot):
  """(x, y, z, w) of a row-vector rotation matrix (inverse of trs_matrix)."""
  m = np.asarray(rot, np.float64).T            # column convention
  t = np.trace(m)
  if t > 0:
    s = math.sqrt(t + 1.0) * 2
    w, x = 0.25 * s, (m[2, 1] - m[1, 2]) / s
    y, z = (m[0, 2] - m[2, 0]) / s, (m[1, 0] - m[0, 1]) / s
  elif m[0, 0] > m[1, 1] and m[0, 0] > m[2, 2]:
    s = math.sqrt(1.0 + m[0, 0] - m[1, 1] - m[2, 2]) * 2
    w, x = (m[2, 1] - m[1, 2]) / s, 0.25 * s
    y, z = (m[0, 1] + m[1, 0]) / s, (m[0, 2] + m[2, 0]) / s
  elif m[1, 1] > m[2, 2]:
    s = math.sqrt(1.0 + m[1, 1] - m[0, 0] - m[2, 2]) * 2
    w, x = (m[0, 2] - m[2, 0]) / s, (m[0, 1] + m[1, 0]) / s
    y, z = 0.25 * s, (m[1, 2] + m[2, 1]) / s
  else:
    s = math.sqrt(1.0 + m[2, 2] - m[0, 0] - m[1, 1]) * 2
    w, x = (m[1, 0] - m[0, 1]) / s, (m[0, 2] + m[2, 0]) / s
    y, z = (m[1, 2] + m[2, 1]) / s, 0.25 * s
  q = np.array([x, y, z, w])
  return q / np.linalg.norm(q)


def _split(m):
  """Rotation (orthonormal rows), translation and per-row scale."""
  m = np.asarray(m, np.float64)
  scale = np.linalg.norm(m[:3, :3], axis=1)
  rot = m[:3, :3] / np.where(scale > 1e-12, scale, 1.0)[:, None]
  return rot, m[3, :3].copy(), scale


def wheel_of(car_model, driver_ini_lock=360.0):
  """Wheel from the car model's STEER_HR (None if it has none)."""
  for node, world, _p in car_model.root.walk():
    if node.name == 'STEER_HR':
      rot, pos, _s = _split(world)
      return Wheel(pos, rot, float(driver_ini_lock))
  return None


def steer_lock(folder):
  from .cardata import CarData
  ini = CarData(folder).ini('driver3d.ini')
  try:
    return float((ini.get('STEER_ANIMATION', 'LOCK') or '360').split(';')[0])
  except (AttributeError, ValueError):
    return 360.0


def turning_sign(car_driver, driver_model, wheel):
  """+1 or -1: which way the animation turns the hands about the steering
  axis as the frames go up (measured on the hands)."""
  anim = car_driver.steer_anim()
  if anim is None or anim.frame_count < 3:
    return 1.0
  mid = anim.frame_count // 2
  a, b = car_driver.pose(driver_model, mid), car_driver.pose(driver_model, mid + 2)
  total = 0.0
  for side in 'LR':
    name = ARM_CHAIN[side][3]
    if name not in a:
      continue
    p0 = a[name][3, :3] - wheel.centre
    p1 = b[name][3, :3] - wheel.centre
    total += float(np.dot(np.cross(p0, p1), wheel.axes[2]))
  return 1.0 if total >= 0 else -1.0


def _parents(driver_model):
  out = {}

  def rec(node, parent):
    if node.kind == 1:        # kn5.NODE
      out.setdefault(node.name, parent)
      parent = node.name
    for c in node.children:
      rec(c, parent)
  rec(driver_model.root, None)
  return out


def fit_hands(car_driver, driver_model, wheel, offsets, frames=None,
              hold=False, *, target_fn=None, sync_base=True):
  """A copy of `car_driver` with each hand moved by offsets[side] (metres, in
  the wheel's axes at straight ahead: X across, Y up the wheel, Z along the
  steering axis), turning with the wheel in every frame, the arm following
  by two-bone IK (shoulder fixed, elbow kept in its plane, hand keeps its
  orientation). Returns (driver, report) where report[side] is the largest
  distance (m) a hand could not reach. `frames`: only these frames (preview);
  default all, and the knh gets the straight-ahead pose too. `hold`: the
  hands keep the straight-ahead grip in every frame, turning rigidly with
  the wheel, instead of following the animation's own hand path. An optional
  target_fn adjusts the world-space wrist position and rotation before IK."""
  import copy
  out = copy.deepcopy(car_driver)
  anim = out.steer_anim()
  report = {}
  if anim is None or not offsets:
    return out, report
  count = anim.frame_count
  frames = range(count) if frames is None else frames
  parents = _parents(driver_model)
  mid = count // 2
  originals = {f: car_driver.pose(driver_model, f) for f in set(frames) | {mid}}
  for side, offset in offsets.items():
    offset = np.asarray(offset, np.float64)
    if not np.any(np.abs(offset) > 1e-9) and target_fn is None and not hold:
      continue
    arm, fore, end, hand = ARM_CHAIN[side]
    tracks = {n: anim.track(n) for n in (arm, fore, hand)}
    if any(t is None or not len(t.frames) for t in tracks.values()) or any(
        n not in parents for n in (arm, fore, end, hand)):
      report[side] = None
      continue
    for t in tracks.values():
      if len(t.frames)<count:
        t.frames = np.pad(t.frames,((0,count-len(t.frames)),(0,0)),mode='edge')
    delta0 = offset @ wheel.axes
    worst = 0.0
    for f in frames:
      world = originals[f]
      R_arm, S, _ = _split(world[arm])
      R_fore, E, _ = _split(world[fore])
      R_end, _P, _ = _split(world[end])
      R_hand, W, _ = _split(world[hand])
      turn = wheel.rotation(f, count)
      if hold:
        R_mid, W_mid, _ = _split(originals[mid][hand])
        target = wheel.centre + (W_mid + delta0 - wheel.centre) @ turn
        R_hand = R_mid @ turn
      else:
        target = W + delta0 @ turn
      if target_fn is not None:
        target,R_hand = target_fn(side,f,world,target,R_hand)
      if not np.all(np.isfinite(target)) or not np.all(np.isfinite(R_hand)):
        raise ValueError('Invalid wrist transform.')
      l1, l2 = np.linalg.norm(E - S), np.linalg.norm(W - E)
      if min(l1,l2)<.0002:
        raise ValueError('Degenerate arm chain.')
      d_vec = target - S
      d = np.linalg.norm(d_vec)
      lo, hi = abs(l1 - l2) + 1e-4, l1 + l2 - 1e-4
      clamped = min(max(d, lo), hi)
      worst = max(worst, abs(d - clamped))
      direction = d_vec / d if d>1e-9 else (E-S)/l1
      target = S + direction * clamped
      a = (l1 * l1 - l2 * l2 + clamped * clamped) / (2 * clamped)
      h = math.sqrt(max(l1 * l1 - a * a, 0.0))
      pole = (E - S) - direction * np.dot(E - S, direction)
      if np.linalg.norm(pole) < 1e-6:
        pole = np.cross(direction, wheel.axes[2])
      if np.linalg.norm(pole) < 1e-6:
        pole = np.cross(direction,np.eye(3)[np.argmin(abs(direction))])
      pole /= np.linalg.norm(pole) or 1.0
      E_new = S + direction * a + pole * h
      Q1 = _min_rotation(E - S, E_new - S)
      wrist_after = E_new + (W - E) @ Q1
      Q2 = _min_rotation(wrist_after - E_new, target - E_new)
      R_arm_new = R_arm @ Q1
      R_fore_new = R_fore @ Q1 @ Q2

      def local_rot(rot_world, parent_name, new_parent_rot=None):
        pr = new_parent_rot if new_parent_rot is not None else \
          _split(world[parent_name])[0]
        return rot_world @ pr.T

      rots = {arm: local_rot(R_arm_new, parents[arm]),
              fore: local_rot(R_fore_new, None, R_arm_new)}
      # ForeArm_END keeps its local transform; the hand keeps its world turn
      R_end_local = R_end @ R_fore.T
      R_end_new = R_end_local @ R_fore_new
      rots[hand] = R_hand @ R_end_new.T
      for name, rot in rots.items():
        t = tracks[name]
        frame = t.frames[min(f, len(t.frames) - 1)].astype(np.float64)
        if anim.version == 1:
          m = frame.reshape(4, 4)
          _r, _t, scale = _split(m)
          m[:3, :3] = rot * scale[:, None]
          t.frames[min(f, len(t.frames) - 1)] = m.reshape(16).astype(np.float32)
        else:
          q = _quaternion(rot)
          frame[0:4] = -q if np.dot(q,t.frames[max(0,f-1),:4])<0 else q
          t.frames[min(f, len(t.frames) - 1)] = frame.astype(np.float32)
      if sync_base and f == mid and out.knh is not None:
        for n, _w, _p in out.knh.walk():
          if n.name in rots:
            m = n.matrix.astype(np.float64)
            _r, _t, scale = _split(m)
            m[:3, :3] = rots[n.name] * scale[:, None]
            n.matrix = m.astype(np.float32)
    report[side] = worst
  return out, report


GRIP = {'L': ('DRIVER:HAND_Middle1', 'DRIVER:HAND_Index1'),
        'R': ('DRIVER:HAND_Middle4', 'DRIVER:HAND_Index4')}


def wheel_rim_points(car_model):
  """Vertices of STEER_HR and everything under it, in car model space."""
  pts = []
  for node, world, _p in car_model.root.walk():
    if node.name == 'STEER_HR':
      def rec(n, w):
        for c in n.children:
          if c.is_mesh and c.vertices is not None:
            pts.append(c.vertices['pos'].astype(np.float64) @ w[:3, :3] + w[3, :3])
          elif c.kind == 1 and c.matrix is not None:
            rec(c, c.matrix.astype(np.float64) @ w)
      rec(node, world)
      break
  return np.concatenate(pts) if pts else np.zeros((0, 3))


def place_on_rim(car_driver, driver_model, wheel, rim_points, inset=0.012):
  """Offsets (wheel axes, metres) that put each hand's middle knuckle on the
  rim at straight ahead: same angle around the axis as now, at the rim's
  outer edge in that direction minus `inset`, in the rim's own plane."""
  anim = car_driver.steer_anim()
  if anim is None or not len(rim_points):
    return {}
  world = car_driver.pose(driver_model, anim.frame_count // 2)
  local = (rim_points - wheel.centre) @ wheel.axes.T
  ang = np.arctan2(local[:, 1], local[:, 0])
  rad = np.hypot(local[:, 0], local[:, 1])
  out = {}
  for side, names in GRIP.items():
    name = next((n for n in names if n in world), None)
    if name is None:
      continue
    g = (world[name][3, :3] - wheel.centre) @ wheel.axes.T
    a = math.atan2(g[1], g[0])
    near = np.abs((ang - a + math.pi) % (2 * math.pi) - math.pi) < math.radians(12)
    if near.sum() < 3:
      continue
    edge = np.percentile(rad[near], 98)
    ring = near & (rad > edge - 0.05)
    depth = float(np.median(local[ring, 2])) if ring.any() else 0.0
    r = max(edge - inset, 0.02)
    target = np.array([math.cos(a) * r, math.sin(a) * r, depth])
    out[side] = target - g
  return out
