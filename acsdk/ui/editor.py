"""The ac-sdk editor main window."""

from __future__ import annotations

import os
import shutil
import sys
import traceback

from PySide6 import QtCore, QtGui, QtWidgets
from PySide6.QtCore import Qt

from .. import __version__, convert, fbx, kn5, project, viewer
from .panels import MaterialPanel, NodePanel, TexturePanel

APP = 'ac-sdk'
ROLE_OBJ = Qt.UserRole + 1


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

class _Signals(QtCore.QObject):
  result = QtCore.Signal(object)
  error = QtCore.Signal(str)


class _Job(QtCore.QRunnable):
  def __init__(self, fn, *args):
    super().__init__()
    self.fn, self.args = fn, args
    self.signals = _Signals()

  def run(self):
    try:
      res = self.fn(*self.args)
    except (fbx.FBXError, kn5.KN5Error) as exc:
      self.signals.error.emit(str(exc))
    except Exception as exc:
      self.signals.error.emit(f'{exc}\n\n{traceback.format_exc()}')
    else:
      self.signals.result.emit(res)


def basic_issues(model):
  """Minimal checks, used when acsdk.validate is not available."""
  out = []
  names = {}
  tex = {t.name.lower() for t in model.textures}
  for n, _w, path in (model.root.walk() if model.root else []):
    # A NODE and its mesh child share a name by convention; only count
    # duplicates of the same kind.
    key = (n.name, n.is_mesh)
    names[key] = names.get(key, 0) + 1
    if n.is_mesh:
      nv = len(n.vertices) if n.vertices is not None else 0
      if nv > kn5.MAX_VERTICES:
        out.append(('error', f'{nv} vertices (max {kn5.MAX_VERTICES})', n.name))
      if not (0 <= n.material < len(model.materials)):
        out.append(('error', 'material index out of range', n.name))
      if n.indices is None or len(n.indices) < 3:
        out.append(('warning', 'mesh has no triangles', n.name))
  for (name, is_mesh), c in names.items():
    if c > 1:
      kind = 'meshes' if is_mesh else 'nodes'
      out.append(('warning', f'{c} {kind} share this name', name))
  for m in model.materials:
    for s in m.samplers:
      if s.texture and s.texture.lower() not in tex:
        out.append(('error', f'{s.name} uses missing texture {s.texture!r}',
                    m.name))
    if not m.texture('txDiffuse'):
      out.append(('warning', 'no txDiffuse texture', m.name))
  for t in model.textures:
    if t.data[:4] != b'DDS ':
      out.append(('info', 'not a DDS texture (works, but DDS is preferred)',
                  t.name))
  return out


def run_validation(model):
  try:
    from .. import validate as v
  except ImportError:
    return basic_issues(model)
  issues = v.validate(model)
  return [(i.level, i.message, i.target) for i in issues]


class ImportDialog(QtWidgets.QDialog):
  def __init__(self, parent, path, settings_found):
    super().__init__(parent)
    self.setWindowTitle('Import FBX')
    lay = QtWidgets.QVBoxLayout(self)
    lay.addWidget(QtWidgets.QLabel(f'<b>{os.path.basename(path)}</b>'))
    f = QtWidgets.QFormLayout()
    self.up = QtWidgets.QComboBox()
    self.up.addItem('From file', None)
    self.up.addItem('Y is up (Blender default export, Maya)', 'Y')
    self.up.addItem('Z is up (3ds Max)', 'Z')
    self.scale = QtWidgets.QComboBox()
    self.scale.addItem('From file', None)
    for label, v in (('1 unit = 1 m', 1.0), ('1 unit = 1 cm', 0.01),
                     ('1 unit = 1 mm', 0.001), ('1 unit = 1 inch', 0.0254)):
      self.scale.addItem(label, v)
    f.addRow('Up axis', self.up)
    f.addRow('Units', self.scale)
    lay.addLayout(f)
    if settings_found:
      lay.addWidget(QtWidgets.QLabel(
        'Saved settings for this model were found and will be applied.'))
    bb = QtWidgets.QDialogButtonBox(
      QtWidgets.QDialogButtonBox.Ok | QtWidgets.QDialogButtonBox.Cancel)
    bb.accepted.connect(self.accept)
    bb.rejected.connect(self.reject)
    lay.addWidget(bb)


def apply_dark_theme(app):
  app.setStyle('Fusion')
  p = QtGui.QPalette()
  base = QtGui.QColor(30, 32, 36)
  window = QtGui.QColor(38, 41, 46)
  text = QtGui.QColor(222, 224, 228)
  accent = QtGui.QColor(232, 120, 72)
  p.setColor(QtGui.QPalette.Window, window)
  p.setColor(QtGui.QPalette.WindowText, text)
  p.setColor(QtGui.QPalette.Base, base)
  p.setColor(QtGui.QPalette.AlternateBase, QtGui.QColor(36, 38, 43))
  p.setColor(QtGui.QPalette.ToolTipBase, window)
  p.setColor(QtGui.QPalette.ToolTipText, text)
  p.setColor(QtGui.QPalette.Text, text)
  p.setColor(QtGui.QPalette.Button, QtGui.QColor(48, 51, 57))
  p.setColor(QtGui.QPalette.ButtonText, text)
  p.setColor(QtGui.QPalette.Highlight, accent)
  p.setColor(QtGui.QPalette.HighlightedText, QtGui.QColor(20, 20, 20))
  p.setColor(QtGui.QPalette.PlaceholderText, QtGui.QColor(140, 144, 152))
  p.setColor(QtGui.QPalette.Link, accent)
  for role in (QtGui.QPalette.Text, QtGui.QPalette.ButtonText,
               QtGui.QPalette.WindowText):
    p.setColor(QtGui.QPalette.Disabled, role, QtGui.QColor(110, 113, 120))
  app.setPalette(p)


# ---------------------------------------------------------------------------
# Main window
# ---------------------------------------------------------------------------

class Editor(QtWidgets.QMainWindow):
  def __init__(self):
    super().__init__()
    self.setWindowTitle(APP)
    self.resize(1500, 900)
    self.setAcceptDrops(True)
    self.settings = QtCore.QSettings(APP, 'editor')
    self.model = None
    self.source = None          # path of the FBX or KN5 being edited
    self.source_kind = None     # 'fbx' or 'kn5'
    self.fbx_options = (None, None)
    self.imported_textures = set()
    self.export_path = None
    self.dirty = False
    self._jobs = set()
    self._mesh_index = {}       # id(node) -> viewport mesh index
    self._build_actions()
    self._build_ui()
    self._refresh_timer = QtCore.QTimer(self, singleShot=True, interval=150)
    self._refresh_timer.timeout.connect(self._rebuild_view)
    self._issues_timer = QtCore.QTimer(self, singleShot=True, interval=400)
    self._issues_timer.timeout.connect(self._refresh_issues)
    g = self.settings.value('geometry')
    if g is not None:
      self.restoreGeometry(g)
    s = self.settings.value('state')
    if s is not None:
      self.restoreState(s)
    self._update_title()
    self._update_actions()

  # UI construction ---------------------------------------------------------
  def _act(self, text, slot, shortcut=None, tip=None):
    a = QtGui.QAction(text, self)
    a.triggered.connect(slot)
    if shortcut:
      a.setShortcut(shortcut)
    if tip:
      a.setStatusTip(tip)
    return a

  def _build_actions(self):
    K = QtGui.QKeySequence
    self.a_open_fbx = self._act('Import FBX…', self.import_fbx_dialog, 'Ctrl+I',
                                'Import an FBX model')
    self.a_open_kn5 = self._act('Open KN5…', self.open_kn5_dialog, K.Open,
                                'Open a .kn5 model to edit')
    self.a_reimport = self._act('Re-import FBX', self.reimport, 'Ctrl+R',
                                'Reload the FBX and keep your settings')
    self.a_save = self._act('Save', self.save, K.Save,
                            'FBX: save settings · KN5: save the file')
    self.a_export = self._act('Export KN5…', self.export_kn5, 'Ctrl+E',
                              'Write the model as .kn5')
    self.a_quit = self._act('Quit', self.close, K.Quit)
    self.a_fit = self._act('Fit view', lambda: self.view.frame(), 'F')
    self.a_tex = self._act('Textures', self._toggle_textures)
    self.a_tex.setCheckable(True)
    self.a_tex.setChecked(True)
    self.a_wire = self._act('Wireframe', self._toggle_wire, 'W')
    self.a_wire.setCheckable(True)
    self.a_shot = self._act('Screenshot…', self._screenshot)
    self.a_shadows = self._act('Shadows', self._toggle_shadows)
    self.a_ground = self._act('Ground', self._toggle_ground)
    self.a_sky = self._act('Sky background', self._toggle_sky)
    self.a_lit = self._act('Lighting', self._toggle_lit, 'L',
                           'Off = show plain textures without shading')
    for a in (self.a_shadows, self.a_ground, self.a_sky, self.a_lit):
      a.setCheckable(True)
      a.setChecked(True)
    self.a_about = self._act('About', self._about)

    mb = self.menuBar()
    m = mb.addMenu('&File')
    for a in (self.a_open_fbx, self.a_open_kn5, None, self.a_reimport,
              self.a_save, self.a_export, None, self.a_quit):
      m.addSeparator() if a is None else m.addAction(a)
    self.m_view = mb.addMenu('&View')
    for a in (self.a_fit, self.a_tex, self.a_lit, self.a_shadows,
              self.a_ground, self.a_sky, self.a_wire, self.a_shot):
      self.m_view.addAction(a)
    self.m_view.addSeparator()
    mb.addMenu('&Help').addAction(self.a_about)

    tb = self.addToolBar('Main')
    tb.setObjectName('main_toolbar')
    tb.setMovable(False)
    for a in (self.a_open_fbx, self.a_open_kn5, self.a_reimport, None,
              self.a_save, self.a_export, None, self.a_fit, self.a_tex,
              self.a_lit, self.a_shadows, self.a_ground, self.a_sky,
              self.a_wire):
      tb.addSeparator() if a is None else tb.addAction(a)

  def _dock(self, title, widget, area, name):
    d = QtWidgets.QDockWidget(title, self)
    d.setObjectName(name)
    d.setWidget(widget)
    self.addDockWidget(area, d)
    self.m_view.addAction(d.toggleViewAction())
    return d

  def _build_ui(self):
    self.view = viewer.ModelView()
    self.empty = QtWidgets.QLabel(
      '<div style="font-size:15px"><b>ac-sdk</b></div>'
      '<p>Import an FBX (Ctrl+I) or open a KN5 (Ctrl+O),<br>'
      'or drop a file on this window.</p>')
    self.empty.setAlignment(Qt.AlignCenter)
    self.empty.setStyleSheet('color: palette(placeholder-text);')
    self.center = QtWidgets.QStackedWidget()
    self.center.addWidget(self.empty)
    self.center.addWidget(self.view)
    self.setCentralWidget(self.center)

    # Scene tree
    w = QtWidgets.QWidget()
    l = QtWidgets.QVBoxLayout(w)
    l.setContentsMargins(4, 4, 4, 4)
    self.tree_filter = QtWidgets.QLineEdit()
    self.tree_filter.setPlaceholderText('Filter…')
    self.tree_filter.setClearButtonEnabled(True)
    self.tree_filter.textChanged.connect(self._filter_tree)
    self.tree = QtWidgets.QTreeWidget()
    self.tree.setHeaderLabels(['Name', 'Material'])
    self.tree.setSelectionMode(QtWidgets.QAbstractItemView.ExtendedSelection)
    self.tree.header().setSectionResizeMode(0, QtWidgets.QHeaderView.Stretch)
    self.tree.itemSelectionChanged.connect(self._tree_selected)
    l.addWidget(self.tree_filter)
    l.addWidget(self.tree)
    self.d_scene = self._dock('Scene', w, Qt.LeftDockWidgetArea, 'dock_scene')

    # Materials
    w = QtWidgets.QWidget()
    l = QtWidgets.QVBoxLayout(w)
    l.setContentsMargins(4, 4, 4, 4)
    self.mat_list = QtWidgets.QListWidget()
    self.mat_list.itemSelectionChanged.connect(self._material_selected)
    row = QtWidgets.QHBoxLayout()
    for text, fn in (('New', self._new_material),
                     ('Duplicate', self._dup_material),
                     ('Delete', self._del_material)):
      b = QtWidgets.QPushButton(text)
      b.clicked.connect(fn)
      row.addWidget(b)
    l.addWidget(self.mat_list)
    l.addLayout(row)
    self.d_mats = self._dock('Materials', w, Qt.LeftDockWidgetArea, 'dock_mats')

    # Textures
    w = QtWidgets.QWidget()
    l = QtWidgets.QVBoxLayout(w)
    l.setContentsMargins(4, 4, 4, 4)
    self.tex_list = QtWidgets.QListWidget()
    self.tex_list.setIconSize(QtCore.QSize(40, 40))
    self.tex_list.itemSelectionChanged.connect(self._texture_selected)
    row = QtWidgets.QHBoxLayout()
    for text, fn in (('Add…', self._add_textures),
                     ('Replace…', self._replace_texture),
                     ('Export…', self._export_texture),
                     ('Remove', self._remove_texture)):
      b = QtWidgets.QPushButton(text)
      b.clicked.connect(fn)
      row.addWidget(b)
    l.addWidget(self.tex_list)
    l.addLayout(row)
    self.d_tex = self._dock('Textures', w, Qt.LeftDockWidgetArea, 'dock_tex')
    self.tabifyDockWidget(self.d_scene, self.d_mats)
    self.tabifyDockWidget(self.d_mats, self.d_tex)
    self.d_scene.raise_()

    # Properties
    self.node_panel = NodePanel()
    self.mat_panel = MaterialPanel()
    self.tex_panel = TexturePanel()
    self.node_panel.changed.connect(self._node_changed)
    self.node_panel.edit_material.connect(self._open_material)
    self.mat_panel.changed.connect(self._material_changed)
    self.props = QtWidgets.QStackedWidget()
    self.props_empty = QtWidgets.QLabel('Select something in the scene, '
                                        'materials or textures.')
    self.props_empty.setAlignment(Qt.AlignCenter)
    self.props_empty.setWordWrap(True)
    self.props_empty.setStyleSheet('color: palette(placeholder-text);')
    for wdg in (self.props_empty, self.node_panel, self.mat_panel,
                self.tex_panel):
      self.props.addWidget(wdg)
    scroll = QtWidgets.QScrollArea()
    scroll.setWidgetResizable(True)
    scroll.setWidget(self.props)
    scroll.setMinimumWidth(340)
    self.d_props = self._dock('Properties', scroll, Qt.RightDockWidgetArea,
                              'dock_props')

    # Issues
    self.issues = QtWidgets.QTreeWidget()
    self.issues.setHeaderLabels(['', 'Problem', 'Where'])
    self.issues.setRootIsDecorated(False)
    self.issues.header().setSectionResizeMode(1, QtWidgets.QHeaderView.Stretch)
    self.issues.itemDoubleClicked.connect(self._issue_clicked)
    self.d_issues = self._dock('Issues', self.issues, Qt.BottomDockWidgetArea,
                               'dock_issues')
    self.resizeDocks([self.d_issues], [150], Qt.Vertical)
    self.resizeDocks([self.d_scene, self.d_props], [300, 380], Qt.Horizontal)

    self.stats = QtWidgets.QLabel()
    self.statusBar().addPermanentWidget(self.stats)

  # Title / state -----------------------------------------------------------
  def _update_title(self):
    name = os.path.basename(self.source) if self.source else 'untitled'
    star = ' •' if self.dirty else ''
    self.setWindowTitle(f'{name}{star} — {APP}' if self.model else APP)

  def _update_actions(self):
    has = self.model is not None
    for a in (self.a_save, self.a_export, self.a_fit, self.a_shot):
      a.setEnabled(has)
    self.a_reimport.setEnabled(has and self.source_kind == 'fbx')

  def _set_dirty(self, on=True):
    self.dirty = on
    self._update_title()

  def _confirm_discard(self):
    if not self.dirty:
      return True
    r = QtWidgets.QMessageBox.question(
      self, APP, 'You have unsaved changes. Save them first?',
      QtWidgets.QMessageBox.Save | QtWidgets.QMessageBox.Discard |
      QtWidgets.QMessageBox.Cancel)
    if r == QtWidgets.QMessageBox.Save:
      return self.save()
    return r == QtWidgets.QMessageBox.Discard

  def closeEvent(self, e):
    if not self._confirm_discard():
      e.ignore()
      return
    self.settings.setValue('geometry', self.saveGeometry())
    self.settings.setValue('state', self.saveState())
    super().closeEvent(e)

  def _error(self, title, msg):
    summary, _, details = msg.partition('\n\n')
    box = QtWidgets.QMessageBox(self)
    box.setIcon(QtWidgets.QMessageBox.Warning)
    box.setWindowTitle(title)
    box.setText(summary)
    if details:
      box.setDetailedText(details)
    box.exec()

  def _run(self, label, fn, *args, on_result):
    self.statusBar().showMessage(label)
    QtWidgets.QApplication.setOverrideCursor(Qt.WaitCursor)
    job = _Job(fn, *args)

    def done(res):
      QtWidgets.QApplication.restoreOverrideCursor()
      self.statusBar().clearMessage()
      self._jobs.discard(job)
      on_result(res)

    def failed(msg):
      QtWidgets.QApplication.restoreOverrideCursor()
      self.statusBar().clearMessage()
      self._jobs.discard(job)
      self._error(APP, msg)

    job.signals.result.connect(done)
    job.signals.error.connect(failed)
    self._jobs.add(job)
    QtCore.QThreadPool.globalInstance().start(job)

  # Opening -----------------------------------------------------------------
  def _last_dir(self):
    return self.settings.value('last_dir', os.path.expanduser('~'))

  def import_fbx_dialog(self):
    if not self._confirm_discard():
      return
    path, _ = QtWidgets.QFileDialog.getOpenFileName(
      self, 'Import FBX', self._last_dir(), 'FBX models (*.fbx)')
    if path:
      self.import_fbx(path)

  def open_kn5_dialog(self):
    if not self._confirm_discard():
      return
    path, _ = QtWidgets.QFileDialog.getOpenFileName(
      self, 'Open KN5', self._last_dir(), 'KN5 models (*.kn5)')
    if path:
      self.open_kn5(path)

  def open_path(self, path):
    if path.lower().endswith('.fbx'):
      self.import_fbx(path)
    elif path.lower().endswith('.kn5'):
      self.open_kn5(path)

  def import_fbx(self, path, ask=True):
    saved = project.load(project.settings_path(path))
    up, scale = (saved or {}).get('import', {}).get('up'), \
      (saved or {}).get('import', {}).get('scale')
    if ask:
      dlg = ImportDialog(self, path, saved is not None)
      i = dlg.up.findData(up)
      dlg.up.setCurrentIndex(max(0, i))
      i = dlg.scale.findData(scale)
      dlg.scale.setCurrentIndex(max(0, i))
      if dlg.exec() != QtWidgets.QDialog.Accepted:
        return
      up, scale = dlg.up.currentData(), dlg.scale.currentData()
    self.settings.setValue('last_dir', os.path.dirname(path))

    def job():
      scene = fbx.load(path, force_up=up, scale_override=scale)
      model, notes = convert.scene_to_kn5(scene)
      imported = {t.name for t in model.textures}
      if saved:
        project.apply(model, saved)
      return model, notes + scene.warnings, imported, saved

    def done(res):
      model, notes, imported, saved_ = res
      self.fbx_options = (up, scale)
      self.export_path = (saved_ or {}).get('export_path')
      self._set_model(model, path, 'fbx', imported)
      for n in notes:
        self._log('info', n, '')
      msg = f'Imported {os.path.basename(path)}'
      if saved_:
        msg += ' (saved settings applied)'
      self.statusBar().showMessage(msg, 6000)

    self._run(f'Importing {os.path.basename(path)}…', job, on_result=done)

  def open_kn5(self, path):
    self.settings.setValue('last_dir', os.path.dirname(path))
    self._run(f'Opening {os.path.basename(path)}…', kn5.read, path,
              on_result=lambda m: self._set_model(m, path, 'kn5', set()))

  def reimport(self):
    if self.source_kind != 'fbx' or not self.source:
      return
    current = project.extract(self.model)
    current['extra_textures'] = project.extra_textures(
      self.model, self.imported_textures)
    path = self.source
    up, scale = self.fbx_options

    def job():
      scene = fbx.load(path, force_up=up, scale_override=scale)
      model, notes = convert.scene_to_kn5(scene)
      imported = {t.name for t in model.textures}
      project.apply(model, current)
      return model, imported

    def done(res):
      model, imported = res
      self._set_model(model, path, 'fbx', imported, keep_camera=True)
      self._set_dirty(True)
      self.statusBar().showMessage('Re-imported; your settings were kept.',
                                   6000)

    self._run('Re-importing…', job, on_result=done)

  def _set_model(self, model, path, kind, imported, keep_camera=False):
    self.model = model
    self.source = path
    self.source_kind = kind
    self.imported_textures = imported
    self._set_dirty(False)
    self.center.setCurrentIndex(1)
    self._fill_tree()
    self._fill_materials()
    self._fill_textures()
    self.props.setCurrentWidget(self.props_empty)
    self.issues.clear()
    self._rebuild_view(keep_camera=keep_camera)
    self._refresh_issues()
    self._update_actions()

  # Saving ------------------------------------------------------------------
  def _settings_payload(self):
    up, scale = self.fbx_options
    return {'import': {'up': up, 'scale': scale},
            'export_path': self.export_path}

  def save(self):
    if not self.model:
      return False
    try:
      if self.source_kind == 'fbx':
        sp = project.settings_path(self.source)
        project.save(sp, self.model, self.imported_textures)
        data = project.load(sp)
        data.update(self._settings_payload())
        import json
        with open(sp, 'w', encoding='utf-8') as fp:
          json.dump(data, fp, indent=1)
        self.statusBar().showMessage(f'Settings saved to {os.path.basename(sp)}',
                                     6000)
      else:
        bak = self.source + '.bak'
        if not os.path.exists(bak):
          shutil.copy2(self.source, bak)
        kn5.write(self.model, self.source)
        self.statusBar().showMessage(
          f'Saved {os.path.basename(self.source)} (original kept as .bak)',
          6000)
    except Exception as exc:
      self._error('Save', f'{exc}\n\n{traceback.format_exc()}')
      return False
    self._set_dirty(False)
    return True

  def export_kn5(self):
    if not self.model:
      return
    errors = [i for i in run_validation(self.model) if i[0] == 'error']
    if errors:
      r = QtWidgets.QMessageBox.warning(
        self, 'Export KN5',
        f'{len(errors)} problem(s) may stop the model from loading in the '
        'game (see the Issues panel). Export anyway?',
        QtWidgets.QMessageBox.Yes | QtWidgets.QMessageBox.No)
      if r != QtWidgets.QMessageBox.Yes:
        return
    default = self.export_path or os.path.splitext(self.source)[0] + '.kn5'
    if self.source_kind == 'kn5' and default == self.source:
      default = os.path.splitext(self.source)[0] + '_edited.kn5'
    path, _ = QtWidgets.QFileDialog.getSaveFileName(
      self, 'Export KN5', default, 'KN5 models (*.kn5)')
    if not path:
      return
    try:
      kn5.write(self.model, path)
    except Exception as exc:
      self._error('Export KN5', f'{exc}\n\n{traceback.format_exc()}')
      return
    self.export_path = path
    if self.source_kind == 'fbx':
      self._set_dirty(True)  # export path is part of the settings
    size = os.path.getsize(path) / (1024 * 1024)
    self.statusBar().showMessage(f'Exported {path} ({size:.1f} MB)', 8000)

  # Scene tree --------------------------------------------------------------
  def _fill_tree(self):
    self.tree.clear()
    self._node_items = {}

    def add(node, parent_item):
      mat = ''
      if node.is_mesh and 0 <= node.material < len(self.model.materials):
        mat = self.model.materials[node.material].name
      it = QtWidgets.QTreeWidgetItem([node.name, mat])
      it.setData(0, ROLE_OBJ, node)
      icon = QtWidgets.QStyle.SP_FileIcon if node.is_mesh else \
        QtWidgets.QStyle.SP_DirIcon
      it.setIcon(0, self.style().standardIcon(icon))
      if node.is_mesh and not node.visible:
        it.setForeground(0, QtGui.QBrush(QtGui.QColor(130, 130, 130)))
      self._node_items[id(node)] = it
      if parent_item is None:
        self.tree.addTopLevelItem(it)
      else:
        parent_item.addChild(it)
      for c in node.children:
        add(c, it)

    if self.model.root:
      add(self.model.root, None)
    self.tree.expandToDepth(1)

  def _filter_tree(self, text):
    text = text.strip().lower()

    def rec(it):
      match = not text or text in it.text(0).lower() or \
        text in it.text(1).lower()
      child_match = False
      for i in range(it.childCount()):
        child_match = rec(it.child(i)) or child_match
      it.setHidden(not (match or child_match))
      if text and child_match:
        it.setExpanded(True)
      return match or child_match

    for i in range(self.tree.topLevelItemCount()):
      rec(self.tree.topLevelItem(i))

  def _selected_nodes(self):
    return [it.data(0, ROLE_OBJ) for it in self.tree.selectedItems()]

  def _tree_selected(self):
    nodes = self._selected_nodes()
    meshes = set()
    for n in nodes:
      for sub, _w, _p in n.walk():
        if sub.is_mesh and id(sub) in self._mesh_index:
          meshes.add(self._mesh_index[id(sub)])
    self.view.set_selected(meshes)
    if len(nodes) == 1:
      self.node_panel.show_node(nodes[0], self.model)
      self.props.setCurrentWidget(self.node_panel)
    elif nodes:
      self.props_empty.setText(f'{len(nodes)} nodes selected')
      self.props.setCurrentWidget(self.props_empty)

  def _node_changed(self, kind):
    node = self.node_panel.node
    it = self._node_items.get(id(node))
    if it is not None:
      it.setText(0, node.name)
      if node.is_mesh and 0 <= node.material < len(self.model.materials):
        it.setText(1, self.model.materials[node.material].name)
      it.setForeground(0, QtGui.QBrush(
        QtGui.QColor(130, 130, 130) if node.is_mesh and not node.visible
        else self.palette().color(QtGui.QPalette.Text)))
    if kind == 'material':
      self._refresh_timer.start()
    self._set_dirty(True)
    self._issues_timer.start()

  # Materials ---------------------------------------------------------------
  def _fill_materials(self, select=None):
    self.mat_list.blockSignals(True)
    self.mat_list.clear()
    for i, m in enumerate(self.model.materials):
      it = QtWidgets.QListWidgetItem(f'{m.name}\n{m.shader}')
      it.setData(ROLE_OBJ, i)
      self.mat_list.addItem(it)
    self.mat_list.blockSignals(False)
    if select is not None:
      self.mat_list.setCurrentRow(select)

  def _material_selected(self):
    it = self.mat_list.currentItem()
    if not it:
      return
    i = it.data(ROLE_OBJ)
    self.mat_panel.show_material(self.model.materials[i], self.model)
    self.props.setCurrentWidget(self.mat_panel)
    self.view.set_selected({
      self._mesh_index[id(n)] for n, _w, _p in self.model.meshes()
      if n.material == i and id(n) in self._mesh_index})

  def _open_material(self, idx):
    if 0 <= idx < len(self.model.materials):
      self.d_mats.raise_()
      self.mat_list.setCurrentRow(idx)

  def _material_changed(self, kind):
    m = self.mat_panel.material
    i = self.model.materials.index(m)
    it = self.mat_list.item(i)
    if it:
      it.setText(f'{m.name}\n{m.shader}')
    if kind == 'name':
      for n, _w, _p in self.model.meshes():
        if n.material == i:
          item = self._node_items.get(id(n))
          if item:
            item.setText(1, m.name)
    if kind in ('render', 'shader'):
      self._refresh_timer.start()
    else:
      self.view.materials_changed()
    self._set_dirty(True)
    self._issues_timer.start()

  def _new_material(self):
    if not self.model:
      return
    from .. import shaders
    m = kn5.Material(f'material_{len(self.model.materials)}')
    shaders.apply_preset(m, 'ksPerPixel')
    self.model.materials.append(m)
    self._fill_materials(select=len(self.model.materials) - 1)
    self._set_dirty(True)

  def _dup_material(self):
    it = self.mat_list.currentItem()
    if not it or not self.model:
      return
    import copy
    src = self.model.materials[it.data(ROLE_OBJ)]
    m = copy.deepcopy(src)
    m.name = src.name + '_copy'
    self.model.materials.append(m)
    self._fill_materials(select=len(self.model.materials) - 1)
    self._set_dirty(True)

  def _del_material(self):
    it = self.mat_list.currentItem()
    if not it or not self.model:
      return
    i = it.data(ROLE_OBJ)
    users = [n for n, _w, _p in self.model.meshes() if n.material == i]
    if users:
      QtWidgets.QMessageBox.information(
        self, 'Delete material',
        f'{len(users)} mesh(es) still use this material. Assign them '
        'another material first.')
      return
    del self.model.materials[i]
    for n, _w, _p in self.model.meshes():
      if n.material > i:
        n.material -= 1
    self._fill_materials()
    self._fill_tree()
    self.props.setCurrentWidget(self.props_empty)
    self._set_dirty(True)
    self._refresh_timer.start()

  # Textures ----------------------------------------------------------------
  def _fill_textures(self, select=None):
    self.tex_list.clear()
    for t in self.model.textures:
      res = viewer.decode_texture(t.data)
      it = QtWidgets.QListWidgetItem(
        f'{t.name}\n{len(t.data) / 1024:,.0f} KB' +
        (f' · {res[0]}×{res[1]}' if res else ''))
      if res:
        w, h, rgba = res
        img = QtGui.QImage(rgba, w, h, 4 * w,
                           QtGui.QImage.Format_RGBA8888).scaled(
          40, 40, Qt.KeepAspectRatio, Qt.SmoothTransformation)
        it.setIcon(QtGui.QIcon(QtGui.QPixmap.fromImage(img)))
      it.setData(ROLE_OBJ, t)
      self.tex_list.addItem(it)
      if select is t:
        self.tex_list.setCurrentItem(it)

  def _texture_selected(self):
    it = self.tex_list.currentItem()
    if it:
      self.tex_panel.show_texture(it.data(ROLE_OBJ), self.model)
      self.props.setCurrentWidget(self.tex_panel)

  def _add_textures(self):
    if not self.model:
      return
    files, _ = QtWidgets.QFileDialog.getOpenFileNames(
      self, 'Add textures', self._last_dir(),
      'Images (*.dds *.png *.jpg *.jpeg *.tga);;All files (*)')
    last = None
    for f in files:
      name = os.path.basename(f)
      with open(f, 'rb') as fp:
        data = fp.read()
      t = self.model.texture(name)
      if t:
        t.data = data
      else:
        t = kn5.Texture(name, data)
        self.model.textures.append(t)
      last = t
    if files:
      self._fill_textures(select=last)
      self._set_dirty(True)
      self._refresh_timer.start()
      self._issues_timer.start()

  def _replace_texture(self):
    it = self.tex_list.currentItem()
    if not it:
      return
    t = it.data(ROLE_OBJ)
    f, _ = QtWidgets.QFileDialog.getOpenFileName(
      self, f'Replace {t.name}', self._last_dir(),
      'Images (*.dds *.png *.jpg *.jpeg *.tga);;All files (*)')
    if f:
      with open(f, 'rb') as fp:
        t.data = fp.read()
      self._fill_textures(select=t)
      self._set_dirty(True)
      self._refresh_timer.start()

  def _export_texture(self):
    it = self.tex_list.currentItem()
    if not it:
      return
    t = it.data(ROLE_OBJ)
    f, _ = QtWidgets.QFileDialog.getSaveFileName(
      self, 'Export texture', os.path.join(self._last_dir(), t.name))
    if f:
      with open(f, 'wb') as fp:
        fp.write(t.data)

  def _remove_texture(self):
    it = self.tex_list.currentItem()
    if not it:
      return
    t = it.data(ROLE_OBJ)
    users = [m.name for m in self.model.materials
             if any(s.texture.lower() == t.name.lower() for s in m.samplers)]
    if users:
      r = QtWidgets.QMessageBox.question(
        self, 'Remove texture',
        f'{t.name} is used by: {", ".join(users)}. Remove it anyway?')
      if r != QtWidgets.QMessageBox.Yes:
        return
    self.model.textures.remove(t)
    self._fill_textures()
    self.props.setCurrentWidget(self.props_empty)
    self._set_dirty(True)
    self._refresh_timer.start()
    self._issues_timer.start()

  # Viewport ----------------------------------------------------------------
  def _rebuild_view(self, keep_camera=True):
    if not self.model:
      return
    try:
      scene = viewer.build_from_model(self.model)
    except Exception as exc:
      self._error('Viewport', f'{exc}\n\n{traceback.format_exc()}')
      return
    self._mesh_index = {id(n): i for i, n in enumerate(scene.mesh_nodes)}
    selected = self.view.selected
    self.view.set_scene(scene, keep_camera=keep_camera)
    self.view.set_selected(selected)
    s = scene.stats
    self.stats.setText(
      f"{s['meshes']} meshes · {s['vertices']:,} vertices · "
      f"{s['triangles']:,} triangles · {s['materials']} materials · "
      f"{s['textures']} textures")

  def _toggle_textures(self, on):
    self.view.use_textures = on
    self.view.update()

  def _toggle_wire(self, on):
    self.view.wireframe = on
    self.view.update()

  def _toggle_shadows(self, on):
    self.view.shadows = on
    self.view.materials_changed()

  def _toggle_ground(self, on):
    self.view.ground = on
    self.view.update()

  def _toggle_sky(self, on):
    self.view.environment = 'sky' if on else 'studio'
    self.view.update()

  def _toggle_lit(self, on):
    self.view.lit = on
    self.view.materials_changed()

  def _screenshot(self):
    img = self.view.grabFramebuffer()
    path, _ = QtWidgets.QFileDialog.getSaveFileName(
      self, 'Save screenshot', os.path.join(self._last_dir(), 'screenshot.png'),
      'PNG image (*.png)')
    if path:
      img.save(path)

  # Issues ------------------------------------------------------------------
  def _log(self, level, message, target):
    icons = {'error': '⛔', 'warning': '⚠', 'info': 'ℹ'}
    it = QtWidgets.QTreeWidgetItem([icons.get(level, ''), message, target])
    it.setData(0, ROLE_OBJ, level)
    self.issues.addTopLevelItem(it)

  def _refresh_issues(self):
    if not self.model:
      return
    self.issues.clear()
    try:
      found = run_validation(self.model)
    except Exception as exc:
      found = [('error', f'Validation failed: {exc}', '')]
    order = {'error': 0, 'warning': 1, 'info': 2}
    for level, msg, target in sorted(found, key=lambda x: order.get(x[0], 3)):
      self._log(level, msg, target)
    errors = sum(1 for f in found if f[0] == 'error')
    warns = sum(1 for f in found if f[0] == 'warning')
    self.d_issues.setWindowTitle(
      f'Issues ({errors} errors, {warns} warnings)' if found else 'Issues')

  def _issue_clicked(self, it, _col):
    target = it.text(2)
    if not target or not self.model:
      return
    for node_id, item in self._node_items.items():
      if item.text(0) == target:
        self.d_scene.raise_()
        self.tree.setCurrentItem(item)
        return
    for i, m in enumerate(self.model.materials):
      if m.name == target:
        self._open_material(i)
        return
    for i in range(self.tex_list.count()):
      if self.tex_list.item(i).data(ROLE_OBJ).name == target:
        self.d_tex.raise_()
        self.tex_list.setCurrentRow(i)
        return

  # Misc --------------------------------------------------------------------
  def _about(self):
    QtWidgets.QMessageBox.about(
      self, f'About {APP}',
      f'<b>{APP}</b> {__version__}<br>'
      'Open-source editor for Assetto Corsa models.<br>'
      '<a href="https://github.com/BloodyPlay/ac-sdk">'
      'github.com/BloodyPlay/ac-sdk</a>')

  def dragEnterEvent(self, e):
    if e.mimeData().hasUrls():
      e.acceptProposedAction()

  def dropEvent(self, e):
    for u in e.mimeData().urls():
      p = u.toLocalFile()
      if p.lower().endswith(('.fbx', '.kn5')):
        if self._confirm_discard():
          self.open_path(p)
        break


def configure_opengl():
  fmt = QtGui.QSurfaceFormat()
  fmt.setVersion(3, 3)
  fmt.setProfile(QtGui.QSurfaceFormat.CoreProfile)
  fmt.setDepthBufferSize(24)
  fmt.setSamples(4)
  QtGui.QSurfaceFormat.setDefaultFormat(fmt)


def main(argv=None):
  argv = sys.argv if argv is None else argv
  QtCore.QCoreApplication.setOrganizationName(APP)
  QtCore.QCoreApplication.setApplicationName('editor')
  configure_opengl()
  app = QtWidgets.QApplication(argv)
  apply_dark_theme(app)
  win = Editor()
  win.show()
  if len(argv) > 1 and os.path.isfile(argv[1]):
    QtCore.QTimer.singleShot(0, lambda: win.open_path(argv[1]))
  return app.exec()
