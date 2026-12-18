"""Local CSP switches for additional car animations."""
import re
from . import effects
from .acdata import IniDoc

SLOTS = {'ext1.ksanim':'EXTRA_A', 'ext2.ksanim':'EXTRA_B'}
CONFIG = 'extension/ext_config.ini'


def animation_blocks(text,name):
  parts = re.split(r'(?m)(?=^[ \t]*\[)',text)
  for i,part in enumerate(parts):
    if not re.match(r'^\s*\[\s*ANIMATION(?:_[\w.]+)?\s*\]',part,re.I):
      continue
    doc = IniDoc(part)
    if not doc.sections:
      continue
    fields = {e.key.upper():e.value.strip('"\'') for e in doc.entries}
    file = fields.get('FILE','').replace('\\','/').split('/')[-1]
    if file.casefold()==name.casefold():
      yield parts,i,doc,fields


def timing(text,name):
  """Read manual playback speed for direct custom bindings, without evaluating scripts."""
  blocks = list(animation_blocks(text,name))
  if len(blocks)!=1:
    return None
  fields = blocks[0][3]
  if fields.get('ACTIVE','1').lower() in ('0','false','no','off'):
    return None
  try:
    seconds = float(fields['TIME'])
  except (KeyError,ValueError):
    return None
  if .01<=seconds<=7200:
    return seconds,fields.get('LOOP_WHILE_ACTIVE','0').lower() in ('1','true','yes','on')


class Binding:
  """Edit one matching block. CSP permits repeated [ANIMATION_...] headers."""
  def __init__(self,text,filename):
    self.name = filename.lower()
    self.key = SLOTS[self.name]
    self.seconds = 1.
    self.block = None
    self.parts = re.split(r'(?m)(?=^[ \t]*\[)',text)
    self.warning = ''
    for i,part in enumerate(self.parts):
      if not re.match(r'^\s*\[ANIMATION_(?:\d+|\.{3})\]',part,re.I):
        continue
      doc = IniDoc(part)
      fields = {e.key.upper():e.value.strip('"\'') for e in doc.entries}
      file = fields.get('FILE','').replace('\\','/').split('/')[-1].lower()
      key = fields.get('INPUT','').upper()
      if file!=self.name:
        if key==self.key and file:
          self.warning = f'{self.key} also controls {file}.'
        continue
      if self.block is not None or len(fields)!=len(doc.entries):
        raise ValueError('Multiple CSP assignments. Edit the CSP tab to change the binding.')
      if key!=self.key or fields.get('ACTIVE','1').lower() in ('0','false'):
        raise ValueError('Existing custom CSP binding preserved. Change it in the CSP tab.')
      try:
        self.seconds = float(fields.get('TIME','1'))
        if not .1<=self.seconds<=60:
          raise ValueError
      except ValueError:
        raise ValueError('Custom animation time preserved. Change it in the CSP tab.') from None
      self.block = i,doc

  def render(self,seconds):
    if not .1<=seconds<=60:
      raise ValueError('Use a duration between 0.1 and 60 seconds.')
    text = ''.join(self.parts)
    if self.block:
      if abs(seconds-self.seconds)<.00051:
        return text
      i,doc = self.block
      key = next((e.key for e in doc.entries if e.key.upper()=='TIME'),'TIME')
      doc.set(doc.sections[0],key,f'{seconds:g}')
      return ''.join(self.parts[:i]+[doc.text()]+self.parts[i+1:])
    nl = '\r\n' if '\r\n' in text else '\n'
    if text:
      text += nl if text.endswith('\n') else nl*2
    return text+nl.join(('[ANIMATION_...]','FILE = '+self.name,'INPUT = '+self.key,
                         f'TIME = {seconds:g}','INPUT_AS_PROGRESS = 0','LOOP_WHILE_ACTIVE = 0',''))


def save(folder,name,clip,old_clip,config,old_config):
  """Back up changed files. Roll back the clip if the binding fails."""
  if name not in SLOTS:
    raise ValueError('Unknown animation slot')
  path = folder/'animations'/name
  ini = folder/CONFIG
  for dest,expected in [(path,old_clip)]+([(ini,old_config)] if config is not None else []):
    if dest.is_symlink() or not dest.resolve().is_relative_to(folder.resolve()):
      raise ValueError('Destination is outside the car folder')
    if effects.read(dest)!=expected:
      raise ValueError('Files changed outside this window. Reopen before saving.')
  if clip!=old_clip:
    effects.save(path,clip,old_clip)
  try:
    if config is not None and config!=old_config:
      effects.save(ini,config,old_config)
  except (OSError,ValueError):
    if clip!=old_clip and effects.read(path)==clip:
      if old_clip is None:
        path.unlink()
      else:
        effects.save(path,old_clip,clip)
    raise
