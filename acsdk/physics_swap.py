"""Prepare an isolated physics transplant. Only commit after the user reviews it."""
from pathlib import Path
import math
import re

from . import carbase, datarepair, engine_power, physics_presets
from .acdata import IniDoc,LutDoc,decode_text


_REQUIRED = set(carbase.REQUIRED)-{'lods.ini'}
_OPTIONAL = {'electronics.ini','setup.ini','fuel_cons.ini','drs.ini','kers.ini','ers.ini',
             'ai.ini','steer_brake_controller.ini','turbo.ini','wing_controllers.ini',
             'rear_steer.ini','suspension_controllers.ini','aero_controllers.ini'}
_TURBO = re.compile(r'(ctrl|controller)_(turbo|boost|engine|throttle)\w*\.ini')


def _managed(name,engine_only):
  if engine_only:
    return name in {'engine.ini','turbo.ini'} or bool(_TURBO.fullmatch(name))
  return (name in _REQUIRED or name in _OPTIONAL or
          bool(re.fullmatch(r'(?:ctrl|controller)_\w+\.ini',name)))


def _snapshot(data):
  if (data.parent/'data.acd').exists():
    raise ValueError('Packed target data.acd is read-only. Unpack it before replacing physics.')
  if data.is_symlink() or (hasattr(data,'is_junction') and data.is_junction()):
    raise ValueError('Cannot replace physics in a linked data folder.')
  files = {}
  for path in data.iterdir():
    if path.suffix.lower() not in ('.ini','.lut','.rto'):
      continue
    if path.is_symlink() or not path.is_file() or path.name.lower() in files:
      raise ValueError(f'Linked or ambiguous data file: {path.name}')
    files[path.name.lower()] = path.read_bytes()
  return files


def _preserve(donor,target,sections):
  """Keep cockpit/visual sections, including unknown keys and comments."""
  def lines(raw,keep):
    selected = False
    for line in decode_text(raw)[0].splitlines():
      header = re.match(r'\s*\[([^\]]+)\]',line)
      if header:
        selected = header[1].strip().upper() in sections
      if selected==keep:
        yield line
  return ('\n'.join([*lines(donor,False),*lines(target,True)])+'\n').encode()


def _references(name,doc):
  for entry in doc.entries:
    if entry.section.startswith('__CM_') or not entry.value.lower().endswith(('.lut','.rto')):
      continue
    if (name=='engine.ini' and entry.section=='COAST_CURVE' and
        doc.get('HEADER','COAST_CURVE') in ('FROM_COAST_REF','FROM_COAST_DATA')):
      continue
    yield entry.value


def _docs(raw):
  docs = {}
  def load(name,cls):
    text,enc = decode_text(raw[name])
    docs[name] = cls(text)
    docs[name].encoding = ('utf-8' if enc=='utf-8-sig' and not raw[name].startswith(b'\xef\xbb\xbf')
                           else enc)
  for name in physics_presets.FILES:
    if name in raw:
      load(name,IniDoc)
  if 'engine.ini' not in docs:
    raise ValueError('Missing engine.ini.')
  curve = engine_power.filename(docs['engine.ini'])
  if curve!='engine.ini' and curve in raw:
    load(curve,LutDoc)
  power = engine_power.Curve(docs)
  power.samples(float(docs['engine.ini'].get('ENGINE_DATA','LIMITER','0')))
  return docs


def _align_plate(before,files):
  """Keep a single existing collision plate in model space after a CG shift."""
  if 'colliders.ini' not in before or 'car.ini' not in before:
    return
  plate = carbase._doc(before,'colliders.ini')
  if plate.sections!=['COLLIDER_0']:
    return
  def vec(doc,section,key):
    values = tuple(map(float,doc.get(section,key,'').split(',')))
    if len(values)!=3 or not all(map(math.isfinite,values)):
      raise ValueError
    return values
  try:
    old = vec(carbase._doc(before,'car.ini'),'BASIC','GRAPHICS_OFFSET')
    new = vec(carbase._doc(files,'car.ini'),'BASIC','GRAPHICS_OFFSET')
    centre = vec(plate,'COLLIDER_0','CENTRE')
  except ValueError:
    return
  if new!=old:
    value = ','.join(carbase._fmt(c+b-a) for c,a,b in zip(centre,old,new))
    plate.set('COLLIDER_0','CENTRE',value)
    files['colliders.ini'] = plate.text().encode('utf-8')


class Swap:
  def __init__(self,data,donor,engine_only=False):
    self.data = Path(data)
    self.donor = Path(donor)
    if self.donor.name.lower()=='data' and (self.donor/'car.ini').is_file():
      self.donor = self.donor.parent
    if self.donor.resolve()==self.data.parent.resolve() or (self.donor/'data').resolve()==self.data.resolve():
      raise ValueError('Choose a different donor car.')
    self.engine_only = engine_only
    self.before = _snapshot(self.data)
    raw,self.source = carbase.read_donor(str(self.donor))
    donor_files = {k.lower():v for k,v in raw.items()}
    required = {'engine.ini'} if engine_only else _REQUIRED
    for name in sorted(required):
      if not donor_files.get(name,b'').strip():
        raise ValueError(f'Missing donor file: {name}')
      doc = carbase._doc(donor_files,name)
      for section,key in carbase.REQUIRED[name]:
        if not doc.get(section,key):
          raise ValueError(f'Check donor {name} [{section}] {key}.')
    self.files = {k:v for k,v in donor_files.items() if _managed(k,engine_only)}
    self.retire = {k for k in self.before if _managed(k,engine_only) and k not in self.files}
    if not engine_only:
      for name,sections in [('car.ini',{'INFO','GRAPHICS'}),('brakes.ini',{'DISCS_GRAPHICS'})]:
        if name in self.before:
          self.files[name] = _preserve(self.files[name],self.before[name],sections)
    protected,replaceable = set(),set()
    for name in self.before:
      if name.endswith('.ini'):
        owned = replaceable if _managed(name,engine_only) else protected
        owned.update(k.lower() for k in _references(name,carbase._doc(self.before,name)))
    aliases = {}
    for name in list(self.files):
      doc = carbase._doc(self.files,name)
      for ref in list(_references(name,doc)):
        key = engine_power.local_name(ref)
        if not donor_files.get(key,b'').strip():
          raise ValueError(f'{name} needs {ref}, missing from the donor.')
        if key in protected and self.before.get(key)!=donor_files[key]:
          if key not in aliases:
            dest = 'sdk_swap_'+key
            while (dest in protected or dest in donor_files or dest in aliases.values()
                   or (dest in self.before and dest not in replaceable)):
              dest = '_'+dest
            aliases[key] = dest
          for e in doc.entries:
            if e.value.lower()==key:
              doc.set(e.section,e.key,aliases[key])
          self.files[name] = doc.text().encode('utf-8')
        self.files[aliases.get(key,key)] = donor_files[key]
    if not engine_only and 'throttle.lut' in donor_files and 'throttle.lut' not in protected:
      self.files['throttle.lut'] = donor_files['throttle.lut']
    combined = {k:v for k,v in self.before.items() if k not in self.retire}
    combined.update(self.files)
    self.docs = _docs(combined)
    self.label = 'Engine only' if engine_only else 'Full physics'

  def proposed(self,changes):
    files = self.files.copy()
    for name,doc in changes.items():
      if name not in self.docs or (self.engine_only and name not in self.files):
        raise ValueError(f'Unexpected file: {name}')
      files[name] = doc.text().encode(getattr(doc,'encoding','utf-8'))
    if not self.engine_only:
      _align_plate(self.before,files)
    return {k:v for k,v in files.items() if self.before.get(k)!=v}

  def commit(self,changes):
    files = self.proposed(changes)
    if not files and not self.retire:
      raise ValueError('Physics already matches this donor.')
    if _snapshot(self.data)!=self.before:
      raise ValueError('Car data changed during preview. Reopen the donor before saving.')
    names = {p.name.lower():p.name for p in self.data.iterdir()}
    return datarepair._apply(self.data,{names.get(k,k):v for k,v in files.items()},
                             retire=sorted(names[k] for k in self.retire))
