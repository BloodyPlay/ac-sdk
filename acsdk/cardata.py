"""Read the active AC car data without extracting or modifying archives."""
from functools import lru_cache
from pathlib import Path, PureWindowsPath
from types import MappingProxyType
from . import acdfile
from .acdata import IniDoc, decode_text


def valid(files):
  car = files.get('car.ini', b'')
  return (any(h in car.upper() for h in (b'[BASIC]', b'[HEADER]')) and
          sum(c < 32 and c not in (9, 10, 13) for c in car) <= len(car) // 200)


def decode_archive(path):
  raw = path.read_bytes()
  names = [path.parent.name]
  names.extend(p.stem for p in path.parent.glob('*.kn5')
               if not p.stem.lower().startswith(('collider', 'driver')))
  for name in dict.fromkeys(n.lower() for n in names):
    try:
      entries = acdfile.read_bytes(raw, acdfile.key_from_name(name))
    except (EOFError, ValueError, OSError, OverflowError):
      continue
    files = {k.lower(): v for k, v in entries.items()
             if k and PureWindowsPath(k).name == k and ':' not in k and k not in ('.', '..')}
    if valid(files):
      if len(files) != len(entries):
        raise ValueError('Unsafe or duplicate names in car archive')
      return files, name
  raise ValueError(f'Cannot read {path.name}. Check the archive and original car folder name.')


@lru_cache(maxsize=6)
def _archive(path, stamp):
  try:
    return MappingProxyType(decode_archive(path)[0]), ''
  except (ValueError, OSError) as exc:
    return MappingProxyType({}), str(exc)


class CarData:
  def __init__(self, folder):
    self.folder = Path(folder).absolute()
    self.path = self.folder / 'data.acd'
    self.files = None
    self.error = ''
    try:
      stat = self.path.stat()
    except FileNotFoundError:
      return
    except OSError as exc:
      self.files, self.error = {}, str(exc)
      return
    self.files, self.error = _archive(self.path, (stat.st_mtime_ns, stat.st_size, stat.st_ino, self.folder.stat().st_mtime_ns))

  @property
  def packed(self):
    return self.files is not None

  def read(self, name):
    if self.packed:
      return self.files.get(name.lower())
    try:
      return (self.folder / 'data' / name).read_bytes()
    except FileNotFoundError:
      return None

  def ini(self, name):
    raw = self.read(name)
    return IniDoc(decode_text(raw)[0]) if raw is not None else None


def data_ini(data_dir, name):
  directory = Path(data_dir)
  if directory.name.lower() == 'data':
    return CarData(directory.parent).ini(name)
  path = directory / name
  return IniDoc.load(path) if path.is_file() else None
