"""Temporary offline practice configuration for a locally installed car."""
from datetime import datetime
import os
from pathlib import Path
import re
import subprocess
import tempfile
import threading

from . import effects


def config(raw,car,skin,track,layout='',minutes=0):
  for token in (car,skin,track,layout):
    if any(c in token for c in '\r\n;=/\\[]') or token in ('.','..'):
      raise ValueError('Invalid car, track, skin or layout name.')
  text,enc = effects.decode(raw)
  sections = {
    'RACE':dict(MODEL=car,MODEL_CONFIG='',CARS=1,SKIN=skin,TRACK=track,CONFIG_TRACK=layout,
                RACE_LAPS=1,FIXED_SETUP=0,AI_LEVEL=95),
    'CAR_0':dict(MODEL='-',MODEL_CONFIG='',SKIN=skin),
    'SESSION_0':dict(NAME='Practice',TYPE=1,DURATION_MINUTES=int(minutes),SPAWN_SET='PIT'),
    'REMOTE':dict(ACTIVE=0), 'REPLAY':dict(ACTIVE=0), 'BENCHMARK':dict(ACTIVE=0),
    'RESTART':dict(ACTIVE=0), '__PREVIEW_GENERATION':dict(ACTIVE=0),
    'GHOST_CAR':dict(RECORDING=0,PLAYING=0),
    'LIGHTING':dict(SUN_ANGLE=12),'WEATHER':dict(NAME='3_clear'),
    'TEMPERATURE':dict(AMBIENT=23,ROAD=30),
    'DYNAMIC_TRACK':dict(SESSION_START=100,RANDOMNESS=0,LAP_GAIN=1,SESSION_TRANSFER=100)
  }
  # Discard stale remote/session flags even if the previous launcher wrote
  # duplicate sections or keys. Keep other local driver preferences intact.
  group = ''
  lines = []
  extra = {name:[] for name in sections}
  for line in text.splitlines():
    header = re.match(r'^\s*\[\s*(.*?)\s*\]',line)
    if header:
      group = header[1].upper()
    if re.fullmatch(r'(SESSION|CAR)_[1-9]\d*',group):
      continue
    if group not in sections:
      lines.append(line)
    elif not header and group not in ('REMOTE','REPLAY','SESSION_0') and line.partition('=')[0].strip().upper() not in sections[group]:
      extra[group].append(line)
  for group,values in sections.items():
    lines.append(f'[{group}]')
    lines.extend(f'{k}={v}' for k,v in values.items())
    lines.extend(extra[group])
  return ('\r\n'.join(lines)+'\r\n').encode(enc)


def tracks(root):
  out = []
  for track in sorted((root/'content/tracks').iterdir()):
    if not track.is_dir():
      continue
    for p in sorted(track.glob('models*.ini')):
      if p.stem.lower()=='models':
        out.append((track.name,''))
      elif p.stem.lower().startswith('models_'):
        out.append((track.name,p.stem[7:]))
  return out


def restore(path,generated,original):
  if effects.read(path)!=generated:
    return False
  if original is None:
    path.unlink()
  else:
    atomic(path,original)
  return True


def atomic(path,data):
  with tempfile.NamedTemporaryFile(dir=path.parent,delete=False) as f:
    tmp = Path(f.name)
    try:
      f.write(data)
      f.flush()
      os.fsync(f.fileno())
    except OSError:
      f.close()
      tmp.unlink(missing_ok=True)
      raise
  try:
    os.replace(tmp,path)
  finally:
    tmp.unlink(missing_ok=True)


class Drive:
  def __init__(self):
    self.running = False
    self.result = None

  def launch(self,root,path,car,skin,track,layout,minutes):
    exe = root/'acs.exe'
    if not exe.is_file() or not (root/'content/cars'/car/'skins'/skin).is_dir():
      raise ValueError('Choose an installed car and skin.')
    if self.running:
      raise ValueError('A test session is already running.')
    if os.name=='nt':
      tasklist = Path(os.environ['SystemRoot'])/'System32/tasklist.exe'
      active = subprocess.check_output([str(tasklist),'/FI','IMAGENAME eq acs*','/FO','CSV','/NH'],
                                      creationflags=subprocess.CREATE_NO_WINDOW)
      if re.search(rb'"acs(?:_x86)?\.exe"',active,re.I):
        raise ValueError('Close the running AC session before testing.')
    if path.is_symlink():
      raise ValueError('Cannot temporarily replace a linked race.ini.')
    original = effects.read(path)
    data = config(original,car,skin,track,layout,minutes)
    path.parent.mkdir(parents=True,exist_ok=True)
    backup = None
    if original is not None:
      backup = path.with_name('race.ini.acsdk-'+datetime.now().strftime('%Y%m%d-%H%M%S-%f')+'.bak')
      backup.write_bytes(original)
    if effects.read(path)!=original:
      raise ValueError('race.ini changed while starting. Try again.')
    atomic(path,data)
    def cleanup():
      if not restore(path,data,original):
        return False
      if backup is not None:
        try:
          if not backup.is_symlink() and effects.read(backup)==original:
            backup.unlink()
        except OSError:
          pass  # The original is restored. A locked backup is safe to keep.
      return True
    try:
      proc = subprocess.Popen([str(exe)],cwd=root)
    except OSError:
      cleanup()
      raise
    self.running,self.result = True,None
    def wait():
      try:
        code = proc.wait()
        if cleanup():
          self.result = f'Test drive ended ({code}). Practice settings restored.'
        else:
          self.result = f'race.ini changed externally and was kept. Backup: {backup}'
      except OSError as exc:
        self.result = f'Could not restore race.ini. {exc} · Backup: {backup}'
      finally:
        self.running = False
    # Keep the small cleanup task alive if the editor is closed before the game.
    threading.Thread(target=wait,name='AC practice',daemon=False).start()
    return backup
