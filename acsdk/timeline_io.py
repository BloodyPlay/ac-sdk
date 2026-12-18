"""Local animation bindings, clip snapshots and reversible project writes."""
from dataclasses import dataclass
import hashlib
import json
import re
from pathlib import Path

from . import effects,extra_animation
from .acdata import IniDoc


INPUTS = {'SPEED':('Speed',80.,140.,' km/h'), 'RPM':('Engine RPM',2500.,6800.,' rpm'),
          'BRAKE':('Brake',.1,1.,''), 'WIPERS_MODE':('Wipers mode',.5,1.,''),
          **{'EXTRA_'+x:('Extra '+x,.5,1.,'') for x in 'ABCDEFGHIJKLMNOPQRST'}}
MODES = ('Trigger','Progress','Loop')
CONFIG = extra_animation.CONFIG


def filename(name):
  if not name.lower().endswith('.ksanim'):
    name += '.ksanim'
  if (not re.fullmatch(r'[\w-][\w. ()-]{0,95}\.ksanim',name,re.I)
      or re.match(r'^(?:aux|con|prn|nul|com\d|lpt\d) *\.',name,re.I)
      or name.casefold()=='steer.ksanim'):
    raise ValueError('Use a car clip name without folders, reserved names or special characters.')
  return name


def saved_fps(path,clip):
  """Unbound KSANIM files have no rate field. Trust only a matching SDK sidecar."""
  meta = path.with_name(path.name+'.acsdk.json')
  try:
    if not meta.is_symlink() and meta.is_file() and meta.stat().st_size<=64<<20:
      doc = json.loads(meta.read_bytes())
      if doc['version']==1 and doc['clip']==hashlib.sha256(clip).hexdigest() and 1<=doc['fps']<=120:
        return float(doc['fps'])
  except (OSError,ValueError,TypeError,KeyError,RecursionError):
    pass
  return 30.


@dataclass(frozen=True)
class Trigger:
  key: str
  mode: str = 'Trigger'
  low: float = .5
  high: float = 1.
  invert: bool = False

  def validate(self):
    if self.key not in INPUTS or self.mode not in MODES:
      raise ValueError('Choose a supported animation input.')
    if not 0<=self.low<=1e5 or (self.mode=='Progress' and not self.low<self.high<=1e5):
      raise ValueError('Progress needs an end value higher than its start.')
    if self.key not in ('SPEED','RPM','WIPERS_MODE') and (self.low>1 or self.mode=='Progress' and self.high>1):
      raise ValueError('Brake and switch inputs range from 0 to 1.')

  def fraction(self,value):
    self.validate()
    if self.mode=='Progress':
      pos = max(0.,min(1.,(value-self.low)/(self.high-self.low)))
    else:
      pos = float(value>self.low)
    return 1-pos if self.invert else pos

  def fields(self,seconds):
    self.validate()
    if not 0<seconds<=7200:
      raise ValueError('Invalid animation duration.')
    fields = {'INPUT':self.key, 'TIME':f'{seconds:.8g}',
              'INPUT_AS_PROGRESS':str(int(self.mode=='Progress')),
              'LOOP_WHILE_ACTIVE':str(int(self.mode=='Loop'))}
    if self.mode=='Progress':
      fields['INPUT_LUT'] = f'(|{self.low:.8g}={int(self.invert)}|{self.high:.8g}={int(not self.invert)}|)'
    else:
      fields['INPUT_THRESHOLD'] = f'{self.low:.8g}'
      fields['INPUT_THRESHOLD_INVERSE'] = str(int(self.invert))
    if self.mode=='Loop':
      fields['LOOP_KEEP_UNTIL_DONE'] = '1'
    return fields


def _block(text,name):
  matches = list(extra_animation.animation_blocks(text,name))
  if not matches:
    return None
  _,_,doc,fields = matches[0]
  if len(matches)>1 or len(fields)!=len(doc.entries):
    raise ValueError('Duplicate CSP binding. Use Keep CSP or review the INI.')
  return matches[0]


def read_binding(text,name):
  block = _block(text,name)
  if block is None:
    return None
  f = block[-1]
  allowed = {'ACTIVE','FILE','DESCRIPTION','INPUT','TIME','INPUT_AS_PROGRESS','INPUT_LUT',
             'INPUT_THRESHOLD','INPUT_THRESHOLD_INVERSE','LOOP_WHILE_ACTIVE','LOOP_KEEP_UNTIL_DONE',
             'AFFECTS_INTERIOR_SHAPE'}
  unsupported = ValueError('Custom CSP assignment preserved. Use Keep CSP or edit it in the CSP tab.')
  if (f.keys()-allowed or f.get('ACTIVE','1').lower() not in ('1','true','yes')
      or not re.fullmatch(re.escape(name),f.get('FILE',''),re.I)):
    raise unsupported
  def flag(key):
    value = f.get(key,'0').lower()
    if value not in ('0','1','true','false'):
      raise unsupported
    return value in ('1','true')
  key = f.get('INPUT','').upper()
  if flag('INPUT_AS_PROGRESS'):
    if flag('LOOP_WHILE_ACTIVE') or 'INPUT_THRESHOLD' in f or 'INPUT_THRESHOLD_INVERSE' in f:
      raise unsupported
    raw = f.get('INPUT_LUT','(|0=0|1=1|)').strip()
    m = re.fullmatch(r'\(\|?([\d.e+-]+)=([01])\|([\d.e+-]+)=([01])\|?\)',raw.replace(' ',''),re.I)
    if not m or m[2]==m[4]:
      raise unsupported
    value = Trigger(key,'Progress',float(m[1]),float(m[3]),m[2]=='1')
  else:
    if 'INPUT_LUT' in f:
      raise unsupported
    value = Trigger(key,'Loop' if flag('LOOP_WHILE_ACTIVE') else 'Trigger',
                    float(f.get('INPUT_THRESHOLD','.5')),1.,flag('INPUT_THRESHOLD_INVERSE'))
  if key not in INPUTS or 'TIME' in f and not 0<float(f['TIME'])<=7200:
    raise unsupported
  value.validate()
  return value


def bind(text,name,trigger,seconds):
  """Modify only a matching plain block. None explicitly preserves the existing INI."""
  if trigger is None:
    return text
  name = filename(name)
  previous = read_binding(text,name)
  fields = trigger.fields(seconds)
  if previous is None:
    nl = '\r\n' if '\r\n' in text else '\n'
    prefix = nl if text.endswith('\n') else nl*2 if text else ''
    return text+prefix+nl.join(['[ANIMATION_...]',f'FILE = {name}',
                                *(f'{k} = {v}' for k,v in fields.items()),''])
  parts,i,doc,old = _block(text,name)
  mutable = {'INPUT_THRESHOLD','INPUT_THRESHOLD_INVERSE','INPUT_LUT','LOOP_KEEP_UNTIL_DONE'}
  obsolete = mutable-fields.keys()
  for e in reversed(doc.entries):
    if e.key.upper() in obsolete:
      if e.comment:
        doc.lines[e.line] = '; '+doc.lines[e.line]
      else:
        del doc.lines[e.line]
  doc = IniDoc(doc.text())
  keys = {e.key.upper():e.key for e in doc.entries}
  for key,value in fields.items():
    if old.get(key)!=value:
      doc.set(doc.sections[0],keys.get(key,key),value)
  parts[i] = doc.text()
  return ''.join(parts)


def snapshot(folder,name):
  name = filename(name)
  base = 'animations/'+name
  data = {}
  for rel,limit in ((base,40<<20),(base+'.acsdk.json',64<<20),(CONFIG,8<<20)):
    path = Path(folder)/rel
    if path.is_symlink() or not path.resolve().is_relative_to(Path(folder).resolve()):
      raise ValueError('Animation destination outside the car folder.')
    if path.exists() and path.stat().st_size>limit:
      raise ValueError('File too large for the timeline: '+rel)
    data[rel] = effects.read(path)
  return data


def changes(name,original,clip,meta,trigger,seconds):
  base = 'animations/'+filename(name)
  outputs = {base:clip,base+'.acsdk.json':meta}
  if trigger:
    text,enc = effects.decode(original[CONFIG])
    outputs[CONFIG] = bind(text,name,trigger,seconds).encode(enc)
  return {k:v for k,v in outputs.items() if v!=original[k]}


def write(folder,name,original,updates):
  """Refuse stale data and roll back all updated files on a partial failure."""
  current = snapshot(folder,name)
  if current!=original or not updates.keys()<=current.keys():
    raise ValueError('Files changed outside this window. Reopen before saving.')
  written = []
  try:
    for rel,data in updates.items():
      path = Path(folder)/rel
      effects.save(path,data,original[rel])
      written.append((path,data,original[rel]))
  except (OSError,ValueError):
    for path,data,old in reversed(written):
      if effects.read(path)==data:
        if old is None:
          path.unlink()
        else:
          effects.save(path,old,data)
    raise
