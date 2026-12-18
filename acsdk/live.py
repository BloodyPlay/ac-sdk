"""Offline Assetto Corsa preview. Frame layout matches game/ACSDKLive.lua."""
import hashlib
import os
from pathlib import Path
import re
import secrets
import struct
import subprocess
import tempfile
import threading
import time
import weakref

from . import custom_showroom as cm, kn5

SOURCE = Path(__file__).with_name('game')
VERSION = 3
CONTROL = struct.Struct('<II7fI124sI')
FRAME = struct.Struct('<8I128s128s128s256s')
RENDER, ORBIT, SNAPSHOT = 1, 2, 4
MAX_BYTES = 8192 * 4320 * 4


def app_dir(root):
  if not root:
    raise OSError('Select the Assetto Corsa folder in the editor first.')
  return Path(root)/'apps/lua/ACSDKLive'


def install(root):
  folder = app_dir(root)
  if not (Path(root)/'acs.exe').is_file() or not (Path(root)/'extension').is_dir():
    raise OSError('Assetto Corsa with CSP is required.')
  folder.mkdir(parents=True, exist_ok=True)
  for name in ('ACSDKLive.lua', 'manifest.ini'):
    path = folder/name
    data = (SOURCE/name).read_bytes()
    if path.exists():
      if path.read_bytes().replace(b'\r\n', b'\n') != data.replace(b'\r\n', b'\n'):
        raise FileExistsError(f'Back up the existing app before updating {path}')
    else:
      with path.open('xb') as f:
        f.write(data)
  return folder


def prepare():
  folder = cm.prepare().parent
  source = SOURCE/'LiveReader.cs'
  key = hashlib.sha256(source.read_bytes()).hexdigest()[:16]
  exe = folder/f'LiveReader-{key}.exe'
  if not exe.exists():
    compiler = Path(os.environ['SystemRoot'])/'Microsoft.NET/Framework/v4.0.30319/csc.exe'
    with tempfile.TemporaryDirectory(dir=folder) as temp:
      target = Path(temp)/exe.name
      result = subprocess.run([compiler, '/nologo', '/target:exe', '/platform:x86', '/unsafe',
                               '/optimize+', '/r:SlimDX.dll', '/out:'+str(target), source],
                              cwd=folder, capture_output=True, timeout=60,
                              creationflags=subprocess.CREATE_NO_WINDOW)
      if result.returncode:
        raise OSError((result.stdout + result.stderr).decode(errors='replace')[:800])
      os.replace(target, exe)
  return exe


class Snapshot:
  """Keep a private static KN5 alive until CSP has read it or the request is cancelled."""
  def __init__(self, folder, model, skins):
    self.token = secrets.randbelow(999999999) + 1
    self.path = folder/f'preview-{self.token}.kn5'
    with self.path.open('xb') as fp:
      try:
        for tex in model.textures:
          if tex.name in skins:
            tex.data = skins[tex.name].read_bytes()
        kn5.write_stream(model, fp)
      except Exception:
        fp.close()
        self.path.unlink(missing_ok=True)
        raise
    self._cleanup = weakref.finalize(self, _remove, self.path)

  def cleanup(self):
    self._cleanup()


def _identity(path):
  stat = path.stat()
  return f'{stat.st_ino}-{stat.st_size}-{stat.st_mtime_ns}'


def _remove(path):
  # CSP can keep the KN5 mapped in its pool until the practice ends.
  try:
    path.unlink(missing_ok=True)
  except PermissionError:
    marker = path.with_suffix('.retired')
    with marker.open('x', encoding='ascii') as f:
      f.write(_identity(path))
    collect(path.parent)


def _sweep(folder):
  retry = False
  for marker in folder.glob('preview-*.retired'):
    if not re.fullmatch(r'preview-[0-9]{1,9}\.retired', marker.name) or marker.is_symlink():
      continue
    path = marker.with_suffix('.kn5')
    try:
      if path.exists():
        if path.is_symlink() or marker.stat().st_size > 100 or marker.read_text() != _identity(path):
          continue
        path.unlink()
      marker.unlink(missing_ok=True)
    except PermissionError:
      retry = True
    except (OSError, UnicodeError):
      continue
  return retry


_lock = threading.Lock()
_collectors = set()


def collect(folder):
  """Retry only retired files owned by this app, including after an editor restart."""
  def run():
    while True:
      with _lock:
        if not _sweep(folder):
          _collectors.discard(folder)
          return
      time.sleep(3)

  with _lock:
    if folder not in _collectors:
      _collectors.add(folder)
      threading.Thread(target=run, daemon=True).start()


if __name__ == '__main__':
  import sys
  from . import carfolder
  print(prepare())
  print(install(sys.argv[1] if len(sys.argv) > 1 else carfolder.find_ac_dir()))
