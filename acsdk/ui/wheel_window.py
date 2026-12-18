"""Wheel placement: wheel offset, track, height and body position in one
window, with the car in the viewport following every change before it is
saved to car.ini / suspensions.ini."""

from __future__ import annotations

from PySide6 import QtCore, QtGui, QtWidgets
from PySide6.QtCore import Qt

from .. import wheelsetup
from ..wheelsetup import CORNERS

CORNER_NAMES = {'LF': 'Front left', 'RF': 'Front right',
                'LR': 'Rear left', 'RR': 'Rear right'}


class ValueRow(QtWidgets.QWidget):
  """Slider + number box. `scale` converts the stored value to what is shown
  (1000 for metres shown as mm). Emits `edited(stored_value)` while dragging."""

  edited = QtCore.Signal(float)

  def __init__(self, lo, hi, unit, decimals=1, scale=1.0, step=1.0):
    super().__init__()
    self.scale = scale
    self._steps = 1000
    self._lo, self._hi = lo, hi
    lay = QtWidgets.QHBoxLayout(self)
    lay.setContentsMargins(0, 0, 0, 0)
    self.slider = QtWidgets.QSlider(Qt.Horizontal)
    self.slider.setRange(0, self._steps)
    self.slider.setMinimumWidth(160)
    self.spin = QtWidgets.QDoubleSpinBox()
    self.spin.setDecimals(decimals)
    self.spin.setSingleStep(step)
    self.spin.setSuffix(f' {unit}' if unit else '')
    self.spin.setMinimumWidth(110)
    self.spin.setKeyboardTracking(False)
    self.set_range(lo, hi)
    lay.addWidget(self.slider, 1)
    lay.addWidget(self.spin)
    self.slider.valueChanged.connect(self._from_slider)
    self.spin.valueChanged.connect(self._from_spin)
    self.slider.setToolTip('Drag for quick changes; use the number box (mouse '
                           'wheel, arrows, typing) for exact values.')

  def set_range(self, lo, hi):
    self._lo, self._hi = lo, hi
    self.spin.setRange(lo, hi)

  def value(self):
    return self.spin.value() / self.scale

  def set_value(self, stored):
    shown = stored * self.scale
    if shown < self._lo or shown > self._hi:
      # Never clip a value read from the file: widen the range instead.
      span = max(abs(shown) * 1.5, self._hi - self._lo)
      self.set_range(min(self._lo, shown - span / 4), max(self._hi, shown + span / 4))
    with QtCore.QSignalBlocker(self.spin), QtCore.QSignalBlocker(self.slider):
      self.spin.setValue(shown)
      self.slider.setValue(self._to_slider(shown))

  def _to_slider(self, shown):
    span = self._hi - self._lo or 1
    return int(round((shown - self._lo) / span * self._steps))

  def _from_slider(self, pos):
    shown = self._lo + (self._hi - self._lo) * pos / self._steps
    with QtCore.QSignalBlocker(self.spin):
      self.spin.setValue(shown)
    self.edited.emit(self.value())

  def _from_spin(self, shown):
    with QtCore.QSignalBlocker(self.slider):
      self.slider.setValue(self._to_slider(shown))
    self.edited.emit(self.value())


def _muted(text):
  lbl = QtWidgets.QLabel(text)
  lbl.setWordWrap(True)
  lbl.setStyleSheet('color: palette(placeholder-text);')
  return lbl


class WheelWindow(QtWidgets.QDialog):
  """`preview(layout_source)` asks the editor to redraw the car from the
  values in this window; `saved()` follows a successful save; `reverted()`
  asks it to go back to the files on disk."""

  preview = QtCore.Signal()
  saved = QtCore.Signal()
  reverted = QtCore.Signal()

  def __init__(self, parent=None):
    super().__init__(parent)
    self.setWindowTitle('Wheel placement')
    self.setWindowFlag(Qt.WindowContextHelpButtonHint, False)
    self.setModal(False)
    self.resize(560, 720)
    self.setup = None
    self.conflict_check = None    # names -> warning text or None
    self._loading = False
    self.rows = {}

    outer = QtWidgets.QVBoxLayout(self)
    self.folder = _muted('')
    outer.addWidget(self.folder)
    scroll = QtWidgets.QScrollArea()
    scroll.setWidgetResizable(True)
    scroll.setFrameShape(QtWidgets.QFrame.NoFrame)
    body = QtWidgets.QWidget()
    lay = QtWidgets.QVBoxLayout(body)
    lay.setContentsMargins(0, 0, 0, 0)
    scroll.setWidget(body)
    outer.addWidget(scroll, 1)

    # Wheel offset (visual)
    g = QtWidgets.QGroupBox('Wheel offset — visual only, the physics does not change')
    gl = QtWidgets.QVBoxLayout(g)
    gl.addWidget(_muted('suspensions.ini [GRAPHICS_OFFSETS]. Positive moves the '
                        'wheel outwards on every corner (the file stores the '
                        'right side with the opposite sign; this window does '
                        'that for you).'))
    opts = QtWidgets.QHBoxLayout()
    self.mirror = QtWidgets.QCheckBox('Same on left and right')
    self.mirror.setChecked(True)
    self.with_susp = QtWidgets.QCheckBox('Move suspension (SUSP_) with the wheel')
    self.with_susp.setChecked(True)
    self.with_susp.setToolTip('Sets SUSP_xx to the same offset as WHEEL_xx so '
                              'brakes and uprights stay with the wheel.')
    opts.addWidget(self.mirror)
    opts.addWidget(self.with_susp)
    opts.addStretch(1)
    gl.addLayout(opts)
    form = QtWidgets.QFormLayout()
    for c in CORNERS:
      row = ValueRow(-150, 150, 'mm', decimals=1, scale=1000, step=1)
      row.edited.connect(lambda v, c=c: self._wheel_edited(c, v))
      self.rows[('WHEEL', c)] = row
      form.addRow(CORNER_NAMES[c], row)
    gl.addLayout(form)
    lay.addWidget(g)

    # Body (visual)
    g = QtWidgets.QGroupBox('Body position — visual only')
    gl = QtWidgets.QVBoxLayout(g)
    gl.addWidget(_muted('car.ini [BASIC] GRAPHICS_OFFSET and '
                        'GRAPHICS_PITCH_ROTATION: where the 3D model sits on '
                        'the physics car. Use Height to fix a body that floats '
                        'or sinks over the wheels.'))
    form = QtWidgets.QFormLayout()
    specs = (('Height (+ up)', wheelsetup.BODY[1], -300, 300),
             ('Fore / aft (Z)', wheelsetup.BODY[2], -300, 300),
             ('Sideways (X)', wheelsetup.BODY[0], -100, 100))
    for label, p, lo, hi in specs:
      row = ValueRow(lo, hi, 'mm', decimals=1, scale=1000, step=1)
      row.edited.connect(lambda v, p=p: self._param_edited(p, v))
      self.rows[p] = row
      form.addRow(label, row)
    row = ValueRow(-5, 5, '°', decimals=2, step=0.05)
    row.edited.connect(lambda v: self._param_edited(wheelsetup.PITCH, v))
    self.rows[wheelsetup.PITCH] = row
    form.addRow('Pitch', row)
    gl.addLayout(form)
    lay.addWidget(g)

    # Axles (physics)
    g = QtWidgets.QGroupBox('Axles — physics, changes how the car drives')
    gl = QtWidgets.QVBoxLayout(g)
    gl.addWidget(_muted('suspensions.ini. Track and wheelbase move the physics '
                        'tyres too; BASEY is the wheel centre height relative to '
                        'the centre of gravity (more negative = higher car).'))
    form = QtWidgets.QFormLayout()
    specs = (('Wheelbase', wheelsetup.WHEELBASE, 1.8, 3.6, 3, 0.005),
             ('Front track', wheelsetup.TRACK['FRONT'], 1.2, 2.0, 3, 0.002),
             ('Rear track', wheelsetup.TRACK['REAR'], 1.2, 2.0, 3, 0.002),
             ('Front BASEY', wheelsetup.BASEY['FRONT'], -0.5, 0.3, 3, 0.002),
             ('Rear BASEY', wheelsetup.BASEY['REAR'], -0.5, 0.3, 3, 0.002))
    for label, p, lo, hi, dec, step in specs:
      row = ValueRow(lo, hi, 'm', decimals=dec, step=step)
      row.edited.connect(lambda v, p=p: self._param_edited(p, v))
      self.rows[p] = row
      form.addRow(label, row)
    gl.addLayout(form)
    lay.addWidget(g)
    lay.addStretch(1)

    self.state = _muted('')
    outer.addWidget(self.state)
    bb = QtWidgets.QDialogButtonBox()
    self.b_save = bb.addButton('Save', QtWidgets.QDialogButtonBox.AcceptRole)
    self.b_revert = bb.addButton('Revert', QtWidgets.QDialogButtonBox.ResetRole)
    b_close = bb.addButton('Close', QtWidgets.QDialogButtonBox.RejectRole)
    self.b_save.clicked.connect(self.save)
    self.b_revert.clicked.connect(self.revert)
    b_close.clicked.connect(self.close)
    self.b_save.setShortcut(QtGui.QKeySequence.Save)
    outer.addWidget(bb)

  # Loading -----------------------------------------------------------------
  def set_folder(self, data_dir, title=''):
    import os
    self.setup = wheelsetup.WheelSetup(data_dir)
    self.folder.setText(os.path.join(os.path.dirname(data_dir), 'data.acd')
                        if self.setup.packed else data_dir)
    if title:
      self.setWindowTitle(f'Wheel placement — {title}')
    self._fill()

  @property
  def dirty(self):
    return bool(self.setup and self.setup.dirty)

  def _fill(self):
    ws = self.setup
    self._loading = True
    try:
      ok = ws.ok
      for key, row in self.rows.items():
        row.setEnabled(ok if not isinstance(key, wheelsetup.Param) or
                       key.file == wheelsetup.SUSP else
                       ws.docs[wheelsetup.CAR] is not None)
        if isinstance(key, tuple) and key[0] == 'WHEEL':
          row.set_value(ws.outward('WHEEL', key[1]))
        else:
          row.set_value(ws.get(key))
        if ws.packed:
          row.setEnabled(False)
      if ok:
        w = {c: ws.outward('WHEEL', c) for c in CORNERS}
        s = {c: ws.outward('SUSP', c) for c in CORNERS}
        self.mirror.setChecked(abs(w['LF'] - w['RF']) < 1e-6 and
                               abs(w['LR'] - w['RR']) < 1e-6)
        self.with_susp.setChecked(all(abs(w[c] - s[c]) < 1e-6 for c in CORNERS))
    finally:
      self._loading = False
    self._update_state()

  def _update_state(self):
    ws = self.setup
    if ws is None:
      return
    missing = ws.missing_files()
    if ws.packed:
      self.state.setText('data.acd - Read-only' if ws.ok else 'Cannot load suspensions.ini from data.acd')
    elif not ws.ok:
      self.state.setText('No suspensions.ini in the data folder.')
    elif missing:
      self.state.setText(f'Missing: {", ".join(missing)}')
    elif ws.dirty:
      self.state.setText('Not saved: ' + ', '.join(sorted(ws.dirty)) +
                         ' — the viewport shows the new values.')
    else:
      self.state.setText('Saved values. Originals are kept once as .bak.')
    self.b_save.setEnabled(bool(ws.dirty))
    self.b_revert.setEnabled(bool(ws.dirty))

  # Edits -------------------------------------------------------------------
  def _wheel_edited(self, corner, value):
    if self._loading or not self.setup or not self.setup.ok:
      return
    corners = [corner]
    if self.mirror.isChecked():
      other = {'LF': 'RF', 'RF': 'LF', 'LR': 'RR', 'RR': 'LR'}[corner]
      corners.append(other)
      self.rows[('WHEEL', other)].set_value(value)
    for c in corners:
      self.setup.set_outward('WHEEL', c, value)
      if self.with_susp.isChecked():
        self.setup.set_outward('SUSP', c, value)
    self._changed()

  def _param_edited(self, p, value):
    if self._loading or not self.setup:
      return
    try:
      self.setup.set(p, value)
    except FileNotFoundError as exc:
      self.state.setText(str(exc))
      return
    self._changed()

  def _changed(self):
    self._update_state()
    self.preview.emit()

  # Save / revert -----------------------------------------------------------
  def save(self):
    if not self.dirty:
      return True
    warning = self.conflict_check(sorted(self.setup.dirty)) \
      if self.conflict_check else None
    if warning:
      r = QtWidgets.QMessageBox.question(self, 'Wheel placement', warning)
      if r != QtWidgets.QMessageBox.Yes:
        return False
    try:
      names = self.setup.save()
    except OSError as exc:
      QtWidgets.QMessageBox.warning(self, 'Wheel placement',
                                    f'Could not save: {exc}')
      return False
    self._update_state()
    self.state.setText('Saved ' + ', '.join(names) +
                       ' (originals kept once as .bak).')
    self.saved.emit()
    return True

  def revert(self):
    if self.setup is None:
      return
    self.set_folder(self.setup.data_dir)
    self.reverted.emit()

  def closeEvent(self, e):
    if self.dirty:
      r = QtWidgets.QMessageBox.question(
        self, 'Wheel placement', 'Save the wheel placement changes?',
        QtWidgets.QMessageBox.Save | QtWidgets.QMessageBox.Discard |
        QtWidgets.QMessageBox.Cancel)
      if r == QtWidgets.QMessageBox.Cancel or \
          (r == QtWidgets.QMessageBox.Save and not self.save()):
        e.ignore()
        return
      if r == QtWidgets.QMessageBox.Discard:
        self.revert()
    super().closeEvent(e)

  def reject(self):
    self.close()
