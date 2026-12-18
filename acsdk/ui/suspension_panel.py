"""Orthographic hardpoint and wheel-alignment editor."""
import math
from PySide6 import QtCore as C, QtGui as G, QtWidgets as W
from PySide6.QtCore import Qt

from ..suspension import Suspension,FIELDS
from .dyno import CYAN,ORANGE,PANEL,WHITE,MUTED,button,label,note
from .wheel_window import ValueRow

COLORS = {'arm':CYAN,'upright':'#a7b3c0','strut':ORANGE,'steer':'#9dd376'}


class Alignment(W.QWidget):
  """Paired wheels with magnified angles so sub-degree adjustments are visible."""
  def __init__(self):
    super().__init__()
    self.axle = None
    self.setFixedHeight(86)

  def paintEvent(self,event):
    a = self.axle
    if not a:
      return
    p = G.QPainter(self)
    try:
      p.fillRect(self.rect(),G.QColor(PANEL))
      p.setRenderHint(G.QPainter.Antialiasing)
      half = self.width()/2
      p.setPen(G.QColor('#404956'))
      p.drawLine(C.QPointF(half,8),C.QPointF(half,self.height()-8))
      for i,(name,angle,factor) in enumerate((
          ('Camber',-a.values.get('STATIC_CAMBER',0),4),('Toe',-math.degrees(a.toe()),10))):
        cx = (i+.5)*half
        p.setPen(G.QColor(MUTED))
        p.drawText(C.QRectF(cx-half/2,3,half,22),Qt.AlignCenter,f'{name}   ·   {factor}×')
        p.setPen(G.QPen(G.QColor('#586573'),3))
        p.drawLine(C.QPointF(cx-46,53),C.QPointF(cx+46,53))
        for side in (-1,1):
          p.save()
          p.translate(cx+side*45,53)
          p.setPen(G.QPen(G.QColor('#566473'),1,Qt.DashLine))
          p.drawLine(0,-25,0,25)
          p.rotate(-side*angle*factor)
          p.setBrush(G.QColor('#344351'))
          p.setPen(G.QPen(G.QColor(CYAN if i else ORANGE),1.6))
          p.drawRoundedRect(C.QRectF(-8,-20,16,40),4,4)
          p.drawLine(0,-16,0,16)
          p.restore()
    finally:
      p.end()


class Rig(W.QWidget):
  picked = C.Signal(str)
  moved = C.Signal()

  def __init__(self):
    super().__init__()
    self.axle = None
    self.selected = ''
    self.hover,self.drag = '',None
    self.setMouseTracking(True)
    self.setMinimumSize(450,340)
    self.zoom = 1.
    self.set_camera('3D')

  def set_camera(self,name):
    self.yaw,self.pitch = {'3D':(-.48,.46),'Front':(0,0),'Top':(0,math.pi/2),'Side':(math.pi/2,0)}[name]
    self.zoom = 1.
    self.update()

  def transform(self):
    self.cx,self.sx = math.cos(self.yaw),math.sin(self.yaw)
    self.cy,self.sy = math.cos(self.pitch),math.sin(self.pitch)
    a = self.axle
    points = [a.start[k] for k in a.points]
    radius = math.hypot(a.radius,a.width/2)
    half = a.track/2 if a.solid else 0
    region = [(x,y,z) for x in (-half-a.width/2,half+a.width/2)
              for y in (-radius,radius) for z in (-radius,radius)]
    region += [(-x if a.solid else x,y,z) for x,y,z in points]
    proj = [self.project(*p) for p in region]
    x,y = zip(*proj)
    self.mid = (max(x)+min(x))/2,(max(y)+min(y))/2
    self.scale = self.zoom*min((self.width()-100)/max(max(x)-min(x),.05),
                               (self.height()-112)/max(max(y)-min(y),.05))

  def project(self,x,y,z):
    return x*self.cx+z*self.sx,y*self.cy+(z*self.cx-x*self.sx)*self.sy

  def screen(self,xyz):
    x,y = self.project(*xyz)
    return C.QPointF(self.width()/2+(x-self.mid[0])*self.scale,
                      self.height()/2-(y-self.mid[1])*self.scale)

  def hit(self,point):
    self.transform()
    distances = [(C.QLineF(self.screen(self.axle.pivot(key)),point).length(),key)
                 for key in self.axle.points]
    return [k for d,k in sorted(distances) if d<=12]

  def wheelEvent(self,event):
    self.zoom = max(.5,min(3,self.zoom*1.14**(event.angleDelta().y()/120)))
    self.update()

  def mousePressEvent(self,event):
    p = event.position()
    hits = self.hit(p) if event.button()==Qt.LeftButton else []
    key = hits[0] if hits else ''
    self.drag = p,key,self.axle.values.get(key),self.yaw,self.pitch,self.scale,hits

  def mouseMoveEvent(self,event):
    p = event.position()
    if not self.drag:
      hits = self.hit(p)
      hover = hits[0] if hits else ''
      if self.hover!=hover:
        self.hover = hover
        self.setCursor(Qt.SizeAllCursor if hover else Qt.OpenHandCursor)
        self.update()
      return
    start,key,origin,yaw,pitch,scale,_ = self.drag
    d = p-start
    if d.manhattanLength()<3 and (not key or self.axle.values[key]==origin):
      return
    if not key:
      self.yaw = yaw+d.x()*.008
      self.pitch = min(math.pi/2,max(-math.pi/2,pitch+d.y()*.008))
    else:
      if self.selected!=key:
        self.picked.emit(key)
      u,v = d.x()/scale,-d.y()/scale
      self.axle.values[key] = origin
      self.axle.move(key,u*self.cx-v*self.sx*self.sy,v*self.cy,u*self.sx+v*self.cx*self.sy)
      self.moved.emit()
    self.update()

  def mouseReleaseEvent(self,event):
    if self.drag:
      start,key,_,_,_,_,hits = self.drag
      self.drag = None
      if key and (event.position()-start).manhattanLength()<3:
        if self.selected in hits:
          key = hits[(hits.index(self.selected)+1)%len(hits)]
        self.picked.emit(key)
      self.update()

  def leaveEvent(self,event):
    self.hover = ''
    self.update()

  def paintEvent(self,event):
    p = G.QPainter(self)
    try:
      p.fillRect(self.rect(),G.QColor(PANEL))
      if self.axle:
        self.draw(p)
    finally:
      p.end()

  def draw(self,p):
    a = self.axle
    self.transform()
    p.setRenderHint(G.QPainter.Antialiasing)
    def line(start,end,color,width=1,style=Qt.SolidLine):
      p.setPen(G.QPen(G.QColor(color),width,style,Qt.RoundCap))
      p.drawLine(start,end)
    step = self.scale*.1
    while step<20:
      step *= 2
    while step>90:
      step /= 2
    origin = self.screen((0,0,0))
    x = origin.x()%step
    while x<self.width():
      line(C.QPointF(x,0),C.QPointF(x,self.height()),'#232a32')
      x += step
    y = origin.y()%step
    while y<self.height():
      line(C.QPointF(0,y),C.QPointF(self.width(),y),'#232a32')
      y += step
    if self.cy>.1:
      ground = lambda x:self.screen((x,-a.radius,0.))
      line(ground(-4),ground(4),'#73808e',2)
      if a.height() is not None:
        x = 0 if a.solid else a.track*.41
        high,low = self.screen((x,a.height()-a.radius,0)),ground(x)
        line(low,high,ORANGE,2,Qt.DashLine)
        for loc in (low,high):
          line(loc+C.QPointF(-6,0),loc+C.QPointF(6,0),ORANGE,2)
        p.drawText(high+C.QPointF(9,-3),f'≈ {a.height()*1000:.0f} mm')
    if a.solid:
      line(self.screen((-a.track/2,0,0)),self.screen((a.track/2,0,0)),'#667180',12)
    for side in ((1,-1) if a.solid else (1,)):
      wheel = lambda x,ang,r:self.screen(a.wheel((x,r*math.cos(ang),r*math.sin(ang)),side))
      center = wheel(0,0,0)
      for i in range(32):
        angle = math.tau*i/32
        corners = [wheel(x,ang,a.radius) for x,ang in [
            (-a.width/2,angle),(a.width/2,angle),(a.width/2,angle+math.tau/32),
            (-a.width/2,angle+math.tau/32)]]
        p.setPen(Qt.NoPen)
        p.setBrush(G.QColor(88,103,120,56))
        p.drawPolygon(G.QPolygonF(corners))
        if i%2==0:
          line(corners[0],corners[1],'#475663')
      for x in (-a.width/2,a.width/2):
        for r in (a.radius,a.rim):
          p.setBrush(Qt.NoBrush)
          p.setPen(G.QPen(G.QColor('#8498ac' if r==a.rim else '#5f7081'),2))
          p.drawPolyline(G.QPolygonF([wheel(x,i*math.tau/64,r) for i in range(65)]))
      for angle in (0,math.pi/2):
        line(wheel(0,angle,a.radius),wheel(0,angle+math.pi,a.radius),ORANGE,1.8,Qt.DashLine)
      p.setPen(G.QPen(G.QColor(ORANGE),2))
      p.setBrush(G.QColor(PANEL))
      p.drawEllipse(center,5,5)
    marks = {key:self.screen(a.pivot(key)) for key in a.points}
    for first,second,kind in a.links:
      size = 8 if kind=='strut' else 5
      line(marks[first],marks[second],PANEL,size+3)
      line(marks[first],marks[second],COLORS[kind],size)
    active = self.hover or self.selected
    for key in sorted(marks,key=lambda k:k==active):
      pos = marks[key]
      color = ORANGE if key==self.selected else WHITE if key==self.hover else CYAN
      p.setBrush(G.QColor(color))
      p.setPen(G.QPen(G.QColor(PANEL),2))
      p.drawEllipse(pos,7,7)
      if key in (self.selected,self.hover):
        p.setBrush(Qt.NoBrush)
        p.setPen(G.QPen(G.QColor(color),2))
        p.drawEllipse(pos,10,10)
    if active in marks:
      pos = marks[active]
      w = p.fontMetrics().horizontalAdvance(active)+20
      x = max(6,min(pos.x()-w/2,self.width()-w-6))
      y = max(5,min(pos.y()-43,self.height()-30))
      box = C.QRectF(x,y,w,24)
      p.setPen(Qt.NoPen)
      p.setBrush(G.QColor('#101419'))
      p.drawRoundedRect(box,4,4)
      p.setPen(G.QColor(WHITE))
      p.drawText(box,Qt.AlignCenter,active)
    p.setPen(G.QColor(MUTED))
    p.drawText(14,22,f'{a.name}   /   {a.kind}   ·   '+('Live axle' if a.solid else 'Left wheel · mirrored pair'))
    x,y = 14,self.height()-20
    line(C.QPointF(x,y),C.QPointF(x+step,y),WHITE,2)
    p.drawText(C.QPointF(x+step+7,y+4),f'{1000*step/self.scale:.0f} mm')


class SuspensionPanel(W.QWidget):
  changed = C.Signal()

  def __init__(self,docs):
    super().__init__()
    self.model = Suspension(docs)
    layout = W.QHBoxLayout(self)
    layout.setContentsMargins(12,14,12,12)
    layout.setSpacing(18)
    left = W.QVBoxLayout()
    layout.addLayout(left,1)
    toolbar = W.QHBoxLayout()
    self.selector = W.QComboBox()
    for axle in self.model.axles.values():
      self.selector.addItem(f'{axle.name.title()}   ·   {axle.kind}',axle.name)
    toolbar.addWidget(self.selector)
    toolbar.addStretch()
    self.rig = Rig()
    for name in ('3D','Front','Top','Side'):
      toolbar.addWidget(button(name,lambda _=False,n=name:self.rig.set_camera(n)))
    left.addLayout(toolbar)
    left.addWidget(self.rig,1)
    legend = W.QHBoxLayout()
    for text,kind in [('Arms','arm'),('Steering link','steer'),('Strut / wheel axes','strut'),('Upright','upright')]:
      legend.addWidget(label('●   '+text,12,COLORS[kind]))
    left.addLayout(legend)
    left.addWidget(note('Drag a point to move it in the view plane. Click again to cycle overlapping points. '
                        'Drag the background to orbit. Scroll to zoom.'))
    right = W.QWidget()
    right.setFixedWidth(355)
    layout.addWidget(right)
    panel = W.QVBoxLayout(right)
    panel.setContentsMargins(0,0,0,0)
    panel.setSpacing(7)
    panel.addWidget(label('Wheel alignment',15,WHITE,True))
    self.rows = {}
    form = W.QFormLayout()
    for key,name,lo,hi,unit,precision,scale,step in [
        ('STATIC_CAMBER','Camber',-10,6,'°',2,1,.1),
        ('TOE_OUT','Toe rod',-5,5,'mm',3,1000,.05),
        ('ROD_LENGTH','Rod length',-100,220,'mm',2,1000,1)]:
      row = self.rows[key] = ValueRow(lo,hi,unit,precision,scale,step)
      row.slider.setMinimumWidth(94)
      row.edited.connect(lambda v,k=key:self.change(k,v))
      row.setToolTip(key+' in suspensions.ini')
      form.addRow(name,row)
    self.target = ValueRow(0,400,'mm',1,1000,1)
    self.target.slider.setMinimumWidth(94)
    self.target.edited.connect(self.set_height)
    self.target.setToolTip('Estimate ground clearance at the ride pickup. Adjusts ROD_LENGTH using the static spring sag.')
    form.addRow('Ride height ≈',self.target)
    panel.addLayout(form)
    self.summary = note('')
    panel.addWidget(self.summary)
    self.alignment = Alignment()
    panel.addWidget(self.alignment)
    panel.addWidget(note('Estimated height at the ride pickup assumes 1:1 rod travel. '
                         'Positive toe rod shows toe-out. Verify loaded alignment in AC.'))
    panel.addSpacing(5)
    panel.addWidget(label('Mounting point',15,WHITE,True))
    self.pick = W.QComboBox()
    panel.addWidget(self.pick)
    self.coords = []
    coords = W.QHBoxLayout()
    for i,axis in enumerate('XYZ'):
      box = W.QDoubleSpinBox()
      box.setRange(-9990,9990)
      box.setDecimals(3)
      box.setSingleStep(1.)
      box.setKeyboardTracking(False)
      box.setPrefix(axis+'  ')
      box.valueChanged.connect(lambda value,index=i:self.set_point(index,value))
      coords.addWidget(box)
      self.coords.append(box)
    panel.addLayout(coords)
    self.coords_info = note('')
    panel.addWidget(self.coords_info)
    actions = W.QHBoxLayout()
    self.reset_point = button('Reset point',self.restore_point)
    actions.addWidget(self.reset_point)
    actions.addWidget(button('Reset axle',self.restore_axle))
    panel.addLayout(actions)
    panel.addWidget(label('Pending edits',13,WHITE,True))
    self.edits = W.QListWidget()
    self.edits.setAlternatingRowColors(True)
    self.edits.setMinimumHeight(68)
    panel.addWidget(self.edits,1)
    self.selector.currentIndexChanged.connect(self.switch)
    self.rig.picked.connect(self.pick.setCurrentText)
    self.rig.moved.connect(self.redraw)
    self.pick.currentTextChanged.connect(self.redraw)
    self.switch()

  def switch(self):
    self.axle = self.rig.axle = self.model.axles[self.selector.currentData()]
    self.rig.hover,self.rig.drag = '',None
    self.rig.zoom = 1.
    for key,row in self.rows.items():
      row.setEnabled(key in self.axle.values)
      row.set_value(self.axle.values.get(key,0))
    with C.QSignalBlocker(self.pick):
      self.pick.clear()
      self.pick.addItems(self.axle.points)
    self.pick.setEnabled(bool(self.axle.points))
    self.redraw()

  def change(self,key,value):
    self.axle.values[key] = round(value,7)
    self.redraw()

  def set_height(self,value):
    a = self.axle
    if a.height() is not None and 'ROD_LENGTH' in a.values:
      row = self.rows['ROD_LENGTH']
      rod = a.values['ROD_LENGTH']+value-a.height()
      row.set_value(max(row.spin.minimum()/1000,min(row.spin.maximum()/1000,rod)))
      self.change('ROD_LENGTH',row.value())

  def set_point(self,index,value):
    point = self.pick.currentText()
    if point:
      xyz = list(self.axle.values[point])
      xyz[index] = round(value/1000,6)
      self.axle.values[point] = tuple(xyz)
      self.redraw()

  def restore_point(self):
    key = self.pick.currentText()
    if key:
      self.axle.values[key] = self.axle.start[key]
      self.redraw()

  def restore_axle(self):
    self.axle.values = self.axle.start.copy()
    self.switch()

  def redraw(self):
    a = self.axle
    self.alignment.axle = a
    self.alignment.update()
    self.rig.selected = key = self.pick.currentText()
    self.reset_point.setEnabled(bool(key and a.values[key]!=a.start[key]))
    for i,box in enumerate(self.coords):
      box.setEnabled(bool(key))
      with C.QSignalBlocker(box):
        box.setValue(a.values[key][i]*1000 if key else 0)
    self.coords_info.setText(('Millimetres from axle centre.' if a.solid else
                             'Millimetres from hub. X inward, Y up, Z forward.') if key else
                             'No supported arm coordinates. Only available settings can be edited.')
    info = [f'Toe ≈ {math.degrees(a.toe()):+.2f}°',f'Lift {a.lift*1000:+.1f} mm']
    height = a.height()
    self.target.setEnabled(height is not None and 'ROD_LENGTH' in a.values)
    if self.target.isEnabled():
      spin = self.rows['ROD_LENGTH'].spin
      baseline = (height-a.values['ROD_LENGTH'])*1000
      with C.QSignalBlocker(self.target.spin):
        self.target.set_range(baseline+spin.minimum(),baseline+spin.maximum())
      self.target.set_value(height)
    else:
      self.target.set_value(0.)
      info.append('Ride pickup unavailable')
    if a.estimated_tyre:
      info.append('Assumed tyre size')
    if a.issues:
      info.append('Unavailable: '+', '.join(a.issues))
    self.summary.setText('   ·   '.join(info))
    self.edits.clear()
    for section,name,old,new in self.model.changes():
      if name in FIELDS:
        scale,unit = (1,'°') if name=='STATIC_CAMBER' else (1000,' mm')
        summary = f'{old*scale:g} → {new*scale:g}{unit}'
      else:
        summary = f'{math.dist(old,new)*1000:.2f} mm moved'
      self.edits.addItem(f'{section.title()} · {name}    {summary}')
    self.rig.update()
    self.changed.emit()
