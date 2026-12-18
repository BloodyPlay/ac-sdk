"""Assetto Corsa shader presets.

Each preset lists the samplers (texture slots) the shader reads and its
material properties with a typical default value and a short hint.
The defaults are common starting values, not values taken from the game;
any shader name and property can still be typed by hand in the editor.
"""

# Property: (name, default A, hint)
_BASE = [
  ('ksAmbient', 0.4, 'How much ambient light the surface receives.'),
  ('ksDiffuse', 0.4, 'How much direct sun light the surface receives.'),
  ('ksSpecular', 0.1, 'Strength of the sun highlight.'),
  ('ksSpecularEXP', 20.0, 'Sharpness of the sun highlight (higher = smaller).'),
  ('ksEmissive', 0.0, 'Self-illumination; the colour is in value C (RGB).'),
  ('ksAlphaRef', 0.0, 'Alpha cut-off used by alpha-tested materials.'),
]
_FRESNEL = [
  ('fresnelC', 0.1, 'Reflection seen straight on.'),
  ('fresnelEXP', 5.0, 'How fast reflection grows towards grazing angles.'),
  ('fresnelMaxLevel', 0.5, 'Maximum reflection strength.'),
]
REFLECTION_SHADERS = ('ksPerPixelSimpleRefl', 'ksPerPixelReflection')
_REFLECTIVE = _BASE + _FRESNEL + [
  ('isAdditive', 0.0, '0 blends reflection into the surface. Additive reflection preserves texture alpha.'),
]
_MULTIMAP = _REFLECTIVE + [
  ('useDetail', 0.0, '1 = use txDetail.'),
  ('detailUVMultiplier', 1.0, 'Tiling of txDetail.'),
  ('sunSpecular', 1.5, 'Strength of the sharp sun reflection.'),
  ('sunSpecularEXP', 400.0, 'Sharpness of the sun reflection.'),
  ('nmObjectSpace', 0.0, '1 = normal map is in object space.'),
]

PRESETS = {
  'ksPerPixel': {
    'hint': 'Basic lit surface with a diffuse texture.',
    'samplers': ['txDiffuse'],
    'properties': _BASE,
  },
  'ksPerPixelAT': {
    'hint': 'Like ksPerPixel with alpha testing (fences, leaves, decals).',
    'samplers': ['txDiffuse'],
    'properties': _BASE,
  },
  'ksPerPixelNM': {
    'hint': 'Diffuse + normal map.',
    'samplers': ['txDiffuse', 'txNormal'],
    'properties': _BASE,
  },
  'ksPerPixelAT_NM': {
    'hint': 'Alpha tested, with a normal map.',
    'samplers': ['txDiffuse', 'txNormal'],
    'properties': _BASE,
  },
  'ksPerPixelNM_UVMult': {
    'hint': 'Normal map with separate tiling for diffuse and normal.',
    'samplers': ['txDiffuse', 'txNormal'],
    'properties': _BASE + [
      ('diffuseMult', 1.0, 'Tiling of txDiffuse.'),
      ('normalMult', 1.0, 'Tiling of txNormal.'),
    ],
  },
  'ksPerPixelReflection': {
    'hint': 'Diffuse with environment reflections.',
    'samplers': ['txDiffuse'],
    'properties': _REFLECTIVE,
  },
  'ksPerPixelSimpleRefl': {
    'hint': 'Cheap reflection, often used for glass and chrome.',
    'samplers': ['txDiffuse'],
    'properties': _REFLECTIVE,
  },
  'ksPerPixelMultiMap': {
    'hint': 'Main car shader: diffuse, normal, maps (spec/gloss/refl) '
            'and an optional detail texture.',
    'samplers': ['txDiffuse', 'txNormal', 'txMaps', 'txDetail'],
    'properties': _MULTIMAP,
  },
  'ksPerPixelMultiMap_AT': {
    'hint': 'ksPerPixelMultiMap with alpha testing.',
    'samplers': ['txDiffuse', 'txNormal', 'txMaps', 'txDetail'],
    'properties': _MULTIMAP,
  },
  'ksPerPixelMultiMap_damage': {
    'hint': 'Car body shader with damage.',
    'samplers': ['txDiffuse', 'txNormal', 'txMaps', 'txDetail', 'txDamage',
                 'txDamageMask'],
    'properties': _MULTIMAP,
  },
  'ksPerPixelMultiMap_damage_dirt': {
    'hint': 'Car body shader with damage and dirt.',
    'samplers': ['txDiffuse', 'txNormal', 'txMaps', 'txDetail', 'txDamage',
                 'txDamageMask', 'txDust'],
    'properties': _MULTIMAP,
  },
  'ksPerPixelAlpha': {
    'hint': 'Alpha blended surface (glass, tinted windows).',
    'samplers': ['txDiffuse'],
    'properties': _BASE,
  },
  'ksMultilayer': {
    'hint': 'Track terrain blending several detail textures with a mask.',
    'samplers': ['txDiffuse', 'txMask', 'txDetailR', 'txDetailG',
                 'txDetailB', 'txDetailA'],
    'properties': _BASE + [
      ('magicMult', 1.0, 'Detail blend strength.'),
      ('detailScale', 1.0, 'Tiling of the detail textures.'),
    ],
  },
  'ksMultilayer_fresnel_nm': {
    'hint': 'ksMultilayer with normal maps and reflections.',
    'samplers': ['txDiffuse', 'txMask', 'txDetailR', 'txDetailG',
                 'txDetailB', 'txDetailA', 'txNormal'],
    'properties': _BASE + _FRESNEL + [
      ('magicMult', 1.0, 'Detail blend strength.'),
      ('detailScale', 1.0, 'Tiling of the detail textures.'),
    ],
  },
  'ksTree': {
    'hint': 'Trees and vegetation cards.',
    'samplers': ['txDiffuse'],
    'properties': _BASE,
  },
  'ksGrass': {
    'hint': 'Grass on track terrain.',
    'samplers': ['txDiffuse', 'txVariation'],
    'properties': _BASE,
  },
  'ksTyres': {
    'hint': 'Tyres with blur and dirt.',
    'samplers': ['txDiffuse', 'txNormal', 'txBlur', 'txNormalBlur'],
    'properties': _BASE + [
      ('blurLevel', 0.0, 'Driven by the game; leave at 0.'),
      ('dirtyLevel', 0.0, 'Driven by the game; leave at 0.'),
    ],
  },
  'ksBrakeDisc': {
    'hint': 'Brake discs that glow when hot.',
    'samplers': ['txDiffuse', 'txGlow'],
    'properties': _BASE + [('glowMult', 1.0, 'Strength of the glow.')],
  },
  'ksFlags': {
    'hint': 'Animated flags and banners.',
    'samplers': ['txDiffuse'],
    'properties': _BASE,
  },
  'ksSkinnedMesh': {
    'hint': 'Skinned meshes (driver).',
    'samplers': ['txDiffuse', 'txNormal'],
    'properties': _BASE,
  },
}

# CSP's published SDK shader pack, with sampler names from the compiled effects.
_maps = ['txDiffuse', 'txNormal', 'txMaps', 'txDetail']
_layers = ['txDiffuse', 'txMask'] + ['tx' + family + c for family in ('Detail', 'Normal') for c in 'RGBA']
CSP_SAMPLERS = {
  'ksPerPixelMultiMap_emissive': _maps + ['txEmissive'],
  'ksPerPixelMultiMap_AT_emissive': _maps + ['txEmissive'],
  'ksPerPixelMultiMap_NMDetail_emissive': _maps + ['txNormalDetail', 'txEmissive'],
  'ksPerPixelAT_NM_emissive': ['txDiffuse', 'txNormal', 'txEmissive'],
  'stPerPixelMultiMap_specular': _maps + ['txSpecular', 'txStickers'],
  'stPerPixelMultiMap_specular_damage_dirt': _maps + ['txDamage', 'txDust', 'txDamageMask',
                                                      'txSpecular', 'txStickers'],
  'stPerPixelNM_UVflow': ['txDiffuse', 'txNormal', 'txDetailNM'],
  'smSticker': _maps + ['txReflectionColor'],
  'ksMultilayer_fresnel_nm4': _layers,
  'ksMultilayer_objsp_nm4': _layers,
}
for _name, _slots in CSP_SAMPLERS.items():
  _props = _MULTIMAP if 'txMaps' in _slots else _REFLECTIVE
  if 'txMask' in _slots:
    _props = _REFLECTIVE + [('mult'+c, 1., 'Layer tiling.') for c in 'RGBA']
  if 'txEmissive' in _slots:
    _props = _props + [('emSkipDiffuseMap', 0., 'Use the emissive mask alone.')]
  PRESETS[_name] = dict(hint='CSP SDK shader for AC Native.', samplers=_slots, properties=_props)

# Samplers in a sensible order for the UI, beyond those of the presets
KNOWN_SAMPLERS = [
  'txDiffuse', 'txNormal', 'txMaps', 'txDetail', 'txDetailNM', 'txDamage',
  'txDamageMask', 'txDust', 'txMask', 'txDetailR', 'txDetailG', 'txDetailB',
  'txDetailA', 'txVariation', 'txBlur', 'txNormalBlur', 'txGlow', 'txEmissive', 'txSpecular',
  'txStickers', 'txReflectionColor', 'txNormalDetail', 'txNormalR', 'txNormalG', 'txNormalB', 'txNormalA',
]

# Which scene texture role feeds which sampler
ROLE_TO_SAMPLER = {
  'diffuse': 'txDiffuse', 'normal': 'txNormal', 'maps': 'txMaps',
}


def property_hint(name):
  for preset in PRESETS.values():
    for pname, _default, hint in preset['properties']:
      if pname == name:
        return hint
  return ''


def apply_preset(material, shader, keep_values=True):
  """Switches a kn5.Material to `shader`, adding the preset's properties
  and keeping existing values and textures where names match."""
  from . import kn5
  preset = PRESETS.get(shader)
  material.shader = shader
  if preset is None:
    return
  old = {p.name: p for p in material.properties}
  props = []
  for name, default, _hint in preset['properties']:
    if keep_values and name in old:
      props.append(old.pop(name))
    else:
      props.append(kn5.MaterialProperty(name, float(default)))
  # Keep unknown extra properties the user added
  props += list(old.values())
  material.properties = props
  if shader.endswith('Alpha') and material.blend == kn5.BLEND_OPAQUE:
    material.blend = kn5.BLEND_ALPHA
  if '_AT' in shader or shader.endswith('AT') or shader.startswith('ksPerPixelAT_'):
    material.alpha_tested = True
  # Re-number sampler slots
  order = {n: i for i, n in enumerate(preset['samplers'])}
  material.samplers.sort(key=lambda s: order.get(s.name, 99))
  for i, s in enumerate(material.samplers):
    s.slot = i
