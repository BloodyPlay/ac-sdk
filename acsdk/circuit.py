"""Read a local track KN5 in pit coordinates for the daylight preview."""
from collections import defaultdict
from dataclasses import dataclass
from pathlib import Path

import numpy as np
from PIL import Image

from . import kn5
from .dds import open_texture


@dataclass
class Circuit:
  parts: list
  textures: dict


def _surface(vertices, indices):
  # Interpolate road height at the pit marker. The marker itself is above ground.
  p = vertices[indices.reshape(-1, 3), :3]
  p = p[(p[:, :, 0].min(1) <= 0) & (p[:, :, 0].max(1) >= 0) &
        (p[:, :, 2].min(1) <= 0) & (p[:, :, 2].max(1) >= 0)]
  for a, b, c in p:
    axes = np.stack((b - a, c - a), 1)[[0, 2]]
    if abs(np.linalg.det(axes)) < 1e-8:
      continue
    u, v = np.linalg.solve(axes, -a[[0, 2]])
    if u >= 0 and v >= 0 and u + v <= 1:
      yield float(a[1] + u * (b[1] - a[1]) + v * (c[1] - a[1]))


def load(path):
  model = kn5.read(str(path))
  markers = {n.name: w for n, w, _ in model.root.walk() if not n.is_mesh}
  pit = markers.get('AC_PIT_0', markers.get('AC_START_0'))
  if pit is None:
    raise ValueError('Track has no AC_PIT_0 or AC_START_0')
  local = np.linalg.inv(pit)
  groups = defaultdict(list)
  heights = []
  for node, w, _ in model.meshes():
    if not (node.active and node.visible and node.renderable and len(node.indices)):
      continue
    if node.name.startswith('AC_') or not 0 <= node.material < len(model.materials):
      continue
    mat = model.materials[node.material]
    if mat.shader == 'ksGrass' or not mat.texture('txDiffuse'):
      continue
    m = (w @ local).astype(np.float32)
    a = node.vertices
    v = np.zeros((len(a), 11), np.float32)
    v[:, :3] = a['pos'] @ m[:3, :3] + m[3, :3]
    v[:, 3:6] = a['normal'] @ m[:3, :3]
    v[:, 6:8] = a['uv']
    i = node.indices.astype(np.uint32)
    if i.max() >= len(v) or len(i) % 3:
      continue
    if not mat.blend:
      heights.extend(y for y in _surface(v, i) if -4 < y < .1)
    groups[node.material].append((v, i))
  if not groups:
    raise ValueError('No textured track geometry')
  height = max(heights, default=-.55)
  parts, names = [], set()
  for k in sorted(groups, key=lambda k: model.materials[k].blend == kn5.BLEND_ALPHA):
    mat = model.materials[k]
    vertices, indices = zip(*groups[k])
    offsets = np.cumsum([0] + [len(v) for v in vertices[:-1]])
    verts = np.concatenate(vertices)
    verts[:, 1] -= height
    idx = np.concatenate([i + np.uint32(start) for i, start in zip(indices, offsets)])
    name = mat.texture('txDiffuse').lower()
    detail = (mat.texture('txDetailR') or '').lower()
    names.update((name, detail))
    cut = mat.prop('ksAlphaRef')
    parts.append((verts, idx, name, detail,
                  cut.a if cut and mat.alpha_tested else 0.,
                  mat.blend == kn5.BLEND_ALPHA))
  textures = {}
  for tex in model.textures:
    if tex.name.lower() not in names:
      continue
    try:
      with open_texture(tex.data) as img:
        if max(img.size) > 2048:
          size = tuple(max(1, round(d * 2048 / max(img.size))) for d in img.size)
          img = Image.merge('RGBA', [band.resize(size, Image.Resampling.BOX)
                                     for band in img.convert('RGBA').split()])
        textures[tex.name.lower()] = (*img.size, img.convert('RGBA').tobytes())
    except (ValueError, OSError):
      continue
  return Circuit(parts, textures)


def drift_path(root):
  if root:
    path = Path(root) / 'content' / 'tracks' / 'drift' / 'drift.kn5'
    if path.is_file():
      return path
