"""The values that place the wheels and the body, in one place.

Wheel placement is spread over two files:

  suspensions.ini [GRAPHICS_OFFSETS] WHEEL_xx / SUSP_xx  sideways shift of the
                  drawn wheel and suspension (+ = left); the physics does not
                  change, so this is the visual wheel offset ("вылет")
                  [BASIC] WHEELBASE, [FRONT]/[REAR] TRACK, BASEY  where the
                  physics wheels are (changes how the car drives)
  car.ini         [BASIC] GRAPHICS_OFFSET x,y,z  where the body sits relative
                  to the physics; GRAPHICS_PITCH_ROTATION  its nose up/down

`WheelSetup` reads them, edits them in memory (so the viewport can show a
change before it is saved) and writes only the files that changed, keeping
comments and layout (IniDoc) and a .bak of the original.
"""

from __future__ import annotations

import os
from dataclasses import dataclass

from . import carphysics

CORNERS = carphysics.CORNERS
SUSP = 'suspensions.ini'
CAR = 'car.ini'


@dataclass(frozen=True)
class Param:
  file: str
  section: str
  key: str
  index: int | None = None      # component of a comma separated vector
  default: float = 0.0


WHEELBASE = Param(SUSP, 'BASIC', 'WHEELBASE', default=2.6)
TRACK = {'FRONT': Param(SUSP, 'FRONT', 'TRACK', default=1.5),
         'REAR': Param(SUSP, 'REAR', 'TRACK', default=1.5)}
BASEY = {'FRONT': Param(SUSP, 'FRONT', 'BASEY'),
         'REAR': Param(SUSP, 'REAR', 'BASEY')}
BODY = tuple(Param(CAR, 'BASIC', 'GRAPHICS_OFFSET', i) for i in range(3))
PITCH = Param(CAR, 'BASIC', 'GRAPHICS_PITCH_ROTATION')


def graphics_offset(kind, corner):
  return Param(SUSP, 'GRAPHICS_OFFSETS', f'{kind}_{corner}')


def side(corner):
  """+1 for left wheels: a positive offset moves a left wheel outwards."""
  return 1 if corner[0] == 'L' else -1


def fmt(value):
  text = f'{float(value):.4f}'.rstrip('0').rstrip('.')
  return '0' if text in ('-0', '') else text


def _number(text, default):
  try:
    return float(str(text).split(';')[0].strip())
  except (TypeError, ValueError):
    return default


class WheelSetup:
  def __init__(self, data_dir):
    from .cardata import data_ini, CarData
    from pathlib import Path
    self.data_dir = data_dir
    directory = Path(data_dir)
    self.packed = directory.name.lower() == 'data' and CarData(directory.parent).packed
    self.docs = {}
    for name in (SUSP, CAR, 'tyres.ini'):
      self.docs[name] = data_ini(data_dir, name)
    self.dirty = set()

  @property
  def ok(self):
    return self.docs[SUSP] is not None

  def missing_files(self):
    return [n for n in (SUSP, CAR) if self.docs[n] is None]

  def get(self, p: Param):
    doc = self.docs.get(p.file)
    raw = doc.get(p.section, p.key) if doc is not None else None
    if raw is None:
      return p.default
    if p.index is None:
      return _number(raw, p.default)
    parts = str(raw).split(';')[0].split(',')
    if p.index >= len(parts):
      return p.default
    return _number(parts[p.index], p.default)

  def set(self, p: Param, value):
    doc = self.docs.get(p.file)
    if doc is None:
      raise FileNotFoundError(f'{p.file} is missing in {self.data_dir}')
    if p.index is None:
      text = fmt(value)
    else:
      vec = [self.get(Param(p.file, p.section, p.key, i)) for i in range(3)]
      vec[p.index] = float(value)
      text = ','.join(fmt(v) for v in vec)
    if doc.get(p.section, p.key) == text:
      return False
    doc.set(p.section, p.key, text)
    self.dirty.add(p.file)
    return True

  # Wheel offsets as the user thinks of them: + = outwards on every corner.
  def outward(self, kind, corner):
    return self.get(graphics_offset(kind, corner)) * side(corner)

  def set_outward(self, kind, corner, value):
    return self.set(graphics_offset(kind, corner), value * side(corner))

  def layout(self, front_sign=1, with_sag=True):
    return carphysics.layout_from_docs(self.docs[SUSP], self.docs[CAR],
                                       self.docs['tyres.ini'], front_sign,
                                       with_sag)

  def save(self):
    """Writes the changed files (a .bak of each original is kept once)."""
    if self.packed or os.path.isfile(os.path.join(self.data_dir, '..', 'data.acd')):
      raise OSError('Packed car data is read-only')
    saved = []
    for name in sorted(self.dirty):
      self.docs[name].save(os.path.join(self.data_dir, name), backup=True)
      saved.append(name)
    self.dirty = set()
    return saved
