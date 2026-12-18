"""Cockpit placement and live projected preview of digital instruments."""
from collections import Counter
import math
from pathlib import Path
import re
import numpy as np
from PySide6 import QtCore as C,QtGui as G,QtWidgets as W
from PySide6.QtCore import Qt
from .. import digital as di,viewer,studio_files as files,cardata,effects
from .production import Tool,button,guard_data,note,require_saved,row,spin,work
from .panels import SearchCombo
from .node_overlay import NodeOverlay


class TextAtlas:
  """AC fonts store a horizontal glyph strip and normalized left edges."""
  def __init__(self,root):
    self.paths = {}
    if root:
      for p in (Path(root)/'content/fonts').glob('*.txt'):
        if p.with_suffix('.png').is_file():
          self.paths[p.stem] = p
    self.cache = {}

  def bitmap(self,name):
    if name not in self.paths:
      return None
    if name not in self.cache:
      self.cache[name] = None
      try:
        p = self.paths[name]
        offsets = [float(v) for v in p.read_text(encoding='utf-8-sig').splitlines() if v.strip()]
        img = G.QImage(str(p.with_suffix('.png')))
        if img.isNull() or img.width()>32768 or img.height()>1024:
          return None
        mask = img.convertToFormat(G.QImage.Format_Grayscale8)
        mask.reinterpretAsFormat(G.QImage.Format_Alpha8)
        self.cache[name] = mask,[round(x*img.width()) for x in offsets]
      except (OSError,ValueError,OverflowError):
        return None
    return self.cache[name]

  def raster(self,font,text,color):
    bitmap = self.bitmap(font)
    glyphs = []
    if bitmap:
      image,edges = bitmap
      for c in text[:64]:
        i = ord(c)-32
        if not (0<=i<len(edges)-1 and 0<=edges[i]<edges[i+1]<=image.width()):
          glyphs.clear()
          break
        glyphs.append(C.QRect(edges[i],0,edges[i+1]-edges[i],image.height()))
    if glyphs:
      out = G.QImage(sum(r.width() for r in glyphs),image.height(),G.QImage.Format_ARGB32_Premultiplied)
      out.fill(Qt.transparent)
      p = G.QPainter(out)
      try:
        x = 0
        for rect in glyphs:
          p.drawImage(C.QPoint(x,0),image,rect)
          x += rect.width()
        p.setCompositionMode(G.QPainter.CompositionMode_SourceIn)
        p.fillRect(out.rect(),color)
      finally:
        p.end()
      return out
    fallback = G.QFont('Consolas')
    fallback.setPixelSize(62)
    fallback.setBold(True)
    out = G.QImage(max(1,G.QFontMetrics(fallback).horizontalAdvance(text)),76,G.QImage.Format_ARGB32_Premultiplied)
    out.fill(Qt.transparent)
    p = G.QPainter(out)
    try:
      p.setFont(fallback)
      p.setPen(color)
      p.drawText(out.rect(),Qt.AlignCenter,text)
    finally:
      p.end()
    return out


class Readouts(W.QWidget):
  def __init__(self,view,owner):
    super().__init__(view)
    self.setAttribute(Qt.WA_TransparentForMouseEvents)
    self.owner = owner
    self.hits = []

  def paintEvent(self,event):
    d = self.owner
    p = G.QPainter(self)
    self.hits = []
    try:
      p.setRenderHint(G.QPainter.SmoothPixmapTransform)
      vp = d.view._camera()[0]
      def project(points):
        clip = points @ vp.T
        if (clip[:,3]<.0001).any():
          return None
        return (clip[:,:2]/clip[:,3,None]*[.5,-.5]+.5)*[self.width(),self.height()]
      for item in d.cfg.items:
        if item.led or item.binding not in d.frames:
          continue
        data = item.data
        frame = d.frames[item.binding]
        size = di.num(data.get('SIZE'),.02)
        if size<=0:
          continue
        pos = np.array(di.vec(data.get('POSITION',''),(0,0,0)))
        sample = np.array([pos,pos+[-size,0,0],pos+[0,-size,0]])
        points = project(np.column_stack((sample,np.ones(3))) @ frame)
        if points is None:
          continue
        origin,x,y = points
        dx,dy = x-origin,y-origin
        if not 1<=np.linalg.norm(dy)<=self.height()*3:
          continue
        text = item.reading(d.rpm.value(),d.speed.value(),d.gear.currentText())[:64]
        if not text:
          continue
        color = di.vec(data.get('COLOR',''),(255,255,255,255))
        level = max(0,di.num(data.get('INTENSITY'),1))**.45
        rgb = G.QColor(*[min(255,max(0,int(v*level))) for v in color[:3]],int(np.clip(color[3],0,255)))
        img = d.atlas.raster(data.get('FONT',''),text,rgb)
        matrix = G.QTransform(*(dx/img.height()),*(dy/img.height()),*origin)
        align = {'CENTER':.5,'RIGHT':1.}.get(data.get('ALIGN','CENTER').upper(),0)
        rect = C.QRectF(-align*img.width(),-.5*img.height(),img.width(),img.height())
        p.setTransform(matrix)
        p.drawImage(rect,img)
        p.resetTransform()
        bounds = matrix.mapRect(rect)
        if item is d.active:
          p.setPen(G.QPen(G.QColor('#ff954f'),1,Qt.DashLine))
          p.drawRect(bounds.adjusted(-3,-3,3,3))
        self.hits.append((bounds.adjusted(-5,-5,5,5),item,np.column_stack((-dx,-dy))/size,pos))
    finally:
      p.end()


class DashView(viewer.ModelView):
  def __init__(self,owner):
    super().__init__()
    self.owner = owner
    self.overlay = Readouts(self,owner)
    self.drag = self.key = None

  def paintGL(self):
    super().paintGL()
    key = self.size(),self._camera()[0].tobytes()
    if key!=self.key:
      self.key = key
      self.overlay.setGeometry(self.rect())
      self.overlay.update()

  def mousePressEvent(self,event):
    if event.button()==Qt.LeftButton and not event.modifiers():
      for bounds,b,axes,pos in reversed(self.overlay.hits):
        if bounds.contains(event.position()) and abs(np.linalg.det(axes))>.01:
          self.owner.select(b)
          self.drag = event.position(),np.linalg.inv(axes),pos
          return
    super().mousePressEvent(event)

  def mouseMoveEvent(self,event):
    if self.drag is None:
      return super().mouseMoveEvent(event)
    start,inv,pos = self.drag
    diff = event.position()-start
    self.owner.move_item(pos[:2]+inv@[diff.x(),diff.y()])

  def mouseReleaseEvent(self,event):
    if self.drag is not None:
      self.drag = None
      return
    super().mouseReleaseEvent(event)


class DigitalDash(Tool):
  def __init__(self,e):
    super().__init__(e,'Digital dashboard  ·  Displays and shift lights',True)
    self.folder = require_saved(e)
    self.expected = files.snapshot(self.folder,[di.FILE])
    self.source = cardata.CarData(self.folder)
    if self.source.error:
      raise ValueError(self.source.error)
    self.cfg = di.Instruments(self.source.read('digital_instruments.ini'))
    self.atlas = TextAtlas(e._ac_dir())
    self.pending = {}
    self.plain_mesh = None
    self.face = di.dark_face(e.model)
    self.picked = self.active = None
    self.updating = True
    self.nodes = list(self.model.root.walk())
    self.world = {id(n):mat for n,mat,_ in self.nodes}
    self.meshes = Counter(n.name for n,_,_ in self.nodes if n.is_mesh)
    self.groups = Counter(n.name for n,_,_ in self.nodes if not n.is_mesh)
    self.frames = {n.name:m for n,m,_ in self.nodes if not n.is_mesh and self.groups[n.name]==1}
    self.view = DashView(self)
    self.view.setMinimumSize(415,280)
    self.view.environment = 'studio'
    self.view.ground = self.view.shadows = False
    self.view.set_scene(viewer.build_from_model(self.model,skin_dir=e.skin_box.currentData(),separate=True))
    self.view.mesh_clicked.connect(self.pick)
    self.handles = NodeOverlay(self.view)
    left = W.QVBoxLayout()
    self.main.insertLayout(0,left,1)
    self.axes = W.QCheckBox('Empties')
    self.axes.toggled.connect(lambda on:self.handles.configure(on,True))
    self.pick_label = W.QLabel('Pick a screen or LED in the viewport')
    self.pick_label.setSizePolicy(W.QSizePolicy.Ignored,W.QSizePolicy.Preferred)
    left.addLayout(row(self.pick_label,self.axes,button('Focus',self.focus),button('Whole car',self.view.frame)))
    left.addWidget(self.view,1)
    self.placed = button('Fit screen to picked mesh',self.place)
    left.addLayout(row(self.placed,button('Add speed + gear + RPM',self.preset),button('Add shift LED',self.add_led)))
    self.plain = W.QCheckBox('Assign a plain dark material to the picked screen')
    self.plain.setToolTip('Hide digits baked into the screen artwork. The original material and texture stay in the model.')
    self.plain.toggled.connect(self.blank_screen)
    self.captions = W.QCheckBox('Include preset labels')
    self.captions.setChecked('arial_big' in self.atlas.paths)
    self.captions.setEnabled('arial_big' in self.atlas.paths)
    left.addLayout(row(self.plain,None,self.captions))
    sim = W.QGroupBox('Live preview  ·  Drag the digits on the screen to position them')
    grid = W.QGridLayout(sim)
    left.addWidget(sim)
    def slider(label,r,maxval,value):
      w = W.QSlider(Qt.Horizontal)
      w.setRange(0,maxval)
      w.setValue(value)
      num = W.QSpinBox()
      num.setRange(0,maxval)
      num.setValue(value)
      num.setMinimumWidth(80)
      num.valueChanged.connect(w.setValue)
      w.valueChanged.connect(num.setValue)
      w.valueChanged.connect(self.preview)
      grid.addWidget(W.QLabel(label),r,0)
      grid.addWidget(w,r,1)
      grid.addWidget(num,r,2)
      return w
    self.rpm = slider('RPM',0,16000,5620)
    self.speed = slider('km/h',1,550,126)
    self.gear = W.QComboBox()
    self.gear.addItems(['R','N']+list('123456789'))
    self.gear.setCurrentText('4')
    self.gear.currentIndexChanged.connect(self.preview)
    grid.addWidget(W.QLabel('Gear'),0,3)
    grid.addWidget(self.gear,1,3)
    panel = self.panel
    panel.addWidget(note('Click a mesh and fit a screen, or pick an existing display empty. Add readouts and adjust the scale and colour.'))
    self.parent_box = self.combo()
    self.parent_box.addItem('Choose a display empty…','')
    for name in sorted(self.frames):
      self.parent_box.addItem(name,name)
    panel.addLayout(row('Display',self.parent_box,button('Bind selected',self.bind_parent),button('Frame',self.frame_display)))
    self.table = W.QTreeWidget()
    self.table.setHeaderLabels(['Channel','Readout','Binding'])
    self.table.setRootIsDecorated(False)
    self.table.setMinimumWidth(412)
    self.table.setColumnWidth(0,85)
    self.table.setColumnWidth(1,115)
    self.table.currentItemChanged.connect(self.load)
    panel.addWidget(self.table,1)
    self.kind = W.QComboBox()
    for k,title in di.TYPES.items():
      self.kind.addItem(title,k)
    panel.addLayout(row(self.kind,button('Add readout',self.add_item),button('Remove',self.remove)))
    self.stack = W.QStackedWidget()
    panel.addWidget(self.stack)
    self.page = W.QWidget()
    self.stack.addWidget(self.page)
    form = W.QFormLayout(self.page)
    form.setContentsMargins(0,0,0,0)
    self.position = [spin(0,-1000,1000,'',6,.001) for _ in range(3)]
    for i,w in enumerate(self.position):
      w.valueChanged.connect(lambda value,i=i:self.coordinate(i,value))
    form.addRow('Local X / Y / Z',row(*self.position))
    self.size_box = spin(.02,.000001,1000,'',6,.001)
    self.number(self.size_box,'SIZE')
    self.align = W.QComboBox()
    self.align.addItems(['LEFT','CENTER','RIGHT'])
    self.align.activated.connect(lambda:self.edit('ALIGN',self.align.currentText()))
    form.addRow('Size',row(self.size_box,'Align',self.align))
    self.font_box = self.combo()
    self.font_box.addItems(sorted(set(self.atlas.paths)|{'digital_big'}))
    self.font_box.activated.connect(lambda:self.edit('FONT',self.font_box.currentText()))
    form.addRow('Font',self.font_box)
    self.color = button('Colour',self.change_color)
    self.intensity = spin(2,0,1000,'',2,.1)
    self.number(self.intensity,'INTENSITY')
    form.addRow('Colour',row(self.color,'Intensity',self.intensity))
    self.text = W.QLineEdit()
    self.text.textEdited.connect(lambda v:self.edit('TEXT',v))
    self.units = W.QComboBox()
    self.units.addItems(['KPH','MPH','System'])
    self.units.activated.connect(lambda:self.edit('UNITS',self.units.currentText()))
    form.addRow('Text / units',row(self.text,self.units))
    led = W.QWidget()
    self.stack.addWidget(led)
    f = W.QFormLayout(led)
    f.setContentsMargins(0,0,0,0)
    self.led_box = self.combo()
    self.led_box.addItems(sorted(n for n,v in self.meshes.items() if v==1))
    self.led_box.activated.connect(lambda:self.edit('OBJECT_NAME',self.led_box.currentText()))
    f.addRow('Mesh',row(self.led_box,button('Use picked',self.bind_led)))
    self.led_fields = {}
    for key,label,limit in [('RPM_SWITCH','On at RPM',50000),('BLINK_SWITCH','Blink at RPM',50000),('BLINK_HZ','Blink rate (Hz)',100)]:
      self.led_fields[key] = w = spin(0,0,limit)
      self.number(w,key)
      f.addRow(label,w)
    self.rgb = [spin(0,0,10000,'',2,1) for i in range(3)]
    for i,w in enumerate(self.rgb):
      w.valueChanged.connect(lambda value,i=i:self.coordinate(i,value))
    f.addRow('Emissive RGB',row(*self.rgb))
    panel.addWidget(note('Projected text is an approximation. Shift lights preview the on threshold. Other sensor values are samples.'))
    self.apply.setText('Save instruments')
    self.apply.setEnabled(not self.source.packed)
    self.updating = False
    self.refresh()
    chosen = e._selected_nodes()
    if chosen:
      self.pick(chosen[0])
    elif self.active and not self.active.led and self.active.binding in self.frames:
      self.frame_display()
    else:
      mesh = self.suggest()
      if mesh:
        self.pick(mesh)
        self.focus()
    self.preview()

  def combo(self):
    w = SearchCombo()
    w.setSizePolicy(W.QSizePolicy.Ignored,W.QSizePolicy.Fixed)
    w.setMinimumWidth(115)
    return w

  def blank_screen(self,on):
    if on and (not self.picked or not self.picked.is_mesh):
      self.plain.setChecked(False)
      self.status.setText('Pick a screen mesh first.')
      return
    self.plain_mesh = self.picked if on else None
    self.plain.setText('Plain dark screen material  ·  '+self.plain_mesh.name if on else
                       'Assign a plain dark material to the picked screen')
    scene = self.view.scene
    for batch in scene.batches:
      if not batch.ranges or batch.ranges[0][0]<0:
        continue
      n = scene.mesh_nodes[batch.ranges[0][0]]
      if n is self.plain_mesh:
        batch.material = self.face[0]
      elif batch.material is self.face[0]:
        batch.material = self.model.materials[n.material] if 0<=n.material<len(self.model.materials) else None
    self.view.preview_colour(self.face[0],tuple(v/255 for v in di.SCREEN_COLOR))
    self.view.set_selected(set())

  def number(self,w,key):
    w.valueChanged.connect(lambda v:self.edit(key,f'{v:.7g}'))

  def suggest(self):
    # A model may name every cockpit panel "Plane". Prefer a thin,
    # driver-facing surface above the steering hub over a name alone.
    hub = next((frame[3,:3] for key,frame in self.frames.items() if key.upper()=='STEER_HR'),None)
    best,result = 0,None
    for mesh,world,path in self.nodes:
      if not mesh.is_mesh or not 0<=mesh.material<len(self.model.materials):
        continue
      mat = self.model.materials[mesh.material]
      text = (mesh.name+' '+mat.name+' '+(mat.texture('txDiffuse') or '')).lower()
      if re.search('glass|lens|button|rim|speaker|chrome',text):
        continue
      score = 3 if re.search('screen|display|cluster|gauge|digital',text) else 0
      if hub is not None and 3<=len(mesh.vertices)<4000:
        p = mesh.vertices['pos'] @ world[:3,:3]+world[3,:3]
        lo,hi = p.min(axis=0),p.max(axis=0)
        dx,dy,dz = (lo+hi)/2-hub
        x,y,z = hi-lo
        if abs(dx)<.1 and -.03<dy<.25 and .03<dz<.6 and .07<x<.5 and .03<y<.32 and z<y*.6:
          score += 4+int(bool(mat.texture('txDiffuse') and '_sdk_color' not in text))
      if score>best:
        best,result = score,mesh
    return result

  def pick(self,n,toggle=False):
    if n is None:
      return
    self.picked = n
    self.pick_label.setText(('Mesh  ·  ' if n.is_mesh else 'Empty  ·  ')+n.name)
    self.pick_label.setToolTip(n.name)
    self.view.set_selected({i for i,m in enumerate(self.view.scene.mesh_nodes) if m is n})
    self.handles.select([n])
    if not n.is_mesh:
      idx = self.parent_box.findData(n.name)
      if idx>0:
        self.parent_box.setCurrentIndex(idx)
        self.status.setText('Display selected. Use Bind selected to move the highlighted readout or add a new one.')

  def camera(self,frame,width=.22,height=.105):
    self.view.target = frame[3,:3].copy()
    z = -frame[2,:3]
    z = z/max(1e-10,np.linalg.norm(z))
    self.view.yaw = math.atan2(z[0],z[2])
    self.view.pitch = math.asin(float(np.clip(z[1],-.98,.98)))
    self.view.distance = max(.035,width*.91,height*1.55)
    self.view.update()

  def focus(self):
    if not self.picked or not self.picked.is_mesh:
      return self.frame_display()
    try:
      frame,size = di.display_frame(self.picked,self.world[id(self.picked)])
      self.camera(frame,*size)
    except ValueError as exc:
      self.status.setText(str(exc))

  def frame_display(self):
    name = self.parent_box.currentData()
    if name in self.frames:
      self.camera(self.frames[name],*self.pending[name][3] if name in self.pending else ())
      self.view.set_selected(set())

  def place(self):
    if not self.picked or not self.picked.is_mesh:
      self.status.setText('Pick a display mesh first.')
      return
    i = 1
    while f'SDK_DISPLAY_{i}' in self.frames or f'SDK_DISPLAY_{i}' in self.meshes or f'SDK_DISPLAY_{i}' in self.groups:
      i += 1
    name = f'SDK_DISPLAY_{i}'
    try:
      entry = di.anchor(self.model,self.picked,self.world[id(self.picked)],name)
    except (ValueError,np.linalg.LinAlgError) as exc:
      self.status.setText(str(exc))
      return
    self.pending[name] = entry
    self.frames[name] = entry[2]
    self.parent_box.addItem(name,name)
    self.parent_box.setCurrentIndex(self.parent_box.count()-1)
    self.frame_display()
    self.preview()

  def bind_parent(self):
    name = self.parent_box.currentData()
    if name and self.active and not self.active.led:
      self.edit('PARENT',name)
    self.preview()

  def ensure_display(self):
    if not self.parent_box.currentData():
      self.status.setText('Fit a screen to a mesh or choose an existing display empty first.')
      return False
    return True

  def preset(self):
    if not self.ensure_display():
      return
    name = self.parent_box.currentData()
    size = self.pending[name][3] if name in self.pending else (.16,.065)
    self.refresh(self.cfg.preset(name,*size,captions=self.captions.isChecked())[1])

  def add_item(self):
    if not self.ensure_display():
      return
    self.refresh(self.cfg.add(self.kind.currentData(),self.parent_box.currentData()))

  def led_mesh(self):
    if not self.picked or not self.picked.is_mesh or self.meshes[self.picked.name]!=1:
      self.status.setText('Pick a mesh with a unique name first.')
      return None
    return self.picked.name

  def add_led(self):
    name = self.led_mesh()
    if name:
      self.refresh(self.cfg.add('LED',name))
      self.view.set_selected(set())

  def bind_led(self):
    name = self.led_mesh()
    if name:
      self.led_box.setCurrentText(name)
      self.edit('OBJECT_NAME',name)
      self.view.set_selected(set())

  def remove(self):
    if not self.active:
      return
    if not self.active.new and W.QMessageBox.question(self,'Remove instrument',
      'Remove '+self.active.name+' from the display?',W.QMessageBox.Yes|W.QMessageBox.No,
      W.QMessageBox.No)!=W.QMessageBox.Yes:
      return
    try:
      self.cfg.remove(self.active)
      self.refresh()
    except ValueError as exc:
      self.status.setText(str(exc))

  def refresh(self,item=None):
    with C.QSignalBlocker(self.table):
      self.table.clear()
      for b in self.cfg.items:
        it = W.QTreeWidgetItem([b.name,b.label,b.binding])
        self.table.addTopLevelItem(it)
    self.select(item or next((b for b in self.cfg.items if not b.led),next(iter(self.cfg.items),None)))

  def select(self,b):
    if b is None:
      self.load()
    else:
      self.table.setCurrentItem(self.table.topLevelItem(self.cfg.items.index(b)))

  def load(self,*args):
    i = self.table.indexOfTopLevelItem(self.table.currentItem())
    self.active = b = self.cfg.items[i] if i>=0 else None
    self.stack.setEnabled(bool(b))
    self.updating = True
    try:
      if b:
        d = b.data
        self.stack.setCurrentIndex(int(b.led))
        if b.led:
          self.led_box.setCurrentIndex(self.led_box.findText(b.binding))
          for k,w in self.led_fields.items():
            w.setValue(di.num(d.get(k)))
          for w,v in zip(self.rgb,di.vec(d.get('EMISSIVE',''),(0,0,0))):
            w.setValue(v)
        else:
          self.parent_box.setCurrentIndex(max(0,self.parent_box.findData(b.binding)))
          for w,v in zip(self.position,di.vec(d.get('POSITION',''),(0,0,0))):
            w.setValue(v)
          self.size_box.setValue(di.num(d.get('SIZE'),.02))
          self.intensity.setValue(di.num(d.get('INTENSITY'),1))
          self.align.setCurrentText(d.get('ALIGN','CENTER').upper())
          self.font_box.setCurrentIndex(self.font_box.findText(d.get('FONT','')))
          self.units.setCurrentText(d.get('UNITS','KPH'))
          self.units.setEnabled(d.get('TYPE')=='SPEED')
          self.text.setText(d.get('TEXT',''))
          self.text.setEnabled(d.get('TYPE')=='PLACE_HOLDER')
          self.paint_button()
    finally:
      self.updating = False
    self.preview()

  def paint_button(self):
    rgb = di.vec(self.active.data.get('COLOR',''),(255,255,255))
    self.tint = G.QColor(*[int(np.clip(c,0,255)) for c in rgb])
    self.color.setText(self.tint.name())
    self.color.setStyleSheet('QPushButton {border-left: 12px solid '+self.tint.name()+';}')

  def change_color(self):
    c = W.QColorDialog.getColor(self.tint,self)
    if c.isValid():
      a = di.vec(self.active.data.get('COLOR',''),(255,255,255,255))[3]
      self.edit('COLOR',di.fmt((c.red(),c.green(),c.blue(),a)))
      self.paint_button()

  def edit(self,key,value):
    if self.updating or not self.active:
      return
    self.active.data[key] = value
    self.table.currentItem().setText(2,self.active.binding)
    self.preview()

  def coordinate(self,i,value):
    if self.updating or not self.active:
      return
    key = 'EMISSIVE' if self.active.led else 'POSITION'
    values = list(di.vec(self.active.data.get(key,''),(0,0,0)))
    values[i] = value
    self.edit(key,di.fmt(values))

  def move_item(self,xy):
    for w,v in zip(self.position,xy):
      w.setValue(float(v))

  def preview(self,*args):
    if self.updating:
      return
    lamps = {b.binding:rgb for b in self.cfg.items if b.led and (rgb:=b.lamp(self.rpm.value()))}
    if lamps!=self.view.lamps:
      self.view.set_lamps(lamps)
    self.view.overlay.update()
    if self.source.packed:
      self.status.setText('Read-only preview · unpack data.acd before saving display instruments.')
    else:
      count = len(self.cfg.items)
      extra = sum(1 for b in self.cfg.blocks if not b.editable and b.name.startswith(('ITEM_','LED_')))
      suffix = f' · {extra} protected custom entries' if extra else ''
      if self.parent_box.currentData() in self.pending:
        suffix += ' · New display empty. Save the KN5 after applying.'
      self.status.setText(f'{count} editable instruments   ·   data/digital_instruments.ini'+suffix)

  def run(self):
    guard_data(self.editor,[di.FILE])
    if self.source.packed or effects.read(files.local(self.folder,di.FILE))!=self.cfg.raw:
      raise ValueError('The source has changed or is packed. Reopen this window with unpacked data.')
    used = {b.binding for b in self.cfg.items if not b.led}
    anchors = [entry for name,entry in self.pending.items() if name in used]
    groups = self.groups+Counter(n.name for _,n,_,_ in anchors)
    payload = self.cfg.render(groups,self.meshes)
    ini_changed = payload!=(self.cfg.raw or b'')
    if not ini_changed and not self.plain_mesh:
      raise ValueError('No instrument changes to save.')
    prompt = ('Write data/digital_instruments.ini? Existing data will be backed up.'
              if ini_changed else 'Apply the screen material? The INI will remain unchanged.')
    if anchors:
      prompt += f'\n\nAdd {len(anchors)} display empty node(s) to the model. Save or export the KN5 afterwards. Ctrl+Z only undoes model changes.'
    if self.plain_mesh:
      prompt += f'\n\nAssign the dark screen material to {self.plain_mesh.name}. Save the KN5 afterwards.'
    if W.QMessageBox.question(self,'Save digital instruments',prompt,
        W.QMessageBox.Yes|W.QMessageBox.No,W.QMessageBox.No)!=W.QMessageBox.Yes:
      return
    backup = work(self,'Writing instruments',files.commit,self.folder,{di.FILE:payload},self.expected) if ini_changed else None
    if anchors or self.plain_mesh:
      if self.plain_mesh:
        self.plain_mesh.material = len(self.model.materials)
        self.plain_mesh.transparent = False
        self.model.materials.append(self.face[0])
        self.model.textures.append(self.face[1])
      for parent,node,_,_ in anchors:
        parent.children.append(node)
      self.editor._record('digital dashboard')
      self.editor._fill_materials()
      self.editor._fill_textures()
      self.editor._car_fixed()
    self.reload()
    self.message('Digital instruments saved.'+(' Save or export the KN5 to keep model edits.' if anchors or self.plain_mesh else '')+
                 (' Backup · '+str(backup) if backup else ''))

  def reject(self):
    if not self.source.packed:
      try:
        dirty = self.cfg.render(self.groups,self.meshes)!=(self.cfg.raw or b'')
      except ValueError:
        dirty = True
      if (dirty or self.plain_mesh) and W.QMessageBox.question(self,'Discard digital instruments',
           'Discard unsaved display changes?',W.QMessageBox.Yes|W.QMessageBox.No,
           W.QMessageBox.No)!=W.QMessageBox.Yes:
        return
    super().reject()
