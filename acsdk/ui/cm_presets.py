"""A compact, nested showroom selector next to the skin selector."""
from PySide6 import QtCore, QtWidgets
from PySide6.QtCore import Qt

from .. import cm_presets


class PresetButton(QtWidgets.QComboBox):
  def __init__(self, editor):
    super().__init__(editor)
    self.editor = editor
    self.key = ''
    self.setAccessibleName('Custom Showroom preset')
    self.setFixedWidth(201)
    self.addItem('')
    self._menu = QtWidgets.QMenu(self)
    self._menu.setToolTipsVisible(True)
    self._menu.setMinimumWidth(self.width())
    self._menu.aboutToShow.connect(self.populate)
    self._menu.aboutToHide.connect(self.hidePopup)
    self.display(cm_presets.STUDIO)

  def showPopup(self):
    self._menu.popup(self.mapToGlobal(QtCore.QPoint(0, self.height())))

  def display(self, item):
    self.key = item.key
    self.setItemText(0, self.fontMetrics().elidedText(item.label, Qt.ElideMiddle, self.width()-30))
    self.setToolTip('Custom Showroom preset\n' + item.label)

  def catalog(self):
    try:
      return cm_presets.discover(self.editor._ac_dir())
    except OSError as exc:
      self.editor.statusBar().showMessage(f'Cannot read showroom presets. {exc}', 10000)
      return {'': cm_presets.STUDIO}

  def populate(self):
    root = self._menu
    for action in root.actions():
      if action.menu():
        action.menu().deleteLater()
    root.clear()
    menus = {(): root}
    def group(parts):
      if parts not in menus:
        menu = group(parts[:-1]).addMenu(parts[-1].replace('&', '&&'))
        menu.setToolTipsVisible(True)
        menus[parts] = menu
      return menus[parts]
    items = self.catalog()
    def add(item):
      action = group(item.group).addAction(item.name.replace('&', '&&'))
      action.setData(item.key)
      action.setCheckable(self.key == item.key)
      action.setChecked(self.key == item.key)
      action.setEnabled(not item.error)
      action.setToolTip(item.error or item.label)
      action.triggered.connect(lambda checked=False: self.choose(item))
    for parts in sorted({p.group for p in items.values() if p.group}):
      group(parts)
    for item in sorted(items.values(), key=lambda p: p.name.casefold()):
      if item.key:
        add(item)
    if len(items) > 1:
      root.addSeparator()
    add(cm_presets.STUDIO)

  def restore(self):
    key = self.editor.settings.value('custom_showroom_preset', '')
    self.display(cm_presets.STUDIO)
    if key:
      item = self.catalog().get(key)
      if item:
        self.choose(item, remember=False)

  def choose(self, item, remember=True):
    bridge = self.editor.view.custom_showroom
    if not bridge:
      return
    try:
      payload = item.payload()
    except Exception as exc:
      self.editor.statusBar().showMessage(f'Cannot load {item.name}. {exc}', 10000)
      return
    self.display(item)
    if remember:
      self.editor.settings.setValue('custom_showroom_preset', self.key)
    bridge.set_preset(payload if self.key else None)
