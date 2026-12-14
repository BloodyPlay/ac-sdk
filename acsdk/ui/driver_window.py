"""Driver position: move the driver in the car with a live preview."""

from __future__ import annotations

import numpy as np
from PySide6 import QtCore, QtGui, QtWidgets
from PySide6.QtCore import Qt

from .wheel_window import ValueRow, _muted

AXES = (('Sideways (+ left)', 0), ('Height (+ up)', 1), ('Fore / aft (+ front)', 2))


class DriverWindow(QtWidgets.QDialog):
  """`preview(delta)` asks the editor to show the driver moved by delta
  (car model space, metres) from its saved place; `saved()` follows Save."""

  preview = QtCore.Signal(object)
  saved = QtCore.Signal()

  def __init__(self, parent=None):
    super().__init__(parent)
    self.setWindowTitle('Driver position')
    self.setWindowFlag(Qt.WindowContextHelpButtonHint, False)
    self.setModal(False)
    self.resize(520, 380)
    self.car_driver = None
    self.front_sign = 1
    self._loading = False
    lay = QtWidgets.QVBoxLayout(self)
    self.info = _muted('')
    lay.addWidget(self.info)
    g = QtWidgets.QGroupBox('Move the driver')
    gl = QtWidgets.QVBoxLayout(g)
    gl.addWidget(_muted('Moves the whole driver, hands included: the steering '
                        'wheel stays where it is, so keep changes small or '
                        'check the hands on the wheel. Writes '
                        'driver_base_pos.knh and the animations that hold the '
                        'driver (steer.ksanim); a .bak of each is kept once.'))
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

  def set_driver(self, car_driver, front_sign=1, notes=()):
    self.car_driver = car_driver
    self.front_sign = 1 if front_sign >= 0 else -1
    lines = list(car_driver.problems) + list(notes)
    self.info.setText('\n'.join(lines) if lines else
                      f'Driver model: {car_driver.model_name or "?"}')
    self._loading = True
    for r in self.rows:
      r.setEnabled(car_driver.ok)
      r.set_value(0.0)
    self._loading = False
    self._update()

  def delta(self):
    """Offset in car model space (metres). The fore/aft row is + towards
    the car's front, whichever way the model faces."""
    d = np.array([r.value() for r in self.rows])
    d[2] *= self.front_sign
    return d

  @property
  def dirty(self):
    return bool(np.any(np.abs(self.delta()) > 1e-6))

  def _update(self):
    cd = self.car_driver
    pos = cd.position() if cd is not None and cd.ok else None
    if pos is not None:
      new = pos + self.delta()
      self.where.setText('Driver root (DRIVER:DRIVER): {:.3f}, {:.3f}, {:.3f} m'
                         .format(*new))
    else:
      self.where.setText('')
    self.state.setText('Not saved: the viewport shows the new position.'
                       if self.dirty else '')
    self.b_save.setEnabled(self.dirty)
    self.b_reset.setEnabled(self.dirty)

  def _edited(self, _v):
    if self._loading:
      return
    self._update()
    self.preview.emit(self.delta())

  def reset(self):
    self._loading = True
    for r in self.rows:
      r.set_value(0.0)
    self._loading = False
    self._update()
    self.preview.emit(np.zeros(3))

  def save(self):
    if not self.dirty or self.car_driver is None:
      return True
    delta = self.delta()
    try:
      self.car_driver.move(delta)
      written = self.car_driver.save()
    except OSError as exc:
      self.car_driver.move(-delta)
      QtWidgets.QMessageBox.warning(self, 'Driver position',
                                    f'Could not save: {exc}')
      return False
    self._loading = True
    for r in self.rows:
      r.set_value(0.0)
    self._loading = False
    self._update()
    self.state.setText('Saved ' + ', '.join(written) +
                       ' (originals kept once as .bak).')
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
