"""Material presets and per-mesh inspection, integrated with editor history."""
from dataclasses import dataclass
from PySide6 import QtGui, QtWidgets as W
from PySide6.QtCore import Qt
from .. import effects, inspection as ins
from ..cardata import CarData
from . import history


@dataclass
class LampEdit:
  path: object
  disk: bytes
  current: bytes

  def check(self, editor):
    if (editor.showroom.folder != self.path.parent.parent
        or CarData(self.path.parent.parent).packed
        or self.path.is_symlink() or effects.read(self.path) != self.disk):
      raise ValueError('Lamp file or car changed. Undo the lamp edit and reopen the car.')
    if editor._wheel_conflict(['lights.ini']):
      raise ValueError('Resolve the unsaved lights.ini changes in Car data first.')

  def save(self):
    effects.save(self.path, self.current, self.disk)
    self.disk = self.current


def lamp_bytes(editor, folder):
  buf = editor.lamp_edit
  if buf and buf.path == folder / 'data/lights.ini' and buf.current != buf.disk:
    return buf.current
  return CarData(folder).read('lights.ini')


def stage(editor, raw, row):
  path = editor.showroom.folder / 'data/lights.ini'
  buf = editor.lamp_edit
  if not buf or buf.path != path or buf.current != raw:
    buf = LampEdit(path, raw, raw)
  buf.check(editor)
  new = ins.red(raw, row)

  def restore(delta, forward):
    editor.lamp_edit = buf
    buf.current = new if forward else raw
    editor.showroom.reload()

  restore([], True)
  editor.undo_stack.push(history.Edit('rear lamp colour', [(buf,'current',raw,new)], restore))


def change(editor, label, operation):
  before = history.snapshot(editor.model)
  try:
    operation()
  except Exception:
    editor._restore_edit(list(history.changes(before, history.snapshot(editor.model))), False)
    raise
  delta = list(history.changes(before, history.snapshot(editor.model)))
  if delta:
    editor._restore_edit(delta, True)
    editor.undo_stack.push(history.Edit(label, delta, editor._restore_edit))


HELP = {
  'insert': 'For solid parts behind glass only. Switch this mesh to Opaque, keep its texture and shader. Check skin alpha first.',
  'clear': 'Replace diffuse with clear RGBA (44, 54, 62, 22). Original bitmap remains in Textures.',
  'fresnel': ('Reduce fresnelC to 0.06 on this mesh only. Keeps the texture, alpha, ambient light '
              'and edge reflection limit. Estimate uses the embedded texture.'),
  'glare': 'Limit reflection and ambient brightness. Keeps the diffuse texture.',
  'flag': 'Set mesh Transparent to match Alpha blend. Keep intentional special passes as-is.',
  'unlight': 'Zero constant ksEmissive. Keep intentional displays and running lights as-is.',
  'red': 'Change this lights.ini entry to red on Ctrl+S with backup. Check plate and reverse lights first.',
  '': 'Review manually. Packed data, overrides and ambiguous sections are read-only.',
}


class MaterialPresets(W.QPushButton):
  """Apply a recipe to the material shown in Properties, including new materials."""
  def __init__(self, editor):
    super().__init__('Material presets')
    self.editor = editor
    self.setToolTip('Apply to all meshes using this material. Ctrl+Z to undo.')
    menu = W.QMenu(self)
    self.setMenu(menu)
    group = None
    for name, spec in ins.PRESETS.items():
      category = 'Glass and lenses' if spec.glass else 'Lights' if 'LED' in name else 'Surfaces'
      if category != group:
        group = category
        menu.addSection(group)
      chip = QtGui.QPixmap(16,16)
      chip.fill(QtGui.QColor(*spec.rgba[:3]))
      action = menu.addAction(QtGui.QIcon(chip), name)
      action.triggered.connect(lambda checked=False, key=name: self.apply(key))
    menu.addSeparator()
    self.replace = menu.addAction('Replace custom diffuse with preset colour')
    self.replace.setCheckable(True)
    self.replace.setStatusTip('Keep the original bitmap in Textures. Solid SDK colours always follow the preset.')

  def apply(self, name):
    e = self.editor
    e.mat_panel._commit_opacity()
    mat = e.mat_panel.material
    if not e.model or mat is None or e.props.currentWidget() is not e.mat_panel:
      return
    meshes = [n for n,_,_ in e.model.meshes() if 0 <= n.material < len(e.model.materials)
              and e.model.materials[n.material] is mat]
    replace = self.replace.isChecked()
    try:
      change(e, name, lambda: ins.apply_material(e.model,mat,meshes,name,replace))
    except (ValueError, OSError) as exc:
      W.QMessageBox.warning(e, 'Material presets', str(exc))
      return
    e.statusBar().showMessage(f'{name} applied to {mat.name} · Ctrl+Z to undo', 4000)


class Inspector(W.QDialog):
  def __init__(self, editor):
    super().__init__(editor)
    self.e = editor
    self.setWindowTitle('Material presets and inspectors')
    self.resize(860, 565)
    model = editor.model
    material = editor.props.currentWidget() is editor.mat_panel
    if material:
      self.targets = [n for n, _, _ in model.meshes() if 0 <= n.material < len(model.materials)
                      and model.materials[n.material] is editor.mat_panel.material]
    else:
      selected = {id(n) for root in editor._selected_nodes() for n, _, _ in root.walk()}
      self.targets = [n for n, _, _ in model.meshes() if id(n) in selected
                      and 0 <= n.material < len(model.materials)]
    self.ids = {id(n) for n in self.targets}
    layout = W.QVBoxLayout(self)
    box = W.QGroupBox('Material preset')
    layout.addWidget(box)
    top = W.QGridLayout(box)
    self.scope = W.QLabel()
    self.scope.setTextFormat(Qt.PlainText)
    self.scope.setWordWrap(True)
    top.addWidget(self.scope, 0, 0, 1, 3)
    self.presets = W.QComboBox()
    self.presets.addItems(list(ins.PRESETS))
    self.replace = W.QCheckBox('Replace custom diffuse with preset colour')
    self.replace.setToolTip('Keeps the original bitmap in Textures. Solid SDK colours always follow the preset.')
    self.apply = W.QPushButton('Apply preset')
    self.apply.clicked.connect(self.preset)
    for i, widget in enumerate((self.presets, self.replace, self.apply)):
      top.addWidget(widget, 1, i)
    self.note = W.QLabel()
    self.note.setWordWrap(True)
    top.addWidget(self.note, 2, 0, 1, 3)
    self.presets.currentTextChanged.connect(self.update_note)
    self.replace.toggled.connect(self.update_note)
    folder = editor.showroom.folder
    self.raw, config, packed = None, '', False
    status = 'No lights.ini'
    if folder and (editor.source_kind == 'kn5' or (editor.car and editor.car.saved)):
      try:
        data = CarData(folder)
        packed = data.packed
        self.raw = lamp_bytes(editor, folder)
        config = effects.decode(effects.read(folder / 'extension/ext_config.ini'))[0]
        if self.raw:
          status = 'data.acd (read only)' if packed else 'data/lights.ini'
        if data.error:
          status = 'Cannot read data.acd'
      except OSError:
        status = 'Lamp files unavailable'
        packed = True
    self.rows = ins.scan(model, self.raw, config, packed)
    filters = W.QHBoxLayout()
    layout.addLayout(filters)
    self.category = W.QComboBox()
    self.category.addItems(['All inspectors','Glass','Transparency','Lights'])
    self.only = W.QCheckBox('Selection only')
    self.only.setEnabled(bool(self.ids))
    self.search = W.QLineEdit()
    self.search.setPlaceholderText('Find mesh or material')
    self.count = W.QLabel()
    for widget in (self.category, self.only, self.search, self.count, W.QLabel(status)):
      filters.addWidget(widget)
    self.table = W.QTreeWidget()
    self.table.setRootIsDecorated(False)
    self.table.setHeaderLabels(['Inspector','Mesh','Material','Review'])
    self.table.setSelectionMode(W.QAbstractItemView.SingleSelection)
    for i, width in enumerate((108,165,148)):
      self.table.setColumnWidth(i, width)
    layout.addWidget(self.table)
    self.detail = W.QLabel()
    self.detail.setWordWrap(True)
    self.detail.setTextFormat(Qt.PlainText)
    self.detail.setMinimumHeight(44)
    layout.addWidget(self.detail)
    actions = W.QHBoxLayout()
    layout.addLayout(actions)
    actions.addWidget(W.QLabel('One edit per action. Ctrl+Z to undo, Ctrl+S to save.'))
    actions.addStretch()
    self.locate = W.QPushButton('Show mesh')
    self.locate.clicked.connect(self.show_mesh)
    self.fix = W.QPushButton('Fix selected')
    self.fix.clicked.connect(self.repair)
    close = W.QPushButton('Close')
    close.clicked.connect(self.reject)
    for b in (self.apply, self.locate, self.fix, close):
      b.setAutoDefault(False)
      if b is not self.apply:
        actions.addWidget(b)
    self.table.currentItemChanged.connect(self.update_note)
    self.category.currentIndexChanged.connect(self.populate)
    self.only.toggled.connect(self.populate)
    self.search.textChanged.connect(self.populate)
    self.populate()

  def populate(self):
    self.table.clear()
    for i, r in enumerate(self.rows):
      if self.category.currentIndex() and r.group != self.category.currentText():
        continue
      if self.only.isChecked() and id(r.mesh) not in self.ids:
        continue
      idx = r.mesh.material
      mats = self.e.model.materials
      name = mats[idx].name if 0 <= idx < len(mats) else ''
      if self.search.text().casefold() not in (r.mesh.name+' '+name).casefold():
        continue
      it = W.QTreeWidgetItem([r.group, r.mesh.name, name, r.message])
      it.setData(0, Qt.UserRole, i)
      for col in (1,2,3):
        it.setToolTip(col, it.text(col))
      self.table.addTopLevelItem(it)
    self.count.setText(f'{self.table.topLevelItemCount()} findings')
    self.update_note()

  def current(self):
    it = self.table.currentItem()
    return self.rows[it.data(0, Qt.UserRole)] if it else None

  def update_note(self):
    r = self.current()
    self.locate.setEnabled(bool(r))
    self.fix.setEnabled(bool(r and r.action))
    self.detail.setText(r.mesh.name+' / '+r.message+'\n'+HELP[r.action] if r else
                        'Select a finding to see the proposed fix. Shared materials are split for single-mesh fixes.')
    self.chosen = self.targets or ([r.mesh] if r else [])
    self.apply.setEnabled(bool(self.chosen))
    scope = 'All users of material' if self.targets and self.e.props.currentWidget() is self.e.mat_panel else (
        'Scene selection' if self.targets else 'Selected finding')
    self.scope.setText(f'{scope} ({len(self.chosen)})  '
                       + ', '.join(n.name for n in self.chosen[:3])
                       + (' ...' if len(self.chosen)>3 else '') if self.chosen else
                       'Select a mesh or material in the editor, or choose a finding below.')
    name = self.presets.currentText()
    spec = ins.PRESETS[name]
    self.note.setText(('Alpha blend. ' if spec.glass else 'Opaque. ')
                      + ('Replacing diffuse. ' if self.replace.isChecked() else
                         'Keeping bitmaps (alpha required). ' if spec.glass else 'Keeping bitmaps. ')
                      + f'Solid RGBA {spec.rgba}. Constant emission off. '
                      + ('Assign switching in Lights, CSP and animations.' if 'LED' in name else
                         'Original bitmaps stay in Textures.'))

  def show_mesh(self):
    self.e._viewport_clicked(self.current().mesh)
    self.accept()

  def preset(self):
    name = self.presets.currentText()
    self.run_edit(lambda: change(self.e, name, lambda: ins.apply(
        self.e.model, self.chosen, name, self.replace.isChecked())))

  def repair(self):
    row = self.current()
    if row.action == 'red':
      self.run_edit(lambda: stage(self.e, self.raw, row))
    else:
      self.run_edit(lambda: change(self.e, 'fix '+row.group, lambda: ins.fix(self.e.model, row)))

  def run_edit(self, operation):
    try:
      operation()
    except (ValueError, OSError) as exc:
      W.QMessageBox.warning(self, 'Inspector', str(exc))
      return
    self.accept()
