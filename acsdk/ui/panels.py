"""Property panels: node, material and texture editors."""

from __future__ import annotations

from dataclasses import replace

import numpy as np
from PySide6 import QtCore, QtGui, QtWidgets
from PySide6.QtCore import Qt

from .. import convert, kn5, pbr, shaders
from ..viewer import decode_texture


def _form():
  f = QtWidgets.QFormLayout()
  f.setLabelAlignment(Qt.AlignRight)
  f.setFieldGrowthPolicy(QtWidgets.QFormLayout.AllNonFixedFieldsGrow)
  return f


def _title(text):
  lbl = QtWidgets.QLabel(text)
  f = lbl.font()
  f.setPointSizeF(f.pointSizeF() * 1.25)
  f.setBold(True)
  lbl.setFont(f)
  lbl.setWordWrap(True)
  return lbl


def _muted(text=''):
  lbl = QtWidgets.QLabel(text)
  lbl.setWordWrap(True)
  lbl.setStyleSheet('color: palette(placeholder-text);')
  return lbl


def _spin(lo, hi, decimals=3, step=1.0):
  s = QtWidgets.QDoubleSpinBox()
  s.setRange(lo, hi)
  s.setDecimals(decimals)
  s.setSingleStep(step)
  s.setKeyboardTracking(False)
  return s


class NodePanel(QtWidgets.QWidget):
  """Edits a kn5.Node. Emits `changed(kind)` with 'name', 'flags' or
  'material'; `edit_material(index)` asks to open a material."""

  changed = QtCore.Signal(str)
  edit_material = QtCore.Signal(int)

  def __init__(self):
    super().__init__()
    self.node = None
    self.model = None
    self._loading = False
    lay = QtWidgets.QVBoxLayout(self)
    self.title = _title('')
    self.kind = _muted()
    lay.addWidget(self.title)
    lay.addWidget(self.kind)

    f = _form()
    self.name = QtWidgets.QLineEdit()
    self.name.editingFinished.connect(self._name_changed)
    self.active = QtWidgets.QCheckBox('Active')
    self.active.toggled.connect(self._flags_changed)
    f.addRow('Name', self.name)
    f.addRow('', self.active)
    lay.addLayout(f)

    self.mesh_box = QtWidgets.QGroupBox('Mesh')
    mf = _form()
    self.cast = QtWidgets.QCheckBox('Cast shadows')
    self.visible = QtWidgets.QCheckBox('Visible')
    self.transparent = QtWidgets.QCheckBox('Transparent (sorted, drawn last)')
    self.renderable = QtWidgets.QCheckBox('Renderable')
    for cb in (self.cast, self.visible, self.transparent, self.renderable):
      cb.toggled.connect(self._flags_changed)
    self.layer = QtWidgets.QSpinBox()
    self.layer.setRange(0, 1 << 30)
    self.layer.valueChanged.connect(self._flags_changed)
    self.lod_in = _spin(0, 1e6, 1, 10)
    self.lod_out = _spin(0, 1e6, 1, 10)
    self.lod_in.valueChanged.connect(self._flags_changed)
    self.lod_out.valueChanged.connect(self._flags_changed)
    self.lod_in.setToolTip('Distance (m) from which the mesh is drawn.')
    self.lod_out.setToolTip('Distance (m) after which the mesh is hidden. '
                            '0 = always drawn.')
    mat_row = QtWidgets.QHBoxLayout()
    self.material = SearchCombo()
    self.material.currentIndexChanged.connect(self._material_changed)
    self.mat_btn = QtWidgets.QPushButton('Edit')
    self.mat_btn.clicked.connect(
      lambda: self.edit_material.emit(self.material.currentIndex()))
    mat_row.addWidget(self.material, 1)
    mat_row.addWidget(self.mat_btn)
    mf.addRow('Material', mat_row)
    mf.addRow('', self.cast)
    mf.addRow('', self.visible)
    mf.addRow('', self.transparent)
    mf.addRow('', self.renderable)
    mf.addRow('Layer', self.layer)
    mf.addRow('LOD in', self.lod_in)
    mf.addRow('LOD out', self.lod_out)
    self.mesh_info = _muted()
    mf.addRow('', self.mesh_info)
    self.mesh_box.setLayout(mf)
    lay.addWidget(self.mesh_box)

    self.xform_box = QtWidgets.QGroupBox('Transform')
    xf = _form()
    self.position = _muted()
    self.children_info = _muted()
    xf.addRow('Position', self.position)
    xf.addRow('Children', self.children_info)
    self.xform_box.setLayout(xf)
    lay.addWidget(self.xform_box)
    lay.addStretch(1)

  def show_node(self, node, model):
    self._loading = True
    self.node = node
    self.model = model
    self.title.setText(node.name)
    kinds = {kn5.NODE: 'Node', kn5.MESH: 'Mesh',
             kn5.SKINNED_MESH: 'Skinned mesh'}
    self.kind.setText(kinds.get(node.kind, '?'))
    self.name.setText(node.name)
    self.active.setChecked(node.active)
    self.mesh_box.setVisible(node.is_mesh)
    self.xform_box.setVisible(node.kind == kn5.NODE)
    if node.is_mesh:
      self.material.clear()
      for i, m in enumerate(model.materials):
        self.material.addItem(f'{m.name}  ({m.shader})', i)
      self.material.setCurrentIndex(node.material)
      self.cast.setChecked(node.cast_shadows)
      self.visible.setChecked(node.visible)
      self.transparent.setChecked(node.transparent)
      self.renderable.setChecked(node.renderable)
      self.layer.setValue(node.layer)
      self.lod_in.setValue(node.lod_in)
      self.lod_out.setValue(node.lod_out)
      nv = len(node.vertices) if node.vertices is not None else 0
      nt = len(node.indices) // 3 if node.indices is not None else 0
      warn = '  ⚠ over the 65535 limit' if nv > kn5.MAX_VERTICES else ''
      self.mesh_info.setText(f'{nv:,} vertices · {nt:,} triangles{warn}')
    else:
      m = node.matrix if node.matrix is not None else np.identity(4)
      t = m[3, :3]
      self.position.setText(f'{t[0]:.3f}, {t[1]:.3f}, {t[2]:.3f}')
      self.children_info.setText(str(len(node.children)))
    self._loading = False

  def _name_changed(self):
    if self._loading or not self.node:
      return
    new = self.name.text().strip()
    if new and new != self.node.name:
      self.node.name = new
      self.title.setText(new)
      self.changed.emit('name')

  def _flags_changed(self, *_):
    if self._loading or not self.node:
      return
    n = self.node
    n.active = self.active.isChecked()
    if n.is_mesh:
      n.cast_shadows = self.cast.isChecked()
      n.visible = self.visible.isChecked()
      n.transparent = self.transparent.isChecked()
      n.renderable = self.renderable.isChecked()
      n.layer = self.layer.value()
      n.lod_in = self.lod_in.value()
      n.lod_out = self.lod_out.value()
    self.changed.emit('flags')

  def _material_changed(self, idx):
    if self._loading or not self.node or idx < 0:
      return
    self.node.material = idx
    self.changed.emit('material')


def _property_value(column, text):
  """Return a finite KN5 scalar or colour. Ignore incomplete edits."""
  try:
    if column == 1:
      values = [float(text.replace(',', '.'))]
    else:
      values = [float(x) for x in text.replace(';', ',').split(',')]
      if len(values) != 3:
        return None
    if all(abs(x) <= float(np.finfo(np.float32).max) for x in values):
      return values[0] if column == 1 else tuple(values)
  except ValueError:
    pass
  return None


# Suggested slider spans, not limits on values entered by keyboard.
_SLIDER_MAX = {
  'ksSpecularEXP': 200, 'sunSpecularEXP': 1000, 'sunSpecular': 10,
  'detailUVMultiplier': 20, 'fresnelEXP': 10, 'ksSpecular': 4,
  'ksAmbient': 2, 'ksDiffuse': 2, 'ksEmissive': 10,
  'diffuseMult': 20, 'normalMult': 20, 'detailScale': 20,
}
_SWITCHES = {'isAdditive', 'useDetail', 'nmObjectSpace'}


class PropertyTable(QtWidgets.QTableWidget):
  """Relative sliders. A short click selects, double-click edits exact text."""
  preview = QtCore.Signal(int, int, str)
  finished = QtCore.Signal()

  def __init__(self):
    super().__init__(0, 4)
    self._drag = None
    self.setMouseTracking(True)
    self.setEditTriggers(QtWidgets.QAbstractItemView.DoubleClicked |
                         QtWidgets.QAbstractItemView.EditKeyPressed |
                         QtWidgets.QAbstractItemView.AnyKeyPressed)

  def span(self, row):
    if self._drag and self._drag['row'] == row:
      return self._drag['span']
    name = self.item(row, 0).text()
    value = _property_value(1, self.item(row, 1).text()) or 0.0
    high = max(_SLIDER_MAX.get(name, 1), abs(value))
    return (-high if value < 0 else 0, high)

  def mousePressEvent(self, event):
    super().mousePressEvent(event)
    index = self.indexAt(event.position().toPoint())
    if event.button() != Qt.LeftButton or index.column() != 1:
      return
    row = index.row()
    value = _property_value(1, index.data()) or 0.0
    self._drag = dict(row=row, span=self.span(row), value=value,
                      x=event.position().x(), text=None)

  def mouseMoveEvent(self, event):
    drag = self._drag
    if not drag:
      index = self.indexAt(event.position().toPoint())
      self.viewport().setCursor(Qt.SizeHorCursor if index.column() == 1 else Qt.ArrowCursor)
      return super().mouseMoveEvent(event)
    dx = event.position().x() - drag['x']
    if not dx or (drag['text'] is None and abs(dx) < 3):
      return
    drag['x'] = event.position().x()
    lo, hi = drag['span']
    speed = 0.1 if event.modifiers() & Qt.ShiftModifier else 1.0
    delta = dx * speed * (hi - lo) / max(1, self.columnWidth(1) - 16)
    drag['value'] = min(hi, max(lo, drag['value'] + delta))
    row = drag['row']
    value = drag['value']
    if self.item(row, 0).text() in _SWITCHES:
      value = int(value >= 0.5)
    drag['text'] = f'{value:.6g}'
    self.preview.emit(row, 1, drag['text'])
    self.viewport().update(self.visualItemRect(self.item(row, 1)))

  def end_drag(self, commit=False):
    drag, self._drag = self._drag, None
    if drag and drag['text'] is not None:
      if commit:
        self.item(drag['row'], 1).setText(drag['text'])
      self.finished.emit()
      self.viewport().update()

  def mouseReleaseEvent(self, event):
    if event.button() == Qt.LeftButton:
      self.end_drag(commit=True)
    super().mouseReleaseEvent(event)

  def keyPressEvent(self, event):
    if self._drag and event.key() == Qt.Key_Escape:
      self.end_drag()
      return
    super().keyPressEvent(event)

  def focusOutEvent(self, event):
    self.end_drag()
    super().focusOutEvent(event)


class PropertyDelegate(QtWidgets.QStyledItemDelegate):
  """Preview a temporary property without committing partial input."""
  preview = QtCore.Signal(int, int, str)
  finished = QtCore.Signal()

  def paint(self, painter, option, index):
    if index.column() != 1:
      return super().paint(painter, option, index)
    table = self.parent()
    drag = table._drag
    active = drag and drag['row'] == index.row()
    opt = QtWidgets.QStyleOptionViewItem(option)
    self.initStyleOption(opt, index)
    if active and drag['text'] is not None:
      opt.text = drag['text']
    lo, hi = table.span(index.row())
    ratio = ((_property_value(1, opt.text) or 0.0) - lo) / (hi - lo)
    rect = opt.rect
    opt.displayAlignment = Qt.AlignHCenter | Qt.AlignTop
    table.style().drawControl(QtWidgets.QStyle.CE_ItemViewItem, opt, painter, table)
    painter.save()
    painter.setRenderHint(QtGui.QPainter.Antialiasing)
    left, right, y = rect.left() + 8, rect.right() - 8, rect.bottom() - 5
    x = round(left + ratio * (right - left))
    color = opt.palette.highlightedText().color() if opt.state & (
      QtWidgets.QStyle.State_Selected) else opt.palette.highlight().color()
    track = QtGui.QColor(color if opt.state & QtWidgets.QStyle.State_Selected else opt.palette.text().color())
    track.setAlpha(85)
    painter.setPen(QtGui.QPen(track, 2))
    painter.drawLine(left, y, right, y)
    painter.setPen(QtGui.QPen(color, 2))
    painter.drawLine(left, y, x, y)
    painter.setBrush(color)
    painter.drawEllipse(QtCore.QPoint(x, y), 3, 3)
    painter.restore()

  def createEditor(self, parent, option, index):
    editor = QtWidgets.QLineEdit(parent)
    row, col = index.row(), index.column()
    editor.textEdited.connect(lambda text: self.preview.emit(row, col, text))
    return editor

  def destroyEditor(self, editor, index):
    self.finished.emit()
    super().destroyEditor(editor, index)


def add_opacity_slider(dialog):
  """An Opacity 0-100 % slider under QColorDialog's own colour controls,
  kept in step with its Alpha channel (0-255) box."""
  row = QtWidgets.QWidget(dialog)
  lay = QtWidgets.QHBoxLayout(row)
  lay.setContentsMargins(0, 4, 0, 4)
  label = QtWidgets.QLabel('Opacity')
  slider = QtWidgets.QSlider(Qt.Horizontal)
  slider.setRange(0, 100)
  value = QtWidgets.QLabel()
  value.setMinimumWidth(48)
  lay.addWidget(label)
  lay.addWidget(slider, 1)
  lay.addWidget(value)
  row.setToolTip('Alpha channel in percent. For glass: how much of what is '
                 'behind is hidden.')
  busy = {'on': False}

  def show(colour):
    pct = round(colour.alpha() / 2.55)
    value.setText(f'{pct} %')
    if not busy['on']:
      with QtCore.QSignalBlocker(slider):
        slider.setValue(pct)

  def moved(pct):
    c = QtGui.QColor(dialog.currentColor())
    c.setAlpha(round(pct * 2.55))
    busy['on'] = True
    try:
      dialog.setCurrentColor(c)
    finally:
      busy['on'] = False
    value.setText(f'{pct} %')
  slider.valueChanged.connect(moved)
  dialog.currentColorChanged.connect(show)
  show(dialog.currentColor())
  main = dialog.layout()
  if main is not None:
    main.insertWidget(max(main.count() - 1, 0), row)
  return slider


class SearchCombo(QtWidgets.QComboBox):
  """A combo box whose list opens with a search field on top: type any part
  of a name (any case) to filter, Enter or a click picks, Esc closes.
  Typing while the closed box has focus opens the list with that text.
  Signals are the usual ones (`activated`, `currentIndexChanged`)."""

  def __init__(self, parent=None):
    super().__init__(parent)
    self._popup = None

  def showPopup(self):
    self._open('')

  def keyPressEvent(self, event):
    text = event.text()
    if text and text.isprintable() and not event.modifiers() & (
        Qt.ControlModifier | Qt.AltModifier):
      self._open(text)
      return
    super().keyPressEvent(event)

  def _open(self, text):
    if self.count() == 0:
      return
    popup = _SearchPopup(self)
    self._popup = popup
    popup.search.setText(text)
    popup.open_below(self)

  def _pick(self, row):
    if row < 0:
      return
    if row != self.currentIndex():
      self.setCurrentIndex(row)
    self.activated.emit(row)


class _SearchPopup(QtWidgets.QFrame):
  def __init__(self, combo):
    super().__init__(combo, Qt.Popup)
    self.combo = combo
    self.setFrameShape(QtWidgets.QFrame.StyledPanel)
    lay = QtWidgets.QVBoxLayout(self)
    lay.setContentsMargins(4, 4, 4, 4)
    lay.setSpacing(4)
    self.search = QtWidgets.QLineEdit()
    self.search.setPlaceholderText('Search…')
    self.search.setClearButtonEnabled(True)
    self.proxy = QtCore.QSortFilterProxyModel(self)
    self.proxy.setSourceModel(combo.model())
    self.proxy.setFilterCaseSensitivity(Qt.CaseInsensitive)
    self.proxy.setFilterKeyColumn(combo.modelColumn())
    self.list = QtWidgets.QListView()
    self.list.setModel(self.proxy)
    self.list.setUniformItemSizes(True)
    self.list.setEditTriggers(QtWidgets.QAbstractItemView.NoEditTriggers)
    self.empty = QtWidgets.QLabel('Nothing found')
    self.empty.setAlignment(Qt.AlignCenter)
    self.empty.hide()
    lay.addWidget(self.search)
    lay.addWidget(self.list, 1)
    lay.addWidget(self.empty)
    self.search.textChanged.connect(self._filter)
    self.search.installEventFilter(self)
    self.list.clicked.connect(self._accept_index)
    self.list.activated.connect(self._accept_index)

  def open_below(self, combo):
    self._filter(self.search.text())
    width = max(combo.width(), self.list.sizeHintForColumn(0) + 40)
    rows = min(max(self.proxy.rowCount(), 1), 16)
    height = self.search.sizeHint().height() + rows * max(
      self.list.sizeHintForRow(0), 18) + 18
    pos = combo.mapToGlobal(QtCore.QPoint(0, combo.height()))
    screen = combo.screen().availableGeometry() if combo.screen() else None
    if screen is not None and pos.y() + height > screen.bottom():
      pos.setY(max(screen.top(), combo.mapToGlobal(QtCore.QPoint(0, 0)).y() - height))
    self.setGeometry(pos.x(), pos.y(), width, height)
    self.show()
    self.search.setFocus()
    self.search.end(False)

  def _filter(self, text):
    self.proxy.setFilterFixedString(text.strip())
    count = self.proxy.rowCount()
    self.empty.setVisible(count == 0)
    if count:
      row = 0
      cur = self.combo.currentIndex()
      if not text.strip() and cur >= 0:
        idx = self.proxy.mapFromSource(self.combo.model().index(cur, self.combo.modelColumn()))
        row = idx.row() if idx.isValid() else 0
      self.list.setCurrentIndex(self.proxy.index(row, 0))
      self.list.scrollTo(self.proxy.index(row, 0),
                         QtWidgets.QAbstractItemView.PositionAtCenter)

  def eventFilter(self, obj, event):
    if obj is self.search and event.type() == QtCore.QEvent.KeyPress:
      key = event.key()
      if key in (Qt.Key_Down, Qt.Key_Up, Qt.Key_PageDown, Qt.Key_PageUp):
        QtWidgets.QApplication.sendEvent(self.list, event)
        return True
      if key in (Qt.Key_Return, Qt.Key_Enter):
        self._accept_index(self.list.currentIndex())
        return True
      if key == Qt.Key_Escape:
        self.close()
        return True
    return super().eventFilter(obj, event)

  def _accept_index(self, index):
    if not index.isValid():
      return
    row = self.proxy.mapToSource(index).row()
    self.close()
    self.combo._pick(row)


DARK_VALUE = 48     # HSV value (0-255) below which a colour reads as black
LIFTED_VALUE = 200


def lift_dark_picks(dialog):
  """In QColorDialog a click in the hue/saturation square keeps the current
  brightness. Opened on a near-black colour, every pick then stays near
  black and the colour seems not to change. While the brightness is still
  the one the dialog opened with and that is below DARK_VALUE, a change of
  hue or saturation also lifts the brightness to LIFTED_VALUE. Once the
  user moves the brightness themselves, picks are left as they are."""
  start = dialog.currentColor()
  state = {'last': QtGui.QColor(start), 'busy': False}

  def changed(colour):
    if state['busy']:
      return
    last = state['last']
    state['last'] = QtGui.QColor(colour)
    if colour.value() != start.value() or start.value() >= DARK_VALUE:
      return
    if colour.hsvHue() == last.hsvHue() and \
        colour.hsvSaturation() == last.hsvSaturation():
      return
    lifted = QtGui.QColor.fromHsv(max(colour.hsvHue(), 0), colour.hsvSaturation(),
                                  LIFTED_VALUE, colour.alpha())
    state['busy'] = True
    try:
      dialog.setCurrentColor(lifted)
    finally:
      state['busy'] = False
    state['last'] = QtGui.QColor(lifted)
  dialog.currentColorChanged.connect(changed)
  return changed


class MaterialPanel(QtWidgets.QWidget):
  """Edits a kn5.Material. Emits `changed(kind)`: 'name', 'shader',
  'render' (blend/alpha/textures) or 'values'."""

  changed = QtCore.Signal(str)
  preview = QtCore.Signal(object, object)
  colour_preview = QtCore.Signal(object, object)

  def __init__(self):
    super().__init__()
    self.material = None
    self.model = None
    self._loading = False
    lay = QtWidgets.QVBoxLayout(self)
    self.title = _title('')
    self.usage = _muted()
    lay.addWidget(self.title)
    lay.addWidget(self.usage)

    f = _form()
    self.name = QtWidgets.QLineEdit()
    self.name.editingFinished.connect(self._name_changed)
    self.shader = QtWidgets.QComboBox()
    self.shader.setEditable(True)
    self.shader.addItems(sorted(shaders.PRESETS))
    self.shader.setInsertPolicy(QtWidgets.QComboBox.NoInsert)
    self.shader.activated.connect(self._shader_changed)
    self.shader.lineEdit().editingFinished.connect(self._shader_changed)
    self.shader_hint = _muted()
    self.blend = QtWidgets.QComboBox()
    for k, v in kn5.BLEND_NAMES.items():
      self.blend.addItem(v, k)
    self.blend.setToolTip('Changing blending also updates Transparent on the meshes using this material.')
    self.blend.currentIndexChanged.connect(self._render_changed)
    self.alpha = QtWidgets.QCheckBox('Alpha tested (cut-out)')
    self.alpha.toggled.connect(self._render_changed)
    self.depth = QtWidgets.QComboBox()
    for k, v in kn5.DEPTH_NAMES.items():
      self.depth.addItem(v, k)
    self.depth.currentIndexChanged.connect(self._render_changed)
    f.addRow('Name', self.name)
    f.addRow('Shader', self.shader)
    f.addRow('', self.shader_hint)
    f.addRow('Blending', self.blend)
    f.addRow('', self.alpha)
    f.addRow('Depth', self.depth)
    self.skin_overrides = set()
    self.skin_dir = None
    self.colour = QtWidgets.QPushButton()
    self.colour.clicked.connect(self._choose_colour)
    f.addRow('Diffuse colour', self.colour)
    self.sample = QtWidgets.QPushButton('Change diffuse color to sample')
    self.sample.setToolTip('Create *_sdk_color.dds using the current diffuse alpha for all meshes using this material. '
                           'Keeps the original texture and other slots.')
    self.sample.clicked.connect(lambda: self._choose_colour(fresh=True))
    self.edit_sample = QtWidgets.QPushButton('Edit color')
    self.edit_sample.setToolTip('Recolour this SDK texture and keep its alpha mask. '
                                'A shared texture is copied for this material.')
    self.edit_sample.clicked.connect(self._choose_colour)
    samples = QtWidgets.QHBoxLayout()
    samples.addWidget(self.sample, 1)
    samples.addWidget(self.edit_sample)
    f.addRow('', samples)
    from .wheel_window import ValueRow
    self.opacity = ValueRow(0, 100, '%', decimals=0, scale=100, step=1)
    self.opacity.setToolTip('Alpha of the diffuse colour. Used by Alpha blend '
                            'materials (glass): how much of what is behind is '
                            'hidden. In AC the glass colour is added in full, '
                            'so keep glass dark.')
    self.opacity.edited.connect(self._opacity_edited)
    self._opacity_timer = QtCore.QTimer(self)
    self._opacity_timer.setSingleShot(True)
    self._opacity_timer.setInterval(250)
    self._opacity_timer.timeout.connect(self._commit_opacity)
    self.opacity.slider.sliderReleased.connect(self._commit_opacity)
    self._opacity_value = None
    f.addRow('Opacity', self.opacity)
    lay.addLayout(f)

    # Textures
    tb = QtWidgets.QGroupBox('Textures')
    tl = QtWidgets.QVBoxLayout(tb)
    self.samplers = QtWidgets.QTableWidget(0, 2)
    self.samplers.setHorizontalHeaderLabels(['Slot', 'Texture'])
    self.samplers.horizontalHeader().setSectionResizeMode(
      1, QtWidgets.QHeaderView.Stretch)
    self.samplers.verticalHeader().hide()
    self.samplers.setMinimumHeight(120)
    tl.addWidget(self.samplers)
    row = QtWidgets.QHBoxLayout()
    add_s = QtWidgets.QPushButton('Add slot')
    rem_s = QtWidgets.QPushButton('Remove slot')
    add_s.clicked.connect(self._add_sampler)
    rem_s.clicked.connect(self._remove_sampler)
    row.addWidget(add_s)
    row.addWidget(rem_s)
    row.addStretch(1)
    tl.addLayout(row)
    lay.addWidget(tb)

    # Simple controls
    from .wheel_window import ValueRow
    sb = QtWidgets.QGroupBox('Simple')
    sl = QtWidgets.QFormLayout(sb)
    self.simple = {}
    for key, label, tip, _needs in pbr.CONTROLS:
      row = ValueRow(0, 100, '%', decimals=0, scale=100, step=1)
      row.setToolTip(tip)
      row.edited.connect(lambda v, k=key: self._simple_edited(k, v))
      lbl = QtWidgets.QLabel(label)
      lbl.setToolTip(tip)
      self.simple[key] = row
      sl.addRow(lbl, row)
    self.simple_note = _muted('')
    sl.addRow(self.simple_note)
    lay.addWidget(sb)

    # Properties
    pb = QtWidgets.QGroupBox('Shader properties')
    pl = QtWidgets.QVBoxLayout(pb)
    self.props = PropertyTable()
    self.props.verticalHeader().setDefaultSectionSize(max(32, self.props.fontMetrics().height() + 14))
    self.props.preview.connect(self._preview_property)
    self.props.finished.connect(lambda: self.preview.emit(None, None))
    self.props.setHorizontalHeaderLabels(['Property', 'Value', 'Colour (C)',
                                          'Meaning'])
    header = self.props.horizontalHeader()
    header.setSectionResizeMode(0, QtWidgets.QHeaderView.ResizeToContents)
    header.setSectionResizeMode(1, QtWidgets.QHeaderView.Interactive)
    header.setSectionResizeMode(2, QtWidgets.QHeaderView.ResizeToContents)
    header.setSectionResizeMode(3, QtWidgets.QHeaderView.Stretch)
    self.props.setColumnWidth(1, 110)
    self.props.verticalHeader().hide()
    self.props.setMinimumHeight(200)
    delegate = PropertyDelegate(self.props)
    delegate.preview.connect(self._preview_property)
    delegate.finished.connect(lambda: self.preview.emit(None, None))
    self.props.setItemDelegate(delegate)
    self.props.itemChanged.connect(self._prop_edited)
    pl.addWidget(self.props)
    row = QtWidgets.QHBoxLayout()
    add_p = QtWidgets.QPushButton('Add property')
    rem_p = QtWidgets.QPushButton('Remove')
    reset = QtWidgets.QPushButton('Add missing from preset')
    add_p.clicked.connect(self._add_prop)
    rem_p.clicked.connect(self._remove_prop)
    reset.clicked.connect(self._fill_preset)
    row.addWidget(add_p)
    row.addWidget(rem_p)
    row.addStretch(1)
    row.addWidget(reset)
    pl.addLayout(row)
    lay.addWidget(pb, 1)

  # Display
  def show_material(self, material, model):
    self._commit_opacity()
    self._loading = True
    self.material = material
    self.model = model
    idx = model.materials.index(material)
    users = sum(1 for n, _w, _p in model.meshes() if n.material == idx)
    self.title.setText(material.name)
    self.usage.setText(f'Material #{idx} · used by {users} mesh'
                       f'{"es" if users != 1 else ""}')
    self.name.setText(material.name)
    self.shader.setCurrentText(material.shader)
    self._update_hint()
    self.blend.setCurrentIndex(max(0, self.blend.findData(material.blend)))
    self.alpha.setChecked(material.alpha_tested)
    self.depth.setCurrentIndex(max(0, self.depth.findData(material.depth_mode)))
    self._fill_samplers()
    self._update_colour()
    self._fill_props()
    self._loading = False

  def set_skin_overrides(self, names, skin_dir=None):
    self.skin_dir = skin_dir
    self.skin_overrides = {name.lower() for name in names}
    if self.material:
      self._update_colour()

  def _update_colour(self):
    name = self.material.texture('txDiffuse') or ''
    overridden = name.lower() in self.skin_overrides
    rgba = None if overridden else convert.diffuse_colour(self.model, self.material)
    masked = None if overridden or rgba is not None else convert.masked_sample_rgb(self.model, self.material)
    editable = rgba is not None or masked is not None
    self.edit_sample.setEnabled(editable and name.lower().endswith('_sdk_color.dds'))
    self.colour.setEnabled(editable)
    self.opacity.setEnabled(rgba is not None)
    if masked is not None:
      rgba = (*masked, 255)
    if rgba is not None and not self.opacity.slider.isSliderDown():
      self.opacity.set_value(rgba[3] / 255)
    if rgba is None:
      self.colour.setText('Skin texture' if overridden else 'Custom texture')
      self.colour.setIcon(QtGui.QIcon())
      return
    colour = QtGui.QColor(*rgba)
    swatch = QtGui.QPixmap(32, 16)
    swatch.fill(colour)
    self.colour.setIcon(QtGui.QIcon(swatch))
    self.colour.setText(colour.name().upper() + '   Change…')

  def _choose_colour(self, *, fresh=False):
    self._commit_opacity()
    rgba = convert.diffuse_colour(self.model, self.material)
    masked = convert.masked_sample_rgb(self.model, self.material) if rgba is None else None
    if rgba is None:
      if not fresh and masked is None:
        return
      rgba = (*masked, 255) if masked is not None else (255, 255, 255, 255)
    mask = None
    if fresh or masked is not None:
      from PIL import Image
      from ..viewer import _skin_files
      name = (self.material.texture('txDiffuse') or '').lower()
      path = _skin_files(self.skin_dir).get(name) if name in self.skin_overrides else None
      try:
        alpha, mask = convert.sample_alpha(self.model, self.material, path)
      except (OSError, ValueError, NotImplementedError, Image.DecompressionBombError) as exc:
        QtWidgets.QMessageBox.warning(self, 'Diffuse alpha', f'Cannot read the alpha channel. {exc}')
        return
      rgba = (*rgba[:3], alpha)
    dialog = QtWidgets.QColorDialog(QtGui.QColor(*rgba), self)
    dialog.setWindowTitle('Diffuse colour — ' + self.material.name)
    dialog.setOption(QtWidgets.QColorDialog.DontUseNativeDialog)
    dialog.setOption(QtWidgets.QColorDialog.ShowAlphaChannel)
    dialog.setCurrentColor(QtGui.QColor(*rgba))   # the option resets alpha
    lift_dark_picks(dialog)
    add_opacity_slider(dialog)
    if mask is not None:
      dialog.layout().addWidget(QtWidgets.QLabel(
        'Using the original alpha mask. Opacity scales the mask (100% keeps it unchanged).'))
    dialog.currentColorChanged.connect(
      lambda colour: self.colour_preview.emit(self.material, colour.getRgbF() + (mask is not None,)))
    try:
      if dialog.exec() == QtWidgets.QDialog.Accepted and (fresh or self.colour.isEnabled()):
        selected = dialog.currentColor().getRgb()
        if fresh or selected != rgba or not self.material.texture('txDiffuse'):
          convert.set_diffuse_colour(self.model, self.material, selected, fresh=fresh, mask=mask)
          self._fill_samplers()
          self._update_colour()
          self.changed.emit('colour')
    finally:
      self.colour_preview.emit(None, None)
      dialog.deleteLater()

  def _opacity_edited(self, value):
    if self._loading or not self.material:
      return
    rgba = convert.diffuse_colour(self.model, self.material)
    if rgba is None:
      return
    self._opacity_value = value
    self.colour_preview.emit(self.material, (rgba[0] / 255, rgba[1] / 255,
                                             rgba[2] / 255, value))
    if not self.opacity.slider.isSliderDown():
      self._opacity_timer.start()

  def _commit_opacity(self):
    self._opacity_timer.stop()
    value, self._opacity_value = self._opacity_value, None
    if value is None or not self.material:
      return
    rgba = convert.diffuse_colour(self.model, self.material)
    if rgba is None:
      return
    alpha = max(0, min(255, round(value * 255)))
    if alpha != rgba[3]:
      convert.set_diffuse_colour(self.model, self.material, (*rgba[:3], alpha))
      self._fill_samplers()
      self._update_colour()
      self.changed.emit('colour')
    self.colour_preview.emit(None, None)

  def _update_hint(self):
    p = shaders.PRESETS.get(self.material.shader)
    self.shader_hint.setText(p['hint'] if p else
                             'Custom shader (no preset known).')

  def _fill_samplers(self):
    m = self.material
    self.samplers.setRowCount(0)
    tex_names = [t.name for t in self.model.textures]
    for s in m.samplers:
      r = self.samplers.rowCount()
      self.samplers.insertRow(r)
      slot = QtWidgets.QComboBox()
      slot.setEditable(True)
      slot.addItems(shaders.KNOWN_SAMPLERS)
      slot.setCurrentText(s.name)
      slot.currentTextChanged.connect(
        lambda text, s=s: self._sampler_renamed(s, text))
      tex = QtWidgets.QComboBox()
      tex.setEditable(True)
      tex.addItems(tex_names)
      tex.setCurrentText(s.texture)
      if s.texture and s.texture.lower() not in {n.lower() for n in tex_names}:
        tex.setStyleSheet('color: #e06c5a;')
        tex.setToolTip('This texture is not in the model.')
      tex.currentTextChanged.connect(
        lambda text, s=s: self._sampler_texture(s, text))
      self.samplers.setCellWidget(r, 0, slot)
      self.samplers.setCellWidget(r, 1, tex)
    self.samplers.resizeColumnToContents(0)

  def _fill_props(self):
    self.props.end_drag()
    self.props.blockSignals(True)
    self.props.setRowCount(0)
    for p in self.material.properties:
      r = self.props.rowCount()
      self.props.insertRow(r)
      name = QtWidgets.QTableWidgetItem(p.name)
      name.setFlags(name.flags() & ~Qt.ItemIsEditable)
      hint = shaders.property_hint(p.name)
      if hint:
        name.setToolTip(hint)
      val = QtWidgets.QTableWidgetItem(f'{p.a:g}')
      val.setToolTip('Drag left or right. Hold Shift for 10x finer control. '
                     'Double-click to type. Esc cancels.')
      col = QtWidgets.QTableWidgetItem(', '.join(f'{x:g}' for x in p.c))
      col.setToolTip('Value C (3 numbers), used as a colour by ksEmissive.')
      meaning = QtWidgets.QTableWidgetItem(pbr.MEANINGS.get(p.name, ''))
      meaning.setFlags(meaning.flags() & ~Qt.ItemIsEditable)
      if hint:
        meaning.setToolTip(hint)
      self.props.setItem(r, 0, name)
      self.props.setItem(r, 1, val)
      self.props.setItem(r, 2, col)
      self.props.setItem(r, 3, meaning)
    self.props.blockSignals(False)
    self._fill_simple()

  # Edits
  def _name_changed(self):
    if self._loading or not self.material:
      return
    new = self.name.text().strip()
    if new and new != self.material.name:
      self.material.name = new
      self.title.setText(new)
      self.changed.emit('name')

  def _shader_changed(self, *_):
    if self._loading or not self.material:
      return
    new = self.shader.currentText().strip()
    if not new or new == self.material.shader:
      return
    before = self.material.blend
    shaders.apply_preset(self.material, new)
    self._sync_blend(before)
    self.show_material(self.material, self.model)
    self.changed.emit('shader')

  def _sync_blend(self, before):
    # Explicit blend changes only. Preserve custom passes on load/save.
    if self.material.blend != before:
      index = next(i for i, mat in enumerate(self.model.materials) if mat is self.material)
      for node, _, _ in self.model.meshes():
        if node.material == index:
          node.transparent = self.material.blend == kn5.BLEND_ALPHA

  def _render_changed(self, *_):
    if self._loading or not self.material:
      return
    before = self.material.blend
    self.material.blend = self.blend.currentData()
    self._sync_blend(before)
    self.material.alpha_tested = self.alpha.isChecked()
    self.material.depth_mode = self.depth.currentData()
    self.changed.emit('render')

  def _sampler_renamed(self, s, text):
    if self._loading:
      return
    s.name = text.strip()
    self._update_colour()
    self.changed.emit('textures')

  def _sampler_texture(self, s, text):
    if self._loading:
      return
    s.texture = text.strip()
    self._update_colour()
    self.changed.emit('textures')

  def _add_sampler(self):
    used = {s.name for s in self.material.samplers}
    preset = shaders.PRESETS.get(self.material.shader, {})
    cands = [n for n in preset.get('samplers', shaders.KNOWN_SAMPLERS)
             if n not in used] or [n for n in shaders.KNOWN_SAMPLERS
                                   if n not in used] or ['txCustom']
    self.material.samplers.append(
      kn5.Sampler(cands[0], len(self.material.samplers), ''))
    self.show_material(self.material, self.model)
    self.changed.emit('textures')

  def _remove_sampler(self):
    r = self.samplers.currentRow()
    if r < 0:
      r = self.samplers.rowCount() - 1
    if 0 <= r < len(self.material.samplers):
      del self.material.samplers[r]
      for i, s in enumerate(self.material.samplers):
        s.slot = i
      self.show_material(self.material, self.model)
      self.changed.emit('textures')

  def _preview_property(self, row, column, text):
    if self._loading or not self.material:
      return
    value = _property_value(column, text)
    if value is None:
      return
    props = self.material.properties.copy()
    prop = props[row]
    props[row] = replace(prop, a=value) if column == 1 else replace(prop, c=value)
    self.preview.emit(self.material, replace(self.material, properties=props))

  def _prop_edited(self, item):
    if self._loading or not self.material or item.column() in (0, 3):
      return
    prop = self.material.properties[item.row()]
    field = 'a' if item.column() == 1 else 'c'
    value = _property_value(item.column(), item.text())
    old = getattr(prop, field)
    if value is None:
      with QtCore.QSignalBlocker(self.props):
        item.setText(f'{old:g}' if field == 'a' else ', '.join(f'{x:g}' for x in old))
    elif value != old:
      setattr(prop, field, value)
      self.changed.emit('values')

  def _fill_simple(self):
    if not self.material:
      return
    values = pbr.read(self.material)
    missing = []
    for key, label, _tip, _needs in pbr.CONTROLS:
      row = self.simple[key]
      v = values.get(key)
      row.setEnabled(v is not None)
      if v is None:
        missing.append(label)
        row.set_value(0.0)
      elif not row.slider.isSliderDown():
        row.set_value(v)
    self.simple_note.setText(
      ('Not on this shader (no reflection values): ' + ', '.join(missing) +
       '. Use ksPerPixelReflection or ksPerPixelMultiMap, or Add missing from '
       'preset.') if missing else
      'Written into the AC values below; AC cannot blur reflections, so give '
      'rough materials low Reflections too.')

  def _simple_edited(self, key, value):
    if self._loading or not self.material:
      return
    pbr.write(self.material, key, value)
    self._loading = True
    try:
      self._fill_props()
    finally:
      self._loading = False
    self.changed.emit('values')

  def _add_prop(self):
    names = sorted({n for pr in shaders.PRESETS.values()
                    for n, _d, _h in pr['properties']}
                   - {p.name for p in self.material.properties})
    name, ok = QtWidgets.QInputDialog.getItem(
      self, 'Add property', 'Property name:', names, 0, True)
    if ok and name.strip():
      self.material.set_prop(name.strip(), 0.0)
      self.show_material(self.material, self.model)
      self.changed.emit('values')

  def _remove_prop(self):
    r = self.props.currentRow()
    if 0 <= r < len(self.material.properties):
      del self.material.properties[r]
      self.show_material(self.material, self.model)
      self.changed.emit('values')

  def _fill_preset(self):
    shaders.apply_preset(self.material, self.material.shader)
    self.show_material(self.material, self.model)
    self.changed.emit('values')


class TexturePanel(QtWidgets.QWidget):
  def __init__(self):
    super().__init__()
    lay = QtWidgets.QVBoxLayout(self)
    self.title = _title('')
    self.info = _muted()
    self.image = QtWidgets.QLabel()
    self.image.setAlignment(Qt.AlignCenter)
    self.image.setMinimumHeight(200)
    self.users = _muted()
    lay.addWidget(self.title)
    lay.addWidget(self.info)
    lay.addWidget(self.image)
    lay.addWidget(self.users)
    lay.addStretch(1)

  def show_texture(self, tex, model):
    self.title.setText(tex.name)
    res = decode_texture(tex.data)
    fmt = tex.data[:4]
    kind = 'DDS' if fmt == b'DDS ' else 'PNG' if fmt[1:4] == b'PNG' else \
      'JPEG' if fmt[:2] == b'\xff\xd8' else 'other'
    size = len(tex.data) / 1024
    if res:
      w, h, rgba = res
      img = QtGui.QImage(rgba, w, h, 4 * w, QtGui.QImage.Format_RGBA8888).copy()
      pix = QtGui.QPixmap.fromImage(img).scaled(
        320, 320, Qt.KeepAspectRatio, Qt.SmoothTransformation)
      self.image.setPixmap(pix)
      self.info.setText(f'{kind} · {w}×{h} (preview) · {size:,.0f} KB')
    else:
      self.image.setPixmap(QtGui.QPixmap())
      self.image.setText('No preview (unsupported format)')
      self.info.setText(f'{kind} · {size:,.0f} KB')
    users = [m.name for m in model.materials
             if any(s.texture.lower() == tex.name.lower() for s in m.samplers)]
    self.users.setText('Used by: ' + (', '.join(users) if users else 'nothing'))
