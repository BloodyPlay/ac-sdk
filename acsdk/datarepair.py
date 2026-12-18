"""Repair unpacked car physics at the KN5 destination, using fitted defaults."""
import math
import os
from pathlib import Path, PureWindowsPath
import re
import shutil
import tempfile
import struct

import numpy as np

from . import carbase, carcheck, cleanbase, kn5
from .acdata import IniDoc, LutDoc


def _valid(key, value):
  if not value:
    return False
  if key in ('FILE', 'POWER_CURVE', 'TYPE', 'WEAR_CURVE', 'PERFORMANCE_CURVE'):
    return True
  if key in ('CENTRE', 'GRAPHICS_OFFSET', 'INERTIA'):
    parts = value.split(',')
    return len(parts) == 3 and all(_valid('DIM' if key == 'INERTIA' else 'OFFSET', x)
                                   for x in parts)
  try:
    x = float(value)
  except ValueError:
    return False
  if not math.isfinite(x):
    return False
  if key == 'CG_LOCATION':
    return 0 < x < 1
  if key == 'COUNT':
    return x.is_integer() and x > 0
  if key == 'SUPPORTS_SHIFTER':
    return x in (0, 1)
  if key in ('BASEY', 'OFFSET', 'YAW_CL_GAIN'):
    return True
  return x >= 0 if key == 'LIMITER' else x > 0


def _base_section(section):
  if re.fullmatch(r'(THERMAL_)?(FRONT|REAR)_\d+', section):
    return section.rsplit('_', 1)[0]
  if re.fullmatch(r'WING_\d+', section) and section not in ('WING_0', 'WING_1'):
    return 'WING_2'
  return section


def _repair_keys(name, doc, base, log):
  required = list(carbase.REQUIRED.get(name, ()))
  if name == 'drivetrain.ini':
    required.append(('GEARBOX', 'SUPPORTS_SHIFTER'))
  for section in doc.sections:
    if name == 'aero.ini' and re.fullmatch(r'WING_\d+', section):
      required.append((section, 'YAW_CL_GAIN'))
    if name == 'tyres.ini' and re.fullmatch(r'(FRONT|REAR)(_\d+)?', section):
      required.extend((section, k) for k in ('RADIUS', 'WIDTH', 'WEAR_CURVE'))
    if name == 'tyres.ini' and re.fullmatch(r'THERMAL_(FRONT|REAR)(_\d+)?', section):
      required.append((section, 'PERFORMANCE_CURVE'))
    if name == 'colliders.ini' and section.startswith('COLLIDER_'):
      if not doc.get(section, 'CENTRE') and doc.get(section, 'CENTER'):
        doc.set(section, 'CENTRE', doc.get(section, 'CENTER'))
        log.append(('info', f'{name} [{section}] restored CENTRE from CENTER'))
      required.append((section, 'CENTRE'))
  for section, key in required:
    if _valid(key, doc.get(section, key)):
      continue
    default = base.get(_base_section(section), key)
    if default is None:
      log.append(('warning', f'{name} [{section}] check {key} manually'))
      continue
    doc.set(section, key, default)
    log.append(('info', f'{name} [{section}] restored {key}={default}'))


def _references(name, doc, base, clean, files, changes, log):
  for entry in list(doc.entries):
    ref = entry.value
    key, section = entry.key, entry.section
    if section.startswith('__CM_'):
      continue
    if not ref.lower().endswith(('.lut', '.rto')):
      continue
    if name == 'engine.ini' and section == 'COAST_CURVE' and doc.get(
        'HEADER', 'COAST_CURVE') in ('FROM_COAST_REF', 'FROM_COAST_DATA'):
      continue
    # INI references must never be able to write outside this data folder.
    if (PureWindowsPath(ref).name != ref or ':' in ref or
        re.match(r'(?i)^(con|prn|aux|nul|com[0-9]|lpt[0-9])\.', ref)):
      log.append(('warning', f'{name}: check external reference {ref} manually'))
      continue
    path = files.get(ref.lower())
    if path and path.stat().st_size:
      if path.suffix.lower() == '.rto' or any(
          math.isfinite(x) and math.isfinite(y) for x, y in LutDoc.load(path).points()):
        continue
    fallback = base.get(_base_section(section), key)
    source = clean.get(fallback or '') or clean.get(ref.lower())
    if source and ref.lower().endswith('.lut'):
      target = path.name if path else ref
      if target not in changes:
        changes[target] = source
        log.append(('info', f'Restored {target} from {fallback or ref}'))
    elif fallback == '' and (name, key) in (
        ('electronics.ini', 'CURVE'), ('aero.ini', 'LUT_GH_CL'), ('aero.ini', 'LUT_GH_CD')):
      doc.set(section, key, '')
      log.append(('info', f'{name} [{section}] cleared missing {ref} (clean default)'))
    else:
      log.append(('warning', f'{name} [{section}] missing {ref}, no clean equivalent'))


def _collider_kind(path, expected):
  """Recognize the two SDK box layouts without replacing custom collision hulls."""
  if not path.exists():
    return 'missing'
  raw = path.read_bytes()
  if raw == expected:
    return 'current'
  if raw.startswith(kn5.MAGIC) and len(raw) >= 10 and int.from_bytes(raw[6:10], 'little') > 6:
    return 'unsupported'
  try:
    collider = kn5.read(raw)
    meshes = collider.meshes()
    if not meshes:
      return 'invalid'
    for mesh, _, _ in meshes:
      vertices = mesh.vertices['pos']
      if (len(vertices) < 3 or not np.isfinite(vertices).all() or
          len(mesh.indices) < 3 or len(mesh.indices) % 3 or mesh.indices.max() >= len(vertices)):
        return 'invalid'
  except (kn5.KN5Error, ValueError, IndexError, struct.error, OverflowError):
    return 'invalid'
  if len(meshes) != 1 or len(collider.materials) != 1:
    return 'custom'
  lo, hi = vertices.min(0), vertices.max(0)
  if (collider.root.name == mesh.name == 'collider' and
      collider.materials[0].shader == 'ksPerPixel' and
      len(vertices) == 8 and len(mesh.indices) == 36 and
      len(np.unique(vertices, axis=0)) == 8 and np.all((vertices == lo) | (vertices == hi))):
    return 'legacy'
  if len(vertices) == 24 and raw == carbase.collider_kn5(lo, hi):
    target = kn5.read(expected).meshes()[0][0].vertices['pos']
    if np.allclose(vertices, target, atol=0.0002, rtol=0):
      return 'current'
    return 'outdated'
  return 'custom'


def _fit_colliders(folder, files, changes, log, lo, hi, offset):
  path = folder / 'collider.kn5'
  expected = carbase.collider_kn5(lo, hi)
  kind = _collider_kind(path, expected)
  if kind in ('custom', 'unsupported'):
    log.append(('warning', f'Kept {kind} collider.kn5. Check its fit manually.'))
    return None

  # Use the actual car offset, which can differ from the clean suspension.
  car = files.get('car.ini')
  if 'car.ini' in changes:
    doc = carbase._doc(changes, 'car.ini')
  elif car:
    doc = IniDoc.load(car)
  else:
    doc = IniDoc()
  value = doc.get('BASIC', 'GRAPHICS_OFFSET')
  if _valid('GRAPHICS_OFFSET', value):
    offset = [float(x) for x in value.split(',')]
  plate = carbase.colliders_ini(lo, hi, offset)
  ini = files.get('colliders.ini')
  name = ini.name if ini else 'colliders.ini'
  current = changes.get(name)
  if current is None and ini:
    current = ini.read_bytes()
  existing = carbase._doc({name: current or b''}, name)
  if set(existing.sections) - {'COLLIDER_0'}:
    log.append(('warning', 'Kept custom colliders.ini sections. Check their positions manually.'))
  elif current != plate:
    # Preserve comments and additional keys in the existing plate.
    target = IniDoc(plate.decode())
    before = existing.text()
    for entry in target.entries:
      old = existing.get(entry.section, entry.key, '')
      if entry.key in ('CENTRE', 'SIZE') and _valid('CENTRE', old):
        if np.allclose(list(map(float, old.split(','))),
                       list(map(float, entry.value.split(','))), atol=0.0002, rtol=0):
          continue
      if old != entry.value:
        existing.set(entry.section, entry.key, entry.value)
    if existing.text() != before:
      updated = existing.text().encode('utf-8')
      changes[name] = updated
      log.append(('info', 'Fitted colliders.ini to the body and GRAPHICS_OFFSET (10 cm plate).'))
  if kind != 'current':
    size = ' x '.join(f'{v:.3f}' for v in hi - lo)
    log.append(('info', f'Rebuilt {kind} collider.kn5 ({size} m, 24 vertices, GL).'))
    return expected
  return None


def _apply(data, changes, collider=None, *, retire=()):
  """Back up the complete data directory once, then replace changed files only."""
  data.mkdir(exist_ok=True)
  backup = Path(tempfile.mkdtemp(prefix='data_backup_sdk_', dir=data.parent))
  shutil.copytree(data, backup, dirs_exist_ok=True, symlinks=True)
  target = data.parent / 'collider.kn5'
  if collider and target.exists():
    shutil.copy2(target, backup.with_suffix('.collider.kn5.bak'))
  with tempfile.TemporaryDirectory(dir=data.parent) as tmp:
    stage = Path(tmp)
    for name, payload in changes.items():
      (stage / name).write_bytes(payload)
    if collider:
      (stage / 'collider.kn5').write_bytes(collider)
    written = []
    try:
      for name in changes:
        os.replace(stage / name, data / name)
        written.append(name)
      # Obsolete controllers stay in the backup, outside the active data set.
      for name in retire:
        os.replace(data / name, stage / name)
        written.append(name)
      if collider:
        os.replace(stage / 'collider.kn5', target)
    except OSError:
      for name in reversed(written):
        if (backup / name).exists():
          shutil.copy2(backup / name, data / name)
        else:
          (data / name).unlink()
      raise
  return backup


def repair(model, output, *, car=False):
  """Return (level, message) pairs. Never change the source of a Save As."""
  output = Path(output).absolute()
  folder = output.parent
  data = folder / 'data'
  if not car and not (data.is_dir() or (folder / 'data.acd').is_file()
                      or (folder / 'ui/ui_car.json').is_file()):
    return []
  names = {node.name for node, _, _ in model.root.walk()}
  if not all('WHEEL_' + c in names for c in carcheck.CORNERS):
    return []
  if output.name.lower() == 'collider.kn5':
    raise carbase.BaseError('Choose a different file name. collider.kn5 is reserved for collision geometry.')
  if (folder / 'data.acd').is_file():
    return [('warning', 'Packed data.acd takes priority. Unpack it before repairing data.')]
  if data.is_symlink() or (hasattr(data, 'is_junction') and data.is_junction()):
    raise carbase.BaseError('Cannot safely repair a linked data directory.')
  clean = cleanbase.files()
  _, _, (lo, hi), offset = carbase.fit(clean, model, output.name, folder.name, clean=True)
  clean['colliders.ini'] = carbase.colliders_ini(lo, hi, offset)
  files = {p.name.lower(): p for p in data.iterdir() if p.is_file()} if data.exists() else {}
  changes, log = {}, []
  main = IniDoc.load(files['lods.ini']).get('LOD_0', 'FILE') if 'lods.ini' in files else None
  other_lod = bool(main and main.lower() != output.name.lower()
                   and PureWindowsPath(main).name == main and (folder / main).is_file())
  for name, payload in clean.items():
    if not name.endswith('.ini'):
      continue
    path = files.get(name)
    base = carbase._doc(clean, name)
    doc = IniDoc.load(path) if path else IniDoc()
    before = doc.text()
    if not doc.entries and payload.strip() and (
        not path or not before.strip() or name in carbase.REQUIRED):
      doc = IniDoc(base.text())
      log.append(('info', f'Restored {name} from clean base'))
    if name == 'damage.ini' and not other_lod:
      pattern, keys = carbase._MESH_SECTIONS[name]
      fixed, count = carbase._drop_missing(doc, pattern, keys, names)
      if count:
        doc = IniDoc(fixed.decode('utf-8'))
        log.append(('info', f'Removed {count} missing visual objects from damage.ini'))
    if name == 'lods.ini':
      lod = doc.get('LOD_0', 'FILE')
      if lod and lod.lower() != output.name.lower() and not other_lod:
        doc.set('LOD_0', 'FILE', output.name)
        log.append(('info', f'Replaced missing LOD_0 {lod} with {output.name}'))
    _repair_keys(name, doc, base, log)
    _references(name, doc, base, clean, files, changes, log)
    if path is None and not payload.strip():
      log.append(('info', f'Restored empty {name} from clean base'))
    if doc.text() != before or path is None:
      encoding = getattr(doc, 'encoding', 'utf-8')
      changes[path.name if path else name] = doc.text().encode(encoding)
  for name, path in files.items():
    if name not in clean and name.startswith(('ctrl_', 'controller_')) and name.endswith('.ini'):
      _references(name, IniDoc.load(path), IniDoc(), clean, files, changes, log)
  if other_lod:
    log.append(('warning', f'LOD_0 still loads {main}, not {output.name}'))
  collider = None
  if not other_lod:
    collider = _fit_colliders(folder, files, changes, log, lo, hi, offset)
  else:
    log.append(('warning', 'Shared collider skipped. Export to the active LOD_0 file to refit it.'))
  if changes or collider:
    backup = _apply(data, changes, collider)
    log.insert(0, ('info', f'Data backup: {backup}'))
    old = backup.with_suffix('.collider.kn5.bak')
    if old.exists():
      log.append(('info', f'Collider backup: {old}'))
  return log
