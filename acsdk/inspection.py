"""Material recipes and opt-in inspection of a KN5 and its native lamps."""
import copy
import io
from PIL import Image
import numpy as np
from dataclasses import dataclass
import math
import re
from . import convert, effects, kn5, shaders, showroom
from .acdata import IniDoc


@dataclass(frozen=True)
class Recipe:
  rgba: tuple
  diffuse: float
  specular: float
  exponent: float
  reflection: float
  maximum: float
  glass: bool = False


PRESETS = {
  'Clear glass': Recipe((44,54,62,22), .12,.25,180,.035,.42,True),
  'Tinted glass': Recipe((24,32,40,82), .14,.25,180,.04,.45,True),
  'Headlight lens': Recipe((85,92,98,28), .15,.4,250,.05,.52,True),
  'Red lens': Recipe((166,10,8,98), .45,.35,180,.04,.46,True),
  'Front LED': Recipe((176,180,185,255), .55,.45,140,.12,.6),
  'Rear LED': Recipe((155,12,8,255), .6,.35,110,.09,.5),
  'Chrome': Recipe((140,145,150,255), .23,1,300,.76,1),
  'Carbon': Recipe((48,48,50,255), .45,.46,150,.13,.68),
  'Rubber': Recipe((42,42,42,255), .55,.05,12,.015,.08),
  'Matte plastic': Recipe((53,53,55,255), .58,.1,24,.03,.15),
  'Gloss plastic': Recipe((35,35,37,255), .48,.48,130,.09,.55),
}


def _targets(model, nodes):
  ids = {id(n) for n in nodes}
  users = {}
  for n, _, _ in model.meshes():
    users.setdefault(n.material, []).append(n)
  names = {m.name.casefold() for m in model.materials}
  for index, meshes in users.items():
    selected = [n for n in meshes if id(n) in ids]
    if not selected or not 0 <= index < len(model.materials):
      continue
    mat = model.materials[index]
    if len(selected) != len(meshes):
      mat = copy.deepcopy(mat)
      i = 1
      while f'{mat.name}_sdk{i}'.casefold() in names:
        i += 1
      mat.name += f'_sdk{i}'
      names.add(mat.name.casefold())
      for n in selected:
        n.material = len(model.materials)
      model.materials.append(mat)
    yield mat, selected


def _colour(model, mat, rgba):
  if convert.diffuse_colour(model, mat) is None:
    mat.set_texture('txDiffuse', '')
  convert.set_diffuse_colour(model, mat, rgba)
  mat.samplers.sort(key=lambda s: s.name != 'txDiffuse')
  for i, sampler in enumerate(mat.samplers):
    sampler.slot = i


def apply(model, nodes, name, replace=False):
  for mat, meshes in _targets(model, nodes):
    apply_material(model,mat,meshes,name,replace)


def apply_material(model, mat, meshes, name, replace=False):
  spec = PRESETS[name]
  shaders.apply_preset(mat, 'ksPerPixelSimpleRefl' if spec.glass else 'ksPerPixelReflection')
  mat.blend = kn5.BLEND_ALPHA if spec.glass else kn5.BLEND_OPAQUE
  mat.alpha_tested = False
  mat.depth_mode = 0
  for n in meshes:
    n.transparent = spec.glass
  for key, value in dict(ksAmbient=.2 if spec.glass else .45, ksDiffuse=spec.diffuse,
                         ksSpecular=spec.specular, ksSpecularEXP=spec.exponent,
                         fresnelC=spec.reflection, fresnelEXP=5,
                         fresnelMaxLevel=spec.maximum).items():
    mat.set_prop(key, value)
  for key in ('isAdditive', 'useDetail', 'sunSpecular'):
    if mat.prop(key):
      mat.set_prop(key, 0)
  mat.set_prop('ksEmissive', 0).c = (0.,0.,0.)
  if replace or convert.diffuse_colour(model, mat) is not None:
    _colour(model, mat, spec.rgba)


@dataclass
class Finding:
  group: str
  mesh: kn5.Node
  message: str
  action: str
  section: str = ''
  key: str = ''


def fix(model, row):
  n = row.mesh
  if row.action == 'flag':
    n.transparent = model.materials[n.material].blend == kn5.BLEND_ALPHA
  elif row.action == 'insert':
    for mat, _ in _targets(model, [n]):
      mat.blend = kn5.BLEND_OPAQUE
      n.transparent = False
  elif row.action in ('clear', 'unlight', 'glare', 'fresnel'):
    for mat, _ in _targets(model, [n]):
      if row.action == 'unlight':
        mat.set_prop('ksEmissive', 0).c = (0.,0.,0.)
      elif row.action == 'fresnel':
        mat.set_prop('fresnelC', .06)
      elif row.action == 'clear':
        _colour(model, mat, PRESETS['Clear glass'].rgba)
      else:
        for key, limit in [('fresnelC',.06), ('fresnelMaxLevel',.5), ('ksAmbient',.3)]:
          if mat.prop(key) and mat.prop(key).a > limit:
            mat.set_prop(key, limit)
  else:
    raise ValueError('This finding requires manual review.')


def red(raw, row):
  if row.action != 'red':
    raise ValueError('Read only')
  text, enc = effects.decode(raw)
  doc = IniDoc(text)
  doc.set(row.section, row.key, '15,0,0' if row.section.startswith('BRAKE_')
          and row.key == 'COLOR' else '3,0,0')
  return doc.text().encode(enc)


def _uniform_alpha(model, mat):
  """Read a single alpha level only when it represents the whole texture."""
  tex = model.texture(mat.texture('txDiffuse') or '')
  if not tex:
    return None
  try:
    with Image.open(io.BytesIO(tex.data)) as image:
      if 'A' not in image.getbands():
        return 255 if image.mode == 'RGB' and 'transparency' not in image.info else None
      if image.width * image.height <= 1024**2:
        lo, hi = image.getchannel('A').getextrema()
        return lo if lo == hi else None
  except (OSError, ValueError, NotImplementedError, Image.DecompressionBombError):
    pass
  return None


def _reflection_opacity(mat, alpha):
  """Straight-on, single layer, embedded diffuse. Skins and CSP can override it."""
  if (mat.shader not in shaders.REFLECTION_SHADERS or mat.alpha_tested
      or alpha is None or alpha == 255 or not mat.texture('txDiffuse')):
    return ''
  additive = mat.prop('isAdditive')
  c, limit = mat.prop('fresnelC'), mat.prop('fresnelMaxLevel')
  if (additive and additive.a != 0) or not c or not limit:
    return ''
  f = min(c.a, limit.a, 1.)
  if not math.isfinite(f) or f <= .200001:
    return ''
  a = alpha / 255
  return f'{a:.0%} texture alpha, ~{a + (1 - a)*f:.0%} opacity head-on with Fresnel'


def insert_conflicts(model):
  """Conservative bounds test for an opaque alpha slot drawn after a lens."""
  covers = []
  kinds = {}
  opacity = {}
  for n, world, _ in model.meshes():
    if not (n.transparent and n.visible and n.renderable and n.active
            and 0 <= n.material < len(model.materials) and n.vertices is not None
            and len(n.vertices)):
      continue
    mat = model.materials[n.material]
    if mat.blend != kn5.BLEND_ALPHA or mat.alpha_tested or mat.depth_mode != 0:
      continue
    if n.material not in kinds:
      rgba = convert.diffuse_colour(model, mat)
      if rgba is not None:
        kinds[n.material] = 'cover' if 0 < rgba[3] < 255 else 'solid' if rgba[3] == 255 else ''
      else:
        kinds[n.material] = 'solid' if _uniform_alpha(model, mat) == 255 else ''
      if kinds[n.material] == 'cover':
        opacity[n.material] = _reflection_opacity(mat, rgba[3])
    kind = kinds[n.material]
    if not kind or (kind == 'solid' and not covers):
      continue
    points = n.vertices['pos'] @ world[:3,:3] + world[3,:3]
    lo, hi = points.min(0), points.max(0)
    if kind == 'cover':
      covers.append((lo, hi, n))
    elif mat.texture('txDiffuse') and model.texture(mat.texture('txDiffuse')) is not None:
      for a, b, lens in reversed(covers):
        if np.all(hi >= a) and np.all(lo <= b):
          message = f'Possible opaque insert drawn after {lens.name}'
          if opacity[lens.material]:
            message += f'. Cover has {opacity[lens.material]}'
          yield Finding('Transparency', n, message, 'insert')
          break


def scan(model, raw=b'', config='', packed=False):
  rows = list(insert_conflicts(model))
  inserts = {id(r.mesh) for r in rows}
  names = {}
  wheels = {}
  seen = {}
  for n, world, _ in model.root.walk() if model.root else ():
    if n.name.upper() in ('WHEEL_LF','WHEEL_RF','WHEEL_LR','WHEEL_RR'):
      wheels[n.name.upper()] = world[3,2]
    if not n.is_mesh:
      continue
    names.setdefault(n.name, []).append((n, world))
    if not 0 <= n.material < len(model.materials):
      continue
    m = model.materials[n.material]
    alpha = m.blend == kn5.BLEND_ALPHA
    if n.transparent != alpha:
      rows.append(Finding('Transparency', n, f'Transparent={n.transparent}, '
                          f'blend={kn5.BLEND_NAMES.get(m.blend, m.blend)}', 'flag'))
    p = m.prop('ksEmissive')
    if p and max(p.c) > .001:
      rows.append(Finding('Lights', n, 'Constant emission (may be intentional)', 'unlight'))
    if id(n) in inserts:
      continue
    if not alpha or 'mirror' in m.name.lower():
      continue
    glass = (m.shader == 'ksPerPixelSimpleRefl' or
             re.search('glass|window|windshield|windscreen|lens|vitra|vetro', m.name+' '+n.name, re.I))
    if not glass and m.shader not in shaders.REFLECTION_SHADERS:
      continue
    if n.material not in seen:
      colour = convert.diffuse_colour(model, m)
      level = colour[3] if colour else _uniform_alpha(model, m)
      seen[n.material] = colour, level, _reflection_opacity(m, level)
    rgba, level, opacity = seen[n.material]
    if opacity and n.transparent:
      rows.append(Finding('Glass', n, opacity, 'fresnel'))
    if not glass:
      continue
    if rgba is None and level == 255:
      rows.append(Finding('Glass', n, 'Diffuse bitmap has no usable transparency', 'clear'))
    if rgba and (rgba[3] > 120 or (min(rgba[:3]) > 140 and rgba[3] > 55)):
      rows.append(Finding('Glass', n, f'Possible haze, diffuse RGBA {rgba}', 'clear'))
    if not opacity and any(m.prop(k) and m.prop(k).a > limit for k, limit in
                           [('fresnelC',.2), ('fresnelMaxLevel',1), ('ksAmbient',.85)]):
      rows.append(Finding('Glass', n, 'Strong reflection or ambient light', 'glare'))
  if raw:
    rows.extend(_lamps(raw, config, packed, names, wheels))
  return rows


def _lamps(raw, config, packed, names, wheels):
  text = effects.decode(raw)[0]
  doc = IniDoc(text)
  headers = re.findall(r'(?m)^[ \t]*\[\s*([^\]]+?)\s*\]', text)
  csp = showroom.read_lamps('', config, set(names))
  for sec in doc.sections:
    if not re.fullmatch(r'(LIGHT|BRAKE)_\d+', sec):
      continue
    name = doc.get(sec, 'NAME', '')
    if len(names.get(name, [])) != 1:
      continue
    n, world = names[name][0]
    if any(name in csp[k] for k in ('reverse','left','right','high','extra')):
      continue
    if re.search('reverse|back.?up|plate|licen|number|turn|indicator|cockpit|dash|interior', name, re.I):
      continue
    if len(wheels) != 4 or not len(n.vertices):
      continue
    front = (wheels['WHEEL_LF'] + wheels['WHEEL_RF']) / 2
    rear = (wheels['WHEEL_LR'] + wheels['WHEEL_RR']) / 2
    span = rear - front
    z = n.vertices['pos'].mean(axis=0) @ world[:3,2] + world[3,2]
    if abs(span) < .1 or not (z - rear) / span > .05:
      continue
    for key in (('COLOR','OFF_COLOR') if sec.startswith('BRAKE') else ('COLOR',)):
      try:
        rgb = list(map(float, doc.get(sec, key, '').split(',')))
      except ValueError:
        continue
      if len(rgb) != 3 or not all(map(math.isfinite, rgb)) or min(rgb) <= .65 * max(rgb):
        continue
      keys = [entry.key for entry in doc.section_entries(sec)]
      ambiguous = headers.count(sec) != 1 or keys.count('NAME') != 1 or keys.count(key) != 1
      reason = ('data.acd' if packed else 'CSP override' if name in csp['head'] or name in csp['brake']
                else 'duplicate section' if ambiguous else '')
      yield Finding('Lights', n, f'{sec} {key} looks white behind rear axle'
                    + (f' ({reason})' if reason else ''), '' if reason else 'red', sec, key)
