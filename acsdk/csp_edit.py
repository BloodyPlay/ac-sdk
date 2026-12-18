"""Line-addressed edits for the visual CSP panel. Section and key names can repeat."""
from dataclasses import dataclass
from pathlib import Path
import re

from . import csp_rules
from .acdata import IniDoc


SHADER = 'SHADER_REPLACEMENT'
ADJUST = 'MATERIAL_ADJUSTMENT'
TEMPLATES = {
  'Gloss paint': (SHADER, {'ksSpecular':'.65', 'ksSpecularEXP':'105', 'fresnelC':'.08',
                            'fresnelEXP':'4', 'fresnelMaxLevel':'.85'}),
  'Matte finish': (SHADER, {'ksSpecular':'.08', 'ksSpecularEXP':'12', 'fresnelMaxLevel':'.1'}),
  'Reflective surface': (SHADER, {'SHADER':'ksPerPixelReflection', 'fresnelC':'.3',
                                    'fresnelEXP':'4', 'fresnelMaxLevel':'1'}),
  'Emissive glow': (ADJUST, {'ksEmissive':'3, 1.5, 0.4'}),
  'Dashboard with lights': (ADJUST, {'CONDITION':'HEADLIGHTS', 'ksEmissive':'2, 1, 0.2'}),
  'Brake glow': (ADJUST, {'CONDITION':'BRAKE', 'ksEmissive':'12, 0, 0'}),
  'Shader replacement': (SHADER, {}),
  'Material adjustment': (ADJUST, {}),
}


def selector(name):
  if (not name or name.strip()!=name or '//' in name or len(name)>256
      or re.search(r'[;?*,\[\]\r\n$"!{}:\\]',name)):
    raise ValueError('This name cannot be used as an exact CSP target.')
  return name


@dataclass
class Section:
  name: str
  start: int
  end: int
  entries: list

  @property
  def kind(self):
    kind = self.name.upper()
    for prefix in (SHADER,ADJUST,'CONDITION'):
      if kind.startswith(prefix+'_'):
        return prefix
    return re.sub(r'_(?:\d+|\.\.\.)$', '', kind)

  def field(self,key):
    return next((e for e in reversed(self.entries) if e.key.upper()==key),None)

  def value(self,key,default=''):
    entry = self.field(key)
    return entry.value if entry else default

  def title(self):
    target = next((self.value(k) for k in ('MATERIALS','MESHES','NAME','FILE') if self.value(k)), '')
    name = {SHADER:'Shader',ADJUST:'Material', 'CONDITION':'Condition', 'ANIMATION':'Animation'}.get(
        self.kind,self.name)
    return name + ('   ·   '+target if target else '')


class Document:
  """The editor uses LF internally. Changes are applied only to the addressed occurrence."""
  def __init__(self,text):
    self.lines = text.split('\n')
    self.sections = []
    for i,line in enumerate(self.lines):
      m = re.fullmatch(r'\s*\[([^\]]+)\]\s*(?:;.*|//.*)?',line)
      if m:
        self.sections.append(Section(m[1].strip(),i,i+1,[]))
      elif self.sections and line.strip() and not line.lstrip().startswith((';','//','#')):
        self.sections[-1].end = i+1
    # Associate repeated [SECTION_...] headers by source position.
    index = -1
    for entry in IniDoc(text).entries:
      while index+1<len(self.sections) and self.sections[index+1].start<entry.line:
        index += 1
      if index>=0 and self.sections[index].name==entry.section:
        self.sections[index].entries.append(entry)

  def text(self):
    return '\n'.join(self.lines)

  def update(self,entry,value):
    if any(v in value for v in (';','//','\n','\r','\x00')):
      raise ValueError('Use the INI tab for multiline values or comments.')
    line = self.lines[entry.line]
    head,_,tail = line.partition('=')
    data = re.split(r';|//',tail,maxsplit=1)[0]
    comment = tail[len(data):]
    lead = data[:len(data)-len(data.lstrip())]
    gap = data[len(data.rstrip()):] if data.strip() else (' ' if comment else '')
    self.lines[entry.line] = head+'='+lead+value+gap+comment
    entry.value = value

  def add_property(self,section,name,value):
    if section.kind==SHADER:
      i = 0
      while section.field('PROP_'+str(i)):
        i += 1
      lines = [f'PROP_{i} = {name}, {value}']
    elif section.kind==ADJUST:
      i = 0
      while any(section.field(k) for k in (f'KEY_{i}',f'VALUE_{i}',f'VALUE_{i}_OFF')):
        i += 1
      lines = [f'KEY_{i} = {name}', f'VALUE_{i} = {value}']
    else:
      raise ValueError('Select a shader or material section first.')
    self.lines[section.end:section.end] = lines

  def set_texture(self,section,slot,filename):
    """Replace only the selected binding. Leave unfamiliar compound bindings intact."""
    for entry in section.entries:
      match = re.fullmatch(r'RESOURCE_(\d+)',entry.key,re.I)
      current,_,inline = entry.value.partition(',')
      if not match or current.strip()!=slot:
        continue
      file = section.field('RESOURCE_FILE_'+match[1])
      solid = section.field('RESOURCE_COLOR_'+match[1])
      if solid or bool(file)==bool(inline):
        raise ValueError(f'{slot} already has a colour or compound binding. Check the INI tab.')
      if file:
        self.update(file,filename)
      else:
        self.update(entry,f'{slot}, {filename}')
      return
    i = 0
    while any(section.field(k) for k in (f'RESOURCE_{i}',f'RESOURCE_FILE_{i}',f'RESOURCE_COLOR_{i}')):
      i += 1
    self.lines[section.end:section.end] = [f'RESOURCE_{i} = {slot}',f'RESOURCE_FILE_{i} = {filename}']

  def append(self,kind,body):
    names = {s.name.upper() for s in self.sections}
    i = 0
    while f'{kind}_{i}' in names:
      i += 1
    if self.lines[-1].strip():
      self.lines.append('')
    if self.lines==['']:
      self.lines.clear()
    self.lines.extend([f'[{kind}_{i}]',*body,''])

  def create(self,preset,key,name):
    kind,props = TEMPLATES[preset]
    body = [f'{key} = {selector(name)}']
    i = 0
    for prop,value in props.items():
      if prop in ('SHADER','CONDITION'):
        body.append(f'{prop} = {value}')
      elif kind==SHADER:
        body.append(f'PROP_{i} = {prop}, {value}')
        i += 1
      else:
        body.extend([f'KEY_{i} = {prop}',f'VALUE_{i} = {value}'])
        if 'CONDITION' in props:
          body.append(f'VALUE_{i}_OFF = 0')
        i += 1
    self.append(kind,body)


class PreviewTextures:
  """Use the native asset reader's directory and size checks, without loading includes."""
  def __init__(self,folder):
    self.config = csp_rules.Config()
    self.config.local = Path(folder).resolve()
    self.config.shared = None
    self.config._resources = {}
    self.root = self.config.local/'extension'
    self.decoded = {}
    self.bytes = 0

  def select(self,path):
    path = Path(path)
    if path.is_symlink() or not path.resolve().is_relative_to(self.root):
      raise ValueError('Choose an image in this car’s extension folder.')
    name = path.resolve().relative_to(self.root).as_posix()
    if any(c in name for c in (';','\n','\r','$')):
      raise ValueError('Use a filename without INI special characters.')
    self.load(name,False)
    return name

  def load(self,value,solid):
    from .viewer import decode_texture
    key = self.config._image(self.root,value,solid)
    if key not in self.decoded:
      image = decode_texture(self.config.images[key])
      if not image or self.bytes+len(image[2])>192<<20:
        raise ValueError('Unsupported image or CSP preview texture limit reached.')
      self.decoded[key] = image
      self.bytes += len(image[2])
    return key


def restore_endings(text,original):
  """Keep mixed line endings for untouched blocks, as well as consistent LF or CRLF."""
  if '\r' not in original:
    return text
  default = '\r\n' if '\r\n' in original else '\r'
  if '\n' not in original.replace(default,'') and '\r' not in original.replace(default,''):
    return text.replace('\n',default)
  from difflib import SequenceMatcher
  old = re.split(r'\r\n?|\n',original)
  new = text.split('\n')
  before = re.findall(r'\r\n?|\n',original)
  after = [default]*(len(new)-1)
  for _,i,j,k,l in SequenceMatcher(None,old,new).get_opcodes():
    for a,b in zip(range(i,min(j,len(before))),range(k,min(l,len(after)))):
      after[b] = before[a]
  return ''.join(line+ending for line,ending in zip(new,after))+new[-1]
