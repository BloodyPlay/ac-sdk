"""Assetto Corsa car mod folders.

A car lives in `<AC>/content/cars/<car_id>/`:

  <model>.kn5            the model (data/lods.ini says which file)
  data/                  physics and setup (*.ini, *.lut, *.rto); the game
                         reads data.acd instead when it exists
  ui/ui_car.json         name, brand, class, specs shown in menus
  ui/badge.png           brand logo
  skins/<skin>/          textures that replace the model's, preview.jpg,
                         livery.png, ui_skin.json
  texture/, animations/, extension/ (CSP ext_config.ini), sfx/
  collider.kn5, driver_base_pos.knh, body_shadow.png, tyre_N_shadow.png

`CarProject` keeps a working folder: a temporary one right after an FBX
import, and the real car folder once it has been saved.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import sys
import tempfile
from contextlib import contextmanager
from pathlib import Path
from datetime import datetime

from . import kn5
from .atomic_file import atomic_file
from .acdata import IniDoc

SUBDIRS = ('data', 'ui', 'skins', 'texture', 'animations', 'extension', 'sfx')
# Files worth taking from a donor car together with its data folder
DONOR_FILES = ('collider.kn5', 'driver_base_pos.knh', 'body_shadow.png',
               'tyre_0_shadow.png', 'tyre_1_shadow.png', 'tyre_2_shadow.png',
               'tyre_3_shadow.png')


def car_id(name: str) -> str:
  """Folder-safe car id: lower case ASCII, digits and underscores."""
  s = name.strip().lower()
  s = re.sub(r'[^a-z0-9_]+', '_', s)
  s = re.sub(r'_+', '_', s).strip('_')
  return s or 'new_car'


# ---------------------------------------------------------------------------
# Finding the game
# ---------------------------------------------------------------------------

def _steam_dirs():
  out = []
  if sys.platform.startswith('win'):
    try:
      import winreg
      for hive, key in ((winreg.HKEY_CURRENT_USER, r'Software\Valve\Steam'),
                        (winreg.HKEY_LOCAL_MACHINE,
                         r'SOFTWARE\WOW6432Node\Valve\Steam')):
        try:
          with winreg.OpenKey(hive, key) as k:
            for value in ('SteamPath', 'InstallPath'):
              try:
                out.append(winreg.QueryValueEx(k, value)[0])
              except OSError:
                pass
        except OSError:
          pass
    except ImportError:
      pass
    for d in (r'C:\Program Files (x86)\Steam', r'C:\Program Files\Steam'):
      out.append(d)
  else:
    home = os.path.expanduser('~')
    out += [os.path.join(home, '.local', 'share', 'Steam'),
            os.path.join(home, '.steam', 'steam'),
            os.path.join(home, '.var', 'app', 'com.valvesoftware.Steam',
                         'data', 'Steam')]
  seen = []
  for d in out:
    d = os.path.normpath(d)
    if os.path.isdir(d) and d not in seen:
      seen.append(d)
  return seen


def _libraries(steam_dir):
  libs = [steam_dir]
  vdf = os.path.join(steam_dir, 'steamapps', 'libraryfolders.vdf')
  if not os.path.isfile(vdf):
    vdf = os.path.join(steam_dir, 'config', 'libraryfolders.vdf')
  try:
    with open(vdf, encoding='utf-8', errors='replace') as fp:
      text = fp.read()
  except OSError:
    return libs
  for m in re.finditer(r'"path"\s+"([^"]+)"', text):
    libs.append(m.group(1).replace('\\\\', '\\'))
  return libs


def is_ac_dir(path):
  return bool(path) and os.path.isdir(os.path.join(path, 'content', 'cars'))


def find_ac_dir():
  """Finds the Assetto Corsa folder through Steam, or returns None."""
  for steam in _steam_dirs():
    for lib in _libraries(steam):
      p = os.path.join(lib, 'steamapps', 'common', 'assettocorsa')
      if is_ac_dir(p):
        return os.path.normpath(p)
  return None


def cars_dir(ac_dir):
  return os.path.join(ac_dir, 'content', 'cars') if ac_dir else None


# ---------------------------------------------------------------------------
# Car folder contents
# ---------------------------------------------------------------------------

def lods_model(folder):
  """The LOD_0 model file named in data/lods.ini, if any."""
  from .cardata import CarData
  from pathlib import PureWindowsPath
  doc = CarData(folder).ini('lods.ini')
  f = (doc.get('LOD_0', 'FILE') or '').strip() if doc else ''
  if PureWindowsPath(f).name == f and f.lower().endswith('.kn5') and ':' not in f:
    return f
  return None


def export_default(source, car=None, previous=None):
  """Prefer the current car's LOD_0, even when editing another KN5."""
  saved = car is not None and car.saved
  folder = car.work_dir if saved else os.path.dirname(os.path.abspath(source))
  try:
    name = (lods_model(folder) or '').strip()
  except OSError:
    name = ''
  # A car's INI must never redirect replacement outside its own folder.
  if (re.fullmatch(r'[^\\/:*?"<>|\x00-\x1f]+\.kn5', name, re.I)
      and name.lower() != 'collider.kn5'):
    target = os.path.join(folder, name)
    if not os.path.islink(target):
      return target
  if previous and not previous.lower().endswith('_edited.kn5'):
    return previous
  return car.model_path if saved else os.path.splitext(source)[0] + '.kn5'


@contextmanager
def staged_export(model, path):
  """Prepare a complete KN5 and a unique backup before any car repairs."""
  folder = os.path.dirname(os.path.abspath(path))
  stage = tempfile.NamedTemporaryFile(dir=folder, suffix='.tmp', delete=False)
  try:
    with stage:
      kn5.write_stream(model, stage)
      stage.flush()
      os.fsync(stage.fileno())
    backup = None
    if os.path.exists(path):
      stamp = datetime.now().strftime('%Y%m%d_%H%M%S_%f')
      backup = f'{path}.{stamp}.bak'
      with open(path, 'rb') as src, open(backup, 'xb') as dst:
        try:
          shutil.copyfileobj(src, dst)
          dst.flush()
        except Exception:
          dst.close()
          os.unlink(backup)
          raise
    with protect_lods(folder):
      yield backup
      os.replace(stage.name, path)
  finally:
    if os.path.exists(stage.name):
      os.unlink(stage.name)


BACKUPS_KEPT = 3     # timestamped KN5 backups Export keeps by default


def prune_backups(path, keep=BACKUPS_KEPT):
  """Deletes all but the newest `keep` timestamped backups of `path`
  (<name>.kn5.YYYYMMDD_HHMMSS_ffffff.bak, made by staged_export). keep <= 0
  keeps them all. The plain <name>.kn5.bak (the original from before the SDK)
  and any other file are never touched. Returns (removed, failed) paths."""
  if keep is None or keep <= 0:
    return [], []
  folder = os.path.dirname(os.path.abspath(path))
  pattern = re.compile(re.escape(os.path.basename(path)) +
                       r'\.(\d{8}_\d{6}_\d{6})\.bak', re.I)
  try:
    names = os.listdir(folder)
  except OSError:
    return [], []
  found = sorted(((m.group(1), n) for n in names
                  if (m := pattern.fullmatch(n))), reverse=True)
  removed, failed = [], []
  for _stamp, name in found[keep:]:
    full = os.path.join(folder, name)
    try:
      os.unlink(full)
      removed.append(full)
    except OSError:
      failed.append(full)
  return removed, failed


def find_model(folder):
  """Best guess of the main .kn5 of a car folder."""
  name = lods_model(folder)
  if name and os.path.isfile(os.path.join(folder, name)):
    return os.path.join(folder, name)
  try:
    files = [f for f in os.listdir(folder) if f.lower().endswith('.kn5')
             and f.lower() != 'collider.kn5']
  except OSError:
    return None
  if not files:
    return None
  files.sort(key=lambda f: ('lod' in f.lower(),
                            -os.path.getsize(os.path.join(folder, f))))
  return os.path.join(folder, files[0])


def is_car_folder(folder):
  return os.path.isdir(os.path.join(folder, 'data')) or \
    os.path.isfile(os.path.join(folder, 'data.acd')) or \
    find_model(folder) is not None


def default_ui_car(name):
  return {
    'name': name, 'brand': '', 'description': '', 'tags': [],
    'class': 'street', 'specs': {
      'bhp': '', 'torque': '', 'weight': '', 'topspeed': '',
      'acceleration': '', 'pwratio': '',
    },
    'torqueCurve': [], 'powerCurve': [], 'country': '',
    'year': __import__('datetime').date.today().year,
    'author': '', 'version': '1.0', 'url': '',
  }


def backup_original(path):
  """Keep the first original only. A partial copy cannot become a backup."""
  backup = str(path) + '.bak'
  if os.path.islink(backup):
    raise ValueError('Cannot safely use a linked backup file.')
  if os.path.isfile(backup):
    return
  with open(path, 'rb') as src, atomic_file(backup, exclusive=True) as dst:
    shutil.copyfileobj(src, dst)


def write_lods(folder, model_file):
  """Creates or updates data/lods.ini so LOD_0 is `model_file`."""
  if os.path.isfile(os.path.join(folder, 'data.acd')):
    return False
  p = os.path.join(folder, 'data', 'lods.ini')
  os.makedirs(os.path.dirname(p), exist_ok=True)
  if os.path.isfile(p):
    doc = IniDoc.load(p)
    if doc.get('LOD_0', 'FILE') == model_file:
      return False
    doc.set('LOD_0', 'FILE', model_file)
    backup_original(p)
    with atomic_file(p, mode='w', encoding=doc.encoding, newline='') as fp:
      fp.write(doc.text())
    return True
  text = ('[COCKPIT_HR]\nDISTANCE_SWITCH=0\n\n'
          f'[LOD_0]\nFILE={model_file}\nIN=0\nOUT=500\n')
  with atomic_file(p, mode='w', encoding='utf-8') as fp:
    fp.write(text)
  return True


def copy_donor(donor, folder, overwrite=False):
  """Copies physics data and helper files from another car folder.

  Returns a list of what was copied. data.acd cannot be reused (it is
  encrypted with the folder name), so the donor needs an unpacked data/.
  """
  done = []
  src_data = os.path.join(donor, 'data')
  if not os.path.isdir(src_data):
    raise FileNotFoundError(
      'The donor car has no unpacked data folder. data.acd is tied to its '
      'folder name and cannot be reused; unpack it first (Content Manager: '
      'car > Unpack data).')
  dst_data = os.path.join(folder, 'data')
  os.makedirs(dst_data, exist_ok=True)
  for name in os.listdir(src_data):
    s = os.path.join(src_data, name)
    d = os.path.join(dst_data, name)
    if os.path.isfile(s) and (overwrite or not os.path.exists(d)):
      shutil.copy2(s, d)
      done.append(f'data/{name}')
  for name in DONOR_FILES:
    s = os.path.join(donor, name)
    d = os.path.join(folder, name)
    if os.path.isfile(s) and (overwrite or not os.path.exists(d)):
      shutil.copy2(s, d)
      done.append(name)
  return done


@contextmanager
def protect_lods(folder):
  """Repairs may create lods.ini before the final KN5 rename succeeds."""
  lod = Path(folder) / 'data/lods.ini'
  if lod.is_symlink() or lod.parent.is_symlink() or getattr(lod.parent,'is_junction',lambda:False)():
    raise ValueError('Cannot safely update a linked LOD file or data directory.')
  original = lod.read_bytes() if lod.exists() else None
  try:
    yield
  except Exception:
    if original is None:
      lod.unlink(missing_ok=True)
    elif not lod.exists() or lod.read_bytes() != original:
      with atomic_file(lod) as fp:
        fp.write(original)
    raise


class CarProject:
  """The car folder an imported model is being built into."""

  def __init__(self, cid, work_dir, saved=False):
    self.car_id = cid
    self.work_dir = work_dir      # temp folder until saved, then the car
    self.saved = saved
    self.model_file = f'{cid}.kn5'

  @classmethod
  def create_temp(cls, name):
    cid = car_id(name)
    base = os.path.join(tempfile.gettempdir(), 'ac-sdk')
    os.makedirs(base, exist_ok=True)
    work = tempfile.mkdtemp(prefix=f'{cid}_', dir=base)
    # The folder is named after the model, inside a unique parent
    work_car = os.path.join(work, cid)
    proj = cls(cid, work_car)
    proj._temporary_parent = work
    proj.make_structure(name)
    return proj

  @classmethod
  def open_folder(cls, folder):
    folder = os.path.normpath(folder)
    proj = cls(os.path.basename(folder), folder, saved=True)
    model = find_model(folder)
    if model:
      proj.model_file = os.path.basename(model)
    return proj

  def make_structure(self, display_name=None, *, create_lods=True):
    os.makedirs(self.work_dir, exist_ok=True)
    for d in SUBDIRS:
      if d == 'data' and os.path.isfile(os.path.join(self.work_dir, 'data.acd')):
        continue
      os.makedirs(os.path.join(self.work_dir, d), exist_ok=True)
    ui = os.path.join(self.work_dir, 'ui', 'ui_car.json')
    if not os.path.isfile(ui):
      with open(ui, 'w', encoding='utf-8') as fp:
        json.dump(default_ui_car(display_name or self.car_id), fp, indent=2,
                  ensure_ascii=False)
    skins = os.path.join(self.work_dir, 'skins')
    if not any(os.path.isdir(os.path.join(skins, s)) for s in os.listdir(skins)):
      d = os.path.join(skins, 'default')
      os.makedirs(d, exist_ok=True)
      with open(os.path.join(d, 'ui_skin.json'), 'w', encoding='utf-8') as fp:
        json.dump({'skinname': 'Default', 'drivername': '', 'country': '',
                   'team': '', 'number': '0', 'priority': 1}, fp, indent=2)
    ext = os.path.join(self.work_dir, 'extension', 'ext_config.ini')
    if not os.path.isfile(ext):
      with open(ext, 'w', encoding='utf-8') as fp:
        fp.write('; Custom Shaders Patch settings for this car\n')
    if create_lods:
      write_lods(self.work_dir, self.model_file)

  @property
  def model_path(self):
    return os.path.join(self.work_dir, self.model_file)

  @property
  def data_dir(self):
    return os.path.join(self.work_dir, 'data')

  def write_model(self, model: kn5.KN5, backup=True):
    path = self.model_path
    if backup and self.saved and os.path.isfile(path):
      backup_original(path)
    kn5.write(model, path)
    write_lods(self.work_dir, self.model_file)
    return path

  def save_to(self, dest, model: kn5.KN5, model_file=None, *, before_write=None):
    """Copies the working folder to `dest` (merging into an existing car
    folder without deleting anything), writes the model there, and makes
    `dest` the working folder."""
    dest = os.path.abspath(dest)
    from . import acdfile
    from .cardata import CarData
    from .acdata import decode_text
    if Path(self.work_dir).resolve() in Path(dest).resolve().parents:
      raise ValueError('Choose a destination outside the source car folder.')
    target_acd = Path(dest) / 'data.acd'
    source = CarData(self.work_dir)
    output = model_file or self.model_file
    packed_copy = None
    if not re.fullmatch(r'[^\\/:*?"<>|\x00-\x1f]+\.kn5', output, re.I) or output.lower()=='collider.kn5':
      raise ValueError('Choose a KN5 file name without a path. collider.kn5 is reserved.')
    if target_acd.is_file():
      expected = lods_model(dest)
      if expected and output.lower() != expected.lower():
        raise ValueError(f'Packed LOD_0 uses {expected}. Keep this file name or unpack first.')
    elif source.packed and not (Path(dest) / 'data' / 'car.ini').exists():
      if source.error:
        raise ValueError(source.error)
      files = dict(source.files)
      if 'lods.ini' in files:
        text, enc = decode_text(files['lods.ini'])
        doc = IniDoc(text)
        doc.set('LOD_0', 'FILE', output)
        files['lods.ini'] = doc.text().encode(enc)
      packed_copy = acdfile.write_bytes(files, acdfile.new_crypt_key(target_acd))
    old = self.work_dir
    separate = Path(dest).resolve() != Path(old).resolve()
    target = CarProject(Path(dest).name, dest, saved=True)
    target.model_file = output
    os.makedirs(dest, exist_ok=True)
    if os.path.islink(target.model_path):
      raise ValueError('Choose a regular file for the car model.')
    # Finish the large write first. Neither changing the LOD nor switching
    # the editor to the destination is safe before the new KN5 is complete.
    path = target.model_path
    with tempfile.TemporaryDirectory(dir=dest, prefix='.sdk-save-') as stage:
      ready = Path(stage) / output
      kn5.write(model, ready)
      if os.path.isfile(path):
        backup_original(path)
      with protect_lods(dest):
        if separate:
          self._merge_missing(dest, output, source.packed or target_acd.exists(),
                              packed_copy is not None)
        if packed_copy is None:
          if before_write is not None:
            before_write(path)
          target.make_structure(create_lods=False)
        os.replace(ready, path)
        if packed_copy is not None:
          with atomic_file(target_acd, exclusive=True) as fp:
            fp.write(packed_copy)
          target.make_structure(create_lods=False)
        else:
          write_lods(dest, output)
    self.work_dir, self.car_id, self.model_file = dest, target.car_id, output
    self.saved = True
    # Only a directory created by this object can be retired.
    parent = getattr(self, '_temporary_parent', None)
    if (separate and parent and Path(old).parent == Path(parent)
        and not Path(dest).resolve().is_relative_to(Path(parent).resolve())):
      shutil.rmtree(parent, ignore_errors=True)
      self._temporary_parent = None
    return path

  def _merge_missing(self, dest, output, skip_data, include_lods):
    """Fill gaps without replacing destination assets or importing backups."""
    root = Path(self.work_dir)
    main = {output.lower(), self.model_file.lower()}
    if include_lods:
      main.add((lods_model(root) or '').lower())
    def backup(name):
      name = name.lower()
      return (name.endswith(('.bak', '.backup', '.tmp', '.partial'))
              or name.startswith(('backup_', 'data_backup_', 'sfx_backup_')))
    for folder, dirs, files in os.walk(root):
      rel = Path(folder).relative_to(root)
      dirs[:] = [d for d in dirs if not backup(d) and not (
          skip_data and not rel.parts and d.lower() == 'data')]
      out = Path(dest) / rel
      if not out.resolve().is_relative_to(Path(dest).resolve()):
        raise ValueError('Destination contains a linked directory outside the car.')
      out.mkdir(parents=True, exist_ok=True)
      for name in files:
        key = name.lower()
        if backup(name) or (not rel.parts and key == 'data.acd'):
          continue
        if key.endswith('.kn5') and (not include_lods or key in main):
          continue
        dst = out / name
        if dst.exists() or dst.is_symlink():
          continue
        with (Path(folder)/name).open('rb') as src, atomic_file(dst, exclusive=True) as fp:
          shutil.copyfileobj(src, fp)
