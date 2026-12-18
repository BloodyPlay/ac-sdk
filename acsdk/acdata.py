"""Reading and editing Assetto Corsa data files without losing layout.

AC car data lives in `data/` as INI files (car.ini, engine.ini,
suspensions.ini, ...) and lookup tables (.lut, .rto: `x|y` per line).
These classes keep every original line, so saving after an edit changes
only the values that were edited; comments (which in AC files usually
explain the parameter) are exposed as hints.
"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass

_SECTION = re.compile(r'^\s*\[([^\]]+)\]\s*(?:[;/].*)?$')
_KEYVAL = re.compile(r'^(\s*)([^=;\[\s][^=;]*?)(\s*=\s*)([^;\r\n]*?)(\s*)(;.*|//.*)?$')


def read_text(path):
  with open(path, 'rb') as fp:
    raw = fp.read()
  return decode_text(raw)


def decode_text(raw):
  for enc in ('utf-8-sig', 'cp1252', 'latin-1'):
    try:
      return raw.decode(enc), enc
    except UnicodeDecodeError:
      continue
  return raw.decode('latin-1', 'replace'), 'latin-1'


def _newline(text):
  return '\r\n' if '\r\n' in text else '\n'


@dataclass
class IniEntry:
  section: str
  key: str
  value: str
  comment: str      # text after ';' (without it), may be ''
  line: int         # index into IniDoc.lines


class IniDoc:
  """An INI file as lines; entries point at the lines holding values."""

  def __init__(self, text=''):
    self.newline = _newline(text)
    self.lines = text.splitlines()
    self.trailing_newline = text.endswith(('\n', '\r'))
    self.entries = []
    self.sections = []          # in order of appearance
    self._parse()

  @classmethod
  def load(cls, path):
    text, enc = read_text(path)
    doc = cls(text)
    doc.path = path
    doc.encoding = 'utf-8' if enc == 'utf-8-sig' else enc
    return doc

  def _parse(self):
    self.entries = []
    self.sections = []
    section = ''
    pending_comment = []
    for i, line in enumerate(self.lines):
      m = _SECTION.match(line)
      if m:
        section = m.group(1).strip()
        if section not in self.sections:
          self.sections.append(section)
        pending_comment = []
        continue
      stripped = line.strip()
      if not stripped:
        pending_comment = []
        continue
      if stripped.startswith((';', '//', '#')):
        pending_comment.append(stripped.lstrip(';/#').strip())
        continue
      m = _KEYVAL.match(line)
      if m:
        comment = (m.group(6) or '').lstrip(';/').strip()
        if not comment and pending_comment:
          comment = ' '.join(pending_comment)
        if section not in self.sections:
          self.sections.append(section)
        self.entries.append(IniEntry(section, m.group(2).strip(),
                                     m.group(4).strip(), comment, i))
      pending_comment = []

  def section_entries(self, section):
    return [e for e in self.entries if e.section == section]

  def get(self, section, key, default=None):
    for e in self.entries:
      if e.section == section and e.key == key:
        return e.value
    return default

  def set(self, section, key, value):
    """Sets a value, keeping the line's layout and comment. Adds the key
    (and the section) when missing."""
    value = str(value)
    for e in self.entries:
      if e.section == section and e.key == key:
        m = _KEYVAL.match(self.lines[e.line])
        lead, k, eq, _old, gap, com = m.groups()
        if com and not gap:
          gap = ' '
        self.lines[e.line] = f'{lead}{k}{eq}{value}{gap or ""}{com or ""}'
        e.value = value
        return
    # Append to the section (or create it)
    if section in self.sections:
      idx = [e.line for e in self.entries if e.section == section]
      start = max(idx) if idx else self._section_line(section)
      self.lines.insert(start + 1, f'{key}={value}')
    else:
      if self.lines and self.lines[-1].strip():
        self.lines.append('')
      if section:
        self.lines.append(f'[{section}]')
      self.lines.append(f'{key}={value}')
    self._parse()

  def _section_line(self, section):
    for i, line in enumerate(self.lines):
      m = _SECTION.match(line)
      if m and m.group(1).strip() == section:
        return i
    return len(self.lines) - 1

  def text(self):
    out = self.newline.join(self.lines)
    if self.trailing_newline:
      out += self.newline
    return out

  def save(self, path=None, backup=True):
    path = path or self.path
    _write(path, self.text(), getattr(self, 'encoding', 'utf-8'), backup)


@dataclass
class LutRow:
  x: str
  y: str
  line: int


class LutDoc:
  """A lookup table: `x|y` per line, comments kept."""

  def __init__(self, text=''):
    self.newline = _newline(text)
    self.lines = text.splitlines()
    self.trailing_newline = text.endswith(('\n', '\r'))
    self.rows = []
    self._parse()

  @classmethod
  def load(cls, path):
    text, enc = read_text(path)
    doc = cls(text)
    doc.path = path
    doc.encoding = 'utf-8' if enc == 'utf-8-sig' else enc
    return doc

  def _parse(self):
    self.rows = []
    for i, line in enumerate(self.lines):
      body = line.split(';', 1)[0].split('//', 1)[0]
      if '|' in body:
        x, y = body.split('|', 1)
        self.rows.append(LutRow(x.strip(), y.strip(), i))

  def points(self):
    out = []
    for r in self.rows:
      try:
        out.append((float(r.x), float(r.y)))
      except ValueError:
        pass
    return out

  def set_row(self, index, x, y):
    r = self.rows[index]
    line = self.lines[r.line]
    tail = ''
    for sep in (';', '//'):
      if sep in line:
        tail = ' ' + sep + line.split(sep, 1)[1]
        break
    self.lines[r.line] = f'{x}|{y}{tail}'
    r.x, r.y = str(x), str(y)

  def insert_row(self, index, x, y):
    if self.rows and index < len(self.rows):
      at = self.rows[index].line
    elif self.rows:
      at = self.rows[-1].line + 1
    else:
      at = len(self.lines)
    self.lines.insert(at, f'{x}|{y}')
    self._parse()

  def remove_row(self, index):
    del self.lines[self.rows[index].line]
    self._parse()

  def text(self):
    out = self.newline.join(self.lines)
    if self.trailing_newline or not self.lines:
      out += self.newline
    return out

  def save(self, path=None, backup=True):
    path = path or self.path
    _write(path, self.text(), getattr(self, 'encoding', 'utf-8'), backup)


def _write(path, text, encoding, backup):
  if backup and os.path.isfile(path) and not os.path.exists(path + '.bak'):
    import shutil
    shutil.copy2(path, path + '.bak')
  with open(path, 'w', encoding=encoding, newline='') as fp:
    fp.write(text)


def kind_of(path):
  ext = os.path.splitext(path)[1].lower()
  if ext == '.ini':
    return 'ini'
  if ext in ('.lut', '.rto'):
    return 'lut'
  return 'text'


# Common data files, with a short description for the file list
DATA_FILES = {
  'car.ini': 'Mass, fuel, inertia, steering, cockpit position',
  'engine.ini': 'Engine: power curve file, limiter, turbo, inertia',
  'drivetrain.ini': 'Gearbox, differential, clutch, traction type',
  'suspensions.ini': 'Suspension geometry, springs, dampers, ride height',
  'tyres.ini': 'Tyre compounds, grip, wear, sizes',
  'brakes.ini': 'Brake torque, bias, disc graphics',
  'aero.ini': 'Wings, downforce and drag',
  'electronics.ini': 'ABS, traction control',
  'setup.ini': 'Ranges available in the setup screen',
  'lods.ini': 'Which .kn5 files the game loads, and at what distance',
  'lights.ini': 'Head/brake light meshes and colours',
  'cameras.ini': 'Onboard cameras',
  'driver3d.ini': 'Driver model and its position',
  'sounds.ini': 'Sound settings',
  'ai.ini': 'AI driver behaviour',
  'damage.ini': 'Damage model',
  'colliders.ini': 'Collision boxes',
  'digital_instruments.ini': 'Dashboard displays',
  'mirrors.ini': 'Mirror meshes',
  'power.lut': 'Engine torque by RPM',
  'throttle.lut': 'Throttle response',
  'ratios.rto': 'Gear ratios available in setup',
  'final.rto': 'Final drive ratios available in setup',
}
