"""Visual editor for AC data/mirrors.ini."""
import math
from pathlib import Path
import re

import numpy as np
from PySide6 import QtCore as C, QtGui as G, QtWidgets as W
from PySide6.QtCore import Qt

from .. import effects, mirrors, studio_files as files, viewer
from .mirror_view import MirrorView
from .panels import SearchCombo, _title, _muted
from .production import Tool, button, row, note, require_saved
from .wheel_window import ValueRow


class MirrorEditor(Tool):
  def __init__(self,e):
    super().__init__(e,'Mirrors · Driver view',True)
    self.folder = Path(e.car.work_dir) if e.car else None
    self.original = None
    self.locked = ''
    car_ini = None
    self.bindings = mirrors.Bindings(None)
    if self.folder:
      self.expected = files.snapshot(self.folder,[mirrors.FILE])
      self.original = effects.read(files.local(self.folder,mirrors.FILE))
      car_ini = effects.read(files.local(self.folder,'data/car.ini'))
      self.bindings = mirrors.Bindings(self.original)
      if (self.folder/'data.acd').exists():
        self.locked = 'Unpack data.acd and reopen Mirrors to edit assignments.'
    if not self.folder or not e.car.saved:
      self.locked = 'Save the car mod and reopen Mirrors to save assignments.'
    elif e.dirty:
      self.locked = 'Save the model and reopen Mirrors to save assignments.'
    self.names = list(self.bindings.names)
    self.meshes = self.model.meshes()
    self.by_id = {id(n):i for i,(n,_,_) in enumerate(self.meshes)}
    self.by_name = {}
    self.surface = None
    self.current = -1
    self.driver_pose = None
    self.view = MirrorView()
    self.view.mesh_clicked.connect(self.pick)
    scene = viewer.build_from_model(self.model,skin_dir=getattr(e.view.scene,'skin_dir',None),
                                    defer_textures=True)
    if getattr(e.view.scene,'decoded',None):
      scene.decoded = e.view.scene.decoded
    else:
      viewer.decode_textures(scene,self.model,scene.skin_dir)
    self.view.set_scene(scene)
    self.eye,exact = mirrors.eyes(car_ini,scene.bounds)
    self.left = W.QVBoxLayout()
    self.main.insertLayout(0,self.left,1)
    self.left.addWidget(_title('Pick a mirror surface'))
    self.left.addWidget(_muted('Click the glass to inspect it. Drag to orbit, right-drag to pan and scroll to zoom.'))
    self.left.addWidget(self.view,1)
    project = W.QCheckBox('Show reflection on glass')
    project.setToolTip('Project the driver’s reflection onto the selected surface, even while orbiting.')
    project.setChecked(True)
    project.toggled.connect(self.view.project)
    self.left.addLayout(row(button('Fit car',self.frame),button('Close-up',self.focus),
                            button('From driver',self.driver),None,project))
    self.left.addWidget(_title('Mirror assignments'))
    self.table = W.QTreeWidget()
    self.table.setColumnCount(3)
    self.table.setHeaderLabels(['Section','Mesh','Location'])
    self.table.setRootIsDecorated(False)
    self.table.setMinimumHeight(98)
    self.table.setMaximumHeight(135)
    self.table.setColumnWidth(0,100)
    self.table.header().setStretchLastSection(False)
    self.table.header().setSectionResizeMode(1,W.QHeaderView.Stretch)
    self.table.currentItemChanged.connect(self.assigned)
    self.table.itemClicked.connect(self.assigned)
    self.left.addWidget(self.table)
    self.add = button('Add picked glass',self.append)
    self.replace = button('Replace selected',self.change)
    self.remove = button('Remove',self.delete)
    self.left.addLayout(row(self.add,self.replace,self.remove,None))
    self.panel.addWidget(_title('Reflected view'))
    self.panel.addWidget(_muted('Planar glass · Actual car geometry · Simulated road'))
    self.image = W.QLabel('Select a mesh to preview its reflection.')
    self.image.setFixedSize(400,200)
    self.image.setAlignment(Qt.AlignCenter)
    self.image.setStyleSheet('background: #191c21; border-radius: 4px;')
    self.image.setWordWrap(True)
    self.image.setTextFormat(Qt.PlainText)
    self.panel.addWidget(self.image)
    self.view.reflection.connect(self.show_image)
    self.view.failed.connect(self.image.setText)
    self.combo = SearchCombo()
    self.combo.setFixedWidth(400)
    self.combo.setPlaceholderText('Find a mesh or material')
    self.combo.setToolTip('Likely mirrors appear first. Type to filter all meshes.')
    suggestions = []
    other = []
    for i,(n,_,_) in enumerate(self.meshes):
      self.by_name.setdefault(n.name.casefold(),[]).append(i)
      material = self.model.materials[n.material].name if 0<=n.material<len(self.model.materials) else ''
      label = n.name+'  ·  '+material
      if re.search(r'mirror|spiegel|retrovis|зеркал',label,re.I):
        suggestions.append((i,self.location(i)+'  ·  '+label))
      else:
        other.append((i,label))
    suggestions.sort(key=lambda pair:({'Left':0,'Centre':1,'Right':2}.get(self.location(pair[0]),3),
                                      'glass' not in pair[1].lower()))
    for i,label in suggestions+other:
      self.combo.addItem(label,i)
    self.combo.setCurrentIndex(-1)
    self.combo.currentIndexChanged.connect(self.choose)
    self.panel.addWidget(self.combo)
    self.info = note('')
    self.info.setFixedWidth(400)
    self.panel.addWidget(self.info)
    self.panel.addWidget(_title('Preview adjustments'))
    controls = W.QFormLayout()
    self.turn = [ValueRow(-90,90,'°',step=.5) for _ in range(2)]
    self.shift = [ValueRow(-300,300,'mm',decimals=0,scale=1000,step=5) for _ in range(3)]
    for label,field in zip(('Yaw','Pitch','Eye · left','Eye · up','Eye · front'),self.turn+self.shift):
      field.set_value(0)
      controls.addRow(label,field)
      field.edited.connect(self.refresh)
    self.panel.addLayout(controls)
    self.panel.addLayout(row(button('Aim rearward',self.aim),button('Reset preview',self.reset)))
    source = 'DRIVEREYES' if exact else 'Estimated eye'
    hint = _muted(source+' · '+', '.join(f'{v:.3f}' for v in self.eye)+' m\n'
                  'Only mesh assignments are saved. Angles and eye offsets are for preview. '
                  'AC and CSP may render mirrors differently.')
    hint.setFixedWidth(400)
    self.panel.addWidget(hint)
    self.panel.addStretch()
    self.apply.setText('Save mirrors.ini')
    self.apply.setShortcut(G.QKeySequence.Save)
    self.frame()
    self.populate()
    selected = next((self.by_id[id(n)] for n in e._selected_nodes() if id(n) in self.by_id),None)
    if selected is not None:
      self.select(selected)
    elif self.current<0 and suggestions:
      self.select(suggestions[0][0])
    if self.current>=0:
      self.focus()

  def location(self,i):
    n,w,_ = self.meshes[i]
    if not len(n.vertices):
      return '?'
    x = float(n.vertices['pos'].mean(0)@w[:3,0]+w[3,0])
    return 'Left' if x>.3 else 'Right' if x<-.3 else 'Centre'

  def lookup(self,name):
    matches = self.by_name.get(name.casefold(),[])
    return matches[0] if len(matches)==1 else -1

  def populate(self,active=0):
    with C.QSignalBlocker(self.table):
      self.table.clear()
      for j,name in enumerate(self.names):
        i = self.lookup(name)
        label = self.location(i) if i>=0 else 'Missing / duplicate'
        item = W.QTreeWidgetItem(self.table,[f'MIRROR_{j}',name,label])
        item.setToolTip(1,name)
        if i<0:
          item.setForeground(2,G.QBrush(G.QColor('#ee945f')))
    if self.names:
      self.table.setCurrentItem(self.table.topLevelItem(min(active,len(self.names)-1)))
    self.buttons()

  def buttons(self):
    row_index = self.table.indexOfTopLevelItem(self.table.currentItem())
    name = self.meshes[self.current][0].name if self.current>=0 else ''
    unique = name and self.lookup(name)==self.current
    free = bool(unique and self.surface and name.casefold() not in {n.casefold() for n in self.names})
    self.add.setEnabled(free)
    self.replace.setEnabled(free and row_index>=0)
    self.remove.setEnabled(row_index>=0)
    self.apply.setEnabled(not self.locked and self.names!=self.bindings.names)
    if self.locked:
      self.status.setText(self.locked)
    elif name and not unique:
      self.status.setText('This mesh name is ambiguous. Rename duplicate meshes first.')
    elif not self.names:
      self.status.setText('No mirrors assigned. Pick glass and click Add picked glass.')
    else:
      self.status.setText(f'{len(self.names)} assigned · '+('Unsaved changes' if self.apply.isEnabled() else mirrors.FILE))

  def pick(self,node,toggle=False):
    if id(node) in self.by_id:
      self.select(self.by_id[id(node)])

  def choose(self,index):
    self.select(self.combo.itemData(index))
    self.focus()

  def assigned(self,item,previous):
    if item is not None:
      index = self.lookup(item.text(1))
      if self.current!=index:
        self.select(index)
      self.focus()

  def select(self,index):
    self.current = index
    with C.QSignalBlocker(self.combo):
      self.combo.setCurrentIndex(self.combo.findData(index))
    self.view.set_selected({index} if index>=0 else set())
    self.view.clear_preview()
    self.surface = None
    self.info.clear()
    self.image.setText('Choose an existing mesh to replace this binding.')
    for field in self.turn:
      field.set_value(0)
    if index>=0:
      n,w,path = self.meshes[index]
      self.combo.setToolTip(path)
      try:
        mirrors.check_name(n.name)
        self.surface = mirrors.Surface.fit(n,w,self.eye)
        err = self.surface.error
        self.info.setText(f'{self.location(index)} · Plane deviation {1000*err:.1f} mm'+
                          (' · Check that only glass is selected.' if err>.004 else ''))
        self.refresh()
      except ValueError as exc:
        self.image.setText(str(exc))
    self.buttons()

  def append(self):
    self.names.append(self.meshes[self.current][0].name)
    self.populate(len(self.names)-1)

  def change(self):
    j = self.table.indexOfTopLevelItem(self.table.currentItem())
    self.names[j] = self.meshes[self.current][0].name
    self.populate(j)

  def delete(self):
    j = self.table.indexOfTopLevelItem(self.table.currentItem())
    self.names.pop(j)
    self.populate(j)

  def show_image(self,image):
    pixmap = G.QPixmap.fromImage(image)
    pixmap.setDevicePixelRatio(2.)
    self.image.setPixmap(pixmap)

  def position(self):
    return self.eye+np.array([field.value() for field in self.shift])

  def refresh(self,*_):
    if not self.surface:
      return
    if self.driver_pose:
      v = self.view
      # Keep the cockpit camera at the adjusted eyes until the user orbits.
      if self.driver_pose==(v.yaw,v.pitch,v.distance,*v.target):
        self.driver()
      else:
        self.driver_pose = None
    try:
      axis = mirrors.normal(*(mirrors.angles(self.surface.axis)+[w.value() for w in self.turn]))
      projection = self.surface.projection(self.position(),axis,2.)
      self.view.preview(self.current,projection)
    except ValueError as exc:
      self.view.clear_preview()
      self.image.setText(str(exc))

  def aim(self):
    if self.surface:
      try:
        delta = self.surface.rear_angles(self.position())-mirrors.angles(self.surface.axis)
        for w,value in zip(self.turn,(delta+180)%360-180):
          w.set_value(value)
        self.refresh()
      except ValueError as exc:
        self.image.setText(str(exc))

  def reset(self):
    for w in self.turn+self.shift:
      w.set_value(0)
    self.refresh()

  def frame(self):
    self.driver_pose = None
    self.view.yaw,self.view.pitch = math.radians(148),math.radians(15)
    self.view.frame()

  def orient(self,direction,distance):
    v = self.view
    v.target = self.surface.center.copy()
    v.distance = max(float(distance),.01)
    v.yaw = math.atan2(direction[0],direction[2])
    v.pitch = math.atan2(direction[1],math.hypot(direction[0],direction[2]))
    v.update()

  def focus(self):
    self.driver_pose = None
    if self.surface:
      radius = np.max(np.linalg.norm(self.surface.points-self.surface.center,axis=1))
      self.orient(self.surface.axis,radius*4.2)

  def driver(self):
    if self.surface:
      direction = self.position()-self.surface.center
      self.orient(direction,np.linalg.norm(direction))
      v = self.view
      self.driver_pose = v.yaw,v.pitch,v.distance,*v.target

  def run(self):
    if require_saved(self.editor)!=self.folder:
      raise ValueError('The car folder changed. Reopen Mirrors.')
    if self.editor.dirty:
      raise ValueError('Save the current model before writing its mirror assignments.')
    if effects.read(files.local(self.folder,mirrors.FILE))!=self.original:
      raise ValueError('mirrors.ini changed outside this window. Reopen Mirrors.')
    for name in self.names:
      if self.lookup(name)<0:
        raise ValueError(f'Missing or duplicate mesh {name!r}. Replace or remove it first.')
    self.write({mirrors.FILE:self.bindings.render(self.names)},self.expected)
