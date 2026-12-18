"""The ac-sdk editor main window."""

from __future__ import annotations

import copy
import os
import sys
import threading
import traceback

from PySide6 import QtCore, QtGui, QtWidgets
from PySide6.QtCore import Qt

from .. import (__version__, carbase, carcheck, carfolder, carphysics, convert, fbx,
               kn5, project, viewer)
from . import history, panels
from .panels import MaterialPanel, NodePanel, TexturePanel

APP = 'ac-sdk'
ROLE_OBJ = Qt.UserRole + 1


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

RENDERERS = {
  'AC Native': 'Kunos + CSP SDK · DX11',
  'Custom Showroom': 'AcTools.Render · DX11',
  'AC Live': 'Assetto Corsa + CSP · DX11',
  'Showroom': 'SDK · OpenGL',
  'Drift': 'SDK · OpenGL',
  'Sky': 'SDK · OpenGL',
}


def _renderer_label(key):
  return f'{key}  —  {RENDERERS[key]}' if key in RENDERERS else key


class _RendererItems(QtWidgets.QStyledItemDelegate):
  def sizeHint(self, option, index):
    hint = super().sizeHint(option, index)
    hint.setHeight(hint.height() + 6)
    return hint

  def initStyleOption(self, option, index):
    super().initStyleOption(option, index)
    option.text = _renderer_label(option.text)


class RendererBox(QtWidgets.QComboBox):
  """Keep saved environment keys and selection signals independent of display names."""
  def __init__(self):
    super().__init__()
    self.addItems(list(RENDERERS))
    self.setItemDelegate(_RendererItems(self))
    self.setMinimumWidth(max(self.fontMetrics().horizontalAdvance(_renderer_label(key))
                             for key in RENDERERS) + 38)

  def initStyleOption(self, option):
    super().initStyleOption(option)
    option.currentText = _renderer_label(option.currentText)


class _Signals(QtCore.QObject):
  result = QtCore.Signal(object)
  error = QtCore.Signal(str)


def _thumbnail(data, use_cache):
  """Decode one immutable texture at a time, away from the GUI thread."""
  res = viewer._decode_blob(data) if use_cache else viewer.decode_texture(data)
  if res:
    w, h, rgba = res
    image = QtGui.QImage(rgba, w, h, 4 * w, QtGui.QImage.Format_RGBA8888)
    return w, h, image.scaled(40, 40, Qt.KeepAspectRatio, Qt.SmoothTransformation).copy()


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


def _validation_snapshot(model):
  """Private copy of the model metadata, taken on the GUI thread.

  Texture bytes and geometry arrays are shared: edits replace them and
  never mutate them in place (see history), so a worker can read them.
  """
  def node(n):
    out = copy.copy(n)
    out.children = [node(c) for c in n.children]
    out.bones = [copy.copy(b) for b in n.bones]
    return out

  def material(m):
    out = copy.copy(m)
    out.properties = [copy.copy(p) for p in m.properties]
    out.samplers = [copy.copy(s) for s in m.samplers]
    return out

  out = copy.copy(model)
  out.textures = [copy.copy(t) for t in model.textures]
  out.materials = [material(m) for m in model.materials]
  out.root = node(model.root) if model.root is not None else None
  return out


def _validate_snapshot(snapshot):
  try:
    return run_validation(snapshot)
  except Exception as exc:
    return [('error', f'Validation failed: {exc}', '')]


class ImportDialog(QtWidgets.QDialog):
  def __init__(self, parent, path, settings_found):
    super().__init__(parent)
    blend = path.lower().endswith('.blend')
    self.setWindowTitle('Import Blender model' if blend else 'Import FBX')
    self.setMinimumWidth(495)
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
    self.materials = QtWidgets.QComboBox()
    if not blend:
      self.materials.addItem('Auto · detect Blender FBX', 'auto')
    self.materials.addItem('Blender Principled → Assetto Corsa', 'blender')
    if not blend:
      self.materials.addItem('Classic FBX', 'classic')
    f.addRow('Materials', self.materials)
    folder = QtWidgets.QHBoxLayout()
    self.texture_dir = QtWidgets.QLineEdit()
    self.texture_dir.setClearButtonEnabled(True)
    self.texture_dir.setPlaceholderText('Optional · search a folder and its subfolders')
    folder.addWidget(self.texture_dir,1)
    browse = QtWidgets.QPushButton('Browse…')
    def pick():
      directory = QtWidgets.QFileDialog.getExistingDirectory(self,'Find missing textures',
          self.texture_dir.text() or os.path.dirname(path))
      if directory:
        self.texture_dir.setText(directory)
    browse.clicked.connect(pick)
    folder.addWidget(browse)
    f.addRow('Texture folder',folder)
    lay.addLayout(f)
    hint = QtWidgets.QLabel(
      ('Blender runs in the background with script auto-run disabled. Only visible objects are exported. ' if blend else '')+
      'Principled conversion reads base colour, alpha, normal, roughness, metallic and emission. Bake complex node graphs to images first.')
    hint.setWordWrap(True)
    hint.setStyleSheet('color: palette(placeholder-text)')
    lay.addWidget(hint)
    self.restore = QtWidgets.QCheckBox('Keep saved materials and ksEditor assignments')
    self.restore.setChecked(True)
    if settings_found:
      lay.addWidget(self.restore)
      self.restore.setToolTip('Turn off to rebuild materials from the source model. Existing project files remain unchanged until you save.')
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
    self.setWindowIcon(editor_icon())
    self.resize(1500, 900)
    self.setAcceptDrops(True)
    self.settings = QtCore.QSettings(APP, 'editor')
    self.model = None
    self.source = None          # path of the FBX or KN5 being edited
    self.source_kind = None     # 'fbx' or 'kn5'
    self.fbx_options = (None, None)
    self.material_options = {}
    self.use_ks_ini = True
    self.source_materials = {}
    self.imported_textures = set()
    self.export_path = None
    self.dirty = False
    self._jobs = set()
    self._thumb_job = None
    self._thumb_queue = {}
    self._texture_job = None
    self._saving = None
    self._mesh_index = {}       # id(node) -> viewport mesh index
    self.car_window = None
    self.lamp_edit = None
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
    # Edits validate a snapshot in the background: one running job plus
    # at most one pending request; a token rejects superseded results.
    self._validation_job = None
    self._validation_pending = False
    self._validation_token = 0
    self._issues_timer = QtCore.QTimer(self, singleShot=True, interval=400)
    self._issues_timer.timeout.connect(self._start_validation)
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
    from .discord import Presence
    self.discord = Presence(self)
    from .recovery import Autosave
    self.autosave = Autosave(self)
    from .blender_link import BlenderLink
    from ..practice import Drive
    self.blender_link = BlenderLink(self)
    self.test_drive = Drive()
    self._poll_timer.timeout.connect(self._drive_result)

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
    self.undo_stack = QtGui.QUndoStack(self)
    self.undo_stack.setUndoLimit(60)
    self._baseline = {}
    self._restoring = False
    self.a_undo = self._act('Undo', self._undo, 'Ctrl+Z')
    self.a_redo = self._act('Redo', self._redo, 'Ctrl+Y')
    self.undo_stack.indexChanged.connect(self._history_status)
    self._history_status()
    K = QtGui.QKeySequence
    self.a_open_fbx = self._act('Import FBX / Blend…', self.import_fbx_dialog, 'Ctrl+I',
                                'Import FBX or a Blender scene with Principled materials')
    self.a_open_kn5 = self._act('Open KN5…', self.open_kn5_dialog, K.Open,
                                'Open a .kn5 model to edit')
    self.a_reimport = self._act('Re-import', self.reimport, 'Ctrl+R',
                                'Reload the source model and keep edited materials')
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
    self.a_empties = self._act('Empties',self._toggle_empties,None,
                                'Select transform nodes with thick local axes. Alt+click picks through them.')
    self.a_empties.setCheckable(True)
    self.a_origins = self._act('All object origins',self._toggle_origins,None,
                               'Also show the transform of every mesh object')
    self.a_origins.setCheckable(True)
    self.a_shot = self._act('Screenshot…', self._screenshot)
    self.a_shadows = self._act('Shadows', self._toggle_shadows)
    self._explicit_track = False
    self._circuit_job = None
    self.a_circuit = self._act('Drift track and reflections', self._toggle_circuit)
    self.a_circuit.setCheckable(True)
    self.a_circuit.setChecked(self.settings.value('drift_preview', True, type=bool))
    self.a_circuit.setStatusTip('Use the installed Drift pit lane in Game-like shading')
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
    self.a_physics = self._act('Physics…', lambda: self.open_data_window(tune=True),
                               'Ctrl+Shift+P', 'Tune suspension, steering, brakes, differential and gearing')
    self.a_sound = self._act('Sound…', self.open_sound, 'Ctrl+Shift+A',
                             'Preview the engine, tune the mix or replace the car sound bank')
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
    self.a_auto_orient = QtGui.QAction(self)
    self.a_auto_orient.setCheckable(True)
    self.a_auto_orient.setChecked(self.settings.value('auto_orient', True, type=bool))
    self.a_auto_orient.setStatusTip('Check normals on FBX import, re-import and KN5 open')
    self.a_auto_orient.toggled.connect(self._auto_orient_changed)
    self.a_auto_orient.toggled.connect(lambda on: self.settings.setValue('auto_orient', on))
    self._auto_orient_changed(self.a_auto_orient.isChecked())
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
    self.a_inspect = self._act('Material presets and inspectors...', self.open_inspector, 'F7')
    self.a_diagnostics = self._act('Shading diagnostics…', self.open_diagnostics, 'F8',
                                   'Inspect normals, UVs and problem triangles on the model')
    self.a_manage = self._act('Texture manager…', self.open_texture_manager, 'F9',
                              'Find missing images, replace textures in bulk or convert to DDS')
    self.a_csp = self._act('Visual CSP editor…', lambda: self.open_effects(csp=True), 'F10')
    self.a_recovery = self._act('Autosave and recovery…', lambda: self.autosave.manage())
    self.a_effects = self._act('Lights, CSP and animations…', self.open_effects)
    self.a_dds = QtGui.QAction('Convert images to DDS on KN5 export', self)
    self.a_dds.setCheckable(True)
    self.a_dds.setChecked(self.settings.value('export_dds', True, type=bool))
    self.a_dds.toggled.connect(lambda on: self.settings.setValue('export_dds', on))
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
      a.setChecked(a is not self.a_ghosts)

    mb = self.menuBar()
    m = mb.addMenu('&File')
    for a in (self.a_open_fbx, self.a_open_kn5, self.a_open_car, None,
              self.a_reimport, self.a_save, self.a_save_car, self.a_export,
              self.a_dds, self.a_backups, self.a_recovery, None, self.a_quit):
      m.addSeparator() if a is None else m.addAction(a)
    edit = mb.addMenu('&Edit')
    edit.addActions([self.a_undo, self.a_redo])
    edit.addSeparator()
    edit.addAction(self.a_manage)
    edit.addAction(self._act('Discord Rich Presence…', lambda: self.discord.open_settings()))
    self.m_view = mb.addMenu('&View')
    for a in (self.a_fit, self.a_tex, self.a_lit, self.a_shadows,
              self.a_ground, self.a_sky, self.a_wire, self.a_empties, self.a_origins, self.a_game_light,
              self.a_circuit, self.a_cull, self.a_diagnostics, self.a_shot):
      self.m_view.addAction(a)
    self.m_view.addSeparator()
    m_car = mb.addMenu('&Car')
    for a in (self.a_car, self.a_data, self.a_physics, self.a_sound, self.a_wheels, self.a_driver,
              self.a_base, None,
              self.a_align,
              self.a_sag,
              self.a_ghosts, self.a_show_driver,
              None, self.a_orient, self.a_auto_orient, self.a_inspect, self.a_effects, self.a_csp,
              None, self.a_save_car, self.a_open_car, self.a_show_car):
      m_car.addSeparator() if a is None else m_car.addAction(a)
    studio = mb.addMenu('&Studio')
    self.studio_actions = {}
    for section,entries in (
      ('AC Native',[('paint','Car paint…',None),('lighting','Studio lights…',None)]),
      ('Model',[('link','Blender Live Link…','Ctrl+Shift+L'),('parts','Import parts…','Ctrl+Shift+I'),
                ('library','Parts library…','Ctrl+Shift+B'),
                ('lods','Generate LODs…',None),('hull','Collision hull…',None),
                ('motion','Animation timeline…','Ctrl+Shift+M')]),
      ('Cockpit',[('dash','Digital dashboard…',None),('mirrors','Mirrors…',None),
                  ('driver_motion','Driver animations…',None),('cabin','Interior lighting…',None)]),
      ('Driving',[('dyno','Dyno and acceleration…',None),('test','Engine test…',None),
                  ('suspension','Visual suspension…',None),('drive','Test drive…','F11')]),
      ('Production',[('recognize','Recognize parts and assign materials…',None),('lamps','Automatic lights…',None),
                     ('card','CM preview and car card…',None),('versions','Project versions…',None),
                     ('package','Build mod ZIP…',None)])):
      studio.addSection(section)
      for key,label,shortcut in entries:
        action = self._act(label,lambda checked=False,k=key:self.open_studio(k),shortcut)
        self.studio_actions[key] = action
        studio.addAction(action)
    m.insertAction(self.a_recovery,self.studio_actions['versions'])
    m.insertAction(self.a_quit,self.studio_actions['package'])
    m_car.addSeparator()
    m_car.addAction(self.studio_actions['motion'])
    m_car.addAction(self.studio_actions['drive'])
    cockpit = m_car.addMenu('Cockpit')
    for key in ('dash','mirrors','driver_motion','cabin'):
      cockpit.addAction(self.studio_actions[key])
    mb.addMenu('&Help').addAction(self.a_about)

    tb = self.addToolBar('Main')
    tb.setObjectName('main_toolbar')
    tb.setMovable(False)
    self._main_tb = tb
    for a in (self.a_open_fbx, self.a_open_kn5, self.a_reimport, None,
              self.a_save, self.a_export, None, self.a_car, self.a_data, self.a_physics, self.a_sound, self.a_wheels,
              self.a_driver, None,
              self.a_fit, self.a_tex,
              self.a_lit, self.a_shadows, self.a_ground,
              self.a_wire, self.a_empties):
      tb.addSeparator() if a is None else tb.addAction(a)
    tb = self._preview_tb = self.addToolBar('Viewport')
    tb.setObjectName('preview_toolbar')
    tb.setMovable(False)
    tb.addWidget(QtWidgets.QLabel(' Environment: '))
    self.live_view = None
    self.env_box = RendererBox()
    from .. import custom_showroom
    self.env_box.setToolTip('AC Native uses original Kunos and CSP SDK shaders without launching AC.\n'
                            'Custom Showroom uses Content Manager (Direct3D 11).\n'
                            'AC Live shows an offline Assetto Corsa session with CSP.\n'
                            'Showroom, Drift and Sky use the SDK renderer.')
    initial = 'Drift' if self.a_circuit.isChecked() else self.settings.value('preview_environment', 'Sky')
    # Keep manual choices. Automatic car renderers leave loose props and tracks in Sky.
    if not self.settings.contains('renderer_chosen'):
      root = self._ac_dir() if sys.platform == 'win32' else None
      if root and os.path.isfile(os.path.join(root, 'system/shaders/win/ksPerPixel_vs.fxo')):
        initial = 'AC Native'
      elif custom_showroom.installed():
        initial = 'Custom Showroom'
    self._native_for_cars = initial if initial in ('AC Native', 'Custom Showroom') else None
    if initial == 'AC Live':
      initial = 'Sky'  # A live session always requires an explicit selection.
    if self._native_for_cars:
      if initial == 'Custom Showroom':
        initial = 'Sky'
      self.a_circuit.setChecked(False)
    self.env_box.setCurrentText(initial if self.env_box.findText(initial) >= 0 else 'Sky')
    self.env_box.textActivated.connect(self._select_environment)
    tb.addWidget(self.env_box)
    tb.addWidget(QtWidgets.QLabel(' Skin: '))
    self.skin_box = QtWidgets.QComboBox()
    self.skin_box.setMinimumContentsLength(16)
    self.skin_box.setToolTip('Textures from skins/<name> replace the model\'s '
                             'textures of the same name, as in the game')
    self.skin_box.currentIndexChanged.connect(lambda *_: self._refresh_textures())
    tb.addWidget(self.skin_box)
    from .cm_presets import PresetButton
    self.preset_button = PresetButton(self)
    tb.addWidget(QtWidgets.QLabel(' '))
    self.preset_action = tb.addWidget(self.preset_button)
    from ..ac_native import LIGHTS
    self.native_lights = QtWidgets.QComboBox()
    self.native_lights.addItems(LIGHTS)
    self.native_lights.setCurrentText(self.settings.value('ac_native_lights', LIGHTS[0]))
    self.native_lights.setToolTip('AC Native lighting and reflection map')
    self.native_lights.currentTextChanged.connect(self._native_light_changed)
    # Selecting the already highlighted preset also exits the HDRI override.
    self.native_lights.activated.connect(lambda: self.showroom.hdri.use_preset())
    self.native_action = tb.addWidget(self.native_lights)

  def _native_light_changed(self, name):
    self.settings.setValue('ac_native_lights', name)
    if hasattr(self, 'showroom'):
      self.showroom.hdri.use_preset()
    if self.env_box.currentText() == 'AC Native':
      self.view.update()

  def _fit_preview_toolbar(self):
    if not hasattr(self, '_preview_tb'):
      return
    tb = self._preview_tb
    wrap = self.width() < self._main_tb.sizeHint().width() + tb.sizeHint().width() + 8
    if wrap != self.toolBarBreak(tb):
      if wrap:
        self.insertToolBarBreak(tb)
      else:
        self.removeToolBarBreak(tb)

  def resizeEvent(self, event):
    super().resizeEvent(event)
    self._fit_preview_toolbar()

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
    from .node_overlay import NodeOverlay
    self.view = viewer.ModelView()
    NodeOverlay(self.view)
    self.view.show_ghosts = self.a_ghosts.isChecked()
    self.view.mesh_clicked.connect(self._viewport_clicked)
    self.view.circuit_error.connect(self._circuit_error)
    self._set_renderer(self.env_box.currentText())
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
    self.manage_textures = QtWidgets.QToolButton()
    self.manage_textures.setDefaultAction(self.a_manage)
    self.manage_textures.setToolButtonStyle(Qt.ToolButtonTextOnly)
    self.manage_textures.setSizePolicy(QtWidgets.QSizePolicy.Expanding,QtWidgets.QSizePolicy.Fixed)
    l.addWidget(self.manage_textures)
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
    button = QtWidgets.QPushButton('Presets and inspectors    F7')
    button.clicked.connect(self.a_inspect.trigger)
    picked = QtWidgets.QHBoxLayout()
    picked.addWidget(button,1)
    library = QtWidgets.QPushButton('Parts library')
    library.clicked.connect(self.studio_actions['library'].trigger)
    library.setToolTip('Browse saved parts or add the current selection   Ctrl+Shift+B')
    picked.addWidget(library)
    bar.addLayout(picked)
    tools = QtWidgets.QHBoxLayout()
    for label,action in (('Shading   F8',self.a_diagnostics),('Visual CSP   F10',self.a_csp)):
      tool = QtWidgets.QPushButton(label)
      tool.clicked.connect(action.trigger)
      tools.addWidget(tool)
    bar.addLayout(tools)
    from .inspector import MaterialPresets
    self.material_presets = MaterialPresets(self)
    preset_row = QtWidgets.QHBoxLayout()
    preset_row.addWidget(self.material_presets, 1)
    inspect = QtWidgets.QPushButton('Inspectors   F7')
    inspect.clicked.connect(self.a_inspect.trigger)
    preset_row.addWidget(inspect)
    paint = QtWidgets.QPushButton('Car paint')
    paint.clicked.connect(self.studio_actions['paint'].trigger)
    preset_row.addWidget(paint)
    self.mat_panel.layout().insertLayout(2, preset_row)
    self.pick_bar.hide()
    self.node_panel.edit_material.connect(self._open_material)
    self.mat_panel.changed.connect(self._material_changed)
    self.mat_panel.opacity.edited.connect(self._opacity_pending)
    for row in self.mat_panel.simple.values():
      row.slider.sliderReleased.connect(self._finish_slider)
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
    from .showroom import Showroom
    self.showroom = Showroom(self)
    self.m_view.addAction(self._act('Showroom controls', self.showroom.toggle, 'F6'))

  # Title / state -----------------------------------------------------------
  def _update_title(self):
    name = os.path.basename(self.source) if self.source else 'untitled'
    star = ' •' if self.dirty else ''
    self.setWindowTitle(f'{name}{star} — {APP}' if self.model else APP)

  def _update_actions(self):
    has = self.model is not None
    for key,action in self.studio_actions.items():
      action.setEnabled(has and (self.car is not None or key not in ('dyno','test','suspension','driver_motion')))
    for a in (self.a_save, self.a_save_car, self.a_export, self.a_fit, self.a_shot,
              self.a_car, self.a_orient, self.a_inspect, self.a_effects,
              self.a_diagnostics, self.a_manage, self.a_csp):
      a.setEnabled(has)
    for a in (self.a_data, self.a_physics, self.a_sound, self.a_wheels, self.a_show_car, self.a_base):
      a.setEnabled(has and self.car is not None)
    self.a_driver.setEnabled(has and self.car is not None and
                             self.car_driver is not None and self.car_driver.ok)
    native = self.view.custom_showroom is not None or self.live_view is not None
    if self.live_view:
      self.a_shot.setEnabled(True)
    self.a_show_driver.setEnabled(self._driver_model is not None and not native)
    for a in (self.a_align, self.a_ghosts, self.a_sag):
      a.setEnabled(has and self.layout is not None and not (native and a is self.a_ghosts))
    self.a_reimport.setEnabled(has and self.source_kind == 'fbx')

  def _set_dirty(self, on=True):
    if on:
      self.undo_stack.resetClean()  # e.g. FBX export path changed
    else:
      self.undo_stack.setClean()
      self.autosave.track()
    self._history_status()

  def _opacity_pending(self):
    # A number entered just now can still be waiting for the preview timer.
    if self.mat_panel._opacity_value is not None and not self._jobs:
      self.a_undo.setEnabled(True)

  def _undo(self):
    self.mat_panel._commit_opacity()
    self.undo_stack.undo()
    self._history_status()

  def _redo(self):
    self.mat_panel._commit_opacity()
    self.undo_stack.redo()

  def _history_status(self):
    stack = self.undo_stack
    self.dirty = not stack.isClean()
    if hasattr(self, 'autosave'):
      self.autosave.changed()
    self.a_undo.setEnabled(not self._jobs and stack.canUndo())
    self.a_redo.setEnabled(not self._jobs and stack.canRedo())
    self.a_undo.setText(('Undo ' + stack.undoText()).rstrip())
    self.a_redo.setText(('Redo ' + stack.redoText()).rstrip())
    self._update_title()

  def _record(self, label):
    if self._restoring:
      return
    current = history.snapshot(self.model)
    delta = list(history.changes(self._baseline, current))
    self._baseline = current
    if delta:
      self.undo_stack.push(history.Edit(label, delta, self._restore_edit))

  def _restore_edit(self, delta, forward):
    self._restoring = True
    try:
      panel = self.props.currentWidget()
      selected = self._selected_nodes()
      material = self.mat_panel.material
      item = self.tex_list.currentItem()
      texture = item.data(ROLE_OBJ) if item else None
      self.mat_panel._opacity_value = None
      self.mat_panel.colour_preview.emit(None, None)
      self.mat_panel.preview.emit(None, None)
      for obj, name, old, new in delta:
        value = new if forward else old
        if obj is None:
          self.model = value
        else:
          setattr(obj, name, value.copy() if isinstance(value, list) else value)
      self._baseline = history.snapshot(self.model)
      bridge = self.view.custom_showroom
      if (hasattr(bridge,'nodes_changed') and all(
          isinstance(obj,kn5.Node) and obj.is_mesh and name in
          ('name','material','transparent','visible','active','cast_shadows','renderable','layer','lod_in','lod_out')
          for obj,name,_,_ in delta)):
        nodes = {id(obj):obj for obj,_,_,_ in delta}
        if bridge.nodes_changed(nodes.values()):
          for node in nodes.values():
            self._update_node_item(node)
          self._tree_selected()
          self._refresh_car_window()
          self._issues_timer.start()
          return
      if all(isinstance(obj, (kn5.MaterialProperty, kn5.Material, kn5.Sampler))
             and name != 'name' for obj, name, _, _ in delta):
        # The viewport references live materials. Avoid rebuilding geometry
        # and decoding every texture for ordinary slider/property changes.
        if panel is self.mat_panel:
          self.mat_panel.show_material(material, self.model)
        for i, mat in enumerate(self.model.materials):
          self.mat_list.item(i).setText(f'{mat.name}\n{mat.shader}')
        if any(isinstance(obj, kn5.Sampler) or name == 'samplers'
               for obj, name, _, _ in delta):
          self._refresh_textures()
        self.view.materials_changed()
        self._issues_timer.start()
        return
      self._refresh_timer.stop()
      self.props.setCurrentWidget(self.props_empty)
      self.mat_panel.material = None
      self.node_panel.node = None
      with QtCore.QSignalBlocker(self.tree):
        self._fill_tree()
        self._filter_tree(self.tree_filter.text())
        for node in selected:
          it = self._node_items.get(id(node))
          if it is not None:
            it.setSelected(True)
      self._fill_materials()
      self._fill_textures(texture if panel is self.tex_panel else None)
      self._compute_physics(driver=False)
      self.view.set_selected(set())
      self._rebuild_view(keep_camera=True)
      if panel is self.mat_panel:
        for i, mat in enumerate(self.model.materials):
          if mat is material:
            self.mat_list.setCurrentRow(i)
            break
      elif panel in (self.node_panel, self.multi_panel):
        self._tree_selected()
      self._refresh_car_window()
      self._issues_timer.start()
      self._update_actions()
    finally:
      self._restoring = False

  def _confirm_discard(self):
    self.mat_panel._commit_opacity()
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
    if self._saving or not self._confirm_discard():
      e.ignore()
      return
    self._issues_timer.stop()
    self._discard_validation()
    self.autosave.clear()
    self.blender_link.stop()
    self.discord.stop()
    if self.live_view:
      self.live_view.shutdown()
    if self.view.custom_showroom is not None:
      self.view.custom_showroom.close()
    self._cancel_textures()
    self._thumb_queue.clear()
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
      self._history_status()
      on_result(res)

    def failed(msg):
      QtWidgets.QApplication.restoreOverrideCursor()
      self.statusBar().clearMessage()
      self._jobs.discard(job)
      self._history_status()
      self._error(APP, msg)

    job.signals.result.connect(done)
    job.signals.error.connect(failed)
    self._jobs.add(job)
    self._history_status()
    QtCore.QThreadPool.globalInstance().start(job)

  # Opening -----------------------------------------------------------------
  def _last_dir(self):
    return self.settings.value('last_dir', os.path.expanduser('~'))

  def import_fbx_dialog(self):
    if not self._confirm_discard():
      return
    path, _ = QtWidgets.QFileDialog.getOpenFileName(
      self, 'Import model', self._last_dir(), 'FBX and Blender (*.fbx *.blend);;FBX (*.fbx);;Blender (*.blend)')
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
    if path.lower().endswith(('.fbx','.blend')):
      self.import_fbx(path)
    elif path.lower().endswith('.kn5'):
      self.open_kn5(path)

  def import_fbx(self, path, ask=True):
    from .. import blend_source,kseditor
    saved = project.load(project.settings_path(path))
    ks = None if path.lower().endswith('.blend') else kseditor.ini_path(path)
    options = (saved or {}).get('import',{})
    mode,folder = options.get('materials','auto'),options.get('texture_dir','')
    restore = True
    use_ks = options.get('ks_ini',True)
    up, scale = (saved or {}).get('import', {}).get('up'), \
      (saved or {}).get('import', {}).get('scale')
    if ask:
      dlg = ImportDialog(self, path, saved is not None or bool(ks))
      dlg.materials.setCurrentIndex(max(0,dlg.materials.findData(mode)))
      dlg.texture_dir.setText(folder)
      i = dlg.up.findData(up)
      dlg.up.setCurrentIndex(max(0, i))
      i = dlg.scale.findData(scale)
      dlg.scale.setCurrentIndex(max(0, i))
      if dlg.exec() != QtWidgets.QDialog.Accepted:
        return
      up, scale = dlg.up.currentData(), dlg.scale.currentData()
      mode,folder = dlg.materials.currentData(),dlg.texture_dir.text().strip()
      restore = dlg.restore.isChecked()
      use_ks = restore
    # Older saved projects refer to the classic generated swatch names.
    # Keep those available until the user asks for a fresh conversion.
    if saved and restore and 'materials' not in options and mode=='auto' and not path.lower().endswith('.blend'):
      mode = 'classic'
    material_options = dict(materials=mode,texture_dir=folder)
    self.settings.setValue('last_dir', os.path.dirname(path))

    def job():
      scene = blend_source.load(path,force_up=up,scale_override=scale,**material_options)
      keep = blend_source.assigned(saved) if saved and restore else ()
      if ks and use_ks:
        keep = [t.name for t in scene.textures]
      model, notes = convert.scene_to_kn5(scene,keep_textures=keep)
      baseline = project.extract(model)['materials']
      ks_lines = []
      if ks and use_ks:
        # Materials and node settings made in ksEditor for this FBX
        rep_ = kseditor.apply(model, ks, path)
        ks_lines = kseditor.report_lines(rep_, ks)
        model.import_report = _ks_merge_report(model.import_report, rep_)
      imported = {t.name for t in model.textures}
      if saved:
        project.apply(model, blend_source.overrides(saved,restore))
      return model, ks_lines + notes + scene.warnings, imported, saved, baseline

    def done(res):
      model, notes, imported, saved_, self.source_materials = res
      self.fbx_options = (up, scale)
      self.material_options = material_options
      self.use_ks_ini = use_ks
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
      self.import_notes = [('warning' if ' · ' in n else 'info', n, '') for n in notes]
      self._import_model(model, path, 'fbx', imported)
      msg = f'Imported {os.path.basename(path)}'
      if saved_ and restore:
        msg += ' (saved settings applied)'
      self.statusBar().showMessage(msg, 6000)
      self._show_import_report(report)

    self._run(f'Importing {os.path.basename(path)}…', job, on_result=done)

  def open_kn5(self, path, car=None):
    self.settings.setValue('last_dir', os.path.dirname(path))

    def done(m):
      folder = os.path.dirname(os.path.abspath(path))
      self.car = car or (carfolder.CarProject.open_folder(folder)
                         if os.path.isfile(os.path.join(folder, 'data.acd')) or
                         os.path.isdir(os.path.join(folder, 'data'))
                         else None)
      if self.car is not None:
        self.car.model_file = os.path.basename(path)
      self.import_notes = []
      self._import_model(m, path, 'kn5', set())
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
      issues = sum(level=='warning' for level,_,_ in self.import_notes)
      status = (f'All assigned textures found. Review {issues} material warnings in Issues.'
                if issues else 'All assigned materials and textures found.')
      self.import_notes.insert(0, ('info' if issues else 'ok', status,''))
      self._refresh_issues()
      self.statusBar().showMessage(status,8000)
      return
    for line in lines:
      self.import_notes.insert(0, ('warning', line, ''))
    self._refresh_issues()
    box = QtWidgets.QMessageBox(self)
    box.setIcon(QtWidgets.QMessageBox.Warning)
    box.setWindowTitle('Import: materials and textures')
    box.setText('Some objects have no material or are missing textures.')
    box.setInformativeText(
      'Check Details for missing files. Blender materials use fallback values for missing maps. '
      'Other missing assignments may show a checker. Import again with a texture folder to find moved images.')
    box.setDetailedText('\n'.join(lines))
    box.exec()

  def reimport(self):
    from .. import blend_source
    if not self._check_lamp_edits():
      return False
    if self.source_kind != 'fbx' or not self.source:
      return
    current = project.extract(self.model)
    current['source_materials'] = self.source_materials
    current['extra_textures'] = project.extra_textures(
      self.model, self.imported_textures)
    path = self.source
    up, scale = self.fbx_options
    options = self.material_options.copy()
    from .. import kseditor
    ks = kseditor.ini_path(path) if self.use_ks_ini and path.lower().endswith('.fbx') else None

    def job():
      scene = blend_source.load(path,force_up=up,scale_override=scale,**options)
      keep = [t.name for t in scene.textures] if ks else blend_source.assigned(current)
      model, notes = convert.scene_to_kn5(scene,keep_textures=keep)
      baseline = project.extract(model)['materials']
      if ks:
        ks_report = kseditor.apply(model,ks,path)
        notes.extend(kseditor.report_lines(ks_report,ks))
        model.import_report = _ks_merge_report(model.import_report,ks_report)
      imported = {t.name for t in model.textures}
      project.apply(model, blend_source.overrides(current,True))
      return model, imported, baseline, notes+scene.warnings

    def done(res):
      model, imported, self.source_materials, notes = res
      self.import_notes = [('warning' if ' · ' in n else 'info',n,'') for n in notes]
      self.import_notes.extend(('warning',n,'') for n in convert.report_lines(model.import_report))
      self._import_model(model, path, 'fbx', imported, keep_camera=True)
      self._set_dirty(True)
      self.statusBar().showMessage('Re-imported; your settings were kept.',
                                   6000)

    self._run('Re-importing…', job, on_result=done)

  def _auto_orient_changed(self, on):
    self.a_auto_orient.setText('Auto-fix on import  ' + ('On' if on else 'Off'))

  def _import_model(self, model, path, kind, imported, keep_camera=False):
    heavy = (sum(len(t.data) for t in model.textures) >= 16*1024*1024 or
             sum(len(n.vertices) for n,_,_ in model.meshes() if n.vertices is not None)>=60000)
    if heavy and not self._saving and not self._jobs:
      return self._with_save_progress(path, self._finish_import, model, path, kind, imported,
                                      keep_camera, caption='Opening')
    return self._finish_import(model, path, kind, imported, keep_camera)

  def _finish_import(self, model, path, kind, imported, keep_camera):
    delta = []
    if self.a_auto_orient.isChecked():
      delta = self._check_orientation(model, path)
    self._set_model(model, path, kind, imported, keep_camera=keep_camera)
    if delta:
      self.undo_stack.push(history.Edit('fix inside-out surfaces', delta, self._restore_edit))

  def _check_orientation(self, model, path):
    from .. import orient
    folder = self.car.work_dir if self.car else os.path.dirname(path)
    before = history.snapshot(model)
    self.statusBar().showMessage('Checking surface normals...')
    QtWidgets.QApplication.setOverrideCursor(Qt.WaitCursor)
    error = None
    try:
      if self._saving:
        # QOffscreenSurface must be created/destroyed on the GUI thread.
        # Only the private model and its own GL context run on the worker.
        from functools import partial
        surface = QtGui.QOffscreenSurface()
        surface.setFormat(orient.surface_format())
        surface.create()
        try:
          report = self._save_step('Checking surface normals', orient.fix_inside_out,
                                   model, partial(orient.offscreen_render,surface=surface),
                                   keep=orient.animated_nodes(folder))
        finally:
          surface.destroy()
      else:
        report = orient.fix_inside_out(model, orient.offscreen_render,
                                       keep=orient.animated_nodes(folder))
    except Exception as exc:
      error = str(exc) or type(exc).__name__
    finally:
      QtWidgets.QApplication.restoreOverrideCursor()
      self.statusBar().clearMessage()
      # The orientation tool replaces geometry arrays. Restore all changed
      # fields, including any partial mirror bake if the GL check failed.
      delta = list(history.changes(before, history.snapshot(model)))
      for obj, field, old, new in delta:
        setattr(obj, field, old)
    if error:
      self.import_notes.append(('warning', 'Normals check failed: ' + error, ''))
      return []
    if not delta:
      return []
    box = QtWidgets.QMessageBox(self)
    box.setWindowTitle('Fix inside-out surfaces')
    box.setIcon(QtWidgets.QMessageBox.Warning)
    lines = []
    if report.flipped:
      lines.append(f'Possible inside-out surfaces detected ({len(report.flipped)} pieces). '
                   'The SDK will reverse their faces and correct the normals where needed.')
    if report.unmirrored:
      lines.append(f'The SDK will bake {len(report.unmirrored)} mirrored transforms '
                   'into the geometry without moving the parts.')
    box.setText(' '.join(lines))
    box.setInformativeText('Ctrl+Z undoes the fix. Files stay unchanged until you save or export.')
    box.setDetailedText('\n'.join(report.lines()))
    fix = box.addButton('Fix now', QtWidgets.QMessageBox.AcceptRole)
    skip = box.addButton('Keep original', QtWidgets.QMessageBox.RejectRole)
    box.setDefaultButton(fix)
    box.setEscapeButton(skip)
    if self._saving:
      self._saving.hide()
    try:
      box.exec()
    finally:
      if self._saving:
        self._saving.show()
    if box.clickedButton() is not fix:
      return []
    for obj, field, old, new in delta:
      setattr(obj, field, new)
    return delta

  def _set_model(self, model, path, kind, imported, keep_camera=False):
    if not keep_camera or self.source!=path:
      self.blender_link.stop()
    self._discard_validation()
    self.lamp_edit = None
    self.undo_stack.clear()
    self._baseline = history.snapshot(model)
    self.mat_panel._opacity_timer.stop()
    self.mat_panel._opacity_value = None
    self.mat_panel.material = None
    self.node_panel.node = None
    self.model = model
    self.source = path
    if kind == 'kn5' and not keep_camera:
      self.export_path = None
    self.source_kind = kind
    self.imported_textures = imported
    self._set_dirty(False)
    if self.live_view:
      self.live_view.reset_model()
    else:
      self.center.setCurrentIndex(1)
    self._fill_tree()
    self._fill_materials()
    self._fill_textures()
    self.props.setCurrentWidget(self.props_empty)
    self.issues.clear()
    self._compute_physics()
    self._fill_skins()
    self._sync_circuit()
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
    return {'import': {'up': up, 'scale': scale, 'ks_ini':self.use_ks_ini, **self.material_options},
            'source_materials':self.source_materials,
            'export_path': self.export_path}

  def _prepare_car_output(self, *, car=False, fit=False):
    if not car and self.car and self.car.saved:
      main = carfolder.lods_model(self.car.work_dir)
      car = bool(main and main.lower() == self.car.model_file.lower())
    ready, notes = self._save_step('Checking materials and wheels',
                                   carbase.prepare_export, self.model, car=car, fit=fit)
    if notes:
      self.import_notes.extend(('info', text, '') for text in notes)
      # Export repairs can return a replacement document. Preserve the
      # original and its earlier edit history without mutating its nodes.
      delta = [(None, 'model', self.model, ready)]
      self._restore_edit(delta, True)
      self.undo_stack.push(history.Edit('export repairs', delta, self._restore_edit))
    return notes

  def _repair_data(self, path, *, car=False):
    from .. import datarepair
    report = self._save_step('Checking car data', datarepair.repair,
                             self.model, path, car=car)
    self._show_repairs(report)
    return report

  def _show_repairs(self, report):
    self.import_notes = [item for item in self.import_notes
                         if not item[1].startswith('[data] ')]
    self.import_notes.extend((level, '[data] ' + text, '') for level, text in report)
    self._refresh_issues()
    if report:
      self.d_issues.show()
      self.d_issues.raise_()

  def _save_step(self, label, fn, *args, **kwargs):
    if self._saving is None:
      return fn(*args, **kwargs)
    return self._saving.run(label, fn, *args, **kwargs)

  def _with_save_progress(self, name, operation, *args, caption='Saving'):
    from .save_progress import SaveProgress
    if self._saving or self._jobs:
      return False
    timers = [t for t in (self._poll_timer, self._refresh_timer, self._issues_timer,
                          self._driver_timer, self._wheel_timer) if t.isActive()]
    for timer in timers:
      timer.stop()
    self._discard_validation()
    self._saving = SaveProgress(self, name, caption)
    try:
      self._saving.show()
      return operation(*args)
    finally:
      self._saving.finish()
      self._saving = None
      for timer in timers:
        timer.start()

  def save(self):
    self.mat_panel._commit_opacity()
    if not self.model:
      return False
    if self._saving or self._jobs:
      self.statusBar().showMessage('Wait for the current operation to finish before saving.', 4000)
      return False
    if self.source_kind == 'fbx' and self.car and not self.car.saved:
      return self.save_car_as()
    target = self.car.model_path if self.source_kind == 'fbx' and self.car else self.source
    return self._with_save_progress(target, self._save_current)

  def _save_current(self):
    try:
      lamps = self._pending_lamps()
      if lamps:
        self.lamp_edit.check(self)
        stack = self.undo_stack
        lo, hi = sorted((stack.cleanIndex(), stack.index()))
        if lo >= 0 and all(stack.command(i).delta[0][0] is self.lamp_edit for i in range(lo, hi)):
          self._save_lamps()
          self._set_dirty(False)
          return True
      if self.source_kind == 'fbx':
        if self.car is not None:
          self._prepare_car_output(car=True)
          with carfolder.protect_lods(self.car.work_dir):
            self._repair_data(self.car.model_path, car=True)
            self._save_step('Writing car KN5', self.car.write_model, self.model)
        self._save_fbx_settings()
        where = self.car.work_dir if self.car else self.source
        self.statusBar().showMessage(f'Saved to {where}', 8000)
      else:
        self._prepare_car_output()
        self._save_step('Creating KN5 backup', carfolder.backup_original, self.source)
        with carfolder.protect_lods(os.path.dirname(self.source)):
          self._repair_data(self.source)
          self._save_step('Writing KN5', kn5.write, self.model, self.source)
        self.statusBar().showMessage(
          f'Saved {os.path.basename(self.source)} (original kept as .bak)',
          6000)
      if lamps:
        self._save_lamps()
    except carbase.BaseError as exc:
      QtWidgets.QMessageBox.warning(self, 'Save', str(exc))
      return False
    except Exception as exc:
      self._error('Save', f'{exc}\n\n{traceback.format_exc()}')
      return False
    self._check_car_health()
    self._set_dirty(False)
    return True

  def _save_lamps(self):
    self._save_step('Writing lights.ini', self.lamp_edit.save)
    if self.data_window is not None:
      self.data_window.reload_clean_files()
    self.statusBar().showMessage('Saved lights.ini with backup', 6000)

  def _save_fbx_settings(self):
    self._save_step('Writing model import settings', self._write_settings)

  def _write_settings(self):
    sp = project.settings_path(self.source)
    extra = self._settings_payload()
    if self.car is not None and self.car.saved:
      extra.update(car_folder=self.car.work_dir, car_model_file=self.car.model_file)
    project.save(sp, self.model, self.imported_textures, extra=extra)

  def save_car_as(self):
    if not self._check_lamp_edits():
      return False
    self.mat_panel._commit_opacity()
    if not self.model:
      return False
    if self.car is None:
      stem = os.path.splitext(os.path.basename(self.source or 'car'))[0]
      self.car = carfolder.CarProject.create_temp(stem)
    from .save_car import SaveCarDialog
    stem = os.path.splitext(os.path.basename(self.source or ''))[0]
    dlg = SaveCarDialog(self, self.car, self.settings, display_name=stem)
    if dlg.exec() != QtWidgets.QDialog.Accepted:
      return False
    o = dlg.options()
    if o['donor'] is not None and not self._can_rebuild_data(o['dest']):
      return False
    return self._with_save_progress(o['dest'], self._save_as, o)

  def _save_as(self, o):
    from .. import universal
    QtWidgets.QApplication.setOverrideCursor(Qt.WaitCursor)
    try:
      base = None
      if o['donor'] == '' and universal.is_new(o['dest']):
        self.car, self.model, base = self._save_step(
          'Building car and writing KN5', universal.create,
          self.model, o['dest'], o['model_file'], o['name'], o['brand'], self.car,
          preset=o.get('preset'))
        path = self.car.model_path
        if self.source_kind == 'kn5':
          self.source = path
          self.export_path = None
        self._set_model(self.model, self.source, self.source_kind,
                        self.imported_textures, keep_camera=True)
      else:
        self._prepare_car_output(car=True, fit=o['donor'] is not None)
        if not self.car.saved:
          self._fill_ui_car(o)
        check_data = o['donor'] is None and not universal.is_new(o['dest'])
        repairs = []

        def repair(path):
          from .. import datarepair
          repairs.extend(datarepair.repair(self.model, path))

        path = self._save_step('Copying car files and writing KN5', self.car.save_to,
                               o['dest'], self.model, o['model_file'],
                               before_write=repair if check_data else None)
        # Save car mod switches the working folder. Ctrl+S, recovery and
        # subsequent exports must follow the same KN5, even if a later
        # optional step (building physics, preview etc.) fails.
        if self.source_kind == 'kn5':
          self.source = path
          self.export_path = None
          self.autosave.track()
          self._update_title()
        if check_data:
          self._show_repairs(repairs)
        if o['donor'] is not None:
          base = self._save_step('Building car physics', carbase.build_base,
                                 self.model, self.car.work_dir,
                                 o['donor'] or None, self.car.model_file,
                                 o['name'] or None, preset=o.get('preset'))
          self._repair_data(path, car=True)
      self._write_preview()
      if self.source_kind == 'fbx':
        self._save_fbx_settings()
    except carbase.BaseError as exc:
      QtWidgets.QApplication.restoreOverrideCursor()
      QtWidgets.QMessageBox.warning(self, 'Save car mod', str(exc))
      return False
    except Exception as exc:
      QtWidgets.QApplication.restoreOverrideCursor()
      self._error('Save car mod', f'{exc}\n\n{traceback.format_exc()}')
      return False
    QtWidgets.QApplication.restoreOverrideCursor()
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

  def _can_rebuild_data(self, folder):
    dest = os.path.normcase(os.path.abspath(os.path.join(folder, 'data')))
    for window, title in ((self.data_window, 'Car data'), (self.wheel_window, 'Wheel placement')):
      if window is None or not window.dirty:
        continue
      path = window.folder if window is self.data_window else window.setup.data_dir
      if os.path.normcase(os.path.abspath(path)) == dest:
        QtWidgets.QMessageBox.warning(self, 'Build car base',
          f'Save or discard the pending edits in {title} before replacing this data folder.')
        return False
    return True

  def build_car_base(self):
    if not self._check_lamp_edits():
      return False
    self.mat_panel._commit_opacity()
    if self.model is None or self.car is None:
      return
    if not self._can_rebuild_data(self.car.work_dir):
      return
    from .save_car import physics_combo
    box = QtWidgets.QDialog(self)
    box.setWindowTitle('Build car base')
    form = QtWidgets.QFormLayout(box)
    desc = QtWidgets.QLabel(f'Rebuild {self.car.car_id} and fit its physics to this model?\n'
                            'The current data folder is backed up. An active data.acd\n'
                            'will be renamed to a disabled backup.')
    desc.setTextFormat(Qt.PlainText)
    form.addRow(desc)
    source = QtWidgets.QComboBox()
    source.addItems(['Clean base (RWD)', 'From another car…'])
    profile = physics_combo()
    form.addRow('Base', source)
    form.addRow('Physics preset', profile)
    buttons = QtWidgets.QDialogButtonBox(QtWidgets.QDialogButtonBox.Cancel)
    buttons.addButton('Build…', QtWidgets.QDialogButtonBox.AcceptRole)
    buttons.accepted.connect(box.accept)
    buttons.rejected.connect(box.reject)
    form.addRow(buttons)
    if box.exec()!=QtWidgets.QDialog.Accepted:
      return
    donor = None
    if source.currentIndex():
      start = self.settings.value('ac_dir') or carfolder.find_ac_dir() or ''
      start = carfolder.cars_dir(start) if carfolder.is_ac_dir(start) else ''
      donor = QtWidgets.QFileDialog.getExistingDirectory(
        self, 'Base car (its physics is fitted to this model)', start)
      if not donor:
        return
    QtWidgets.QApplication.setOverrideCursor(Qt.WaitCursor)
    try:
      self._prepare_car_output(fit=True)
      if self.car.saved:
        self.car.write_model(self.model)
      rep = carbase.build_base(self.model, self.car.work_dir, donor,
                               self.car.model_file, preset=profile.currentData())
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
    box.setText((f'Physics preset: {rep["preset"]}\n' if rep.get('preset') else '') +
                'The car base was rebuilt and fitted to the model. Physics '
                '(engine, gearbox, tyres, mass) comes from the base car; '
                'tune it in Car › Car data.')
    box.setDetailedText('\n'.join(lines))
    box.exec()

  def _check_car_health(self, ask=False):
    """Problems that would make the game crash on this car."""
    if self.car is None or not self.car.saved:
      return []
    problems = self._save_step('Checking car folder', carbase.check_folder, self.car.work_dir)
    if self.model is not None:
      problems += self._save_step('Checking car references', carbase.missing_references,
                                  self.model, self.car.work_dir)
    self.import_notes = [n for n in self.import_notes
                         if not n[1].startswith('[car] ')]
    for level, text in problems:
      self.import_notes.insert(0, (level, '[car] ' + text, ''))
    self._refresh_issues()
    errors = [t for lv, t in problems if lv == 'error']
    if errors and ask:
      r = QtWidgets.QMessageBox.warning(
        self, 'Check car data',
        'These issues may prevent the car from loading:\n\n• ' +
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
    if self.live_view:
      return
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
          if self._texture_job:
            # Save As may have started while an OpenGL preview was loading.
            self._refresh_textures()
          if self.view.custom_showroom and not self.view.custom_showroom.ready():
            return
          img = self.view.grabFramebuffer()
        img.save(p, 'JPG', 90)

  def _update_car_label(self):
    if self.car is None:
      self.car_label.setText('')
      return
    state = '' if self.car.saved else ' (temporary — Save to choose where)'
    from ..cardata import CarData
    source = CarData(self.car.work_dir)
    if source.packed:
      state = ' - ' + (source.error or 'data.acd (read-only)')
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

  def open_data_window(self, *, tune=False):
    if self.car is None:
      return
    data = self.car.data_dir
    from ..cardata import CarData
    packed = CarData(self.car.work_dir).packed
    files = [] if packed or not os.path.isdir(data) else os.listdir(data)
    if not packed and not (tune and os.path.isdir(data)) and len([f for f in files if not f.lower().endswith('.bak')]) <= 1:     # only lods.ini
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
      self.data_window.data_changed.connect(self._data_changed)
    if self.data_window.folder != data or not self.data_window.dirty:
      self.data_window.set_folder(data, self.car.car_id)
    if self.data_window.folder != data:
      return
    if tune and not packed and os.path.isdir(data):
      self.data_window.tune_physics(direct=True)
      return
    if tune and packed:
      self.data_window.statusBar().showMessage('Packed data.acd is read-only. Unpack it before tuning physics.')
    self.data_window.show()
    self.data_window.raise_()
    self.data_window.activateWindow()

  def _data_changed(self):
    if self.wheel_window is not None and not self.wheel_window.dirty:
      self._sync_wheel_window()
    self._physics_changed()

  def open_inspector(self):
    from .inspector import Inspector
    self.mat_panel._commit_opacity()
    dialog = Inspector(self)
    dialog.exec()
    dialog.deleteLater()

  def _drive_result(self):
    if self.test_drive.result:
      self.statusBar().showMessage(self.test_drive.result,15000)
      self.test_drive.result = None

  def open_studio(self,key):
    from pathlib import Path
    if self._jobs or self._saving or not self.model:
      self.statusBar().showMessage('Finish loading the model first.',4000)
      return
    self.mat_panel._commit_opacity()
    try:
      if key in ('paint','lighting'):
        from .studio_tools import open_paint,open_lighting
        return (open_paint if key=='paint' else open_lighting)(self)
      if key=='link':
        return self.blender_link.dialog()
      if key in ('dyno','test','suspension'):
        from .vehicle_lab import open_lab
        return open_lab(self,key)
      from . import production as p, release_tools as release
      if key=='parts':
        path,_ = QtWidgets.QFileDialog.getOpenFileName(self,'Select donor model',self._last_dir(),
                      'Models (*.kn5 *.blend *.fbx)')
        if not path:
          return
        model = p.work(self,'Reading donor model',p.models.load_source,path)
        dlg = p.Parts(self,model,path)
      elif key=='library':
        from .part_library import PartLibrary
        dlg = PartLibrary(self)
      elif key=='dash':
        from .digital_dash import DigitalDash
        dlg = DigitalDash(self)
      elif key=='mirrors':
        from .mirror_editor import MirrorEditor
        dlg = MirrorEditor(self)
      elif key=='driver_motion':
        if self.car is None:
          raise ValueError('Open a car folder first.')
        from .driver_motion import DriverMotion
        dlg = DriverMotion(self)
      elif key=='cabin':
        if not self._check_lamp_edits():
          return
        from .interior_lights import InteriorLights
        dlg = InteriorLights(self)
      elif key=='motion':
        if not self._check_lamp_edits():
          return
        from .motion_studio import MotionStudio
        folder = Path(self.car.work_dir) if self.car and self.car.saved else None
        if folder is None and self.source_kind=='kn5':
          candidate = Path(self.source).parent
          if (candidate/'extension').is_dir() or (candidate/'data.acd').is_file():
            folder = candidate
        selection = self._selected_nodes()
        node = selection[0] if len(selection)==1 else None
        if node and node.is_mesh:
          node,_ = p.models.locate(self.model,node)
        dlg = MotionStudio(self,self.model,folder,self.skin_box.currentData(),selected=node.name if node else None)
      else:
        cls = {'hull':p.Collider,'lods':p.Lods,'recognize':p.AutoSetup,'lamps':p.AutoSetup,
               'drive':release.Practice,'card':release.Card,'versions':release.Versions,
               'package':release.Package}[key]
        dlg = cls(self)
        if key=='lamps':
          dlg.tabs.setCurrentIndex(1)
          dlg.only.setChecked(True)
      try:
        dlg.exec()
      finally:
        dlg.deleteLater()
        if key=='motion':
          self.showroom.reload()
          if self.data_window and self.data_window.isVisible():
            self.data_window.reload_clean_files()
    except Exception as exc:
      self._error('Studio',str(exc))

  def open_diagnostics(self):
    from .diagnostics import Diagnostics
    self.mat_panel._commit_opacity()
    if not self.model:
      return
    dialog = Diagnostics(self)
    try:
      if dialog.exec() == QtWidgets.QDialog.Accepted and dialog.node is not None:
        self._viewport_clicked(dialog.node)
    finally:
      dialog.deleteLater()

  def open_texture_manager(self):
    from .texture_manager import open_texture_manager
    self.mat_panel._commit_opacity()
    if self.model:
      open_texture_manager(self)

  def _pending_lamps(self):
    return self.lamp_edit and self.lamp_edit.current != self.lamp_edit.disk

  def _check_lamp_edits(self):
    if self._pending_lamps():
      QtWidgets.QMessageBox.warning(self, 'Lights', 'Save (Ctrl+S) or undo the lamp edit first.')
      return False
    return True

  def open_sound(self):
    if not self.car or not self._check_lamp_edits():
      return
    from .sound_window import SoundWindow
    try:
      dialog = SoundWindow(self,self.car.work_dir,self._ac_dir(),allow_swap=self.car.saved)
    except (OSError,ValueError) as exc:
      QtWidgets.QMessageBox.warning(self,'Engine sound',str(exc))
      return
    try:
      if dialog.exec()==QtWidgets.QDialog.Accepted and dialog.backup:
        self.statusBar().showMessage(f'Sound saved. Backup in {dialog.backup}',12000)
    finally:
      dialog.deleteLater()

  def open_effects(self, *, csp=False):
    if not self._check_lamp_edits():
      return False
    from pathlib import Path
    from .effects_window import EffectsWindow
    self.mat_panel._commit_opacity()
    folder = Path(self.car.work_dir) if self.car and self.car.saved else None
    if folder is None and self.source_kind == 'kn5':
      candidate = Path(self.source).parent
      if (candidate / 'extension').is_dir() or (candidate / 'data.acd').is_file():
        folder = candidate
    try:
      window = EffectsWindow(self, self.model, folder, self.skin_box.currentData())
      if csp:
        window.tabs.setCurrentIndex(1)
        nodes = self._selected_nodes()
        if self.pick_bar.isVisible() and len(nodes)==1 and nodes[0].is_mesh:
          window.pick(nodes[0])
    except (OSError, ValueError) as exc:
      self._error('Car tools', str(exc))
      return
    # Mirror the light preview in the active renderer, including AC Native.
    # The showroom restores its own switches and blink timer on reload.
    if not self.live_view and self.view.scene and self.view.scene.model is self.model:
      self.showroom.blink.stop()
      def mirror(lamps):
        self.showroom.preview_controls = window.preview_controls
        self.showroom.headlamps = window.headlamps
        self.view.set_lamps(lamps, window.view.beam[-1])
      window.light_preview.connect(mirror)
      mirror(window.view.lamps)
    try:
      window.exec()
    finally:
      window.deleteLater()
      self.showroom.preview_controls = None
      self.showroom.reload()
      if self.data_window is not None and self.data_window.isVisible():
        self.data_window.reload_clean_files()

  def export_kn5(self):
    self.mat_panel._commit_opacity()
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
      output = self.model
      if self.a_dds.isChecked():
        from .. import dds
        output, notes = dds.prepare(output, os.path.dirname(path))
        report.extend(notes)
      with carfolder.staged_export(output, path) as backup:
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
    # On Windows each standardIcon call can query the shell.
    file_icon = self.style().standardIcon(QtWidgets.QStyle.SP_FileIcon)
    folder_icon = self.style().standardIcon(QtWidgets.QStyle.SP_DirIcon)

    def add(node, parent_item):
      mat = ''
      if node.is_mesh and 0 <= node.material < len(self.model.materials):
        mat = self.model.materials[node.material].name
      it = QtWidgets.QTreeWidgetItem([node.name, mat])
      it.setData(0, ROLE_OBJ, node)
      it.setIcon(0, file_icon if node.is_mesh else folder_icon)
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
    self._record('assign material')
    bridge = self.view.custom_showroom
    if not hasattr(bridge,'nodes_changed') or not bridge.nodes_changed(nodes):
      self._refresh_timer.start()
    self._issues_timer.start()

  def _tree_selected(self):
    self.pick_bar.hide()
    nodes = self._selected_nodes()
    self.view.node_overlay.select(nodes)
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

  def _update_node_item(self, node):
    it = self._node_items.get(id(node))
    if it is not None:
      it.setText(0, node.name)
      if node.is_mesh and 0 <= node.material < len(self.model.materials):
        it.setText(1, self.model.materials[node.material].name)
      it.setForeground(0, QtGui.QBrush(
        QtGui.QColor(130, 130, 130) if node.is_mesh and not node.visible
        else self.palette().color(QtGui.QPalette.Text)))

  def _node_changed(self, kind):
    node = self.node_panel.node
    if node.is_mesh and kind == 'name':
      self._show_mesh_material([node])
    self._update_node_item(node)
    bridge = self.view.custom_showroom
    patched = (kind in ('name','flags','material') and hasattr(bridge,'nodes_changed')
               and bridge.nodes_changed([node]))
    if not patched and bridge and kind in ('name', 'flags'):
      # CM reads node state, including the transparent pass, from the KN5.
      self._refresh_timer.start()
    elif not patched and kind == 'flags':
      self.view.materials_changed()
    if kind == 'material':
      self._sync_material(node.material)
      if not patched:
        self._refresh_timer.start()
    self._record('node ' + kind)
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
    self.view.node_overlay.select([])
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

  def _finish_slider(self):
    if self.model:
      self._record('material values')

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
    if kind in ('render', 'shader') or self.view.custom_showroom:
      self.view.materials_changed()
    else:
      self.view.update()
    if kind != 'values' or not any(row.slider.isSliderDown()
                                   for row in self.mat_panel.simple.values()):
      self._record('material ' + kind)
    self._issues_timer.start()

  def _new_material(self):
    if not self.model:
      return
    from .. import shaders
    m = kn5.Material(f'material_{len(self.model.materials)}')
    shaders.apply_preset(m, 'ksPerPixel')
    self.model.materials.append(m)
    self._fill_materials(select=len(self.model.materials) - 1)
    self._record('new material')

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
    self._record('duplicate material')

  def _del_material(self):
    self.mat_panel._commit_opacity()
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
    self._record('delete material')
    self._refresh_timer.start()

  # Textures ----------------------------------------------------------------
  def _texture_item(self, t, it=None):
    if it is None:
      it = QtWidgets.QListWidgetItem(self.tex_list)
    it.setText(f'{t.name}\n{len(t.data) / 1024:,.0f} KB')
    it.setIcon(QtGui.QIcon())
    it.setData(ROLE_OBJ, t)
    self._thumb_queue[self.tex_list.row(it)] = t
    if not self._thumb_job and len(self._thumb_queue) == 1:
      QtCore.QTimer.singleShot(0, self, self._next_thumbnail)
    return it

  @QtCore.Slot()
  def _next_thumbnail(self):
    if self._thumb_job or self._texture_job or not self._thumb_queue:
      return
    row = next(iter(self._thumb_queue))
    tex = self._thumb_queue.pop(row)
    self._thumb_target = row, tex, tex.data
    job = self._thumb_job = _Job(_thumbnail, tex.data, not (self.view.custom_showroom or self.live_view))
    job.signals.result.connect(self._thumbnail_ready)
    job.signals.error.connect(self._thumbnail_error)
    QtCore.QThreadPool.globalInstance().start(job)

  @QtCore.Slot(str)
  def _thumbnail_error(self, reason):
    self._thumbnail_ready(None)

  @QtCore.Slot(object)
  def _thumbnail_ready(self, result):
    row, tex, data = self._thumb_target
    self._thumb_target = self._thumb_job = None
    it = self.tex_list.item(row)
    if (result and it is not None and it.data(ROLE_OBJ) is tex
        and tex.data is data and row not in self._thumb_queue):
      w, h, img = result
      it.setText(f'{tex.name}\n{len(data) / 1024:,.0f} KB · {w}×{h}')
      it.setIcon(QtGui.QIcon(QtGui.QPixmap.fromImage(img)))
    self._next_thumbnail()

  def _fill_textures(self, select=None):
    self._thumb_queue.clear()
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
      'Images (*.dds *.png *.jpg *.jpeg *.tga *.psd *.PSD);;All files (*)')
    last = None
    occupied = {t.name.lower() for t in self.model.textures}
    occupied.update(os.path.basename(f).lower() for f in files)
    for f in files:
      name = os.path.basename(f)
      try:
        with open(f, 'rb') as fp:
          data = fp.read()
        if name.lower().endswith('.psd'):
          data = convert.psd_image(data)
          name = convert.psd_name(name, occupied)
          occupied.add(name.lower())
      except (OSError, ValueError) as exc:
        self._error('Add textures', f'{name}: {exc}')
        continue
      t = self.model.texture(name)
      if t:
        t.data = data
      else:
        t = kn5.Texture(name, data)
        self.model.textures.append(t)
      last = t
    if last is not None:
      self._fill_textures(select=last)
      self._record('add textures')
      self._refresh_textures()
      self._issues_timer.start()

  def _replace_texture(self):
    it = self.tex_list.currentItem()
    if not it:
      return
    t = it.data(ROLE_OBJ)
    f, _ = QtWidgets.QFileDialog.getOpenFileName(
      self, f'Replace {t.name}', self._last_dir(),
      'Images (*.dds *.png *.jpg *.jpeg *.tga *.psd *.PSD);;All files (*)')
    if f:
      try:
        with open(f, 'rb') as fp:
          data = fp.read()
        if f.lower().endswith('.psd'):
          data = convert.psd_image(data, t.name)
      except (OSError, ValueError) as exc:
        self._error('Replace texture', str(exc))
        return
      t.data = data
      self._fill_textures(select=t)
      self._record('replace texture')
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
    self._record('remove texture')
    self._refresh_textures()
    self._issues_timer.start()

  # Viewport ----------------------------------------------------------------
  def _snapshot_skin(self):
    folder = self.skin_box.currentData()
    if not folder:
      return None
    try:
      snapshot = {}
      names = {t.name.casefold() for t in self.model.textures}
      names.update(s.texture.casefold() for m in self.model.materials for s in m.samplers
                   if s.texture)
      with os.scandir(folder) as entries:
        for entry in entries:
          if entry.name.casefold() in names and entry.is_file():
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
      self.view.skin_revision += 1
      self._refresh_textures()

  def _cancel_textures(self):
    if self._texture_job:
      self._texture_cancel.set()
      self._texture_job = None

  def _refresh_textures(self):
    scene = self.view.scene
    if scene is None:
      return
    self._cancel_textures()
    self._skin_snapshot = self._snapshot_skin()
    scene.skin_dir = self.skin_box.currentData()
    if self.view.custom_showroom or self.live_view:
      # CM reads the original bytes. Only the material panel needs skin names.
      from ..custom_showroom import skin_files
      self._apply_textures(({}, list(skin_files(self.model, scene.skin_dir))))
      return
    inputs = viewer.texture_inputs(scene, self.model, scene.skin_dir)
    # Keep tiny edits synchronous for immediate picker previews.
    size = sum(len(data) for _, data, _ in inputs.values() if data)
    size += sum(n for _, n in (self._skin_snapshot or {}).values())
    if self._saving or size < 512 * 1024:
      self._apply_textures(self._save_step('Loading preview textures', viewer.decode_inputs, inputs))
      return
    scene.skin_overrides = [name for name, (path, _, car) in inputs.items() if path and car]
    self.mat_panel.set_skin_overrides(scene.skin_overrides, scene.skin_dir)
    self._texture_cancel = threading.Event()
    job = self._texture_job = _Job(viewer.decode_inputs, inputs, self._texture_cancel)
    job.signals.result.connect(self._textures_ready)
    job.signals.error.connect(self._textures_failed)
    self.statusBar().showMessage('Loading preview textures…')
    QtCore.QThreadPool.globalInstance().start(job)

  @QtCore.Slot(object)
  def _textures_ready(self, result):
    if self._texture_job and self.sender() is self._texture_job.signals:
      self._texture_job = None
      self._apply_textures(result)

  @QtCore.Slot(str)
  def _textures_failed(self, error):
    if self._texture_job and self.sender() is self._texture_job.signals:
      self._texture_job = None
      self.statusBar().showMessage('Texture loading failed. ' + error.splitlines()[0], 8000)
      self._next_thumbnail()

  def _apply_textures(self, result):
    scene = self.view.scene
    scene.decoded, scene.skin_overrides = result
    self.view.set_textures(scene.decoded)
    self.mat_panel.set_skin_overrides(scene.skin_overrides, scene.skin_dir)
    if self.statusBar().currentMessage() == 'Loading preview textures…':
      self.statusBar().clearMessage()
    self._next_thumbnail()

  def _snapshot_data(self):
    """{file name: (mtime_ns, size)} of the car's data files."""
    if self.car is None:
      return None
    out = {}
    try:
      archive = os.path.join(self.car.work_dir, 'data.acd')
      if os.path.isfile(archive):
        st = os.stat(archive)
        return {'data.acd': (st.st_mtime_ns, st.st_size, st.st_ino)}
      if not os.path.isdir(self.car.data_dir):
        return {}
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
      if self.wheel_window is not None and not self.wheel_window.dirty:
        self._sync_wheel_window()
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
      report = self._save_step('Checking wheel positions', carcheck.analyze, self.model)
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
          self.model, self._save_step('Aligning wheels', carcheck.analyze, self.model), self.layout)
      ghosts = carphysics.ghost_tyres(self.layout)
    try:
      scene = self._save_step('Building 3D preview', viewer.build_from_model,
                              self.model, offsets, ghosts, self.skin_box.currentData(),
                              self._posed_driver(), defer_textures=True)
    except Exception as exc:
      self._error('Viewport', f'{exc}\n\n{traceback.format_exc()}')
      return
    scene.car_folder = self.car.work_dir if self.car else None
    self._mesh_index = {id(n): i for i, n in enumerate(scene.mesh_nodes)}
    selected = self.view.selected
    self.view.set_scene(scene, keep_camera=keep_camera)
    self.view.node_overlay.select(self._selected_nodes())
    self._refresh_textures()
    self.view.set_selected(selected)
    self.showroom.sync()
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

  def _toggle_empties(self,on):
    self.view.node_overlay.configure(on,self.a_origins.isChecked())

  def _toggle_origins(self,on):
    if on:
      self.a_empties.setChecked(True)
    self._toggle_empties(self.a_empties.isChecked())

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
    if self.view.custom_showroom or self.live_view:
      # Driver positioning needs the SDK's live skeleton overlay.
      self._select_environment('Showroom', remember=False)
      self.statusBar().showMessage('Switched to SDK Showroom for the driver overlay.', 5000)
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

  def showEvent(self, event):
    super().showEvent(event)
    if self.model is not None:
      self._sync_circuit()

  def _set_renderer(self, name, restore=True):
    from .cm_view import CustomShowroom
    native = name in ('Custom Showroom', 'AC Native')
    game = name == 'AC Live'
    was_live = self.live_view is not None
    if was_live and not game:
      self.live_view.shutdown()
      self.center.setCurrentIndex(1 if self.model else 0)
      self.center.removeWidget(self.live_view)
      self.live_view.deleteLater()
      self.live_view = None
    elif game and not was_live:
      from .live import LiveView
      self.live_view = LiveView(self)
      self.center.addWidget(self.live_view)
      self.center.setCurrentWidget(self.live_view)
    for action in (self.a_wire, self.a_shadows, self.a_ground, self.a_empties, self.a_origins):
      action.setEnabled(not game)
    self.preset_action.setVisible(name == 'Custom Showroom')
    self.native_action.setVisible(name == 'AC Native')
    if hasattr(self, 'showroom'):
      self.showroom.show_native(name == 'AC Native')
      self.showroom.place()
    self._fit_preview_toolbar()
    active = self.view.custom_showroom
    if active and active.title != name:
      if hasattr(self, 'showroom'):
        self.showroom.config_controls(set())
      self.view.custom_showroom = None
      active.close()
      active.deleteLater()
    if native and not self.view.custom_showroom:
      if name == 'AC Native':
        from .native_view import NativeView
        bridge = self.view.custom_showroom = NativeView(self)
      else:
        bridge = self.view.custom_showroom = CustomShowroom(self.view)
      bridge.failed.connect(self._native_failed, Qt.QueuedConnection)
      if restore and name == 'Custom Showroom':
        self.preset_button.restore()
    if (active is not self.view.custom_showroom or game != was_live) and self.view.scene and self.view.scene.model is self.model:
      if getattr(self.view.scene,'native_edits',False):
        self._rebuild_view(keep_camera=True)
      else:
        self._refresh_textures()
    self.a_cull.setEnabled(name != 'Custom Showroom' and not game)
    for action in (self.a_game_light, self.a_lit, self.a_tex):
      action.setEnabled(not (native or game))
    self.a_sky.setChecked(name in ('Sky', 'Drift'))
    self.view.environment = 'custom' if native else 'sky' if self.a_sky.isChecked() else 'studio'

  @QtCore.Slot(str)
  def _native_failed(self, reason):
    if self.view.custom_showroom and self.sender() is self.view.custom_showroom:
      if self.view.custom_showroom.title == 'AC Native':
        self._native_for_cars = None
        self.env_box.setCurrentText('Showroom')
        self._set_renderer('Showroom')
        self._update_actions()
        self.view.update()
        self.statusBar().showMessage('AC Native unavailable. Using SDK Showroom. ' + reason, 20000)
        return
      if self.preset_button.key:
        from ..cm_presets import STUDIO
        self.preset_button.display(STUDIO)
        self.view.custom_showroom.deleteLater()
        self.view.custom_showroom = None
        self._set_renderer('Custom Showroom', restore=False)
        self.statusBar().showMessage('Preset unavailable. Restored SDK Studio. ' + reason, 20000)
        return
      self._select_environment('Showroom')
      self.statusBar().showMessage('Custom Showroom unavailable. Using SDK Showroom. ' + reason, 20000)

  def _select_environment(self, name, remember=True):
    drift = name == 'Drift'
    self._explicit_track = drift
    self.env_box.setCurrentText(name)
    self.a_circuit.setChecked(drift)
    self._set_renderer(name)
    self._update_actions()
    self._native_for_cars = False
    if drift:
      self.a_game_light.setChecked(True)
      self.view.game_shading = True
      self.a_ground.setChecked(True)
      self.view.ground = True
    if remember and not self.live_view:
      self.settings.setValue('renderer_chosen', True)
      self.settings.setValue('drift_preview', drift)
      self.settings.setValue('preview_environment', name)
    self._sync_circuit()

  def _toggle_circuit(self, on):
    self._select_environment('Drift' if on else 'Showroom')

  def _sync_circuit(self):
    from .. import circuit
    is_car = bool(self.model and self.model.root and
                  (self.car or any(n.name.upper().startswith('WHEEL_') for n, _, _ in self.model.root.walk())
                   or self._explicit_track))
    if self._native_for_cars and is_car != bool(self.view.custom_showroom):
      name = self._native_for_cars if is_car else 'Sky'
      self.env_box.setCurrentText(name)
      self._set_renderer(name)
    enabled = bool(is_car and self.a_circuit.isChecked() and self.view.game_shading)
    self.a_circuit.setEnabled(bool(self.model))
    if self.view.custom_showroom or self.live_view:
      self.view.use_circuit(False)
      return
    self.env_box.setCurrentText('Drift' if enabled else 'Sky' if self.a_sky.isChecked() else 'Showroom')
    self.view.use_circuit(enabled and self.view.circuit_loaded())
    if not enabled or self.view.circuit_loaded() or self._circuit_job or not self.isVisible():
      return
    path = circuit.drift_path(self._ac_dir())
    if not path:
      self.env_box.setCurrentText('Sky')
      self.statusBar().showMessage('Drift not installed. Using sky reflections.', 5000)
      return
    # Don't block editing or saving while reading the track.
    self._circuit_job = _Job(circuit.load, path)
    self._circuit_job.signals.result.connect(self._circuit_ready)
    self._circuit_job.signals.error.connect(self._circuit_error)
    self.statusBar().showMessage('Loading Drift surroundings…')
    QtCore.QThreadPool.globalInstance().start(self._circuit_job)

  @QtCore.Slot(object)
  def _circuit_ready(self, data):
    self._circuit_job = None
    self.view.set_circuit(data)
    self._sync_circuit()
    if self.a_circuit.isChecked():
      self.statusBar().showMessage('Drift surroundings loaded', 2500)

  @QtCore.Slot(str)
  def _circuit_error(self, message):
    self._circuit_job = None
    self.view.use_circuit(False)
    if self.a_circuit.isChecked():
      self.env_box.setCurrentText('Sky')
    self.statusBar().showMessage('Drift preview unavailable: ' + message.splitlines()[0], 8000)

  def _toggle_game_light(self, on):
    self.view.game_shading = on
    self._sync_circuit()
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
      # Mirrored nodes may already have been baked before the GPU pass failed.
      partial = list(history.changes(self._baseline, history.snapshot(self.model)))
      if partial:
        self._restore_edit(partial, False)
      self._error('Fix inside-out surfaces', f'{exc}\n\n{traceback.format_exc()}')
      return
    QtWidgets.QApplication.restoreOverrideCursor()
    changed = bool(report.flipped or report.unmirrored)
    if changed:
      self._record('fix inside-out surfaces')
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
                  'press Ctrl+Z in the editor.')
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
    self._update_car_label()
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
    self._select_environment('Sky' if on else 'Showroom')

  def _toggle_lit(self, on):
    self.view.lit = on
    self.view.materials_changed()

  def _screenshot(self):
    if self._texture_job:
      self.statusBar().showMessage('Waiting for preview textures.', 3500)
      return
    if self.view.custom_showroom and not self.view.custom_showroom.ready():
      self.statusBar().showMessage(f'Waiting for {self.view.custom_showroom.title} to finish rendering.', 3500)
      return
    if self.live_view:
      img = self.live_view.image
      if img.isNull():
        self.statusBar().showMessage('Waiting for an AC Live frame.', 3500)
        return
    else:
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
    """Validate synchronously: explicit refreshes and saves need current results."""
    if self._saving and self.sender() is self._issues_timer:
      return
    self._discard_validation()
    if not self.model:
      return
    self.issues.clear()
    try:
      found = self._save_step('Validating model', run_validation, self.model)
    except Exception as exc:
      found = [('error', f'Validation failed: {exc}', '')]
    self._show_issues(found)

  def _discard_validation(self):
    """Drop the pending request and reject the running job's result."""
    self._validation_token += 1
    self._validation_pending = False

  @QtCore.Slot()
  def _start_validation(self):
    if self._saving or not self.model:
      return
    self._validation_token += 1
    self._validation_pending = True
    self._next_validation()

  def _next_validation(self):
    if self._validation_job or not self._validation_pending:
      return
    self._validation_pending = False
    if self._saving or not self.model:
      return
    job = _Job(_validate_snapshot, _validation_snapshot(self.model))
    # The pool deletes the runnable; keep its identity and signals here.
    self._validation_job = (job.signals, self._validation_token, self.model)
    job.signals.result.connect(self._validation_ready)
    job.signals.error.connect(self._validation_error)
    QtCore.QThreadPool.globalInstance().start(job)

  @QtCore.Slot(object)
  def _validation_ready(self, found):
    running, self._validation_job = self._validation_job, None
    if (running is not None and running[1] == self._validation_token and not self._issues_timer.isActive()
        and running[2] is self.model and not self._saving):
      self._show_issues(found)
    self._next_validation()

  @QtCore.Slot(str)
  def _validation_error(self, msg):
    self._validation_ready([('error', f'Validation failed: {msg}', '')])

  def _show_issues(self, found):
    self.issues.clear()
    found = list(self.import_notes) + list(found)
    lamps = getattr(self.showroom, 'lamps', None)
    if lamps is not None and self.showroom.model is self.model:
      found[:0] = [('warning', 'Lights • ' + msg, name) for name, msg in lamps.issues.items()]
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
      self.car_window.addActions([self.a_undo, self.a_redo])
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
    self._record('car structure')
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
      if p.lower().endswith(('.fbx', '.blend', '.kn5')):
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


def editor_icon():
  base = os.path.join(os.path.dirname(__file__), 'ac-sdk-evo')
  icon = QtGui.QIcon(base + '.ico')
  # Keep the original high-resolution artwork for systems without Qt's ICO plugin.
  return icon if icon.availableSizes() else QtGui.QIcon(base + '.png')


def main(argv=None):
  argv = sys.argv if argv is None else argv
  QtCore.QCoreApplication.setOrganizationName(APP)
  QtCore.QCoreApplication.setApplicationName('editor')
  if sys.platform == 'win32':
    # Give the taskbar its own application group instead of python.exe's.
    import ctypes
    ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID('ac-sdk.Editor')
  configure_opengl()
  app = QtWidgets.QApplication(argv)
  app.setWindowIcon(editor_icon())
  apply_dark_theme(app)
  win = Editor()
  win.show()
  def startup():
    if not win.autosave.manage(startup=True) and len(argv) > 1 and os.path.isfile(argv[1]):
      win.open_path(argv[1])
  QtCore.QTimer.singleShot(0, startup)
  return app.exec()
