"""Editable text and shift lights for Assetto Corsa digital_instruments.ini."""
from collections import Counter
import math
import re
import numpy as np
from . import effects,kn5
from .acdata import IniDoc

FILE = 'data/digital_instruments.ini'
TYPES = {'SPEED':'Speed','RPM':'Engine speed','GEAR':'Gear','PLACE_HOLDER':'Label',
         'WATER_TEMP':'Coolant temperature','FUEL':'Fuel','LAPTIME':'Lap time',
         'CLOCK':'Clock','AMBIENT_TEMP':'Air temperature','CURRENT_LAP':'Lap',
         'TC_LEVEL':'Traction control','ABS_LEVEL':'ABS level','TURBO_BOOST':'Turbo boost'}
TARGET = re.compile(r'^(ITEM|LED)_(\d+)$')
UNSAFE = re.compile(r'[\r\n\x00;\[\]=]|//')


def num(value,default=0):
  try:
    n = float(value)
    return n if math.isfinite(n) and abs(n)<1e8 else default
  except (TypeError,ValueError):
    return default


def vec(value,default):
  parts = value.split(',')
  return tuple(num(parts[i],v) if i<len(parts) else v for i,v in enumerate(default))


def fmt(value):
  return ','.join(f'{v:.7g}' for v in value)


class Block:
  def __init__(self,name,raw,unique=True):
    self.name = name
    self.raw = raw
    self.doc = IniDoc(raw)
    self.original = {e.key:e.value for e in self.doc.entries}
    self.data = self.original.copy()
    self.family = name.partition('_')[0]
    self.editable = unique and bool(TARGET.fullmatch(name)) and (
      self.family=='LED' and 'OBJECT_NAME' in self.data or
      self.family=='ITEM' and self.data.get('TYPE') in TYPES)
    if len(self.original)!=len(self.doc.entries):
      self.editable = False
    self.new = False

  @property
  def led(self):
    return self.family=='LED'

  @property
  def binding(self):
    return self.data.get('OBJECT_NAME' if self.led else 'PARENT','')

  @property
  def label(self):
    return 'Shift light' if self.led else TYPES.get(self.data.get('TYPE'),'Custom')

  def output(self):
    if self.original==self.data and not self.new:
      return self.raw
    if not self.editable:
      raise ValueError(f'{self.name} is protected.')
    doc = IniDoc(self.raw)
    for k,v in self.data.items():
      if self.original.get(k)==v:
        continue
      if UNSAFE.search(v) or (k=='FONT' and ('/' in v or '\\' in v or ':' in v or not v)):
        raise ValueError(f'Unsupported value for {self.name} / {k}.')
      doc.set(self.name,k,v)
    return doc.text()

  def reading(self,rpm,speed,gear):
    d = self.data
    kind = d.get('TYPE')
    mph = d.get('UNITS','').upper()=='MPH'
    sample = {'RPM':str(round(rpm)), 'SPEED':str(round(speed*(.621371 if mph else 1))),
              'GEAR':str(gear),'PLACE_HOLDER':d.get('TEXT',''),
              'FUEL':'37.5','CLOCK':'14:36','LAPTIME':'1:34.120','WATER_TEMP':'87',
              'AMBIENT_TEMP':'24','CURRENT_LAP':'3','TC_LEVEL':'2','ABS_LEVEL':'1','TURBO_BOOST':'0.8'}
    return d.get('PREFIX','')+sample.get(kind,'')+d.get('POSTFIX','')

  def lamp(self,rpm):
    if rpm>=num(self.data.get('RPM_SWITCH'),7000):
      return vec(self.data.get('EMISSIVE',''),(75.,8.,0.))
    return None


class Instruments:
  def __init__(self,raw):
    self.raw = raw
    text,self.encoding = effects.decode(raw)
    self.newline = '\r\n' if (not text or '\r\n' in text) else '\n'
    # Keep unsupported blocks, inactive comments and line endings verbatim.
    headers = list(re.finditer(r'^[ \t]*\[([^\]\r\n]+)\]',text,re.M))
    names = [h[1].strip() for h in headers]
    counts = Counter(k.upper() for k in names)
    self.prefix = text[:headers[0].start()] if headers else text
    self.blocks = []
    for i,header in enumerate(headers):
      end = headers[i+1].start() if i+1<len(headers) else len(text)
      name = names[i]
      self.blocks.append(Block(name,text[header.start():end],counts[name.upper()]==1))

  @property
  def items(self):
    return [b for b in self.blocks if b.editable]

  def add(self,kind,binding,position=(0,0,0),size=.02,font='digital_big'):
    family = 'LED' if kind=='LED' else 'ITEM'
    names = {b.name.upper() for b in self.blocks}
    i = 0
    while f'{family}_{i}' in names:
      i += 1
    name = f'{family}_{i}'
    block = Block(name,'['+name+']'+self.newline)
    if kind=='LED':
      block.data = dict(OBJECT_NAME=binding,RPM_SWITCH='6500',EMISSIVE='75,8,0',
                        DIFFUSE='0.1',BLINK_SWITCH='7500',BLINK_HZ='5')
    elif kind in TYPES:
      block.data = dict(PARENT=binding,POSITION=fmt(position),TYPE=kind,SIZE=f'{size:.7g}',
                        COLOR='255,255,255,255',INTENSITY='2',FONT=font,VERSION='2',ALIGN='CENTER')
      if kind=='SPEED':
        block.data['UNITS'] = 'KPH'
      if kind=='PLACE_HOLDER':
        block.data['TEXT'] = 'RPM'
    else:
      raise ValueError('Unknown digital instrument.')
    block.new = block.editable = True
    self.blocks.append(block)
    return block

  def preset(self,binding,width=.16,height=.065,font='digital_big',captions=False):
    unit = min(width/10,height/3.5)
    items = []
    for kind,x,size,color in [('SPEED',.31,1.,'235,250,255,255'),('GEAR',0,1.8,'255,138,55,255'),
                              ('RPM',-.29,1.,'103,232,224,255')]:
      item = self.add(kind,binding,(x*width,0,0),size*unit,font)
      item.data['COLOR'] = color
      items.append(item)
    if captions:
      for x,label in [(.31,'KM/H'),(0,'GEAR'),(-.29,'RPM')]:
        item = self.add('PLACE_HOLDER',binding,(x*width,-1.21*unit,0),.44*unit,'arial_big')
        item.data.update(TEXT=label,COLOR='175,186,198,255',INTENSITY='1')
        items.append(item)
    return items

  def remove(self,item):
    if not item.editable:
      raise ValueError('This instrument is protected.')
    # AC expects contiguous numbering. Never silently renumber user blocks.
    index = int(item.name.split('_')[1])
    for b in self.blocks:
      m = TARGET.fullmatch(b.name.upper())
      if m and m[1]==item.family and int(m[2])>index and (not item.new or b.new):
        raise ValueError('Remove the highest numbered '+item.family+' first to keep AC numbering intact.')
      if item.family=='ITEM' and not item.new and 'ITEM_REF' in b.data:
        raise ValueError('This display uses item references. Edit numbered dependencies in Car data.')
    self.blocks.remove(item)

  def render(self,groups,meshes):
    text = self.prefix
    for b in self.blocks:
      if b.editable and (b.new or b.data!=b.original):
        lookup = meshes if b.led else groups
        if not b.binding or lookup.get(b.binding,0)!=1:
          raise ValueError(f'{b.name} needs a unique '+('mesh.' if b.led else 'display parent.'))
      if b.new and text:
        if not text.endswith(('\n','\r')):
          text += self.newline
        if not text.endswith(self.newline*2):
          text += self.newline
      text += b.output()
    return text.encode(self.encoding)


def display_frame(mesh,parent_world):
  """Fit an orthonormal, metre-scaled display facing the driver's seat."""
  if not mesh.is_mesh or mesh.kind==kn5.SKINNED_MESH or len(mesh.vertices)<3:
    raise ValueError('Pick a rigid display mesh.')
  points = mesh.vertices['pos'] @ parent_world[:3,:3]+parent_world[3,:3]
  if not np.isfinite(points).all():
    raise ValueError('Invalid screen geometry.')
  centre = points.mean(axis=0)
  _,s,axes = np.linalg.svd(points-centre,full_matrices=False)
  if s[1]<.0001:
    raise ValueError('This part is too small to hold a screen.')
  z = axes[-1].copy()
  if z[2]<0:
    z *= -1
  x = np.cross([0,1.,0],z)
  if np.linalg.norm(x)<.01:
    x = np.cross([0,0,-1.],z)
  x /= np.linalg.norm(x)
  y = np.cross(z,x)
  frame = np.eye(4)
  frame[:3,:3] = [x,y,z]
  local = (points-centre) @ frame[:3,:3].T
  lo,hi = local.min(axis=0),local.max(axis=0)
  origin = (lo+hi)/2
  origin[2] = lo[2]-.001
  frame[3,:3] = centre+origin @ frame[:3,:3]
  return frame,(hi-lo)[:2]


def anchor(model,mesh,world,name):
  parent = next((p for p,_,_ in model.root.walk() if any(ch is mesh for ch in p.children)),None)
  if parent is None or parent.is_mesh or not re.fullmatch(r'SDK_DISPLAY_\d+',name):
    raise ValueError('Select a screen with a transform parent.')
  frame,size = display_frame(mesh,world)
  node = kn5.Node(kn5.NODE,name,matrix=frame @ np.linalg.inv(world))
  return parent,node,frame,size


SCREEN_COLOR = (12,16,22,255)


def dark_face(model):
  """Stage a separate screen material. No edits to shared artwork."""
  from . import convert,shaders
  names = {m.name.casefold() for m in model.materials}
  i = 1
  while f'sdk_screen_{i}' in names:
    i += 1
  material = kn5.Material(f'SDK_SCREEN_{i}')
  shaders.apply_preset(material,'ksPerPixel')
  material.set_prop('ksSpecular',.02)
  scratch = kn5.KN5(materials=[material],textures=list(model.textures))
  convert.set_diffuse_colour(scratch,material,SCREEN_COLOR,fresh=True)
  return material,scratch.textures[-1]
