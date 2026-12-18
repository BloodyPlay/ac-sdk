"""Editable cabin lights backed by a bounded set of CSP light sections."""
from collections import Counter
from dataclasses import dataclass
import re

from . import csp_edit, effects, lamps
from .acdata import IniDoc

CONFIG = 'extension/ext_config.ini'
BEGIN = '; AC SDK cabin lights v1'
END = '; End AC SDK cabin lights'
DESCRIPTION = lamps.CABIN_DESCRIPTION
PRESETS = {
  'Ice blue':'#69bbff','Violet':'#a55bff','Magenta':'#ff3182',
  'Amber':'#ff922d','Red':'#ff2839','Mint':'#43ffd6','White':'#ffffff',
}
FIXED = {'DESCRIPTION':DESCRIPTION,'BIND_TO_HEADLIGHTS':'1','LOCATION':'NONE'}


@dataclass(frozen=True)
class Tone:
  hex: str
  power: float

  def rgb(self):
    if not re.fullmatch(r'#[a-fA-F0-9]{6}',self.hex) or not 0<=self.power<=100:
      raise ValueError('Use an RGB colour and brightness from 0 to 100.')
    return tuple((int(self.hex[i:i+2],16)/255.)**2.2 for i in (1,3,5))

  def value(self):
    return tuple(v*self.power for v in self.rgb())

  def encode(self):
    return ', '.join(f'{v:.8g}' for v in (*self.rgb(),self.power))

  @classmethod
  def read(cls,raw):
    values = tuple(float(i) for i in raw.split(','))
    if len(values)!=4 or not all(0<=v<=1 for v in values[:3]) or not 0<=values[3]<=100:
      raise ValueError('Unexpected colour format in the cabin block. Check Visual CSP.')
    return cls('#'+''.join(f'{round(v**(1/2.2)*255):02x}' for v in values[:3]),values[3])


@dataclass(frozen=True)
class Light:
  day: Tone = Tone('#ffffff',0.)
  night: Tone = Tone('#69bbff',5.)


def parse(text):
  """Leave third-party config intact. Never discard unknown lines in our block."""
  if BEGIN not in text and END not in text:
    return text,{}
  if text.count(BEGIN)!=1 or text.count(END)!=1:
    raise ValueError('Incomplete cabin block. Review ext_config.ini in Visual CSP.')
  block = re.search(r'(?ms)^'+re.escape(BEGIN)+r'\r?\n(.*?)^'+re.escape(END)+r'(?:\r?\n|$)',text)
  if not block:
    raise ValueError('Check the cabin lighting delimiters in ext_config.ini.')
  result = {}
  for part in re.split(r'(?m)(?=^\[)',block[1]):
    if not part.strip():
      continue
    lines = [line.strip() for line in part.splitlines() if line.strip()]
    entries = [line.partition('=') for line in lines[1:]]
    fields = {k.strip():v.strip() for k,_,v in entries}
    if (not re.fullmatch(r'\[EMISSIVE_LIGHT_\d+\]',lines[0]) or len(entries)!=len(fields) or
        fields.keys()!=FIXED.keys()|{'NAME','COLOR','OFF_COLOR'} or
        any(fields.get(k)!=v for k,v in FIXED.items())):
      raise ValueError('The cabin block has custom edits. Move custom sections outside its markers first.')
    name = checked_name(fields['NAME'])
    if name in result:
      raise ValueError(f'Two cabin lights target {name}.')
    result[name] = Light(Tone.read(fields['OFF_COLOR']),Tone.read(fields['COLOR']))
  return text[:block.start()]+text[block.end():],result


def checked_name(name):
  if '=' in name or name.startswith(('#','@')) or any(ord(c)<32 for c in name):
    raise ValueError('Use a plain mesh name for a cabin light.')
  return csp_edit.selector(name)


def encode(original,changes):
  text,encoding = effects.decode(original)
  rest,_ = parse(text)
  if not changes:
    return rest.encode(encoding)
  eol = '\r\n' if '\r\n' in text else '\n'
  used = {int(i) for i in re.findall(r'(?mi)^\s*\[\s*EMISSIVE_LIGHT_(\d+)\s*\]',rest)}
  lines = [BEGIN]
  i = 0
  for name,light in changes.items():
    while i in used:
      i += 1
    lines.extend([f'[EMISSIVE_LIGHT_{i}]',f'NAME = {checked_name(name)}',
                  *(f'{k} = {v}' for k,v in FIXED.items()),
                  'COLOR = '+light.night.encode(),'OFF_COLOR = '+light.day.encode(),''])
    i += 1
  lines.extend([END,''])
  if rest and not rest.endswith(('\n','\r')):
    rest += eol
  return (rest+eol.join(lines)).encode(encoding)


def conflicts(model,native,other,allow_native=False):
  meshes = model.meshes()
  seen = Counter(n.name.casefold() for n,_,_ in meshes)
  existing = lamps.Lamps(native,other,{n.name for n,_,_ in meshes})
  protected = {}
  editable = {}
  for n,_,_ in meshes:
    try:
      checked_name(n.name)
    except ValueError as exc:
      protected[n.name] = str(exc)
    if seen[n.name.casefold()]!=1:
      protected[n.name] = 'Duplicate mesh name. Rename the mesh before assigning a light.'
    if n.name in existing.native or n.name in existing.csp:
      rules = existing.native.get(n.name,[])
      material = model.materials[n.material].name if 0<=n.material<len(model.materials) else ''
      if (allow_native and n.name not in protected and len(rules)==1 and
          not existing.csp.get(n.name) and rules[0].editable and rules[0].group=='head' and
          rules[0].color() and max(rules[0].color())<=100 and likely(n.name,material)):
        rgb = rules[0].color()
        power = max(rgb)
        code = '#'+''.join(f'{round((v/power)**(1/2.2)*255):02x}' for v in rgb) if power else '#ffffff'
        editable[n.name] = (rules[0].section,Light(night=Tone(code,power)))
      else:
        protected[n.name] = 'Already assigned in lights.ini or CSP. Existing light preserved.'
  # A separate shader override targeting the same emissive is equally important.
  from .csp_rules import _sections
  for section,props in _sections(other):
    if not section.upper().startswith(('MATERIAL_ADJUSTMENT','SHADER_REPLACEMENT')):
      continue
    if not any(k.startswith(('KEY_','PROP_')) and v.split(',')[0].strip().lower()=='ksemissive'
               for k,v in props.items()):
      continue
    if not (props.get('MESHES') or props.get('MATERIALS')):
      continue
    for n,_,_ in meshes:
      if (0<=n.material<len(model.materials) and effects._match(props.get('MESHES','?'),n.name)
          and effects._match(props.get('MATERIALS','?'),model.materials[n.material].name)):
        protected[n.name] = 'An existing CSP shader rule controls this glow.'
  return protected,{name:v for name,v in editable.items() if name not in protected}


def write_native(raw,bindings,changes):
  text,encoding = effects.decode(raw)
  doc = IniDoc(text)
  for name,(section,light) in bindings.items():
    if name not in changes or changes[name]==light:
      continue
    if doc.get(section,'NAME')!=name or not doc.get(section,'COLOR'):
      raise ValueError(f'Native light changed for {name}.')
    doc.set(section,'COLOR',effects.format_light_rgb(changes[name].night.value()))
  return doc.text().encode(encoding)


def likely(name,material):
  return bool(re.search(r'interior|interieur|ambien|button|switch|dash|display|led|dial|gauge|screen|backlight|cockpit|mbux|cluster|подсвет|салон',
                        name+' '+material,re.I))


def tinted(model,mesh):
  from .convert import diffuse_colour
  if 0<=mesh.material<len(model.materials):
    colour = diffuse_colour(model,model.materials[mesh.material])
    return colour is not None and min(colour[:3])<max(colour[:3])
  return False


def neutralize(model,nodes):
  """Split shared materials. Only change solid swatches, retaining opacity."""
  from . import convert,inspection
  targets = [n for n in nodes if tinted(model,n)]
  for material,_ in inspection._targets(model,targets):
    alpha = convert.diffuse_colour(model,material)[3]
    convert.set_diffuse_colour(model,material,(255,255,255,alpha),fresh=True)
