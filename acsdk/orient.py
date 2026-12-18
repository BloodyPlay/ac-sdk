"""Find and fix surfaces that face into the car (inside-out).

The game draws only the front of each triangle (its vertex order, which in
these models agrees with the vertex normals). A surface built facing inwards
is therefore invisible from outside in the game and lit from the wrong side,
while an editor drawing both sides hides the problem.

Which side of a surface is the outside is decided by looking at the car:
it is rendered from many directions (orthographic, depth tested, both sides
drawn) into an ID buffer that records the triangle and whether its front or
back was hit. Over all directions each connected piece of a mesh gets a
count of front and back pixels seen from outside. A piece seen mostly from
the back is flipped: vertex order reversed and normals negated. Pieces never
seen from outside (most of the interior) and pieces seen from both sides
(thin open panels) are left alone. Transparent materials are left out, so
the cabin is judged through the windows and glass is never changed.
"""

from __future__ import annotations

from dataclasses import dataclass, field

import numpy as np

from . import kn5


@dataclass
class Piece:
  mesh: kn5.Node
  path: str
  faces: np.ndarray           # face indices within the mesh
  base: int = 0               # index of the mesh's first triangle in collect()
  front: int = 0
  back: int = 0


@dataclass
class OrientReport:
  flipped: list = field(default_factory=list)   # (path, triangles, front, back)
  two_sided: list = field(default_factory=list)  # pieces seen from both sides
  pieces: int = 0
  seen: int = 0
  unmirrored: list = field(default_factory=list)  # node names
  still_mirrored: list = field(default_factory=list)  # meshes left alone

  def lines(self):
    out = []
    if self.unmirrored:
      out.append(f'Mirrored transforms moved into the geometry '
                 f'({len(self.unmirrored)} nodes; nothing moves): '
                 + ', '.join(self.unmirrored[:12]) +
                 (' …' if len(self.unmirrored) > 12 else ''))
    out.append(f'Checked {self.pieces} surface pieces, {self.seen} visible '
               'from outside.')
    if self.flipped:
      out.append(f'Turned the right way out ({len(self.flipped)}):')
      out += [f'  {p}: {t} triangles (outside saw {b} px of the back, '
              f'{f} px of the front)' for p, t, f, b in self.flipped]
    else:
      out.append('No inside-out surfaces found.')
    if self.still_mirrored:
      out.append('Under a mirrored node the game moves itself (WHEEL_/SUSP_/'
                 'animated), so not judged; remove the mirror (negative scale) '
                 'in the 3D editor:')
      out += [f'  {p}' for p in self.still_mirrored[:30]]
    if self.two_sided:
      out.append('Seen from both sides, left as they are (single-sided thin '
                 'parts may need a second, reversed copy):')
      out += [f'  {p}' for p in self.two_sided[:30]]
      if len(self.two_sided) > 30:
        out.append(f'  … and {len(self.two_sided) - 30} more')
    return out


def _components(tris, n_vertices):
  """Label of the connected piece (shared vertex indices) of each triangle.
  Label propagation along edges with numpy; converges in a few dozen passes
  on real meshes."""
  labels = np.arange(n_vertices)
  a = np.r_[tris[:, 0], tris[:, 1], tris[:, 2]]
  b = np.r_[tris[:, 1], tris[:, 2], tris[:, 0]]
  while True:
    low = np.minimum(labels[a], labels[b])
    new = labels.copy()
    np.minimum.at(new, a, low)
    np.minimum.at(new, b, low)
    new = new[new]                      # pointer jumping
    if np.array_equal(new, labels):
      return labels[tris[:, 0]]
    labels = new


def is_transparent(material):
  return material is not None and material.blend == kn5.BLEND_ALPHA


def collect(model):
  """World triangles of the opaque meshes and the pieces they form."""
  positions, tri_list, pieces = [], [], []
  base = tri_base = 0
  for node, world, path in model.meshes():
    mat = model.materials[node.material] \
      if 0 <= node.material < len(model.materials) else None
    if node.vertices is None or node.indices is None or is_transparent(mat):
      continue
    idx = node.indices.astype(np.int64)
    idx = idx[:len(idx) - len(idx) % 3].reshape(-1, 3)
    if not len(idx) or idx.max() >= len(node.vertices):
      continue
    p = node.vertices['pos'].astype(np.float64) @ world[:3, :3] + world[3, :3]
    labels = _components(idx, len(node.vertices))
    order = np.argsort(labels, kind='stable')
    split = np.flatnonzero(np.diff(labels[order])) + 1
    for faces in np.split(order, split):
      pieces.append(Piece(node, path, faces, tri_base))
    positions.append(p)
    tri_list.append(idx + base)
    base += len(p)
    tri_base += len(idx)
  if not positions:
    return np.zeros((0, 3), np.float32), np.zeros((0, 3), np.uint32), []
  return (np.concatenate(positions).astype(np.float32),
          np.concatenate(tri_list).astype(np.uint32), pieces)


def directions(count=42):
  """Roughly even unit vectors on the sphere (Fibonacci lattice)."""
  i = np.arange(count) + 0.5
  phi = np.arccos(1 - 2 * i / count)
  theta = np.pi * (1 + 5 ** 0.5) * i
  return np.c_[np.cos(theta) * np.sin(phi), np.cos(phi),
               np.sin(theta) * np.sin(phi)]


def classify(pieces, face_front, face_back, *, min_pixels=4, ratio=3.0):
  """Decides per piece. `face_front/back`: pixel counts per triangle in the
  order of the pieces' meshes as collect() concatenated them."""
  report = OrientReport(pieces=len(pieces))
  flips = []
  for piece in pieces:
    faces = piece.faces + piece.base
    piece.front = int(face_front[faces].sum())
    piece.back = int(face_back[faces].sum())
    total = piece.front + piece.back
    if total < min_pixels:
      continue
    report.seen += 1
    if piece.back >= ratio * max(piece.front, 1) and piece.back >= min_pixels:
      flips.append(piece)
    elif piece.front and piece.back and \
        min(piece.front, piece.back) >= 0.25 * total:
      report.two_sided.append(piece.path)
  return flips, report


def flip(piece, world):
  """Turns a piece the other way out in place: reversed vertex order, and
  normals made to agree with the new front side (negated where they pointed
  the old way; left where they already pointed the new way). Vertices of a
  piece are its own: pieces are split where no vertex is shared."""
  mesh = piece.mesh
  idx = mesh.indices
  n = len(idx) - len(idx) % 3
  tris = idx[:n].reshape(-1, 3).astype(np.int64)
  faces = piece.faces
  tris[faces] = tris[faces][:, [0, 2, 1]]
  new = idx.copy()
  new[:n] = tris.reshape(-1).astype(idx.dtype)
  mesh.indices = new
  t = tris[faces]
  v = mesh.vertices.copy()
  p = v['pos'].astype(np.float64) @ world[:3, :3]
  nrm = v['normal'].astype(np.float64) @ world[:3, :3]
  geo = np.cross(p[t[:, 1]] - p[t[:, 0]], p[t[:, 2]] - p[t[:, 0]])
  if np.einsum('ij,ij->', geo, nrm[t].sum(axis=1)) < 0:
    used = np.unique(t)
    v['normal'][used] = -v['normal'][used]
  mesh.vertices = v


_REFLECT = np.diag([-1.0, 1.0, 1.0, 1.0])


def remove_mirrors(model, keep=()):
  """Moves every mirroring (negative determinant) node transform into the
  geometry below it, so no mesh is drawn through a mirrored matrix: the
  node gets S @ M (S = reflection in local X), each child node C @ S and
  each child mesh its vertices, normals and tangents times S with the vertex
  order reversed. World positions and normals do not change; the front
  side becomes the one a 3D editor that compensates mirroring (Blender)
  shows, whatever the game does with mirrored matrices. Nodes named in
  `keep` (the game moves them itself) are not changed. Returns their names."""
  done = []

  def reflect_mesh(mesh):
    v = mesh.vertices.copy()
    for k in ('pos', 'normal', 'tangent'):
      if k in v.dtype.names:
        v[k][:, 0] = -v[k][:, 0]
    mesh.vertices = v
    idx = mesh.indices.copy()
    n = len(idx) - len(idx) % 3
    tris = idx[:n].reshape(-1, 3)
    idx[:n] = tris[:, [0, 2, 1]].reshape(-1)
    mesh.indices = idx
    mesh.bounding_sphere = kn5.bounding_sphere(v['pos'])

  def rec(node):
    if node.kind == kn5.NODE and node.matrix is not None and \
        node.name not in keep and \
        np.linalg.det(node.matrix[:3, :3].astype(np.float64)) < 0:
      node.matrix = (_REFLECT @ node.matrix.astype(np.float64)).astype(np.float32)
      for c in node.children:
        if c.is_mesh and c.vertices is not None:
          reflect_mesh(c)
        elif c.kind == kn5.NODE and c.matrix is not None:
          c.matrix = (c.matrix.astype(np.float64) @ _REFLECT).astype(np.float32)
      done.append(node.name)
    for c in node.children:
      rec(c)
  if model.root is not None:
    rec(model.root)
  return done


def animated_nodes(car_folder):
  """Names of the nodes the car's animations (animations/*.ksanim) move: the
  game overwrites their matrices, so they must keep them."""
  import os
  from .driver import read_ksanim
  names = set()
  folder = os.path.join(car_folder, 'animations') if car_folder else None
  if folder and os.path.isdir(folder):
    for f in os.listdir(folder):
      if f.lower().endswith('.ksanim'):
        try:
          with open(os.path.join(folder, f), 'rb') as fp:
            names.update(t.name for t in read_ksanim(fp.read()).tracks)
        except (OSError, ValueError):
          continue
  return names


def fix_inside_out(model, render, directions_count=42, resolution=1024,
                   keep=()):
  """Removes mirrored transforms (remove_mirrors), then finds inside-out
  pieces with `render(positions, tris, dirs, resolution)` -> (front_counts,
  back_counts) per triangle, flips them in `model` and returns the report.
  `keep`: more node names whose matrices must not change (animated nodes;
  the AC dummies WHEEL_/SUSP_/STEER_… are always kept)."""
  from .carcheck import SLOTS
  mirrors = remove_mirrors(model, set(SLOTS) | set(keep))
  positions, tris, pieces = collect(model)
  if not len(tris):
    report = OrientReport()
    report.unmirrored = mirrors
    return report
  front, back = render(positions, tris, directions(directions_count), resolution)
  flips, report = classify(pieces, front, back)
  report.unmirrored = mirrors
  worlds = {id(n): w for n, w, _p in model.meshes()}
  mirrored = {id(n) for n, w, _p in model.meshes()
              if np.linalg.det(w[:3, :3].astype(np.float64)) < 0}
  report.still_mirrored = sorted({p for n, _w, p in model.meshes()
                                  if id(n) in mirrored})
  flips = [f for f in flips if id(f.mesh) not in mirrored]
  for piece in flips:
    flip(piece, worlds[id(piece.mesh)])
    report.flipped.append((piece.path, len(piece.faces), piece.front, piece.back))
  return report


# ---------------------------------------------------------------------------
# OpenGL renderer (any current 3.3 core context)
# ---------------------------------------------------------------------------

_VS = '''
#version 330 core
layout(location = 0) in vec3 aPos;
uniform mat4 uViewProj;
void main() { gl_Position = uViewProj * vec4(aPos, 1.0); }
'''
_FS = '''
#version 330 core
out uint id;
void main() {
  // 0 = nothing; bit 31 = the back of the triangle was seen.
  id = uint(gl_PrimitiveID + 1) | (gl_FrontFacing ? 0u : 0x80000000u);
}
'''


def _ortho_view_proj(direction, centre, radius):
  d = np.asarray(direction, np.float64)
  d /= np.linalg.norm(d)
  up = np.array([0.0, 1.0, 0.0]) if abs(d[1]) < 0.95 else np.array([1.0, 0, 0])
  # Camera looks along -d from outside: eye = centre + d * 2r.
  z = d
  x = np.cross(up, z)
  x /= np.linalg.norm(x)
  y = np.cross(z, x)
  eye = centre + d * radius * 2
  view = np.identity(4)
  view[0, :3], view[1, :3], view[2, :3] = x, y, z
  view[:3, 3] = -view[:3, :3] @ eye
  near, far = radius * 0.5, radius * 3.5
  proj = np.identity(4)
  proj[0, 0] = proj[1, 1] = 1 / radius
  proj[2, 2] = -2 / (far - near)
  proj[2, 3] = -(far + near) / (far - near)
  return proj @ view


def gl_render(positions, tris, dirs, resolution):
  """Counts, per triangle, the pixels where its front / back is the nearest
  surface, over orthographic views along `dirs`. Needs a current context."""
  import ctypes
  from OpenGL import GL

  def compile_(src, kind):
    sh = GL.glCreateShader(kind)
    GL.glShaderSource(sh, src)
    GL.glCompileShader(sh)
    if not GL.glGetShaderiv(sh, GL.GL_COMPILE_STATUS):
      raise RuntimeError(GL.glGetShaderInfoLog(sh).decode())
    return sh
  prog = GL.glCreateProgram()
  shaders_ = [compile_(_VS, GL.GL_VERTEX_SHADER), compile_(_FS, GL.GL_FRAGMENT_SHADER)]
  for sh in shaders_:
    GL.glAttachShader(prog, sh)
  GL.glLinkProgram(prog)
  if not GL.glGetProgramiv(prog, GL.GL_LINK_STATUS):
    raise RuntimeError(GL.glGetProgramInfoLog(prog).decode())

  vao = GL.glGenVertexArrays(1)
  GL.glBindVertexArray(vao)
  vbo, ebo = GL.glGenBuffers(2)
  GL.glBindBuffer(GL.GL_ARRAY_BUFFER, vbo)
  GL.glBufferData(GL.GL_ARRAY_BUFFER, positions.nbytes,
                  np.ascontiguousarray(positions, np.float32), GL.GL_STATIC_DRAW)
  GL.glEnableVertexAttribArray(0)
  GL.glVertexAttribPointer(0, 3, GL.GL_FLOAT, False, 12, ctypes.c_void_p(0))
  GL.glBindBuffer(GL.GL_ELEMENT_ARRAY_BUFFER, ebo)
  flat = np.ascontiguousarray(tris.reshape(-1), np.uint32)
  GL.glBufferData(GL.GL_ELEMENT_ARRAY_BUFFER, flat.nbytes, flat, GL.GL_STATIC_DRAW)

  fbo = GL.glGenFramebuffers(1)
  GL.glBindFramebuffer(GL.GL_FRAMEBUFFER, fbo)
  col = GL.glGenTextures(1)
  GL.glBindTexture(GL.GL_TEXTURE_2D, col)
  GL.glTexImage2D(GL.GL_TEXTURE_2D, 0, GL.GL_R32UI, resolution, resolution, 0,
                  GL.GL_RED_INTEGER, GL.GL_UNSIGNED_INT, None)
  GL.glTexParameteri(GL.GL_TEXTURE_2D, GL.GL_TEXTURE_MIN_FILTER, GL.GL_NEAREST)
  GL.glTexParameteri(GL.GL_TEXTURE_2D, GL.GL_TEXTURE_MAG_FILTER, GL.GL_NEAREST)
  GL.glFramebufferTexture2D(GL.GL_FRAMEBUFFER, GL.GL_COLOR_ATTACHMENT0,
                            GL.GL_TEXTURE_2D, col, 0)
  depth = GL.glGenRenderbuffers(1)
  GL.glBindRenderbuffer(GL.GL_RENDERBUFFER, depth)
  GL.glRenderbufferStorage(GL.GL_RENDERBUFFER, GL.GL_DEPTH_COMPONENT32F,
                           resolution, resolution)
  GL.glFramebufferRenderbuffer(GL.GL_FRAMEBUFFER, GL.GL_DEPTH_ATTACHMENT,
                               GL.GL_RENDERBUFFER, depth)
  if GL.glCheckFramebufferStatus(GL.GL_FRAMEBUFFER) != GL.GL_FRAMEBUFFER_COMPLETE:
    raise RuntimeError('Could not create the off-screen buffer')

  lo, hi = positions.min(axis=0).astype(np.float64), positions.max(axis=0).astype(np.float64)
  centre = (lo + hi) / 2
  radius = max(float(np.linalg.norm(hi - lo)) / 2, 1e-3) * 1.02
  n_tris = len(tris)
  front = np.zeros(n_tris, np.int64)
  back = np.zeros(n_tris, np.int64)
  try:
    GL.glViewport(0, 0, resolution, resolution)
    GL.glEnable(GL.GL_DEPTH_TEST)
    GL.glDepthFunc(GL.GL_LESS)
    GL.glDepthMask(GL.GL_TRUE)
    GL.glDisable(GL.GL_CULL_FACE)
    GL.glDisable(GL.GL_BLEND)
    GL.glDisable(GL.GL_DITHER)
    GL.glPolygonMode(GL.GL_FRONT_AND_BACK, GL.GL_FILL)
    GL.glFrontFace(GL.GL_CCW)
    GL.glUseProgram(prog)
    loc = GL.glGetUniformLocation(prog, 'uViewProj')
    for d in dirs:
      vp = _ortho_view_proj(d, centre, radius).astype(np.float32)
      GL.glUniformMatrix4fv(loc, 1, GL.GL_TRUE, vp)
      GL.glClearBufferuiv(GL.GL_COLOR, 0, np.zeros(4, np.uint32))
      GL.glClear(GL.GL_DEPTH_BUFFER_BIT)
      GL.glDrawElements(GL.GL_TRIANGLES, len(flat), GL.GL_UNSIGNED_INT,
                        ctypes.c_void_p(0))
      GL.glReadBuffer(GL.GL_COLOR_ATTACHMENT0)
      GL.glPixelStorei(GL.GL_PACK_ALIGNMENT, 4)
      raw = GL.glReadPixels(0, 0, resolution, resolution, GL.GL_RED_INTEGER,
                            GL.GL_UNSIGNED_INT)
      ids = np.frombuffer(raw, np.uint32) if isinstance(raw, (bytes, bytearray)) \
        else np.asarray(raw, np.uint32).reshape(-1)
      ids = ids[ids != 0]
      is_back = (ids & 0x80000000) != 0
      face = (ids & 0x7FFFFFFF).astype(np.int64) - 1
      ok = (face >= 0) & (face < n_tris)
      front += np.bincount(face[ok & ~is_back], minlength=n_tris)
      back += np.bincount(face[ok & is_back], minlength=n_tris)
  finally:
    GL.glBindFramebuffer(GL.GL_FRAMEBUFFER, 0)
    GL.glDeleteFramebuffers(1, [fbo])
    GL.glDeleteTextures([col])
    GL.glDeleteRenderbuffers(1, [depth])
    GL.glDeleteBuffers(2, [vbo, ebo])
    GL.glDeleteVertexArrays(1, [vao])
    GL.glDeleteProgram(prog)
    for sh in shaders_:
      GL.glDeleteShader(sh)
  return front, back


def surface_format():
  from PySide6 import QtGui
  fmt = QtGui.QSurfaceFormat()
  fmt.setVersion(3, 3)
  fmt.setProfile(QtGui.QSurfaceFormat.CoreProfile)
  return fmt


def offscreen_render(positions, tris, dirs, resolution, *, surface=None):
  """Use a private Qt context, optionally with a GUI-created surface."""
  from PySide6 import QtGui
  ctx = QtGui.QOpenGLContext()
  ctx.setFormat(surface_format())
  if not ctx.create():
    raise RuntimeError('Could not create an OpenGL 3.3 context')
  if surface is None:
    surface = QtGui.QOffscreenSurface()
    surface.setFormat(ctx.format())
    surface.create()
  if not ctx.makeCurrent(surface):
    raise RuntimeError('Could not use the OpenGL context')
  try:
    return gl_render(positions, tris, dirs, resolution)
  finally:
    ctx.doneCurrent()
