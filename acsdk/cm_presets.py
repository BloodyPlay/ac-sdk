"""Content Manager presets and locally installed showroom scenes."""
import base64
from dataclasses import dataclass
import json
import os
from pathlib import Path
import zlib


@dataclass(frozen=True)
class Preset:
  key: str
  group: tuple
  name: str
  room: Path | None = None
  source: Path | None = None
  error: str = ''

  @property
  def label(self):
    if self.key.startswith('cm/Default/'):
      return self.key[3:].replace('/', '\\')
    return '\\'.join((*self.group, self.name))

  def payload(self):
    if self.error:
      raise ValueError(self.error)
    if self.room and not self.room.is_file():
      raise ValueError(f'Showroom not installed: {self.room.parent.name}')
    data = _read(self.source) if self.source else {}
    # Keep the editor's camera, selection and wireframe controls.
    grading = data.pop('ColorGrading', None)
    if grading and data.get('UseColorGrading'):
      decoder = zlib.decompressobj(-15)
      raw = decoder.decompress(base64.b64decode(grading), 4 * 1024 * 1024)
      if not decoder.eof:
        raise ValueError('Invalid colour grading texture')
      data['GradingPng'] = base64.b64encode(raw).decode('ascii')
    return dict(room=str(self.room) if self.room else None, settings=data)


STUDIO = Preset('', (), 'SDK Studio')


def _read(path):
  if path.stat().st_size > 8 * 1024 * 1024:
    raise ValueError('Preset too large')
  data = json.loads(path.read_text(encoding='utf-8-sig'))
  if not isinstance(data, dict):
    raise ValueError('Invalid preset')
  return data


def discover(ac_dir, cm_dir=None):
  if cm_dir is None:
    cm_dir = Path(os.environ.get('LOCALAPPDATA', Path.home()/'AppData/Local')) / 'AcTools Content Manager'
  rooms = {}
  if ac_dir:
    for folder in (Path(ac_dir)/'content/showroom').glob('*'):
      if not folder.is_dir():
        continue
      files = [p for p in folder.glob('*.kn5') if p.is_file()]
      match = next((p for p in files if p.stem.casefold() == folder.name.casefold()), None)
      if match or len(files) == 1:
        rooms[folder.name.casefold()] = match or files[0]
  items = {'': STUDIO}
  used = set()
  for base in ('Data/Built-in Presets', 'Data (User)/Built-in Presets', 'Presets'):
    root = Path(cm_dir)/base/'Custom Showroom'
    for path in sorted(root.rglob('*.cmpreset')):
      relative = path.relative_to(root).with_suffix('')
      key = 'cm/' + relative.as_posix()
      group = relative.parts[:-1]
      if group[:1] == ('Default',):
        group = group[1:]
      elif not group:
        group = ('My Presets',)
      try:
        room_id = str(_read(path).get('ShowroomId') or '')
        room = rooms.get(room_id.casefold())
        error = f'Showroom not installed: {room_id}' if room_id and not room else ''
        if room:
          used.add(room)
      except (OSError, ValueError) as exc:
        room, error = None, str(exc)
      items[key] = Preset(key, group, relative.name, room, path, error)
  for slug, path in rooms.items():
    if path in used:
      continue
    try:
      name = _read(path.parent/'ui/ui_showroom.json').get('name')
    except (OSError, ValueError):
      name = None
    key = 'room/' + slug
    items[key] = Preset(key, ('Installed Showrooms',), str(name or path.parent.name), path)
  return items
