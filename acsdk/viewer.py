"""OpenGL viewport for KN5 models held in memory, with Assetto Corsa-style
shading.

Shading follows the AC material parameters:
  colour = albedo * (ambient * ksAmbient + sun * ksDiffuse * N.L * shadow)
         + sun * ksSpecular * maps.r * (N.H)^(ksSpecularEXP * maps.g)
  reflections from the sky with a fresnel term
         f = clamp(fresnelC + (1 - fresnelC) * (1 - N.V)^fresnelEXP,
                   0, fresnelMaxLevel) * maps.b,
  added (isAdditive = 1, car paint) or blended, + albedo * ksEmissive.
txNormal (tangent space) and txMaps (R specular, G gloss, B reflection)
are used when present. Missing textures show a black/magenta checker.

The viewport is an approximation for previewing, not the game renderer.
"""

import io
import math
import ctypes

import numpy as np
from PySide6 import QtCore, QtGui, QtWidgets
from PySide6.QtCore import Qt
from PySide6.QtOpenGLWidgets import QOpenGLWidget

from . import convert, kn5

MAX_TEXTURE_SIZE = 2048
SHADOW_SIZE = 2048
MISSING = '__missing__'
PREVIEW_SAMPLERS = ('txDiffuse', 'txNormal', 'txMaps', 'txDetail')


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


def missing_texture(size=64, cells=8):
  """Black and magenta checker, like the Source engine's missing texture."""
  y, x = np.mgrid[0:size, 0:size] // (size // cells)
  on = (x + y) % 2 == 0
  img = np.zeros((size, size, 4), np.uint8)
  img[..., 3] = 255
  img[on] = (255, 0, 220, 255)
  return size, size, img.tobytes()


class Batch:
  """All meshes sharing one material, in one vertex/index buffer."""
  __slots__ = ('material', 'vertices', 'indices', 'ranges', 'textures',
               'ghost', 'source')

  def __init__(self):
    self.source = None     # model holding the textures (None: the car)


class Scene:
  def __init__(self):
    self.batches = []
    self.mesh_names = []
    self.mesh_nodes = []
    self.mesh_default_visible = []
    self.decoded = {}      # texture name -> (w, h, rgba) or None
    self.bounds = (np.zeros(3), np.ones(3))
    self.stats = {}


_TEX_CACHE = {}


def _decode_cached(tex):
  # Key on the bytes themselves: id() of a freed buffer is reused, so an edited
  # colour texture of the same size used to show the previous colour.
  data = bytes(tex.data)
  key = (tex.name.lower(), data)
  if key not in _TEX_CACHE:
    if len(_TEX_CACHE) > 512:
      _TEX_CACHE.clear()
    _TEX_CACHE[key] = decode_texture(data)
  return _TEX_CACHE[key]


def _decode_file_cached(path):
  import os
  try:
    st = os.stat(path)
  except OSError:
    return None
  key = ('file', path, st.st_mtime_ns, st.st_size)
  if key not in _TEX_CACHE:
    try:
      with open(path, 'rb') as fp:
        decoded = decode_texture(fp.read())
    except OSError:
      return None
    if decoded is None:
      return None
    for old in list(_TEX_CACHE):
      if old[:2] == ('file', path):
        del _TEX_CACHE[old]
    _TEX_CACHE[key] = decoded
  return _TEX_CACHE[key]


DRIVER_RANGE = -2          # mesh index of the driver's ranges
DRIVER_PREFIX = 'driver/'  # texture names of the driver in scene.decoded


def build_from_model(model, mesh_offsets=None, ghosts=None,
                     skin_dir=None, driver=None) -> Scene:
  """Builds a renderable scene from an in-memory kn5.KN5 model.

  `scene.mesh_nodes[i]` is the kn5.Node drawn as mesh index i.
  `mesh_offsets` maps id(mesh node) to a world offset (used to show the
  wheels where the car's physics data puts them). `ghosts` is a list of
  (positions, normals, indices) drawn as translucent overlays. `skin_dir`
  is a skins/<name> folder whose files replace textures of the same name,
  as in the game. `driver` is (driver kn5 model, [(mesh, positions, normals,
  tangents)]) from acsdk.driver.posed_driver: drawn, not pickable.
  """
  mesh_offsets = mesh_offsets or {}
  scene = Scene()
  meshes = model.meshes()
  groups = {}
  lo = np.full(3, np.inf)
  hi = np.full(3, -np.inf)
  n_verts = n_tris = 0
  world = []
  for i, (node, w, path) in enumerate(meshes):
    v = node.vertices
    rot = w[:3, :3]
    pos = v['pos'].astype(np.float64) @ rot + w[3, :3]
    if id(node) in mesh_offsets:
      pos = pos + mesh_offsets[id(node)]
    nrm = v['normal'].astype(np.float64) @ rot
    tan = v['tangent'].astype(np.float64) @ rot
    for a in (nrm, tan):
      lens = np.linalg.norm(a, axis=1, keepdims=True)
      lens[lens == 0] = 1
      a /= lens
    vv = np.empty((len(pos), 11), dtype=np.float32)
    vv[:, 0:3] = pos
    vv[:, 3:6] = nrm
    vv[:, 6:8] = v['uv']
    vv[:, 8:11] = tan
    world.append(vv)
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
      vv = world[mi]
      node = meshes[mi][0]
      ii = node.indices.astype(np.uint32)
      if len(ii) and ii.max() >= len(vv):
        ii = np.zeros(0, np.uint32)
      ii = ii[:len(ii) - len(ii) % 3]
      verts.append(vv)
      idx.append(ii + base)
      ranges.append((mi, ioff, len(ii)))
      base += len(vv)
      ioff += len(ii)
      n_verts += len(vv)
      n_tris += len(ii) // 3
    b = Batch()
    b.material = mat
    b.vertices = np.concatenate(verts) if verts else np.zeros((0, 11), np.float32)
    b.indices = np.concatenate(idx) if idx else np.zeros(0, np.uint32)
    b.ranges = ranges
    b.ghost = False
    scene.batches.append(b)
  if driver is not None:
    _add_driver(scene, *driver)
  for gpos, gnrm, gidx in ghosts or []:
    vv = np.zeros((len(gpos), 11), np.float32)
    vv[:, 0:3] = gpos
    vv[:, 3:6] = gnrm
    vv[:, 8:11] = (1, 0, 0)
    b = Batch()
    b.material = None
    b.vertices = vv
    b.indices = gidx.astype(np.uint32)
    b.ranges = [(-1, 0, len(gidx))]
    b.ghost = True
    scene.batches.append(b)
  if not np.all(np.isfinite(lo)):
    lo, hi = np.zeros(3), np.ones(3)
  scene.bounds = (lo, hi)
  decode_textures(scene, model, skin_dir)
  scene.stats = {'meshes': len(meshes), 'vertices': n_verts,
                 'triangles': n_tris, 'materials': len(model.materials),
                 'textures': len(model.textures)}
  return scene


def _add_driver(scene, driver_model, parts):
  import copy
  groups = {}
  for node, pos, nrm, tan in parts:
    groups.setdefault(node.material, []).append((node, pos, nrm, tan))
  for mat_id, items in groups.items():
    src = driver_model.materials[mat_id] \
      if 0 <= mat_id < len(driver_model.materials) else None
    mat = copy.deepcopy(src) if src is not None else None
    if mat is not None:
      for smp in mat.samplers:
        if smp.texture:
          smp.texture = DRIVER_PREFIX + smp.texture
    verts, idx = [], []
    base = 0
    for node, pos, nrm, tan in items:
      vv = np.zeros((len(pos), 11), np.float32)
      vv[:, 0:3] = pos
      vv[:, 3:6] = nrm
      vv[:, 6:8] = node.vertices['uv']
      vv[:, 8:11] = tan
      ii = node.indices.astype(np.uint32)
      if len(ii) and ii.max() >= len(vv):
        continue
      ii = ii[:len(ii) - len(ii) % 3]
      verts.append(vv)
      idx.append(ii + base)
      base += len(vv)
    if not verts:
      continue
    b = Batch()
    b.material = mat
    b.vertices = np.concatenate(verts)
    b.indices = np.concatenate(idx)
    b.ranges = [(DRIVER_RANGE, 0, len(b.indices))]
    b.ghost = False
    b.source = driver_model
    scene.batches.append(b)


def _skin_files(skin_dir):
  import os
  out = {}
  if skin_dir:
    try:
      for f in os.listdir(skin_dir):
        out[f.lower()] = os.path.join(skin_dir, f)
    except OSError:
      pass
  return out


def decode_textures(scene, model, skin_dir=None):
  """Decodes the textures the preview uses; unknown names map to the
  missing-texture checker. Files in `skin_dir` override by name."""
  scene.decoded = {MISSING: missing_texture()}
  skin = _skin_files(skin_dir)
  scene.skin_overrides = []
  for b in scene.batches:
    if b.material is None:
      continue
    for s in b.material.samplers:
      if s.name not in PREVIEW_SAMPLERS or not s.texture:
        continue
      if s.texture in scene.decoded:
        continue
      source, name = model, s.texture
      if b.source is not None and name.startswith(DRIVER_PREFIX):
        source, name = b.source, name[len(DRIVER_PREFIX):]
      sp = skin.get(name.lower())
      if sp:
        res = _decode_file_cached(sp)
        if res:
          scene.decoded[s.texture] = res
          if source is model:
            scene.skin_overrides.append(s.texture)
          continue
      t = source.texture(name)
      scene.decoded[s.texture] = _decode_cached(t) if t else None


# ---------------------------------------------------------------------------
# Shaders
# ---------------------------------------------------------------------------

_SKY = '''
uniform vec3 uSunDir;
vec3 sky(vec3 d) {
  d = normalize(d);
  float t = d.y;
  vec3 zenith = vec3(0.18, 0.36, 0.78);
  vec3 horizon = vec3(0.78, 0.84, 0.92);
  vec3 ground = vec3(0.26, 0.25, 0.23);
  vec3 c = t > 0.0 ? mix(horizon, zenith, pow(t, 0.55))
                   : mix(horizon * 0.85, ground, pow(min(-t * 4.0, 1.0), 0.6));
  float s = max(dot(d, uSunDir), 0.0);
  c += vec3(1.0, 0.92, 0.8) * (pow(s, 900.0) * 30.0 + pow(s, 12.0) * 0.35);
  return c * 1.25;
}
// Assetto Corsa lights in the texture's own (gamma) values, with strong
// ambient light, and shows the result as it is. Fitted to in-game shots:
// a white texture with ksAmbient 0.4 in shade reads ~0.48.
vec3 acDisplay(vec3 c) {
  vec3 over = max(c - 0.8, 0.0);
  return min(c, 0.8) + 0.2 * (1.0 - exp(-over / 0.2));
}

vec3 tonemap(vec3 c) {
  c = c * 0.85;
  vec3 x = (c * (2.51 * c + 0.03)) / (c * (2.43 * c + 0.59) + 0.14);
  return pow(clamp(x, 0.0, 1.0), vec3(1.0 / 2.2));
}
'''

MAIN_VS = '''
#version 330 core
layout(location = 0) in vec3 aPos;
layout(location = 1) in vec3 aNormal;
layout(location = 2) in vec2 aUv;
layout(location = 3) in vec3 aTangent;
uniform mat4 uViewProj;
uniform mat4 uLightViewProj;
out vec3 vPos;
out vec3 vNormal;
out vec2 vUv;
out vec3 vTangent;
out vec4 vLight;
void main() {
  vPos = aPos;
  vNormal = aNormal;
  vUv = aUv;
  vTangent = aTangent;
  vLight = uLightViewProj * vec4(aPos, 1.0);
  gl_Position = uViewProj * vec4(aPos, 1.0);
}
'''

PICK_FS = '''
#version 330 core
in vec2 vUv;
uniform sampler2D uDiffuse;
uniform float uCutoff;
uniform int uId;
out vec4 fragColor;
void main() {
  if (uCutoff > 0.0 && texture(uDiffuse, vUv).a < uCutoff) discard;
  fragColor = vec4(uId & 255, (uId >> 8) & 255, (uId >> 16) & 255, 255) / 255.0;
}
'''

MAIN_FS = '''
#version 330 core
in vec3 vPos;
in vec3 vNormal;
in vec2 vUv;
in vec3 vTangent;
in vec4 vLight;
uniform sampler2D uDiffuse;
uniform sampler2D uNormalMap;
uniform sampler2D uMaps;
uniform sampler2DShadow uShadow;
uniform sampler2D uDetail;
uniform bool uUseDetail;
uniform float uDetailScale, uSunSpec, uSunExp, uCutoff;
uniform bool uHasDiffuse, uHasNormal, uHasMaps;
uniform float uMapsDefault;
uniform bool uAlphaTest, uBlend, uHighlight, uShadows, uGround, uLit;
uniform vec4 uBaseColor;
uniform float uKsAmbient, uKsDiffuse, uKsSpecular, uKsSpecularExp;
uniform vec3 uEmissive;
uniform bool uReflective, uAdditive;
uniform bool uGameShading;
uniform float uSheen;
uniform float uFresnelC, uFresnelExp, uFresnelMax;
uniform vec3 uEye;
uniform float uGroundSize;
uniform bool uGhost;
''' + _SKY + '''
out vec4 fragColor;

float shadowAt(vec3 n) {
  if (!uShadows) return 1.0;
  vec3 p = vLight.xyz / vLight.w * 0.5 + 0.5;
  if (p.x < 0.0 || p.x > 1.0 || p.y < 0.0 || p.y > 1.0 || p.z > 1.0)
    return 1.0;
  float bias = 0.0015 + 0.003 * (1.0 - abs(dot(n, uSunDir)));
  vec2 texel = 1.0 / vec2(textureSize(uShadow, 0));
  float sum = 0.0;
  for (int x = -1; x <= 1; x++)
    for (int y = -1; y <= 1; y++)
      sum += texture(uShadow, vec3(p.xy + vec2(x, y) * texel * 1.5,
                                   p.z - bias));
  return sum / 9.0;
}

void main() {
  if (uGhost) {
    vec3 gn = normalize(vNormal);
    float rim = 1.0 - abs(dot(gn, normalize(uEye - vPos)));
    fragColor = vec4(mix(vec3(0.15, 0.75, 1.0), vec3(0.7, 0.95, 1.0), rim),
                     0.22 + 0.45 * rim);
    return;
  }
  vec4 base = uHasDiffuse ? texture(uDiffuse, vUv) : uBaseColor;
  if (uAlphaTest && base.a < uCutoff) discard;
  if (uUseDetail) base.rgb *= texture(uDetail, vUv * uDetailScale).rgb * 2.0;
  bool game = uGameShading && !uGround;
  vec3 albedo = game ? base.rgb : pow(base.rgb, vec3(2.2));
  vec3 n = normalize(vNormal);
  vec3 v = normalize(uEye - vPos);
  if (!gl_FrontFacing) n = -n;
  if (uHasNormal) {
    vec3 t = vTangent - n * dot(n, vTangent);
    if (dot(t, t) > 1e-8) {
      t = normalize(t);
      vec3 b = cross(n, t);
      vec3 nm = texture(uNormalMap, vUv).xyz * 2.0 - 1.0;
      n = normalize(t * nm.x - b * nm.y + n * max(nm.z, 0.05));
    }
  }
  if (!uLit) {
    vec3 flatColor = game ? albedo : tonemap(albedo * 1.3);
    if (uHighlight) flatColor = mix(flatColor, vec3(1.0, 0.55, 0.12), 0.45);
    fragColor = vec4(flatColor, 1.0);
    return;
  }
  vec4 maps = uHasMaps ? texture(uMaps, vUv) : vec4(uMapsDefault);
  vec3 l = uSunDir;
  vec3 h = normalize(l + v);
  float ndl = max(dot(n, l), 0.0);
  float sh = shadowAt(n);
  vec3 sunCol, ambCol;
  if (game) {
    sunCol = vec3(1.0, 0.97, 0.92) * 1.6;
    ambCol = mix(vec3(1.02, 1.0, 0.97), vec3(1.12, 1.15, 1.22), 0.5 + 0.5 * n.y);
  } else {
    sunCol = vec3(1.0, 0.95, 0.88) * 3.0;
    ambCol = mix(vec3(0.30, 0.29, 0.27), vec3(0.45, 0.52, 0.66),
                 0.5 + 0.5 * n.y) * 0.55;
  }
  if (uGround) {
    vec2 g = vPos.xz / max(uGroundSize * 0.02, 0.5);
    vec2 f = abs(fract(g) - 0.5);
    float line = smoothstep(0.47, 0.5, max(f.x, f.y));
    albedo = mix(vec3(0.20), vec3(0.28), line);
  }
  vec3 col = albedo * (ambCol * uKsAmbient + sunCol * uKsDiffuse * ndl * sh);
  vec3 litPart = col;
  if (game && !uReflective) {
    // The game also reflects the sky a little on materials without their
    // own reflection settings, which
    // lifts black parts to grey in daylight (tyres ~0.27, a #262626 roof
    // ~0.48 in an in-game shot); less facing down, under the car.
    col += uSheen * mix(0.25, 1.0, 0.5 + 0.5 * n.y) * mix(0.6, 1.0, sh);
  }
  float ex = max(uKsSpecularExp * (uHasMaps ? max(maps.g, 0.05) : 1.0), 1.0);
  col += sunCol * uKsSpecular * maps.r * pow(max(dot(n, h), 0.0), ex) * sh * ndl;
  col += sunCol * uSunSpec * maps.r * pow(max(dot(n, h), 0.0), max(uSunExp, 1.0)) * sh * ndl;
  float f = 0.0;
  if (uReflective) {
    float ndv = max(dot(n, v), 0.0);
    f = uFresnelC + (1.0 - uFresnelC) * pow(1.0 - ndv, max(uFresnelExp, 0.01));
    f = clamp(f, 0.0, uFresnelMax) * maps.b;
    vec3 env = sky(reflect(-v, n)) * mix(0.55, 1.0, sh);
    if (game) env = tonemap(env) * 0.75;   // a track cubemap, in display values
    if (game && uBlend) {
      // AC glass: alpha only decides how much of what is behind shows
      // through; the lit colour, highlight and reflection are added in
      // full. A light glass colour therefore reads white at any alpha and
      // AC glass is made dark (matches in-game shots: #cecfce at 30 %
      // looks opaque white, #666666 at 17 % a grey haze).
      vec3 glass = acDisplay(col + albedo * uEmissive + env * f);
      if (uHighlight) glass = mix(glass, vec3(1.0, 0.55, 0.12) * max(base.a, 0.6), 0.45);
      fragColor = vec4(glass, clamp(base.a, 0.0, 1.0));
      return;
    }
    col = uAdditive ? col + env * f : mix(col, env, f);
  }
  col += albedo * uEmissive;
  if (uGround) {
    float fade = clamp(1.0 - length(vPos.xz) / uGroundSize, 0.0, 1.0);
    col = mix(sky(normalize(vPos - uEye)), col, fade);
  }
  vec3 outc = game ? acDisplay(col) : tonemap(col);
  if (uHighlight) outc = mix(outc, vec3(1.0, 0.55, 0.12), 0.45);
  float a = uBlend ? clamp(max(base.a, f), 0.0, 1.0) : 1.0;
  if (uHighlight && uBlend) a = max(a, 0.6);
  fragColor = vec4(outc, a);
}
'''

SKY_VS = '''
#version 330 core
out vec2 vNdc;
void main() {
  vec2 p = vec2((gl_VertexID << 1) & 2, gl_VertexID & 2) * 2.0 - 1.0;
  vNdc = p;
  gl_Position = vec4(p, 0.9999, 1.0);
}
'''

SKY_FS = '''
#version 330 core
in vec2 vNdc;
uniform mat4 uInvViewProj;
uniform bool uStudio;
''' + _SKY + '''
out vec4 fragColor;
void main() {
  vec4 a = uInvViewProj * vec4(vNdc, -1.0, 1.0);
  vec4 b = uInvViewProj * vec4(vNdc, 1.0, 1.0);
  vec3 d = normalize(b.xyz / b.w - a.xyz / a.w);
  vec3 c = uStudio ? mix(vec3(0.05), vec3(0.16), 0.5 + 0.5 * d.y) : sky(d);
  fragColor = vec4(uStudio ? c : tonemap(c), 1.0);
}
'''

DEPTH_VS = '''
#version 330 core
layout(location = 0) in vec3 aPos;
uniform mat4 uLightViewProj;
void main() { gl_Position = uLightViewProj * vec4(aPos, 1.0); }
'''

DEPTH_FS = '''
#version 330 core
void main() {}
'''


def _perspective(fovy, aspect, near, far):
  f = 1.0 / math.tan(math.radians(fovy) / 2)
  m = np.zeros((4, 4), dtype=np.float64)
  m[0, 0] = f / aspect
  m[1, 1] = f
  m[2, 2] = (far + near) / (near - far)
  m[2, 3] = 2 * far * near / (near - far)
  m[3, 2] = -1
  return m


def _ortho(l, r, b, t, n, f):
  m = np.identity(4)
  m[0, 0] = 2 / (r - l)
  m[1, 1] = 2 / (t - b)
  m[2, 2] = -2 / (f - n)
  m[0, 3] = -(r + l) / (r - l)
  m[1, 3] = -(t + b) / (t - b)
  m[2, 3] = -(f + n) / (f - n)
  return m


def _look_at(eye, target, up):
  f = target - eye
  f = f / np.linalg.norm(f)
  s = np.cross(f, up)
  if np.linalg.norm(s) < 1e-6:
    s = np.cross(f, np.array([0, 0, 1.0]))
  s = s / np.linalg.norm(s)
  u = np.cross(s, f)
  m = np.identity(4)
  m[0, :3] = s
  m[1, :3] = u
  m[2, :3] = -f
  m[0, 3] = -np.dot(s, eye)
  m[1, 3] = -np.dot(u, eye)
  m[2, 3] = np.dot(f, eye)
  return m


def _prop(mat, name, default):
  p = mat.prop(name) if mat is not None else None
  return p.a if p is not None else default


class GLBatch:
  __slots__ = ('vao', 'vbo', 'ebo', 'src', 'draw_ranges')


class ModelView(QOpenGLWidget):
  """Orbit camera: left drag rotates, right/middle drag pans, wheel zooms,
  double-click centres on the point under the cursor, F frames the model."""

  mesh_clicked = QtCore.Signal(object, bool)

  SUN = np.array([0.62, 0.58, 0.52]) / np.linalg.norm([0.62, 0.58, 0.52])

  def __init__(self, parent=None):
    super().__init__(parent)
    self.setFocusPolicy(Qt.StrongFocus)
    self.setMinimumSize(320, 240)
    self.scene = None
    self._pending_scene = None
    self._pending_textures = None
    self._gl_batches = []
    self._gl_textures = {}
    self._uploaded = {}
    self._preview_source = self._preview = None
    self._colour_source = self._colour = None
    self._ground = None
    self._shadow_fbo = None
    self._shadow_tex = None
    self._shadow_dirty = True
    self._programs = None
    self.visible = []
    self.selected = set()
    self.use_textures = True
    self.wireframe = False
    self.shadows = True
    self.ground = True
    self.environment = 'sky'      # 'sky' or 'studio'
    self.lit = True
    self.show_ghosts = True
    self.show_driver = True
    self.cull_back = True       # hide back faces, as the game does
    self.game_shading = True    # light like AC (gamma values, strong ambient)
    self.sheen = 0.24           # sky reflection on every material (game mode)
    self.yaw = math.radians(35)
    self.pitch = math.radians(14)
    self.distance = 5.0
    self.target = np.zeros(3)
    self.radius = 1.0
    self._last = None
    self._click = None
    self.gl_error = None

  # Public API
  def set_scene(self, scene, keep_camera=False):
    self._pending_scene = scene
    self._pending_textures = scene.decoded
    self.scene = scene
    self.visible = list(scene.mesh_default_visible)
    self.selected = {i for i in self.selected if i < len(self.visible)}
    self._shadow_dirty = True
    if not keep_camera:
      self.frame()
    self.update()

  def set_textures(self, decoded):
    self._pending_textures = decoded
    self.update()

  def set_selected(self, indices):
    self.selected = set(indices)
    self._rebuild_ranges()
    self.update()

  def set_visible(self, idx, on):
    self.visible[idx] = on
    self._shadow_dirty = True
    self._rebuild_ranges()
    self.update()

  def set_all_visible(self, values):
    self.visible = list(values)
    self._shadow_dirty = True
    self._rebuild_ranges()
    self.update()

  def preview_colour(self, source, rgba):
    self._colour_source, self._colour = source, rgba
    self.update()

  def preview_material(self, source, preview):
    self._preview_source, self._preview = source, preview
    self.update()

  def materials_changed(self):
    """Call after material values/blend changed (no geometry change)."""
    self._shadow_dirty = True
    self.update()

  def frame(self):
    if not self.scene:
      return
    lo, hi = self.scene.bounds
    self.target = (lo + hi) / 2
    self.radius = max(float(np.linalg.norm(hi - lo)) / 2, 0.01)
    self.distance = self.radius / math.tan(math.radians(22.5)) * 1.15
    self.update()

  # GL setup
  def initializeGL(self):
    from OpenGL import GL
    try:
      self._programs = {
        'pick': self._link(GL, MAIN_VS, PICK_FS),
        'main': self._link(GL, MAIN_VS, MAIN_FS),
        'sky': self._link(GL, SKY_VS, SKY_FS),
        'depth': self._link(GL, DEPTH_VS, DEPTH_FS),
      }
    except Exception as exc:
      self.gl_error = str(exc)
      self._programs = None
      return
    self._sky_vao = GL.glGenVertexArrays(1)
    GL.glEnable(GL.GL_DEPTH_TEST)
    GL.glDisable(GL.GL_CULL_FACE)

  def _link(self, GL, vs, fs):
    def compile_(src, kind):
      sh = GL.glCreateShader(kind)
      GL.glShaderSource(sh, src)
      GL.glCompileShader(sh)
      if not GL.glGetShaderiv(sh, GL.GL_COMPILE_STATUS):
        raise RuntimeError(GL.glGetShaderInfoLog(sh).decode())
      return sh
    prog = GL.glCreateProgram()
    GL.glAttachShader(prog, compile_(vs, GL.GL_VERTEX_SHADER))
    GL.glAttachShader(prog, compile_(fs, GL.GL_FRAGMENT_SHADER))
    GL.glLinkProgram(prog)
    if not GL.glGetProgramiv(prog, GL.GL_LINK_STATUS):
      raise RuntimeError(GL.glGetProgramInfoLog(prog).decode())
    cache = {}

    def loc(name):
      if name not in cache:
        cache[name] = GL.glGetUniformLocation(prog, name)
      return cache[name]
    return prog, loc

  def _make_vao(self, GL, vertices, indices):
    vao = GL.glGenVertexArrays(1)
    GL.glBindVertexArray(vao)
    vbo = GL.glGenBuffers(1)
    GL.glBindBuffer(GL.GL_ARRAY_BUFFER, vbo)
    GL.glBufferData(GL.GL_ARRAY_BUFFER, vertices.nbytes, vertices,
                    GL.GL_STATIC_DRAW)
    ebo = GL.glGenBuffers(1)
    GL.glBindBuffer(GL.GL_ELEMENT_ARRAY_BUFFER, ebo)
    GL.glBufferData(GL.GL_ELEMENT_ARRAY_BUFFER, indices.nbytes, indices,
                    GL.GL_STATIC_DRAW)
    stride = 44
    for loc_, size, off in ((0, 3, 0), (1, 3, 12), (2, 2, 24), (3, 3, 32)):
      GL.glEnableVertexAttribArray(loc_)
      GL.glVertexAttribPointer(loc_, size, GL.GL_FLOAT, False, stride,
                               ctypes.c_void_p(off))
    GL.glBindVertexArray(0)
    return vao, vbo, ebo

  def _upload_scene(self, GL, scene):
    self._free_gl(GL)
    for b in scene.batches:
      if b.indices is None or not len(b.indices):
        continue
      g = GLBatch()
      g.src = b
      g.vao, g.vbo, g.ebo = self._make_vao(GL, b.vertices, b.indices)
      self._gl_batches.append(g)
      b.vertices = None
      b.indices = None
    # Ground quad
    lo, hi = scene.bounds
    size = max(float(np.linalg.norm(hi - lo)) * 6, 20.0)
    c = (lo + hi) / 2
    y = lo[1] - max(1e-3, (hi[1] - lo[1]) * 0.001)
    quad = np.array([
      [c[0] - size, y, c[2] - size, 0, 1, 0, 0, 0, 1, 0, 0],
      [c[0] + size, y, c[2] - size, 0, 1, 0, 1, 0, 1, 0, 0],
      [c[0] + size, y, c[2] + size, 0, 1, 0, 1, 1, 1, 0, 0],
      [c[0] - size, y, c[2] + size, 0, 1, 0, 0, 1, 1, 0, 0],
    ], np.float32)
    self._ground = self._make_vao(GL, quad, np.array([0, 2, 1, 0, 3, 2],
                                                     np.uint32))
    self._ground_size = size
    self._rebuild_ranges()
    self._shadow_dirty = True

  def _upload_textures(self, GL, decoded):
    # Keep unchanged textures resident when a single sampler or skin file changes.
    stale = [k for k in self._gl_textures if decoded.get(k) is not self._uploaded.get(k)]
    if stale:
      GL.glDeleteTextures([self._gl_textures.pop(k) for k in stale])
    self._uploaded = decoded
    for name, res in decoded.items():
      if not res or name in self._gl_textures:
        continue
      w, h, rgba = res
      tex = GL.glGenTextures(1)
      GL.glBindTexture(GL.GL_TEXTURE_2D, tex)
      GL.glPixelStorei(GL.GL_UNPACK_ALIGNMENT, 1)
      GL.glTexImage2D(GL.GL_TEXTURE_2D, 0, GL.GL_RGBA8, w, h, 0,
                      GL.GL_RGBA, GL.GL_UNSIGNED_BYTE, rgba)
      GL.glGenerateMipmap(GL.GL_TEXTURE_2D)
      nearest = name == MISSING
      GL.glTexParameteri(GL.GL_TEXTURE_2D, GL.GL_TEXTURE_MIN_FILTER,
                         GL.GL_NEAREST_MIPMAP_LINEAR if nearest
                         else GL.GL_LINEAR_MIPMAP_LINEAR)
      GL.glTexParameteri(GL.GL_TEXTURE_2D, GL.GL_TEXTURE_MAG_FILTER,
                         GL.GL_NEAREST if nearest else GL.GL_LINEAR)
      GL.glTexParameteri(GL.GL_TEXTURE_2D, GL.GL_TEXTURE_WRAP_S, GL.GL_REPEAT)
      GL.glTexParameteri(GL.GL_TEXTURE_2D, GL.GL_TEXTURE_WRAP_T, GL.GL_REPEAT)
      self._gl_textures[name] = tex

  def _free_gl(self, GL):
    for g in self._gl_batches:
      GL.glDeleteVertexArrays(1, [g.vao])
      GL.glDeleteBuffers(2, [g.vbo, g.ebo])
    self._gl_batches = []
    if self._ground:
      GL.glDeleteVertexArrays(1, [self._ground[0]])
      GL.glDeleteBuffers(2, [self._ground[1], self._ground[2]])
      self._ground = None

  def _rebuild_ranges(self):
    for g in self._gl_batches:
      out = []
      for mi, off, cnt in g.src.ranges:
        if cnt == 0 or (mi == -1 and not self.show_ghosts) or \
            (mi == DRIVER_RANGE and not self.show_driver) or \
            (mi >= 0 and (mi >= len(self.visible) or not self.visible[mi])):
          continue
        sel = mi in self.selected
        if out and out[-1][0] + out[-1][1] == off and out[-1][2] == sel:
          out[-1][1] += cnt
        else:
          out.append([off, cnt, sel])
      g.draw_ranges = out

  # Matrices
  def _camera(self):
    w = max(self.width(), 1)
    h = max(self.height(), 1)
    cp = math.cos(self.pitch)
    direction = np.array([cp * math.sin(self.yaw), math.sin(self.pitch),
                          cp * math.cos(self.yaw)])
    eye = self.target + direction * self.distance
    near = max(self.distance * 0.005, self.radius * 0.0005, 0.001)
    far = self.distance + self.radius * 12 + 50
    proj = _perspective(45.0, w / h, near, far)
    view = _look_at(eye, self.target, np.array([0, 1.0, 0]))
    return proj @ view, eye

  def _light_matrix(self):
    lo, hi = self.scene.bounds
    c = (lo + hi) / 2
    r = max(float(np.linalg.norm(hi - lo)) / 2, 0.01) * 1.05
    eye = c + self.SUN * r * 3
    view = _look_at(eye, c, np.array([0, 1.0, 0]))
    return _ortho(-r, r, -r, r, r * 0.5, r * 5.5) @ view

  # Rendering
  def _ensure_shadow_fbo(self, GL):
    if self._shadow_fbo is not None:
      return
    self._shadow_tex = GL.glGenTextures(1)
    GL.glBindTexture(GL.GL_TEXTURE_2D, self._shadow_tex)
    GL.glTexImage2D(GL.GL_TEXTURE_2D, 0, GL.GL_DEPTH_COMPONENT24,
                    SHADOW_SIZE, SHADOW_SIZE, 0, GL.GL_DEPTH_COMPONENT,
                    GL.GL_FLOAT, None)
    for k, v in ((GL.GL_TEXTURE_MIN_FILTER, GL.GL_LINEAR),
                 (GL.GL_TEXTURE_MAG_FILTER, GL.GL_LINEAR),
                 (GL.GL_TEXTURE_WRAP_S, GL.GL_CLAMP_TO_EDGE),
                 (GL.GL_TEXTURE_WRAP_T, GL.GL_CLAMP_TO_EDGE),
                 (GL.GL_TEXTURE_COMPARE_MODE, GL.GL_COMPARE_REF_TO_TEXTURE),
                 (GL.GL_TEXTURE_COMPARE_FUNC, GL.GL_LEQUAL)):
      GL.glTexParameteri(GL.GL_TEXTURE_2D, k, v)
    self._shadow_fbo = GL.glGenFramebuffers(1)
    GL.glBindFramebuffer(GL.GL_FRAMEBUFFER, self._shadow_fbo)
    GL.glFramebufferTexture2D(GL.GL_FRAMEBUFFER, GL.GL_DEPTH_ATTACHMENT,
                              GL.GL_TEXTURE_2D, self._shadow_tex, 0)
    GL.glDrawBuffer(GL.GL_NONE)
    GL.glReadBuffer(GL.GL_NONE)

  def _render_shadow(self, GL, light_vp):
    self._ensure_shadow_fbo(GL)
    GL.glBindFramebuffer(GL.GL_FRAMEBUFFER, self._shadow_fbo)
    GL.glViewport(0, 0, SHADOW_SIZE, SHADOW_SIZE)
    GL.glEnable(GL.GL_DEPTH_TEST)
    GL.glDepthFunc(GL.GL_LESS)
    GL.glDepthMask(GL.GL_TRUE)
    GL.glDisable(GL.GL_BLEND)
    GL.glPolygonMode(GL.GL_FRONT_AND_BACK, GL.GL_FILL)
    GL.glClear(GL.GL_DEPTH_BUFFER_BIT)
    prog, loc = self._programs['depth']
    GL.glUseProgram(prog)
    GL.glUniformMatrix4fv(loc('uLightViewProj'), 1, GL.GL_TRUE,
                          light_vp.astype(np.float32))
    GL.glEnable(GL.GL_POLYGON_OFFSET_FILL)
    GL.glPolygonOffset(1.5, 4.0)
    for g in self._gl_batches:
      m = g.src.material
      if g.src.ghost or (m is not None and m.blend == kn5.BLEND_ALPHA):
        continue
      GL.glBindVertexArray(g.vao)
      for off, cnt, _sel in g.draw_ranges:
        GL.glDrawElements(GL.GL_TRIANGLES, cnt, GL.GL_UNSIGNED_INT,
                          ctypes.c_void_p(off * 4))
    GL.glDisable(GL.GL_POLYGON_OFFSET_FILL)
    self._shadow_dirty = False

  def paintGL(self):
    from OpenGL import GL
    GL.glClearColor(0.12, 0.13, 0.15, 1.0)
    GL.glClear(GL.GL_COLOR_BUFFER_BIT | GL.GL_DEPTH_BUFFER_BIT)
    if self._programs is None:
      return
    if self._pending_scene is not None:
      self._upload_scene(GL, self._pending_scene)
      self._pending_scene = None
    if self._pending_textures is not None:
      self._upload_textures(GL, self._pending_textures)
      self._pending_textures = None
    self._render(GL, self.defaultFramebufferObject())

  def _render(self, GL, target_fbo, size=None):
    if not self._gl_batches or self.scene is None:
      return
    ratio = self.devicePixelRatioF()
    w, h = size or (int(self.width() * ratio), int(self.height() * ratio))
    vp, eye = self._camera()
    light_vp = self._light_matrix()
    if self.shadows and self.lit and self._shadow_dirty:
      self._render_shadow(GL, light_vp)
    GL.glBindFramebuffer(GL.GL_FRAMEBUFFER, target_fbo)
    GL.glViewport(0, 0, w, h)
    GL.glEnable(GL.GL_DEPTH_TEST)
    GL.glDepthFunc(GL.GL_LESS)
    GL.glDepthMask(GL.GL_TRUE)
    GL.glClear(GL.GL_COLOR_BUFFER_BIT | GL.GL_DEPTH_BUFFER_BIT)

    # Background
    prog, loc = self._programs['sky']
    GL.glUseProgram(prog)
    GL.glUniformMatrix4fv(loc('uInvViewProj'), 1, GL.GL_TRUE,
                          np.linalg.inv(vp).astype(np.float32))
    GL.glUniform3f(loc('uSunDir'), *self.SUN)
    GL.glUniform1i(loc('uStudio'), int(self.environment != 'sky'))
    GL.glDepthMask(GL.GL_FALSE)
    GL.glBindVertexArray(self._sky_vao)
    GL.glDrawArrays(GL.GL_TRIANGLES, 0, 3)
    GL.glDepthMask(GL.GL_TRUE)

    prog, loc = self._programs['main']
    GL.glUseProgram(prog)
    GL.glUniformMatrix4fv(loc('uViewProj'), 1, GL.GL_TRUE, vp.astype(np.float32))
    GL.glUniformMatrix4fv(loc('uLightViewProj'), 1, GL.GL_TRUE,
                          light_vp.astype(np.float32))
    GL.glUniform3f(loc('uEye'), *eye)
    GL.glUniform3f(loc('uSunDir'), *self.SUN)
    GL.glUniform1i(loc('uDiffuse'), 0)
    GL.glUniform1i(loc('uNormalMap'), 1)
    GL.glUniform1i(loc('uMaps'), 2)
    GL.glUniform1i(loc('uShadow'), 3)
    GL.glUniform1i(loc('uDetail'), 4)
    GL.glUniform1i(loc('uLit'), int(self.lit))
    GL.glUniform1i(loc('uGameShading'), int(self.game_shading))
    GL.glUniform1f(loc('uSheen'), self.sheen)
    use_shadow = self.shadows and self.lit and self._shadow_tex is not None
    GL.glUniform1i(loc('uShadows'), int(use_shadow))
    GL.glActiveTexture(GL.GL_TEXTURE3)
    GL.glBindTexture(GL.GL_TEXTURE_2D, self._shadow_tex or 0)
    GL.glUniform1i(loc('uGround'), 0)
    GL.glPolygonMode(GL.GL_FRONT_AND_BACK,
                     GL.GL_LINE if self.wireframe else GL.GL_FILL)

    ghosts = [g for g in self._gl_batches if g.src.ghost]
    opaque = [g for g in self._gl_batches if not g.src.ghost and
              not (g.src.material and g.src.material.blend == kn5.BLEND_ALPHA)]
    blended = [g for g in self._gl_batches
               if g not in opaque and not g.src.ghost]
    GL.glUniform1i(loc('uGhost'), 0)
    GL.glDisable(GL.GL_BLEND)
    if self.cull_back:
      GL.glEnable(GL.GL_CULL_FACE)
      GL.glCullFace(GL.GL_BACK)
      GL.glFrontFace(GL.GL_CCW)
    for g in opaque:
      self._draw(GL, loc, g)
    GL.glDisable(GL.GL_CULL_FACE)

    if self.ground and self._ground and not self.wireframe:
      GL.glUniform1i(loc('uGround'), 1)
      GL.glUniform1f(loc('uGroundSize'), self._ground_size)
      self._set_material(GL, loc, None)
      GL.glUniform1i(loc('uHighlight'), 0)
      GL.glBindVertexArray(self._ground[0])
      GL.glDrawElements(GL.GL_TRIANGLES, 6, GL.GL_UNSIGNED_INT,
                        ctypes.c_void_p(0))
      GL.glUniform1i(loc('uGround'), 0)

    GL.glEnable(GL.GL_BLEND)
    GL.glBlendFunc(GL.GL_SRC_ALPHA, GL.GL_ONE_MINUS_SRC_ALPHA)
    GL.glDepthMask(GL.GL_FALSE)
    if self.cull_back:
      GL.glEnable(GL.GL_CULL_FACE)
    for g in blended:
      self._draw(GL, loc, g)
    GL.glDisable(GL.GL_CULL_FACE)
    if ghosts and self.show_ghosts:
      GL.glUniform1i(loc('uGhost'), 1)
      for g in ghosts:
        GL.glBindVertexArray(g.vao)
        for off, cnt, _sel in g.draw_ranges:
          GL.glDrawElements(GL.GL_TRIANGLES, cnt, GL.GL_UNSIGNED_INT,
                            ctypes.c_void_p(off * 4))
      GL.glUniform1i(loc('uGhost'), 0)
    GL.glDepthMask(GL.GL_TRUE)
    GL.glDisable(GL.GL_BLEND)
    GL.glPolygonMode(GL.GL_FRONT_AND_BACK, GL.GL_FILL)
    GL.glBindVertexArray(0)

  def _bind(self, GL, unit, name):
    tex = None
    if name is not None:
      tex = self._gl_textures.get(name)
      if tex is None:
        tex = self._gl_textures.get(MISSING)
    GL.glActiveTexture(GL.GL_TEXTURE0 + unit)
    GL.glBindTexture(GL.GL_TEXTURE_2D, tex or 0)
    return tex is not None

  def _set_material(self, GL, loc, m):
    """Uploads the uniforms of a kn5.Material (None = neutral grey)."""
    def tex_name(sampler):
      if m is None:
        return None
      t = m.texture(sampler)
      return t if t else None

    diffuse = tex_name('txDiffuse') if self.use_textures else None
    if m is not None and self.use_textures and diffuse is None:
      # No diffuse texture: the game renders these white; show the checker
      # so the problem is visible.
      diffuse = MISSING
    colour = self._colour if m is self._colour_source else None
    if colour is not None:
      diffuse = None
    normal = tex_name('txNormal') if self.use_textures else None
    maps = tex_name('txMaps') if self.use_textures else None
    GL.glUniform1i(loc('uHasDiffuse'), int(self._bind(GL, 0, diffuse)))
    GL.glUniform1i(loc('uHasNormal'), int(self._bind(GL, 1, normal)
                                          and normal in self._gl_textures))
    GL.glUniform1i(loc('uHasMaps'), int(self._bind(GL, 2, maps)
                                        and maps in self._gl_textures))
    GL.glUniform1f(loc('uMapsDefault'), convert.maps_default(m))
    detail = tex_name('txDetail') if self.use_textures else None
    enabled = detail in self._gl_textures and _prop(m, 'useDetail', 0) > 0.5
    if enabled:
      self._bind(GL, 4, detail)
    GL.glUniform1i(loc('uUseDetail'), int(enabled))
    GL.glUniform1f(loc('uDetailScale'), _prop(m, 'detailUVMultiplier', 1))
    GL.glUniform1f(loc('uSunSpec'), _prop(m, 'sunSpecular', 0))
    GL.glUniform1f(loc('uSunExp'), _prop(m, 'sunSpecularEXP', 400))
    GL.glUniform1f(loc('uCutoff'), _prop(m, 'ksAlphaRef', 0.5))
    GL.glUniform4f(loc('uBaseColor'), *(colour or (0.72, 0.72, 0.74, 1.0)))
    blend = m is not None and m.blend == kn5.BLEND_ALPHA
    atest = m is not None and (m.alpha_tested or
                               m.blend == kn5.BLEND_ALPHA_TO_COVERAGE)
    GL.glUniform1i(loc('uBlend'), int(blend))
    GL.glUniform1i(loc('uAlphaTest'), int(atest and diffuse is not None))
    GL.glUniform1f(loc('uKsAmbient'), _prop(m, 'ksAmbient', 0.45))
    GL.glUniform1f(loc('uKsDiffuse'), _prop(m, 'ksDiffuse', 0.45))
    GL.glUniform1f(loc('uKsSpecular'), _prop(m, 'ksSpecular', 0.05))
    GL.glUniform1f(loc('uKsSpecularExp'), _prop(m, 'ksSpecularEXP', 20.0))
    em = m.prop('ksEmissive') if m is not None else None
    ev = em.c if em is not None else (0.0, 0.0, 0.0)
    GL.glUniform3f(loc('uEmissive'), *[float(x) for x in ev])
    has_fresnel = m is not None and m.prop('fresnelMaxLevel') is not None
    GL.glUniform1i(loc('uReflective'), int(has_fresnel))
    if m is not None and m.blend == kn5.BLEND_ALPHA:
      # The shader returns premultiplied colour for game-like glass.
      if self.game_shading and has_fresnel and self.lit:
        GL.glBlendFunc(GL.GL_ONE, GL.GL_ONE_MINUS_SRC_ALPHA)
      else:
        GL.glBlendFunc(GL.GL_SRC_ALPHA, GL.GL_ONE_MINUS_SRC_ALPHA)
    GL.glUniform1i(loc('uAdditive'), int(_prop(m, 'isAdditive', 0.0) > 0.5))
    GL.glUniform1f(loc('uFresnelC'), _prop(m, 'fresnelC', 0.0))
    GL.glUniform1f(loc('uFresnelExp'), _prop(m, 'fresnelEXP', 5.0))
    GL.glUniform1f(loc('uFresnelMax'), _prop(m, 'fresnelMaxLevel', 0.0))

  def _draw(self, GL, loc, g):
    if not g.draw_ranges:
      return
    mat = g.src.material
    self._set_material(GL, loc, self._preview if mat is self._preview_source else mat)
    GL.glBindVertexArray(g.vao)
    for off, cnt, sel in g.draw_ranges:
      GL.glUniform1i(loc('uHighlight'), 1 if sel else 0)
      GL.glDrawElements(GL.GL_TRIANGLES, cnt, GL.GL_UNSIGNED_INT,
                        ctypes.c_void_p(off * 4))

  def _pick(self, point):
    """Shift the viewport so the clicked pixel lands in a 1x1 depth buffer."""
    if not self._gl_batches or self._pending_scene is not None:
      return None
    from OpenGL import GL
    from PySide6.QtOpenGL import QOpenGLFramebufferObject
    ratio = self.devicePixelRatioF()
    w, h = int(self.width() * ratio), int(self.height() * ratio)
    x, y = int(point.x() * ratio), h - 1 - int(point.y() * ratio)
    if not (0 <= x < w and 0 <= y < h):
      return None
    self.makeCurrent()
    dither = GL.glIsEnabled(GL.GL_DITHER)
    fbo = None
    try:
      fbo = QOpenGLFramebufferObject(1, 1, QOpenGLFramebufferObject.Depth)
      if not fbo.bind():
        return None
      GL.glViewport(-x, -y, w, h)
      GL.glDisable(GL.GL_DITHER)
      GL.glDisable(GL.GL_BLEND)
      GL.glEnable(GL.GL_DEPTH_TEST)
      GL.glDepthMask(GL.GL_TRUE)
      GL.glClearColor(0, 0, 0, 0)
      GL.glClear(GL.GL_COLOR_BUFFER_BIT | GL.GL_DEPTH_BUFFER_BIT)
      program, loc = self._programs['pick']
      GL.glUseProgram(program)
      vp, _ = self._camera()
      GL.glUniformMatrix4fv(loc('uViewProj'), 1, GL.GL_TRUE, vp.astype(np.float32))
      GL.glUniform1i(loc('uDiffuse'), 0)
      for g in self._gl_batches:
        if g.src.ghost:
          continue
        mat = g.src.material
        cutoff = 0.0
        if mat and self.use_textures and self._bind(GL, 0, mat.texture('txDiffuse')):
          if mat.alpha_tested or mat.blend == kn5.BLEND_ALPHA_TO_COVERAGE:
            cutoff = _prop(mat, 'ksAlphaRef', 0.5)
          elif mat.blend == kn5.BLEND_ALPHA and not mat.prop('fresnelMaxLevel'):
            cutoff = 0.001
        GL.glUniform1f(loc('uCutoff'), cutoff)
        GL.glBindVertexArray(g.vao)
        # Draw individual meshes even when the colour pass merges their ranges.
        for mi, off, count in g.src.ranges:
          if mi >= 0 and count and self.visible[mi]:
            GL.glUniform1i(loc('uId'), mi + 1)
            GL.glDrawElements(GL.GL_TRIANGLES, count, GL.GL_UNSIGNED_INT,
                              ctypes.c_void_p(off * 4))
      pixel = GL.glReadPixels(0, 0, 1, 1, GL.GL_RGBA, GL.GL_UNSIGNED_BYTE)
      index = int.from_bytes(bytes(pixel)[:3], 'little') - 1
      if 0 <= index < len(self.scene.mesh_nodes):
        return self.scene.mesh_nodes[index]
    finally:
      GL.glBindVertexArray(0)
      GL.glUseProgram(0)
      if dither:
        GL.glEnable(GL.GL_DITHER)
      GL.glBindFramebuffer(GL.GL_FRAMEBUFFER, self.defaultFramebufferObject())
      GL.glViewport(0, 0, w, h)
      del fbo
      self.doneCurrent()

  # Input
  def mousePressEvent(self, e):
    self._last = e.position()
    self._button = e.button()
    self._click = self._last if e.button() == Qt.LeftButton and not (
      e.modifiers() & Qt.ShiftModifier) else None

  def mouseReleaseEvent(self, e):
    start, self._click = self._click, None
    self._last = None
    if start is not None and e.button() == Qt.LeftButton and (
        e.position() - start).manhattanLength() < QtWidgets.QApplication.startDragDistance():
      self.mesh_clicked.emit(self._pick(e.position()), bool(e.modifiers() & Qt.ControlModifier))

  def mouseMoveEvent(self, e):
    if self._last is None:
      return
    if self._click is not None:
      if (e.position() - self._click).manhattanLength() < QtWidgets.QApplication.startDragDistance():
        return
      self._click = None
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
    wire, self.wireframe = self.wireframe, False
    ground, self.ground = self.ground, False
    self._render(GL, fbo.handle(), (size.width(), size.height()))
    self.wireframe, self.ground = wire, ground
    fbo.bind()
    x = int(e.position().x() * ratio)
    y = int((self.height() - e.position().y()) * ratio)
    depth = GL.glReadPixels(x, y, 1, 1, GL.GL_DEPTH_COMPONENT, GL.GL_FLOAT)
    depth = float(np.asarray(depth).ravel()[0])
    fbo.release()
    del fbo
    self.doneCurrent()
    if depth >= 1.0:
      return
    vp, eye = self._camera()
    ndc = np.array([2 * e.position().x() / self.width() - 1,
                    1 - 2 * e.position().y() / self.height(),
                    2 * depth - 1, 1.0])
    world = np.linalg.inv(vp) @ ndc
    world = world[:3] / world[3]
    self.target = world
    self.distance = max(float(np.linalg.norm(eye - world)) * 0.6,
                        self.radius * 0.002)
    self.update()

  def keyPressEvent(self, e):
    if e.key() == Qt.Key_F:
      self.frame()
    else:
      super().keyPressEvent(e)
