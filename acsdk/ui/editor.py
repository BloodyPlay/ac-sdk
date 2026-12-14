"""The ac-sdk editor main window."""

from __future__ import annotations

import os
import shutil
import sys
import traceback

from PySide6 import QtCore, QtGui, QtWidgets
from PySide6.QtCore import Qt

from .. import (__version__, carbase, carcheck, carfolder, carphysics, convert, fbx,
               kn5, project, viewer)
from . import panels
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


def _ks_merge_report(report, ks):
  """After ksEditor settings are applied, the FBX's own missing textures
  no longer matter; keep objects without material and ksEditor's missing
  textures."""
  return {'no_material': report.get('no_material', []),
          'missing_textures': dict(ks.get('missing', {})),
          'placeholders': list(ks.get('missing', {}))}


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
    self.car_window = None
    self.data_window = None
    self.wheel_window = None
    self.driver_window = None
    self.car_driver = None          # acsdk.driver.CarDriver of the car
    self._driver_models = {}        # path -> driver kn5 model
    self._driver_model = None
    self._driver_note = ''
    self._driver_delta = None       # unsaved move from Driver position
    self._driver_timer = QtCore.QTimer(self)
    self._driver_timer.setSingleShot(True)
    self._driver_timer.setInterval(40)
    self._driver_timer.timeout.connect(self._rebuild_view)
    self._wheel_timer = QtCore.QTimer(self)
    self._wheel_timer.setSingleShot(True)
    self._wheel_timer.setInterval(60)
    self._wheel_timer.timeout.connect(self._preview_wheels)
    self.car = None             # carfolder.CarProject
    self.layout = None          # carphysics.PhysicsLayout from data/
    self.import_notes = []      # (level, message, target) kept in Issues
    self._build_actions()
    self._build_ui()
    self._refresh_timer = QtCore.QTimer(self, singleShot=True, interval=150)
    self._refresh_timer.timeout.connect(self._rebuild_view)
    self._issues_timer = QtCore.QTimer(self, singleShot=True, interval=400)
    self._issues_timer.timeout.connect(self._refresh_issues)
    # Live updates: any save of a file in the car's data folder (from the
    # Car data window or any text editor) rebuilds the car, like CM.
    # Polling file times is used instead of QFileSystemWatcher, which on
    # Windows stops reporting after editors replace files a few times.
    self._data_snapshot = None
    self._data_pending = None
    self._poll_timer = QtCore.QTimer(self, interval=400)
    self._poll_timer.timeout.connect(self._poll_data)
    self._poll_timer.timeout.connect(self._poll_skin)
    self._skin_snapshot = None
    self._poll_timer.start()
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
    self.a_car = self._act('Car structure…', self.open_car_window, 'Ctrl+K',
                           'Wheels, suspension and steering nodes')
    self.a_data = self._act('Car data…', self.open_data_window, 'Ctrl+D',
                            'Edit car.ini, engine.ini, suspensions.ini, …')
    self.a_wheels = self._act('Wheel placement…', self.open_wheel_window,
                              'Ctrl+Shift+W',
                              'Wheel offset, track, height and body position '
                              '(car.ini, suspensions.ini) with live preview')
    self.a_driver = self._act('Driver position…', self.open_driver_window,
                              'Ctrl+Shift+D',
                              'Move the driver in the car (driver_base_pos.knh, '
                              'steer.ksanim) with live preview')
    self.a_show_driver = self._act('Show driver', self._toggle_driver, None,
                                   'Draw the driver from content/driver, posed '
                                   'as in the game')
    self.a_show_driver.setCheckable(True)
    self.a_show_driver.setChecked(True)
    self.a_orient = self._act('Fix inside-out surfaces', self.fix_inside_out,
                              None, 'Turn surfaces that face into the car the '
                              'right way out and remove mirrored transforms')
    self.a_game_light = self._act('Game-like shading', self._toggle_game_light,
                                  None, 'Light like Assetto Corsa: texture '
                                  'values as they are, strong ambient light. '
                                  'Off = the previous physically based look')
    self.a_game_light.setCheckable(True)
    self.a_game_light.setChecked(True)
    self.a_cull = self._act('Hide back faces (as in game)', self._toggle_cull,
                            None, 'The game draws only the front of each '
                            'triangle; off = draw both sides')
    self.a_cull.setCheckable(True)
    self.a_cull.setChecked(True)
    self.a_backups = self._act('KN5 backups to keep…', self._set_backups_kept,
                               None, 'How many timestamped KN5 backups Export '
                               'keeps next to the model')
    self.a_save_car = self._act('Save car mod as…', self.save_car_as,
                                'Ctrl+Shift+S',
                                'Choose where the car folder is saved')
    self.a_open_car = self._act('Open car folder…', self.open_car_dialog,
                                'Ctrl+Shift+O', 'Open a car mod from the game')
    self.a_show_car = self._act('Show car folder', self._show_car_folder)
    self.a_base = self._act('Build car base from another car…',
                            self.build_car_base, 'Ctrl+B',
                            'Physics from any car (data/ or data.acd), '
                            'fitted to this model')
    self.a_align = self._act('Align wheels to physics data',
                             self._toggle_align, None,
                             'Show the wheels where the game puts them '
                             '(suspensions.ini, car.ini)')
    self.a_ghosts = self._act('Show physics tyres', self._toggle_ghosts, None,
                              'Translucent tyres with the size from '
                              'tyres.ini at the physics positions')
    self.a_sag = self._act('Include spring sag', self._toggle_sag, None,
                           'Lower the car by the static spring deflection '
                           '(static load on the springs)')
    for a in (self.a_align, self.a_ghosts, self.a_sag):
      a.setCheckable(True)
      a.setChecked(True)

    mb = self.menuBar()
    m = mb.addMenu('&File')
    for a in (self.a_open_fbx, self.a_open_kn5, self.a_open_car, None,
              self.a_reimport, self.a_save, self.a_save_car, self.a_export,
              self.a_backups, None, self.a_quit):
      m.addSeparator() if a is None else m.addAction(a)
    self.m_view = mb.addMenu('&View')
    for a in (self.a_fit, self.a_tex, self.a_lit, self.a_shadows,
              self.a_ground, self.a_sky, self.a_wire, self.a_game_light,
              self.a_cull, self.a_shot):
      self.m_view.addAction(a)
    self.m_view.addSeparator()
    m_car = mb.addMenu('&Car')
    for a in (self.a_car, self.a_data, self.a_wheels, self.a_driver,
              self.a_base, None,
              self.a_align,
              self.a_sag,
              self.a_ghosts, self.a_show_driver,
              None, self.a_orient,
              None, self.a_save_car, self.a_open_car, self.a_show_car):
      m_car.addSeparator() if a is None else m_car.addAction(a)
    mb.addMenu('&Help').addAction(self.a_about)

    tb = self.addToolBar('Main')
    tb.setObjectName('main_toolbar')
    tb.setMovable(False)
    self._main_tb = tb
    for a in (self.a_open_fbx, self.a_open_kn5, self.a_reimport, None,
              self.a_save, self.a_export, None, self.a_car, self.a_data, self.a_wheels,
              self.a_driver, None,
              self.a_fit, self.a_tex,
              self.a_lit, self.a_shadows, self.a_ground, self.a_sky,
              self.a_wire):
      tb.addSeparator() if a is None else tb.addAction(a)
    tb.addSeparator()
    tb.addWidget(QtWidgets.QLabel(' Skin: '))
    self.skin_box = QtWidgets.QComboBox()
    self.skin_box.setMinimumContentsLength(16)
    self.skin_box.setToolTip('Textures from skins/<name> replace the model\'s '
                             'textures of the same name, as in the game')
    self.skin_box.currentIndexChanged.connect(lambda *_: self._refresh_textures())
    tb.addWidget(self.skin_box)

  def _fill_skins(self):
    self.skin_box.blockSignals(True)
    current = self.skin_box.currentText()
    self.skin_box.clear()
    self.skin_box.addItem('(none)', None)
    if self.car is not None:
      skins = os.path.join(self.car.work_dir, 'skins')
      try:
        names = sorted(n for n in os.listdir(skins)
                       if os.path.isdir(os.path.join(skins, n)))
      except OSError:
        names = []
      for n in names:
        self.skin_box.addItem(n, os.path.join(skins, n))
      i = self.skin_box.findText(current)
      self.skin_box.setCurrentIndex(i if i >= 0 else
                                    (1 if self.skin_box.count() > 1 else 0))
    self.skin_box.setEnabled(self.skin_box.count() > 1)
    self.skin_box.blockSignals(False)

  def _dock(self, title, widget, area, name):
    d = QtWidgets.QDockWidget(title, self)
    d.setObjectName(name)
    d.setWidget(widget)
    self.addDockWidget(area, d)
    self.m_view.addAction(d.toggleViewAction())
    return d

  def _build_ui(self):
    self.view = viewer.ModelView()
    self.view.mesh_clicked.connect(self._viewport_clicked)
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
    self.pick_bar = QtWidgets.QFrame(self.view)
    self.pick_bar.setAutoFillBackground(True)
    self.pick_bar.setFrameShape(QtWidgets.QFrame.StyledPanel)
    self.pick_bar.setFixedWidth(292)
    self.pick_bar.move(12, 12)
    bar = QtWidgets.QVBoxLayout(self.pick_bar)
    bar.setContentsMargins(10, 7, 10, 9)
    self.pick_name = QtWidgets.QLabel()
    self.pick_name.setTextFormat(Qt.PlainText)
    bar.addWidget(self.pick_name)
    row = QtWidgets.QHBoxLayout()
    row.addWidget(QtWidgets.QLabel('Material'))
    self.pick_material = panels.SearchCombo()
    self.pick_material.setPlaceholderText("Mixed materials")
    self.pick_material.setMinimumWidth(0)
    self.pick_material.setSizePolicy(QtWidgets.QSizePolicy.Ignored,
                                     QtWidgets.QSizePolicy.Fixed)
    self.pick_material.activated.connect(self._assign_material)
    self.pick_material.setToolTip('Assign to all selected meshes. Ctrl+click to toggle a mesh.')
    row.addWidget(self.pick_material, 1)
    bar.addLayout(row)
    self.pick_bar.hide()
    self.node_panel.edit_material.connect(self._open_material)
    self.mat_panel.changed.connect(self._material_changed)
    self.mat_panel.preview.connect(self.view.preview_material)
    self.mat_panel.colour_preview.connect(self.view.preview_colour)
    self.props = QtWidgets.QStackedWidget()
    self.props_empty = QtWidgets.QLabel('Select something in the scene, '
                                        'materials or textures.')
    self.props_empty.setAlignment(Qt.AlignCenter)
    self.props_empty.setWordWrap(True)
    self.props_empty.setStyleSheet('color: palette(placeholder-text);')
    self.multi_panel = QtWidgets.QWidget()
    multi = QtWidgets.QVBoxLayout(self.multi_panel)
    self.multi_title = QtWidgets.QLabel()
    multi.addWidget(self.multi_title)
    multi.addWidget(QtWidgets.QLabel('Material for all selected meshes'))
    self.multi_material = panels.SearchCombo()
    self.multi_material.setModel(self.pick_material.model())
    self.multi_material.setPlaceholderText('Mixed materials')
    self.multi_material.activated.connect(self._assign_material)
    multi.addWidget(self.multi_material)
    self.multi_edit = QtWidgets.QPushButton('Edit')
    self.multi_edit.clicked.connect(
      lambda: self._open_material(self.multi_material.currentIndex()))
    multi.addWidget(self.multi_edit)
    multi.addStretch()
    for wdg in (self.props_empty, self.multi_panel, self.node_panel, self.mat_panel,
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
    self.car_label = QtWidgets.QLabel()
    self.car_label.setStyleSheet('color: palette(placeholder-text);')
    self.statusBar().addWidget(self.car_label)

  # Title / state -----------------------------------------------------------
  def _update_title(self):
    name = os.path.basename(self.source) if self.source else 'untitled'
    star = ' •' if self.dirty else ''
    self.setWindowTitle(f'{name}{star} — {APP}' if self.model else APP)

  def _update_actions(self):
    has = self.model is not None
    for a in (self.a_save, self.a_save_car, self.a_export, self.a_fit, self.a_shot,
              self.a_car, self.a_orient):
      a.setEnabled(has)
    for a in (self.a_data, self.a_wheels, self.a_show_car, self.a_base):
      a.setEnabled(has and self.car is not None)
    self.a_driver.setEnabled(has and self.car is not None and
                             self.car_driver is not None and self.car_driver.ok)
    self.a_show_driver.setEnabled(self._driver_model is not None)
    for a in (self.a_align, self.a_ghosts, self.a_sag):
      a.setEnabled(has and self.layout is not None)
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
      from .. import kseditor
      scene = fbx.load(path, force_up=up, scale_override=scale)
      model, notes = convert.scene_to_kn5(scene)
      ks = kseditor.ini_path(path)
      ks_lines = []
      if ks:
        # Materials and node settings made in ksEditor for this FBX
        rep_ = kseditor.apply(model, ks, path)
        ks_lines = kseditor.report_lines(rep_, ks)
        model.import_report = _ks_merge_report(model.import_report, rep_)
      imported = {t.name for t in model.textures}
      if saved:
        project.apply(model, saved)
      return model, ks_lines + notes + scene.warnings, imported, saved

    def done(res):
      model, notes, imported, saved_ = res
      self.fbx_options = (up, scale)
      self.export_path = (saved_ or {}).get('export_path')
      folder = (saved_ or {}).get('car_folder')
      stem = os.path.splitext(os.path.basename(path))[0]
      if folder and os.path.isdir(folder):
        self.car = carfolder.CarProject.open_folder(folder)
        mf = (saved_ or {}).get('car_model_file')
        if mf:
          self.car.model_file = mf
      else:
        self.car = carfolder.CarProject.create_temp(stem)
      report = getattr(model, 'import_report', None)
      self.import_notes = [('info', n, '') for n in notes]
      self._set_model(model, path, 'fbx', imported)
      msg = f'Imported {os.path.basename(path)}'
      if saved_:
        msg += ' (saved settings applied)'
      self.statusBar().showMessage(msg, 6000)
      self._show_import_report(report)

    self._run(f'Importing {os.path.basename(path)}…', job, on_result=done)

  def open_kn5(self, path, car=None):
    self.settings.setValue('last_dir', os.path.dirname(path))

    def done(m):
      folder = os.path.dirname(os.path.abspath(path))
      self.car = car or (carfolder.CarProject.open_folder(folder)
                         if carfolder.is_car_folder(folder) and
                         os.path.isdir(os.path.join(folder, 'data'))
                         else None)
      if self.car is not None:
        self.car.model_file = os.path.basename(path)
      self.import_notes = []
      self._set_model(m, path, 'kn5', set())
    self._run(f'Opening {os.path.basename(path)}…', kn5.read, path,
              on_result=done)

  def open_car_dialog(self):
    if not self._confirm_discard():
      return
    start = self.settings.value('ac_dir') or carfolder.find_ac_dir() or ''
    start = carfolder.cars_dir(start) if carfolder.is_ac_dir(start) else start
    d = QtWidgets.QFileDialog.getExistingDirectory(self, 'Open car folder',
                                                   start)
    if not d:
      return
    model = carfolder.find_model(d)
    if not model:
      QtWidgets.QMessageBox.warning(self, 'Open car folder',
                                    'No .kn5 model was found in this folder.')
      return
    self.open_kn5(model, car=carfolder.CarProject.open_folder(d))

  def _show_import_report(self, report):
    if report is None:
      return
    lines = convert.report_lines(report)
    if not lines:
      self.import_notes.insert(0, ('ok', 'All materials and textures are OK.',
                                   ''))
      self._refresh_issues()
      self.statusBar().showMessage(
        'Imported: all materials and textures are OK.', 8000)
      return
    for line in lines:
      self.import_notes.insert(0, ('warning', line, ''))
    self._refresh_issues()
    box = QtWidgets.QMessageBox(self)
    box.setIcon(QtWidgets.QMessageBox.Warning)
    box.setWindowTitle('Import: materials and textures')
    box.setText('Some objects have no material or are missing textures.')
    box.setInformativeText(
      'Placeholders (black/magenta checker) were created and assigned so the '
      'engine does not complain and the game starts. Replace them in the '
      'Materials and Textures tabs.')
    box.setDetailedText('\n'.join(lines))
    box.exec()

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
    if kind == 'kn5' and not keep_camera:
      self.export_path = None
    self.source_kind = kind
    self.imported_textures = imported
    self._set_dirty(False)
    self.center.setCurrentIndex(1)
    self._fill_tree()
    self._fill_materials()
    self._fill_textures()
    self.props.setCurrentWidget(self.props_empty)
    self.issues.clear()
    self._compute_physics()
    self._fill_skins()
    self._rebuild_view(keep_camera=keep_camera)
    self._refresh_issues()
    self._update_actions()
    self._refresh_car_window()
    self._update_car_label()
    self._check_car_health()
    if self.data_window is not None and self.data_window.isVisible() and \
        self.car is not None:
      self.data_window.set_folder(self.car.data_dir, self.car.car_id)
    self._sync_wheel_window()
    self._sync_driver_window()

  # Saving ------------------------------------------------------------------
  def _settings_payload(self):
    up, scale = self.fbx_options
    return {'import': {'up': up, 'scale': scale},
            'export_path': self.export_path}

  def _prepare_car_output(self, *, car=False, fit=False):
    if not car and self.car and self.car.saved:
      main = carfolder.lods_model(self.car.work_dir)
      car = bool(main and main.lower() == self.car.model_file.lower())
    ready, notes = carbase.prepare_export(self.model, car=car, fit=fit)
    if notes:
      self.import_notes.extend(('info', text, '') for text in notes)
      self._set_model(ready, self.source, self.source_kind,
                      self.imported_textures, keep_camera=True)
      self._set_dirty(True)
    return notes

  def _repair_data(self, path, *, car=False):
    from .. import datarepair
    report = datarepair.repair(self.model, path, car=car)
    self.import_notes = [item for item in self.import_notes
                         if not item[1].startswith('[data] ')]
    self.import_notes.extend((level, '[data] ' + text, '') for level, text in report)
    self._refresh_issues()
    if report:
      self.d_issues.show()
      self.d_issues.raise_()
    return report

  def save(self):
    if not self.model:
      return False
    try:
      if self.source_kind == 'fbx':
        if self.car is not None and not self.car.saved:
          if not self.save_car_as():
            return False
        elif self.car is not None:
          self._prepare_car_output(car=True)
          self._repair_data(self.car.model_path, car=True)
          self.car.write_model(self.model)
        self._save_fbx_settings()
        where = self.car.work_dir if self.car else self.source
        self.statusBar().showMessage(f'Saved to {where}', 8000)
      else:
        self._prepare_car_output()
        self._repair_data(self.source)
        bak = self.source + '.bak'
        if not os.path.exists(bak):
          shutil.copy2(self.source, bak)
        kn5.write(self.model, self.source)
        self.statusBar().showMessage(
          f'Saved {os.path.basename(self.source)} (original kept as .bak)',
          6000)
    except carbase.BaseError as exc:
      QtWidgets.QMessageBox.warning(self, 'Save', str(exc))
      return False
    except Exception as exc:
      self._error('Save', f'{exc}\n\n{traceback.format_exc()}')
      return False
    self._check_car_health()
    self._set_dirty(False)
    return True

  def _save_fbx_settings(self):
    sp = project.settings_path(self.source)
    project.save(sp, self.model, self.imported_textures)
    data = project.load(sp)
    data.update(self._settings_payload())
    if self.car is not None and self.car.saved:
      data['car_folder'] = self.car.work_dir
      data['car_model_file'] = self.car.model_file
    import json
    with open(sp, 'w', encoding='utf-8') as fp:
      json.dump(data, fp, indent=1)

  def save_car_as(self):
    if not self.model:
      return False
    if self.car is None:
      stem = os.path.splitext(os.path.basename(self.source or 'car'))[0]
      self.car = carfolder.CarProject.create_temp(stem)
    from .. import universal
    from .save_car import SaveCarDialog
    stem = os.path.splitext(os.path.basename(self.source or ''))[0]
    dlg = SaveCarDialog(self, self.car, self.settings, display_name=stem)
    if dlg.exec() != QtWidgets.QDialog.Accepted:
      return False
    o = dlg.options()
    QtWidgets.QApplication.setOverrideCursor(Qt.WaitCursor)
    try:
      base = None
      if o['donor'] == '' and universal.is_new(o['dest']):
        self.car, self.model, base = universal.create(
          self.model, o['dest'], o['model_file'], o['name'], o['brand'], self.car)
        path = self.car.model_path
        if self.source_kind == 'kn5':
          self.source = path
        self._set_model(self.model, self.source, self.source_kind,
                        self.imported_textures, keep_camera=True)
      else:
        self._prepare_car_output(car=True, fit=o['donor'] is not None)
        if not self.car.saved:
          self._fill_ui_car(o)
        check_data = o['donor'] is None and not universal.is_new(o['dest'])
        path = self.car.save_to(o['dest'], self.model, o['model_file'],
                                before_write=self._repair_data if check_data else None)
        if o['donor'] is not None:
          base = carbase.build_base(self.model, self.car.work_dir,
                                    o['donor'] or None, self.car.model_file,
                                    o['name'] or None)
          self._repair_data(path, car=True)
      self._write_preview()
    except carbase.BaseError as exc:
      QtWidgets.QApplication.restoreOverrideCursor()
      QtWidgets.QMessageBox.warning(self, 'Save car mod', str(exc))
      return False
    except Exception as exc:
      QtWidgets.QApplication.restoreOverrideCursor()
      self._error('Save car mod', f'{exc}\n\n{traceback.format_exc()}')
      return False
    QtWidgets.QApplication.restoreOverrideCursor()
    if self.source_kind == 'fbx':
      self._save_fbx_settings()
    self._set_dirty(False)
    self._update_car_label()
    self._fill_skins()
    self._physics_changed()
    self.statusBar().showMessage(f'Car saved: {path}', 10000)
    if base is not None:
      self._show_base_report(base)
    self._check_car_health(ask=True)
    if self.data_window is not None and self.data_window.isVisible():
      self.data_window.set_folder(self.car.data_dir, self.car.car_id)
    self._sync_wheel_window()
    self._sync_driver_window()
    return True

  def build_car_base(self):
    if self.model is None or self.car is None:
      return
    box = QtWidgets.QMessageBox(self)
    box.setWindowTitle('Build car base')
    box.setText(f'Rebuild the physics of {self.car.car_id}, fitted to this '
                'model?\n\nClean base: only the files the game needs, '
                'nothing from other cars (plain RWD road car, tune it in Car '
                'data).\nFrom another car: that car\'s physics.\n\nThe '
                'current data folder is kept as data_backup_<date>.')
    b_clean = box.addButton('Clean base', QtWidgets.QMessageBox.AcceptRole)
    b_donor = box.addButton('From another car…',
                            QtWidgets.QMessageBox.ActionRole)
    box.addButton(QtWidgets.QMessageBox.Cancel)
    box.exec()
    if box.clickedButton() is b_clean:
      donor = None
    elif box.clickedButton() is b_donor:
      start = self.settings.value('ac_dir') or carfolder.find_ac_dir() or ''
      start = carfolder.cars_dir(start) if carfolder.is_ac_dir(start) else ''
      donor = QtWidgets.QFileDialog.getExistingDirectory(
        self, 'Base car (its physics is fitted to this model)', start)
      if not donor:
        return
    else:
      return
    QtWidgets.QApplication.setOverrideCursor(Qt.WaitCursor)
    try:
      self._prepare_car_output(fit=True)
      if self.car.saved:
        self.car.write_model(self.model)
      rep = carbase.build_base(self.model, self.car.work_dir, donor,
                               self.car.model_file)
    except carbase.BaseError as exc:
      QtWidgets.QApplication.restoreOverrideCursor()
      QtWidgets.QMessageBox.warning(self, 'Build car base', str(exc))
      return
    except Exception as exc:
      QtWidgets.QApplication.restoreOverrideCursor()
      self._error('Build car base', f'{exc}\n\n{traceback.format_exc()}')
      return
    QtWidgets.QApplication.restoreOverrideCursor()
    self._physics_changed()
    if self.data_window is not None and self.data_window.isVisible():
      self.data_window.set_folder(self.car.data_dir, self.car.car_id)
    self._sync_wheel_window()
    self._sync_driver_window()
    self._show_base_report(rep)
    self._check_car_health()

  def _show_base_report(self, rep):
    lines = [f'Source: {rep["source"]}'] + rep['notes']
    if rep['copied']:
      lines.append('Files: ' + ', '.join(rep['copied']))
    if rep['backup']:
      lines.append(f'Old data kept in {os.path.basename(rep["backup"])}')
    for line in rep['notes']:
      self.import_notes.append(('info', line, ''))
    box = QtWidgets.QMessageBox(self)
    box.setIcon(QtWidgets.QMessageBox.Information)
    box.setWindowTitle('Car base built')
    box.setText('The car base was rebuilt and fitted to the model. Physics '
                '(engine, gearbox, tyres, mass) comes from the base car; '
                'tune it in Car › Car data.')
    box.setDetailedText('\n'.join(lines))
    box.exec()

  def _check_car_health(self, ask=False):
    """Problems that would make the game crash on this car."""
    if self.car is None or not self.car.saved:
      return []
    problems = carbase.check_folder(self.car.work_dir)
    if self.model is not None:
      problems += carbase.missing_references(self.model, self.car.work_dir)
    self.import_notes = [n for n in self.import_notes
                         if not n[1].startswith('[car] ')]
    for level, text in problems:
      self.import_notes.insert(0, (level, '[car] ' + text, ''))
    self._refresh_issues()
    errors = [t for lv, t in problems if lv == 'error']
    if errors and ask:
      r = QtWidgets.QMessageBox.warning(
        self, 'The game will crash on this car',
        'This car cannot be loaded by the game yet:\n\n• ' +
        '\n• '.join(errors[:8]) +
        '\n\nBuild the car base from another car now?',
        QtWidgets.QMessageBox.Yes | QtWidgets.QMessageBox.No)
      if r == QtWidgets.QMessageBox.Yes:
        self.build_car_base()
    return problems

  def _fill_ui_car(self, o):
    import json
    p = os.path.join(self.car.work_dir, 'ui', 'ui_car.json')
    try:
      with open(p, encoding='utf-8-sig') as fp:
        data = json.load(fp)
    except (OSError, ValueError):
      data = carfolder.default_ui_car(o['name'])
    if o['name']:
      data['name'] = o['name']
    if o['brand']:
      data['brand'] = o['brand']
    with open(p, 'w', encoding='utf-8') as fp:
      json.dump(data, fp, indent=2, ensure_ascii=False)

  def _write_preview(self):
    """A preview.jpg for skins that have none, from the viewport."""
    skins = os.path.join(self.car.work_dir, 'skins')
    try:
      names = [n for n in os.listdir(skins)
               if os.path.isdir(os.path.join(skins, n))]
    except OSError:
      return
    img = None
    for n in names:
      p = os.path.join(skins, n, 'preview.jpg')
      if not os.path.exists(p):
        if img is None:
          img = self.view.grabFramebuffer()
        img.save(p, 'JPG', 90)

  def _update_car_label(self):
    if self.car is None:
      self.car_label.setText('')
      return
    state = '' if self.car.saved else ' (temporary — Save to choose where)'
    self.car_label.setText(f'Car folder: {self.car.work_dir}{state}')

  def _show_car_folder(self):
    if self.car is not None:
      QtGui.QDesktopServices.openUrl(
        QtCore.QUrl.fromLocalFile(self.car.work_dir))

  def open_wheel_window(self):
    if self.car is None or self.model is None:
      return
    from .wheel_window import WheelWindow
    if self.wheel_window is None:
      w = WheelWindow(self)
      w.preview.connect(self._wheel_timer.start)
      w.saved.connect(self._wheels_saved)
      w.reverted.connect(self._physics_changed)
      w.conflict_check = self._wheel_conflict
      self.wheel_window = w
    if not self.wheel_window.dirty or \
        self.wheel_window.setup.data_dir != self.car.data_dir:
      self.wheel_window.set_folder(self.car.data_dir, self.car.car_id)
    if not self.a_align.isChecked():
      self.a_align.setChecked(True)
      self._rebuild_view()
    self.wheel_window.show()
    self.wheel_window.raise_()
    self.wheel_window.activateWindow()

  def _sync_wheel_window(self):
    """Another car (or its data) was loaded: show its values."""
    w = self.wheel_window
    if w is not None and w.isVisible() and self.car is not None:
      was_dirty = w.dirty
      w.set_folder(self.car.data_dir, self.car.car_id)
      if was_dirty:
        self._physics_changed()
        self.statusBar().showMessage('Unsaved wheel placement edits were '
                                     'discarded for the newly loaded car.', 8000)

  def _preview_wheels(self):
    self._compute_physics(driver=False)
    self._rebuild_view()

  def _wheels_saved(self):
    if self.data_window is not None and self.data_window.isVisible():
      self.data_window.reload_clean_files()
    self._physics_changed()

  def _wheel_conflict(self, names):
    dw = self.data_window
    if dw is None:
      return None
    busy = [n for n in names
            if any(os.path.basename(p).lower() == n.lower() for p in dw.dirty)]
    if not busy:
      return None
    return (f'{", ".join(busy)} also has unsaved edits in Car data. Saving here '
            'writes the file now; Car data would overwrite it if saved later. '
            'Save anyway?')

  def open_data_window(self):
    if self.car is None:
      return
    data = self.car.data_dir
    os.makedirs(data, exist_ok=True)
    files = [f for f in os.listdir(data) if not f.lower().endswith('.bak')]
    if len(files) <= 1:     # only lods.ini
      r = QtWidgets.QMessageBox.question(
        self, 'Car data',
        'This car has no physics data yet. Copy it from another car '
        '(its unpacked data folder)?')
      if r == QtWidgets.QMessageBox.Yes:
        start = self.settings.value('ac_dir') or carfolder.find_ac_dir() or ''
        start = carfolder.cars_dir(start) if carfolder.is_ac_dir(start) else ''
        d = QtWidgets.QFileDialog.getExistingDirectory(self, 'Donor car',
                                                       start)
        if d:
          try:
            done = carfolder.copy_donor(d, self.car.work_dir)
            carfolder.write_lods(self.car.work_dir, self.car.model_file)
            self.statusBar().showMessage(
              f'Copied {len(done)} file(s) from {os.path.basename(d)}', 8000)
            self._physics_changed()
          except FileNotFoundError as exc:
            QtWidgets.QMessageBox.warning(self, 'Car data', str(exc))
    from .data_window import DataWindow
    if self.data_window is None:
      self.data_window = DataWindow(self)
      self.data_window.data_changed.connect(self._physics_changed)
    self.data_window.set_folder(data, self.car.car_id)
    self.data_window.show()
    self.data_window.raise_()
    self.data_window.activateWindow()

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
    default = carfolder.export_default(self.source, self.car, self.export_path)
    path, _ = QtWidgets.QFileDialog.getSaveFileName(
      self, 'Export KN5', default, 'KN5 models (*.kn5)')
    if not path:
      return
    try:
      fixes = self._prepare_car_output()
      report = [('info', text) for text in fixes]
      with carfolder.staged_export(self.model, path) as backup:
        if backup:
          report.append(('info', f'KN5 backup: {backup}'))
        report.extend(self._repair_data(path))
      keep = self._backups_kept()
      removed, failed = carfolder.prune_backups(path, keep)
      if removed:
        report.append(('info', f'Removed {len(removed)} older KN5 backup(s), '
                       f'keeping the newest {keep} (File > KN5 backups to '
                       'keep): ' + ', '.join(os.path.basename(p) for p in removed)))
      for p in failed:
        report.append(('warning', f'Could not delete the old backup {p}'))
    except carbase.BaseError as exc:
      QtWidgets.QMessageBox.warning(self, 'Export KN5', str(exc))
      return False
    except Exception as exc:
      self._error('Export KN5', f'{exc}\n\n{traceback.format_exc()}')
      return
    self._check_car_health()
    self.export_path = path
    if self.source_kind == 'fbx':
      self._set_dirty(True)  # export path is part of the settings
    size = os.path.getsize(path) / (1024 * 1024)
    self.statusBar().showMessage(f'Exported {path} ({size:.1f} MB)', 8000)
    self._show_export_report(path, report)

  def _show_export_report(self, path, report):
    from pathlib import Path
    from .export_report import ExportReport
    folder = Path(path).parent
    names = {node.name for node, _, _ in self.model.root.walk()}
    if all('WHEEL_' + c in names for c in carcheck.CORNERS):
      report.extend(carbase.check_folder(folder))
      report.extend(carbase.missing_references(self.model, folder))
      if not (folder / 'collider.kn5').is_file():
        report.append(('warning', 'Missing collider.kn5. Use Save car mod as to create a car folder.'))
      if not (folder / 'sfx' / (folder.name + '.bank')).is_file():
        report.append(('warning', f'Missing sfx/{folder.name}.bank. Check the car sound.'))
      if not (folder / 'sfx/GUIDs.txt').is_file():
        report.append(('warning', 'Missing sfx/GUIDs.txt. Check sound event mappings.'))
    ExportReport(self, path, report, run_validation(self.model)).exec()

  # Scene tree --------------------------------------------------------------
  def _fill_tree(self):
    self.pick_bar.hide()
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

  def _viewport_clicked(self, node, toggle=False):
    if node is None:
      if not toggle:
        self.tree.clearSelection()
        self._tree_selected()
      return
    item = self._node_items.get(id(node))
    if item is None:
      return
    self.tree_filter.clear()
    self.d_scene.show()
    self.d_scene.raise_()
    self.d_props.show()
    self.d_props.raise_()
    with QtCore.QSignalBlocker(self.tree):
      if not toggle:
        self.tree.clearSelection()
      self.tree.setCurrentItem(item, 0, QtCore.QItemSelectionModel.NoUpdate)
      item.setSelected(not item.isSelected())
      self.tree.scrollToItem(item)
    self._tree_selected()

  def _show_mesh_material(self, nodes):
    title = nodes[0].name if len(nodes) == 1 else f'{len(nodes)} meshes selected'
    self.pick_name.setText(self.pick_name.fontMetrics().elidedText(
      title, Qt.ElideMiddle, 268))
    self.pick_name.setToolTip(title)
    self.multi_title.setText(title)
    self.pick_material.clear()
    self.pick_material.addItems([f'{m.name}  ({m.shader})' for m in self.model.materials])
    indices = {n.material for n in nodes}
    self._sync_material(indices.pop() if len(indices) == 1 else -1)
    self.pick_bar.adjustSize()
    self.pick_bar.show()

  def _sync_material(self, index):
    self.pick_material.setCurrentIndex(index)
    self.multi_material.setCurrentIndex(index)
    self.multi_edit.setEnabled(self.multi_material.currentIndex() >= 0)

  def _assign_material(self, index):
    nodes = self._selected_nodes()
    if not nodes or not all(n.is_mesh for n in nodes) or not 0 <= index < len(self.model.materials):
      return
    if len(nodes) == 1:
      self.node_panel.material.setCurrentIndex(index)
      return
    self._sync_material(index)
    if all(n.material == index for n in nodes):
      return
    for node in nodes:
      node.material = index
      self._node_items[id(node)].setText(1, self.model.materials[index].name)
    self._set_dirty(True)
    self._refresh_timer.start()
    self._issues_timer.start()

  def _tree_selected(self):
    self.pick_bar.hide()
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
      if nodes[0].is_mesh:
        self._show_mesh_material(nodes)
    elif nodes and all(n.is_mesh for n in nodes):
      self._show_mesh_material(nodes)
      self.props.setCurrentWidget(self.multi_panel)
    elif nodes:
      self.props_empty.setText(f'{len(nodes)} nodes selected')
      self.props.setCurrentWidget(self.props_empty)
    else:
      self.props_empty.setText('Select something in the scene, materials or textures.')
      self.props.setCurrentWidget(self.props_empty)

  def _node_changed(self, kind):
    node = self.node_panel.node
    if node.is_mesh and kind == 'name':
      self._show_mesh_material([node])
    it = self._node_items.get(id(node))
    if it is not None:
      it.setText(0, node.name)
      if node.is_mesh and 0 <= node.material < len(self.model.materials):
        it.setText(1, self.model.materials[node.material].name)
      it.setForeground(0, QtGui.QBrush(
        QtGui.QColor(130, 130, 130) if node.is_mesh and not node.visible
        else self.palette().color(QtGui.QPalette.Text)))
    if kind == 'material':
      self._sync_material(node.material)
      self._refresh_timer.start()
    self._set_dirty(True)
    self._issues_timer.start()
    if kind == 'name' and self.car_window is not None and \
        self.car_window.isVisible():
      self.car_window.refresh()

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
    self.pick_bar.hide()
    self.mat_panel.show_material(self.model.materials[i], self.model)
    self.props.setCurrentWidget(self.mat_panel)
    # Show the actual surface colour while editing the material.
    self.view.set_selected(set())

  def _open_material(self, idx):
    if 0 <= idx < len(self.model.materials):
      self.d_mats.show()
      self.d_mats.raise_()
      self.d_props.show()
      self.d_props.raise_()
      # Edit must reopen Properties even when this row is already current.
      with QtCore.QSignalBlocker(self.mat_list):
        self.mat_list.setCurrentRow(idx)
      self._material_selected()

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
    if kind == 'colour':
      tex = self.model.texture(m.texture('txDiffuse'))
      item = next((self.tex_list.item(row) for row in range(self.tex_list.count())
                   if self.tex_list.item(row).data(ROLE_OBJ) is tex), None)
      self._texture_item(tex, item)
    if kind in ('textures', 'shader', 'colour'):
      self._refresh_textures()
    if kind in ('render', 'shader'):
      self.view.materials_changed()
    else:
      self.view.update()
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
  def _texture_item(self, t, it=None):
    if it is None:
      it = QtWidgets.QListWidgetItem(self.tex_list)
    res = viewer.decode_texture(t.data)
    it.setText(
      f'{t.name}\n{len(t.data) / 1024:,.0f} KB' +
      (f' · {res[0]}×{res[1]}' if res else ''))
    if res:
      w, h, rgba = res
      img = QtGui.QImage(rgba, w, h, 4 * w,
                         QtGui.QImage.Format_RGBA8888).scaled(
        40, 40, Qt.KeepAspectRatio, Qt.SmoothTransformation)
      it.setIcon(QtGui.QIcon(QtGui.QPixmap.fromImage(img)))
    it.setData(ROLE_OBJ, t)
    return it

  def _fill_textures(self, select=None):
    self.tex_list.clear()
    for t in self.model.textures:
      it = self._texture_item(t)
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
      self._refresh_textures()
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
      self._refresh_textures()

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
    self._refresh_textures()
    self._issues_timer.start()

  # Viewport ----------------------------------------------------------------
  def _snapshot_skin(self):
    folder = self.skin_box.currentData()
    if not folder:
      return None
    try:
      snapshot = {}
      with os.scandir(folder) as entries:
        for entry in entries:
          if entry.is_file():
            st = entry.stat()
            snapshot[entry.name] = (st.st_mtime_ns, st.st_size)
      return snapshot
    except OSError:
      return None

  def _poll_skin(self):
    if self.model is None or not self.view.scene:
      return
    snapshot = self._snapshot_skin()
    if snapshot != self._skin_snapshot:
      self._refresh_textures()

  def _refresh_textures(self):
    if self.view.scene is None:
      return
    self._skin_snapshot = self._snapshot_skin()
    viewer.decode_textures(self.view.scene, self.model, self.skin_box.currentData())
    self.view.set_textures(self.view.scene.decoded)
    self.mat_panel.set_skin_overrides(self.view.scene.skin_overrides)

  def _snapshot_data(self):
    """{file name: (mtime_ns, size)} of the car's data files."""
    if self.car is None:
      return None
    out = {}
    try:
      with os.scandir(self.car.data_dir) as it:
        for e in it:
          if e.is_file() and e.name.lower().endswith(('.ini', '.lut', '.rto')):
            st = e.stat()
            out[e.name.lower()] = (st.st_mtime_ns, st.st_size)
    except OSError:
      return None
    return out

  def _watch_data(self):
    """Remembers the current state of the data folder."""
    self._data_snapshot = self._snapshot_data()
    self._data_pending = None

  def _poll_data(self):
    if self.car is None or self.model is None:
      return
    snap = self._snapshot_data()
    if snap is None or snap == self._data_snapshot:
      self._data_pending = None
      return
    # Wait until the files stop changing (editors write in several steps)
    if snap != self._data_pending:
      self._data_pending = snap
      return
    self._data_snapshot = snap
    self._data_pending = None
    try:
      if self.data_window is not None and self.data_window.isVisible():
        self.data_window.reload_clean_files()
      self._physics_changed()
    except Exception as exc:     # never stop polling because of one bad save
      self.statusBar().showMessage(f'Could not apply car data: {exc}', 8000)

  def _compute_physics(self, driver=True):
    """Reads the car's data folder: where the game puts the wheels (and,
    with `driver`, the driver)."""
    if driver:
      self._load_driver()
    self.layout = None
    self._watch_data()
    if self.model is None or self.car is None:
      return
    try:
      report = carcheck.analyze(self.model)
      ww = self.wheel_window
      if ww is not None and ww.dirty and ww.setup.data_dir == self.car.data_dir:
        # Unsaved values in Wheel placement: show those.
        self.layout = ww.setup.layout(carphysics.front_sign_of(report),
                                      with_sag=self.a_sag.isChecked())
      else:
        self.layout = carphysics.load_layout(
          self.car.data_dir, carphysics.front_sign_of(report),
          with_sag=self.a_sag.isChecked())
      self._physics_report = report
    except Exception as exc:
      self.layout = None
      self.statusBar().showMessage(f'Could not read car data: {exc}', 8000)

  def _rebuild_view(self, keep_camera=True):
    if not self.model:
      return
    offsets = ghosts = None
    if self.layout is not None:
      if self.a_align.isChecked():
        offsets = carphysics.mesh_offsets(
          self.model, carcheck.analyze(self.model), self.layout)
      ghosts = carphysics.ghost_tyres(self.layout)
    try:
      scene = viewer.build_from_model(self.model, offsets, ghosts,
                                      self.skin_box.currentData(),
                                      self._posed_driver())
    except Exception as exc:
      self._error('Viewport', f'{exc}\n\n{traceback.format_exc()}')
      return
    self._mesh_index = {id(n): i for i, n in enumerate(scene.mesh_nodes)}
    selected = self.view.selected
    self._skin_snapshot = self._snapshot_skin()
    self.mat_panel.set_skin_overrides(scene.skin_overrides)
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

  # Driver -----------------------------------------------------------------
  def _ac_dir(self):
    if self.car is not None:
      up = os.path.dirname(os.path.dirname(os.path.dirname(
        os.path.abspath(self.car.work_dir))))
      if carfolder.is_ac_dir(up):
        return up
    d = self.settings.value('ac_dir') or carfolder.find_ac_dir()
    return d if carfolder.is_ac_dir(d) else None

  def _load_driver(self):
    from .. import driver as drv
    self.car_driver = self._driver_model = None
    self._driver_note = ''
    if self.car is None or self.model is None:
      return
    try:
      cd = drv.CarDriver.load(self.car.work_dir)
    except Exception as exc:       # a broken file must not stop loading
      self._driver_note = f'Could not read the driver: {exc}'
      return
    self.car_driver = cd
    if not cd.model_name:
      return
    path, fallback = drv.find_driver_model(self._ac_dir(), cd.model_name)
    if path is None:
      self._driver_note = (f'content/driver/{cd.model_name}.kn5 was not found, '
                           'so the driver is not shown.')
      return
    if fallback:
      self._driver_note = (f'content/driver/{cd.model_name}.kn5 is missing; '
                           'showing driver.kn5 instead.')
    try:
      model = self._driver_models.get(path)
      if model is None:
        model = kn5.read(path)
        self._driver_models = {path: model}
      self._driver_model = model
    except Exception as exc:
      self._driver_note = f'Could not read {os.path.basename(path)}: {exc}'

  def _posed_driver(self):
    if self._driver_model is None or self.car_driver is None or \
        not self.car_driver.ok or not self.a_show_driver.isChecked():
      return None
    from .. import driver as drv
    cd = self.car_driver
    state = self._driver_delta
    try:
      if state is not None and self.driver_window is not None:
        anim = cd.steer_anim()
        cd, _report = self.driver_window.apply(
          cd, frames=[anim.frame_count // 2] if anim is not None else None)
      return self._driver_model, drv.posed_driver(self._driver_model, cd)
    except Exception as exc:
      self.statusBar().showMessage(f'Could not pose the driver: {exc}', 8000)
      return None

  def _toggle_driver(self, on):
    self._rebuild_view()

  def open_driver_window(self):
    if self.car_driver is None or not self.car_driver.ok:
      return
    from .driver_window import DriverWindow
    if self.driver_window is None:
      w = DriverWindow(self)
      w.preview.connect(self._driver_preview)
      w.saved.connect(self._driver_saved)
      self.driver_window = w
    if not self.driver_window.dirty:
      sign = carphysics.front_sign_of(carcheck.analyze(self.model))
      notes = [self._driver_note] if self._driver_note else []
      self.driver_window.set_driver(self.car_driver, sign, notes,
                                    self._hands_context())
    if not self.a_show_driver.isChecked():
      self.a_show_driver.setChecked(True)
      self._rebuild_view()
    self.driver_window.show()
    self.driver_window.raise_()
    self.driver_window.activateWindow()

  def _hands_context(self):
    """What Driver position needs to fit the hands, or None."""
    from .. import driver as drv
    from .driver_window import HandsContext
    if self._driver_model is None or self.car_driver is None or \
        not self.car_driver.ok or self.model is None:
      return None
    wheel = drv.wheel_of(self.model, drv.steer_lock(self.car.work_dir)
                         if self.car else 360.0)
    if wheel is None:
      return None
    wheel.sign = drv.turning_sign(self.car_driver, self._driver_model, wheel)
    return HandsContext(self._driver_model, wheel, drv.wheel_rim_points(self.model))

  def _driver_preview(self, state):
    import numpy as np
    moved = np.any(np.abs(state['delta']) > 1e-9) or state['offsets']
    self._driver_delta = state if moved else None
    self._driver_timer.start()

  def _driver_saved(self):
    self._driver_delta = None
    self._load_driver()            # the files on disk are the truth now
    if self.driver_window is not None and self.car_driver is not None:
      self.driver_window.car_driver = self.car_driver
    self._rebuild_view()
    self.statusBar().showMessage('Driver position saved.', 6000)

  def _sync_driver_window(self):
    w = self.driver_window
    if w is not None and w.isVisible():
      self._driver_delta = None
      if self.car_driver is not None and self.car_driver.ok:
        sign = carphysics.front_sign_of(carcheck.analyze(self.model))
        w.set_driver(self.car_driver, sign,
                     [self._driver_note] if self._driver_note else [],
                     self._hands_context())
      else:
        w.hide()

  def _backups_kept(self):
    try:
      return int(self.settings.value('kn5_backups_kept',
                                     carfolder.BACKUPS_KEPT))
    except (TypeError, ValueError):
      return carfolder.BACKUPS_KEPT

  def _set_backups_kept(self):
    value, ok = QtWidgets.QInputDialog.getInt(
      self, 'KN5 backups to keep',
      'Export KN5 keeps this many timestamped backups (model.kn5.<date>.bak)\n'
      'and deletes older ones. The original model.kn5.bak is always kept.\n'
      '0 = keep all.', self._backups_kept(), 0, 100)
    if ok:
      self.settings.setValue('kn5_backups_kept', value)

  def _toggle_game_light(self, on):
    self.view.game_shading = on
    self.view.update()

  def _toggle_cull(self, on):
    self.view.cull_back = on
    self.view.update()

  def fix_inside_out(self):
    if self.model is None:
      return
    from .. import orient
    keep = orient.animated_nodes(self.car.work_dir if self.car else None)
    QtWidgets.QApplication.setOverrideCursor(Qt.WaitCursor)
    try:
      report = orient.fix_inside_out(self.model, orient.offscreen_render,
                                     keep=keep)
    except Exception as exc:
      QtWidgets.QApplication.restoreOverrideCursor()
      self._error('Fix inside-out surfaces', f'{exc}\n\n{traceback.format_exc()}')
      return
    QtWidgets.QApplication.restoreOverrideCursor()
    changed = bool(report.flipped or report.unmirrored)
    if changed:
      self._set_dirty(True)
      self._compute_physics(driver=False)
      self._rebuild_view()
      self._refresh_issues()
      self._refresh_car_window()
    box = QtWidgets.QMessageBox(self)
    box.setWindowTitle('Fix inside-out surfaces')
    box.setIcon(QtWidgets.QMessageBox.Information)
    summary = (f'Turned {len(report.flipped)} surface piece(s) the right way '
               f'out; moved {len(report.unmirrored)} mirrored transform(s) into '
               'the geometry.' if changed else 'Nothing to fix: every surface '
               'seen from outside shows its front.')
    if changed:
      summary += ('\n\nNot written yet: Save or Export KN5 writes it. To undo, '
                  'open the file again without saving.')
    box.setText(summary)
    box.setDetailedText('\n'.join(report.lines()))
    box.exec()
    self.statusBar().showMessage(summary.split('\n')[0], 10000)

  def _toggle_align(self, on):
    self._rebuild_view()

  def _toggle_sag(self, on):
    self._physics_changed()

  def _toggle_ghosts(self, on):
    self.view.show_ghosts = on
    self.view._rebuild_ranges()
    self.view.update()

  def _physics_changed(self):
    """Car data was saved or reloaded: update the car in the SDK."""
    old = self.layout
    self._compute_physics()
    self._rebuild_view()
    self._refresh_car_window()
    self._update_actions()
    if self.layout is None:
      self.statusBar().showMessage('No suspensions.ini: wheels are shown '
                                   'where the model has them.', 8000)
      return
    v = self.layout.values
    msg = ('Car updated from data: wheelbase {:.3f} m, track {:.3f}/{:.3f} m'
           .format(v.get('BASIC/WHEELBASE', 0), v.get('FRONT/TRACK', 0),
                   v.get('REAR/TRACK', 0)))
    if self.layout.missing:
      msg += f' · missing: {", ".join(self.layout.missing[:3])}'
    self.statusBar().showMessage(msg, 10000)
    del old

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
    icons = {'error': '⛔', 'warning': '⚠', 'info': 'ℹ', 'ok': '✔'}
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
    found = list(self.import_notes) + list(found)
    order = {'error': 0, 'warning': 1, 'ok': 2, 'info': 3}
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

  # Car structure -----------------------------------------------------------
  def open_car_window(self):
    if not self.model:
      return
    from .car_window import CarStructureWindow
    if self.car_window is None:
      self.car_window = CarStructureWindow(self)
      self.car_window.select_node.connect(self._select_node)
      self.car_window.model_changed.connect(self._car_fixed)
    self.car_window.set_model(self.model, os.path.basename(self.source or ''),
                              self.layout)
    self.car_window.show()
    self.car_window.raise_()
    self.car_window.activateWindow()

  def _select_node(self, node):
    it = self._node_items.get(id(node))
    if it is not None:
      self.d_scene.raise_()
      self.tree.setCurrentItem(it)
      self.tree.scrollToItem(it)

  def _car_fixed(self):
    self._compute_physics()
    self._fill_tree()
    self._set_dirty(True)
    self._rebuild_view()
    self._issues_timer.start()

  def _refresh_car_window(self):
    if self.car_window is not None and self.car_window.isVisible():
      self.car_window.set_model(self.model, os.path.basename(self.source or ''),
                                self.layout)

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
