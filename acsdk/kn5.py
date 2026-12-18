"""KN5 (Assetto Corsa model) data model, reader and writer.

The reader keeps every field, so `write(read(f))` reproduces the file
byte for byte. Layout (all little-endian, strings are int32 length + bytes):

  magic "sc6969", int32 version, [int32 extra if version > 5]
  int32 texture count, per texture: int32 active, string name, int32 size, bytes
  int32 material count, per material:
    string name, string shader, uint8 blend mode, uint8 alpha tested,
    [int32 depth mode if version > 4],
    int32 property count, per property: string name, float A, float2 B,
          float3 C, float4 D
    int32 sampler count, per sampler: string name, int32 slot, string texture
  root node, recursively:
    int32 class (1 node, 2 mesh, 3 skinned mesh), string name,
    int32 child count, uint8 active
    class 1: float 4x4 matrix (row vectors, translation in the last row)
    class 2: uint8 cast shadows, uint8 visible, uint8 transparent,
             int32 vertex count, vertices (pos3 normal3 uv2 tangent3 floats),
             int32 index count, uint16 indices, int32 material,
             int32 layer, float lod in, float lod out,
             float4 bounding sphere (centre xyz, radius), uint8 renderable
    class 3: uint8 cast shadows, uint8 visible, uint8 transparent,
             int32 bone count, per bone: string name, float 4x4 matrix,
             int32 vertex count, vertices (as class 2 + weights4 + bone
             indices4 as floats), int32 index count, uint16 indices,
             int32 material, int32 layer, float lod in, float lod out
    then the children.
"""

from __future__ import annotations

import io
import os
import secrets
import stat
import struct
from dataclasses import dataclass, field

import numpy as np

MAGIC = b'sc6969'
MAX_VERTICES = 65535

NODE = 1
MESH = 2
SKINNED_MESH = 3

VERTEX_DTYPE = np.dtype([
  ('pos', '<f4', 3), ('normal', '<f4', 3), ('uv', '<f4', 2),
  ('tangent', '<f4', 3),
])
SKINNED_VERTEX_DTYPE = np.dtype([
  ('pos', '<f4', 3), ('normal', '<f4', 3), ('uv', '<f4', 2),
  ('tangent', '<f4', 3), ('weights', '<f4', 4), ('bones', '<f4', 4),
])

# Blend modes
BLEND_OPAQUE = 0
BLEND_ALPHA = 1
BLEND_ALPHA_TO_COVERAGE = 2
BLEND_NAMES = {0: 'Opaque', 1: 'Alpha blend', 2: 'Alpha to coverage'}

# Depth modes
DEPTH_NAMES = {0: 'Normal', 1: 'Depth test, no write', 2: 'Depth off (no test or write)'}


class KN5Error(Exception):
  pass


@dataclass
class Texture:
  name: str
  data: bytes
  active: int = 1


@dataclass
class MaterialProperty:
  name: str
  a: float = 0.0
  b: tuple = (0.0, 0.0)
  c: tuple = (0.0, 0.0, 0.0)
  d: tuple = (0.0, 0.0, 0.0, 0.0)


@dataclass
class Sampler:
  name: str      # e.g. txDiffuse
  slot: int
  texture: str


@dataclass
class Material:
  name: str
  shader: str = 'ksPerPixel'
  blend: int = BLEND_OPAQUE
  alpha_tested: bool = False
  depth_mode: int = 0
  properties: list = field(default_factory=list)
  samplers: list = field(default_factory=list)

  def prop(self, name):
    for p in self.properties:
      if p.name == name:
        return p
    return None

  def set_prop(self, name, a):
    p = self.prop(name)
    if p is None:
      p = MaterialProperty(name)
      self.properties.append(p)
    p.a = float(a)
    return p

  def texture(self, sampler):
    for s in self.samplers:
      if s.name == sampler:
        return s.texture
    return None

  def set_texture(self, sampler, texture):
    for s in self.samplers:
      if s.name == sampler:
        if texture:
          s.texture = texture
        else:
          self.samplers.remove(s)
        return
    if texture:
      self.samplers.append(Sampler(sampler, len(self.samplers), texture))


@dataclass
class Bone:
  name: str
  matrix: np.ndarray


@dataclass
class Node:
  kind: int
  name: str
  active: bool = True
  children: list = field(default_factory=list)
  matrix: np.ndarray | None = None          # NODE only
  # MESH / SKINNED_MESH
  cast_shadows: bool = True
  visible: bool = True
  transparent: bool = False
  vertices: np.ndarray | None = None
  indices: np.ndarray | None = None
  material: int = 0
  layer: int = 0
  lod_in: float = 0.0
  lod_out: float = 0.0
  bounding_sphere: tuple = (0.0, 0.0, 0.0, 0.0)
  renderable: bool = True
  bones: list = field(default_factory=list)  # SKINNED_MESH only

  @property
  def is_mesh(self):
    return self.kind in (MESH, SKINNED_MESH)

  def walk(self, parent_world=None, path=''):
    """Yields (node, world_matrix, path) depth-first.

    `world_matrix` is the transform applied to this node's geometry
    (row-vector convention): for a mesh it is the parent's world matrix.
    """
    if parent_world is None:
      parent_world = np.identity(4)
    world = parent_world
    if self.kind == NODE and self.matrix is not None:
      world = self.matrix.astype(np.float64) @ parent_world
    p = f'{path}/{self.name}' if path else self.name
    yield self, (parent_world if self.is_mesh else world), p
    for c in self.children:
      yield from c.walk(world, p)


@dataclass
class KN5:
  version: int = 6
  extra: int = 0                # unknown int32 present when version > 5
  textures: list = field(default_factory=list)
  materials: list = field(default_factory=list)
  root: Node | None = None
  empty_texture_slots: tuple = ()  # short zero entries, excluded from texture editing

  def texture(self, name):
    low = name.lower()
    for t in self.textures:
      if t.name.lower() == low:
        return t
    return None

  def meshes(self):
    return [(n, w, p) for n, w, p in self.root.walk() if n.is_mesh] \
      if self.root else []


# ---------------------------------------------------------------------------
# Reading
# ---------------------------------------------------------------------------

class _In:
  def __init__(self, data):
    self.b = memoryview(data)
    self.size = len(self.b)
    self.p = 0

  def seek(self, pos):
    self.p = pos

  def take(self, n):
    if n < 0 or self.p + n > len(self.b):
      raise KN5Error('Unexpected end of file (damaged or encrypted model?)')
    out = self.b[self.p:self.p + n]
    self.p += n
    return out

  def i32(self):
    return struct.unpack_from('<i', self.take(4))[0]

  def u8(self):
    return self.take(1)[0]

  def f32(self, n=1):
    v = struct.unpack_from(f'<{n}f', self.take(4 * n))
    return v[0] if n == 1 else v

  def string(self):
    n = self.i32()
    if n < 0 or n > 1 << 20:
      raise KN5Error('Invalid string length (damaged or encrypted model?)')
    raw = bytes(self.take(n))
    try:
      return raw.decode('utf-8')
    except UnicodeDecodeError:
      return raw.decode('latin-1')

  def matrix(self):
    return np.frombuffer(self.take(64), '<f4').reshape(4, 4).copy()


class _StreamIn(_In):
  """Read large texture blobs directly into their final bytes objects."""
  def __init__(self, fp):
    self.fp = fp
    self.size = os.fstat(fp.fileno()).st_size
    self.p = 0

  def take(self, n):
    if n < 0 or self.p + n > self.size:
      raise KN5Error('Unexpected end of file (damaged or encrypted model?)')
    out = self.fp.read(n)
    if len(out) != n:
      raise KN5Error('Unexpected end of file (damaged or encrypted model?)')
    self.p += n
    return out

  def seek(self, pos):
    self.p = self.fp.seek(pos)


def read(path_or_bytes) -> KN5:
  if isinstance(path_or_bytes, (bytes, bytearray, memoryview)):
    return _parse(_In(bytes(path_or_bytes)))
  with open(path_or_bytes, 'rb', buffering=128 << 10) as fp:
    return _parse(_StreamIn(fp))


def _parse(r):
  if bytes(r.take(6)) != MAGIC:
    raise KN5Error('Not a KN5 model.')
  # A zero can be a full inactive texture or a four-byte empty slot.
  # Prefer the original layout. Only retry after seeing an ambiguous zero.
  zero_slots = []
  try:
    return _read_body(r, zero_slots, short=False)
  except KN5Error:
    if not zero_slots:
      raise
  # Drop the failed parse traceback (and its texture blobs) before retrying.
  r.seek(len(MAGIC))
  return _read_body(r, [], short=True)


def _read_body(r, zero_slots, short):
  k = KN5()
  k.version = r.i32()
  if k.version > 5:
    k.extra = r.i32()
  for slot in range(r.i32()):
    active = r.i32()
    if active == 0:
      zero_slots.append(slot)
      if short:
        continue
    name = r.string()
    size = r.i32()
    k.textures.append(Texture(name, bytes(r.take(size)), active))
  for _ in range(r.i32()):
    m = Material(r.string(), r.string())
    m.blend = r.u8()
    m.alpha_tested = bool(r.u8())
    if k.version > 4:
      m.depth_mode = r.i32()
    for _ in range(r.i32()):
      name = r.string()
      vals = r.f32(10)
      m.properties.append(MaterialProperty(
        name, vals[0], tuple(vals[1:3]), tuple(vals[3:6]), tuple(vals[6:10])))
    for _ in range(r.i32()):
      m.samplers.append(Sampler(r.string(), r.i32(), r.string()))
    k.materials.append(m)
  k.root = _read_node(r)
  if short:
    if r.p != r.size:
      raise KN5Error('Unexpected trailing data after model with empty texture slots')
    k.empty_texture_slots = tuple(zero_slots)
  return k


def _read_node(r):
  kind = r.i32()
  n = Node(kind, r.string())
  n_children = r.i32()
  n.active = bool(r.u8())
  if kind == NODE:
    n.matrix = r.matrix()
  elif kind in (MESH, SKINNED_MESH):
    n.cast_shadows = bool(r.u8())
    n.visible = bool(r.u8())
    n.transparent = bool(r.u8())
    if kind == SKINNED_MESH:
      for _ in range(r.i32()):
        n.bones.append(Bone(r.string(), r.matrix()))
      dt = SKINNED_VERTEX_DTYPE
    else:
      dt = VERTEX_DTYPE
    count = r.i32()
    n.vertices = np.frombuffer(r.take(dt.itemsize * count), dt).copy()
    count = r.i32()
    n.indices = np.frombuffer(r.take(2 * count), '<u2').copy()
    n.material = r.i32()
    n.layer = r.i32()
    n.lod_in = r.f32()
    n.lod_out = r.f32()
    if kind == MESH:
      n.bounding_sphere = r.f32(4)
      n.renderable = bool(r.u8())
  else:
    raise KN5Error(f'Unknown node class {kind} (damaged or encrypted model?)')
  for _ in range(n_children):
    n.children.append(_read_node(r))
  return n


# ---------------------------------------------------------------------------
# Writing
# ---------------------------------------------------------------------------

class _Out:
  def __init__(self, fp):
    self.fp = fp

  def i32(self, v):
    self.fp.write(struct.pack('<i', int(v)))

  def u8(self, v):
    self.fp.write(struct.pack('<B', int(v)))

  def f32(self, *v):
    self.fp.write(struct.pack(f'<{len(v)}f', *[float(x) for x in v]))

  def string(self, s):
    d = s.encode('utf-8')
    self.i32(len(d))
    self.fp.write(d)

  def raw(self, b):
    self.fp.write(b)


def write(k: KN5, path_or_fp=None) -> bytes | None:
  """Returns bytes, writes to a file object, or atomically replaces a path.

  File objects still receive the whole model in one write, so a failed
  model leaves them untouched. Paths are streamed to a sibling temp file
  that replaces the target only after a complete write.
  """
  if path_or_fp is not None and not hasattr(path_or_fp, 'write'):
    _write_path(k, path_or_fp)
    return None
  buf = io.BytesIO()
  write_stream(k, buf)
  data = buf.getvalue()
  if path_or_fp is None:
    return data
  path_or_fp.write(data)
  return None


def _write_path(k, path):
  path = os.fsdecode(os.fspath(path))
  if os.path.islink(path):
    path = os.path.realpath(path)  # write through links as open() did
  folder, name = os.path.split(os.path.abspath(path))
  try:
    mode = stat.S_IMODE(os.stat(path).st_mode)
  except FileNotFoundError:
    mode = None
  # O_EXCL makes the name ours. The OS applies the umask to new files; an
  # existing target's bits never widen while the temp holds partial data.
  create = 0o666 if mode is None else (mode | stat.S_IWUSR) & 0o777
  flags = (os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, 'O_BINARY', 0)
           | getattr(os, 'O_CLOEXEC', 0))
  for _ in range(100):
    tmp = os.path.join(folder, f'.{name}.{secrets.token_hex(6)}.tmp')
    try:
      fd = os.open(tmp, flags, create)
      break
    except FileExistsError:
      continue
  else:
    raise FileExistsError(f'Could not create a temporary file next to {path}')
  try:
    try:
      fp = os.fdopen(fd, 'wb', buffering=1 << 20)
    except BaseException:
      os.close(fd)
      raise
    with fp:
      write_stream(k, fp)
      fp.flush()
      os.fsync(fp.fileno())
    if mode is not None:
      os.chmod(tmp, mode)
    os.replace(tmp, path)
  except BaseException:
    try:
      os.chmod(tmp, stat.S_IREAD | stat.S_IWRITE)  # Windows cannot unlink read-only files
    except OSError:
      pass
    try:
      os.unlink(tmp)
    except OSError:
      pass
    raise


def write_stream(k: KN5, fp):
  """Stream to a private scratch file. On error the caller must discard partial output."""
  w = _Out(fp)
  w.raw(MAGIC)
  w.i32(k.version)
  if k.version > 5:
    w.i32(k.extra)
  total = len(k.textures) + len(k.empty_texture_slots)
  w.i32(total)
  holes = set(k.empty_texture_slots)
  textures = iter(k.textures)
  for slot in range(total):
    t = None if slot in holes else next(textures, None)
    if t is None:
      # Deleting textures can move trailing empty slots past the new end.
      w.i32(0)
      continue
    w.i32(t.active)
    w.string(t.name)
    w.i32(len(t.data))
    w.raw(t.data)
  w.i32(len(k.materials))
  for m in k.materials:
    w.string(m.name)
    w.string(m.shader)
    w.u8(m.blend)
    w.u8(1 if m.alpha_tested else 0)
    if k.version > 4:
      w.i32(m.depth_mode)
    w.i32(len(m.properties))
    for p in m.properties:
      w.string(p.name)
      w.f32(p.a, *p.b, *p.c, *p.d)
    w.i32(len(m.samplers))
    for s in m.samplers:
      w.string(s.name)
      w.i32(s.slot)
      w.string(s.texture)
  if k.root is None:
    raise KN5Error('The model has no root node.')
  _write_node(w, k.root)


def _write_node(w, n):
  w.i32(n.kind)
  w.string(n.name)
  w.i32(len(n.children))
  w.u8(1 if n.active else 0)
  if n.kind == NODE:
    m = n.matrix if n.matrix is not None else np.identity(4)
    w.raw(np.asarray(m, '<f4').tobytes())
  else:
    if n.vertices is not None and len(n.vertices) > MAX_VERTICES:
      raise KN5Error(f'Mesh {n.name!r} has more than {MAX_VERTICES} vertices.')
    w.u8(n.cast_shadows)
    w.u8(n.visible)
    w.u8(n.transparent)
    if n.kind == SKINNED_MESH:
      w.i32(len(n.bones))
      for b in n.bones:
        w.string(b.name)
        w.raw(np.asarray(b.matrix, '<f4').tobytes())
      dt = SKINNED_VERTEX_DTYPE
    else:
      dt = VERTEX_DTYPE
    v = n.vertices if n.vertices is not None else np.zeros(0, dt)
    w.i32(len(v))
    w.raw(np.ascontiguousarray(v.astype(dt, copy=False)).tobytes())
    idx = n.indices if n.indices is not None else np.zeros(0, '<u2')
    w.i32(len(idx))
    w.raw(np.asarray(idx, '<u2').tobytes())
    w.i32(n.material)
    w.i32(n.layer)
    w.f32(n.lod_in, n.lod_out)
    if n.kind == MESH:
      w.f32(*n.bounding_sphere)
      w.u8(n.renderable)
  for c in n.children:
    _write_node(w, c)


def bounding_sphere(positions) -> tuple:
  """Bounding sphere around the box of the positions, as ksEditor does."""
  if len(positions) == 0:
    return (0.0, 0.0, 0.0, 0.0)
  lo = positions.min(axis=0)
  hi = positions.max(axis=0)
  c = (lo + hi) / 2
  r = float(np.sqrt(((positions - c) ** 2).sum(axis=1)).max())
  return (float(c[0]), float(c[1]), float(c[2]), r)
