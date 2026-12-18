"""Tools sharing the current selection, model history and offline car folder."""
from pathlib import Path
import copy

import numpy as np
from PySide6 import QtCore as C, QtGui as G, QtWidgets as W
from PySide6.QtCore import Qt

from .. import carbase, effects, kn5, model_tools as models, recognition, studio_files as files, viewer
from . import history, inspector
from .panels import SearchCombo
from .save_progress import SaveProgress


def button(text,slot):
  b = W.QPushButton(text)
  b.setAutoDefault(False)
  b.clicked.connect(slot)
  return b


def note(text):
  w = W.QLabel(text)
  w.setWordWrap(True)
  w.setTextFormat(Qt.PlainText)
  w.setTextInteractionFlags(Qt.TextSelectableByMouse)
  return w


def spin(value,lo,hi,unit='',decimals=0,step=1):
  w = W.QDoubleSpinBox()
  w.setDecimals(decimals)
  w.setRange(lo,hi)
  w.setValue(value)
  w.setSingleStep(step)
  w.setSuffix(unit)
  w.setKeyboardTracking(False)
  return w


def row(*items):
  layout = W.QHBoxLayout()
  for w in items:
    if w is None:
      layout.addStretch()
    elif isinstance(w,str):
      layout.addWidget(W.QLabel(w))
    else:
      layout.addWidget(w)
  return layout


def work(owner,label,fn,*args,**kwargs):
  progress = SaveProgress(owner,label,caption='Working')
  try:
    progress.show()
    return progress.run(label,fn,*args,**kwargs)
  finally:
    progress.finish()


def swap_model(editor,model,label,extra=()):
  delta = [(None,'model',editor.model,model),*extra]
  editor._restore_edit(delta,True)
  editor.undo_stack.push(history.Edit(label,delta,editor._restore_edit))
  editor.showroom.reload()


def require_saved(editor):
  if not editor.car or not editor.car.saved:
    raise ValueError('Use File → Save car mod as… first.')
  return Path(editor.car.work_dir)


def guard_data(e,paths):
  if (e.data_window and e.data_window.dirty) or (e.wheel_window and e.wheel_window.dirty):
    raise ValueError('Save or discard the pending Car data and wheel edits first.')
  if e._pending_lamps():
    raise ValueError('Save the pending light edits first.')
  if any(k.casefold().startswith('data/') for k in paths) and (require_saved(e)/'data.acd').exists():
    raise ValueError('Unpack data.acd before modifying physics files.')


class Tool(W.QDialog):
  def __init__(self,editor,title,wide=False):
    super().__init__(editor)
    self.editor = editor
    self.model = editor.model
    self.setWindowTitle(title)
    self.resize(1240 if wide else 650,755 if wide else 500)
    root = W.QVBoxLayout(self)
    root.setContentsMargins(15,15,15,14)
    root.setSpacing(10)
    self.main = W.QHBoxLayout()
    root.addLayout(self.main,1)
    self.panel = W.QVBoxLayout()
    self.panel.setSpacing(9)
    self.main.addLayout(self.panel)
    self.status = note('')
    root.addWidget(self.status)
    self.apply = button('Apply',self.execute)
    root.addLayout(row(None,button('Close',self.reject),self.apply))

  def with_view(self,view=None):
    v = self.view = view or viewer.ModelView()
    v.setMinimumSize(415,325)
    v.yaw,v.pitch = self.editor.view.yaw,self.editor.view.pitch
    self.main.insertWidget(0,v,1)
    return v

  def message(self,msg):
    self.editor.statusBar().showMessage(msg,12000)
    self.accept()

  def execute(self):
    try:
      if self.model is not self.editor.model:
        raise ValueError('The model changed. Reopen this tool.')
      self.run()
    except Exception as exc:
      self.status.setText(str(exc) or type(exc).__name__)

  def write(self,changes,expected):
    e = self.editor
    guard_data(e,changes)
    folder = require_saved(e)
    preview = '\n'.join(changes)
    if W.QMessageBox.question(self,self.windowTitle(),
          f'Write these files in {folder.name}?\n\n{preview}\n\nExisting files will be backed up.',
          W.QMessageBox.Yes|W.QMessageBox.No,W.QMessageBox.No)!=W.QMessageBox.Yes:
      return False
    backup = work(self,'Writing car files',files.commit,folder,changes,expected)
    self.reload()
    self.message('Saved. Backup in '+str(backup) if backup else 'Saved to '+str(folder))
    return True

  def reload(self):
    e = self.editor
    e.showroom.reload()
    if e.data_window is not None and e.data_window.isVisible():
      e.data_window.reload_clean_files()
    e._physics_changed()


class Parts(Tool):
  def __init__(self,e,source,path,*,library=False):
    super().__init__(e,'Import parts · '+Path(path).name,True)
    self.path = path
    self.donor = source
    self.with_view()
    self.panel.addWidget(note('Click parts on the donor or select groups below. Ctrl+click adds parts.'))
    search = W.QLineEdit()
    search.setPlaceholderText('Find donor part')
    search.setClearButtonEnabled(True)
    self.panel.addWidget(search)
    self.tree = W.QTreeWidget()
    self.tree.setHeaderLabels(['Part','Type'])
    self.tree.setSelectionMode(W.QAbstractItemView.ExtendedSelection)
    self.tree.setColumnWidth(0,250)
    self.tree.setMinimumWidth(365)
    self.panel.addWidget(self.tree,1)
    self.nodes,self.items = [],{}
    def add(n,parent):
      it = W.QTreeWidgetItem(parent,[n.name,'Mesh' if n.is_mesh else 'Group'])
      it.setData(0,Qt.UserRole,len(self.nodes))
      self.nodes.append(n)
      self.items[id(n)] = it
      for child in n.children:
        add(child,it)
    add(source.root,self.tree)
    self.tree.expandToDepth(1)
    search.textChanged.connect(self.filter)
    self.target = SearchCombo()
    self.target.setMinimumWidth(0)
    self.target.setSizePolicy(W.QSizePolicy.Ignored,W.QSizePolicy.Fixed)
    self.targets = [n for n,_,_ in e.model.root.walk() if n is not e.model.root]
    for n in self.targets:
      self.target.addItem(('Mesh  ' if n.is_mesh else 'Group  ')+n.name)
    selected = {id(n) for n in e._selected_nodes()}
    self.target.setCurrentIndex(next((i for i,n in enumerate(self.targets) if id(n) in selected),-1))
    self.mode = W.QComboBox()
    self.mode.addItems(['Add to root','Attach to target','Replace target geometry'])
    self.mode.setCurrentIndex(1 if self.target.currentIndex()>=0 else 0)
    form = W.QFormLayout()
    form.addRow('Action',self.mode)
    form.addRow('Target',self.target)
    self.panel.addLayout(form)
    self.fit = W.QCheckBox('Match longest side')
    self.center = W.QCheckBox('Center on target')
    self.center.setChecked(True)
    self.panel.addLayout(row(self.center,self.fit))
    self.shift = [spin(0,-100,100,'',3,.01) for _ in range(3)]
    self.angles = [spin(0,-360,360,'°',1,5) for _ in range(3)]
    self.scale = spin(1,.0001,1000,' ×',4,.05)
    self.panel.addWidget(note('Offset in metres · X / Y / Z'))
    self.panel.addLayout(row(*self.shift))
    self.panel.addWidget(note('Rotation · X / Y / Z'))
    self.panel.addLayout(row(*self.angles))
    self.panel.addLayout(row('Scale',self.scale))
    self.preview = W.QCheckBox('Preview on current car')
    preview_row = row(self.preview,button('Fit',self.view.frame))
    if not library:
      preview_row.addWidget(button('Save to library…',self.catalogue))
    self.panel.addLayout(preview_row)
    self.view.mesh_clicked.connect(self.pick)
    self.tree.itemSelectionChanged.connect(self.select)
    self.timer = C.QTimer(self,singleShot=True,interval=180)
    self.timer.timeout.connect(self.refresh)
    for s in [*self.shift,*self.angles,self.scale]:
      s.valueChanged.connect(self.changed)
    for box in (self.mode,self.target):
      box.currentIndexChanged.connect(self.changed)
    for b in (self.fit,self.center):
      b.toggled.connect(self.changed)
    self.preview.toggled.connect(self.refresh)
    self.apply.setText('Import parts')
    if library:
      with C.QSignalBlocker(self.tree):
        for n in self.donor.root.children:
          self.items[id(n)].setSelected(True)
      self.preview.setChecked(True)
    else:
      self.refresh()
    self.changed()
    if library:
      self.timer.stop()

  def catalogue(self):
    from .part_library import capture
    if capture(self.editor,self.donor,self.chosen(),self.path):
      self.status.setText('Saved. Use Studio → Parts library to reuse this selection.')

  def filter(self,text):
    def show(it):
      children = [show(it.child(j)) for j in range(it.childCount())]
      match = text.lower() in it.text(0).lower() or any(children)
      it.setHidden(not match)
      if text and match:
        it.setExpanded(True)
      return match
    show(self.tree.topLevelItem(0))

  def chosen(self):
    return [self.nodes[it.data(0,Qt.UserRole)] for it in self.tree.selectedItems()]

  def pick(self,n,toggle):
    if not n:
      return
    if self.preview.isChecked():
      i = self.preview_ids.get(id(n),-1)
      if i>=0:
        self.target.setCurrentIndex(i)
        if self.mode.currentIndex()==0:
          self.mode.setCurrentIndex(1)
      return
    it = self.items.get(id(n))
    if not it:
      return
    if not toggle:
      self.tree.clearSelection()
    it.setSelected(not it.isSelected())
    self.tree.scrollToItem(it)

  def select(self):
    if self.preview.isChecked():
      self.changed()
      return
    ids = {id(c) for n in self.chosen() for c,_,_ in n.walk()}
    self.view.set_selected({i for i,n in enumerate(self.view.scene.mesh_nodes) if id(n) in ids})
    self.status.setText(f'{len(self.chosen())} selected · imported materials and textures keep separate names on conflicts.')

  def changed(self):
    for w in (self.target,self.center,self.fit):
      w.setEnabled(self.mode.currentIndex()!=0)
    if self.preview.isChecked():
      self.timer.start()

  def attach(self,model):
    i = self.target.currentIndex()
    return models.attach(model,self.donor,self.chosen(),self.targets[i] if i>=0 else None,
                         ('Add','Attach','Replace')[self.mode.currentIndex()],
                         [s.value() for s in self.shift],[s.value() for s in self.angles],
                         self.scale.value(),self.fit.isChecked(),self.center.isChecked())

  def refresh(self):
    self.timer.stop()
    self.preview_ids = {}
    try:
      model = self.donor
      if self.preview.isChecked():
        # Copy the model for the preview. Resolve the same target by tree order.
        model = copy.deepcopy(self.model)
        targets = self.targets
        self.targets = [n for n,_,_ in model.root.walk() if n is not model.root]
        self.preview_ids = {id(n):i for i,n in enumerate(self.targets)}
        try:
          group = self.attach(model) if self.chosen() and (self.mode.currentIndex()==0 or self.target.currentIndex()>=0) else None
        finally:
          self.targets = targets
        ids = {id(n) for n,_,_ in group.walk()} if group else set()
        self.status.setText('Click the car to change target. Orange marks imported parts.' if self.chosen()
                            else 'Switch off preview and choose donor parts.')
      else:
        ids = set()
      scene = viewer.build_from_model(model)
      self.view.set_scene(scene,keep_camera=self.view.scene is not None)
      self.view.set_selected({i for i,n in enumerate(scene.mesh_nodes) if id(n) in ids})
      if not self.preview.isChecked():
        self.select()
    except Exception as exc:
      self.status.setText(str(exc))

  def run(self):
    if self.mode.currentIndex()==2 and W.QMessageBox.question(self,'Replace geometry',
        'Replace the selected target and its children? Ctrl+Z will restore them.',
        W.QMessageBox.Yes|W.QMessageBox.No,W.QMessageBox.No)!=W.QMessageBox.Yes:
      return
    group = self.attach(self.model)
    e = self.editor
    e._record('import parts')
    e._fill_materials()
    e._fill_textures()
    e._car_fixed()
    e._viewport_clicked(group)
    self.message('Parts imported. Ctrl+Z to undo. Save the KN5 to keep the new geometry.')


class Lods(Tool):
  def __init__(self,e):
    super().__init__(e,'Generate levels of detail',True)
    self.folder = require_saved(e)
    guard_data(e,['data/lods.ini'])
    self.files = [e.car.model_file]+[Path(e.car.model_file).stem+'_sdk_'+letter+'.kn5' for letter in 'BCD']
    self.expected = files.snapshot(self.folder,[*self.files,'data/lods.ini'])
    self.with_view()
    self.panel.addWidget(note('Reduce triangle counts with distance. Locked seams, small meshes and skinned parts can keep the result above the target.'))
    grid = W.QGridLayout()
    for j,title in enumerate(('Level','Target','Visible to','Triangles')):
      grid.addWidget(W.QLabel(title),0,j)
    self.panel.addLayout(grid)
    self.distance,self.ratios,self.counts = [],[],[]
    self.level = W.QComboBox()
    self.level.addItems(['LOD A · original','LOD B','LOD C','LOD D'])
    for i,(r,d) in enumerate([(100,24),(55,65),(30,155),(12,500)]):
      dist = spin(d,1,10000,' m')
      ratio = spin(r,1,100 if i==0 else 99,' %')
      ratio.setEnabled(i>0)
      count = W.QLabel('—')
      self.distance.append(dist)
      self.ratios.append(ratio)
      self.counts.append(count)
      for j,w in enumerate((W.QLabel('ABCD'[i]),ratio,dist,count)):
        grid.addWidget(w,i+1,j)
      ratio.valueChanged.connect(lambda _,k=i:self.invalidate(k))
    self.panel.addWidget(self.level)
    self.panel.addLayout(row(button('Build preview',self.preview),button('Fit',self.view.frame)))
    self.wire = W.QCheckBox('Wireframe')
    self.wire.toggled.connect(self.toggle)
    self.panel.addWidget(self.wire)
    self.panel.addStretch()
    self.panel.addWidget(note('Each LOD keeps embedded textures and materials. The three new KN5s can use about three times the size of the original on disk.'))
    self.apply.setText('Generate B / C / D')
    self.preview()

  def invalidate(self,i):
    self.counts[i].setText('—')
    self.status.setText('Target changed. Build the preview again to update the count.')

  def toggle(self,on):
    self.view.wireframe = on
    self.view.update()

  def preview(self):
    try:
      i = self.level.currentIndex()
      m = work(self,'Simplifying meshes',models.lod,self.model,self.ratios[i].value()/100) if i else self.model
      scene = viewer.build_from_model(m)
      self.view.set_scene(scene,keep_camera=self.view.scene is not None)
      self.counts[i].setText(f"{scene.stats['triangles']:,}")
      self.status.setText('Preview · '+self.files[i])
    except Exception as exc:
      self.status.setText(str(exc))

  def run(self):
    guard_data(self.editor,['data/lods.ini'])
    if self.editor.dirty or files.stamp(self.folder/self.files[0])!=self.expected[self.files[0]]:
      raise ValueError('Save the main model first, then reopen the generator.')
    distances = [int(s.value()) for s in self.distance]
    ratios = [s.value()/100 for s in self.ratios[1:]]
    if any(a>=b for a,b in zip(distances,distances[1:])) or any(a<=b for a,b in zip(ratios,ratios[1:])):
      raise ValueError('Distances must increase and percentages must decrease.')
    if W.QMessageBox.question(self,'Generate LODs',
        'Replace the LOD table in data/lods.ini and write these models with backups?\n'+'\n'.join(self.files[1:]),
        W.QMessageBox.Yes|W.QMessageBox.No,W.QMessageBox.No)!=W.QMessageBox.Yes:
      return
    counts,backup = work(self,'Building LODs B, C and D',models.build_lods,
                        self.folder,self.model,self.files,distances,ratios,self.expected)
    self.reload()
    self.message('Generated B / C / D · '+', '.join(f'{n:,}' for n in counts)+' triangles')


class HullOverlay(W.QWidget):
  def __init__(self,parent):
    super().__init__(parent)
    self.setAttribute(Qt.WA_TransparentForMouseEvents)

  def paintEvent(self,event):
    view = self.parentWidget()
    if view.points is None:
      return
    vp = view._camera()[0]
    q = np.column_stack((view.points,np.ones(24))) @ vp.T
    painter = G.QPainter(self)
    try:
      painter.setRenderHint(G.QPainter.Antialiasing)
      painter.setPen(G.QPen(G.QColor('#ff934d'),2))
      painter.setBrush(G.QColor(238,125,50,21))
      for face in q.reshape(6,4,4):
        if (face[:,3]<=0).any():
          continue
        uv = face[:,:2]/face[:,3:4]*[.5,-.5]+.5
        painter.drawPolygon(G.QPolygonF([C.QPointF(x*self.width(),y*self.height()) for x,y in uv]))
    finally:
      painter.end()


class HullView(viewer.ModelView):
  def __init__(self):
    super().__init__()
    self.points = self.key = None
    self.overlay = HullOverlay(self)

  def paintGL(self):
    super().paintGL()
    key = (self._camera()[0].tobytes(),id(self.points),self.size())
    if self.key!=key:
      self.key = key
      self.overlay.setGeometry(self.rect())
      self.overlay.update()


class Collider(Tool):
  def __init__(self,e):
    super().__init__(e,'Collision hull · collider.kn5',True)
    self.folder = require_saved(e)
    self.expected = files.snapshot(self.folder,['collider.kn5','data/colliders.ini'])
    self.with_view(HullView())
    self.view.set_scene(viewer.build_from_model(e.model))
    self.center,self.size = [],[]
    self.panel.addWidget(note('Fit a collision hull automatically or adjust its position and dimensions in metres.'))
    form = W.QFormLayout()
    self.panel.addLayout(form)
    for title,group in [('Center',self.center),('Size',self.size)]:
      for axis in 'XYZ':
        s = spin(0 if title=='Center' else 1,-100 if title=='Center' else .01,100,' m',3,.01)
        group.append(s)
        form.addRow(title+' '+axis,s)
        s.valueChanged.connect(self.refresh)
    self.taper = spin(0,0,40,' %')
    self.taper.valueChanged.connect(self.refresh)
    form.addRow('Roof inset',self.taper)
    self.panel.addLayout(row(button('Fit body',self.fit),button('Load existing bounds',self.load)))
    self.plate = W.QCheckBox('Also replace data/colliders.ini floor plate')
    self.plate.setEnabled(not (self.folder/'data.acd').is_file())
    self.panel.addWidget(self.plate)
    self.panel.addStretch()
    self.panel.addWidget(note('Only the orange shape is saved. Loading an existing complex hull uses its bounding box.'))
    self.apply.setText('Save collision hull')
    self.fit()

  def set_bounds(self,lo,hi):
    for w,value in zip(self.center+self.size,[*((hi+lo)/2),*(hi-lo)]):
      with C.QSignalBlocker(w):
        w.setValue(float(value))
    self.taper.setValue(0)
    self.refresh()

  def fit(self):
    try:
      _,(lo,hi),_ = carbase.model_geometry(self.model)
    except carbase.BaseError:
      lo,hi = models.bounds(self.model.meshes())
    self.set_bounds(lo,hi)

  def load(self):
    try:
      m = kn5.read(self.folder/'collider.kn5')
      self.set_bounds(*models.bounds(m.meshes()))
      mesh = m.meshes()[0][0]
      if mesh.name=='SDK custom hull':
        p = mesh.vertices['pos']
        width = np.ptp(p[:,0])
        if width:
          self.taper.setValue((1-np.ptp(p[p[:,1]==p[:,1].max(),0])/width)*50)
    except Exception as exc:
      self.status.setText(str(exc))

  def refresh(self):
    center = np.array([s.value() for s in self.center])
    radius = np.array([s.value() for s in self.size])*.5
    self.lo,self.hi = center-radius,center+radius
    self.hull = models.collider(self.lo,self.hi,self.taper.value()/100)
    self.view.points = self.hull.meshes()[0][0].vertices['pos']
    self.view.update()
    self.status.setText('Bottom height · %.3f m    /    Width × height × length · %.3f × %.3f × %.3f m' %
                        (self.lo[1],*(radius*2)))

  def run(self):
    changes = {'collider.kn5':kn5.write(self.hull)}
    if self.plate.isChecked():
      from ..cardata import CarData
      car = CarData(self.folder).ini('car.ini')
      offset = [float(x) for x in (car.get('BASIC','GRAPHICS_OFFSET','0,0,0') if car else '0,0,0').split(',')]
      changes['data/colliders.ini'] = carbase.colliders_ini(self.lo,self.hi,offset)
    self.write(changes,self.expected)


class AutoSetup(Tool):
  def __init__(self,e):
    super().__init__(e,'Recognize parts · materials and lights',True)
    self.folder = Path(e.car.work_dir) if e.car and e.car.saved else None
    paths = ['data/lights.ini','extension/ext_config.ini']
    self.packed = not self.folder or (self.folder/'data.acd').exists()
    self.before = {k:effects.read(files.local(self.folder,k)) if self.folder else None for k in paths}
    self.expected = files.snapshot(self.folder,paths) if self.folder else {}
    self.rows = recognition.analyse(self.model,*(effects.decode(x)[0] for x in self.before.values()),self.packed)
    self.lookup = {id(r.node):i for i,r in enumerate(self.rows)}
    self.assignments = [[r.profile for r in self.rows],[r.light if not r.locked and r.light else 'Keep' for r in self.rows]]
    self.checked = [[v!='Keep' for v in group] for group in self.assignments]
    self.with_view()
    self.view.set_scene(viewer.build_from_model(self.model))
    pane = self.panel
    self.tabs = W.QTabBar()
    self.tabs.addTab('Parts and materials')
    self.tabs.addTab('Lights')
    pane.addWidget(self.tabs)
    self.message_label = note('')
    pane.addWidget(self.message_label)
    self.find = W.QLineEdit()
    self.find.setClearButtonEnabled(True)
    self.find.setPlaceholderText('Find a mesh, part or material')
    self.only = W.QCheckBox('Suggestions only')
    pane.addLayout(row(self.find,self.only))
    self.table = W.QTreeWidget()
    self.table.setHeaderLabels(['Mesh','Part','Profile'])
    self.table.setRootIsDecorated(False)
    self.table.setMinimumWidth(495)
    self.table.setSelectionMode(W.QAbstractItemView.ExtendedSelection)
    self.table.setColumnWidth(0,172)
    self.table.setColumnWidth(1,128)
    pane.addWidget(self.table,1)
    for i,r in enumerate(self.rows):
      item = W.QTreeWidgetItem([r.node.name,r.part,''])
      item.setData(0,Qt.UserRole,i)
      item.setToolTip(0,self.view.scene.mesh_names[i]+'\n'+r.material)
      self.table.addTopLevelItem(item)
    self.choice = W.QComboBox()
    pane.addLayout(row(self.choice,button('Assign to selected',self.assign)))
    pane.addLayout(row(button('Check visible',lambda:self.mark(True)),
                       button('Clear visible',lambda:self.mark(False)),
                       button('Select in editor',self.reveal)))
    self.detail = note('Click a part or choose it in the list.')
    pane.addWidget(self.detail)
    self.tabs.currentChanged.connect(self.mode)
    self.table.itemChanged.connect(self.changed)
    self.table.itemSelectionChanged.connect(self.select)
    self.find.textChanged.connect(self.filter)
    self.only.toggled.connect(self.filter)
    self.view.mesh_clicked.connect(self.pick)
    self.mode()
    for n in self.editor._selected_nodes():
      if id(n) in self.lookup:
        self.pick(n)
        break

  def mode(self):
    tab = self.tabs.currentIndex()
    self.table.headerItem().setText(2,'Light function' if tab else 'Profile')
    self.message_label.setText(('Review names before writing. Current bindings are protected. '
       'Indicators and high beams use CSP.' if self.folder else 'Save the car folder to write light assignments.')
       if tab else 'Suggestions use part and material names. Check the rows to apply. Shared materials are split where needed.')
    self.choice.clear()
    self.choice.addItems(['Keep',*recognition.COLORS] if tab else recognition.CHOICES)
    self.apply.setText('Save checked lights' if tab else 'Apply checked materials')
    with C.QSignalBlocker(self.table):
      for i,r in enumerate(self.rows):
        it = self.table.topLevelItem(i)
        value = self.assignments[tab][i]
        enabled = not (tab and r.locked) and value!='Keep'
        it.setText(2,(r.locked if tab and r.locked else value))
        it.setForeground(2,G.QColor('#f6b17e' if enabled else '#94a1ab'))
        if enabled:
          it.setFlags(it.flags()|Qt.ItemIsUserCheckable)
          it.setCheckState(0,Qt.Checked if self.checked[tab][i] else Qt.Unchecked)
        else:
          it.setFlags(it.flags()&~Qt.ItemIsUserCheckable)
          it.setData(0,Qt.CheckStateRole,None)
    self.filter()
    self.summary()
    self.select()

  def filter(self):
    text = self.find.text().casefold()
    tab = self.tabs.currentIndex()
    for i,r in enumerate(self.rows):
      it = self.table.topLevelItem(i)
      it.setHidden(text not in (it.toolTip(0)+' '+r.part+' '+it.text(2)).casefold() or
                   self.only.isChecked() and self.assignments[tab][i]=='Keep')

  def changed(self,it,col):
    tab = self.tabs.currentIndex()
    self.checked[tab][it.data(0,Qt.UserRole)] = it.checkState(0)==Qt.Checked
    self.summary()

  def summary(self):
    tab = self.tabs.currentIndex()
    count = sum(self.checked[tab])
    self.status.setText(f'{len(self.rows)} meshes  ·  {sum(r.part!="Other" for r in self.rows)} recognized  ·  '
                        f'{count} checked across all filters')
    self.apply.setEnabled(bool(count and (not tab or self.folder)))

  def assign(self):
    tab = self.tabs.currentIndex()
    for i in self.chosen():
      if tab and self.rows[i].locked:
        continue
      self.assignments[tab][i] = self.choice.currentText()
      self.checked[tab][i] = self.choice.currentIndex()!=0
    self.mode()

  def mark(self,on):
    tab = self.tabs.currentIndex()
    for i,value in enumerate(self.assignments[tab]):
      if not self.table.topLevelItem(i).isHidden():
        self.checked[tab][i] = on and value!='Keep'
    self.mode()

  def pick(self,n,toggle=False):
    if n is None:
      return
    it = self.table.topLevelItem(self.lookup[id(n)])
    if it.isHidden():
      self.find.clear()
      self.only.setChecked(False)
    if not toggle:
      self.table.clearSelection()
    it.setSelected(not it.isSelected())
    self.table.scrollToItem(it)

  def chosen(self):
    return [it.data(0,Qt.UserRole) for it in self.table.selectedItems() if not it.isHidden()]

  def select(self):
    ids = self.chosen()
    self.view.set_selected(ids)
    if ids:
      r = self.rows[ids[0]]
      self.detail.setText(f'{len(ids)} selected · {r.node.name} · {r.material}')
    else:
      self.detail.setText('Click a part or choose it in the list.')
    lights = {}
    if self.tabs.currentIndex():
      for i in ids:
        kind = self.assignments[1][i]
        if kind!='Keep':
          lights[self.rows[i].node.name] = recognition.COLORS[kind]
    self.view.set_lamps(lights)

  def reveal(self):
    if self.chosen():
      self.editor._viewport_clicked(self.rows[self.chosen()[0]].node)
      self.accept()

  def run(self):
    tab = self.tabs.currentIndex()
    rows = [(self.rows[i].node,self.assignments[tab][i]) for i,on in enumerate(self.checked[tab]) if on]
    if tab:
      changes = recognition.light_files(self.before,[(n.name,k) for n,k in rows],self.packed)
      if not changes:
        raise ValueError('No new light assignments.')
      self.write(changes,self.expected)
    else:
      inspector.change(self.editor,'automatic material assignment',lambda:recognition.assign(self.model,rows))
      self.message(f'Applied profiles to {len(rows)} meshes. Ctrl+Z undoes the batch.')
