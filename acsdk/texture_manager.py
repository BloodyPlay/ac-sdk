"""Batch texture changes. Planning uses immutable bytes and never writes to the model or disk."""
from collections import Counter, defaultdict
from dataclasses import dataclass
import io
import os
from pathlib import Path
import struct

from PIL import Image

from . import convert, dds, kn5


EXTENSIONS = ('.dds','.png','.jpg','.jpeg','.bmp','.tga','.psd','.tif','.tiff','.webp')


@dataclass(frozen=True)
class Entry:
  name: str
  data: bytes | None
  users: tuple
  missing: bool
  duplicate: bool


@dataclass(frozen=True)
class Change:
  name: str
  data: bytes
  source: str
  link: str = ''


def inventory(model):
  textures = {t.name.lower():t for t in model.textures}
  names = {key:t.name for key,t in textures.items()}
  counts = Counter(t.name.lower() for t in model.textures)
  users = defaultdict(list)
  for m in model.materials:
    for s in m.samplers:
      if s.texture:
        key = s.texture.lower()
        names.setdefault(key,s.texture)
        users[key].append((m.name,s.name))
  checker = convert.checker_dds()
  result = {}
  for key,name in names.items():
    data = textures[key].data if key in textures else None
    missing = not data or data==checker
    result[key] = Entry(name,data,tuple(users[key]),missing,counts[key]>1)
  return result


def _stem(name):
  return Path(name.replace('\\','/')).stem.lower()


def _scan(folder,stems,cancelled):
  index = defaultdict(list)
  if not folder or not Path(folder).is_dir():
    raise ValueError('Choose an existing texture folder.')
  def error(exc):
    raise exc
  for root,dirs,files in os.walk(folder,onerror=error):
    if cancelled():
      break
    # Never silently take livery overrides or saved backups as a base texture.
    dirs[:] = [d for d in dirs if not d.lower().startswith(('.', 'sound_backup_sdk_', 'data_backup_sdk_'))
               and d.lower()!='skins' and not getattr(Path(root)/d,'is_junction',lambda:False)()]
    for name in files:
      if name.lower().endswith(EXTENSIONS) and _stem(name) in stems:
        file = Path(root)/name
        if not file.is_symlink():
          index[_stem(name)].append(file)
  return index


def _load(data,as_dds):
  """Validate the composite before staging. Keep compressed DDS input intact."""
  if data.startswith(b'8BPS'):
    data = convert.psd_image(data)
  with dds.open_texture(data) as image:
    image.load()
    fmt = image.format
    if fmt=='DDS':
      return data,'.dds'
    if fmt not in ('JPEG','PNG','BMP','TGA'):
      buf = io.BytesIO()
      image.convert('RGBA').save(buf,'PNG',compress_level=2)
      data,fmt = buf.getvalue(),'PNG'
  if as_dds:
    return dds.encode(data),'.dds'
  return data,'.jpg' if fmt=='JPEG' else '.'+fmt.lower()


def _protect(car):
  if not car:
    return set(),[]
  folder = Path(car)
  skins = {p.name.lower() for p in (folder/'skins').glob('*/*') if p.is_file()}
  configs = [p.read_bytes().decode('utf8','replace').lower()
             for p in (folder/'extension').rglob('*.ini') if p.is_file()]
  return skins,configs


def resolve(entries,changes,key):
  """A link follows its embedded target even when it is converted later."""
  change = changes.get(key)
  return changes.get(change.link,change) if change and change.link else change or entries[key]


def plan(entries,changes,keys,mode,path=None,car=None,imported=(),cancelled=lambda:False,
         progress=lambda i,n,name:None):
  """Return a new staged set and per-row errors. Failed rows retain previous edits."""
  if mode not in ('missing','folder','replace','dds'):
    raise ValueError('Unknown texture operation.')
  staged = changes.copy()
  issues = {}
  keys = list(dict.fromkeys(keys))
  if mode=='missing':
    keys = [k for k in keys if entries[k].missing and k not in changes]
  external = {}
  if mode=='folder' or mode=='missing' and path:
    external = _scan(path,{_stem(k) for k in keys},cancelled)
  embedded = defaultdict(list)
  for k,entry in entries.items():
    if not entry.missing and not entry.duplicate:
      embedded[_stem(k)].append(k)
  skins,configs = _protect(car)
  imported = {n.lower() for n in imported}
  reserved = set(entries) | imported | skins
  taken = {v.name.lower():k for k,v in changes.items() if not v.link}
  replacement = {}
  for i,key in enumerate(keys):
    if cancelled():
      return changes,{}
    entry = entries[key]
    progress(i,len(keys),entry.name)
    try:
      if entry.duplicate:
        raise ValueError('Several embedded textures have this name. Resolve the duplicate first.')
      current = resolve(entries,staged,key)
      link = ''
      if mode=='dds':
        if key in staged and staged[key].link:
          raise ValueError('Convert the linked texture instead.')
        if not current.data or entry.missing and key not in staged:
          raise ValueError('Find the missing image first.')
        data,ext = _load(current.data,True)
        source = staged[key].source if key in staged else 'Embedded image'
      else:
        file = Path(path) if mode=='replace' else None
        if file is None:
          matches = external.get(_stem(key),[])
          basename = key.replace('\\','/').split('/')[-1]
          exact = [f for f in matches if f.name.lower()==basename]
          local = embedded[_stem(key)] if mode=='missing' else []
          if not exact and len(local)==1:
            link = local[0]
          elif len(exact or matches)==1:
            file = (exact or matches)[0]
          elif matches or local:
            raise ValueError('Several matches. Use Replace file to choose one.')
          else:
            raise ValueError('No matching image found.')
        if link:
          target = entries[link]
          name,data,source = target.name,target.data,'Embedded · '+target.name
        else:
          as_dds = key.endswith('.dds')
          if mode=='replace' and as_dds in replacement:
            data,ext = replacement[as_dds]
          else:
            data,ext = _load(file.read_bytes(),as_dds)
            if mode=='replace':
              replacement[as_dds] = data,ext
          source = str(file)
      if data==entry.data and not link and mode!='dds':
        staged.pop(key,None)
        continue
      if not link:
        base,suffix = os.path.splitext(entry.name)
        if suffix.lower()==ext or suffix.lower()=='.jpeg' and ext=='.jpg':
          ext = suffix
        name = base+ext
        if data==entry.data and name==entry.name:
          staged.pop(key,None)
          continue
        # FBX projects store only manually added names in extra_textures.
        if name.lower() in imported:
          name = base+'_sdk'+ext
      if name.lower()!=key:
        if (key in skins or name.lower() in skins or
            any(key in cfg or name.lower() in cfg for cfg in configs)):
          raise ValueError('Rename blocked by a skin or CSP reference.')
        if not link and (name.lower() in reserved or taken.get(name.lower(),key)!=key):
          raise ValueError(f'{name} already exists or is reserved.')
      if not link:
        taken[name.lower()] = key
      staged[key] = Change(name,data,source,link)
    except (OSError,ValueError,NotImplementedError,KeyError,IndexError,OverflowError,
            SyntaxError,struct.error,Image.DecompressionBombError) as exc:
      issues[key] = str(exc)
  return staged,issues


def apply(model,entries,changes):
  """Commit one validated batch to the editor's live KN5 for a single Undo."""
  if inventory(model)!=entries:
    raise ValueError('Textures changed while the manager was open. Reopen it to review them.')
  names = {key:resolve(entries,changes,key).name for key in changes}
  out = []
  for t in model.textures:
    change = changes.get(t.name.lower())
    if change:
      if change.link:
        continue
      t.name,t.data = change.name,change.data
    out.append(t)
  for key,change in changes.items():
    if entries[key].data is None and not change.link:
      out.append(kn5.Texture(change.name,change.data))
  model.textures[:] = out
  for m in model.materials:
    for s in m.samplers:
      if s.texture:
        s.texture = names.get(s.texture.lower(),s.texture)
