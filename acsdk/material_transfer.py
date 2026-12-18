"""Translate Blender's Principled inputs to the stock KN5 car shaders."""
import io
import re
import numpy as np
from PIL import Image, ImageChops

from . import dds, kn5, pbr, shaders


def _byte(x):
  return round(255*min(1.,max(0.,x)))


def srgb(x):
  # Blender stores untextured base colours in scene-linear space.
  return _byte(12.92*x if x<=.0031308 else 1.055*x**(1/2.4)-.055)


def _linear(x):
  return x/12.92 if x<=.04045 else ((x+.055)/1.055)**2.4


def _mono(image,channel):
  if image.mode.startswith('I;16'):
    return Image.fromarray((np.asarray(image,dtype=np.uint16)>>8).astype('uint8'))
  if channel in ('R','G','B','A'):
    return image.convert('RGBA').getchannel(channel)
  return image.convert('L')


def _normal(image,strength):
  """Rescale tangent-space XY and renormalize in strips to bound peak RAM."""
  out = Image.new('RGB',image.size)
  for y in range(0,image.height,128):
    part = image.crop((0,y,image.width,min(y+128,image.height))).convert('RGB')
    n = np.asarray(part,dtype=np.float32)/127.5-1
    n[:,:,:2] *= strength
    n[:,:,2] = np.maximum(.001,n[:,:,2])
    n /= np.linalg.norm(n,axis=2,keepdims=True)
    out.paste(Image.fromarray(np.rint((n+1)*127.5).astype('uint8')),(0,y))
  return out


def _bump(image,strength):
  # Central differences with wrapping at tiled UV seams.
  h = np.asarray(image.convert('L'),dtype=np.float32)/255
  out = Image.new('RGB',image.size)
  for start in range(0,image.height,128):
    stop = min(start+128,image.height)
    strip = h[start:stop]
    rows = np.arange(start,stop)
    dx = (np.roll(strip,1,1)-np.roll(strip,-1,1))*strength
    dy = (h[(rows+1)%image.height]-h[rows-1])*strength
    unit = np.dstack((dx,dy,np.ones_like(dx)))
    unit /= np.linalg.norm(unit,axis=2,keepdims=True)
    out.paste(Image.fromarray(np.rint((unit+1)*127.5).astype('uint8')),(0,start))
  return out


def _maps(fields,rough,metal,spec):
  """AC multiplies specular, exponent and reflection by R, G and B respectively."""
  size = max((i.size for i in fields.values()),key=lambda s:s[0]*s[1])
  def band(role,value):
    image = fields.get(role)
    if image is None:
      return Image.new('L',size,_byte(value))
    return image if image.size==size else image.resize(size,Image.Resampling.BILINEAR)
  r = band('roughness',rough)
  m = band('metallic',metal)
  s = band('specular',spec)
  shine = ImageChops.screen(s,m)
  red = ImageChops.multiply(shine,r.point([_byte(1-.82*i/255) for i in range(256)]))
  green = r.point([_byte(max(.05,200**(-i/255))) for i in range(256)])
  blue = ImageChops.multiply(m.point([_byte(.18+.82*i/255) for i in range(256)]),
                             r.point([_byte((1-i/255)**1.5) for i in range(256)]))
  return Image.merge('RGB',(red,green,blue))


class Transfer:
  def __init__(self,model,names,missing,notes,report):
    self.model,self.names,self.missing = model,names,missing
    self.notes,self.report = notes,report
    self.cache = {}

  def _store(self,stem,im,solid=False):
    stem = re.sub(r'[^\w-]','_',stem)[:100] or 'surface'
    suffix = '_blend_color.dds' if solid else '.png'
    name = stem+suffix
    i = 1
    while self.model.texture(name):
      i += 1
      name = f'{stem}_{i}{suffix}'
    buf = io.BytesIO()
    im.save(buf,'DDS' if solid else 'PNG',compress_level=2)
    self.model.textures.append(kn5.Texture(name,buf.getvalue()))
    return name

  def material(self,sm):
    from .convert import _has, _PAINT, _GLASS
    name = sm.name
    warn = lambda text:self.notes.append(f'{name} · {text}')
    slots = {}
    for role,st in sm.textures.items():
      if st.name in self.missing:
        used = self.report['missing_textures'].setdefault(st.name,[])
        if name not in used:
          used.append(name)
      else:
        slots[role] = self.names[st.name.lower()]

    def image(role,scalar=False):
      if role not in slots:
        return None
      try:
        with dds.open_texture(self.model.texture(slots[role]).data) as src:
          opt = sm.channels.get(role,{})
          if scalar:
            if src.mode=='P' and 'transparency' in src.info:
              src = src.convert('RGBA')
            ch = opt.get('channel')
            if role=='alpha' and same_alpha:
              ch = 'A'
            if not ch and role=='alpha' and 'A' in src.getbands() and (
                src.getchannel('A').getextrema()!=(255,255) or slots.get('diffuse')==slots[role]):
              ch = 'A'
            v = _mono(src,ch)
            if opt.get('srgb') and ch!='A':
              v = v.point([_byte(_linear(i/255)) for i in range(256)])
            if opt.get('gamma',1)!=1:
              v = v.point([_byte((i/255)**opt['gamma']) for i in range(256)])
            if opt.get('curve'):
              v = v.point([_byte(x) for x in opt['curve']])
            return ImageChops.invert(v) if opt.get('invert') else v
          return src.convert('RGBA')
      except (ValueError,OSError,NotImplementedError,Image.DecompressionBombError) as exc:
        warn(f'Cannot decode {role} ({exc}). Using the material value.')
        return None

    rough = min(1.,max(0.,sm.roughness if sm.roughness is not None else .5))
    metal,spec = sm.metallic,sm.specular
    glass = sm.transmission>.01 or (_has(name,_GLASS) and 'alpha' not in sm.textures)
    opacity = min(1.,max(0.,sm.opacity))
    if glass and opacity>=.999 and 'alpha' not in slots:
      opacity = max(.08,1.-sm.transmission) if sm.transmission else .28
    diffuse = slots.get('diffuse')
    emission = sm.emissive
    if 'emissive' in slots and sm.emission_strength>0:
      if not diffuse or diffuse==slots['emissive']:
        diffuse = slots['emissive']
        emission = (sm.emission_strength,)*3
      else:
        warn('Separate emission image requires baking for this shader.')
    rgb = tuple(srgb(v) for v in sm.diffuse_color)
    alpha = None
    # FBX does not name output sockets. When alpha shares the base image
    # prefer its A channel, even if it is uniformly opaque.
    same_alpha = (slots.get('alpha')==diffuse and sm.channels.get('alpha',{}).get('channel','A')=='A'
                  and not sm.channels.get('alpha',{}).get('invert'))
    if 'alpha' in slots:
      alpha = image('alpha',True)
    if alpha is not None:
      if opacity<1:
        alpha = alpha.point([round(i*opacity) for i in range(256)])
      lo,hi = alpha.getextrema()
      hist = alpha.histogram()
      cut = lo<10 and hi>245 and sum(hist[12:244])<.08*alpha.width*alpha.height and not glass
      transparent = lo<255 and not cut
    else:
      cut,transparent = False,opacity<.999
    settings = sm.channels.get('diffuse',{})
    gamma = settings.get('gamma',1.)
    if diffuse and (opacity<.999 or (alpha is not None and not same_alpha) or gamma!=1. or
                    settings.get('linear') or 'occlusion' in slots):
      base = image('diffuse' if 'diffuse' in slots else 'emissive')
      if base is not None:
        if gamma!=1. or settings.get('linear'):
          table = [srgb(((i/255) if settings.get('linear') else _linear(i/255))**gamma) for i in range(256)]
          base = base.point(table*3+list(range(256)))
        ao = image('occlusion',True)
        if ao is not None:
          ao = ao.resize(base.size,Image.Resampling.BILINEAR)
          gain = ao.point([srgb(1.-sm.ao_factor*(1.-x/255)) for x in range(256)])
          base = ImageChops.multiply(base.convert('RGB'),Image.merge('RGB',(gain,gain,gain)))
        if alpha is not None:
          base.putalpha(alpha.resize(base.size,Image.Resampling.BILINEAR))
        else:
          base.putalpha(_byte(opacity))
        diffuse = self._store(name+'_base',base)
    if not diffuse:
      if alpha is not None:
        base = Image.new('RGBA',alpha.size,rgb+(255,))
        base.putalpha(alpha)
        diffuse = self._store(name+'_base',base)
      else:
        diffuse = self._store(name,Image.new('RGBA',(4,4),rgb+(_byte(opacity),)),True)

    normal = slots.get('normal') if sm.strength>0 else None
    flips = tuple(sm.channels.get('normal',{}).get('invert'+x,False) for x in 'RGB')
    height = sm.channels.get('normal',{}).get('height')
    if normal and (abs(sm.strength-1)>.001 or any(flips) or height):
      key = (normal,sm.strength,flips,height)
      if key not in self.cache:
        src = image('normal')
        if src and any(flips):
          src = src.convert('RGB').point([255-i if flip else i for flip in flips for i in range(256)])
        if src:
          adjusted = _bump(src,sm.strength*height*4) if height else _normal(src,sm.strength)
          self.cache[key] = self._store(name+'_normal',adjusted)
        else:
          self.cache[key] = normal
      normal = self.cache[key]
    packed = None
    roles = tuple(r for r in ('roughness','metallic','specular') if r in slots)
    if roles:
      key = (tuple((r,slots[r],repr(sm.channels.get(r,{}))) for r in roles),
             None if 'roughness' in roles else rough,None if 'metallic' in roles else metal,
             None if 'specular' in roles else spec)
      if key not in self.cache:
        fields = {r:band for r in roles if (band:=image(r,True)) is not None}
        self.cache[key] = self._store(name+'_maps',_maps(fields,rough,metal,spec)) if fields else None
      packed = self.cache[key]
    paint = (_has(name,_PAINT) or sm.coat>0) and not glass and not transparent
    reflect = glass or paint or metal>.02 or (rough<.55 and spec>.02)
    if packed or paint or (normal and reflect):
      shader = 'ksPerPixelMultiMap'+('_AT' if cut else '')
    elif normal:
      shader = 'ksPerPixelAT_NM' if cut else 'ksPerPixelNM'
    elif cut:
      shader = 'ksPerPixelAT'
    elif reflect:
      shader = 'ksPerPixelSimpleRefl' if glass else 'ksPerPixelReflection'
    else:
      shader = 'ksPerPixelAlpha' if transparent else 'ksPerPixel'
    mat = kn5.Material(name)
    shaders.apply_preset(mat,shader)
    mat.set_texture('txDiffuse',diffuse)
    if 'MultiMap' in shader:
      # Bind in shader order. Empty slots would shift txMaps into txNormal.
      from .convert import NEUTRAL_SAMPLERS
      for slot,tex in [('txNormal',normal),('txMaps',packed)]:
        if not tex:
          if slot not in self.cache:
            _,colour = NEUTRAL_SAMPLERS[slot]
            self.cache[slot] = self._store('sdk_'+slot,Image.new('RGBA',(4,4),colour))
          tex = self.cache[slot]
        mat.set_texture(slot,tex)
    elif normal:
      mat.set_texture('txNormal',normal)
    if transparent:
      mat.blend = kn5.BLEND_ALPHA
    if cut:
      mat.alpha_tested = True
      mat.set_prop('ksAlphaRef',.5)
    if max(emission)>0:
      mat.set_prop('ksEmissive',1.).c = tuple(emission)
    pbr.write(mat,'roughness',0. if packed else rough)
    pbr.write(mat,'highlight',.65 if packed else (.05+.55*spec+.25*metal)*(1-.8*rough))
    if mat.prop('fresnelC'):
      level = .78 if glass else (.25+.7*metal)*(1-rough)**1.5
      if paint:
        level = max(level,.45*(1-rough))
        mat.set_prop('isAdditive',1.)
      pbr.write(mat,'reflections',.9 if packed else level)
      pbr.write(mat,'metallic',.75 if 'metallic' in roles else metal)
      mat.set_prop('fresnelEXP',4.)
    if mat.prop('sunSpecular'):
      mat.set_prop('sunSpecular',.8 if packed else (1-rough)**2)
    if sm.coat and mat.prop('fresnelC'):
      mat.set_prop('fresnelC',max(mat.prop('fresnelC').a,min(.2,sm.coat)))
      mat.set_prop('fresnelMaxLevel',max(mat.prop('fresnelMaxLevel').a,.65*(1-sm.coat_roughness)))
      if mat.prop('sunSpecular'):
        mat.set_prop('sunSpecular',1.25*(1-sm.coat_roughness))
        mat.set_prop('sunSpecularEXP',max(20.,1200*(1-sm.coat_roughness)**3))
    return mat
