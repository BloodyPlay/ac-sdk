"""Car data editor: the INI / LUT / RTO files of a car's data folder."""

from __future__ import annotations

import os
from pathlib import Path

from PySide6 import QtCore, QtGui, QtWidgets
from PySide6.QtCore import Qt

from ..acdata import DATA_FILES, IniDoc, LutDoc, kind_of, read_text
from .. import physics_presets

ROLE_PATH = Qt.UserRole + 1


class LutGraph(QtWidgets.QWidget):
  def __init__(self):
    super().__init__()
    self.points = []
    self.setMinimumHeight(200)

  def set_points(self, pts):
    self.points = pts
    self.update()

  def paintEvent(self, _e):
    p = QtGui.QPainter(self)
    p.setRenderHint(QtGui.QPainter.Antialiasing)
    p.fillRect(self.rect(), self.palette().color(QtGui.QPalette.Base))
    pts = self.points
    if len(pts) < 2:
      p.setPen(self.palette().color(QtGui.QPalette.PlaceholderText))
      p.drawText(self.rect(), Qt.AlignCenter, 'Not enough points to plot')
      return
    xs = [a for a, _b in pts]
    ys = [b for _a, b in pts]
    x0, x1 = min(xs), max(xs)
    y0, y1 = min(min(ys), 0), max(ys)
    if x1 == x0:
      x1 = x0 + 1
    if y1 == y0:
      y1 = y0 + 1
    m = 42
    w, h = self.width() - 2 * m, self.height() - 2 * m

    def pt(x, y):
      return QtCore.QPointF(m + (x - x0) / (x1 - x0) * w,
                            m + h - (y - y0) / (y1 - y0) * h)
    grid = QtGui.QColor(70, 74, 82)
    text = self.palette().color(QtGui.QPalette.PlaceholderText)
    p.setPen(grid)
    for i in range(5):
      yy = m + h * i / 4
      p.drawLine(QtCore.QPointF(m, yy), QtCore.QPointF(m + w, yy))
      p.setPen(text)
      p.drawText(QtCore.QRectF(0, yy - 8, m - 4, 16),
                 Qt.AlignRight | Qt.AlignVCenter,
                 f'{y1 - (y1 - y0) * i / 4:g}')
      p.setPen(grid)
    p.setPen(text)
    p.drawText(QtCore.QRectF(m - 30, m + h + 4, 60, 16), Qt.AlignCenter,
               f'{x0:g}')
    p.drawText(QtCore.QRectF(m + w - 30, m + h + 4, 60, 16), Qt.AlignCenter,
               f'{x1:g}')
    path = QtGui.QPainterPath(pt(*pts[0]))
    for a, b in pts[1:]:
      path.lineTo(pt(a, b))
    p.setPen(QtGui.QPen(QtGui.QColor(232, 120, 72), 2.2))
    p.drawPath(path)
    p.setBrush(QtGui.QColor(232, 120, 72))
    for a, b in pts:
      p.drawEllipse(pt(a, b), 3, 3)


class DataWindow(QtWidgets.QMainWindow):
  """Lists data/ files; edits INI values in a form (comments as hints),
  LUT/RTO tables with a graph, or any file as text.

  `data_changed` is emitted after Save all and Reload, so the editor can
  update the car (wheel placement from suspensions.ini etc.)."""

  data_changed = QtCore.Signal()

  def __init__(self, parent=None):
    super().__init__(parent)
    self.setWindowFlag(Qt.Window, True)
    self.resize(1200, 760)
    self.folder = None
    self.source = None
    self.docs = {}          # path -> IniDoc / LutDoc / str (text)
    self.dirty = set()
    self.current = None
    self._loading = False
    self.preset_edits = []
    self.preset_files = {}

    split = QtWidgets.QSplitter()
    left = QtWidgets.QWidget()
    ll = QtWidgets.QVBoxLayout(left)
    ll.setContentsMargins(4, 4, 4, 4)
    self.folder_label = QtWidgets.QLabel()
    self.folder_label.setWordWrap(True)
    self.folder_label.setStyleSheet('color: palette(placeholder-text);')
    self.file_filter = QtWidgets.QLineEdit()
    self.file_filter.setPlaceholderText('Filter files…')
    self.file_filter.setClearButtonEnabled(True)
    self.file_filter.textChanged.connect(self._filter_files)
    self.files = QtWidgets.QTreeWidget()
    self.files.setHeaderHidden(True)
    self.files.itemSelectionChanged.connect(self._file_selected)
    ll.addWidget(self.folder_label)
    ll.addWidget(self.file_filter)
    ll.addWidget(self.files, 1)
    row = QtWidgets.QHBoxLayout()
    b_open = QtWidgets.QPushButton('Open folder')
    b_open.clicked.connect(lambda: QtGui.QDesktopServices.openUrl(
      QtCore.QUrl.fromLocalFile(self.folder or '')))
    b_reload = QtWidgets.QPushButton('Reload')
    b_reload.clicked.connect(self._reload)
    row.addWidget(b_open)
    row.addWidget(b_reload)
    ll.addLayout(row)
    split.addWidget(left)

    right = QtWidgets.QWidget()
    rl = QtWidgets.QVBoxLayout(right)
    rl.setContentsMargins(4, 4, 4, 4)
    head = QtWidgets.QHBoxLayout()
    self.title = QtWidgets.QLabel()
    f = self.title.font()
    f.setPointSizeF(f.pointSizeF() * 1.25)
    f.setBold(True)
    self.title.setFont(f)
    self.subtitle = QtWidgets.QLabel()
    self.subtitle.setStyleSheet('color: palette(placeholder-text);')
    head.addWidget(self.title)
    head.addWidget(self.subtitle, 1)
    self.save_btn = QtWidgets.QPushButton('Save all')
    self.save_btn.setShortcut(QtGui.QKeySequence.Save)
    self.save_btn.clicked.connect(self.save_all)
    head.addWidget(self.save_btn)
    rl.addLayout(head)

    controls = QtWidgets.QHBoxLayout()
    self.tune_btn = QtWidgets.QPushButton('Tune physics…')
    self.tune_btn.clicked.connect(lambda:self.tune_physics())
    controls.addWidget(self.tune_btn)
    self.lab_btn = QtWidgets.QPushButton('Dyno && suspension…')
    self.lab_btn.setToolTip('Power, acceleration, engine test and suspension geometry using the current Car data edits.')
    self.lab_btn.clicked.connect(self.open_lab)
    controls.addWidget(self.lab_btn)
    controls.addSpacing(10)
    controls.addWidget(QtWidgets.QLabel('Physics preset'))
    self.physics_preset = QtWidgets.QComboBox()
    self.physics_preset.addItems(list(physics_presets.PROFILES))
    for i,profile in enumerate(physics_presets.PROFILES.values()):
      self.physics_preset.setItemData(i,profile.description,Qt.ToolTipRole)
    controls.addWidget(self.physics_preset)
    self.preview_btn = QtWidgets.QPushButton('Preview changes…')
    self.preview_btn.clicked.connect(self.preview_preset)
    controls.addWidget(self.preview_btn)
    self.undo_preset_btn = QtWidgets.QPushButton('Undo tuning')
    self.undo_preset_btn.clicked.connect(self.undo_preset)
    controls.addWidget(self.undo_preset_btn)
    controls.addStretch()
    rl.addLayout(controls)

    self.tabs = QtWidgets.QTabWidget()
    # Form (INI)
    self.form = QtWidgets.QTreeWidget()
    self.form.setHeaderLabels(['Parameter', 'Value', 'Description'])
    self.form.setAlternatingRowColors(True)
    self.form.header().setSectionResizeMode(2, QtWidgets.QHeaderView.Stretch)
    self.form.itemChanged.connect(self._form_edited)
    self.form_search = QtWidgets.QLineEdit()
    self.form_search.setPlaceholderText('Find parameter…')
    self.form_search.setClearButtonEnabled(True)
    self.form_search.textChanged.connect(self._filter_form)
    fw = QtWidgets.QWidget()
    fl = QtWidgets.QVBoxLayout(fw)
    fl.setContentsMargins(0, 0, 0, 0)
    fl.addWidget(self.form_search)
    fl.addWidget(self.form, 1)
    self.form_tab = fw
    # Table (LUT)
    tw = QtWidgets.QWidget()
    tl = QtWidgets.QVBoxLayout(tw)
    tl.setContentsMargins(0, 0, 0, 0)
    self.graph = LutGraph()
    self.table = QtWidgets.QTableWidget(0, 2)
    self.table.setHorizontalHeaderLabels(['X (input)', 'Y (value)'])
    self.table.horizontalHeader().setSectionResizeMode(
      QtWidgets.QHeaderView.Stretch)
    self.table.itemChanged.connect(self._table_edited)
    trow = QtWidgets.QHBoxLayout()
    b_add = QtWidgets.QPushButton('Add row')
    b_del = QtWidgets.QPushButton('Remove row')
    self.row_buttons = (b_add, b_del)
    self.edit_triggers = (self.form.editTriggers(), self.table.editTriggers())
    b_add.clicked.connect(self._add_row)
    b_del.clicked.connect(self._remove_row)
    trow.addWidget(b_add)
    trow.addWidget(b_del)
    trow.addStretch(1)
    tsplit = QtWidgets.QSplitter(Qt.Vertical)
    tsplit.addWidget(self.graph)
    tsplit.addWidget(self.table)
    tsplit.setSizes([260, 360])
    tl.addWidget(tsplit, 1)
    tl.addLayout(trow)
    self.table_tab = tw
    # Text
    self.text = QtWidgets.QPlainTextEdit()
    font = QtGui.QFontDatabase.systemFont(QtGui.QFontDatabase.FixedFont)
    self.text.setFont(font)
    self.text.textChanged.connect(self._text_edited)
    self.tabs.addTab(self.form_tab, 'Form')
    self.tabs.addTab(self.table_tab, 'Table')
    self.tabs.addTab(self.text, 'Text')
    self.tabs.currentChanged.connect(self._tab_changed)
    rl.addWidget(self.tabs, 1)
    split.addWidget(right)
    split.setSizes([300, 900])
    self.setCentralWidget(split)
    self._update_title()

  # Folder ------------------------------------------------------------------
  def set_folder(self, folder, title=''):
    if self.dirty and not self._confirm():
      return
    self.folder = folder
    self.car_title = title
    self.docs = {}
    self.dirty = set()
    from ..cardata import CarData
    self.source = CarData(os.path.dirname(folder))
    packed = self.source.packed
    self.preset_edits.clear()
    self.preset_files.clear()
    for widget in (self.tune_btn,self.physics_preset,self.preview_btn):
      widget.setEnabled(not packed)
      widget.setToolTip('Packed data.acd is read-only.' if packed else
                        'Calculate handling for this car and review the proposed values.')
    self.current = None
    self._loading = True
    self.text.clear()
    self.title.clear()
    self.subtitle.clear()
    self.form.clear()
    self.table.setRowCount(0)
    self.graph.set_points([])
    self._loading = False
    self.text.setReadOnly(packed)
    for widget, triggers in zip((self.form, self.table), self.edit_triggers):
      widget.setEditTriggers(QtWidgets.QAbstractItemView.NoEditTriggers if packed else triggers)
    for b in self.row_buttons:
      b.setEnabled(not packed)
    self.folder_label.setText(self.source.error or
                              (f'{self.source.path} - Read-only' if packed else str(folder)))
    self._fill_files()
    self._update_title()

  def _fill_files(self):
    self.files.clear()
    groups = {}
    order = [('Physics', ('car.ini', 'engine.ini', 'drivetrain.ini',
                          'suspensions.ini', 'tyres.ini', 'brakes.ini',
                          'aero.ini', 'electronics.ini', 'setup.ini')),
             ('Tables', None), ('Model & visuals', None), ('Other', None)]
    for title, _names in order:
      g = QtWidgets.QTreeWidgetItem([title])
      f = g.font(0)
      f.setBold(True)
      g.setFont(0, f)
      g.setFlags(g.flags() & ~Qt.ItemIsSelectable)
      self.files.addTopLevelItem(g)
      groups[title] = g
    try:
      names = sorted(self.source.files if self.source.packed else os.listdir(self.folder),
                     key=str.lower)
    except OSError:
      names = []
    physics = order[0][1]
    visual = ('lods.ini', 'lights.ini', 'cameras.ini', 'driver3d.ini',
              'mirrors.ini', 'digital_instruments.ini', 'colliders.ini',
              'animations.ini', 'extra_animations.ini', 'blurred_objects.ini',
              'flames.ini', 'flame_presets.ini', 'dash_cam.ini',
              'proview_nodes.ini', 'ambient_shadows.ini',
              'suspension_graphics.ini', 'wing_animations.ini')
    for name in names:
      path = os.path.join(self.folder, name)
      if (not self.source.packed and not os.path.isfile(path)) or name.lower().endswith('.bak'):
        continue
      low = name.lower()
      if low in physics:
        g = groups['Physics']
      elif kind_of(name) == 'lut':
        g = groups['Tables']
      elif low in visual:
        g = groups['Model & visuals']
      else:
        g = groups['Other']
      it = QtWidgets.QTreeWidgetItem([name])
      it.setData(0, ROLE_PATH, path)
      desc = DATA_FILES.get(low)
      if desc:
        it.setToolTip(0, desc)
      g.addChild(it)
    # physics in a fixed order
    pg = groups['Physics']
    items = [pg.takeChild(0) for _ in range(pg.childCount())]
    items.sort(key=lambda it: physics.index(it.text(0).lower())
               if it.text(0).lower() in physics else 99)
    for it in items:
      pg.addChild(it)
    for i in range(self.files.topLevelItemCount()):
      g = self.files.topLevelItem(i)
      g.setHidden(g.childCount() == 0)
      g.setExpanded(True)
    if not names:
      it = QtWidgets.QTreeWidgetItem(['(no data files yet)'])
      it.setFlags(Qt.NoItemFlags)
      self.files.addTopLevelItem(it)

  def _filter_files(self, text):
    text = text.lower().strip()
    for i in range(self.files.topLevelItemCount()):
      g = self.files.topLevelItem(i)
      for j in range(g.childCount()):
        it = g.child(j)
        it.setHidden(bool(text) and text not in it.text(0).lower())

  def _reload(self):
    if self.folder:
      self.set_folder(self.folder, getattr(self, 'car_title', ''))
      self.data_changed.emit()

  # Documents ---------------------------------------------------------------
  def _doc(self, path):
    if path not in self.docs:
      k = kind_of(path)
      if self.source.packed:
        from ..acdata import decode_text
        text = decode_text(self.source.read(os.path.basename(path)))[0]
        self.docs[path] = IniDoc(text) if k == 'ini' else LutDoc(text) if k == 'lut' else text
      elif k == 'ini':
        self.docs[path] = IniDoc.load(path)
      elif k == 'lut':
        self.docs[path] = LutDoc.load(path)
      else:
        self.docs[path] = read_text(path)[0]
    return self.docs[path]

  def _file_selected(self):
    it = self.files.currentItem()
    path = it.data(0, ROLE_PATH) if it else None
    if not path:
      return
    self.current = path
    doc = self._doc(path)
    name = os.path.basename(path)
    self.title.setText(name)
    self.subtitle.setText('  ' + DATA_FILES.get(name.lower(), ''))
    k = kind_of(path)
    self.tabs.setTabEnabled(0, k == 'ini')
    self.tabs.setTabEnabled(1, k == 'lut')
    if k == 'ini':
      self._fill_form(doc)
      self.tabs.setCurrentIndex(0)
    elif k == 'lut':
      self._fill_table(doc)
      self.tabs.setCurrentIndex(1)
    else:
      self.tabs.setCurrentIndex(2)
    self._fill_text()

  def _doc_text(self, doc):
    return doc if isinstance(doc, str) else doc.text()

  def _fill_text(self):
    self._loading = True
    self.text.setPlainText(self._doc_text(self.docs[self.current]))
    self._loading = False

  def _fill_form(self, doc):
    self._loading = True
    self.form.clear()
    for section in doc.sections:
      entries = doc.section_entries(section)
      if not entries:
        continue
      g = QtWidgets.QTreeWidgetItem([f'[{section}]' if section else '(top)'])
      f = g.font(0)
      f.setBold(True)
      g.setFont(0, f)
      g.setFirstColumnSpanned(True)
      g.setFlags(g.flags() & ~Qt.ItemIsEditable)
      self.form.addTopLevelItem(g)
      for e in entries:
        it = QtWidgets.QTreeWidgetItem([e.key, e.value, e.comment])
        it.setFlags(it.flags() | Qt.ItemIsEditable)
        it.setData(0, ROLE_PATH, (section, e.key))
        it.setToolTip(0, e.comment)
        it.setToolTip(2, e.comment)
        it.setForeground(2, QtGui.QBrush(
          self.palette().color(QtGui.QPalette.PlaceholderText)))
        g.addChild(it)
      g.setExpanded(True)
    self.form.resizeColumnToContents(0)
    self.form.setColumnWidth(1, max(self.form.columnWidth(1), 160))
    self._filter_form(self.form_search.text())
    self._loading = False

  def _filter_form(self, text):
    text = text.lower().strip()
    for i in range(self.form.topLevelItemCount()):
      g = self.form.topLevelItem(i)
      any_shown = False
      for j in range(g.childCount()):
        it = g.child(j)
        show = not text or text in it.text(0).lower() or \
          text in it.text(2).lower() or text in g.text(0).lower()
        it.setHidden(not show)
        any_shown = any_shown or show
      g.setHidden(not any_shown)

  def _form_edited(self, it, col):
    if self._loading or col != 1:
      return
    key = it.data(0, ROLE_PATH)
    if not key:
      return
    doc = self.docs[self.current]
    doc.set(key[0], key[1], it.text(1).strip())
    self._mark_dirty()

  def _fill_table(self, doc):
    self._loading = True
    self.table.setRowCount(0)
    for r in doc.rows:
      i = self.table.rowCount()
      self.table.insertRow(i)
      self.table.setItem(i, 0, QtWidgets.QTableWidgetItem(r.x))
      self.table.setItem(i, 1, QtWidgets.QTableWidgetItem(r.y))
    self.graph.set_points(doc.points())
    self._loading = False

  def _table_edited(self, it):
    if self._loading:
      return
    doc = self.docs[self.current]
    r = it.row()
    x = self.table.item(r, 0).text().strip() if self.table.item(r, 0) else '0'
    y = self.table.item(r, 1).text().strip() if self.table.item(r, 1) else '0'
    doc.set_row(r, x, y)
    self.graph.set_points(doc.points())
    self._mark_dirty()

  def _add_row(self):
    doc = self.docs.get(self.current)
    if not isinstance(doc, LutDoc):
      return
    r = self.table.currentRow()
    r = len(doc.rows) if r < 0 else r + 1
    pts = doc.points()
    x = pts[-1][0] + (pts[-1][0] - pts[-2][0] if len(pts) > 1 else 1) \
      if pts else 0
    y = pts[-1][1] if pts else 0
    if r < len(doc.rows) and 0 < r:
      x = (float(doc.rows[r - 1].x) + float(doc.rows[r].x)) / 2
      y = (float(doc.rows[r - 1].y) + float(doc.rows[r].y)) / 2
    doc.insert_row(r, f'{x:g}', f'{y:g}')
    self._fill_table(doc)
    self._mark_dirty()

  def _remove_row(self):
    doc = self.docs.get(self.current)
    r = self.table.currentRow()
    if isinstance(doc, LutDoc) and 0 <= r < len(doc.rows):
      doc.remove_row(r)
      self._fill_table(doc)
      self._mark_dirty()

  def _text_edited(self):
    if self._loading or not self.current:
      return
    if self.tabs.currentWidget() is not self.text:
      return
    text = self.text.toPlainText()
    old = self.docs[self.current]
    k = kind_of(self.current)
    if k == 'ini':
      new = IniDoc(text)
    elif k == 'lut':
      new = LutDoc(text)
    else:
      new = text
    if not isinstance(old, str):
      for attr in ('path', 'encoding'):
        if hasattr(old, attr):
          setattr(new, attr, getattr(old, attr))
      new.newline = old.newline
    self.docs[self.current] = new
    self._mark_dirty()

  def _tab_changed(self, idx):
    if not self.current or self.current not in self.docs:
      return
    doc = self.docs[self.current]
    if self.tabs.widget(idx) is self.text:
      self._fill_text()
    elif self.tabs.widget(idx) is self.form_tab and isinstance(doc, IniDoc):
      self._fill_form(doc)
    elif self.tabs.widget(idx) is self.table_tab and isinstance(doc, LutDoc):
      self._fill_table(doc)

  def reload_clean_files(self):
    """Re-reads files changed on disk by another program, unless they
    have unsaved edits here."""
    if self.source and (self.source.packed or self.source.path.is_file()):
      if not self.dirty:
        self.set_folder(self.folder, self.car_title)
      return
    for path in list(self.docs):
      if path in self.dirty:
        continue
      if not os.path.isfile(path):
        del self.docs[path]
        continue
      k = kind_of(path)
      try:
        if k == 'ini':
          new = IniDoc.load(path)
        elif k == 'lut':
          new = LutDoc.load(path)
        else:
          new = read_text(path)[0]
      except OSError:
        continue
      old = self.docs[path]
      if (old if isinstance(old, str) else old.text()) != \
          (new if isinstance(new, str) else new.text()):
        self.docs[path] = new
        if path == self.current:
          self._file_selected()

  def _check_preset_files(self):
    if not self.source or self.source.packed or self.source.path.is_file():
      raise ValueError('Packed data.acd is read-only.')
    folder = Path(self.folder)
    if folder.is_symlink() or (hasattr(folder,'is_junction') and folder.is_junction()):
      raise ValueError('Cannot apply a preset to a linked data folder.')
    if any(Path(p).is_symlink() for p in self.dirty):
      raise ValueError('Cannot replace linked files with a preset.')
    wheel = getattr(self.parent(),'wheel_window',None)
    if wheel and wheel.dirty and Path(wheel.setup.data_dir)==Path(self.folder):
      raise ValueError('Save or revert the pending Wheel placement edits first.')
    for path,raw in self.preset_files.items():
      if Path(path).read_bytes()!=raw:
        raise ValueError(f'{Path(path).name} changed outside Car data. Reload and preview again.')

  def preview_preset(self):
    self.tune_physics(review=True)

  def open_lab(self):
    from .vehicle_lab import open_lab
    open_lab(self.parent(),window=self)

  def tune_physics(self, *, review=False, direct=False):
    from .physics_preview import PhysicsPreview
    try:
      self._check_preset_files()
      self.reload_clean_files()
      paths = {p.name.lower():str(p) for p in Path(self.folder).iterdir()
               if p.name.lower() in physics_presets.FILES and p.is_file()}
      if any(Path(path).is_symlink() for path in paths.values()):
        raise ValueError('Cannot apply a preset to linked physics files.')
      if 'engine.ini' in paths:
        from .. import engine_power
        try:
          curve = engine_power.filename(self._doc(paths['engine.ini']))
        except ValueError:
          curve = None  # The Engine tab explains unsupported maps.
        if curve and curve.endswith('.lut'):
          for lut in Path(self.folder).iterdir():
            if lut.name.lower()==curve and lut.is_file() and not lut.is_symlink():
              paths[curve] = str(lut)
              break
      snapshot = {path:Path(path).read_bytes() for path in paths.values()}
      docs = {name:self._doc(path) for name,path in paths.items()}
      owner = self.parent()
      car = getattr(owner,'car',None)
      model = owner.model if car and Path(car.data_dir)==Path(self.folder) else None
      name = self.physics_preset.currentText() if review else physics_presets.CURRENT
      dialog = PhysicsPreview(self,docs,name,model,direct=direct and not self.dirty,review=review)
      try:
        if dialog.exec()!=QtWidgets.QDialog.Accepted:
          return
        if dialog.replacement:
          self._check_preset_files()
          swap,changes = dialog.replacement
          if self.dirty or swap.data!=Path(self.folder):
            raise ValueError('Car data changed. Reopen the physics preview.')
          backup = swap.commit(changes)
          self.set_folder(self.folder,self.car_title)
          self.data_changed.emit()
          message = f'{swap.label} imported from {swap.donor.name}. Backup: {backup}'
          self.statusBar().showMessage(message,15000)
          if owner is not None and hasattr(owner,'statusBar'):
            owner.statusBar().showMessage(message,15000)
          return
        if not dialog.changes:
          return
        name,save_now = dialog.profile,dialog.save_now
        self._check_preset_files()
        if any(Path(p).read_bytes()!=raw for p,raw in snapshot.items()):
          raise ValueError('Car data changed during preview. Preview the preset again.')
        edits = {paths[n]:doc for n,doc in dialog.changes.items()}
      finally:
        dialog.deleteLater()
      self.preset_edits.append({p:(self.docs[p],p in self.dirty,doc.text()) for p,doc in edits.items()})
      self.preset_files.update(snapshot)
      self.docs.update(edits)
      self.dirty.update(edits)
      self._show_preset_edits(edits)
      if name in physics_presets.PROFILES:
        self.physics_preset.setCurrentText(name)
      if save_now and self.save_all():
        if owner is not None and hasattr(owner,'statusBar'):
          owner.statusBar().showMessage(self.statusBar().currentMessage(),10000)
        return
      if direct:
        self.show()
        self.raise_()
        self.activateWindow()
      self.statusBar().showMessage(f'{name} staged · {len(edits)} files. Save all to write the changes.')
    except (OSError,ValueError) as exc:
      QtWidgets.QMessageBox.warning(self,'Physics',str(exc))

  def undo_preset(self):
    if not self.preset_edits:
      return
    edits = self.preset_edits[-1]
    if any(self._doc_text(self.docs[p])!=text for p,(_,_,text) in edits.items()):
      self.statusBar().showMessage('A tuned file has newer edits. Undo skipped to keep them.',7000)
      return
    self.preset_edits.pop()
    for path,(doc,was_dirty,_) in edits.items():
      self.docs[path] = doc
      if not was_dirty:
        self.dirty.discard(path)
    if not self.preset_edits:
      self.preset_files.clear()
    self._show_preset_edits(edits)
    self.statusBar().showMessage('Physics edits undone.',4000)

  def _show_preset_edits(self,edits):
    first = None
    for i in range(self.files.topLevelItemCount()):
      group = self.files.topLevelItem(i)
      for j in range(group.childCount()):
        item = group.child(j)
        path = item.data(0,ROLE_PATH)
        if path in edits:
          item.setText(0,Path(path).name + (' •' if path in self.dirty else ''))
          if first is None:
            first = item
    if self.current in edits:
      doc = self.docs[self.current]
      if isinstance(doc,LutDoc):
        self._fill_table(doc)
      else:
        self._fill_form(doc)
      self._fill_text()
    elif first is not None:
      self.files.setCurrentItem(first)
    self._update_title()

  # Saving ------------------------------------------------------------------
  def _mark_dirty(self):
    self.dirty.add(self.current)
    it = self.files.currentItem()
    if it and not it.text(0).endswith(' •'):
      it.setText(0, it.text(0) + ' •')
    self._update_title()

  def _update_title(self):
    t = getattr(self, 'car_title', '') or ''
    star = ' •' if self.dirty else ''
    self.setWindowTitle(f'Car data — {t}{star}' if t else f'Car data{star}')
    self.save_btn.setEnabled(bool(self.dirty))
    self.undo_preset_btn.setEnabled(bool(self.preset_edits))

  def save_all(self):
    if self.source and (self.source.packed or self.source.path.is_file()):
      QtWidgets.QMessageBox.warning(self, 'Car data', 'Packed data.acd is read-only.')
      return False
    if self.preset_edits:
      try:
        self._check_preset_files()
      except (OSError,ValueError) as exc:
        QtWidgets.QMessageBox.warning(self,'Physics preset',str(exc))
        return False
    # Check before writing ANY dirty document, so declining leaves them all intact.
    model = getattr(self.parent(), 'model', None)
    for path in self.dirty:
      if model is not None and Path(path).name.lower() == 'lights.ini':
        from .. import effects
        from ..lamps import Lamps
        try:
          raw = effects.read(Path(path).parent.parent / 'extension/ext_config.ini')
        except OSError as exc:
          QtWidgets.QMessageBox.warning(self, 'Check lights', str(exc))
          return False
        report = Lamps(self._doc_text(self.docs[path]), effects.decode(raw)[0],
                       {n.name for n, _, _ in model.meshes()})
        if report.issues and QtWidgets.QMessageBox.question(
            self, 'Light conflicts', report.summary() + '\n\nSave all changes anyway?',
            QtWidgets.QMessageBox.Yes | QtWidgets.QMessageBox.No,
            QtWidgets.QMessageBox.No) != QtWidgets.QMessageBox.Yes:
          return False
    errors = []
    backup = None
    if self.preset_edits:
      # Commit multi-file presets together using the repair tool's rollback.
      from .. import datarepair
      try:
        changes = {}
        for path in self.dirty:
          doc = self.docs[path]
          enc = getattr(doc,'encoding','utf-8')
          if enc=='utf-8' and self.preset_files.get(path,b'').startswith(b'\xef\xbb\xbf'):
            enc = 'utf-8-sig'
          changes[Path(path).name] = self._doc_text(doc).encode(enc)
        backup = datarepair._apply(Path(self.folder),changes)
      except (OSError,UnicodeError) as exc:
        QtWidgets.QMessageBox.warning(self,'Physics preset',str(exc))
        return False
    for path in ([] if backup else sorted(self.dirty)):
      doc = self.docs[path]
      try:
        if isinstance(doc, str):
          if os.path.isfile(path) and not os.path.exists(path + '.bak'):
            import shutil
            shutil.copy2(path, path + '.bak')
          with open(path, 'w', encoding='utf-8', newline='') as fp:
            fp.write(doc)
        else:
          doc.save(path, backup=True)
      except OSError as exc:
        errors.append(f'{os.path.basename(path)}: {exc}')
    if errors:
      QtWidgets.QMessageBox.warning(self, 'Car data', '\n'.join(errors))
      return False
    self.dirty = set()
    self.preset_edits.clear()
    self.preset_files.clear()
    self._fill_files_keep()
    self._update_title()
    self.statusBar().showMessage(f'Saved. Backup: {backup}' if backup else
                                 'Saved (originals kept as .bak); the car in the editor was updated', 8000)
    self.data_changed.emit()
    return True

  def _fill_files_keep(self):
    cur = self.current
    self._fill_files()
    for i in range(self.files.topLevelItemCount()):
      g = self.files.topLevelItem(i)
      for j in range(g.childCount()):
        if g.child(j).data(0, ROLE_PATH) == cur:
          self.files.blockSignals(True)
          self.files.setCurrentItem(g.child(j))
          self.files.blockSignals(False)

  def _confirm(self):
    r = QtWidgets.QMessageBox.question(
      self, 'Car data', 'Save changes to the data files first?',
      QtWidgets.QMessageBox.Save | QtWidgets.QMessageBox.Discard |
      QtWidgets.QMessageBox.Cancel)
    if r == QtWidgets.QMessageBox.Save:
      return self.save_all()
    return r == QtWidgets.QMessageBox.Discard

  def closeEvent(self, e):
    if self.dirty and not self._confirm():
      e.ignore()
      return
    if self.dirty:  # Discarded edits must not survive in the hidden window.
      self.dirty.clear()
      self.preset_edits.clear()
      self.preset_files.clear()
    super().closeEvent(e)
