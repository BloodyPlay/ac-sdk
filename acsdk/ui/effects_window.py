"""Car tools with a separate preview. Never edit the open KN5 in place."""
import math
from collections import Counter

from PySide6 import QtCore, QtWidgets as W
from PySide6.QtCore import Qt

from .. import driver, effects, extra_animation, motion, showroom, viewer
from ..acdata import IniDoc
from ..lamps import Lamps, GROUPS
from ..cardata import CarData
from .node_overlay import NodeOverlay


def combo(items):
  c = W.QComboBox()
  c.setSizeAdjustPolicy(W.QComboBox.AdjustToMinimumContentsLengthWithIcon)
  c.setMinimumContentsLength(14)
  c.addItems(list(items))
  return c


def spin(lo, hi, value, step):
  s = W.QDoubleSpinBox()
  s.setRange(lo, hi)
  s.setDecimals(4)
  s.setSingleStep(step)
  s.setValue(value)
  return s


def button(label, slot):
  b = W.QPushButton(label)
  b.setAutoDefault(False)
  b.clicked.connect(slot)
  return b


def note(text):
  label = W.QLabel(text)
  label.setWordWrap(True)
  label.setTextFormat(Qt.PlainText)
  return label


class EffectsWindow(W.QDialog):
  light_preview = QtCore.Signal(object)

  def __init__(self, parent, model, folder, skin=None):
    super().__init__(parent)
    self.setWindowTitle('Car • Lights, CSP and animations')
    self.resize(1110, 690)
    self.data = CarData(folder) if folder else None
    self.folder, self.model = folder, model
    self.files = {}
    self.nodes = {}
    self.parents = {}
    self.clip = None
    self.last_pose = {}
    self.original = {}
    names = Counter(n.name for n, _, _ in model.root.walk() if not n.is_mesh)
    for n, world, _ in model.root.walk():
      if n.is_mesh:
        self.original[id(n)] = world
      else:
        if n.name and names[n.name] == 1 and n is not model.root:
          self.nodes[n.name] = n
        for child in n.children:
          self.parents[id(child)] = n.name
    layout = W.QHBoxLayout(self)
    self.view = viewer.ModelView()
    self.handles = NodeOverlay(self.view)
    self.view.set_scene(viewer.build_from_model(model, skin_dir=skin, separate=True))
    self.mesh_ids = {id(n):i for i,n in enumerate(self.view.scene.mesh_nodes)}
    if parent is not None:
      self.view.yaw, self.view.pitch = parent.view.yaw, parent.view.pitch
    self.view.mesh_clicked.connect(self.pick)
    layout.addWidget(self.view, 1)
    right = W.QVBoxLayout()
    layout.addLayout(right)
    self.tabs = W.QTabWidget()
    self.tabs.setFixedWidth(390)
    right.addWidget(self.tabs)
    self.status = note('')
    self.status.setTextInteractionFlags(Qt.TextSelectableByMouse)
    right.addWidget(self.status)
    right.addWidget(button('Close', self.reject))
    self.timer = QtCore.QTimer(self, interval=33)
    self.timer.timeout.connect(self.tick)
    self.light_tab()
    self.config_tab()
    self.animation_tab()
    self.tabs.currentChanged.connect(self.refresh)
    self.select_beam()
    self.load_light()
    self.refresh()
    if not self.folder:
      self.status.setText('Preview only. Save the car folder first to write changes.')

  def page(self, title):
    tab = W.QWidget()
    self.tabs.addTab(tab, title)
    return W.QVBoxLayout(tab)

  def raw(self, rel):
    if not self.folder:
      return None
    if rel not in self.files:
      path = self.folder / rel
      if not path.resolve().is_relative_to(self.folder.resolve()):
        raise ValueError('File is outside the car folder')
      self.files[rel] = (self.data.read('lights.ini') if rel == 'data/lights.ini'
                         else effects.read(path))
    return self.files[rel]

  def text(self, rel):
    return effects.decode(self.raw(rel))[0]

  def write(self, rel, data, details=''):
    if not self.folder:
      raise ValueError('Save the car folder first')
    if rel.startswith('data/') and (self.data.packed or (self.folder / 'data.acd').exists()):
      raise ValueError('Packed data.acd is read-only')
    path = self.folder / rel
    if not path.resolve().is_relative_to(self.folder.resolve()):
      raise ValueError('Destination is outside the car folder')
    lights = rel in ('data/lights.ini', self.config_path)
    warnings = ''
    if lights:
      parent = self.parent()
      if parent and parent._wheel_conflict(['lights.ini']):
        raise ValueError('Save or discard the lights.ini edits in Car data first.')
      csp = rel == self.config_path
      native = self.text('data/lights.ini') if csp else data
      config = data if csp else self.text(self.config_path)
      warnings = Lamps(native, config, self.lamp_names).summary(selected=self.mesh.currentText())
      if warnings:
        details += '\n\nLight conflicts\n' + warnings + '\n\nSave anyway?'
    title = 'Light conflicts' if warnings else 'Save car file'
    if W.QMessageBox.question(self, title,
        f'Write {path}?\nExisting files get a backup. Ctrl+Z only affects the KN5.' + details,
        W.QMessageBox.Yes | W.QMessageBox.No, W.QMessageBox.No) != W.QMessageBox.Yes:
      return False
    if lights:
      # Recheck the OTHER file too. Its saved RGB values drove the proposal.
      other = 'data/lights.ini' if csp else self.config_path
      actual = CarData(self.folder).read('lights.ini') if csp else effects.read(self.folder / other)
      if actual != self.raw(other):
        raise ValueError('Light files changed outside this window. Reopen before saving.')
    old = self.raw(rel)
    if isinstance(data, str):
      data = data.encode(effects.decode(old)[1])
    effects.save(path, data, old)
    self.files[rel] = data
    self.status.setText('Saved ' + rel)
    return True

  def pick(self, mesh, toggle=False):
    if mesh is None:
      return
    if self.tabs.currentIndex() == 2:
      parent = self.parents.get(id(mesh)) if mesh.is_mesh else mesh.name
      self.timer.stop()
      self.play.setChecked(False)
      if parent!=self.node.currentText() or self.preview_only:
        self.time.setValue(0)
      if parent not in self.nodes:
        with QtCore.QSignalBlocker(self.node):
          self.node.setCurrentIndex(-1)
        self.generate()
        self.highlight([mesh])
        self.status.setText(f'{mesh.name} · Animation needs a uniquely named, non-root transform.')
        return
      if parent==self.node.currentText():
        self.generate()
      else:
        self.node.setCurrentText(parent)
      return
    elif self.tabs.currentIndex() == 1:
      self.csp.pick(mesh)
    else:
      self.mesh.setCurrentText(mesh.name)
    self.status.setText(mesh.name)

  def light_tab(self):
    page = self.page('Lights')
    page.addWidget(note('Click a mesh in the preview or choose its exact name. '
                        'All meshes with this name will glow.'))
    form = W.QFormLayout()
    page.addLayout(form)
    self.kind = combo(effects.LIGHTS)
    self.lamp_names = {n.name for n, _, _ in self.model.meshes()}
    self.mesh = combo(sorted(self.lamp_names))
    form.addRow('Function', self.kind)
    form.addRow('Mesh', self.mesh)
    self.rgb = [spin(0, 1000, 1, .1) for _ in range(3)]
    for label, field in zip(('Red', 'Green', 'Blue'), self.rgb):
      form.addRow(label, field)
      field.valueChanged.connect(self.show_light)
    row = W.QHBoxLayout()
    self.intensity_slider = W.QSlider(Qt.Horizontal)
    self.intensity_slider.setAccessibleName('Light intensity')
    self.intensity_slider.setRange(0, 190)
    self.intensity_slider.setValue(100)
    self.intensity_slider.setToolTip('Scale all three colour channels together. 1× keeps the base RGB.')
    self.intensity = spin(0, 10, 1, .05)
    self.intensity.setDecimals(3)
    self.intensity.setSuffix('×')
    self.intensity.setAccessibleName('Intensity multiplier')
    self.reset_intensity = button('Reset', lambda: self.intensity.setValue(1))
    self.reset_intensity.setToolTip('Reset intensity to 1×')
    row.addWidget(self.intensity_slider, 1)
    row.addWidget(self.intensity)
    row.addWidget(self.reset_intensity)
    form.addRow('Intensity', row)
    self.intensity_slider.valueChanged.connect(self.slide_intensity)
    self.intensity.valueChanged.connect(self.change_intensity)
    self.output_rgb = note('')
    self.output_rgb.setTextInteractionFlags(Qt.TextSelectableByMouse)
    form.addRow('Output', self.output_rgb)
    self.enabled = W.QCheckBox('Preview on')
    self.enabled.setChecked(True)
    self.enabled.toggled.connect(self.show_light)
    page.addWidget(self.enabled)
    self.dim_preview = W.QCheckBox('Inspect bright lights (−4 EV)')
    self.dim_preview.setToolTip('Lower exposure in this window only to see changes in bright lamps.')
    self.dim_preview.toggled.connect(self.preview_exposure)
    page.addWidget(self.dim_preview)
    self.target = note('')
    page.addWidget(self.target)
    self.warning = note('')
    self.warning.setStyleSheet('color: #f0ad67;')
    self.warning.setTextInteractionFlags(Qt.TextSelectableByMouse)
    self.warning.setMaximumHeight(96)
    page.addWidget(self.warning)
    self.review_csp = button('Review conflicting CSP rules…', self.jump_to_rule)
    page.addWidget(self.review_csp)
    self.combine = W.QCheckBox('Keep running / brake colours from lights.ini')
    self.combine.toggled.connect(self.update_fallbacks)
    page.addWidget(self.combine)
    self.fallback_info = note('')
    self.fallback_info.setTextInteractionFlags(Qt.TextSelectableByMouse)
    page.addWidget(self.fallback_info)
    self.light_state = combo(['Preview selected function', 'Preview running lights',
                              'Preview running lights + brake'])
    self.light_state.currentIndexChanged.connect(self.show_light)
    page.addWidget(self.light_state)
    self.sync_lights = button('Sync CSP from saved lights.ini…', self.sync_fallbacks)
    page.addWidget(self.sync_lights)
    page.addStretch()
    page.addWidget(note('AC Native previews projected beams on the showroom floor.'))
    self.save_light_button = button('Save light', self.save_light)
    page.addWidget(self.save_light_button)
    self.kind.currentIndexChanged.connect(self.change_function)
    self.mesh.currentIndexChanged.connect(self.load_light)

  def slide_intensity(self, position):
    # Give dimming half the slider travel, including fine control near zero.
    self.intensity.setValue(position / 100 if position <= 100 else 1 + (position - 100) / 10)

  def change_intensity(self, factor):
    position = factor * 100 if factor <= 1 else 100 + (factor - 1) * 10
    with QtCore.QSignalBlocker(self.intensity_slider):
      self.intensity_slider.setValue(round(position))
    self.show_light()

  def light_rgb(self):
    return tuple(s.value() * self.intensity.value() for s in self.rgb)

  def preview_exposure(self):
    dim = self.tabs.currentIndex() == 0 and self.dim_preview.isChecked()
    self.view.exposure = 1 / 16 if dim else 1.
    self.view.update()

  def light_path(self):
    if effects.LIGHTS[self.kind.currentText()].startswith('EMISSIVE'):
      return self.config_path
    return 'data/lights.ini'

  def select_beam(self):
    kind = self.kind.currentText()
    doc = IniDoc(self.text(self.light_path()))
    names = [doc.get(sec, 'NAME', '') for sec in doc.sections
             if sec.startswith(effects.LIGHTS[kind] + '_') and effects.light_active(doc, sec)]
    if kind == 'High beam (CSP)' and not names:
      low = IniDoc(self.text('data/lights.ini'))
      names = [low.get(sec, 'NAME', '') for sec in low.sections if sec.startswith('LIGHT_')]
    if self.mesh.currentText() not in names:
      for name in names:
        if self.mesh.findText(name) >= 0:
          with QtCore.QSignalBlocker(self.mesh):
            self.mesh.setCurrentText(name)
          break

  def change_function(self):
    kind = self.kind.currentText()
    if kind in ('Low beam', 'High beam (CSP)'):
      self.select_beam()
    if kind == 'Rear lights':
      doc = IniDoc(self.text(self.light_path()))
      # Prefer an already assigned stop lamp when switching from a headlight.
      current = self.mesh.currentText()
      if current in effects.running_lights(doc) or self.mesh.currentIndex() == 0:
        for sec in doc.sections:
          name = doc.get(sec, 'NAME', '')
          if sec.startswith('BRAKE_') and effects.light_active(doc, sec) and self.mesh.findText(name) >= 0:
            with QtCore.QSignalBlocker(self.mesh):
              self.mesh.setCurrentText(name)
            break
    self.load_light()

  def load_light(self):
    rel = self.light_path()
    kind, mesh = self.kind.currentText(), self.mesh.currentText()
    doc = IniDoc(self.text(rel))
    sec = effects.light_section(doc, kind, mesh)
    packed = (rel.startswith('data/') and self.folder and
              (self.data.packed or not (self.folder / 'data').is_dir()))
    self.target.setText(f'{rel}  [{sec}]' + ('\nRequires unpacked car data.' if packed else ''))
    if rel.startswith('data/') and self.folder and (self.folder / 'data.acd').is_file():
      self.target.setText(self.data.error or f'data.acd / lights.ini  [{sec}] - Read-only')
    key = self.output_key = effects.light_key(kind, sec)
    self.enabled.setText('Preview headlights and rear lights' if kind in ('Low beam', 'Rear lights')
                         else 'Preview on')
    default = {'Low beam': '20,18,16', 'High beam (CSP)': '100,85,70', 'Rear lights': '3,0,0',
               'Brake': '22,0,0', 'Reverse (CSP)': '16,16,16'}.get(kind, '25,8,0')
    if kind == 'Rear lights':
      hint = ('Shared brake mesh. Only OFF_COLOR changes. Brake brightness stays separate.'
              if key == 'OFF_COLOR' else 'Turns on with the headlights.')
      self.target.setText(self.target.text() + '\n' + hint)
    try:
      values = list(map(float, doc.get(sec, key, default).split(',')))
      if len(values) == 4:
        values = [v * values[3] for v in values[:3]]
      if len(values) != 3 or not all(math.isfinite(x) and x >= 0 for x in values):
        raise ValueError()
    except ValueError:
      values = None
    self.valid_light = bool(mesh and values)
    self.can_save_light = bool(self.folder and self.valid_light and not packed)
    for field in [*self.rgb, self.intensity_slider, self.intensity, self.reset_intensity, self.enabled]:
      field.setEnabled(self.valid_light)
    if not self.valid_light:
      self.output_rgb.setText('Unsupported colour expression' if mesh else 'No mesh selected')
      self.check_assignment()
      return
    # A saved zero has no hue. Keep it dark until the user raises intensity.
    factor = 1 if any(values) else 0
    if factor == 0:
      values = list(map(float, default.split(',')))
    for s, value in zip(self.rgb, values):
      with QtCore.QSignalBlocker(s):
        # A previous save can exceed the editable default range or precision.
        decimals = len(f'{value:.12f}'.rstrip('0').partition('.')[2])
        s.setDecimals(max(4, decimals))
        s.setMaximum(max(1000, value))
        s.setValue(value)
    with QtCore.QSignalBlocker(self.intensity):
      self.intensity.setValue(factor)
    with QtCore.QSignalBlocker(self.intensity_slider):
      self.intensity_slider.setValue(100 * factor)
    self.check_assignment()

  def check_assignment(self):
    """Check a proposed binding once per selection, never on every slider tick."""
    mesh, kind = self.mesh.currentText(), self.kind.currentText()
    native = self.text('data/lights.ini')
    dirty = self.config.document().isModified()
    config = self.config.toPlainText() if dirty else self.text(self.config_path)
    csp = self.light_path() == self.config_path
    current = Lamps(native, config, self.lamp_names)
    self.front, _ = showroom.lamp_positions(
        self.view.scene, self.original, current['head'].keys() | current['high'].keys() | {mesh})
    group = GROUPS[effects.LIGHTS[kind].removeprefix('EMISSIVE_')]
    matching = [r for r in (current.csp if csp else current.native).get(mesh, ())
                if r.group == group or (kind == 'Rear lights' and r.group == 'brake')]
    blocked = ''
    sec = effects.light_section(IniDoc(config if csp else native), kind, mesh)
    if dirty:
      blocked = 'Save your CSP edits first.'
    elif matching and (len(matching) > 1 or not matching[0].editable or matching[0].section != sec):
      where = 'CSP' if csp else 'Car data'
      blocked = f'[{matching[0].section}] already targets this mesh. Edit it in {where} to avoid a duplicate.'
    elif self.valid_light:
      try:
        if csp:
          config = effects.set_light(config, kind, mesh, self.light_rgb())
        else:
          native = effects.set_light(native, kind, mesh, self.light_rgb())
      except ValueError as exc:
        blocked = str(exc)
    self.save_light_button.setEnabled(self.can_save_light and not blocked)
    self.proposal = Lamps(native, config, self.lamp_names)
    self.proposed_files = native, config
    add = self.proposal.changes(mesh) if csp and not blocked and self.valid_light else {}
    with QtCore.QSignalBlocker(self.combine):
      self.combine.setChecked(bool(add))
      self.combine.setVisible(bool(add))
    with QtCore.QSignalBlocker(self.light_state):
      self.light_state.setCurrentIndex(0)
      self.light_state.setVisible(csp and not blocked and len(self.proposal.csp.get(mesh, ())) == 1
                                  and bool(current.native.get(mesh) or current.csp.get(mesh)))
    changes = current.changes(mesh, sync=True)
    self.sync_lights.setVisible(bool(changes and not blocked and self.folder and
                                     len(self.proposal.csp.get(mesh, ())) == 1 and
                                     (not add or changes != add)))
    self.sync_lights.setToolTip('\n'.join(f'{k}={v}' for k, v in changes.items()))
    self.blocked = blocked
    existing = current.csp.get(mesh, ())
    self.review_section = existing[0].section if existing else None
    self.update_fallbacks()

  def jump_to_rule(self):
    self.tabs.setCurrentIndex(1)
    self.csp.setCurrentIndex(1)
    name = QtCore.QRegularExpression.escape(self.review_section)
    cursor = self.config.document().find(QtCore.QRegularExpression(r'^\s*\[\s*' + name + r'\s*\]'))
    if not cursor.isNull():
      self.config.setTextCursor(cursor)
      self.config.centerCursor()
    self.config.setFocus()

  def update_fallbacks(self):
    mesh = self.mesh.currentText()
    self.light_preview_rules = self.proposal
    self.additions = ''
    if self.combine.isChecked():
      native, config = self.proposed_files
      self.light_preview_rules = Lamps(native, self.proposal.with_fallbacks(config, mesh), self.lamp_names)
      self.additions = '\n'.join(f'{k}={v}' for k, v in self.proposal.changes(mesh).items())
    message = self.blocked or self.light_preview_rules.issues.get(mesh, '')
    self.review_csp.setVisible(bool(message and self.review_section))
    if not message and self.light_preview_rules.issues:
      message = f'Other light conflicts ({len(self.light_preview_rules.issues)}). See Issues.'
    self.warning.setText(message)
    self.warning.setVisible(bool(message))
    self.warning.setToolTip(message + '\n' + self.light_preview_rules.summary(selected=mesh)
                            if self.blocked else self.light_preview_rules.summary(selected=mesh))
    self.fallback_info.setText(self.additions)
    self.fallback_info.setVisible(bool(self.additions))
    self.show_light()

  def sync_fallbacks(self):
    try:
      if self.config.document().isModified():
        raise ValueError('Save the CSP tab edits first')
      mesh = self.mesh.currentText()
      config = self.text(self.config_path)
      saved = Lamps(self.text('data/lights.ini'), config, self.lamp_names)
      edits = saved.changes(mesh, sync=True)
      if not edits:
        return
      section = saved.csp[mesh][0].section
      details = f'\n\nUpdate [{section}] for {mesh} from saved lights.ini?\n'
      details += '\n'.join(f'{k}={v}' for k, v in edits.items())
      text = saved.with_fallbacks(config, mesh, sync=True)
      if self.write(self.config_path, text, details):
        self.config.setPlainText(text)
        self.check_assignment()
    except (OSError, ValueError) as exc:
      self.status.setText(str(exc))

  def show_light(self):
    if self.valid_light:
      self.output_rgb.setText(self.output_key + '=' + effects.format_light_rgb(self.light_rgb()))
    if self.tabs.currentIndex() != 0:
      return
    preview = {}
    keys = set()
    if self.valid_light and self.enabled.isChecked():
      if self.light_state.currentIndex():
        keys = {'head'} if self.light_state.currentIndex() == 1 else {'head', 'brake'}
        preview = self.light_preview_rules.resolve(keys)
      else:
        kind = self.kind.currentText()
        group = GROUPS[effects.LIGHTS[kind].removeprefix('EMISSIVE_')]
        keys = {'head','high'} if group == 'high' else {group}
        preview = self.light_preview_rules.resolve(keys)
        preview[self.mesh.currentText()] = self.light_rgb()
    self.preview_lamps(preview, keys)

  def preview_lamps(self, lamps, keys=()):
    # Match the showroom's per-mesh override without touching the model or
    # invalidating the shadow map each time the slider moves.
    self.preview_controls = set(keys)
    beam = 2 if 'high' in keys else 1 if 'head' in keys else 0
    self.headlamps = set()
    if beam:
      rules = self.light_preview_rules
      self.headlamps.update(rules['head'])
      if beam == 2:
        self.headlamps.update(rules['high'])
      if not self.light_state.currentIndex() and self.kind.currentText() != 'Rear lights':
        self.headlamps.add(self.mesh.currentText())
      self.headlamps.intersection_update(lamps, self.front)
    self.view.set_lamps(lamps, beam if self.headlamps else 0)
    self.light_preview.emit(lamps)

  def save_light(self):
    if not self.save_light_button.isEnabled():
      return
    try:
      rel = self.light_path()
      if self.config.document().isModified():
        raise ValueError('Save the CSP tab edits first')
      text = effects.set_light(self.text(rel), self.kind.currentText(),
                               self.mesh.currentText(), self.light_rgb())
      details = ''
      if rel == self.config_path and self.combine.isChecked():
        text = self.proposal.with_fallbacks(text, self.mesh.currentText())
        details = '\n\nAlso add\n' + self.additions
      if self.write(rel, text, details):
        if rel == self.config_path:
          self.config.setPlainText(text)
        # Keep the base colour and multiplier stable across repeated saves.
        self.check_assignment()
    except (OSError, ValueError) as exc:
      self.status.setText(str(exc))

  config_path = extra_animation.CONFIG

  def config_tab(self):
    from .csp_panel import CspPanel
    page = self.page('CSP')
    self.config = W.QPlainTextEdit()
    self.config.setPlainText(self.text(self.config_path))
    self.csp = CspPanel(self)
    page.addWidget(self.csp,1)
    self.info = W.QPlainTextEdit()
    self.info.setReadOnly(True)
    self.info.setMaximumHeight(57)
    page.addWidget(self.info)
    save = button('Save ext_config.ini', self.save_config)
    save.setEnabled(bool(self.folder))
    self.config.document().modificationChanged.connect(
        lambda dirty:save.setText('Save ext_config.ini' + ('  *' if dirty else '')))
    page.addWidget(save)

  def save_config(self):
    from ..csp_edit import restore_endings
    try:
      text = restore_endings(self.csp.text(),self.text(self.config_path))
      if self.write(self.config_path, text):
        self.config.document().setModified(False)
        self.load_light()
        self.refresh()
    except (OSError, ValueError) as exc:
      self.status.setText(str(exc))

  def refresh(self):
    self.timer.stop()
    self.preview_exposure()
    self.play.setChecked(False)
    self.reset_pose()
    self.show_handles()
    self.view.set_selected([])
    editing = self.tabs.currentIndex()==1
    if editing and self.csp.doc is None and self.csp.currentIndex()==0:
      self.csp.reload()
    controls = self.csp.controls() if editing else set()
    source = self.config.toPlainText()
    preview = not editing or self.csp.preview.isChecked()
    textures = self.csp.textures
    overrides, notes = effects.overrides(self.model,source,controls,textures) if preview else ({},[])
    if textures and textures.decoded.keys()-self.view.scene.decoded.keys():
      self.view.scene.decoded = self.view.scene.decoded | textures.decoded
      self.view.set_textures(self.view.scene.decoded)
    report = Lamps(self.text('data/lights.ini'), source, self.lamp_names)
    if not preview:
      notes.append('Original model · local CSP preview off')
    self.info.setPlainText('\n'.join(filter(None, [report.summary(), *notes])) or
                           'Preview supports local numeric overrides and lamp colours.')
    for b in self.view.scene.batches:
      n = self.view.scene.mesh_nodes[b.ranges[0][0]]
      m = self.model.materials[n.material] if 0 <= n.material < len(self.model.materials) else None
      b.material = overrides.get(id(n), m)
    self.view.materials_changed()
    if self.tabs.currentIndex() == 0:
      self.check_assignment()
    elif editing and preview:
      lamps = report.resolve(controls)
      self.preview_controls = controls
      self.headlamps = set()
      self.view.set_lamps(lamps)
      self.light_preview.emit(lamps)
    else:
      self.preview_lamps({})
    if self.tabs.currentIndex() == 2:
      self.generate()
      self.door_state()

  def reject(self):
    if self.config.document().isModified() and W.QMessageBox.question(
        self, 'Close', 'Discard unsaved CSP text?') != W.QMessageBox.Yes:
      return
    self.timer.stop()
    super().reject()

  def animation_tab(self):
    page = self.page('Animation')
    self.timeline_button = button('Motion Studio   ·   Keyframes and presets…',self.open_timeline)
    page.addWidget(self.timeline_button)
    page.addWidget(note('Click a part or an axis. Click again to cycle overlapping nodes. '
                        'Alt + click picks the surface behind a handle.'))
    controls = W.QHBoxLayout()
    self.empties = W.QCheckBox('Empties')
    self.empties.setChecked(True)
    self.empties.setToolTip('Show and pick empty nodes and groups through the bodywork.')
    self.origins = W.QCheckBox('All origins')
    self.origins.setToolTip('Include the individual origins of mesh objects.')
    self.handle_size = W.QSpinBox()
    self.handle_size.setRange(12,48)
    self.handle_size.setValue(19)
    self.handle_size.setSuffix(' px')
    self.handle_size.setAccessibleName('Empty axis size in pixels')
    controls.addWidget(self.empties)
    controls.addWidget(self.origins)
    controls.addStretch()
    controls.addWidget(W.QLabel('Size'))
    controls.addWidget(self.handle_size)
    page.addLayout(controls)
    self.empties.toggled.connect(self.show_handles)
    self.origins.toggled.connect(self.show_handles)
    self.handle_size.valueChanged.connect(self.show_handles)
    form = W.QFormLayout()
    page.addLayout(form)
    self.file = combo(['car_door_L.ksanim', 'car_door_R.ksanim', 'wiper.ksanim', 'wipers.ksanim',
                       *extra_animation.SLOTS])
    self.node = combo(sorted(self.nodes))
    self.axis = combo('XYZ')
    self.axis.setCurrentText('Y')
    self.angle = spin(-180, 180, 65, 1)
    self.pivot = [spin(-100, 100, 0, .005) for _ in range(3)]
    form.addRow('animations/', self.file)
    self.extra_row = W.QWidget()
    row = W.QHBoxLayout(self.extra_row)
    row.setContentsMargins(0,0,0,0)
    self.bind_extra = W.QCheckBox()
    self.bind_extra.setToolTip('Save the switch in extension/ext_config.ini. Uncheck to leave CSP untouched.')
    self.duration = spin(.1,60,1,.1)
    self.duration.setDecimals(3)
    self.duration.setSuffix(' s')
    self.duration.setAccessibleName('CSP animation duration')
    self.duration.setToolTip('Time from closed to open, in seconds')
    self.duration.valueChanged.connect(self.update_extra)
    self.bind_extra.toggled.connect(self.update_extra)
    row.addWidget(self.bind_extra)
    row.addStretch()
    row.addWidget(W.QLabel('Duration'))
    row.addWidget(self.duration)
    form.addRow(self.extra_row)
    node_row = W.QHBoxLayout()
    node_row.addWidget(self.node,1)
    self.up_node = button('↑ Parent', self.choose_parent)
    self.up_node.setToolTip('Select the parent group to move all of its parts together.')
    node_row.addWidget(self.up_node)
    form.addRow('Node', node_row)
    form.addRow('Local axis', self.axis)
    form.addRow('Degrees', self.angle)
    for label, field in zip('XYZ', self.pivot):
      form.addRow('Pivot ' + label, field)
    self.time = W.QSlider(Qt.Horizontal)
    self.time.setToolTip('Pivot X, Y and Z are in local metres. Drag the slider to preview.')
    self.time.valueChanged.connect(self.scrub)
    page.addWidget(self.time)
    self.play = button('Play / pause', self.toggle)
    self.play.setCheckable(True)
    page.addWidget(self.play)
    page.addWidget(button('Preview existing file', self.load_clip))
    self.migrate = button('Apply saved door to Custom Showroom', self.apply_legacy)
    page.addWidget(self.migrate)
    self.save_motion = button('Save node track', self.save_clip)
    page.addWidget(self.save_motion)
    page.addStretch()
    self.hint = note('')
    page.addWidget(self.hint)
    self.file.currentIndexChanged.connect(self.choose_file)
    self.node.currentIndexChanged.connect(self.generate)
    self.axis.currentIndexChanged.connect(self.generate)
    for field in [self.angle, *self.pivot]:
      field.valueChanged.connect(self.generate)
    self.choose_file()

  def open_timeline(self):
    from .motion_studio import MotionStudio
    self.play.setChecked(False)
    self.timer.stop()
    name = self.file.currentText()
    studio = MotionStudio(self,self.model,self.folder,self.view.scene.skin_dir,name,self.node.currentText())
    try:
      if name in extra_animation.SLOTS and not self.bind_extra.isChecked():
        studio.trigger = None
        studio.refresh()
      if self.clip and not self.preview_only and studio.path==name:
        studio.adopt_quick_motion(self.node.currentText(),self.axis.currentText(),self.angle.value(),
                                  [b.value() for b in self.pivot],self.is_wiper(),
                                  self.duration.value() if name in extra_animation.SLOTS else 1.)
      studio.exec()
      for rel in studio.saved_files:
        self.files.pop(rel,None)
      if self.config_path in studio.saved_files:
        self.config.setPlainText(self.text(self.config_path))
      if studio.saved_files:
        if self.file.findText(studio.path)>=0:
          with QtCore.QSignalBlocker(self.file):
            self.file.setCurrentText(studio.path)
        self.choose_file()
        if self.is_wiper() and 'animations/'+self.file.currentText() in studio.saved_files:
          self.load_clip()
        self.status.setText('Saved timeline. Open Motion Studio to edit its keys.')
    except (ValueError,OSError) as exc:
      self.status.setText(str(exc))
    finally:
      studio.deleteLater()

  def show_handles(self):
    enabled = self.empties.isChecked()
    self.origins.setEnabled(enabled)
    self.handle_size.setEnabled(enabled)
    self.handles.configure(enabled and self.tabs.currentIndex()==2,
                           self.origins.isChecked(),self.handle_size.value())

  def choose_parent(self):
    node = self.nodes.get(self.node.currentText())
    parent = self.parents.get(id(node))
    if parent in self.nodes:
      self.node.setCurrentText(parent)

  def highlight(self,nodes):
    self.handles.select(nodes)
    self.view.set_selected({self.mesh_ids[id(child)] for n in nodes
                            for child,_,_ in n.walk() if id(child) in self.mesh_ids})
    current = self.nodes.get(self.node.currentText())
    self.up_node.setEnabled(self.parents.get(id(current)) in self.nodes)

  def has_target(self):
    return bool(self.clip and any(t.name in self.nodes and len(t.frames) for t in self.clip.tracks))

  def choose_file(self):
    self.play.setChecked(False)
    self.timer.stop()
    self.reset_pose()
    self.clip = None
    self.preview_only = False
    self.bound_seconds = None
    self.time.setRange(0,0)
    self.timer.setInterval(33)
    wiper = self.is_wiper()
    filename = self.file.currentText()
    if filename in extra_animation.SLOTS:
      name = next((n for n in self.nodes if n.lower()==filename.split('.')[0]),'')
    else:
      hint = 'wiper' if wiper else ('door_l','door_r')[self.file.currentIndex()]
      name = next((n for n in self.nodes if hint in n.lower()), '')
    if name:
      self.node.setCurrentText(name)
    else:
      self.node.setCurrentIndex(-1)
    self.axis.setCurrentText('Z' if wiper else 'Y')
    self.generate()
    self.door_state()

  def is_wiper(self):
    return self.file.currentText() in ('wiper.ksanim','wipers.ksanim')

  def preview_speed(self):
    ms = 33
    if self.file.currentText() in extra_animation.SLOTS and self.bind_extra.isChecked():
      ms = max(1,round(1000*self.duration.value()/max(1,self.time.maximum())))
    self.timer.setInterval(ms)

  def update_extra(self):
    if self.file.currentText() not in extra_animation.SLOTS:
      return
    bound = self.bind_extra.isChecked()
    self.duration.setEnabled(bound)
    self.preview_speed()
    if self.preview_only:
      self.save_motion.setText('Save CSP binding')
      self.save_motion.setEnabled(bool(bound and self.folder and self.has_target() and
                                      self.duration.value()!=self.bound_seconds))
    else:
      self.save_motion.setText('Save animation + CSP' if bound else 'Save node track')

  def extra_state(self,name):
    self.preview_only = False
    self.bound_seconds = None
    self.bind_extra.setText('Bind to CSP Extra '+extra_animation.SLOTS[name][-1])
    try:
      binding = extra_animation.Binding(self.text(self.config_path),name)
      self.duration.setValue(binding.seconds)
      if binding.block:
        self.bound_seconds = self.duration.value()
      self.bind_extra.setEnabled(True)
      self.bind_extra.setChecked(True)
      self.hint.setText(binding.warning or 'Select a part to rotate. Switch on to open, off to close. '
                        'Uncheck the binding to keep the current CSP config.')
    except (ValueError,OSError) as exc:
      self.bind_extra.setChecked(False)
      self.bind_extra.setEnabled(False)
      self.hint.setText(str(exc))
    self.update_extra()
    if self.folder and self.tabs.currentIndex()==2:
      try:
        if self.raw('animations/'+name) is not None:
          self.load_clip()
      except (ValueError,OSError) as exc:
        self.status.setText(str(exc))

  def door_state(self):
    self.migrate.hide()
    self.legacy = None
    self.save_motion.setText('Save node track')
    extra = self.file.currentText() in extra_animation.SLOTS
    self.extra_row.setVisible(extra)
    if extra:
      self.extra_state(self.file.currentText())
      return
    if self.is_wiper():
      self.hint.setText('The car or CSP must be configured to play this wiper file.')
      return
    self.save_motion.setText('Save door for Custom Showroom')
    self.hint.setText('Save the door, reopen the car in Custom Showroom and use '
                      'the door control. Ctrl+S saves the model separately.')
    if not self.folder:
      return
    try:
      target = 'animations/' + self.file.currentText()
      old = ('animations/door_l.ksanim', 'animations/door_r.ksanim')[self.file.currentIndex()]
      if self.raw(target) is not None:
        if self.tabs.currentIndex() == 2:
          self.load_clip()
        return
      if not self.raw(old):
        return
      clip = driver.read_ksanim(self.raw(old))
      if not clip.frame_count or not any(t.name in self.nodes for t in clip.tracks):
        raise ValueError('Saved door does not match the current model')
      self.legacy = old
      self.migrate.show()
      self.hint.setText('Found ' + old + '. Apply it to keep your saved motion. '
                        'The original file will be kept.')
      if self.tabs.currentIndex() == 2:
        self.set_clip(clip, False)
    except Exception as exc:
      self.status.setText(str(exc))

  def apply_legacy(self):
    if not self.legacy:
      return
    try:
      rel = 'animations/' + self.file.currentText()
      data = self.raw(self.legacy)
      if effects.read(self.folder / self.legacy) != data:
        raise ValueError('Door file changed. Reopen this window.')
      if self.write(rel, data):
        self.door_state()
        self.status.setText('Applied ' + rel + '. Reopen Custom Showroom.')
    except (ValueError, OSError) as exc:
      self.status.setText(str(exc))

  def reset_pose(self):
    self.handles.pose(())
    if self.last_pose:
      self.view.pose_meshes({key: self.original[key] for key in self.last_pose})
      self.last_pose = {}

  def set_clip(self, anim, editable):
    self.reset_pose()
    self.clip = anim
    self.highlight([self.nodes[t.name] for t in anim.tracks if t.name in self.nodes])
    self.time.setRange(0, anim.frame_count - 1)
    self.scrub()
    self.save_motion.setEnabled(bool(editable and self.folder and self.has_target()))
    self.preview_only = not editable
    self.update_extra()
    self.status.setText(f'{len(anim.tracks)} track(s) • {anim.frame_count} frames • '
                        f'{len(self.last_pose)} moving meshes')
    if self.has_target() and not self.last_pose:
      self.status.setText('Empty node · no child meshes. Preview its axes or choose ↑ Parent.')

  def generate(self):
    if self.tabs.currentIndex() != 2:
      return
    self.save_motion.setEnabled(False)
    self.preview_only = False
    self.update_extra()
    try:
      node = self.nodes.get(self.node.currentText())
      if not node:
        raise ValueError('Pick a part or choose its unique parent node.')
      anim = motion.create(node, self.axis.currentText(), self.angle.value(),
                           [s.value() for s in self.pivot], self.is_wiper())
      self.set_clip(anim, True)
    except ValueError as exc:
      self.clip = None
      self.reset_pose()
      self.highlight([])
      self.status.setText(str(exc))

  def toggle(self, active):
    if active:
      if self.file.currentText() in extra_animation.SLOTS and self.time.value()==self.time.maximum():
        self.time.setValue(0)
      self.timer.start()
    else:
      self.timer.stop()

  def tick(self):
    if self.time.value() == self.time.maximum():
      if self.file.currentText() in extra_animation.SLOTS:
        self.timer.stop()
        self.play.setChecked(False)
        return
      self.time.setValue(0)
    else:
      self.time.setValue(self.time.value() + 1)

  def scrub(self):
    if self.clip is not None:
      self.handles.pose([(self.clip,self.time.value())])
      self.last_pose = motion.pose(self.model, self.clip, self.time.value())
      self.view.pose_meshes(self.last_pose)

  def load_clip(self):
    try:
      raw = self.raw('animations/' + self.file.currentText())
      if not raw:
        raise ValueError('File not found')
      clip = driver.read_ksanim(raw)
      if not clip.frame_count:
        raise ValueError('Empty animation')
      self.set_clip(clip, False)
    except Exception as exc:
      self.status.setText(str(exc))

  def save_clip(self):
    try:
      rel = 'animations/' + self.file.currentText()
      raw = self.raw(rel)
      if self.file.currentText() in extra_animation.SLOTS:
        self.save_extra(rel,raw)
        return
      anim = motion.merge(driver.read_ksanim(raw) if raw else None, self.clip)
      if self.write(rel, driver.write_ksanim(anim)):
        self.set_clip(anim, False)
        self.door_state()
        self.status.setText('Saved ' + rel)
    except Exception as exc:
      self.status.setText(str(exc))

  def save_extra(self,rel,raw):
    name = self.file.currentText()
    if not self.folder or not self.has_target():
      raise ValueError('Save the car folder and select a moving node first.')
    anim = self.clip
    data = raw
    if not self.preview_only:
      anim = motion.merge(driver.read_ksanim(raw) if raw is not None else None,self.clip)
      data = driver.write_ksanim(anim)
    config = old = None
    edits = []
    if data!=raw:
      edits.append(f'{rel}  ·  {self.node.currentText()}')
    if self.bind_extra.isChecked():
      if self.config.document().isModified():
        raise ValueError('Save the CSP tab edits first.')
      old = self.raw(self.config_path)
      text,encoding = effects.decode(old)
      binding = extra_animation.Binding(text,name)
      config = binding.render(self.duration.value()).encode(encoding)
      if config!=old:
        edits.append(f'{self.config_path}  ·  {binding.key}  ·  {self.duration.value():g} s')
        if binding.warning:
          edits.append(binding.warning)
    if not edits:
      self.status.setText('Already saved. Choose a node or change a value to edit the motion.')
      return
    question = '\n'.join(edits)+'\n\nWrite these changes? Existing files get a backup.'
    if W.QMessageBox.question(self,'Save extra animation',question,
         W.QMessageBox.Yes | W.QMessageBox.No,W.QMessageBox.No)!=W.QMessageBox.Yes:
      return
    extra_animation.save(self.folder,name,data,raw,config,old)
    self.files[rel] = data
    if config is not None and config!=old:
      self.files[self.config_path] = config
      self.config.setPlainText(effects.decode(config)[0])
    if config is not None:
      self.bound_seconds = self.duration.value()
    self.set_clip(anim,False)
    self.status.setText(f'Saved {name}  ·  {len(anim.tracks)} track(s)  ·  Preview in F6 → Motion')
