"""Editor preferences and a small, allowlisted snapshot for Rich Presence."""
import time

from PySide6 import QtCore as C, QtWidgets as W

from .. import discord_rpc as rpc


def _mode(editor):
  if editor.model is None:
    return 'Choosing a model'
  active = W.QApplication.activeWindow()
  # Never include window titles, selection labels, filenames or material names.
  # A top-level QDialog has a parent but is not a QWidget descendant.
  if active is not None and active.parentWidget() is editor:
    if type(active).__name__ == 'EffectsWindow':
      return {0: 'Editing lights', 1: 'Configuring CSP',
              2: 'Previewing animations'}.get(active.tabs.currentIndex(), 'Car tools')
    for window, mode in ((editor.data_window, 'Editing car data'),
                         (editor.driver_window, 'Positioning driver'),
                         (editor.wheel_window, 'Positioning wheels'),
                         (editor.car_window, 'Editing car structure')):
      if active is window:
        return mode
    if type(active).__name__ == 'Inspector':
      return 'Inspecting materials'
  if editor.props.currentWidget() is editor.mat_panel:
    return 'Editing materials'
  if editor.props.currentWidget() is editor.tex_panel:
    return 'Editing textures'
  if editor.showroom.body.isVisible():
    return {0: 'Previewing lights', 1: 'Previewing animations'}.get(
      editor.showroom.tabs.currentIndex(), 'Showroom')
  return 'Editing FBX' if editor.source_kind == 'fbx' else 'Editing KN5'


class Presence(C.QObject):
  def __init__(self, editor):
    super().__init__(editor)
    self.editor = editor
    self.client = None
    self.started = int(time.time())
    settings = editor.settings
    self.app_id = settings.value('discord/app_id', rpc.APPLICATION_ID, type=str)
    self.show_car = settings.value('discord/show_car', False, type=bool)
    self.timer = C.QTimer(self, interval=1000)
    self.timer.timeout.connect(self.refresh)
    W.QApplication.instance().aboutToQuit.connect(self.stop)
    if settings.value('discord/enabled', False, type=bool) and rpc.valid_id(self.app_id):
      self.start()

  def scene(self):
    editor = self.editor
    car = editor.car
    folder = car.work_dir if self.show_car and car and car.saved else None
    return rpc.Scene(_mode(editor), editor.env_box.currentText(), folder)

  def start(self):
    self.client = rpc.Client(self.app_id, self.scene(), self.started)
    self.timer.start()

  def stop(self):
    self.timer.stop()
    if self.client:
      self.client.close()
      self.client = None

  def refresh(self):
    if self.client:
      self.client.scene = self.scene()

  def configure(self, enabled, app_id, show_car):
    if not rpc.valid_id(app_id):
      raise ValueError('Invalid Discord Application ID')
    if not enabled or app_id != self.app_id:
      self.stop()
    self.app_id, self.show_car = app_id, show_car
    settings = self.editor.settings
    settings.setValue('discord/app_id', app_id)
    settings.setValue('discord/show_car', show_car)
    settings.setValue('discord/enabled', enabled)
    if enabled and not self.client:
      self.start()
    else:
      self.refresh()

  def open_settings(self):
    dialog = SettingsDialog(self)
    dialog.exec()
    dialog.deleteLater()


class SettingsDialog(W.QDialog):
  def __init__(self, presence):
    super().__init__(presence.editor)
    self.presence = presence
    self.setWindowTitle('Discord Rich Presence')
    self.setMinimumWidth(420)
    layout = W.QVBoxLayout(self)
    layout.setContentsMargins(18, 18, 18, 16)
    layout.setSpacing(12)
    self.enabled = W.QCheckBox('Show AC SDK activity on my Discord profile')
    self.enabled.setChecked(presence.client is not None)
    layout.addWidget(self.enabled)
    description = W.QLabel('Shares your editing mode, preview renderer and session time '
                           'through the Discord desktop app.')
    description.setWordWrap(True)
    layout.addWidget(description)
    self.car = W.QCheckBox('Include the saved car’s display name')
    self.car.setChecked(presence.show_car)
    self.car.setEnabled(self.enabled.isChecked())
    self.enabled.toggled.connect(self.car.setEnabled)
    self.car.setToolTip('Reads the name from ui_car.json. Local paths and filenames stay private.')
    layout.addWidget(self.car)
    form = W.QFormLayout()
    self.app_id = W.QLineEdit(presence.app_id)
    self.app_id.setPlaceholderText(rpc.APPLICATION_ID)
    self.app_id.setToolTip('Public Application ID only. Never enter a token or client secret.')
    form.addRow('Application ID', self.app_id)
    layout.addLayout(form)
    self.status = W.QLabel()
    self.status.setWordWrap(True)
    layout.addWidget(self.status)
    buttons = W.QDialogButtonBox(W.QDialogButtonBox.Apply | W.QDialogButtonBox.Close)
    self.apply = buttons.button(W.QDialogButtonBox.Apply)
    self.apply.clicked.connect(self.save)
    buttons.rejected.connect(self.reject)
    layout.addWidget(buttons)
    self.enabled.toggled.connect(self.update_status)
    self.car.toggled.connect(self.update_status)
    self.app_id.textChanged.connect(self.update_status)
    self.timer = C.QTimer(self, interval=500)
    self.timer.timeout.connect(self.update_status)
    self.timer.start()
    self.update_status()

  def values(self):
    return self.enabled.isChecked(), self.app_id.text().strip() or rpc.APPLICATION_ID, self.car.isChecked()

  def update_status(self):
    p = self.presence
    enabled, app_id, show = self.values()
    changed = (enabled, app_id, show) != (bool(p.client), p.app_id, p.show_car)
    valid = rpc.valid_id(app_id)
    self.apply.setEnabled(changed and valid)
    if not valid:
      text = 'Enter a numeric Application ID or clear the field for the AC SDK default.'
    elif changed:
      text = 'Apply to update your Discord activity.'
    else:
      text = p.client.status if p.client else 'Activity sharing is off.'
    self.status.setText(text)

  def save(self):
    self.presence.configure(*self.values())
    self.app_id.setText(self.presence.app_id)
    self.update_status()
