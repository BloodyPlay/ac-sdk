"""Familiar material controls (roughness, metallic, …) on top of AC's values.

Assetto Corsa's car shaders are not PBR: they have a Blinn-Phong highlight
(ksSpecular, ksSpecularEXP), a sharper sun glint (sunSpecular,
sunSpecularEXP) and a Fresnel reflection of the environment (fresnelC
straight on, rising to fresnelMaxLevel at grazing angles). These controls
are a translation, written straight into those values, and read back from
them, so the shader properties stay the truth and can still be edited:

  Brightness   ksDiffuse; ksAmbient keeps its ratio to it (1:1 if none)
  Highlight    ksSpecular
  Roughness    ksSpecularEXP = 2 * 200^(1 - r): 0 -> 400 (mirror-like),
               0.5 -> 28, 1 -> 2 (broad); sunSpecularEXP = 4x that
  Reflections  fresnelMaxLevel (strongest reflection)
  Metallic     fresnelC as a share of fresnelMaxLevel: 0 = dielectric
               (5 % straight on, like paint or plastic), 1 = metal (full
               reflection at every angle)

AC cannot blur reflections, so a rough material is best given low
Reflections as well.
"""

from __future__ import annotations

import math

# Short meanings for the property table.
MEANINGS = {
  'ksAmbient': 'Brightness in shade',
  'ksDiffuse': 'Brightness in light',
  'ksSpecular': 'Highlight strength',
  'ksSpecularEXP': 'Highlight sharpness (gloss)',
  'ksEmissive': 'Glow (colour in C)',
  'ksAlphaRef': 'Cut-out threshold',
  'fresnelC': 'Reflection straight on',
  'fresnelEXP': 'Reflection growth to the edges',
  'fresnelMaxLevel': 'Strongest reflection',
  'isAdditive': 'Car paint reflection (1) / blended (0)',
  'useDetail': 'Use detail texture',
  'detailUVMultiplier': 'Detail texture tiling',
  'sunSpecular': 'Sun glint strength',
  'sunSpecularEXP': 'Sun glint sharpness',
  'nmObjectSpace': 'Normal map in object space',
  'damageZones': 'Damage zones',
  'boh': 'Unused',
  'blurLevel': 'Set by the game (motion blur)',
  'dirtyLevel': 'Set by the game (dirt)',
  'detailScale': 'Detail textures tiling',
  'magicMult': 'Detail blend strength',
  'diffuseMult': 'Diffuse texture tiling',
  'normalMult': 'Normal map tiling',
  'glowMult': 'Glow strength (hot brakes)',
  'emSkipDiffuseMap': 'Ignore diffuse colour for emissive areas',
  'multR': 'Red layer tiling',
  'multG': 'Green layer tiling',
  'multB': 'Blue layer tiling',
  'multA': 'Alpha layer tiling',
}

_EXP_MIN, _EXP_RANGE = 2.0, 200.0
_SUN_RATIO = 4.0
_DIELECTRIC = 0.05

CONTROLS = (
  # key, label, tooltip, properties it needs
  ('brightness', 'Brightness', 'ksDiffuse (ksAmbient follows)', ('ksDiffuse',)),
  ('highlight', 'Highlight', 'ksSpecular: strength of the highlight',
   ('ksSpecular',)),
  ('roughness', 'Roughness', '0 = glossy, sharp highlight; 1 = matte, broad. '
   'ksSpecularEXP (and sunSpecularEXP)', ('ksSpecularEXP',)),
  ('reflections', 'Reflections', 'fresnelMaxLevel: how strongly it reflects '
   'the surroundings', ('fresnelMaxLevel', 'fresnelC')),
  ('metallic', 'Metallic', '0 = paint/plastic (reflects at grazing angles), '
   '1 = metal (reflects at every angle). fresnelC relative to Reflections',
   ('fresnelMaxLevel', 'fresnelC')),
)


def _get(material, name):
  p = material.prop(name)
  return None if p is None else float(p.a)


def available(material, key):
  needs = next(c[3] for c in CONTROLS if c[0] == key)
  return all(material.prop(n) is not None for n in needs)


def read(material):
  """key -> value (0..1, brightness/highlight may exceed 1), or None when
  the material lacks the property (e.g. no reflection on ksPerPixel)."""
  out = {}
  out['brightness'] = _get(material, 'ksDiffuse')
  out['highlight'] = _get(material, 'ksSpecular')
  exp = _get(material, 'ksSpecularEXP')
  out['roughness'] = None if exp is None else min(1.0, max(0.0, 1.0 - math.log(
    max(exp, _EXP_MIN) / _EXP_MIN) / math.log(_EXP_RANGE)))
  level, base = _get(material, 'fresnelMaxLevel'), _get(material, 'fresnelC')
  if level is None or base is None:
    out['reflections'] = out['metallic'] = None
  else:
    out['reflections'] = level
    share = base / level if level > 1e-6 else 0.0
    out['metallic'] = min(1.0, max(0.0, (share - _DIELECTRIC) / (1 - _DIELECTRIC)))
  return out


def write(material, key, value):
  """Sets one control, changing only the AC values it stands for."""
  value = max(0.0, float(value))
  if not available(material, key):
    return
  if key == 'brightness':
    diffuse = _get(material, 'ksDiffuse')
    ambient = _get(material, 'ksAmbient')
    ratio = ambient / diffuse if ambient is not None and diffuse and diffuse > 1e-6 \
      else 1.0
    material.set_prop('ksDiffuse', value)
    if ambient is not None:
      material.set_prop('ksAmbient', value * ratio)
  elif key == 'highlight':
    material.set_prop('ksSpecular', value)
  elif key == 'roughness':
    r = min(1.0, value)
    exp = _EXP_MIN * _EXP_RANGE ** (1.0 - r)
    material.set_prop('ksSpecularEXP', round(exp, 3))
    if material.prop('sunSpecularEXP') is not None:
      material.set_prop('sunSpecularEXP', round(exp * _SUN_RATIO, 3))
  elif key == 'reflections':
    metallic = read(material)['metallic'] or 0.0
    material.set_prop('fresnelMaxLevel', min(1.0, value))
    material.set_prop('fresnelC', round(_base(min(1.0, value), metallic), 6))
  elif key == 'metallic':
    level = _get(material, 'fresnelMaxLevel')
    material.set_prop('fresnelC', round(_base(level, min(1.0, value)), 6))


def _base(level, metallic):
  return level * (_DIELECTRIC + (1 - _DIELECTRIC) * metallic)
