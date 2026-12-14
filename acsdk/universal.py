"""Create independent cars from a local clean reference, without its KN5."""
from copy import deepcopy
import json
import math
from pathlib import Path
import shutil
import tempfile

from . import carbase, carcheck, carfolder, kn5

REFERENCE = Path(__file__).parent / 'universal_base'


def is_new(dest):
  folder = Path(dest)
  try:
    return not folder.exists() or (folder.is_dir() and not any(folder.iterdir()))
  except OSError:
    return False


def _assets(folder, cid):
  for name in ('driver_base_pos.knh', 'animations/steer.ksanim',
               'body_shadow.png', *(f'tyre_{i}_shadow.png' for i in range(4))):
    shutil.copyfile(REFERENCE / name, folder / name)
  src = REFERENCE / 'sfx'
  dst = folder / 'sfx'
  shutil.copyfile(src / 'ac_base.bank', dst / (cid + '.bank'))
  ids = (src / 'GUIDs.txt').read_text(encoding='utf-8-sig')
  (dst / 'GUIDs.txt').write_text(ids.replace('/ac_base', '/' + cid), encoding='utf-8')


def create(model, dest, model_file, name='', brand='', project=None):
  """Stage and validate the car before publishing. Leave the input model intact."""
  dest = Path(dest).absolute()
  cid = dest.name
  if not is_new(dest):
    raise carbase.BaseError('Choose a new or empty car folder.')
  if (Path(model_file).name != model_file or not model_file.lower().endswith('.kn5')
      or model_file.lower() in ('collider.kn5', '.kn5') or ':' in model_file):
    raise carbase.BaseError('Choose a KN5 file name without a path.')
  fitted = deepcopy(model)
  notes = carcheck.prepare_wheels(fitted)
  errors = [msg for level, msg in carbase.model_problems(fitted) if level == 'error']
  if errors:
    raise carbase.BaseError('\n'.join(errors))
  report = carcheck.analyze(fitted)
  for corner in carcheck.CORNERS:
    dims = carcheck.wheel_dimensions(report.slot('WHEEL_' + corner))
    if not dims or not all(math.isfinite(x) and x > 0 for x in dims):
      raise carbase.BaseError(f'WHEEL_{corner}: invalid tyre diameter or width.')
  if not all(x and math.isfinite(x) and x > 0 for x in
             (report.wheelbase, report.front_track, report.rear_track)):
    raise carbase.BaseError('Check wheelbase and track in Car structure.')

  dest.parent.mkdir(parents=True, exist_ok=True)
  with tempfile.TemporaryDirectory(dir=dest.parent) as tmp:
    folder = Path(tmp) / cid
    car = carfolder.CarProject(cid, str(folder))
    car.model_file = model_file
    car.make_structure(name or cid)
    if project and not project.saved:
      for sub in ('skins', 'texture', 'extension'):
        src = Path(project.work_dir) / sub
        if src.is_dir():
          shutil.copytree(src, folder / sub, dirs_exist_ok=True)
    ui = folder / 'ui/ui_car.json'
    meta = json.loads(ui.read_text(encoding='utf-8'))
    meta['brand'] = brand
    ui.write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding='utf-8')
    # make_structure creates only a placeholder LOD in this fresh folder.
    (folder / 'data/lods.ini').unlink()
    reference = REFERENCE if REFERENCE.is_dir() else None
    if reference:
      _assets(folder, cid)
    result = carbase.build_base(fitted, folder, model_file=model_file,
                                car_name=name or cid, reference=reference)
    if reference:
      result['copied'].extend(['steer.ksanim', 'driver_base_pos.knh', cid + '.bank', 'GUIDs.txt'])
    else:
      notes.append('Local reference missing. Add steering animation and sound before driving.')
    kn5.write(fitted, car.model_path)
    saved = kn5.read(car.model_path)
    issues = carbase.check_folder(folder) + carbase.missing_references(saved, folder)
    for level, msg in issues:
      if level == 'error' and (reference or 'steer.ksanim' not in msg):
        raise carbase.BaseError(msg)
      notes.append(msg)
    result['notes'][:0] = notes
    if dest.exists():
      dest.rmdir()  # succeeds only for an empty destination
    folder.rename(dest)
  car.work_dir = str(dest)
  car.saved = True
  return car, fitted, result
