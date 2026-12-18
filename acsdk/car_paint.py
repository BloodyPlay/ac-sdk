"""Layered AC Native paint with a portable ksPerPixelMultiMap substrate."""
from dataclasses import dataclass
import math

from . import convert, kn5, shaders


@dataclass(frozen=True)
class Finish:
  colour: str = '#852019'
  metallic: float = .65
  roughness: float = .26
  pearl: float = .14
  pearl_colour: str = '#f39949'
  flakes: float = .28
  size: float = .8  # mm
  coat: float = .60
  coat_roughness: float = .23
  top: float = .48
  artwork: bool = False

  def parameters(self):
    return (self.metallic,self.roughness,self.pearl,self.flakes,
            *rgb(self.pearl_colour),self.size,self.coat,self.coat_roughness,self.top,float(self.artwork))

  def gpu(self,override=False):
    return [*rgb(self.colour),float(override and not self.artwork),*self.parameters()]


PRESETS = {
  'Candy red':Finish(),
  'Blue metallic':Finish('#16458e',.78,.30,.18,'#49e3fa',.46,.65,.71,.22,.52),
  'Amethyst pearl':Finish('#321450',.48,.24,.89,'#16d1cb',.30,.9,.76,.19,.57),
  'Pearl white':Finish('#d0ccc7',.14,.28,.46,'#96caff',.18,.5,.5,.28,.54),
  'Graphite satin':Finish('#37393b',.64,.57,.03,'#e1eaff',.27,.45,.28,.58,.04),
  'Gloss black':Finish('#101115',.13,.22,0,'#ffffff',0,.8,.39,.19,.68),
  'Solid yellow':Finish('#e8a617',.03,.47,0,'#ffffff',0,.6,.35,.28,.42),
}


def rgb(code):
  return tuple(x/255. for x in bytes.fromhex(code[1:]))


def hex_colour(values):
  return '#'+bytes(round(x*255) for x in values).hex()


# KN5 stores A, B, C and D for every property. These Kunos shader constants
# are scalar, so only A is bound. Tag four otherwise empty D vectors instead
# of adding unknown shader properties or changing the texture format.
_SCALARS = ('ksSpecular','ksSpecularEXP','fresnelC','fresnelEXP','fresnelMaxLevel',
            'ksAmbient','ksDiffuse','sunSpecular','sunSpecularEXP','isAdditive')
_VERSION = 507120


def _chunks(mat):
  return {int(p.d[0])-_VERSION:p for p in mat.properties if p.name in _SCALARS
          and len(p.d)==4 and p.d[0] in range(_VERSION,_VERSION+4)}


def read(model,mat):
  if mat.shader!='ksPerPixelMultiMap' or mat.blend!=kn5.BLEND_OPAQUE or mat.alpha_tested:
    return None
  chunks = _chunks(mat)
  if len(chunks)!=4:
    return None
  a = [v for i in range(4) for v in chunks[i].d[1:]]
  if not all(math.isfinite(v) and 0<=v<=(5 if i==7 else 1) for i,v in enumerate(a)):
    return None
  colour = convert.diffuse_colour(model,mat)
  return Finish('#'+bytes((colour or (255,255,255))[:3]).hex(),*a[:3],hex_colour(a[4:7]),
                a[3],*a[7:11],bool(a[11]) or not colour)


def clear(mat):
  parts = _chunks(mat)
  if len(parts)==4:
    for p in parts.values():
      p.d = (0.,0.,0.,0.)


def apply(model,mat,finish,*,skin=False):
  """Apply one finish without overwriting an existing bitmap or shared DDS."""
  import copy
  index = next(i for i,item in enumerate(model.materials) if item is mat)
  m = copy.deepcopy(mat)
  shaders.apply_preset(m,'ksPerPixelMultiMap')
  m.blend = kn5.BLEND_OPAQUE
  m.alpha_tested = False
  m.depth_mode = 0
  # The stock shader supplies two highlights and a grazing reflection ramp.
  # It has no angle-dependent pigment or procedural flake stage.
  q,r,s,t = finish.metallic,finish.roughness,finish.coat,finish.top
  for k,v in dict(ksAmbient=.43-.12*q,ksDiffuse=.51-.19*q,
                  ksSpecular=.17+.48*q+.19*s+.18*finish.flakes,
                  ksSpecularEXP=10+220*(1-r)**3,sunSpecular=.16+1.3*t+.47*s,
                  sunSpecularEXP=70+900*(1-finish.coat_roughness)**3,
                  fresnelC=.035+.17*q+.055*s+.065*t,
                  fresnelEXP=5-1.6*finish.pearl,
                  fresnelMaxLevel=.38+.2*q+.19*s+.22*t,
                  isAdditive=1,useDetail=0,ksAlphaRef=0).items():
    m.set_prop(k,v)
  m.set_prop('ksEmissive',0).c = (0.,0.,0.)
  clear(m)
  available = [m.prop(k) for k in _SCALARS if not any(m.prop(k).d)]
  if len(available)<4:
    raise ValueError('This material has custom vector data. Use a fresh material for layered paint.')
  data = finish.parameters()
  for i,p in enumerate(available[:4]):
    p.d = (_VERSION+i,*data[3*i:3*i+3])
  if finish.artwork and not mat.texture('txDiffuse'):
    raise ValueError('Assign the base texture first or choose a solid colour.')
  if not finish.artwork:
    # Keep the original sampler objects intact for the editor's undo stack.
    # Use the replacement at this index for shared-texture detection.
    staging = copy.copy(model)
    staging.materials = list(model.materials)
    staging.materials[index] = m
    convert.set_diffuse_colour(staging,m,(*bytes.fromhex(finish.colour[1:]),255),
                               fresh=skin or convert.diffuse_colour(model,mat) is None)
  # Keep normal, maps, detail and other user bindings. The existing export
  # path supplies neutral txNormal and txMaps if the source lacks them.
  shaders.apply_preset(m,m.shader)
  mat.shader,mat.properties,mat.samplers = m.shader,m.properties,m.samplers
  mat.blend,mat.alpha_tested,mat.depth_mode = m.blend,m.alpha_tested,m.depth_mode
  for n,_,_ in model.meshes():
    if n.material==index:
      n.transparent = False
