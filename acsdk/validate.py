"""Checks shared by the editor and command line."""

from dataclasses import dataclass
from io import BytesIO
import struct
from typing import Literal

from PIL import Image

from . import kn5, shaders


@dataclass(frozen=True)
class Issue:
  level: Literal['error', 'warning', 'info']
  message: str
  target: str


_REQUIRED = {
  'generic': (),
  'car': ('WHEEL_LF', 'WHEEL_RF', 'WHEEL_LR', 'WHEEL_RR'),
  'track': ('AC_START_0', 'AC_PIT_0', 'AC_TIME_0_L', 'AC_TIME_0_R'),
}


def _oversized(data):
  # Read DDS dimensions even for compression formats Pillow cannot decode.
  if data.startswith(b'DDS ') and len(data) >= 20:
    return max(struct.unpack_from('<II', data, 12)) > 4096
  try:
    with Image.open(BytesIO(data)) as image:
      return max(image.size) > 4096
  except Image.DecompressionBombError:
    return True
  except (OSError, ValueError, SyntaxError, NotImplementedError):
    return False


def validate(model: kn5.KN5, profile: str = 'generic') -> list[Issue]:
  if profile not in _REQUIRED:
    raise ValueError(f'Unknown profile {profile!r}')
  issues = []

  def check_name(kind, name):
    if not name.isascii():
      issues.append(Issue('warning', f'Non-ASCII {kind} name', name))

  for tex in model.textures:
    check_name('texture', tex.name)
    if not tex.name.lower().endswith('.dds') or not tex.data.startswith(b'DDS '):
      issues.append(Issue('warning', 'Texture is not DDS', tex.name))
    if _oversized(tex.data):
      issues.append(Issue('warning', 'Texture exceeds 4096 pixels', tex.name))

  for mat in model.materials:
    check_name('material', mat.name)
    if mat.shader not in shaders.PRESETS:
      issues.append(Issue('warning', f'Unknown shader {mat.shader}', mat.name))
    if not mat.texture('txDiffuse'):
      issues.append(Issue('warning', 'Missing txDiffuse', mat.name))
    if mat.blend == kn5.BLEND_ALPHA and model is not None:
      from .convert import diffuse_colour
      rgba = diffuse_colour(model, mat)
      if rgba is not None and rgba[3] < 250 and max(rgba[:3]) >= 128:
        issues.append(Issue('warning', 'See-through material with a light colour '
                            '#{:02x}{:02x}{:02x} at {:.0f} % opacity: it is lit like '
                            'a white film and looks milky in the game. AC glass is '
                            'dark (black or dark grey at 30-60 % opacity); the '
                            'shine comes from the reflection. Change it in '
                            'Diffuse colour (alpha channel = opacity).'.format(
                              *rgba[:3], rgba[3] / 2.55), mat.name))
    from .convert import missing_neutral_samplers, missing_samplers
    lacking = missing_samplers(mat)
    filled = missing_neutral_samplers(mat)
    if filled:
      issues.append(Issue('info', f'{mat.shader} reads {", ".join(filled)}, '
                          'which this material lacks: Save/Export adds a '
                          'neutral one.', mat.name))
    if 'txMaps' in lacking and 'txMaps' not in filled:
      issues.append(Issue('warning', f'{mat.shader} without txMaps: no '
                          'specular or reflections in the game (shown so). Add '
                          'a txMaps texture if it should shine.', mat.name))
    for sampler in mat.samplers:
      if sampler.texture and model.texture(sampler.texture) is None:
        issues.append(Issue('error', f'{sampler.name} references missing texture '
                            f'{sampler.texture}', mat.name))

  from .inspection import insert_conflicts
  for finding in insert_conflicts(model):
    issues.append(Issue('warning', finding.message + '. Review in F7 > Transparency.', finding.mesh.name))

  names = set()
  seen = set()
  surfaces = []
  for node, _, path in model.root.walk() if model.root else ():
    check_name('node', node.name)
    # A NODE and its mesh child sharing a name is the normal ksEditor
    # layout, so only names repeated within the same kind are reported.
    key = (node.name, node.is_mesh)
    if key in seen:
      issues.append(Issue('warning', 'Duplicate node name', path))
    seen.add(key)
    names.add(node.name)
    if not node.is_mesh:
      continue
    if node.name[:1].isdigit():
      surfaces.append(node.name)
    count = len(node.vertices) if node.vertices is not None else 0
    if count > kn5.MAX_VERTICES:
      issues.append(Issue('error', f'Mesh exceeds {kn5.MAX_VERTICES} vertices', path))
    indices = node.indices
    if indices is None or indices.size < 3:
      issues.append(Issue('warning', 'Mesh has no triangles', path))
    if indices is not None and indices.size and (indices.min() < 0 or indices.max() >= count):
      issues.append(Issue('error', 'Vertex index out of range', path))
    if not 0 <= node.material < len(model.materials):
      issues.append(Issue('error', 'Material index out of range', path))

  for name in _REQUIRED[profile]:
    if name not in names:
      issues.append(Issue('warning', f'Missing node {name}', name))
  if profile == 'track':
    listing = ', '.join(surfaces) or 'none'
    issues.append(Issue('info', f'Physical surface meshes: {listing}', 'track'))
  return issues
