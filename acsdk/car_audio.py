"""CSP mixer and AC sound bank transactions. No game-wide files are edited."""
from dataclasses import dataclass
import math
import os
from pathlib import Path
import shutil
import tempfile
import uuid

from . import effects
from .acdata import IniDoc
from .cardata import CarData

VOLUME = 'AUDIO_VOLUME'
PITCH = 'AUDIO_PITCH'
ENGINES = ('ENGINE_EXT','ENGINE_INT')
CHANNELS = {'BACKFIRE_EXT':'Backfire outside','BACKFIRE_INT':'Backfire inside',
            'TURBO':'Turbo','LIMITER':'Rev limiter','TRANSMISSION':'Transmission',
            'GEAR_EXT':'Gear shifts outside','GEAR_INT':'Gear shifts inside'}
KEYS = [(s,k) for k in ENGINES for s in (VOLUME,PITCH)]+[(VOLUME,k) for k in CHANNELS]


def rev_range(folder):
  """Use the target's saved engine settings for the preview sweep."""
  try:
    doc = CarData(folder).ini('engine.ini')
    if doc:
      low = int(float(doc.get('ENGINE_DATA','MINIMUM','900')))
      high = int(float(doc.get('ENGINE_DATA','LIMITER','7000')))
      if 100<=low<high<=30000:
        return low,high
  except (OSError,ValueError,OverflowError):
    pass
  return 900,7000


def _stamp(path):
  if path.is_symlink() or (hasattr(path,'is_junction') and path.is_junction()):
    raise ValueError(f'Linked path. Edit the original folder instead: {path.name}')
  try:
    s = path.stat()
    return s.st_size,s.st_mtime_ns,s.st_ino
  except FileNotFoundError:
    return None


def _mapping(path,car_id):
  """Use exact path components so car and car_drift never share events."""
  if not path.is_file():
    return {},[]
  result = {}
  shared = []
  prefix = 'event:/cars/'+car_id.lower()+'/'
  for line in effects.decode(path.read_bytes())[0].splitlines():
    words = line.strip().split(None,1)
    if len(words)!=2:
      continue
    address = words[1].lower()
    if address=='bank:/'+car_id.lower():
      event = ''
    elif address.startswith(prefix):
      event = words[1][len(prefix):]
    elif (address.startswith('bus:/') or address in ('bank:/common','bank:/showroom') or
          (address.startswith('event:/') and not address.startswith('event:/cars/'))):
      shared.append(line.strip())
      continue
    else:
      continue
    try:
      result[event] = '{'+str(uuid.UUID(words[0]))+'}'
    except ValueError:
      continue
  return result,shared


@dataclass
class Bank:
  path: Path
  mapping: dict
  stamp: tuple
  shared: list

  @property
  def car(self):
    return self.path.stem

  @property
  def events(self):
    return {key.upper():value for key,value in self.mapping.items() if key}

  @classmethod
  def load(cls,folder,game=None):
    folder = Path(folder)
    sfx = folder/'sfx'
    _stamp(sfx)
    path = sfx/(folder.name+'.bank')
    stamp = _stamp(path)
    if not stamp:
      raise ValueError(f'Missing sfx/{path.name}')
    with path.open('rb') as f:
      head = f.read(12)
    if head[:4]!=b'RIFF' or head[8:]!=b'FEV ' or len(head)<12 or int.from_bytes(head[4:8],'little')+8>stamp[0]:
      raise ValueError(f'Invalid or incomplete FMOD bank: {path.name}')
    local = sfx/'GUIDs.txt'
    _stamp(local)
    ids,shared = _mapping(local,folder.name)
    if not any(ids) and game:
      ids,shared = _mapping(Path(game)/'content/sfx/GUIDs.txt',folder.name)
    bank = cls(path,ids,stamp,shared)
    if not any(k in bank.events for k in ENGINES):
      raise ValueError(f'No engine events for {folder.name} in local or game GUIDs.txt.')
    return bank

  def retarget(self,target):
    if not all(k in self.events for k in ENGINES):
      raise ValueError('The donor needs both interior and exterior engine events.')
    rows = []
    for event,guid in self.mapping.items():
      path = f'event:/cars/{target}/{event}' if event else f'bank:/{target}'
      rows.append(f'{guid} {path}\r\n')
    rows.extend(line+'\r\n' for line in self.shared)
    return ''.join(rows).encode('utf-8')


class Mix:
  def __init__(self,raw):
    self.raw = raw
    self.text,self.encoding = effects.decode(raw)
    doc = IniDoc(self.text)
    self.values,self.keys,self.locked = {},{},set()
    for section,key in KEYS:
      sections = [s for s in doc.sections if s.upper()==section]
      entries = [e for e in doc.entries if e.section.upper()==section and e.key.upper()==key]
      self.keys[section,key] = (sections[0] if sections else section,entries[0].key if entries else key)
      try:
        value = float(entries[0].value) if entries else 1.
        if (len(entries)>1 or len(sections)>1 or not math.isfinite(value) or
            value<0 or value>10 or (section==PITCH and value==0)):
          raise ValueError
      except ValueError:
        self.locked.add((section,key))
        value = 1.
      self.values[section,key] = value

  def render(self,values):
    doc = IniDoc(self.text)
    changed = False
    for key,value in values.items():
      if key not in self.values:
        raise ValueError('Unknown mixer channel.')
      if value==self.values[key]:
        continue
      if key in self.locked or not (0<=value<=10) or (key[0]==PITCH and value==0):
        raise ValueError(f'Cannot edit {key[1]}. Check the CSP audio config.')
      doc.set(*self.keys[key],f'{value:.5f}'.rstrip('0').rstrip('.'))
      changed = True
    if not changed:
      return self.raw
    if self.raw is None:
      doc.trailing_newline = True
    return doc.text().encode(self.encoding)


class SoundProject:
  def __init__(self,folder,game):
    self.folder = Path(folder)
    self.game = Path(game) if game else None
    self.ext = Path('extension/ext_config.ini')
    self.bank = Path('sfx')/(self.folder.name+'.bank')
    self.ids = Path('sfx/GUIDs.txt')
    self.original = self._state()
    self.mix = Mix(effects.read(self.folder/self.ext))
    self.problem = ''
    try:
      self.current = Bank.load(self.folder,self.game)
    except (ValueError,OSError) as exc:
      self.current = None
      self.problem = str(exc)

  def _state(self):
    for path in (self.folder,self.folder/'extension',self.folder/'sfx'):
      _stamp(path)
    return {rel:_stamp(self.folder/rel) for rel in (self.ext,self.bank,self.ids)}

  def save(self,values,donor=None):
    changed = {}
    config = self.mix.render(values)
    if config!=self.mix.raw:
      changed[self.ext] = config
    if donor:
      if donor.path.resolve()==(self.folder/self.bank).resolve():
        raise ValueError('Choose a different donor car.')
      if Bank.load(donor.path.parent.parent,self.game)!=donor:
        raise ValueError('The donor bank or GUIDs changed. Select it again.')
      changed[self.bank] = donor.path
      changed[self.ids] = donor.retarget(self.folder.name)
    if not changed:
      return None
    def check():
      if self._state()!=self.original or effects.read(self.folder/self.ext)!=self.mix.raw:
        raise ValueError('Car sound or CSP config changed outside this window. Reopen Sound.')
    check()
    with tempfile.TemporaryDirectory(dir=self.folder) as temp:
      stage = Path(temp)
      for rel,source in changed.items():
        dest = stage/rel
        dest.parent.mkdir(exist_ok=True)
        if isinstance(source,Path):
          shutil.copyfile(source,dest)
          if _stamp(source)!=donor.stamp:
            raise ValueError('Donor bank changed during the copy.')
        else:
          dest.write_bytes(source)
      check()
      backup = Path(tempfile.mkdtemp(prefix='sound_backup_sdk_',dir=self.folder))
      for rel in changed:
        if self.original[rel]:
          (backup/rel).parent.mkdir(exist_ok=True)
          shutil.copy2(self.folder/rel,backup/rel)
      check()
      done = []
      try:
        for rel in changed:
          path = self.folder/rel
          path.parent.mkdir(exist_ok=True)
          os.replace(stage/rel,path)
          done.append(rel)
      except OSError:
        for rel in reversed(done):
          if self.original[rel]:
            shutil.copy2(backup/rel,self.folder/rel)
          else:
            (self.folder/rel).unlink()
        raise
    return backup
