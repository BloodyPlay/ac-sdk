"""Checked car-folder writes, version contents and distributable archives."""
from datetime import datetime
import json
import os
from pathlib import Path, PureWindowsPath
import re
import shutil
import tempfile
from zipfile import ZipFile, ZIP_DEFLATED

from . import carbase, cardata, effects

def linked(path):
  return path.is_symlink() or getattr(path,'is_junction',lambda:False)()


def local(root,name):
  root = Path(root)
  p = PureWindowsPath(name)
  if p.anchor or not p.parts or any(x=='..' or ':' in x or x.endswith((' ','.')) for x in p.parts):
    raise ValueError(f'Invalid relative path {name!r}')
  out = root
  for s in p.parts:
    out = out/s
    if linked(out):
      raise ValueError(f'Linked path skipped: {name}')
  if not out.resolve().is_relative_to(root.resolve()):
    raise ValueError(f'Outside car folder: {name}')
  return out


def stamp(path):
  try:
    info = path.stat()
    return info.st_size,info.st_mtime_ns
  except FileNotFoundError:
    return None


def snapshot(folder,paths):
  return {name:stamp(local(folder,name)) for name in paths}


def commit(folder,changes,expected):
  """Stage all outputs first. Keep replaced files together outside the export set."""
  folder = Path(folder)
  if not changes:
    return
  paths = {name:local(folder,name) for name in changes}
  if len({str(p).casefold() for p in paths.values()})!=len(paths):
    raise ValueError('Two changes target the same file.')
  def check():
    for name,p in paths.items():
      if local(folder,name)!=p or stamp(p)!=expected[name]:
        raise ValueError(f'{name} changed outside the editor. Reopen this tool.')
  check()
  with tempfile.TemporaryDirectory(prefix='.sdk-',dir=folder) as temp:
    for name,data in changes.items():
      tmp = Path(temp)/name
      tmp.parent.mkdir(parents=True,exist_ok=True)
      if callable(data):
        with tmp.open('wb') as f:
          data(f)
      else:
        tmp.write_bytes(data)
    replaced = [k for k in paths if expected[k] is not None]
    backup = None
    if replaced:
      backup = folder/'backup_sdk_{}'.format(datetime.now().strftime('%Y%m%d_%H%M%S_%f'))
      backup.mkdir()
      for name in replaced:
        (backup/name).parent.mkdir(parents=True,exist_ok=True)
        shutil.copy2(paths[name],backup/name)
    check()
    done = []
    try:
      for name,p in paths.items():
        p.parent.mkdir(parents=True,exist_ok=True)
        os.replace(Path(temp)/name,p)
        done.append(name)
    except OSError:
      for name in reversed(done):
        if name in replaced:
          shutil.copy2(backup/name,paths[name])
        else:
          paths[name].unlink(missing_ok=True)
      raise
    return backup


def car_files(folder):
  folder = Path(folder)
  for root,dirs,files in os.walk(folder):
    base = Path(root)
    dirs[:] = [d for d in dirs if not d.startswith('.') and not linked(base/d)
               and 'backup' not in d.lower() and d.lower() not in ('__pycache__','cache','old')
               and (base!=folder or d.lower() in ('animations','data','extension','sfx','skins','texture','ui','fonts'))]
    for name in sorted(files):
      p = base/name
      low = name.lower()
      if (linked(p) or not p.is_file() or low.startswith(('.','~')) or 'backup' in low or
          low.endswith(('.bak','.old','.tmp','.orig','.log','.psd','.xcf','.blend','.blend1',
                        '.fbx','.zip','.rar','.7z','.exe','.bat','.cmd','.lnk','.ps1','.acsnapshot'))):
        continue
      if base==folder and p.suffix.lower() not in ('.kn5','.acd','.knh','.png','.dds','.ini','.txt'):
        continue
      yield p.relative_to(folder).as_posix(),p


def version_document(rel):
  low = rel.lower()
  return (low in ('driver_base_pos.knh','collider.kn5','ui/ui_car.json') or
          low in ('animations/sdk_pedal_gas.acsdk.json','animations/sdk_pedal_brake.acsdk.json',
                  'animations/sdk_pedal_clutch.acsdk.json') or
          low.startswith('data/') and low.endswith(('.lut','.ini','.rto','.txt','.ksanim','.csv')) or
          low.startswith(('animations/','extension/')) and low.endswith(('.ksanim','.ini','.ksanim.acsdk.json')) or
          low.startswith('skins/') and low.endswith(('/preview.jpg','/preview.png','/ui_skin.json')))


def version_files(folder):
  """Capture editable configuration, animation and collider files, not sound banks or LOD meshes."""
  for name,path in car_files(folder):
    if version_document(name):
      yield name,path


def card(folder,metadata):
  doc = {}
  p = local(folder,'ui/ui_car.json')
  if p.exists():
    doc = json.loads(p.read_bytes().decode('utf-8-sig'))
    if not isinstance(doc,dict):
      raise ValueError('Invalid ui_car.json')
  from .carfolder import default_ui_car
  result = {**default_ui_car(Path(folder).name),**doc}
  result['specs'] = dict(result.get('specs') or {})
  for key,val in metadata.items():
    if key.startswith('specs.'):
      result['specs'][key[6:]] = val
    elif key=='year':
      if val:
        result[key] = int(val)
    elif key=='tags':
      result[key] = [s.strip() for s in val.split(',') if s.strip()]
    else:
      result[key] = val
  if not str(result['name']).strip():
    raise ValueError('Enter a car name.')
  return result


def active_models(folder):
  data = cardata.CarData(folder)
  doc = data.ini('lods.ini')
  if not doc:
    return []
  keys = [s for s in doc.sections if re.fullmatch(r'LOD_(?:\d+|HR)',s,re.I)]
  keys.sort(key=lambda s:float('inf') if s.upper()=='LOD_HR' else int(s[4:]))
  return [doc.get(s,'FILE','').strip() for s in keys]


def extension_models(entries):
  from .csp_rules import _sections
  for rel,path in entries:
    if not rel.lower().startswith('extension/') or not rel.lower().endswith('.ini'):
      continue
    for section,values in _sections(effects.decode(path.read_bytes())[0]):
      for key in ('FILE','INSERT','MODEL','KN5'):
        name = values.get(key,'').strip().strip('"').replace('\\','/')
        if name.lower().endswith('.kn5') and not any(c in name for c in '?*$@'):
          yield name.removeprefix('../').removeprefix('./').lower()


def audit(folder,model):
  from . import validate
  folder = Path(folder)
  entries = list(car_files(folder))
  files = {name.lower() for name,_ in entries}
  issues = carbase.check_folder(folder)+carbase.missing_references(model,folder)
  for item in validate.validate(model):
    if item.level=='error':
      issues.append(('warning',f'{item.target} · {item.message}'))
  def need(name,level='error'):
    if name.replace('\\','/').lower() not in files:
      issues.append((level,f'Missing from package · {name}'))
  for name in active_models(folder):
    need(name)
  for name in extension_models(entries):
    if 'extension/'+name not in files:
      need(name,'warning')
  for name in ('ui/ui_car.json','collider.kn5',f'sfx/{folder.name}.bank'):
    need(name)
  if not any(k.startswith('skins/') and k.endswith(('/preview.jpg','/preview.png')) for k in files):
    issues.append(('warning','No skin preview. Generate a CM card first.'))
  cfg = local(folder,'extension/ext_config.ini')
  if cfg.is_file():
    from .csp_rules import _sections
    for s,values in _sections(effects.decode(cfg.read_bytes())[0]):
      for key,value in values.items():
        value = value.strip().strip('"')
        if not value or any(c in value for c in '?*$@'):
          continue
        if key=='FILE' and s.upper().startswith('ANIMATION') and value.lower().endswith('.ksanim'):
          if ('extension/'+value).lower() not in files:
            need('animations/'+value)
        elif key.startswith('RESOURCE_FILE_') or key.startswith('INCLUDE#') or (key=='FILE' and s.upper().startswith('INCLUDE')):
          for part in value.split(','):
            need('extension/'+part.strip(),'warning')
  return list(dict.fromkeys(issues))


def package(folder,destination):
  folder,destination = Path(folder),Path(destination)
  if destination.resolve().is_relative_to(folder.resolve()):
    raise ValueError('Save the archive outside the car folder.')
  entries = list(car_files(folder))
  if not entries:
    raise ValueError('No files to package.')
  before = {path:stamp(path) for _,path in entries}
  models = {n.lower() for n in active_models(folder) if n}
  filter_models = bool(models)
  models.update(extension_models(entries))
  # Do not ship unrelated working KN5s when lods.ini identifies the active car.
  models.add('collider.kn5')
  fd,tmp = tempfile.mkstemp(suffix='.zip',dir=destination.parent)
  os.close(fd)
  try:
    with ZipFile(tmp,'w',compression=ZIP_DEFLATED,compresslevel=2) as archive:
      for rel,path in entries:
        if rel.lower().endswith('.acsdk.json'):
          continue
        if filter_models and '/' not in rel and rel.lower().endswith('.kn5') and rel.lower() not in models:
          continue
        if local(folder,rel)!=path:
          raise ValueError('Car folder changed while packaging.')
        archive.write(path,f'content/cars/{folder.name}/{rel}')
      count = len(archive.filelist)
    if any(stamp(p)!=v for p,v in before.items()):
      raise ValueError('Files changed during packaging. Retry with a saved car.')
    os.replace(tmp,destination)
    return count
  finally:
    Path(tmp).unlink(missing_ok=True)
