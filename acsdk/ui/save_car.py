"""Dialog: where to save the car mod folder."""

from __future__ import annotations

import os

from PySide6 import QtCore, QtWidgets
from PySide6.QtCore import Qt

from .. import carfolder, universal
from ..physics_presets import PROFILES


def physics_combo():
  combo = QtWidgets.QComboBox()
  combo.addItem('Keep base settings',None)
  for name,profile in PROFILES.items():
    combo.addItem(name,name)
    combo.setItemData(combo.count()-1,profile.description,Qt.ToolTipRole)
  combo.setToolTip('Tune handling before the wheel geometry and ride height are fitted.')
  return combo


class SaveCarDialog(QtWidgets.QDialog):
  def __init__(self, parent, project, settings, display_name=''):
    super().__init__(parent)
    self.setWindowTitle('Save car mod')
    self.setMinimumWidth(620)
    self.project = project
    self.settings = settings
    lay = QtWidgets.QVBoxLayout(self)
    form = QtWidgets.QFormLayout()
    form.setFieldGrowthPolicy(QtWidgets.QFormLayout.AllNonFixedFieldsGrow)

    ac = settings.value('ac_dir') or carfolder.find_ac_dir() or ''
    self.ac = QtWidgets.QLineEdit(ac)
    self.ac.setPlaceholderText('…/steamapps/common/assettocorsa')
    b_ac = QtWidgets.QPushButton('Browse…')
    b_ac.clicked.connect(self._pick_ac)
    row = QtWidgets.QHBoxLayout()
    row.addWidget(self.ac, 1)
    row.addWidget(b_ac)
    form.addRow('Game folder', row)

    self.cid = QtWidgets.QLineEdit(project.car_id)
    self.cid.setToolTip('Lower case letters, digits and underscores; this is '
                        'the folder name in content/cars.')
    form.addRow('Car folder name', self.cid)

    self.custom = None
    self.dest_label = QtWidgets.QLabel()
    self.dest_label.setWordWrap(True)
    self.dest_label.setTextInteractionFlags(Qt.TextSelectableByMouse)
    b_other = QtWidgets.QPushButton('Other location…')
    b_other.clicked.connect(self._pick_other)
    row = QtWidgets.QHBoxLayout()
    row.addWidget(self.dest_label, 1)
    row.addWidget(b_other)
    form.addRow('Save to', row)

    self.model_file = QtWidgets.QLineEdit()
    form.addRow('Model file', self.model_file)

    self.name = QtWidgets.QLineEdit(display_name)
    self.brand = QtWidgets.QLineEdit()
    form.addRow('Name in game', self.name)
    form.addRow('Brand', self.brand)

    self.use_donor = QtWidgets.QCheckBox('Build the car base (physics, '
                                         'collider, shadows), fitted to this '
                                         'model')
    self.donor = QtWidgets.QLineEdit('')
    self._new_target = None
    self.donor.setPlaceholderText('Empty: universal clean base. Or a car '
                                  'folder (data/ or data.acd)')
    b_donor = QtWidgets.QPushButton('Browse…')
    b_donor.clicked.connect(self._pick_donor)
    drow = QtWidgets.QHBoxLayout()
    drow.addWidget(self.donor, 1)
    drow.addWidget(b_donor)
    form.addRow('', self.use_donor)
    form.addRow('Donor car', drow)
    self.physics = physics_combo()
    form.addRow('Physics preset', self.physics)
    lay.addLayout(form)

    self.note = QtWidgets.QLabel()
    self.note.setWordWrap(True)
    self.note.setStyleSheet('color: palette(placeholder-text);')
    lay.addWidget(self.note)
    bb = QtWidgets.QDialogButtonBox(QtWidgets.QDialogButtonBox.Save |
                                    QtWidgets.QDialogButtonBox.Cancel)
    bb.accepted.connect(self._accept)
    bb.rejected.connect(self.reject)
    lay.addWidget(bb)
    for w in (self.ac, self.cid):
      w.textChanged.connect(self._update)
    self.use_donor.toggled.connect(self._update)
    self._update()

  def destination(self):
    if self.custom:
      return self.custom
    ac = self.ac.text().strip()
    cid = carfolder.car_id(self.cid.text())
    if carfolder.is_ac_dir(ac):
      return os.path.join(carfolder.cars_dir(ac), cid)
    return os.path.join(os.path.expanduser('~'), 'ac-sdk cars', cid)

  def _update(self, *_):
    dest = self.destination()
    self.dest_label.setText(dest)
    exists = not universal.is_new(dest)
    if self._new_target != (not exists):
      self._new_target = not exists
      with QtCore.QSignalBlocker(self.use_donor):
        self.use_donor.setChecked(self._new_target)
    self.physics.setEnabled(self.use_donor.isChecked())
    existing_model = carfolder.lods_model(dest) if exists else None
    if not self.model_file.isModified():
      self.model_file.setText(existing_model or
                              f'{carfolder.car_id(self.cid.text())}.kn5')
    notes = []
    if not carfolder.is_ac_dir(self.ac.text().strip()) and not self.custom:
      notes.append('Assetto Corsa was not found; pick the game folder, or the '
                   'mod will be saved in your home folder.')
    if exists and self.use_donor.isChecked():
      notes.append('Building the base replaces existing physics. The old data folder is backed up.')
    elif exists:
      notes.append('This car folder already exists: the model is written '
                   'into it (the old .kn5 is kept as .kn5.bak), lods.ini is '
                   'pointed at it, and its physics, UI and skins are kept.')
    else:
      notes.append('Leave Donor car empty for automatic wheel repair, '
                   'fitted physics, cameras, collider and reference sound.')
    if not self.use_donor.isChecked() and not exists:
      notes.append('⚠ Without a base the game crashes when loading the car '
                   '(no physics). Tick "Build the car base" (empty donor = '
                   'clean base).')
    self.note.setText('\n'.join(notes))

  def _pick_ac(self):
    d = QtWidgets.QFileDialog.getExistingDirectory(
      self, 'Assetto Corsa folder', self.ac.text())
    if d:
      self.ac.setText(d)

  def _pick_other(self):
    d = QtWidgets.QFileDialog.getExistingDirectory(
      self, 'Car folder', os.path.dirname(self.destination()))
    if d:
      self.custom = d
      self.cid.setText(os.path.basename(d))
      self._update()

  def _pick_donor(self):
    start = self.donor.text() or carfolder.cars_dir(self.ac.text().strip()) or ''
    d = QtWidgets.QFileDialog.getExistingDirectory(self, 'Donor car', start)
    if d:
      self.donor.setText(d)
      self.use_donor.setChecked(True)

  def _accept(self):
    if self.use_donor.isChecked():
      d = self.donor.text().strip()
      has_acd = os.path.isdir(d) and any(
        f.lower().startswith('data') and f.lower().endswith('.acd')
        for f in os.listdir(d))
      if d and not (os.path.isdir(os.path.join(d, 'data')) or has_acd):
        QtWidgets.QMessageBox.warning(
          self, 'Donor car', 'Pick a car folder with a data folder or a '
          'data.acd file.')
        return
      self.settings.setValue('last_donor', d)
    if carfolder.is_ac_dir(self.ac.text().strip()):
      self.settings.setValue('ac_dir', self.ac.text().strip())
    mf = self.model_file.text().strip()
    if not mf.lower().endswith('.kn5'):
      mf += '.kn5'
    self.model_file.setText(mf)
    self.accept()

  def options(self):
    return {
      'dest': self.destination(),
      'model_file': self.model_file.text().strip(),
      'name': self.name.text().strip(),
      'brand': self.brand.text().strip(),
      'donor': self.donor.text().strip() if self.use_donor.isChecked() else None,
      'preset': self.physics.currentData() if self.use_donor.isChecked() else None,
    }
