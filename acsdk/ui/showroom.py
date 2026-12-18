"""Non-destructive car controls over the main OpenGL view."""
import math
from pathlib import Path
import numpy as np
from PySide6 import QtCore as C, QtWidgets as W
from PySide6.QtCore import Qt

from .. import driver, effects, extra_animation, showroom, viewer
from .effects_window import button, combo, note
from .hdri_panel import HdriPanel


class Showroom(W.QFrame):
  def __init__(self, editor):
    super().__init__(editor.view)
    self.editor, self.view = editor, editor.view
    self.model = None
    self.config_keys = set()
    self.preview_controls = None
    self.paint_preview = None
    self.studio_lights = []
    self.studio_enabled = True
    self.headlamps = set()
    self.setAttribute(Qt.WA_NoMousePropagation)
    self.setObjectName('room')
    self.setStyleSheet("""
      #room { background: #26292e; border: 1px solid #52565b; border-radius: 5px; }
      #room QPushButton { padding: 4px; }
      #room QPushButton:checked { background: #dc7747; color: #141414; }
    """)
    layout = W.QVBoxLayout(self)
    layout.setContentsMargins(5, 5, 5, 5)
    self.header = button('Showroom   F6', self.toggle)
    layout.addWidget(self.header)
    self.body = W.QScrollArea()
    self.body.setWidgetResizable(True)
    self.body.setFrameShape(W.QFrame.NoFrame)
    self.body.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
    layout.addWidget(self.body)
    content = W.QWidget()
    self.body.setWidget(content)
    stack = W.QVBoxLayout(content)
    stack.setContentsMargins(0, 0, 0, 0)
    self.tabs = W.QTabWidget()
    stack.addWidget(self.tabs)
    lights = self.page('Lights')
    self.buttons = {}
    for i, (key, label) in enumerate([
        ('head', 'Low beam'), ('high', 'High beam'), ('brake', 'Brake'),
        ('reverse', 'Reverse'), ('left', '◀  Left'), ('right', 'Right  ▶'),
        ('hazard', 'Hazards'), ('extra', 'Extra A')]):
      b = button(label, lambda on, k=key: self.switch(k, on))
      b.setCheckable(True)
      self.buttons[key] = b
      lights.addWidget(b, i // 2, i % 2)
    rear = button('Rear lights only', lambda on: self.switch('rear', on))
    rear.setCheckable(True)
    self.buttons['rear'] = rear
    lights.addWidget(rear, 4, 0)
    lights.addWidget(button('Beam view', self.beam_view), 4, 1)
    self.info = note('')
    lights.addWidget(self.info, 5, 0, 1, 2)
    lights.addWidget(button('Configure lights and clips…', editor.open_effects), 6, 0, 1, 2)
    motion = self.page('Motion')
    self.files = combo([])
    self.files.currentIndexChanged.connect(self.choose)
    motion.addWidget(self.files, 0, 0, 1, 2)
    self.seek = W.QSlider(Qt.Horizontal)
    self.seek.valueChanged.connect(self.scrub)
    motion.addWidget(self.seek, 1, 0, 1, 2)
    self.play = button('Play', self.start)
    self.back = button('Reverse', lambda: self.start(True))
    motion.addWidget(self.play, 2, 0)
    motion.addWidget(self.back, 2, 1)
    self.loop = W.QCheckBox('Loop')
    self.speed = combo(['0.25×', '0.5×', '1×', '2×'])
    self.speed.setMinimumContentsLength(4)
    self.speed.setCurrentIndex(2)
    motion.addWidget(self.loop, 3, 0)
    motion.addWidget(self.speed, 3, 1)
    self.position = note('')
    motion.addWidget(self.position, 4, 0, 1, 2)
    self.steer = W.QSlider(Qt.Horizontal)
    self.steer.setRange(-100, 100)
    self.steer.valueChanged.connect(self.turn)
    motion.addWidget(button('Center wheel', lambda: self.steer.setValue(0)), 5, 0)
    motion.addWidget(self.steer, 5, 1)
    camera = self.page('View')
    for i, (label, yaw, pitch) in enumerate([
        ('Front', 0, .1), ('Rear', math.pi, .1), ('Side', math.pi/2, .08),
        ('Top', 0, 1.55), ('Front ¾', .65, .25)]):
      camera.addWidget(button(label, lambda _=False, y=yaw, p=pitch: self.angle(y, p)), i//2, i%2)
    self.orbit = button('Orbit', self.animate)
    self.orbit.setCheckable(True)
    camera.addWidget(self.orbit, 2, 1)
    self.fov = self.slider(camera, 3, 'FOV', 15, 90, 45)
    self.exposure = self.slider(camera, 4, 'Car exposure', -20, 20, 0)
    for i, (action, label) in enumerate([(editor.a_show_driver, 'Driver'),
                                         (editor.a_circuit, 'Drift'), (editor.a_game_light, 'Game'),
                                         (editor.a_shot, 'Screenshot')]):
      b = W.QToolButton()
      b.setDefaultAction(action)
      b.setText(label)
      # QAction changes restore the full menu text and can clip the sliders.
      action.changed.connect(lambda btn=b, text=label: btn.setText(text))
      b.setSizePolicy(W.QSizePolicy.Expanding, W.QSizePolicy.Fixed)
      camera.addWidget(b, 5+i//2, i%2)
    self.native_panel = W.QWidget()
    native = W.QGridLayout(self.native_panel)
    native.setContentsMargins(0,0,0,0)
    self.reflections = self.slider(native,0,'Reflections',0,200,100)
    # Rebuild convolution levels only once at the end of a drag.
    self.reflections.setTracking(False)
    self.fill = self.slider(native,1,'Fill light',0,200,100)
    self.softness = self.slider(native,2,'Ground softness',0,200,100)
    self.bloom = self.slider(native,3,'Bloom',0,200,100)
    self.bloom.setToolTip('Halo intensity around HDR highlights. Set to 0% to disable.')
    for row_index, slider in enumerate((self.reflections,self.fill,self.softness,self.bloom)):
      value = W.QLabel('100%')
      value.setMinimumWidth(value.fontMetrics().horizontalAdvance('200%')+2)
      value.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
      native.addWidget(value,row_index,2)
      slider.valueChanged.connect(lambda n, label=value: label.setText(f'{n}%'))
      slider.sliderMoved.connect(lambda n, label=value: label.setText(f'{n}%'))
    self.filmic = W.QCheckBox('HDR highlight roll-off')
    self.filmic.setChecked(True)
    self.filmic.toggled.connect(self.camera)
    native.addWidget(self.filmic,4,0,1,3)
    self.project = W.QCheckBox('Project beams on ground')
    self.project.setChecked(True)
    self.project.toggled.connect(self.camera)
    native.addWidget(self.project,5,0,1,3)
    camera.addWidget(self.native_panel,7,0,1,2)
    from .studio_tools import open_paint, open_lighting
    tools = W.QHBoxLayout()
    tools.addWidget(button('Car Paint…',lambda:open_paint(editor)))
    tools.addWidget(button('Studio lights…',lambda:open_lighting(editor)))
    native.addLayout(tools,6,0,1,3)
    self.hdri = HdriPanel(self)
    self.tabs.addTab(self.hdri,'HDRI')
    self.shadow_panel = W.QWidget()
    self.tabs.addTab(self.shadow_panel,'Shadows')
    shadows = W.QVBoxLayout(self.shadow_panel)
    master = W.QCheckBox('Enable shadows')
    master.setChecked(editor.a_shadows.isChecked())
    master.clicked.connect(editor.a_shadows.trigger)
    editor.a_shadows.toggled.connect(master.setChecked)
    shadows.addWidget(master)
    self.shadow_defaults = []
    def section(title, strength, distance, initial):
      group = W.QGroupBox(title)
      shadows.addWidget(group)
      grid = W.QGridLayout(group)
      grid.setColumnStretch(0,1)
      group.setEnabled(master.isChecked())
      master.toggled.connect(group.setEnabled)
      def row(index,label,lo,hi,value,unit):
        slider = W.QSlider(Qt.Horizontal)
        slider.setAccessibleName(title+' '+label)
        slider.setRange(lo,hi)
        slider.setValue(value)
        spin = W.QSpinBox()
        spin.setRange(lo,hi)
        spin.setSuffix(unit)
        spin.setValue(value)
        spin.setKeyboardTracking(False)
        name = W.QLabel(label)
        name.setBuddy(spin)
        grid.addWidget(name,index,0)
        grid.addWidget(spin,index,1)
        grid.addWidget(slider,index+1,0,1,2)
        slider.valueChanged.connect(spin.setValue)
        spin.valueChanged.connect(slider.setValue)
        slider.valueChanged.connect(self.camera)
        self.shadow_defaults.append((slider,value))
        return slider
      return row(0,strength,0,200,100,'%'),row(2,distance,2,50,initial,' cm')
    self.ssao,self.ao_radius = section('Ambient occlusion (SSAO)','Strength','Radius',16)
    self.contact,self.contact_length = section('Contact shadows','Strength','Ray length',18)
    self.ssao.setToolTip('Darken nearby creases and recesses. Zero disables SSAO.')
    self.contact.setToolTip('Trace short shadows toward the main light. Zero disables contact shadows.')
    shadows.addWidget(button('Reset shadow settings',self.reset_shadows))
    shadows.addWidget(note('Uses visible surfaces. Switch off Wireframe to preview.'))
    shadows.addStretch()
    self.quality_panel = W.QWidget()
    self.tabs.addTab(self.quality_panel,'Quality')
    quality = W.QVBoxLayout(self.quality_panel)
    quality.addWidget(W.QLabel('Multisampling (MSAA)'))
    self.msaa_mode = W.QComboBox()
    for label,value in [('Auto · 4× up to 5 MP',0),('Off · 1×',1),('4× if supported',4)]:
      self.msaa_mode.addItem(label,value)
    self.msaa_mode.setCurrentIndex(max(0,self.msaa_mode.findData(
        editor.settings.value('native_msaa',0,type=int))))
    self.msaa_mode.currentIndexChanged.connect(self._quality_changed)
    self.msaa_actual = note('Waiting for renderer')
    quality.addWidget(self.msaa_mode)
    quality.addWidget(self.msaa_actual)
    self.quality_flags = {}
    def flag(key,title,default,tip):
      check = W.QCheckBox(title)
      check.setToolTip(tip)
      check.setChecked(editor.settings.value('native_'+key,default,type=bool))
      check.toggled.connect(self._quality_changed)
      self.quality_flags[key] = check,default
      quality.addWidget(check)
      return check
    self.half_ao = flag('half_ao','Half-resolution SSAO',False,
        'Reconstruct shadows from fewer samples. Useful at high resolutions.')
    self.temporal_ao = flag('temporal_ao','Temporal SSAO',False,
        'Reuse matching samples from the previous view to reduce noise.')
    quality.addWidget(note('Enable shadows in the Shadows tab to see SSAO.'))
    self.frustum = flag('frustum','Skip off-camera meshes',True,
        'Keep off-camera shadow casters in the shadow pass.')
    self.occlusion_cull = flag('occlusion_cull','Skip occluded meshes',False,
        'Reuse visibility at the same camera angle. Moving the camera or a part triggers a fresh check.')
    self.instancing = flag('instancing','Instance duplicate shadow casters',True,
        'Draw identical geometry with separate transforms in the shadow pass.')
    self.quality_stats = note('')
    quality.addWidget(self.quality_stats)
    quality.addWidget(button('Reset quality',self.reset_quality))
    quality.addStretch()
    self.show_native(editor.env_box.currentText()=='AC Native')
    row = W.QHBoxLayout()
    stack.addLayout(row)
    row.addWidget(button('Reset', self.reset))
    row.addWidget(button('Reload', self.reload_preview))
    self.timer = C.QTimer(self)
    self.timer.timeout.connect(self.tick)
    self.clock = C.QElapsedTimer()
    self.blink = C.QTimer(self)
    self.blink.timeout.connect(self.flash)
    self.body.hide()
    self.view.installEventFilter(self)
    self.hide()

  def page(self, name):
    page = W.QWidget()
    self.tabs.addTab(page, name)
    grid = W.QGridLayout(page)
    for i in range(2):
      grid.setColumnStretch(i, 1)
    return grid

  def show_native(self, enabled):
    self.native_panel.setVisible(enabled)
    if not enabled:
      self.close_tools()
    self.tabs.setTabVisible(self.tabs.indexOf(self.hdri),enabled)
    self.tabs.setTabVisible(self.tabs.indexOf(self.shadow_panel),enabled)
    self.tabs.setTabVisible(self.tabs.indexOf(self.quality_panel),enabled)

  def close_tools(self):
    for name in ('paint_window','lighting_window'):
      tool = getattr(self,name,None)
      if tool is not None:
        tool.close()

  def _quality_changed(self):
    prefs = self.editor.settings
    prefs.setValue('native_msaa',self.msaa_mode.currentData())
    for name,(check,_) in self.quality_flags.items():
      prefs.setValue('native_'+name,check.isChecked())
    self.view.update()

  def reset_quality(self):
    self.msaa_mode.setCurrentIndex(0)
    for check,default in self.quality_flags.values():
      check.setChecked(default)

  def reset_shadows(self):
    for slider,value in self.shadow_defaults:
      slider.setValue(value)

  def slider(self, grid, row, label, lo, hi, initial):
    s = W.QSlider(Qt.Horizontal)
    s.setRange(lo, hi)
    s.setValue(initial)
    s.valueChanged.connect(self.camera)
    grid.addWidget(W.QLabel(label), row, 0)
    grid.addWidget(s, row, 1)
    return s

  def camera(self):
    self.view.fov = self.fov.value()
    self.view.exposure = 2 ** (self.exposure.value() / 10)
    self.view.update()

  def angle(self, yaw, pitch):
    self.orbit.setChecked(False)
    self.view.yaw, self.view.pitch = yaw, pitch
    self.view.frame()

  def beam_view(self):
    """Keep the nose and the illuminated ground in the same frame."""
    self.orbit.setChecked(False)
    v = self.view
    lo, hi = v.scene.bounds
    length = max(hi[2]-lo[2], 2.)
    v.yaw, v.pitch = -.64, .62
    v.target = (lo+hi)*.5
    v.target[1] = lo[1]+.04*length
    v.target[2] = hi[2]+.32*length
    aspect = max(v.width(),1)/max(v.height(),1)
    v.distance = length*(.6 + .68*max(1.,1./aspect)/math.tan(math.radians(v.fov/2)))
    v.update()

  def eventFilter(self, obj, event):
    if event.type() == C.QEvent.Resize:
      self.place()
    return False

  def toggle(self):
    if self.model:
      self.close_tools()
      self.body.setVisible(self.body.isHidden())
      self.place()

  def place(self):
    small = self.body.isHidden()
    panel_width = max(284, self.body.widget().minimumSizeHint().width()+30,
                      self.tabs.tabBar().sizeHint().width()+36)
    w = min(126 if small else panel_width, max(1, self.view.width()-16))
    expanded = 540 if not self.native_panel.isHidden() else 390
    self.setGeometry(self.view.width()-w-8, 8, w,
                     min(42 if small else expanded, max(1, self.view.height()-16)))
    self.raise_()

  def sync(self):
    changed = self.model is not self.editor.model
    if changed:
      self.close_tools()
      self.studio_lights = []
      self.studio_enabled = True
    self.model = self.editor.model
    self.setVisible(bool(self.model))
    if not self.model:
      return
    self.original = {id(n): w for n, w, _ in self.model.meshes()}
    self.last = set()
    self.active = {}
    self.wheel = None
    self.folder = (Path(self.editor.car.work_dir) if self.editor.car else
                   Path(self.editor.source).parent if self.editor.source else None)
    if changed:
      with C.QSignalBlocker(self.files):
        self.files.clear()
      self.reset(switching=True)
    self.reload()
    self.place()

  def reload(self):
    previous = getattr(self, 'lamps', None)
    self.stop()
    self.active.clear()
    self.pose()
    self.steer.setValue(0)
    self.steer.setEnabled(bool(self.editor._driver_model and self.editor.car_driver
                               and self.editor.car_driver.ok and self.editor.car_driver.steer_anim()))
    def read(rel):
      if not self.folder:
        return ''
      if rel == 'data/lights.ini':
        from .inspector import lamp_bytes
        return effects.decode(lamp_bytes(self.editor, self.folder))[0]
      return effects.decode(effects.read(self.folder / rel))[0]
    try:
      self.animation_config = read(extra_animation.CONFIG)
      self.lamps = showroom.read_lamps(read('data/lights.ini'), self.animation_config,
                                       {n.name for n in self.view.scene.mesh_nodes})
      files = sorted((self.folder / 'animations').glob('*.ksanim')) if self.folder else []
    except OSError as exc:
      self.editor.statusBar().showMessage(str(exc), 6000)
      self.lamps = showroom.read_lamps('', '', [])
      files = []
    if previous is not None and previous.issues != self.lamps.issues:
      self.editor._issues_timer.start()
    self.front, rear = showroom.lamp_positions(
        self.view.scene, self.original,
        (self.lamps['head'].keys() | self.lamps['high'].keys()) - self.lamps.cabin)
    self.rear = rear.intersection(self.lamps['head'])
    self._enable_buttons()
    self.info.setText((f'{len(self.lamps.issues)} light conflict(s). See Issues. '
                       if self.lamps.issues else 'Beams include assigned rear lights. ') +
                      ('High beam adds CSP lamps.' if self.lamps['high'] else
                       'High beam simulated until assigned in CSP.' if self.front else 'Assign High beam (CSP) to enable it.'))
    self.info.setToolTip(self.lamps.summary())
    self.switch('', False)
    previous = self.files.currentText()
    with C.QSignalBlocker(self.files):
      self.files.clear()
      names = {p.name.lower() for p in files}
      for path in files:
        name = path.name.lower()
        if name == 'steer.ksanim' or (name in ('door_l.ksanim', 'door_r.ksanim')
                                       and 'car_'+name in names):
          continue
        self.files.addItem(path.name, path)
      self.files.setCurrentText(previous)
    self.choose()

  def reload_preview(self):
    self.reload()
    bridge = self.view.custom_showroom
    if hasattr(bridge,'reload_config'):
      bridge.reload_config()

  def config_controls(self, controls):
    keys = set(controls)
    if keys.intersection({'left','right'}):
      keys.add('hazard')
    if keys == self.config_keys:
      return
    self.config_keys = keys
    if self.model and hasattr(self,'lamps') and self.preview_controls is None:
      self._enable_buttons()
      self.switch('',False)

  def _enable_buttons(self):
    for key,b in self.buttons.items():
      names = (self.lamps['left'] | self.lamps['right'] if key=='hazard' else
               self.rear if key=='rear' else self.lamps[key])
      if key=='high' and not names:
        names = self.front
      enabled = bool(names) or key in self.config_keys
      b.setEnabled(enabled)
      b.setToolTip(', '.join(sorted(names)) or ('CSP condition' if enabled else 'No matching mesh assigned'))
      if not enabled:
        b.setChecked(False)

  def switch(self, key, on):
    if on:
      for group in [('head', 'high', 'rear'), ('hazard', 'left', 'right')]:
        if key in group:
          for k in group:
            if k != key:
              self.buttons[k].setChecked(False)
    if any(self.buttons[k].isChecked() for k in ('left', 'right', 'hazard')):
      if not self.blink.isActive() or key in ('left', 'right', 'hazard'):
        self.phase = True
        self.blink.start(360)
    else:
      self.blink.stop()
      self.phase = False
    self.light()

  def flash(self):
    self.phase = not self.phase
    self.light()

  def light(self):
    keys = {k for k, b in self.buttons.items() if b.isChecked()}
    if 'high' in keys:
      keys.add('head')
    rgb = self.lamps.resolve(keys, self.phase)
    if 'rear' in keys:
      running = self.lamps.resolve(keys | {'head'}, self.phase)
      rgb.update({name: running[name] for name in self.rear if name in running})
    if 'high' in keys and not self.lamps['high']:
      for name in self.front - self.lamps.csp.keys():
        rgb[name] = tuple(2.5 * c for c in self.lamps['head'][name])
    beam = 2 if 'high' in keys else 1 if 'head' in keys and self.front else 0
    sources = self.front if beam == 2 else self.front.intersection(self.lamps['head'])
    self.headlamps = sources.intersection(rgb) if beam else set()
    self.view.set_lamps(rgb, beam)

  def choose(self):
    self.stop()
    path = self.files.currentData()
    self.clip = None
    self.clip_rate = 30.
    self.position.setText('No car clips in animations/')
    if path:
      try:
        from ..timeline_io import saved_fps
        raw = path.read_bytes()
        clip = driver.read_ksanim(raw)
        if not clip.frame_count or not showroom.poses(self.model, [(clip, 0)]):
          raise ValueError('No matching animated car parts')
        self.clip = clip
        timing = extra_animation.timing(self.animation_config,path.name)
        if timing and clip.frame_count>1:
          self.clip_rate = (clip.frame_count-1)/timing[0]
        else:
          self.clip_rate = saved_fps(path,raw)
        with C.QSignalBlocker(self.seek):
          self.seek.setRange(0, clip.frame_count-1)
          self.seek.setValue(self.active.get(path, (None, 0))[1])
        self.loop.setChecked(timing[1] if timing else 'wiper' in path.name.lower())
        self.caption()
      except Exception as exc:
        self.position.setText(str(exc)[:85])
    for control in (self.play, self.back, self.seek, self.speed, self.loop):
      control.setEnabled(bool(self.clip))

  def caption(self):
    self.position.setText(f'Frame {self.seek.value()+1} / {self.clip.frame_count}')

  def scrub(self, frame):
    self.stop()
    self.apply_frame(frame)

  def apply_frame(self, frame):
    self.active[self.files.currentData()] = self.clip, frame
    with C.QSignalBlocker(self.seek):
      self.seek.setValue(frame)
    self.caption()
    self.pose()

  def pose(self):
    result = showroom.poses(self.model, self.active.values())
    if self.view.node_overlay is not None:
      self.view.node_overlay.pose(self.active.values())
    restore = {k: self.original[k] for k in self.last-result.keys() if k in self.original}
    self.last = set(result)
    if restore or result:
      self.view.pose_meshes(restore | result)

  def turn(self, value):
    e = self.editor
    if not e.car_driver or not e._driver_model or not e.car_driver.ok:
      return
    anim = e.car_driver.steer_anim()
    if not anim:
      return
    frame = round((value+100) * (anim.frame_count-1) / 200)
    if self.wheel is None:
      self.wheel = driver.wheel_of(self.model, driver.steer_lock(self.folder) if self.folder else 360.)
      if self.wheel:
        self.wheel.sign = driver.turning_sign(e.car_driver, e._driver_model, self.wheel)
    tracks = []
    for node, _, _ in self.model.root.walk():
      if self.wheel and node.name in ('STEER_HR', 'STEER_LR') and node.matrix is not None:
        rot = np.eye(4)
        rot[:3, :3] = driver._axis_rotation([0, 0, 1], self.wheel.angle(frame, anim.frame_count))
        tracks.append(driver.AnimTrack(node.name, (rot @ node.matrix).reshape(1, 16)))
    if value:
      self.active['steer'] = driver.KsAnim(1, tracks), 0
    else:
      self.active.pop('steer', None)
    self.pose()
    batches = [b for b in self.view.scene.batches if b.source is e._driver_model]
    if batches:
      scene = viewer.Scene()
      viewer._add_driver(scene, e._driver_model, driver.posed_driver(e._driver_model, e.car_driver,
                                                                   frame if value else None))
      for dst, src in zip(batches, scene.batches):
        self.view._pose_updates[dst] = {0: src.vertices}
      self.view._shadow_dirty = True
      self.view.update()

  def stop(self):
    self.direction = 0
    self.play.setText('Play')
    self.back.setText('Reverse')
    if not self.orbit.isChecked():
      self.timer.stop()

  def start(self, reverse=False):
    direction = -1 if reverse else 1
    pause = direction == self.direction
    self.stop()
    if pause:
      return
    self.direction = direction
    self.cursor = self.seek.value()
    if self.cursor == (0 if reverse else self.seek.maximum()):
      self.cursor = self.seek.maximum() if reverse else 0
    self.apply_frame(self.cursor)
    (self.back if reverse else self.play).setText('Pause')
    self.animate()

  def animate(self):
    self.clock.start()
    self.timer.start(16)

  def tick(self):
    dt = min(self.clock.restart()/1000, .12)
    if self.orbit.isChecked():
      self.view.yaw += dt * .34
      self.view.update()
    if not self.direction:
      self.stop()
      return
    self.cursor += dt * self.clip_rate * (.25, .5, 1, 2)[self.speed.currentIndex()] * self.direction
    count = self.clip.frame_count
    if self.loop.isChecked():
      self.cursor %= count
    elif self.cursor >= count-1 or self.cursor <= 0:
      self.cursor = max(0, min(self.cursor, count-1))
      self.stop()
    if int(self.cursor) != self.seek.value():
      self.apply_frame(int(self.cursor))

  def reset(self,*,switching=False):
    self.orbit.setChecked(False)
    self.stop()
    self.blink.stop()
    for b in self.buttons.values():
      b.setChecked(False)
    self.headlamps = set()
    if switching or not hasattr(self,'lamps'):
      self.view.set_lamps({})
    else:
      self.light()
    self.fov.setValue(45)
    self.exposure.setValue(0)
    self.hdri.reset()
    self.reset_shadows()
    for slider in (self.reflections,self.fill,self.softness,self.bloom):
      slider.setValue(100)
    self.project.setChecked(True)
    self.filmic.setChecked(True)
    self.steer.setValue(0)
    self.active.clear()
    self.pose()
    self.choose()
