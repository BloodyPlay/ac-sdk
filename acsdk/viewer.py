"""OpenGL viewport for KN5 models held in memory.

Adapted from kn5_viewer.py in BloodyPlay/acmm-gui. Adds: building from a
`kn5.KN5` object, highlighting of selected meshes and texture caching.
"""

import io
import math
import ctypes

import numpy as np
from PySide6 import QtCore, QtGui, QtWidgets
from PySide6.QtCore import Qt
from PySide6.QtOpenGLWidgets import QOpenGLWidget

from . import kn5

MAX_TEXTURE_SIZE = 2048

def decode_texture(data: bytes):
  """Returns (width, height, RGBA bytes) or None."""
  from PIL import Image
  try:
    im = Image.open(io.BytesIO(data))
    im.load()
  except Exception:
    return None
  im = im.convert('RGBA')
  if max(im.size) > MAX_TEXTURE_SIZE:
    im.thumbnail((MAX_TEXTURE_SIZE, MAX_TEXTURE_SIZE))
  return im.width, im.height, im.tobytes()


class Batch:
  """All meshes sharing one material, in one vertex/index buffer."""
  __slots__ = ('material', 'vertices', 'indices', 'ranges', 'texture',
               'blend', 'alpha_test', 'color')


class Scene:
  def __init__(self):
    self.batches = []
    self.mesh_names = []   # index -> name/path
    self.mesh_default_visible = []
    self.textures = {}     # name -> bytes (from kn5 + overrides)
    self.decoded = {}      # name -> (w, h, rgba) or None
    self.bounds = (np.zeros(3), np.ones(3))
    self.stats = {}
    self.files = []


_TEX_CACHE = {}


def _decode_cached(tex):
  key = (tex.name.lower(), id(tex.data), len(tex.data))
  if key not in _TEX_CACHE:
    if len(_TEX_CACHE) > 512:
      _TEX_CACHE.clear()
    _TEX_CACHE[key] = decode_texture(tex.data)
  return _TEX_CACHE[key]


def build_from_model(model) -> Scene:
  """Builds a renderable scene from an in-memory kn5.KN5 model.

  `scene.mesh_nodes[i]` is the kn5.Node drawn as mesh index i.
  """
  scene = Scene()
  scene.mesh_nodes = []
  meshes = model.meshes()
  groups = {}
  lo = np.full(3, np.inf)
  hi = np.full(3, -np.inf)
  n_verts = n_tris = 0
  world_pos = []
  for i, (node, world, path) in enumerate(meshes):
    v = node.vertices
    rot = world[:3, :3]
    pos = v['pos'].astype(np.float64) @ rot + world[3, :3]
    nrm = v['normal'].astype(np.float64) @ rot
    lens = np.linalg.norm(nrm, axis=1, keepdims=True)
    lens[lens == 0] = 1
    world_pos.append((pos.astype(np.float32), (nrm / lens).astype(np.float32),
                      np.ascontiguousarray(v['uv'])))
    scene.mesh_nodes.append(node)
    scene.mesh_names.append(path)
    scene.mesh_default_visible.append(True)
    groups.setdefault(node.material, []).append(i)
    if len(pos):
      lo = np.minimum(lo, pos.min(axis=0))
      hi = np.maximum(hi, pos.max(axis=0))
  for mat_id, ids in groups.items():
    mat = model.materials[mat_id] if 0 <= mat_id < len(model.materials) else None
    verts, idx, ranges = [], [], []
    base = ioff = 0
    for mi in ids:
      pos, nrm, uv = world_pos[mi]
      node = meshes[mi][0]
      vv = np.empty((len(pos), 8), dtype=np.float32)
      vv[:, 0:3] = pos
      vv[:, 3:6] = nrm
      vv[:, 6:8] = uv
      verts.append(vv)
      ii = node.indices.astype(np.uint32)
      ii = ii[ii < len(pos)] if len(ii) and ii.max() >= len(pos) else ii
      ii = ii[:len(ii) - len(ii) % 3]
      idx.append(ii + base)
      ranges.append((mi, ioff, len(ii)))
      base += len(pos)
      ioff += len(ii)
      n_verts += len(pos)
      n_tris += len(ii) // 3
    b = Batch()
    b.material = mat
    b.vertices = np.concatenate(verts) if verts else np.zeros((0, 8), np.float32)
    b.indices = np.concatenate(idx) if idx else np.zeros(0, np.uint32)
    b.ranges = ranges
    b.texture = mat.texture('txDiffuse') if mat else None
    b.blend = bool(mat and mat.blend == kn5.BLEND_ALPHA)
    b.alpha_test = bool(mat and (mat.alpha_tested or
                                 mat.blend == kn5.BLEND_ALPHA_TO_COVERAGE))
    b.color = (0.62, 0.62, 0.64)
    scene.batches.append(b)
  if not np.all(np.isfinite(lo)):
    lo, hi = np.zeros(3), np.ones(3)
  scene.bounds = (lo, hi)
  for b in scene.batches:
    if b.texture and b.texture not in scene.decoded:
      t = model.texture(b.texture)
      scene.decoded[b.texture] = _decode_cached(t) if t else None
  scene.stats = {'meshes': len(meshes), 'vertices': n_verts,
                 'triangles': n_tris, 'materials': len(model.materials),
                 'textures': len(model.textures)}
  return scene


VERT_SHADER = '''
#version 330 core
layout(location = 0) in vec3 aPos;
layout(location = 1) in vec3 aNormal;
layout(location = 2) in vec2 aUv;
uniform mat4 uViewProj;
out vec3 vNormal;
out vec2 vUv;
out vec3 vPos;
void main() {
  vNormal = aNormal;
  vUv = aUv;
  vPos = aPos;
  gl_Position = uViewProj * vec4(aPos, 1.0);
}
'''

FRAG_SHADER = '''
#version 330 core
in vec3 vNormal;
in vec2 vUv;
in vec3 vPos;
uniform sampler2D uTex;
uniform bool uHasTex;
uniform bool uAlphaTest;
uniform bool uBlend;
uniform vec3 uColor;
uniform vec3 uEye;
uniform vec3 uLight;
uniform bool uHighlight;
out vec4 fragColor;
void main() {
  vec4 base = uHasTex ? texture(uTex, vUv) : vec4(uColor, 1.0);
  if (uAlphaTest && base.a < 0.5) discard;
  vec3 n = normalize(vNormal);
  vec3 v = normalize(uEye - vPos);
  if (dot(n, v) < 0.0) n = -n;          // two-sided lighting
  float diff = max(dot(n, uLight), 0.0);
  float head = max(dot(n, v), 0.0);
  vec3 h = normalize(uLight + v);
  float spec = pow(max(dot(n, h), 0.0), 48.0) * 0.25;
  float sky = 0.5 + 0.5 * n.y;
  vec3 lit = base.rgb * (0.28 + 0.22 * sky + 0.45 * diff + 0.2 * head) + spec;
  if (uHighlight) lit = mix(lit, vec3(1.0, 0.55, 0.12), 0.5);
  fragColor = vec4(lit, uBlend ? max(base.a, uHighlight ? 0.6 : 0.0) : 1.0);
}
'''


def _perspective(fovy, aspect, near, far):
  f = 1.0 / math.tan(math.radians(fovy) / 2)
  m = np.zeros((4, 4), dtype=np.float32)
  m[0, 0] = f / aspect
  m[1, 1] = f
  m[2, 2] = (far + near) / (near - far)
  m[2, 3] = 2 * far * near / (near - far)
  m[3, 2] = -1
  return m


def _look_at(eye, target, up):
  f = target - eye
  f = f / np.linalg.norm(f)
  s = np.cross(f, up)
  if np.linalg.norm(s) < 1e-6:
    s = np.cross(f, np.array([0, 0, 1.0]))
  s = s / np.linalg.norm(s)
  u = np.cross(s, f)
  m = np.identity(4, dtype=np.float32)
  m[0, :3] = s
  m[1, :3] = u
  m[2, :3] = -f
  m[0, 3] = -np.dot(s, eye)
  m[1, 3] = -np.dot(u, eye)
  m[2, 3] = np.dot(f, eye)
  return m


class GLBatch:
  __slots__ = ('vao', 'vbo', 'ebo', 'src', 'draw_ranges')


class ModelView(QOpenGLWidget):
  """Orbit camera: left drag rotates, right/middle drag pans, wheel zooms,
  double-click centres on the point under the cursor, F frames the model."""

  def __init__(self, parent=None):
    super().__init__(parent)
    self.setFocusPolicy(Qt.StrongFocus)
    self.setMinimumSize(320, 240)
    self.scene = None
    self._pending_scene = None
    self._pending_textures = None
    self._gl_batches = []
    self._gl_textures = {}
    self._program = None
    self.visible = []
    self.selected = set()
    self.use_textures = True
    self.wireframe = False
    self.yaw = math.radians(35)
    self.pitch = math.radians(18)
    self.distance = 5.0
    self.target = np.zeros(3)
    self.radius = 1.0
    self._last = None
    self.gl_error = None

  # Public API
  def set_scene(self, scene, keep_camera=False):
    self._pending_scene = scene
    self.scene = scene
    self.visible = list(scene.mesh_default_visible)
    self.selected = {i for i in self.selected if i < len(self.visible)}
    if not keep_camera:
      self.frame()
    self.update()

  def set_selected(self, indices):
    self.selected = set(indices)
    self._rebuild_ranges()
    self.update()

  def set_textures(self, decoded):
    self._pending_textures = decoded
    self.update()

  def set_visible(self, idx, on):
    self.visible[idx] = on
    self._rebuild_ranges()
    self.update()

  def set_all_visible(self, values):
    self.visible = list(values)
    self._rebuild_ranges()
    self.update()

  def frame(self):
    if not self.scene:
      return
    lo, hi = self.scene.bounds
    self.target = (lo + hi) / 2
    self.radius = max(float(np.linalg.norm(hi - lo)) / 2, 0.01)
    self.distance = self.radius / math.tan(math.radians(22.5)) * 1.1
    self.update()

  # GL
  def initializeGL(self):
    from OpenGL import GL
    try:
      self._program = self._link(GL)
    except Exception as exc:
      self.gl_error = str(exc)
      return
    GL.glEnable(GL.GL_DEPTH_TEST)
    GL.glDisable(GL.GL_CULL_FACE)

  def _link(self, GL):
    def compile_(src, kind):
      sh = GL.glCreateShader(kind)
      GL.glShaderSource(sh, src)
      GL.glCompileShader(sh)
      if not GL.glGetShaderiv(sh, GL.GL_COMPILE_STATUS):
        raise RuntimeError(GL.glGetShaderInfoLog(sh).decode())
      return sh
    prog = GL.glCreateProgram()
    GL.glAttachShader(prog, compile_(VERT_SHADER, GL.GL_VERTEX_SHADER))
    GL.glAttachShader(prog, compile_(FRAG_SHADER, GL.GL_FRAGMENT_SHADER))
    GL.glLinkProgram(prog)
    if not GL.glGetProgramiv(prog, GL.GL_LINK_STATUS):
      raise RuntimeError(GL.glGetProgramInfoLog(prog).decode())
    self._uniforms = {
      n: GL.glGetUniformLocation(prog, n) for n in
      ['uViewProj', 'uTex', 'uHasTex', 'uAlphaTest', 'uBlend', 'uColor',
       'uEye', 'uLight', 'uHighlight']
    }
    return prog

  def _upload_scene(self, GL, scene):
    self._free_gl(GL)
    for b in scene.batches:
      if b.indices is None or not len(b.indices):
        continue
      g = GLBatch()
      g.src = b
      g.vao = GL.glGenVertexArrays(1)
      GL.glBindVertexArray(g.vao)
      g.vbo = GL.glGenBuffers(1)
      GL.glBindBuffer(GL.GL_ARRAY_BUFFER, g.vbo)
      GL.glBufferData(GL.GL_ARRAY_BUFFER, b.vertices.nbytes,
                      b.vertices, GL.GL_STATIC_DRAW)
      g.ebo = GL.glGenBuffers(1)
      GL.glBindBuffer(GL.GL_ELEMENT_ARRAY_BUFFER, g.ebo)
      GL.glBufferData(GL.GL_ELEMENT_ARRAY_BUFFER, b.indices.nbytes,
                      b.indices, GL.GL_STATIC_DRAW)
      stride = 32
      for loc, size, off in ((0, 3, 0), (1, 3, 12), (2, 2, 24)):
        GL.glEnableVertexAttribArray(loc)
        GL.glVertexAttribPointer(loc, size, GL.GL_FLOAT, False, stride,
                                 ctypes.c_void_p(off))
      GL.glBindVertexArray(0)
      self._gl_batches.append(g)
      # The CPU copies are no longer needed
      b.vertices = None
      b.indices = None
    self._rebuild_ranges()

  def _upload_textures(self, GL, decoded):
    if self._gl_textures:
      GL.glDeleteTextures(list(self._gl_textures.values()))
    self._gl_textures = {}
    for name, res in decoded.items():
      if not res:
        continue
      w, h, rgba = res
      tex = GL.glGenTextures(1)
      GL.glBindTexture(GL.GL_TEXTURE_2D, tex)
      GL.glPixelStorei(GL.GL_UNPACK_ALIGNMENT, 1)
      GL.glTexImage2D(GL.GL_TEXTURE_2D, 0, GL.GL_RGBA8, w, h, 0,
                      GL.GL_RGBA, GL.GL_UNSIGNED_BYTE, rgba)
      GL.glGenerateMipmap(GL.GL_TEXTURE_2D)
      GL.glTexParameteri(GL.GL_TEXTURE_2D, GL.GL_TEXTURE_MIN_FILTER,
                         GL.GL_LINEAR_MIPMAP_LINEAR)
      GL.glTexParameteri(GL.GL_TEXTURE_2D, GL.GL_TEXTURE_MAG_FILTER,
                         GL.GL_LINEAR)
      GL.glTexParameteri(GL.GL_TEXTURE_2D, GL.GL_TEXTURE_WRAP_S, GL.GL_REPEAT)
      GL.glTexParameteri(GL.GL_TEXTURE_2D, GL.GL_TEXTURE_WRAP_T, GL.GL_REPEAT)
      self._gl_textures[name] = tex

  def _free_gl(self, GL):
    for g in self._gl_batches:
      GL.glDeleteVertexArrays(1, [g.vao])
      GL.glDeleteBuffers(2, [g.vbo, g.ebo])
    self._gl_batches = []

  def _rebuild_ranges(self):
    """Merge contiguous visible meshes into as few draw calls as possible."""
    for g in self._gl_batches:
      out = []
      for mi, off, cnt in g.src.ranges:
        if not self.visible[mi] or cnt == 0:
          continue
        sel = mi in self.selected
        if out and out[-1][0] + out[-1][1] == off and out[-1][2] == sel:
          out[-1][1] += cnt
        else:
          out.append([off, cnt, sel])
      g.draw_ranges = out

  def _matrices(self):
    w = max(self.width(), 1)
    h = max(self.height(), 1)
    cp = math.cos(self.pitch)
    direction = np.array([
      cp * math.sin(self.yaw), math.sin(self.pitch), cp * math.cos(self.yaw),
    ])
    eye = self.target + direction * self.distance
    near = max(self.distance * 0.005, self.radius * 0.0005, 0.001)
    far = self.distance + self.radius * 4 + 10
    proj = _perspective(45.0, w / h, near, far)
    view = _look_at(eye, self.target, np.array([0, 1.0, 0]))
    return proj @ view, eye

  def paintGL(self):
    from OpenGL import GL
    GL.glClearColor(0.16, 0.17, 0.19, 1.0)
    GL.glClear(GL.GL_COLOR_BUFFER_BIT | GL.GL_DEPTH_BUFFER_BIT)
    if self._program is None:
      return
    if self._pending_scene is not None:
      self._upload_scene(GL, self._pending_scene)
      self._pending_scene = None
      self._pending_textures = self._pending_textures or self.scene.decoded
    if self._pending_textures is not None:
      self._upload_textures(GL, self._pending_textures)
      self._pending_textures = None
    self._render(GL)

  def _render(self, GL):
    if not self._gl_batches:
      return
    vp, eye = self._matrices()
    light = np.array([0.4, 0.8, 0.35])
    light /= np.linalg.norm(light)
    GL.glUseProgram(self._program)
    u = self._uniforms
    GL.glUniformMatrix4fv(u['uViewProj'], 1, GL.GL_TRUE, vp.astype(np.float32))
    GL.glUniform3f(u['uEye'], *eye)
    GL.glUniform3f(u['uLight'], *light)
    GL.glUniform1i(u['uTex'], 0)
    GL.glActiveTexture(GL.GL_TEXTURE0)
    GL.glPolygonMode(GL.GL_FRONT_AND_BACK,
                     GL.GL_LINE if self.wireframe else GL.GL_FILL)
    opaque = [g for g in self._gl_batches if not g.src.blend]
    blended = [g for g in self._gl_batches if g.src.blend]
    GL.glDisable(GL.GL_BLEND)
    GL.glDepthMask(GL.GL_TRUE)
    for g in opaque:
      self._draw(GL, g)
    GL.glEnable(GL.GL_BLEND)
    GL.glBlendFunc(GL.GL_SRC_ALPHA, GL.GL_ONE_MINUS_SRC_ALPHA)
    GL.glDepthMask(GL.GL_FALSE)
    for g in blended:
      self._draw(GL, g)
    GL.glDepthMask(GL.GL_TRUE)
    GL.glDisable(GL.GL_BLEND)
    GL.glPolygonMode(GL.GL_FRONT_AND_BACK, GL.GL_FILL)
    GL.glBindVertexArray(0)

  def _draw(self, GL, g):
    if not g.draw_ranges:
      return
    u = self._uniforms
    b = g.src
    tex = self._gl_textures.get(b.texture) if self.use_textures else None
    GL.glUniform1i(u['uHasTex'], 1 if tex else 0)
    GL.glUniform1i(u['uAlphaTest'], 1 if (b.alpha_test and tex) else 0)
    GL.glUniform1i(u['uBlend'], 1 if b.blend else 0)
    color = b.color if (tex or not self.use_textures) or not b.texture \
      else (0.55, 0.55, 0.58)
    GL.glUniform3f(u['uColor'], *color)
    if tex:
      GL.glBindTexture(GL.GL_TEXTURE_2D, tex)
    GL.glBindVertexArray(g.vao)
    for off, cnt, sel in g.draw_ranges:
      GL.glUniform1i(u['uHighlight'], 1 if sel else 0)
      GL.glDrawElements(GL.GL_TRIANGLES, cnt, GL.GL_UNSIGNED_INT,
                        ctypes.c_void_p(off * 4))

  # Input
  def mousePressEvent(self, e):
    self._last = e.position()
    self._button = e.button()

  def mouseReleaseEvent(self, e):
    self._last = None

  def mouseMoveEvent(self, e):
    if self._last is None:
      return
    d = e.position() - self._last
    self._last = e.position()
    if self._button == Qt.LeftButton and not (e.modifiers() & Qt.ShiftModifier):
      self.yaw -= d.x() * 0.008
      self.pitch = max(-1.55, min(1.55, self.pitch + d.y() * 0.008))
    else:
      cp = math.cos(self.pitch)
      fwd = -np.array([cp * math.sin(self.yaw), math.sin(self.pitch),
                       cp * math.cos(self.yaw)])
      right = np.cross(fwd, [0, 1.0, 0])
      right /= max(np.linalg.norm(right), 1e-6)
      up = np.cross(right, fwd)
      scale = self.distance * 0.0015
      self.target = self.target - right * d.x() * scale + up * d.y() * scale
    self.update()

  def wheelEvent(self, e):
    steps = e.angleDelta().y() / 120
    self.distance = max(self.radius * 0.002, self.distance * (0.87 ** steps))
    self.update()

  def mouseDoubleClickEvent(self, e):
    """Re-centre the orbit on the surface under the cursor."""
    if not self._gl_batches:
      return
    from OpenGL import GL
    from PySide6.QtOpenGL import QOpenGLFramebufferObject
    self.makeCurrent()
    ratio = self.devicePixelRatioF()
    size = QtCore.QSize(int(self.width() * ratio), int(self.height() * ratio))
    fbo = QOpenGLFramebufferObject(
      size, QOpenGLFramebufferObject.CombinedDepthStencil)
    fbo.bind()
    GL.glViewport(0, 0, size.width(), size.height())
    GL.glClear(GL.GL_COLOR_BUFFER_BIT | GL.GL_DEPTH_BUFFER_BIT)
    wire, self.wireframe = self.wireframe, False
    self._render(GL)
    self.wireframe = wire
    x = int(e.position().x() * ratio)
    y = int((self.height() - e.position().y()) * ratio)
    depth = GL.glReadPixels(x, y, 1, 1, GL.GL_DEPTH_COMPONENT, GL.GL_FLOAT)
    depth = float(np.asarray(depth).ravel()[0])
    fbo.release()
    del fbo
    self.doneCurrent()
    if depth >= 1.0:
      return
    vp, eye = self._matrices()
    ndc = np.array([
      2 * e.position().x() / self.width() - 1,
      1 - 2 * e.position().y() / self.height(),
      2 * depth - 1, 1.0,
    ])
    world = np.linalg.inv(vp) @ ndc
    world = world[:3] / world[3]
    old_eye = eye
    self.target = world
    self.distance = max(float(np.linalg.norm(old_eye - world)) * 0.6,
                        self.radius * 0.002)
    self.update()

  def keyPressEvent(self, e):
    if e.key() == Qt.Key_F:
      self.frame()
    else:
      super().keyPressEvent(e)
