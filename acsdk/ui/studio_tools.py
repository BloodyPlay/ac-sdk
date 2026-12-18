"""Layered paint and movable studio lights over the live AC Native viewport."""
from pathlib import Path

import numpy as np
from PySide6 import QtCore as C, QtGui as G, QtWidgets as W
from PySide6.QtCore import Qt

from .. import car_paint as paint, convert, studio_lights as rigs
from .effects_window import button, combo, note
from .wheel_window import ValueRow


def _activate(editor):
  if not editor.model:
    return False
  editor.mat_panel._commit_opacity()
  if editor.env_box.currentText()!='AC Native':
    editor._select_environment('AC Native',remember=False)
  room = editor.showroom
  room.body.hide()
  room.place()
  room.close_tools()
  return True


def _selection(editor):
  if editor.props.currentWidget() is editor.mat_panel:
    mat = editor.mat_panel.material
    for i,m in enumerate(editor.model.materials):
      if m is mat:
        return i
  indices = {n.material for n in editor._selected_nodes() if n.is_mesh}
  if len(indices)==1:
    return indices.pop()
  return editor.mat_list.currentRow()


def open_paint(editor,index=None):
  if not _activate(editor):
    return
  materials = editor.model.materials
  if not materials:
    editor.statusBar().showMessage('Select a model with a material first.',5000)
    return
  if index is None:
    index = _selection(editor)
  if not 0<=index<len(materials):
    index = next((i for i,m in enumerate(materials) if 'paint' in m.name.lower()),0)
  panel = PaintPanel(editor,index)
  editor.showroom.paint_window = panel
  panel.show()
  return panel


def open_lighting(editor):
  if not _activate(editor):
    return
  panel = LightingPanel(editor)
  editor.showroom.lighting_window = panel
  panel.show()
  return panel


class Colour(W.QPushButton):
  edited = C.Signal()

  def __init__(self):
    super().__init__()
    self.set_colour('#ffffff')
    self.clicked.connect(self.choose)

  def set_colour(self,code):
    self.code = code
    col = G.QColor(code)
    ink = '#161616' if col.lightnessF()>.56 else '#ffffff'
    self.setStyleSheet(f'background:{code};color:{ink};border:1px solid #878787;padding:4px;')
    self.setText(code.upper()+'   Change…')

  def choose(self):
    original = self.code
    dialog = W.QColorDialog(G.QColor(original),self)
    dialog.setOption(W.QColorDialog.DontUseNativeDialog)
    def show(col):
      self.set_colour(col.name())
      self.edited.emit()
    dialog.currentColorChanged.connect(show)
    if dialog.exec()!=W.QDialog.Accepted:
      show(G.QColor(original))
    dialog.deleteLater()


def control(form,label,slot,lo=0,hi=100,unit='%',scale=100,decimals=0,step=1):
  row = ValueRow(lo,hi,unit,decimals,scale,step)
  row.slider.setMinimumWidth(75)
  row.spin.setMinimumWidth(79)
  row.slider.setAccessibleName(label)
  row.spin.setAccessibleName(label)
  form.addRow(label,row)
  row.edited.connect(slot)
  return row


def group(layout,title):
  box = W.QGroupBox(title)
  layout.addWidget(box)
  form = W.QFormLayout(box)
  form.setFieldGrowthPolicy(W.QFormLayout.AllNonFixedFieldsGrow)
  return form


def row(layout,*widgets):
  line = W.QHBoxLayout()
  for w in widgets:
    line.addWidget(w)
  layout.addLayout(line)


class StudioPanel(W.QFrame):
  def __init__(self,editor,title):
    super().__init__(editor.view)
    self.editor,self.room,self.view = editor,editor.showroom,editor.view
    self.setAttribute(Qt.WA_NoMousePropagation)
    self.setAttribute(Qt.WA_DeleteOnClose)
    self.setObjectName('studioTools')
    self.setStyleSheet('#studioTools { background:#25282d; border:1px solid #5b6068; border-radius:5px; }'
                       '#studioTools QPushButton { padding:4px; }'
                       '#studioTools QPushButton:checked { background:#e8814a; color:#171819; }')
    self.right = True
    self.outer = W.QVBoxLayout(self)
    label = W.QLabel(title)
    label.setStyleSheet('font-size:14px;font-weight:600;')
    side = button('⇄',self.move_panel)
    side.setToolTip('Move the panel to the other side of the viewport')
    close = button('×',self.close)
    close.setAccessibleName('Close')
    for b in (side,close):
      b.setFixedWidth(30)
    row(self.outer,label,side,close)
    scroll = W.QScrollArea()
    scroll.setFrameShape(W.QFrame.NoFrame)
    scroll.setWidgetResizable(True)
    self.outer.addWidget(scroll)
    content = W.QWidget()
    scroll.setWidget(content)
    self.body = W.QVBoxLayout(content)
    self.body.setContentsMargins(0,0,3,0)
    self.view.installEventFilter(self)
    self.position_panel()

  def move_panel(self):
    self.right = not self.right
    self.position_panel()

  def position_panel(self):
    y = 55 if self.right else 8
    width = min(max(1,self.view.width()-16),355)
    height = min(max(1,self.view.height()-y-8),750)
    self.setGeometry(self.view.width()-8-width if self.right else 8,y,width,height)

  def eventFilter(self,obj,event):
    if event.type()==C.QEvent.Resize:
      self.position_panel()
    return False

  def closeEvent(self,event):
    self.view.removeEventFilter(self)
    super().closeEvent(event)


class PaintPanel(StudioPanel):
  def __init__(self,editor,index):
    super().__init__(editor,'Car Paint')
    self.materials = combo([])
    row(self.body,self.materials,button('Use selection',self.use_selected))
    self.info = note('')
    self.body.addWidget(self.info)
    self.warning = note('A CSP rule takes priority on this material. Check overrides in F10.')
    self.warning.setStyleSheet('color:#ffaa65;')
    self.body.addWidget(self.warning)
    self.presets = combo(['Custom',*paint.PRESETS])
    self.body.addWidget(self.presets)
    base = group(self.body,'Base coat')
    self.artwork = W.QCheckBox('Keep diffuse artwork / skin')
    base.addRow(self.artwork)
    self.colour = Colour()
    base.addRow('Base colour',self.colour)
    self.metal = control(base,'Metallic',self.edited)
    self.rough = control(base,'Roughness',self.edited)
    pigment = group(self.body,'Pearl and flakes')
    self.pearl_colour = Colour()
    pigment.addRow('Pearl colour',self.pearl_colour)
    self.pearl = control(pigment,'Colour shift',self.edited)
    self.flakes = control(pigment,'Flakes',self.edited)
    self.size_mm = control(pigment,'Flake size',self.edited,.1,5.,'mm',1,2,.05)
    clear = group(self.body,'Lacquer')
    self.coat = control(clear,'Inner coat',self.edited)
    self.coat_rough = control(clear,'Roughness',self.edited)
    self.top = control(clear,'Clearcoat',self.edited)
    self.body.addWidget(note('Apply uses opaque ksPerPixelMultiMap. KN5 keeps the layers for AC Native. '
                             'The game uses standard highlights and reflections. Active CSP rules take priority.'))
    self.body.addStretch()
    self.mode = combo(['Layer preview','Current material','Kunos / CSP preview'])
    self.mode.setToolTip('Compare changes with the saved layers or the underlying stock shader.')
    self.outer.addWidget(self.mode)
    self.apply_button = button('Apply paint',self.apply)
    self.remove = button('Remove layers',self.remove_layers)
    self.remove.setToolTip('Keep base colour and Kunos values, remove the AC Native finish.')
    row(self.outer,self.remove,self.apply_button)
    self.materials.currentIndexChanged.connect(self.load)
    self.presets.activated.connect(self.preset)
    self.artwork.clicked.connect(self.edited)
    self.colour.edited.connect(self.edited)
    self.pearl_colour.edited.connect(self.edited)
    self.mode.currentIndexChanged.connect(self.preview)
    self.refill(index)
    editor.undo_stack.indexChanged.connect(self.refresh)

  def refresh(self):
    if self.isHidden() or self.editor.model is not self.room.model:
      return
    index = next((i for i,m in enumerate(self.editor.model.materials) if m is self.mat),-1)
    if index<0:
      self.close()
      return
    self.refill(index)

  def refill(self,index):
    with C.QSignalBlocker(self.materials):
      self.materials.clear()
      self.materials.addItems([f'{i} · {m.name}' for i,m in enumerate(self.editor.model.materials)])
      self.materials.setCurrentIndex(index)
    self.load(index)

  def load(self,index):
    model = self.editor.model
    if index<0 or index>=len(model.materials):
      return
    self.mat = mat = model.materials[index]
    saved = paint.read(model,mat)
    self.remove.setEnabled(bool(saved))
    colour = convert.diffuse_colour(model,mat)
    self.artwork.setEnabled(bool(mat.texture('txDiffuse')))
    skin = (mat.texture('txDiffuse') or '').lower() in self.editor.mat_panel.skin_overrides
    initial = saved or paint.Finish(colour='#'+bytes((colour or (98,100,106))[:3]).hex(),
                                    artwork=skin or colour is None)
    self.presets.setCurrentIndex(0)
    self.set_values(initial)
    users = [n for n,_,_ in model.meshes() if n.material==index]
    self.info.setText(f'{len(users)} mesh(es) · {mat.shader}')
    self.mode.setCurrentIndex(0)
    self.check_overrides()
    self.preview()

  def check_overrides(self):
    bridge = self.view.custom_showroom
    self.warning.setVisible(self.materials.currentIndex() in getattr(bridge,'csp_materials',()))

  def use_selected(self):
    i = _selection(self.editor)
    if 0<=i<self.materials.count():
      self.materials.setCurrentIndex(i)

  def preset(self,index):
    if index:
      self.set_values(paint.PRESETS[self.presets.itemText(index)])
      self.mode.setCurrentIndex(0)
      self.preview()

  def set_values(self,s):
    self.colour.set_colour(s.colour)
    self.artwork.setChecked(s.artwork)
    self.pearl_colour.set_colour(s.pearl_colour)
    for row,value in ((self.metal,s.metallic),(self.rough,s.roughness),(self.pearl,s.pearl),
                      (self.flakes,s.flakes),(self.size_mm,s.size),(self.coat,s.coat),
                      (self.coat_rough,s.coat_roughness),(self.top,s.top)):
      row.set_value(value)

  def value(self):
    return paint.Finish(self.colour.code,self.metal.value(),self.rough.value(),self.pearl.value(),
                        self.pearl_colour.code,self.flakes.value(),self.size_mm.value(),
                        self.coat.value(),self.coat_rough.value(),self.top.value(),self.artwork.isChecked())

  def edited(self):
    self.presets.setCurrentIndex(0)
    self.mode.setCurrentIndex(0)
    self.preview()

  def preview(self):
    self.colour.setEnabled(not self.artwork.isChecked())
    mode = self.mode.currentIndex()
    self.room.paint_preview = None if mode==1 else (self.mat,[] if mode==2 else self.value().gpu(True))
    self.view.update()

  def remove_layers(self):
    paint.clear(self.mat)
    self.editor._record('remove paint layers')
    self.mode.setCurrentIndex(1)
    self.view.materials_changed()

  def apply(self):
    e = self.editor
    i = self.materials.currentIndex()
    if not 0<=i<len(e.model.materials) or self.mat is not e.model.materials[i]:
      self.close()
      return
    try:
      skin = (self.mat.texture('txDiffuse') or '').lower() in e.mat_panel.skin_overrides
      paint.apply(e.model,self.mat,self.value(),skin=skin)
    except ValueError as exc:
      self.info.setText(str(exc))
      return
    self.room.paint_preview = None
    e._record('car paint')
    e._fill_textures()
    e._fill_materials(select=i)
    e._open_material(i)
    e._refresh_textures()
    self.view.materials_changed()
    users = [n for n,_,_ in e.model.meshes() if n.material==i]
    for n in users:
      e._update_node_item(n)
    bridge = self.view.custom_showroom
    if hasattr(bridge,'nodes_changed') and not bridge.nodes_changed(users):
      e._refresh_timer.start()
    e._issues_timer.start()
    self.mode.setCurrentIndex(1)
    self.info.setText('Applied. Save the model with Ctrl+S. Undo with Ctrl+Z.')

  def closeEvent(self,event):
    self.room.paint_preview = self.room.paint_window = None
    self.view.update()
    super().closeEvent(event)


class LightOverlay(W.QWidget):
  """Drag lights on the camera-facing plane through each source."""
  def __init__(self,panel):
    super().__init__(panel.view)
    self.panel = panel
    self.setAttribute(Qt.WA_TransparentForMouseEvents)
    self.setAttribute(Qt.WA_NoSystemBackground)
    self.setGeometry(panel.view.rect())
    self.show()

  def camera(self):
    view = self.panel.view
    vp = getattr(view.custom_showroom,'display_projection',None)
    return vp if vp is not None else view._camera()[0]

  def screen(self,world):
    x,y,z,w = self.camera() @ np.array([*world,1.])
    if w<.0001 or abs(z)>w:
      return None
    return C.QPointF((1+x/w)*self.width()/2,(1-y/w)*self.height()/2)

  def unproject(self,pt,anchor):
    vp = self.camera()
    _,_,z,w = vp @ np.array([*anchor,1.])
    if w<=.0001:
      _,_,z,w = vp @ np.array([*self.panel.view.target,1.])
    q = np.linalg.solve(vp,[pt.x()*2/max(1,self.width())-1,1-pt.y()*2/max(1,self.height()),z/w,1])
    return np.clip(q[:3]/q[3],-1000,1000)

  def handles(self):
    selected = self.panel.lights.currentIndex()
    for i,light in enumerate(self.panel.room.studio_lights):
      pos = self.screen(light.position)
      if pos is not None:
        yield i,'position',pos
      if i==selected and light.kind=='Spot':
        aim = self.screen(light.target)
        if aim is not None:
          yield i,'target',aim

  def hit(self,point):
    return min((h for h in self.handles() if C.QLineF(point,h[2]).length()<=17.),
               key=lambda h:C.QLineF(point,h[2]).length(),default=None)

  def paintEvent(self,event):
    p = G.QPainter(self)
    try:
      p.setRenderHint(G.QPainter.Antialiasing)
      for i,key,pt in self.handles():
        light = self.panel.room.studio_lights[i]
        active = self.panel.lights.currentIndex()==i
        fill = G.QColor(light.colour)
        outline = G.QColor('#ff944b' if active else '#ffffff')
        dark = G.QColor('#14181d')
        if key=='position' and active and light.kind=='Spot':
          aim = self.screen(light.target)
          if aim is not None:
            p.setPen(G.QPen(outline,1.7,Qt.DashLine))
            p.drawLine(pt,aim)
        if not self.rect().adjusted(-24,-24,24,24).contains(pt.toPoint()):
          continue
        p.setOpacity(1 if light.enabled and self.panel.room.studio_enabled else .55)
        p.setBrush(Qt.NoBrush)
        for col,width in ((dark,4.5),(outline,2.1)):
          p.setPen(G.QPen(col,width))
          p.drawEllipse(pt,13.,13.)
          if key=='target':
            p.drawLine(pt-C.QPointF(8,0),pt+C.QPointF(8,0))
            p.drawLine(pt-C.QPointF(0,8),pt+C.QPointF(0,8))
        if key=='position':
          p.setPen(G.QPen(dark,2))
          p.setBrush(fill)
          p.drawEllipse(pt,9.,9.)
          p.setPen(Qt.black if fill.lightnessF()>.55 else Qt.white)
          p.drawText(C.QRectF(pt.x()-11,pt.y()-11,22,22),Qt.AlignCenter,str(i+1))
        if active:
          name = light.name if key=='position' else 'Aim'
          w = p.fontMetrics().horizontalAdvance(name)+14
          p.setPen(Qt.NoPen)
          p.setBrush(dark)
          rect = C.QRectF(pt.x()-w/2,pt.y()-41,w,22)
          p.drawRoundedRect(rect,4,4)
          p.setPen(outline)
          p.drawText(rect,Qt.AlignCenter,name)
        p.setOpacity(1)
    finally:
      p.end()


class LightingPanel(StudioPanel):
  def __init__(self,editor):
    self.drag = None
    self.loading = True
    super().__init__(editor,'Studio lights')
    self.active = W.QCheckBox('Preview lights')
    self.active.setChecked(self.room.studio_enabled)
    self.markers = W.QCheckBox('Handles')
    self.markers.setChecked(True)
    row(self.body,self.active,self.markers)
    self.lights = combo([])
    self.add = button('+ Add',self.add_light)
    self.delete = button('Remove',self.remove)
    row(self.body,self.lights,self.add,self.delete)
    self.place = button('Place in view',lambda on:self.start(on,self.aim))
    self.aim = button('Aim spot',lambda on:self.start(on,self.place))
    for b in (self.place,self.aim):
      b.setCheckable(True)
    row(self.body,self.place,self.aim)
    self.body.addWidget(note('Click Add, then click in the viewport. Drag a light or its aim marker. '
                             'Shift + drag vertically to adjust depth.'))
    self.fields = W.QWidget()
    self.body.addWidget(self.fields)
    info = W.QVBoxLayout(self.fields)
    info.setContentsMargins(0,0,0,0)
    self.name = W.QLineEdit()
    self.name.setMaxLength(40)
    self.name.setPlaceholderText('Light name')
    self.enabled = W.QCheckBox('On')
    row(info,self.name,self.enabled)
    self.kind = combo(['Point','Spot'])
    self.colour = Colour()
    row(info,self.kind,self.colour)
    form = group(info,'Output')
    self.power = control(form,'Power',self.edit,0,50,'×',1,2,.1)
    self.reach = control(form,'Range',self.edit,.1,50,'m',1,1,.1)
    self.size_m = control(form,'Softness',self.edit,1,300,'cm',100,0,1)
    self.cone = control(form,'Cone',self.edit,5,160,'°',1,0,1)
    def vector(title):
      entries = []
      for axis in 'XYZ':
        spin = W.QDoubleSpinBox()
        spin.setRange(-1000,1000)
        spin.setDecimals(3)
        spin.setSingleStep(.05)
        spin.setKeyboardTracking(False)
        spin.setPrefix(axis+' ')
        spin.setAccessibleName(title+' '+axis)
        spin.valueChanged.connect(self.edit)
        spin.setSizePolicy(W.QSizePolicy.Ignored,W.QSizePolicy.Fixed)
        entries.append(spin)
      info.addWidget(W.QLabel(title+' (m)'))
      row(info,*entries)
      return entries
    self.position = vector('Position')
    self.target = vector('Aim')
    self.body.addWidget(note('Up to 8 preview lights. Save a rig to reuse it on another car. '
                             'The rig does not change headlights or CSP files.'))
    self.body.addStretch()
    row(self.outer,button('Load rig…',self.load),button('Save rig…',self.save))
    self.overlay = LightOverlay(self)
    self.active.toggled.connect(self.toggle)
    self.markers.toggled.connect(self.overlay.setVisible)
    self.lights.currentIndexChanged.connect(self.select)
    self.kind.currentIndexChanged.connect(self.edit)
    self.enabled.toggled.connect(self.edit)
    self.colour.edited.connect(self.edit)
    self.name.textEdited.connect(self.edit)
    self.loading = False
    self.refill()
    self.room.raise_()
    self.raise_()

  def selected(self):
    i = self.lights.currentIndex()
    if 0<=i<len(self.room.studio_lights):
      return self.room.studio_lights[i]

  def refill(self,index=0):
    lights = self.room.studio_lights
    with C.QSignalBlocker(self.lights):
      self.lights.clear()
      self.lights.addItems([f'{i+1} · {light.name}' for i,light in enumerate(lights)])
      self.lights.setCurrentIndex(min(index,len(lights)-1))
    self.add.setEnabled(len(lights)<rigs.LIMIT)
    self.delete.setEnabled(bool(lights))
    self.place.setEnabled(bool(lights))
    self.fields.setEnabled(bool(lights))
    self.select()
    self.view.update()

  def select(self):
    self.aim.setChecked(False)
    self.place.setChecked(False)
    light = self.selected()
    if light:
      self.loading = True
      self.name.setText(light.name)
      self.kind.setCurrentText(light.kind)
      self.enabled.setChecked(light.enabled)
      self.colour.set_colour(light.colour)
      self.power.set_value(light.power)
      self.size_m.set_value(light.size)
      self.reach.set_value(light.reach)
      self.cone.set_value(light.cone)
      self.coords(light)
      self.loading = False
    self.mode()
    self.overlay.update()

  def mode(self):
    spot = bool(self.selected() and self.kind.currentText()=='Spot')
    self.aim.setEnabled(spot)
    if not spot:
      self.aim.setChecked(False)
    self.cone.setEnabled(spot)
    for spin in self.target:
      spin.setEnabled(spot)

  def coords(self,light):
    for spin,x in zip(self.position+self.target,(*light.position,*light.target)):
      with C.QSignalBlocker(spin):
        spin.setValue(float(x))

  def edit(self):
    light = self.selected()
    if self.loading or light is None:
      return
    light.name = self.name.text() or 'Light'
    light.position = tuple(s.value() for s in self.position)
    light.target = tuple(s.value() for s in self.target)
    light.kind = self.kind.currentText()
    light.colour = self.colour.code
    light.power = self.power.value()
    light.reach = self.reach.value()
    light.size = self.size_m.value()
    light.cone = self.cone.value()
    light.enabled = self.enabled.isChecked()
    i = self.lights.currentIndex()
    self.lights.setItemText(i,f'{i+1} · {light.name}')
    self.mode()
    self.overlay.update()
    self.view.update()

  def add_light(self):
    lights = self.room.studio_lights
    if len(lights)>=rigs.LIMIT:
      return
    target = np.array(self.view.target)
    eye = self.view._camera()[1]
    center = target+(eye-target)*min(.44,1.9/max(.01,self.view.distance))
    pt = C.QPointF(self.view.width()*(.28 if len(lights)%2==0 else .60),
                   self.view.height()*(.27+.11*(len(lights)//2)))
    position = self.overlay.unproject(pt,center)
    lights.append(rigs.Light(f'Light {len(lights)+1}',tuple(position),tuple(np.clip(target,-1000,1000))))
    self.active.setChecked(True)
    self.markers.setChecked(True)
    self.refill(len(lights)-1)
    self.place.setChecked(True)

  def remove(self):
    i = self.lights.currentIndex()
    if i>=0:
      self.room.studio_lights.pop(i)
      self.refill(i)

  def toggle(self,on):
    self.room.studio_enabled = on
    self.overlay.update()
    self.view.update()

  def start(self,on,other):
    if on:
      self.markers.setChecked(True)
      other.setChecked(False)

  def eventFilter(self,obj,event):
    if not hasattr(self,'overlay'):
      return False
    event_type = event.type()
    if event_type==C.QEvent.Resize:
      self.overlay.setGeometry(self.view.rect())
    if (event_type==C.QEvent.MouseButtonPress and event.button()==Qt.LeftButton
        and self.selected() and self.markers.isChecked()):
      pt = event.position()
      marker = self.overlay.hit(pt)
      if self.place.isChecked() or self.aim.isChecked():
        key = 'target' if self.aim.isChecked() else 'position'
        self.aim.setChecked(False)
        self.place.setChecked(False)
        light = self.selected()
        setattr(light,key,tuple(self.overlay.unproject(pt,getattr(light,key))))
        self.coords(light)
        self.overlay.update()
        self.view.update()
      elif marker:
        i,key,_ = marker
        self.lights.setCurrentIndex(i)
      else:
        return False
      self.drag = (key,pt,np.array(getattr(self.selected(),key)),bool(event.modifiers() & Qt.ShiftModifier))
      return True
    if event_type==C.QEvent.MouseMove and self.drag and self.selected():
      key,anchor,start,depth = self.drag
      if depth:
        eye = self.view._camera()[1]
        scale = np.exp(np.clip((event.position().y()-anchor.y())*.006,-4,4))
        point = np.clip(eye+(start-eye)*scale,-1000,1000)
      else:
        delta = self.overlay.unproject(event.position(),start)-self.overlay.unproject(anchor,start)
        point = np.clip(start+delta,-1000,1000)
      light = self.selected()
      setattr(light,key,tuple(point))
      self.coords(light)
      self.overlay.update()
      self.view.update()
      return True
    if event_type==C.QEvent.MouseButtonRelease and event.button()==Qt.LeftButton and self.drag:
      self.drag = None
      return True
    return super().eventFilter(obj,event)

  def load(self):
    path,_ = W.QFileDialog.getOpenFileName(self,'Load studio rig','','AC SDK lights (*.json)')
    if not path:
      return
    try:
      if Path(path).stat().st_size>64*1024:
        raise ValueError('This file is too large for a studio rig.')
      lights = rigs.decode(Path(path).read_bytes())
    except (OSError,ValueError,RecursionError) as exc:
      W.QMessageBox.warning(self,'Studio lights',str(exc))
      return
    self.room.studio_lights = lights
    self.active.setChecked(True)
    self.refill()

  def save(self):
    path,_ = W.QFileDialog.getSaveFileName(self,'Save studio rig','studio-lights.json','AC SDK lights (*.json)')
    if not path:
      return
    file = C.QSaveFile(path)
    data = rigs.encode(self.room.studio_lights)
    if not file.open(C.QIODevice.WriteOnly) or file.write(data)!=len(data) or not file.commit():
      W.QMessageBox.warning(self,'Studio lights',file.errorString())

  def closeEvent(self,event):
    self.overlay.hide()
    self.overlay.deleteLater()
    self.room.lighting_window = None
    super().closeEvent(event)
