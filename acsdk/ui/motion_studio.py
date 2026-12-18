"""Editable multi-track KSANIM timeline. The open KN5 remains the immutable rest pose."""
from collections import Counter
from pathlib import Path

from PySide6 import QtCore as C, QtGui as G, QtWidgets as W
from PySide6.QtCore import Qt

from .. import effects,extra_animation,motion,motion_presets as presets,timeline as tl,timeline_io as io,viewer
from .effects_window import button,combo,note,spin
from .key_ruler import KeyRuler
from .node_overlay import NodeOverlay


def _row(layout,*widgets):
  row = W.QHBoxLayout()
  row.setSpacing(5)
  layout.addLayout(row)
  for item in widgets:
    if item is None:
      row.addStretch()
    elif isinstance(item,str):
      row.addWidget(W.QLabel(item))
    else:
      row.addWidget(item)
  return row


def _int(lo,hi,value):
  b = W.QSpinBox()
  b.setRange(lo,hi)
  b.setKeyboardTracking(False)
  b.setValue(value)
  return b


def _group(parent,title):
  box = W.QGroupBox(title)
  parent.addWidget(box)
  layout = W.QVBoxLayout(box)
  layout.setSpacing(5)
  return layout


class PresetSetup(W.QDialog):
  """Non-modal so the user can pick every part of a mechanism on the model."""
  def __init__(self,studio,name):
    super().__init__(studio,Qt.Tool)
    self.studio,self.preset = studio,name
    self.setWindowTitle('Motion preset   ·   '+name)
    self.setMinimumWidth(405)
    p = presets.PRESETS[name]
    layout = W.QVBoxLayout(self)
    layout.addWidget(note('Check the proposed parts. Click Pick, then click a part or axis in the viewport. '
                          'Only the first part is required.'))
    suggestions = presets.suggest(studio.nodes,name)
    if studio.name in studio.nodes and studio.name not in suggestions.values():
      suggestions.setdefault(p.parts[0],studio.name)
    self.targets = {}
    self.picks = W.QButtonGroup(self)
    grid = W.QGridLayout()
    layout.addLayout(grid)
    for i,part in enumerate(p.parts):
      target = self.targets[part] = combo(['',*sorted(studio.nodes,key=str.casefold)])
      target.setCurrentText(suggestions.get(part,''))
      pick = button('Pick',lambda:None)
      pick.setCheckable(True)
      self.picks.addButton(pick,i)
      grid.addWidget(W.QLabel(part),i,0)
      grid.addWidget(target,i,1)
      grid.addWidget(pick,i,2)
    grid.setColumnStretch(1,1)
    self.start = _int(0,tl.MAX_FRAME-6,0)
    self.end = _int(6,tl.MAX_FRAME,studio.timeline.end if studio.timeline.names()
                    else round(p.seconds*studio.timeline.fps))
    _row(layout,'Start',self.start,'End',self.end)
    self.origin = W.QCheckBox('Use node pivots exactly')
    self.origin.setToolTip('Otherwise estimate a hinge from the edge if the original pivot is far away.')
    layout.addWidget(self.origin)
    self.trigger = W.QCheckBox('Bind to '+(io.INPUTS[p.trigger][0] if p.trigger else ''))
    self.trigger.setChecked(bool(p.trigger and studio.allow_bindings and not studio.timeline.names() and name!='Wipers'))
    self.trigger.setVisible(bool(p.trigger and studio.allow_bindings))
    layout.addWidget(self.trigger)
    layout.addWidget(note('Presets create editable keys in local space. Check clearances and adjust the pivots before saving.'))
    _row(layout,button('Cancel',self.reject),button('Apply preset',self.apply))

  def picked(self,name):
    i = self.picks.checkedId()
    if i>=0:
      list(self.targets.values())[i].setCurrentText(name)
      self.picks.setExclusive(False)
      self.picks.button(i).setChecked(False)
      self.picks.setExclusive(True)
      self.raise_()

  def apply(self):
    assigned = {part:box.currentText() for part,box in self.targets.items()}
    if self.studio.apply_preset(self.preset,assigned,self.start.value(),self.end.value(),
                                self.origin.isChecked(),self.trigger.isChecked()):
      self.accept()


class MotionStudio(W.QDialog):
  def __init__(self,parent,model,folder,skin=None,filename=None,selected=None):
    super().__init__(parent)
    self.setWindowTitle('Motion Studio   ·   Car animations')
    self.resize(1340,855)
    self.model = model
    self.folder = Path(folder) if folder else None
    self.allow_bindings = not (parent and hasattr(parent,'config') and
                               isinstance(parent.config,W.QPlainTextEdit) and parent.config.document().isModified())
    self.nodes,self.parents,self.original = {},{},{}
    counts = Counter(n.name for n,_,_ in model.root.walk() if not n.is_mesh)
    for n,world,_ in model.root.walk():
      if n.is_mesh:
        self.original[id(n)] = world
      else:
        if n is not model.root and n.name and counts[n.name]==1:
          self.nodes[n.name] = n
        self.parents.update({id(child):n.name for child in n.children})
    self.last_pose = {}
    self.saved_files = set()
    self.timeline = tl.Timeline()
    self.frame = 0
    self.name = selected if selected in self.nodes else ''
    self.trigger = self.setup = self.clipboard = None
    self.path = ''
    self.files = {}
    self.undo_stack,self.redo_stack = [],[]
    self.serial = self.revision = self.saved_revision = 0
    self.updating = True
    self.timer = C.QTimer(self)
    self.timer.setTimerType(Qt.PreciseTimer)
    self.timer.timeout.connect(self.tick)
    self.clock = C.QElapsedTimer()
    layout = W.QVBoxLayout(self)
    self.file = combo([])
    self.file.setMinimumContentsLength(22)
    self.file.setToolTip('Open an animation from the car folder')
    self.file.textActivated.connect(self.load)
    self.undo_button = button('Undo',self.undo)
    self.redo_button = button('Redo',self.redo)
    self.save_button = button('Save animation',self.save)
    self.save_as = button('Save as…',self.save_copy)
    self.save_as.setEnabled(bool(self.folder))
    self.preset = combo(presets.PRESETS)
    self.preset.setAccessibleName('Motion preset')
    _row(layout,'Clip',self.file,button('New…',self.new),self.undo_button,self.redo_button,
         None,'Preset',self.preset,button('Set up…',self.open_preset),None,self.save_as,self.save_button)
    split = W.QSplitter(Qt.Vertical)
    layout.addWidget(split,1)
    work = W.QWidget()
    split.addWidget(work)
    top = W.QHBoxLayout(work)
    top.setContentsMargins(0,0,0,0)
    left = W.QVBoxLayout()
    top.addLayout(left,1)
    self.view = viewer.ModelView()
    self.overlay = NodeOverlay(self.view)
    self.view.set_scene(viewer.build_from_model(model,skin_dir=skin,separate=True))
    self.mesh_ids = {id(n):i for i,n in enumerate(self.view.scene.mesh_nodes)}
    if parent and hasattr(parent,'view'):
      self.view.yaw,self.view.pitch = parent.view.yaw,parent.view.pitch
    self.view.mesh_clicked.connect(self.pick)
    left.addWidget(self.view,1)
    self.empties,self.origins,self.highlight = [W.QCheckBox(i) for i in ('Empties','All origins','Highlight')]
    self.empties.setChecked(True)
    self.highlight.setChecked(True)
    self.empties.toggled.connect(self.handles)
    self.origins.toggled.connect(self.handles)
    self.highlight.toggled.connect(self.paint_selection)
    _row(left,self.empties,self.origins,self.highlight,button('Fit',self.view.frame),None,
         'Alt + click picks through an axis')
    self.handles()
    scroll = W.QScrollArea()
    scroll.setFixedWidth(398)
    scroll.setWidgetResizable(True)
    scroll.setFrameShape(W.QFrame.NoFrame)
    scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
    panel = W.QWidget()
    scroll.setWidget(panel)
    top.addWidget(scroll)
    self.inspector(panel)
    self.transport(split)
    split.setSizes([584,195])
    split.setStretchFactor(0,1)
    split.setCollapsible(0,False)
    split.setCollapsible(1,False)
    self.status = note('')
    self.status.setTextInteractionFlags(Qt.TextSelectableByMouse)
    _row(layout,self.status,button('Close',self.reject)).setStretch(0,1)
    for stroke,slot in [('Ctrl+Z',self.undo),('Ctrl+Y',self.redo),('Ctrl+S',self.save),
                        ('Space',self.play),('I',self.insert_key),('Ctrl+Shift+Z',self.redo)]:
      G.QShortcut(G.QKeySequence(stroke),self).activated.connect(slot)
    for stroke,slot in [('Delete',self.remove_key),('Ctrl+C',self.copy_key),('Ctrl+V',self.paste_key),
                        ('Left',lambda:self.seek(self.frame-1)),('Right',lambda:self.seek(self.frame+1)),
                        ('Home',lambda:self.seek(0)),('End',lambda:self.seek(self.timeline.end))]:
      shortcut = G.QShortcut(G.QKeySequence(stroke),self.ruler)
      shortcut.setContext(Qt.WidgetShortcut)
      shortcut.activated.connect(slot)
    self.updating = False
    default = self.available_name()
    if not self.load(filename or default):
      error = self.status.text()
      self.load(default)
      self.status.setText(error)

  def inspector(self,panel):
    layout = W.QVBoxLayout(panel)
    layout.setContentsMargins(0,0,3,0)
    layout.setSpacing(6)
    group = _group(layout,'Track')
    self.node = combo(['',*sorted(self.nodes,key=str.casefold)])
    self.node.setMinimumContentsLength(8)
    self.node.setPlaceholderText('Click a part or choose its node')
    self.node.textActivated.connect(self.select)
    self.parent_button = button('↑ Parent',self.parent_track)
    row = _row(group,self.node,self.parent_button)
    row.setStretch(0,1)
    self.add_button = button('+ Track',self.add_track)
    self.edit_button = button('Edit keys',self.convert)
    self.edit_button.setToolTip('Convert this baked KSANIM track into editable per-frame keys.')
    self.remove_button = button('Remove',self.remove_track)
    self.start = _int(0,tl.MAX_FRAME,0)
    self.start.setToolTip('Shift every key of this track to start at this frame.')
    self.start.valueChanged.connect(self.shift)
    self.finish = _int(1,tl.MAX_FRAME,1)
    self.finish.setToolTip('Stretch or compress this track while preserving its start frame.')
    self.finish.valueChanged.connect(self.retime)
    _row(group,self.add_button,self.edit_button,self.remove_button,None,'Start',self.start,'End',self.finish)

    transforms = _group(layout,'Local transform   ·   edits insert a key')
    grid = W.QGridLayout()
    grid.setHorizontalSpacing(5)
    grid.setVerticalSpacing(4)
    transforms.addLayout(grid)
    self.fields = []
    for j,(axis,color) in enumerate(zip('XYZ',('#ff8585','#6add9b','#80b9ff'))):
      label = W.QLabel(axis)
      label.setAlignment(Qt.AlignCenter)
      label.setStyleSheet('font-weight:600; color:'+color)
      grid.addWidget(label,0,j+1)
      grid.setColumnStretch(j+1,1)
    for i,(label,step) in enumerate([('Move (m)',.01),('Rotate (°)',1.),('Scale',.05),('Pivot (m)',.01)]):
      grid.addWidget(W.QLabel(label),i+1,0)
      for j in range(3):
        b = spin(.0001 if i==2 else -1e5,1e5,1 if i==2 else 0,step)
        b.setSizePolicy(W.QSizePolicy.Ignored,W.QSizePolicy.Fixed)
        b.setMinimumWidth(50)
        b.setKeyboardTracking(False)
        b.setAccessibleName(label+' '+'XYZ'[j])
        b.setToolTip('Track pivot in local metres for all keys' if i==3 else 'Local offset relative to the KN5 rest pose')
        b.valueChanged.connect(lambda value,k=i*3+j:self.edit_value(k,value))
        grid.addWidget(b,i+1,j+1)
        self.fields.append(b)
    self.curve = combo(tl.CURVES)
    self.curve.setMinimumContentsLength(7)
    self.curve.setToolTip('Interpolation from this key to the next')
    self.curve.textActivated.connect(lambda value:self.edit_value(12,value))
    self.reset = button('Rest pose',self.reset_key)
    self.reset.setToolTip('Add a rest pose key at this frame. The track pivot stays in place.')
    _row(transforms,'Next segment',self.curve,self.reset)
    self.key_button = button('◆  Set key',self.insert_key)
    self.delete_button = button('Delete',self.remove_key)
    self.copy_button = button('Copy',self.copy_key)
    self.paste_button = button('Paste',self.paste_key)
    _row(transforms,self.key_button,self.delete_button,self.copy_button,self.paste_button)

    binding = _group(layout,'CSP input   ·   whole clip')
    self.input = combo(['Keep CSP']+[values[0] for values in io.INPUTS.values()])
    self.input.setEnabled(self.allow_bindings)
    self.input.setMinimumContentsLength(9)
    self.input.setToolTip('Keep CSP leaves current bindings untouched. Extra switches use the game controls.')
    self.mode = combo(io.MODES)
    self.mode.setMinimumContentsLength(7)
    self.mode.setToolTip('Trigger plays above a threshold. Progress maps a range. Loop repeats while active.')
    self.inverse = W.QCheckBox('Invert')
    _row(binding,self.input,self.mode,self.inverse)
    self.low,self.high = [spin(0,1e5,0,.1) for _ in range(2)]
    for b in (self.low,self.high):
      b.setKeyboardTracking(False)
      b.setDecimals(3)
      b.setSizePolicy(W.QSizePolicy.Ignored,W.QSizePolicy.Fixed)
      b.valueChanged.connect(self.change_binding)
    self.threshold = W.QLabel('Above')
    self.to = W.QLabel('To')
    _row(binding,self.threshold,self.low,self.to,self.high)
    self.input.currentIndexChanged.connect(self.switch_input)
    self.mode.currentIndexChanged.connect(self.change_binding)
    self.inverse.toggled.connect(self.change_binding)
    self.sim = W.QSlider(Qt.Horizontal)
    self.sim.setRange(0,1000)
    self.sim.setAccessibleName('Simulate input')
    self.sim.valueChanged.connect(self.simulate)
    self.value = W.QLabel()
    self.value.setMinimumWidth(78)
    _row(binding,'Test',self.sim,self.value)
    self.bind_info = note('')
    binding.addWidget(self.bind_info)
    layout.addStretch()

  def transport(self,split):
    controls = W.QWidget()
    split.addWidget(controls)
    layout = W.QVBoxLayout(controls)
    layout.setContentsMargins(0,3,0,0)
    layout.setSpacing(5)
    self.play_button = button('▶  Play',self.play)
    self.loop = W.QCheckBox('Loop')
    self.frame_box = _int(0,tl.MAX_FRAME,0)
    self.frame_box.valueChanged.connect(self.seek)
    self.end = _int(1,tl.MAX_FRAME,60)
    self.end.valueChanged.connect(self.set_end)
    self.fps = _int(1,120,30)
    self.fps.valueChanged.connect(self.set_fps)
    self.position = W.QLabel()
    self.position.setMinimumWidth(90)
    self.ruler = KeyRuler(self)
    previous = button('◀ ◆',lambda:self.next_key(-1))
    next_key = button('◆ ▶',lambda:self.next_key(1))
    reverse = button('◀',lambda:self.play_direction(-1))
    for b,hint in ((previous,'Previous key'),(next_key,'Next key'),(reverse,'Play backwards')):
      b.setToolTip(hint)
      b.setFixedWidth(42)
    minus = button('−',lambda:self.ruler.zoom_by(.5))
    plus = button('+',lambda:self.ruler.zoom_by(2))
    minus.setFixedWidth(28)
    plus.setFixedWidth(28)
    _row(layout,previous,reverse,self.play_button,next_key,self.loop,None,'Frame',self.frame_box,
         'End',self.end,'FPS',self.fps,self.position,None,'Zoom',minus,plus)
    layout.addWidget(self.ruler,1)
    self.ruler.setToolTip(self.ruler.toolTip()+'\nI inserts a key. Space plays or pauses.')

  def handles(self):
    self.origins.setEnabled(self.empties.isChecked())
    self.overlay.configure(self.empties.isChecked(),self.origins.isChecked())

  def paint_selection(self):
    node = self.nodes.get(self.name)
    self.overlay.select([node] if node else [])
    self.view.set_selected({self.mesh_ids[id(child)] for child,_,_ in node.walk()
                            if id(child) in self.mesh_ids} if node and self.highlight.isChecked() else set())

  def pick(self,node,toggle=False):
    if node is None:
      return
    name = self.parents.get(id(node)) if node.is_mesh else node.name
    if name not in self.nodes:
      self.status.setText('Choose a uniquely named, non-root transform.')
      return
    self.select(name)
    if self.setup and self.setup.isVisible():
      self.setup.picked(name)

  def parent_track(self):
    self.select(self.parents.get(id(self.nodes.get(self.name)),''))

  def select(self,name):
    self.stop()
    self.name = name
    if name in self.nodes:
      self.node.setCurrentText(name)
    else:
      self.node.setCurrentIndex(-1)
    self.parent_button.setEnabled(self.parents.get(id(self.nodes.get(name))) in self.nodes)
    self.paint_selection()
    self.ruler.reveal(name)
    self.sync_fields()
    self.ruler.viewport().update()

  def sync_fields(self):
    line = self.timeline.tracks.get(self.name)
    known = self.name in self.nodes
    frozen = self.name in self.timeline.baked
    self.add_button.setVisible(not frozen)
    self.edit_button.setVisible(frozen)
    self.add_button.setEnabled(known and not line and not frozen)
    self.edit_button.setEnabled(known and frozen)
    self.remove_button.setEnabled(bool(frozen or line))
    self.start.setEnabled(bool(line))
    self.finish.setEnabled(bool(line and len(line.keys)>1))
    self.key_button.setEnabled(bool(line))
    self.delete_button.setEnabled(bool(line and self.frame in line.keys and len(line.keys)>1))
    self.copy_button.setEnabled(bool(line))
    self.paste_button.setEnabled(bool(line and self.clipboard))
    self.curve.setEnabled(bool(line))
    self.reset.setEnabled(bool(line))
    current = line.at(self.frame) if line else tl.Key()
    with C.QSignalBlocker(self.start):
      self.start.setValue(min(line.keys) if line else 0)
    with C.QSignalBlocker(self.finish):
      self.finish.setValue(max(line.keys) if line else self.timeline.end)
    for b,v in zip(self.fields,(*current.values,*(line.pivot if line else (0.,0.,0.)))):
      b.setEnabled(bool(line))
      with C.QSignalBlocker(b):
        b.setValue(v)
    self.curve.setCurrentText(current.curve)
    self.key_button.setText('◆  Keyed' if line and self.frame in line.keys else '◇  Set key')

  def seek(self,frame):
    self.frame = max(0,min(self.timeline.end,int(frame)))
    with C.QSignalBlocker(self.frame_box):
      self.frame_box.setRange(0,self.timeline.end)
      self.frame_box.setValue(self.frame)
    self.position.setText(f'{self.frame/self.timeline.fps:.2f} / {self.timeline.duration:.2f} s')
    self.ruler.follow()
    self.sync_fields()
    try:
      clip = self.timeline.clip(self.nodes,self.frame)
      pose = motion.pose(self.model,clip,0)
      restore = {i:self.original[i] for i in self.last_pose if i not in pose}
      self.last_pose = pose
      self.overlay.pose([(clip,0)])
      if restore or pose:
        self.view.pose_meshes(restore|pose)
    except ValueError as exc:
      self.stop()
      self.status.setText(str(exc))

  def next_key(self,direction):
    self.stop()
    line = self.timeline.tracks.get(self.name)
    frames = list(line.keys) if line else [i for t in self.timeline.tracks.values() for i in t.keys]
    self.seek(min((i for i in frames if i>self.frame),default=self.timeline.end) if direction>0 else
              max((i for i in frames if i<self.frame),default=0))

  def play(self):
    if self.timer.isActive():
      self.stop()
    else:
      self.play_direction(1)

  def stop(self):
    self.timer.stop()
    self.play_button.setText('▶  Play')

  def play_direction(self,direction):
    if direction>0 and self.frame==self.timeline.end:
      self.seek(0)
    elif direction<0 and self.frame==0:
      self.seek(self.timeline.end)
    self.play_button.setText('Ⅱ  Pause')
    self.base_frame = self.frame
    self.direction = direction
    self.clock.start()
    self.timer.start(max(5,round(1000/self.timeline.fps)))

  def tick(self):
    step = round(self.clock.elapsed()*self.timeline.fps/1000)
    frame = self.base_frame+self.direction*step
    if self.loop.isChecked():
      frame %= self.timeline.end+1
    elif (self.direction>0 and frame>=self.timeline.end) or (self.direction<0 and frame<=0):
      self.stop()
    if frame!=self.frame:
      self.seek(frame)

  def snapshot(self):
    t = self.timeline
    # Keys and baked arrays are immutable. Undo copies timing and track maps only.
    tracks = {name:tl.Track(dict(line.keys),line.pivot) for name,line in t.tracks.items()}
    return self.revision,tl.Timeline(t.end,t.fps,tracks,dict(t.baked)),self.trigger,self.name,self.frame

  def checkpoint(self):
    self.stop()
    self.undo_stack.append(self.snapshot())
    while len(self.undo_stack)>60 or sum(len(t.keys) for s in self.undo_stack for t in s[1].tracks.values())>750000:
      self.undo_stack.pop(0)
    self.redo_stack.clear()
    self.serial += 1
    self.revision = self.serial
    self.update_actions()

  def undo(self):
    self.restore(self.undo_stack,self.redo_stack)

  def redo(self):
    self.restore(self.redo_stack,self.undo_stack)

  def restore(self,source,dest):
    if not source:
      return
    self.stop()
    dest.append(self.snapshot())
    self.revision,self.timeline,self.trigger,self.name,self.frame = source.pop()
    self.refresh()
    self.status.setText('Restored timeline edits.')

  def update_actions(self):
    self.undo_button.setEnabled(bool(self.undo_stack))
    self.redo_button.setEnabled(bool(self.redo_stack))
    self.save_button.setEnabled(bool(self.folder and self.timeline.names()))
    self.save_as.setEnabled(self.save_button.isEnabled())
    self.setWindowTitle('Motion Studio   ·   '+self.path+(' *' if self.revision!=self.saved_revision else ''))

  def refresh(self):
    self.updating = True
    try:
      self.end.setValue(self.timeline.end)
      self.fps.setValue(self.timeline.fps)
      self.input.setCurrentIndex(list(io.INPUTS).index(self.trigger.key)+1 if self.trigger else 0)
      self.mode.setCurrentText(self.trigger.mode if self.trigger else 'Trigger')
      self.inverse.setChecked(bool(self.trigger and self.trigger.invert))
      self.range_controls()
      self.low.setValue(self.trigger.low if self.trigger else 0.)
      self.high.setValue(self.trigger.high if self.trigger else 1.)
    finally:
      self.updating = False
    self.update_actions()
    self.ruler.refresh()
    self.select(self.name)
    self.seek(self.frame)

  def set_end(self,value):
    if self.updating:
      return
    if value<self.timeline.last_key():
      with C.QSignalBlocker(self.end):
        self.end.setValue(self.timeline.end)
      self.status.setText('Move or remove the last keys before trimming the clip.')
      return
    self.checkpoint()
    self.timeline.end = value
    self.refresh()

  def set_fps(self,value):
    if not self.updating:
      self.checkpoint()
      self.timeline.fps = value
      self.refresh()

  def add_track(self):
    if self.name not in self.nodes or self.name in self.timeline.names():
      return
    self.checkpoint()
    self.timeline.tracks[self.name] = tl.Track()
    self.refresh()
    self.status.setText('Rest key at frame 0. Seek to a new frame and edit Move, Rotate or Scale.')

  def convert(self):
    if self.name not in self.nodes or self.name not in self.timeline.baked:
      return
    try:
      line = tl.Track.from_matrices(self.nodes[self.name],self.timeline.baked[self.name])
    except ValueError as exc:
      self.status.setText(str(exc))
      return
    self.checkpoint()
    self.timeline.tracks[self.name] = line
    del self.timeline.baked[self.name]
    self.refresh()
    self.status.setText('Converted the selected baked track. Each original frame has a key.')

  def remove_track(self):
    if self.name not in self.timeline.names():
      return
    self.checkpoint()
    self.timeline.tracks.pop(self.name,None)
    self.timeline.baked.pop(self.name,None)
    self.refresh()
    self.status.setText('Removed this track from the draft. Undo restores it.')

  def edit_value(self,index,value):
    line = self.timeline.tracks.get(self.name)
    if not line or self.updating:
      return
    old = line.at(self.frame)
    if 9<=index<=11:
      self.checkpoint()
      pivot = list(line.pivot)
      pivot[index-9] = value
      line.pivot = tuple(pivot)
      self.seek(self.frame)
      return
    values = list(old.values)
    if index<9:
      values[index] = value
    self.put_key(tl.Key(tuple(values),value if index==12 else old.curve))

  def put_key(self,key):
    line = self.timeline.tracks.get(self.name)
    if not line or line.keys.get(self.frame)==key:
      return
    self.checkpoint()
    line.keys[self.frame] = key
    self.seek(self.frame)
    self.status.setText(f'{self.name}   ·   frame {self.frame}   ·   {key.curve}')

  def insert_key(self):
    line = self.timeline.tracks.get(self.name)
    if line:
      self.put_key(line.at(self.frame))

  def copy_key(self):
    line = self.timeline.tracks.get(self.name)
    if line:
      self.clipboard = line.at(self.frame)
      self.paste_button.setEnabled(True)
      self.status.setText(f'Copied the pose at frame {self.frame}.')

  def paste_key(self):
    if self.clipboard:
      self.put_key(self.clipboard)

  def reset_key(self):
    self.put_key(tl.Key())

  def remove_key(self):
    line = self.timeline.tracks.get(self.name)
    if line and self.frame in line.keys and len(line.keys)>1:
      self.checkpoint()
      del line.keys[self.frame]
      self.seek(self.frame)
      self.status.setText(f'Removed key at frame {self.frame}.')

  def shift(self,value):
    line = self.timeline.tracks.get(self.name)
    if line:
      self.move(self.name,'track',min(line.keys),value)

  def retime(self,value):
    line = self.timeline.tracks.get(self.name)
    if not line:
      return
    proposed = tl.Track(dict(line.keys),line.pivot)
    try:
      proposed.retime(value)
    except ValueError as exc:
      self.status.setText(str(exc))
      self.sync_fields()
      return
    self.checkpoint()
    self.timeline.tracks[self.name] = proposed
    self.timeline.end = max(self.timeline.end,value)
    self.frame = value
    self.refresh()

  def move(self,name,mode,source,dest):
    line = self.timeline.tracks[name]
    proposed = tl.Track(dict(line.keys),line.pivot)
    try:
      if mode=='track':
        proposed.shift(dest-source)
      else:
        proposed.move(source,dest,mode=='copy')
    except ValueError as exc:
      self.status.setText(str(exc))
      self.sync_fields()
      return
    self.checkpoint()
    self.timeline.tracks[name] = proposed
    self.timeline.end = max(self.timeline.end,max(proposed.keys))
    self.frame = dest
    self.refresh()

  def open_preset(self):
    self.stop()
    if self.setup:
      self.setup.close()
      self.setup.deleteLater()
    self.setup = PresetSetup(self,self.preset.currentText())
    self.setup.adjustSize()
    self.setup.move(self.mapToGlobal(C.QPoint(max(0,self.width()-self.setup.width()-18),76)))
    self.setup.show()

  def adopt_quick_motion(self,name,axis,angle,pivot,sweep,duration):
    """Carry the unsaved quick editor's hinge into an empty timeline."""
    if self.timeline.names() or name not in self.nodes:
      return
    self.checkpoint()
    end = 60 if sweep else max(3,round(30*duration))
    values = list(tl.REST)
    values[3+'XYZ'.index(axis)] = angle
    keys = {0:tl.Key(),end//2 if sweep else end:tl.Key(tuple(values))}
    if sweep:
      keys[end] = tl.Key()
    self.timeline = tl.Timeline(end,30,{name:tl.Track(keys,tuple(pivot))})
    self.name = name
    self.refresh()
    self.status.setText('Imported the current hinge as editable keys.')

  def apply_preset(self,preset,assigned,start,end,origins=False,bind=False):
    try:
      if not 0<=start<end<=tl.MAX_FRAME:
        raise ValueError('End must be after start.')
      lines = presets.build(self.model,preset,assigned,end-start,origins)
      for line in lines.values():
        line.shift(start)
      info = presets.PRESETS[preset]
      overwrite = set(self.timeline.names()) & lines.keys()
      if overwrite and not self.confirm('Replace tracks','Replace these tracks in the draft?\n'+'\n'.join(sorted(overwrite))):
        return False
      empty = not self.timeline.names()
      warning = ''
      if empty and self.auto_name and self.folder:
        files = io.snapshot(self.folder,info.filename)
        if files['animations/'+info.filename] is None and files['animations/'+info.filename+'.acsdk.json'] is None:
          self.path,self.files = info.filename,files
          self.list_files()
        else:
          warning = f'{info.filename} already exists. This draft uses {self.path}.'
      self.checkpoint()
      self.timeline.end = end if empty else max(end,self.timeline.end)
      for name,line in lines.items():
        self.timeline.baked.pop(name,None)
        self.timeline.tracks[name] = line
      self.name = next(iter(lines))
      self.frame = start
      if bind and info.trigger and self.allow_bindings:
        if info.trigger=='SPEED':
          self.trigger = io.Trigger('SPEED','Progress',80.,140.)
        else:
          self.trigger = io.Trigger(info.trigger,'Loop' if preset=='Wipers' else 'Trigger')
      self.loop.setChecked(preset=='Wipers')
      self.refresh()
      self.status.setText(warning or f'{preset}   ·   {len(lines)} tracks   ·   check the movement before saving.')
      return True
    except (ValueError,OSError) as exc:
      self.status.setText(str(exc))
      return False

  def chosen_input(self):
    return list(io.INPUTS)[self.input.currentIndex()-1] if self.input.currentIndex()>0 else ''

  def switch_input(self):
    if self.updating:
      return
    self.updating = True
    key = self.chosen_input()
    self.mode.setCurrentText('Loop' if key=='WIPERS_MODE' else 'Trigger')
    self.inverse.setChecked(False)
    self.range_controls()
    if key:
      _,lo,hi,_ = io.INPUTS[key]
      self.low.setValue(lo)
      self.high.setValue(hi)
    self.updating = False
    self.change_binding()

  def range_controls(self):
    key = self.chosen_input()
    progress = self.mode.currentText()=='Progress'
    for control in (self.mode,self.low,self.inverse,self.sim):
      control.setEnabled(bool(key))
    self.high.setEnabled(bool(key and progress))
    self.threshold.setText('From' if progress else 'Below' if self.inverse.isChecked() else 'Above')
    self.to.setEnabled(bool(key and progress))
    maximum = {'SPEED':1500,'RPM':100000,'WIPERS_MODE':10}.get(key,1)
    for box in (self.low,self.high):
      with C.QSignalBlocker(box):
        box.setDecimals(2 if key in ('RPM','SPEED') else 3)
        box.setRange(0,maximum)
        box.setSuffix(io.INPUTS[key][3] if key else '')
        box.setSingleStep({'SPEED':5,'RPM':100,'WIPERS_MODE':1}.get(key,.05))
    if not key:
      self.value.setText('—')
      self.bind_info.setText('Keep the current ext_config.ini unchanged.' if self.allow_bindings
                             else 'Save or undo the CSP tab edits before editing bindings.')
    else:
      if progress:
        self.bind_info.setText('Map the input range to the animation. Test by dragging the slider.')
      else:
        self.bind_info.setText('Cross the threshold to '+('loop' if self.mode.currentText()=='Loop' else 'play')+
                               ' the clip. Test with the slider.')
      self.value.setText(f'{self.sim_value():.2f}'+io.INPUTS[key][3])

  def change_binding(self):
    if self.updating:
      return
    key = self.chosen_input()
    new = io.Trigger(key,self.mode.currentText(),self.low.value(),self.high.value(),
                     self.inverse.isChecked()) if key else None
    if new!=self.trigger:
      self.checkpoint()
      self.trigger = new
    self.range_controls()
    if new:
      try:
        new.validate()
      except ValueError as exc:
        self.bind_info.setText(str(exc))

  def sim_value(self):
    key = self.chosen_input()
    if key=='WIPERS_MODE':
      return round(self.sim.value()/100)
    if key.startswith('EXTRA_'):
      return float(self.sim.value()>=500)
    maximum = max({'SPEED':240.,'RPM':9000.}.get(key,1.),
                  1.15*max(self.high.value(),self.low.value()) if key in ('SPEED','RPM') else 1.)
    return maximum*self.sim.value()/1000

  def simulate(self):
    if not self.trigger or self.updating:
      return
    value = self.sim_value()
    try:
      amount = self.trigger.fraction(value)
    except ValueError as exc:
      self.status.setText(str(exc))
      return
    self.value.setText(f'{value:.2f}'+io.INPUTS[self.trigger.key][3])
    if self.trigger.mode=='Progress':
      self.stop()
      self.seek(round(amount*self.timeline.end))
    elif self.trigger.mode=='Loop':
      self.loop.setChecked(True)
      if amount and not self.timer.isActive():
        self.play_direction(1)
      elif not amount:
        self.stop()
        self.seek(0)
    else:
      self.loop.setChecked(False)
      if amount and self.frame<self.timeline.end:
        self.play_direction(1)
      elif not amount and self.frame>0:
        self.play_direction(-1)
      else:
        self.stop()

  def confirm(self,title,message):
    return W.QMessageBox.question(self,title,message,W.QMessageBox.Yes|W.QMessageBox.No,
                                  W.QMessageBox.No)==W.QMessageBox.Yes

  def discard(self):
    return self.revision==self.saved_revision or self.confirm('Unsaved timeline','Discard unsaved timeline edits?')

  def reject(self):
    self.stop()
    if self.discard():
      if self.setup:
        self.setup.close()
      super().reject()

  def available_name(self):
    names = {p.name.casefold() for p in (self.folder/'animations').glob('*')} if self.folder else set()
    i = 1
    while f'motion_{i:02}.ksanim' in names or f'motion_{i:02}.ksanim.acsdk.json' in names:
      i += 1
    return f'motion_{i:02}.ksanim'

  def list_files(self):
    choices = [self.path]
    if self.folder:
      choices.extend(p.name for p in sorted((self.folder/'animations').glob('*.ksanim'))
                     if p.name.lower() not in ('steer.ksanim',self.path.lower()))
    with C.QSignalBlocker(self.file):
      self.file.clear()
      self.file.addItems(choices)

  def new(self):
    name,ok = W.QInputDialog.getText(self,'New clip','Animation filename',text=self.available_name())
    if ok:
      self.load(name,new=True)

  def load(self,name,new=False):
    self.stop()
    self.file.setCurrentText(self.path)
    if self.path and not self.discard():
      return False
    try:
      name = io.filename(name.strip())
      files = io.snapshot(self.folder,name) if self.folder else {}
      base = 'animations/'+name
      raw = files.get(base)
      meta = files.get(base+'.acsdk.json')
      config = effects.decode(files.get(io.CONFIG))[0]
      if new and (raw is not None or meta is not None):
        raise ValueError('Clip already exists. Open it from the list or choose another name.')
      if raw is not None:
        timeline,message = tl.Timeline.read(raw,meta,self.nodes)
      else:
        timeline = tl.Timeline()
        message = 'Pick a part or an axis, then add a track. Drag keys to move. Shift + drag offsets a track.'
      timing = extra_animation.timing(config,name)
      if timing and raw and not meta:
        timeline.fps = max(1,min(120,round(timeline.end/timing[0])))
      existing = None
      try:
        existing = io.read_binding(config,name) if self.allow_bindings else None
        trigger = existing
        if self.allow_bindings and not trigger and name.lower() in extra_animation.SLOTS and not raw:
          trigger = io.Trigger(extra_animation.SLOTS[name.lower()])
      except ValueError as exc:
        trigger = None
        message = str(exc)
      if self.setup:
        self.setup.close()
      self.path,self.files = name,files
      self.auto_name = not new and raw is None and name==self.available_name()
      self.timeline,self.trigger,self.frame = timeline,trigger,0
      self.original_baked = dict(timeline.baked)
      self.original_binding = (name,existing,timeline.end,timeline.fps)
      self.name = (self.name if self.name in timeline.names() or not timeline.names() else timeline.names()[0])
      self.loop.setChecked(timing[1] if timing else 'wiper' in name.lower())
      self.undo_stack.clear()
      self.redo_stack.clear()
      self.revision = self.saved_revision = self.serial
      self.list_files()
      self.refresh()
      self.status.setText(message if self.folder else 'Preview only. Save the car folder to write a clip.')
      return True
    except (ValueError,OSError,RuntimeError) as exc:
      self.status.setText(str(exc))
      return False

  def save_copy(self):
    name,ok = W.QInputDialog.getText(self,'Save as','New animation filename',text=self.available_name())
    if ok:
      self.save(name.strip())

  def save(self,name=None):
    self.stop()
    if not self.folder:
      self.status.setText('Save the car folder first.')
      return False
    try:
      target = self.path if name is None or name is False else io.filename(name)
      files = self.files
      if target.casefold()!=self.path.casefold():
        files = io.snapshot(self.folder,target)
        if any(data is not None for path,data in files.items() if path!=io.CONFIG):
          raise ValueError('This clip already exists. Choose a new name or open it first.')
      else:
        target = self.path
      settings = (target,self.trigger,self.timeline.end,self.timeline.fps)
      trigger = None if not self.allow_bindings or settings==self.original_binding else self.trigger
      base = 'animations/'+target
      if target==self.path and files[base] is not None and self.revision==self.saved_revision:
        self.status.setText('Already saved.')
        return True
      if (target==self.path and files[base] is not None and not self.timeline.tracks
          and settings[2:]==self.original_binding[2:] and self.original_baked.keys()==self.timeline.baked.keys()
          and all(self.original_baked[k] is v for k,v in self.timeline.baked.items())):
        # A binding-only edit must not transcode an existing v2 clip into v1.
        raw,meta = files[base],files[base+'.acsdk.json']
      else:
        raw,meta = self.timeline.encode(self.nodes)
      changed = io.changes(target,files,raw,meta,trigger,self.timeline.duration)
      if not changed:
        self.saved_revision = self.revision
        self.update_actions()
        self.status.setText('Already saved.')
        return True
      summary = '\n'.join(changed)
      if io.CONFIG in changed:
        summary += f'\n\nCSP   ·   {self.trigger.key}   ·   {self.trigger.mode}'
        if self.trigger.key.startswith('EXTRA_'):
          from ..acdata import IniDoc
          config = IniDoc(effects.decode(files[io.CONFIG])[0])
          if any(e.key.upper()=='INPUT' and e.value.upper()==self.trigger.key and
                 e.section.upper().startswith('ANIMATION') for e in config.entries) and (
                  not extra_animation.timing(effects.decode(files[io.CONFIG])[0],target)):
            summary += '\nThis switch is already in use and may drive other animations.'
      if not self.confirm('Save animation','Write the following car files?\n\n'+summary+
                          '\n\nExisting files get backups. Timeline undo affects the draft only.'):
        return False
      io.write(self.folder,target,files,changed)
      self.path = target
      self.auto_name = False
      self.files = files|changed
      self.original_baked = dict(self.timeline.baked)
      self.original_binding = settings
      self.saved_files.update(changed)
      self.saved_revision = self.revision
      self.list_files()
      self.update_actions()
      self.status.setText('Saved '+target+' and editable keys. Preview the clip in F6 → Motion.')
      return True
    except (OSError,ValueError,RuntimeError) as exc:
      self.status.setText(str(exc))
      return False
