"""Driver position: move the driver and fit the hands to the steering wheel,
with a live preview."""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np
from PySide6 import QtCore, QtGui, QtWidgets
from PySide6.QtCore import Qt

from .. import driver as drv
from .wheel_window import ValueRow, _muted

AXES = (('Sideways (+ left)', 0), ('Height (+ up)', 1), ('Fore / aft (+ front)', 2))
HAND_AXES = (('Across the wheel', 0), ('Up the wheel', 1),
             ('Along the column (+ to the dash)', 2))
SIDES = (('L', 'Left hand'), ('R', 'Right hand'))


@dataclass
class HandsContext:
  driver_model: object        # driver kn5 (content/driver)
  wheel: drv.Wheel
  rim: np.ndarray             # STEER_HR vertices, car model space


class DriverWindow(QtWidgets.QDialog):
  """`preview(state)` asks the editor to show the driver as `state` says
  (dict: delta = move of the whole driver in car model space, offsets =
  {side: hand offset in wheel axes}, hold = hands keep the rim in every
  frame); `saved()` follows Save."""

  preview = QtCore.Signal(object)
  saved = QtCore.Signal()

  def __init__(self, parent=None):
    super().__init__(parent)
    self.setWindowTitle('Driver position')
    self.setWindowFlag(Qt.WindowContextHelpButtonHint, False)
    self.setModal(False)
    self.resize(560, 760)
    self.car_driver = None
    self.hands = None
    self.front_sign = 1
    self._loading = False
    lay = QtWidgets.QVBoxLayout(self)
    self.info = _muted('')
    lay.addWidget(self.info)

    g = QtWidgets.QGroupBox('Move the driver')
    gl = QtWidgets.QVBoxLayout(g)
    gl.addWidget(_muted('Moves the whole driver, hands included; fit the hands '
                        'to the wheel below afterwards.'))
    form = QtWidgets.QFormLayout()
    self.rows = []
    for label, _axis in AXES:
      row = ValueRow(-200, 200, 'mm', decimals=1, scale=1000, step=1)
      row.edited.connect(self._edited)
      self.rows.append(row)
      form.addRow(label, row)
    gl.addLayout(form)
    self.where = _muted('')
    gl.addWidget(self.where)
    lay.addWidget(g)

    h = QtWidgets.QGroupBox('Hands on the steering wheel')
    hl = QtWidgets.QVBoxLayout(h)
    hl.addWidget(_muted('Moves each hand in the wheel\'s own axes (as the wheel '
                        'stands straight); the shoulder stays, the elbow bends '
                        'to reach, the hand keeps its turn. Applied to every '
                        'frame of the steer animation.'))
    top = QtWidgets.QHBoxLayout()
    self.b_rim = QtWidgets.QPushButton('Place on rim')
    self.b_rim.setToolTip('Puts each hand\'s middle knuckle on the rim of '
                          'STEER_HR, at the same angle around the wheel.')
    self.b_rim.clicked.connect(self.place_on_rim)
    self.hold = QtWidgets.QCheckBox('Hold the rim at every angle')
    self.hold.setToolTip('On: the hands keep their grip and turn with the '
                         'wheel in every frame (good when the animation was '
                         'made for another wheel). Off: the animation\'s own '
                         'hand movement, shifted by the offsets.')
    self.hold.setChecked(True)
    self.hold.toggled.connect(self._edited)
    self.mirror = QtWidgets.QCheckBox('Mirror left / right')
    top.addWidget(self.b_rim)
    top.addWidget(self.hold)
    top.addWidget(self.mirror)
    top.addStretch(1)
    hl.addLayout(top)
    self.hand_rows = {}
    for side, title in SIDES:
      sub = QtWidgets.QGroupBox(title)
      sf = QtWidgets.QFormLayout(sub)
      rows = []
      for label, axis in HAND_AXES:
        row = ValueRow(-300, 300, 'mm', decimals=1, scale=1000, step=1)
        row.edited.connect(lambda v, s=side, a=axis: self._hand_edited(s, a, v))
        rows.append(row)
        sf.addRow(label, row)
      self.hand_rows[side] = rows
      hl.addWidget(sub)
    self.reach = _muted('')
    hl.addWidget(self.reach)
    self.hands_box = h
    lay.addWidget(h)
    lay.addStretch(1)

    self.state = _muted('')
    lay.addWidget(self.state)
    bb = QtWidgets.QDialogButtonBox()
    self.b_save = bb.addButton('Save', QtWidgets.QDialogButtonBox.AcceptRole)
    self.b_reset = bb.addButton('Reset', QtWidgets.QDialogButtonBox.ResetRole)
    b_close = bb.addButton('Close', QtWidgets.QDialogButtonBox.RejectRole)
    self.b_save.clicked.connect(self.save)
    self.b_reset.clicked.connect(self.reset)
    b_close.clicked.connect(self.close)
    self.b_save.setShortcut(QtGui.QKeySequence.Save)
    lay.addWidget(bb)

  # Setup -------------------------------------------------------------------
  def set_driver(self, car_driver, front_sign=1, notes=(), hands=None):
    self.car_driver = car_driver
    self.hands = hands
    self.front_sign = 1 if front_sign >= 0 else -1
    lines = list(car_driver.problems) + list(notes)
    if hands is None:
      lines.append('Hands: needs the driver model and a STEER_HR node in the '
                   'car model.')
    self.info.setText('\n'.join(lines) if lines else
                      f'Driver model: {car_driver.model_name or "?"}')
    self._loading = True
    for r in self.rows:
      r.setEnabled(car_driver.ok)
      r.set_value(0.0)
    for rows in self.hand_rows.values():
      for r in rows:
        r.set_value(0.0)
    self.hands_box.setEnabled(car_driver.ok and hands is not None)
    self._loading = False
    self._update()

  # Values ------------------------------------------------------------------
  def delta(self):
    """Offset in car model space (metres). The fore/aft row is + towards
    the car's front, whichever way the model faces."""
    d = np.array([r.value() for r in self.rows])
    d[2] *= self.front_sign
    return d

  def offsets(self):
    out = {}
    for side, rows in self.hand_rows.items():
      v = np.array([r.value() for r in rows])
      if np.any(np.abs(v) > 1e-6):
        out[side] = v
    return out

  def state_dict(self):
    return {'delta': self.delta(), 'offsets': self.offsets(),
            'hold': self.hold.isChecked()}

  @property
  def dirty(self):
    return bool(np.any(np.abs(self.delta()) > 1e-6) or self.offsets())

  def apply(self, car_driver, frames=None):
    """`car_driver` moved and with the hands fitted (a new object)."""
    cd = car_driver.moved(self.delta())
    offsets = self.offsets()
    report = {}
    if offsets and self.hands is not None:
      cd, report = drv.fit_hands(cd, self.hands.driver_model, self.hands.wheel,
                                 offsets, frames=frames,
                                 hold=self.hold.isChecked())
    return cd, report

  # Edits -------------------------------------------------------------------
  def _hand_edited(self, side, axis, value):
    if self._loading:
      return
    if self.mirror.isChecked():
      other = 'R' if side == 'L' else 'L'
      self._loading = True
      self.hand_rows[other][axis].set_value(-value if axis == 0 else value)
      self._loading = False
    self._edited()

  def _edited(self, *_):
    if self._loading:
      return
    self._update()
    self.preview.emit(self.state_dict())

  def place_on_rim(self):
    if self.hands is None or self.car_driver is None:
      return
    cd = self.car_driver.moved(self.delta())
    found = drv.place_on_rim(cd, self.hands.driver_model, self.hands.wheel,
                             self.hands.rim)
    if not found:
      self.reach.setText('Could not find the rim of STEER_HR near the hands.')
      return
    self._loading = True
    for side, v in found.items():
      for row, x in zip(self.hand_rows[side], v):
        row.set_value(float(x))
    self._loading = False
    self._edited()

  def _update(self):
    cd = self.car_driver
    pos = cd.position() if cd is not None and cd.ok else None
    if pos is not None:
      new = pos + self.delta()
      self.where.setText('Driver root (DRIVER:DRIVER): {:.3f}, {:.3f}, {:.3f} m'
                         .format(*new))
    else:
      self.where.setText('')
    self.state.setText('Not saved: the viewport shows the new position '
                       '(wheel straight).' if self.dirty else '')
    self.b_save.setEnabled(self.dirty)
    self.b_reset.setEnabled(self.dirty)
    self.reach.setText('')
    anim = cd.steer_anim() if cd is not None and cd.ok else None
    if self.offsets() and self.hands is not None and anim is not None:
      _cd, report = self.apply(cd, frames=[anim.frame_count // 2])
      far = [f'{dict(SIDES)[s].lower()} {v * 1000:.0f} mm'
             for s, v in report.items() if v and v > 0.002]
      if far:
        self.reach.setText('Out of reach at straight ahead: ' + ', '.join(far) +
                           '. Move the driver closer or the hand less.')

  def reset(self):
    self._loading = True
    for r in self.rows:
      r.set_value(0.0)
    for rows in self.hand_rows.values():
      for r in rows:
        r.set_value(0.0)
    self._loading = False
    self._update()
    self.preview.emit(self.state_dict())

  def save(self):
    if not self.dirty or self.car_driver is None:
      return True
    try:
      fitted, report = self.apply(self.car_driver)
      self.car_driver.knh, self.car_driver.anims = fitted.knh, fitted.anims
      written = self.car_driver.save()
    except OSError as exc:
      QtWidgets.QMessageBox.warning(self, 'Driver position',
                                    f'Could not save: {exc}')
      return False
    self._loading = True
    for r in self.rows:
      r.set_value(0.0)
    for rows in self.hand_rows.values():
      for r in rows:
        r.set_value(0.0)
    self._loading = False
    self._update()
    far = [f'{dict(SIDES)[s].lower()} up to {v * 1000:.0f} mm'
           for s, v in report.items() if v and v > 0.002]
    self.state.setText('Saved ' + ', '.join(written) +
                       ' (originals kept once as .bak).' +
                       (' Not reached in some frames: ' + ', '.join(far) + '.'
                        if far else ''))
    self.saved.emit()
    return True

  def closeEvent(self, e):
    if self.dirty:
      r = QtWidgets.QMessageBox.question(
        self, 'Driver position', 'Save the new driver position?',
        QtWidgets.QMessageBox.Save | QtWidgets.QMessageBox.Discard |
        QtWidgets.QMessageBox.Cancel)
      if r == QtWidgets.QMessageBox.Cancel or \
          (r == QtWidgets.QMessageBox.Save and not self.save()):
        e.ignore()
        return
      if r == QtWidgets.QMessageBox.Discard:
        self.reset()
    super().closeEvent(e)

  def reject(self):
    self.close()
