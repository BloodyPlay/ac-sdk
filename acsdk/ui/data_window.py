"""Car data editor: the INI / LUT / RTO files of a car's data folder."""

from __future__ import annotations

import os

from PySide6 import QtCore, QtGui, QtWidgets
from PySide6.QtCore import Qt

from ..acdata import DATA_FILES, IniDoc, LutDoc, kind_of, read_text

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
    self.docs = {}          # path -> IniDoc / LutDoc / str (text)
    self.dirty = set()
    self.current = None
    self._loading = False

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
    self.folder_label.setText(folder)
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
      names = sorted(os.listdir(self.folder), key=str.lower)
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
      if not os.path.isfile(path) or name.lower().endswith('.bak'):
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
      if k == 'ini':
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

  def save_all(self):
    errors = []
    for path in sorted(self.dirty):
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
    self._fill_files_keep()
    self._update_title()
    self.statusBar().showMessage('Saved (originals kept as .bak); the car in '
                                 'the editor was updated', 5000)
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
    super().closeEvent(e)
