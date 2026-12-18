"""Live fitting of the driver's steering, gear change and pedal motion."""
from collections import Counter
import math
from pathlib import Path

import numpy as np
from PySide6 import QtCore as C, QtWidgets as W
from PySide6.QtCore import Qt

from .. import driver as drv, driver_motion as dm, motion, viewer
from .effects_window import button, combo, note
from .wheel_window import ValueRow


def line(*items):
  layout = W.QHBoxLayout()
  for item in items:
    layout.addWidget(item)
  return layout


def values(rows):
  return tuple(row.value() for row in rows)


def fill(rows,coords):
  for row,x in zip(rows,coords):
    row.set_value(x)


def reach(report):
  messages = []
  for side,value in report.items():
    if value is None:
      messages.append(f'{side} · missing rig or tracks')
    elif value>.001:
      messages.append(f'{side} · {value*1000:.0f} mm beyond reach')
  return '    '.join(messages)


class DriverMotion(W.QDialog):
  def __init__(self,editor):
    super().__init__(editor)
    self.editor = editor
    self.setWindowTitle('Car  •  Driver animations')
    self.setWindowFlag(Qt.WindowContextHelpButtonHint,False)
    self.dirty = set()
    self.loading = True
    layout = W.QHBoxLayout(self)
    try:
      self._load()
    except Exception as exc:
      msg = note(str(exc))
      msg.setMinimumWidth(420)
      layout.addWidget(msg)
      layout.addWidget(button('Close',self.reject))
      return
    self.resize(1280,775)
    self.timer = C.QTimer(self)
    self.timer.setInterval(33)
    self.clock = C.QElapsedTimer()
    self.timer.timeout.connect(self.tick)
    self.moving = {}
    self.lever = None
    self.picked_pedal = None
    left = W.QVBoxLayout()
    layout.addLayout(left,1)
    self.isolate = W.QCheckBox('Isolate driver and controls')
    self.isolate.setChecked(True)
    self.isolate.toggled.connect(self.visibility)
    left.addLayout(line(self.isolate,button('Focus',self.focus),
                        button('Full car',self.full_car)))
    self.view = viewer.ModelView()
    self.view.set_scene(viewer.build_from_model(self.car,skin_dir=editor.skin_box.currentData(),
                        driver=(self.model,self.parts(self.base.pose(self.model))),separate=True))
    self.view.mesh_clicked.connect(self.pick)
    left.addWidget(self.view,1)
    self.play = button('Play',self.toggle)
    self.play.setMinimumWidth(75)
    self.scrub = W.QSlider(Qt.Horizontal)
    self.scrub.setRange(0,1000)
    self.scrub.sliderPressed.connect(self.stop)
    self.scrub.valueChanged.connect(self.preview)
    self.frame = W.QLabel()
    self.frame.setMinimumWidth(125)
    self.restart = button('Centre',self.home)
    left.addLayout(line(self.play,self.restart,self.scrub,self.frame))
    self.notice = note('')
    self.notice.setMinimumHeight(36)
    left.addWidget(self.notice)
    if editor._driver_note:
      label = note(editor._driver_note)
      label.setStyleSheet('color:#FFB673')
      left.addWidget(label)
    box = W.QWidget()
    box.setFixedWidth(442)
    right = W.QVBoxLayout(box)
    right.setContentsMargins(0,0,0,0)
    layout.addWidget(box)
    self.tabs = W.QTabWidget()
    right.addWidget(self.tabs)
    self._hands()
    self._gear()
    self._pedals()
    self.original = W.QCheckBox('Compare with original')
    self.original.toggled.connect(self.preview)
    right.addLayout(line(self.original,button('Reset this tab',self.reset)))
    self.status = note('')
    self.status.setMinimumHeight(39)
    self.status.setTextInteractionFlags(Qt.TextSelectableByMouse)
    right.addWidget(self.status)
    self.save_btn = button('Save',self.save)
    self.save_btn.setMinimumHeight(32)
    self.save_btn.setStyleSheet('QPushButton:enabled{background:#B95024;color:white;font-weight:600}')
    right.addWidget(self.save_btn)
    right.addWidget(button('Close',self.reject))
    self._reset_hands()
    self._reset_gear()
    self.saved_pedals = {}
    self.bad_pedals = {}
    for key,(_,foot,_) in dm.PEDALS.items():
      raw = self.files.original[dm.paths(key)[1]]
      try:
        if raw is not None:
          settings = dm.profile(raw)[0]
          if settings.node and settings.node not in self.nodes:
            raise ValueError(f'Saved node {settings.node} not found.')
          self.saved_pedals[key] = settings
          continue
      except (KeyError,ValueError,TypeError) as exc:
        self.bad_pedals[key] = f'Cannot load pedal profile. {exc}'
      self.saved_pedals[key] = dm.Pedal(node=dm.pedal_candidates(self.nodes,key),foot=foot)
    self.drafts = self.saved_pedals.copy()
    self.current_key = 'GAS'
    self._set_pedal(self.drafts[self.current_key])
    self.loading = False
    self.tabs.currentChanged.connect(self.change_tab)
    self.change_tab()

  def _load(self):
    e = self.editor
    if not e.car or not e.model:
      raise ValueError('Open a car folder with its driver first.')
    self.car,self.model = e.model,e._driver_model
    folder = Path(e.car.work_dir)
    self.base = drv.CarDriver.load(str(folder))
    if not self.model or not self.base.ok:
      raise ValueError('\n'.join(filter(None,[e._driver_note,*self.base.problems])) or
                       'Check driver_base_pos.knh, driver3d.ini and content/driver.')
    self.base.steer = next((name for name in self.base.anims if name.lower()==
                             (self.base.steer or 'steer.ksanim').lower()),'')
    if not self.base.steer:
      raise ValueError('Missing driver steering clip. Check [STEER_ANIMATION] in driver3d.ini.')
    self.files = dm.Files(folder,self.base.steer)
    self.wheel = drv.wheel_of(self.car,drv.steer_lock(folder))
    if self.wheel:
      self.wheel.sign = drv.turning_sign(self.base,self.model,self.wheel)
    self.nodes,self.rest,self.parents = {},{},{}
    names = Counter(n.name for n,_,_ in self.car.root.walk() if not n.is_mesh)
    for n,world,_ in self.car.root.walk():
      if n.is_mesh:
        self.rest[id(n)] = world
      else:
        if n.name and names[n.name]==1 and n is not self.car.root:
          self.nodes[n.name] = (n,world)
        for child in n.children:
          self.parents[id(child)] = n.name

  def page(self,title):
    panel = W.QWidget()
    layout = W.QVBoxLayout(panel)
    scroll = W.QScrollArea()
    scroll.setWidgetResizable(True)
    scroll.setFrameShape(W.QFrame.NoFrame)
    scroll.setWidget(panel)
    self.tabs.addTab(scroll,title)
    return layout

  def group(self,layout,title):
    group = W.QGroupBox(title)
    layout.addWidget(group)
    return W.QFormLayout(group)

  def row(self,form,label,limit=300,angle=False):
    row = ValueRow(-limit,limit,'°' if angle else 'mm',scale=1 if angle else 1000)
    row.slider.setMinimumWidth(85)
    row.spin.setMinimumWidth(90)
    row.edited.connect(self.edit)
    form.addRow(label,row)
    return row

  def spatial(self,form,limit=300):
    return [self.row(form,label,limit) for label in ('Side  +left','Height  +up','Depth  +front')]

  def _hands(self):
    layout = self.page('Steering')
    layout.addWidget(note('Fit each grip in wheel coordinates. The elbows follow the wrists through every steering frame.'))
    self.hold = W.QCheckBox('Keep grip fixed through turns')
    self.hold.toggled.connect(self.edit)
    layout.addLayout(line(button('Fit to rim',self.rim),self.hold))
    self.hands = {}
    for side,title in [('L','Left hand'),('R','Right hand')]:
      form = self.group(layout,title)
      self.hands[side] = [self.row(form,s) for s in ('Across','Up','Along column')]
      self.hands[side].append(self.row(form,'Wrist roll',180,True))
    layout.addWidget(note('Saving updates the steering clip and the matching arm pose in driver_base_pos.knh. Fit the hands before building a new shift.'))
    layout.addStretch()

  def _gear(self):
    layout = self.page('Gear shift')
    self.build = W.QCheckBox('Build new motion from straight steering')
    self.build.toggled.connect(self.build_changed)
    layout.addWidget(self.build)
    self.left = W.QCheckBox('Left hand   ·   INVERT_SHIFTING_HANDS')
    self.left.toggled.connect(self.side_changed)
    layout.addWidget(self.left)
    layout.addWidget(note('Show the full car, then click the gear knob to target its mesh centre. Fine-tune the grip below.'))
    form = self.group(layout,'Grip at the lever')
    self.gear = self.spatial(form,650)
    self.arc = self.row(form,'Lift midway',200)
    self.turn = self.row(form,'Wrist yaw',180,True)
    self.times = {}
    form = self.group(layout,'Shift timing   ·   driver3d.ini')
    for key,label in zip(dm.TIMES,('Blend','Reach','Hold','Return','Preload')):
      spin = W.QSpinBox()
      spin.setRange(1 if key in ('POSITIVE_TIME','NEGATIVE_TIME') else 0,100000)
      spin.setSuffix(' rpm' if key=='PRELOAD_RPM' else ' ms')
      spin.valueChanged.connect(self.edit)
      self.times[key] = spin
      form.addRow(label,spin)
    if self.files.source.packed:
      form.parentWidget().setDisabled(True)
      self.left.setDisabled(True)
      layout.addWidget(note('Packed data.acd · timing and hand binding are read-only.'))
    else:
      layout.addWidget(note('Play follows reach, hold and return. The game controls blending and preload.'))
    layout.addStretch()

  def _pedals(self):
    layout = self.page('Pedals')
    self.kind = combo([item[0] for item in dm.PEDALS.values()])
    self.kind.currentIndexChanged.connect(self.pedal_changed)
    layout.addWidget(self.kind)
    layout.addWidget(note('Click the pedal in the full car, or select its hinge. The hinge should move only that pedal.'))
    form = self.group(layout,'Car pedal   ·   KSANIM + CSP')
    self.node = combo(['Foot preview only',*sorted(self.nodes,key=str.lower)])
    self.node.currentIndexChanged.connect(self.node_changed)
    form.addRow('Hinge',line(self.node,button('Parent',self.parent_node)))
    self.axis = combo('XYZ')
    self.axis.currentIndexChanged.connect(self.edit)
    form.addRow('Local axis',self.axis)
    self.angle = self.row(form,'Rotation',90,True)
    self.travel = self.row(form,'Travel',150)
    self.invert = W.QCheckBox('Reverse input')
    self.invert.toggled.connect(self.edit)
    form.addRow(self.invert)
    form = self.group(layout,'Driver foot   ·   SDK preview only')
    self.foot = combo(['Right foot','Left foot'])
    self.foot.currentIndexChanged.connect(self.foot_changed)
    form.addRow('Foot',line(self.foot,button('Fit to pedal',self.fit_foot)))
    self.ankle = self.row(form,'Ankle',90,True)
    self.foot_xyz = self.spatial(form)
    layout.addWidget(note('The SDK saves the foot pose in a local profile. Only the selected car hinge is animated in game.'))
    layout.addStretch()

  def _reset_hands(self):
    for rows in self.hands.values():
      fill(rows,[0]*4)
    self.hold.setChecked(False)

  def _reset_gear(self):
    ini = self.files.source.ini('driver3d.ini')
    def setting(key,fallback):
      try:
        return int(ini.get('SHIFT_ANIMATION',key))
      except (ValueError,TypeError,AttributeError):
        return fallback
    for key,spin in self.times.items():
      spin.setValue(setting(key,dm.TIMES[key]))
    self.left.setChecked(bool(setting('INVERT_SHIFTING_HANDS',0)))
    self.build.setChecked(self.files.original[dm.SHIFT] is None)
    self.build.setEnabled(not self.build.isChecked())
    self.default_gear()

  def default_gear(self):
    create = self.build.isChecked()
    fill(self.gear,(.155 if self.left.isChecked() else -.155,-.15,-.095) if create else (0.,0.,0.))
    self.arc.set_value(.04 if create else 0.)
    self.turn.set_value(0.)

  def _set_pedal(self,s):
    self.node.setCurrentIndex(self.node.findText(s.node) if s.node else 0)
    self.axis.setCurrentText(s.axis)
    self.angle.set_value(s.degrees)
    self.travel.set_value(s.travel)
    self.foot.setCurrentIndex(int(s.foot=='L'))
    self.ankle.set_value(s.ankle)
    self.invert.setChecked(s.invert)
    fill(self.foot_xyz,s.offset)

  def pedal(self):
    return dm.Pedal(self.node.currentText() if self.node.currentIndex()>0 else '',
                    self.axis.currentText(),self.angle.value(),self.travel.value(),
                    'L' if self.foot.currentIndex() else 'R',self.ankle.value(),
                    values(self.foot_xyz),self.invert.isChecked())

  def gear_settings(self):
    return dm.Shift('L' if self.left.isChecked() else 'R',self.build.isChecked(),
                    values(self.gear),self.arc.value(),self.turn.value())

  def timing(self):
    return {k:v.value() for k,v in self.times.items()}

  def steering(self,frame=None):
    if not self.wheel:
      raise ValueError('A STEER_HR node is required to fit the grips.')
    return dm.steering(self.base,self.model,self.wheel,
                       {s:values(rows[:3]) for s,rows in self.hands.items()},
                       {s:rows[3].value() for s,rows in self.hands.items()},
                       self.hold.isChecked(),frame)

  def parts(self,world):
    return drv.posed_driver(self.model,self.base,world=world)

  def visibility(self):
    keep = {self.lever} if self.lever else set()
    for name in ['STEER_HR',self.pedal().node]:
      if name in self.nodes:
        keep.update(id(n) for n,_,_ in self.nodes[name][0].walk() if n.is_mesh)
    self.view.set_all_visible([not self.isolate.isChecked() or id(n) in keep
                               for n in self.view.scene.mesh_nodes])

  def full_car(self):
    self.isolate.setChecked(False)

  def focus(self):
    view = self.view
    if self.tabs.currentIndex()==2:
      world = self.base.pose(self.model)
      pts = [m[3,:3] for n,m in world.items() if 'RIG_Foot_' in n]
      view.target = np.mean(pts,axis=0) if pts else np.array([.35,.32,.7])
      view.yaw,view.pitch,view.distance = (-1.24 if self.foot.currentIndex()==0 else 1.24),.32,.84
    else:
      centre = self.wheel.centre if self.wheel else np.array([.35,.8,.25])
      view.target = centre+np.array([0.,.062,-.145])
      view.yaw,view.pitch,view.distance = -1.03,.32,1.34
      if self.tabs.currentIndex()==1 and self.left.isChecked():
        view.yaw = 1.05
    view.update()

  def pick(self,mesh,*_):
    if mesh is None or id(mesh) not in self.rest:
      return
    if self.tabs.currentIndex()==2:
      name = self.parents.get(id(mesh))
      if name in self.nodes:
        self.node.setCurrentText(name)
        self.picked_pedal = mesh
        self.status.setText('Picked '+mesh.name+'   ·   Fit to pedal aligns the foot at rest.')
      else:
        self.status.setText('This mesh has no unique hinge. Select its transform in the list.')
    if self.tabs.currentIndex()==1 and len(mesh.vertices):
      settings = self.gear_settings()
      anim = dm.shift_source(self.base,settings.rebuild)
      if not anim:
        return
      cd = dm._single(self.base,'shift.ksanim',anim)
      world = cd.pose(self.model,anim.frame_count-1)
      grip = next((n for n in drv.GRIP[settings.side] if n in world),drv.ARM_CHAIN[settings.side][-1])
      if grip not in world:
        return
      m = self.rest[id(mesh)]
      pos = mesh.vertices['pos']
      centre = ((pos.min(0)+pos.max(0))*.5) @ m[:3,:3]+m[3,:3]
      delta = centre-world[grip][3,:3]
      if np.linalg.norm(delta)>1.0:
        self.status.setText('The picked mesh is too far from the hand.')
        return
      self.lever = id(mesh)
      fill(self.gear,delta)
      self.stop()
      self.scrub.setValue(1000)
      self.edit()
      self.status.setText('Grip target · '+mesh.name)
      self.visibility()

  def parent_node(self):
    name = self.node.currentText()
    if name in self.nodes:
      parent = self.parents.get(id(self.nodes[name][0]))
      if parent in self.nodes:
        self.node.setCurrentText(parent)

  def fit_foot(self):
    settings = self.pedal()
    if settings.node not in self.nodes:
      self.status.setText('Select a pedal hinge or click its mesh first.')
      return
    node = self.nodes[settings.node][0]
    parts = [n for n,_,_ in node.walk() if n.is_mesh and n.vertices is not None and len(n.vertices)]
    if any(n is self.picked_pedal for n in parts):
      parts = [self.picked_pedal]
    if not parts:
      self.status.setText('This hinge has no pedal mesh.')
      return
    rest = self.rest
    if settings.invert:
      rest = motion.pose(self.car,self.clip(settings),30)
    points = np.concatenate([n.vertices['pos'] @ rest[id(n)][:3,:3]+rest[id(n)][3,:3] for n in parts])
    bone = self.base.pose(self.model).get('DRIVER:RIG_Foot_'+settings.foot)
    if bone is None:
      self.status.setText('This driver has no matching foot bone.')
      return
    delta = (points.min(0)+points.max(0))*.5-bone[3,:3]-[0,0,.03]
    if np.linalg.norm(delta)>.42 or np.max(np.ptp(points,axis=0))>.50:
      self.status.setText('Pick a nearby pedal pad, or switch feet.')
      return
    fill(self.foot_xyz,delta)
    self.home()
    self.edit()

  def rim(self):
    if not self.wheel:
      return
    offsets = drv.place_on_rim(self.base,self.model,self.wheel,drv.wheel_rim_points(self.car))
    if not offsets:
      self.status.setText('No rim points or matching knuckle bones found.')
      return
    for side,offset in offsets.items():
      fill(self.hands[side],offset)
    self.home()
    self.edit()

  def node_changed(self):
    if not self.loading:
      self.picked_pedal = None
      self.visibility()
      self.edit()

  def foot_changed(self):
    if not self.loading:
      self.focus()
      self.edit()

  def build_changed(self):
    if not self.loading:
      self.default_gear()
      self.edit()

  def side_changed(self):
    if not self.loading:
      if self.build.isChecked():
        self.gear[0].set_value(-self.gear[0].value())
      self.focus()
      self.edit()

  def pedal_changed(self,index):
    self.picked_pedal = None
    self.drafts[self.current_key] = self.pedal()
    self.current_key = list(dm.PEDALS)[index]
    self.loading = True
    self._set_pedal(self.drafts[self.current_key])
    self.loading = False
    self.change_tab()

  def key(self):
    return self.current_key if self.tabs.currentIndex()==2 else self.tabs.currentIndex()

  def change_tab(self):
    self.stop()
    self.original.setChecked(False)
    self.visibility()
    self.focus()
    self.restart.setText('Centre' if self.tabs.currentIndex()==0 else 'Start')
    self.status.setText('')
    self.home()

  def reset(self):
    self.loading = True
    self.dirty.discard(self.key())
    if self.key()==0:
      self._reset_hands()
    elif self.key()==1:
      self._reset_gear()
    else:
      self._set_pedal(self.saved_pedals[self.current_key])
    self.loading = False
    self.change_tab()

  def edit(self,*_):
    if self.loading:
      return
    self.dirty.add(self.key())
    self.original.setChecked(False)
    self.status.setText('')
    self.preview()

  def home(self):
    self.stop()
    with C.QSignalBlocker(self.scrub):
      self.scrub.setValue(500 if self.key()==0 else 0)
    self.preview()

  def toggle(self):
    if self.timer.isActive():
      self.stop()
    else:
      self.clock.start()
      self.timer.start()
      self.play.setText('Stop')

  def stop(self):
    self.timer.stop()
    self.play.setText('Play')

  def tick(self):
    t = self.clock.elapsed()
    if self.key()==0:
      fraction = .5+.5*math.sin(math.tau*t/5600)
    elif self.key()==1:
      times = self.timing()
      total = sum(times[k] for k in ('POSITIVE_TIME','STATIC_TIME','NEGATIVE_TIME'))
      fraction = dm.shift_fraction(t%(total+550),times)
    else:
      fraction = .5-.5*math.cos(math.tau*t/1900)
    self.scrub.setValue(round(fraction*1000))

  def clip(self,settings):
    if not settings.node:
      return None
    return dm.pedal_clip(*self.nodes[settings.node],settings)

  def preview(self,*_):
    if self.loading:
      return
    self.save_btn.setEnabled(False)
    try:
      self.render_frame()
    except Exception as exc:
      self.stop()
      self.notice.setText(str(exc))

  def render_frame(self):
    t = self.scrub.value()/1000
    compare = self.original.isChecked()
    pose,report = {},{}
    cd = self.base
    key = self.key()
    if key==0:
      count = self.base.steer_anim().frame_count
      f = round(t*(count-1))
      self.save_btn.setText('Save steering and base pose')
      if not compare:
        cd,report = self.steering(f)
      world = cd.pose(self.model,f)
      self.frame.setText(f'Frame  {f+1} / {count}')
      if self.wheel and 'STEER_HR' in self.nodes:
        rot = np.eye(4)
        angle = self.wheel.angle(f,count)
        rot[:3,:3] = drv._axis_rotation([0,0,1],angle)
        m = rot @ self.nodes['STEER_HR'][0].matrix
        track = drv.AnimTrack('STEER_HR',m.reshape(1,16))
        pose = motion.pose(self.car,drv.KsAnim(1,[track]),0)
        self.frame.setText(f'{math.degrees(angle):+.0f}°    ·    {f+1} / {count}')
      message = self.files.steer
    elif key==1:
      self.save_btn.setText('Save gear shift')
      if compare:
        original = dm.shift_source(cd,False)
        if original:
          cd = dm._single(cd,'shift.ksanim',original)
        else:
          t = .5
      else:
        cd,report = dm.shift(cd,self.model,self.gear_settings(),t)
      frame = round(t*(cd.steer_anim().frame_count-1))
      world = cd.pose(self.model,frame)
      self.frame.setText(f'Reach   {t:.0%}')
      message = 'New shift from steering' if self.build.isChecked() else dm.SHIFT
    else:
      if key in self.bad_pedals:
        raise ValueError(self.bad_pedals[key])
      settings = self.saved_pedals[key] if compare else self.pedal()
      clip = self.clip(settings)
      self.save_btn.setText(f'Save {key.lower()} motion and CSP' if clip else 'Save SDK foot preview')
      if clip:
        pose = motion.pose(self.car,clip,round((1-t if settings.invert else t)*(clip.frame_count-1)))
      progress = -t if settings.invert else t
      world,error = dm.foot_pose(self.model,cd.pose(self.model),settings,progress)
      report[settings.foot+' leg'] = error
      self.frame.setText(f'{key}   {t:.0%}')
      message = f'{settings.node}   ·   {len(pose)} moving mesh(es)' if clip else 'SDK foot preview only'
    scene = viewer.Scene()
    viewer._add_driver(scene,self.model,self.parts(world))
    target = [b for b in self.view.scene.batches if b.source is self.model]
    for dst,src in zip(target,scene.batches):
      self.view._pose_updates[dst] = {0:src.vertices}
    changes = {i:self.rest[i] for i in self.moving if i not in pose}
    self.view.pose_meshes({**changes,**pose})
    self.moving = pose
    self.notice.setText(message+('    •    '+reach(report) if reach(report) else ''))
    can_save = not compare and (key!=0 or key in self.dirty)
    if key in (0,1) and None in report.values():
      can_save = False
    if key in dm.PEDALS and clip and not pose:
      can_save = False
    self.save_btn.setEnabled(can_save)

  def changes(self):
    report = {}
    if self.key()==0:
      cd,report = self.steering()
      data = {self.files.steer:drv.write_ksanim(cd.steer_anim()),drv.KNH:drv.write_knh(cd.knh)}
    elif self.key()==1:
      settings = self.gear_settings()
      cd,report = dm.shift(self.base,self.model,settings)
      data = {}
      if settings.rebuild or report:
        data[dm.SHIFT] = drv.write_ksanim(cd.steer_anim())
      if not self.files.source.packed:
        data[dm.INI] = dm.shift_ini(self.files.original[dm.INI],self.timing(),self.left.isChecked())
    else:
      settings = self.pedal()
      data = dm.pedal_files(self.files.original,self.key(),settings,self.clip(settings))
    if None in report.values():
      raise ValueError(reach(report))
    return {n:b for n,b in data.items() if b!=self.files.original[n]},reach(report)

  def save(self):
    self.stop()
    e = self.editor
    try:
      if e.driver_window is not None and e.driver_window.dirty:
        raise ValueError('Save or reset Driver position first.')
      if e._wheel_conflict(['driver3d.ini']):
        raise ValueError('Save driver3d.ini in Car data first.')
      data,warning = self.changes()
      if not data:
        self.status.setText('No changes.')
        return
      lines = [*data,'','Existing files will be backed up.']
      if warning:
        lines += [warning,'Unreachable positions are limited to arm length.']
      if self.key()==1 and self.build.isChecked() and self.files.original[dm.SHIFT] is not None:
        lines += ['This replaces the entire previous shift clip.']
      if self.key() in (0,1) and e._driver_note:
        lines += [e._driver_note,'Check the result against the intended driver model.']
      if W.QMessageBox.question(self,'Write driver motion?', '\n'.join(lines),
                               W.QMessageBox.Yes|W.QMessageBox.No,W.QMessageBox.No)!=W.QMessageBox.Yes:
        return
      self.files.save(data)
      if self.key() in (0,1):
        self.base = drv.CarDriver.load(str(self.files.folder))
        self.base.steer = Path(self.files.steer).name
        e._driver_saved()
        e._sync_driver_window()
        if e.data_window is not None and dm.INI in data:
          e.data_window.reload_clean_files()
      else:
        self.saved_pedals[self.key()] = self.pedal()
        if dm.CSP in data:
          e.showroom.reload_preview()
      self.reset()
      self.status.setText('Saved   ·   '+'   ·   '.join(Path(p).name for p in data))
    except Exception as exc:
      self.status.setText(str(exc))

  def reject(self):
    if hasattr(self,'timer'):
      self.stop()
    if self.dirty and W.QMessageBox.question(self,'Driver animations','Discard unsaved adjustments?',
                                              W.QMessageBox.Yes|W.QMessageBox.No,W.QMessageBox.No)!=W.QMessageBox.Yes:
      return
    super().reject()
