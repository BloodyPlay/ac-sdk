"""Interactive power and torque plots with a linked acceleration estimate."""
import math
from PySide6 import QtCore as C, QtGui as G, QtWidgets as W
from PySide6.QtCore import Qt

ORANGE = '#ff9257'
CYAN = '#68d7e9'
MUTED = '#a4b3c2'
WHITE = '#eaf2f8'
PANEL = '#191d23'


def label(text='',size=12,color=WHITE,bold=False):
  w = W.QLabel(text)
  w.setTextFormat(Qt.PlainText)
  w.setStyleSheet(f'color:{color};font-size:{size}px;font-weight:{600 if bold else 400}')
  return w


def note(text):
  w = label(text,12,MUTED)
  w.setWordWrap(True)
  return w


def button(text,slot):
  b = W.QPushButton(text)
  b.setAutoDefault(False)
  b.setMinimumHeight(28)
  b.clicked.connect(slot)
  return b


class Stat(W.QFrame):
  def __init__(self,title,color=WHITE):
    super().__init__()
    self.setObjectName('metric')
    self.setStyleSheet(f'QFrame#metric {{background:{PANEL};border-radius:5px}}')
    box = W.QVBoxLayout(self)
    box.setContentsMargins(14,10,14,10)
    box.setSpacing(3)
    self.title = label(title,12,MUTED)
    self.value = label('—',23,color,True)
    self.hint = label('',11,MUTED)
    for w in (self.title,self.value,self.hint):
      box.addWidget(w)

  def set(self,value,hint=''):
    self.value.setText(value)
    self.hint.setText(hint)


def _ceiling(extent):
  unit = 10**math.floor(math.log10(max(.001,extent/5)))
  return math.ceil(extent/(5*unit))*5*unit


class Plot(W.QWidget):
  def __init__(self):
    super().__init__()
    self.setMinimumSize(420,265)
    self.setMouseTracking(True)
    self.setCursor(Qt.CrossCursor)
    self.cursor_x = .55
    self.paths = []
    self.running = False

  def plot(self,paths,xtitle,markers=()):
    self.paths,self.xtitle,self.markers = paths,xtitle,markers
    self.xmax = paths[0][2][-1][0] or 1
    self.update()

  def mouseMoveEvent(self,event):
    if not self.running:
      self.cursor_x = max(0,min(1,(event.position().x()-64)/(self.width()-128)))
      self.update()

  def paintEvent(self,event):
    p = G.QPainter(self)
    try:
      p.fillRect(self.rect(),G.QColor(PANEL))
      if self.paths:
        self.draw(p)
    finally:
      p.end()

  def draw(self,p):
    p.setRenderHint(G.QPainter.Antialiasing)
    box = C.QRectF(64,68,self.width()-128,self.height()-114)
    font = p.font()
    font.setPixelSize(12)
    p.setFont(font)
    def text(x,y,w,s,color=MUTED,align=Qt.AlignCenter):
      p.setPen(G.QColor(color))
      p.drawText(C.QRectF(x,y,w,20),align|Qt.AlignVCenter,s)
    for i in range(6):
      y = box.bottom()-i*box.height()/5
      x = box.left()+i*box.width()/5
      p.setPen(G.QPen(G.QColor('#303945'),1))
      p.drawLine(C.QPointF(box.left(),y),C.QPointF(box.right(),y))
      p.drawLine(C.QPointF(x,box.top()),C.QPointF(x,box.bottom()))
      text(x-45,box.bottom()+6,90,f'{self.xmax*i/5:.0f}')
    x_at = lambda x:box.left()+box.width()*x/self.xmax
    for x,s in self.markers:
      px = x_at(x)
      p.setPen(G.QPen(G.QColor('#718495'),1,Qt.DashLine))
      p.drawLine(C.QPointF(px,box.top()),C.QPointF(px,box.bottom()))
      text(px-35,box.top()-23,70,s)
    cursor = box.left()+box.width()*self.cursor_x
    p.setPen(G.QPen(G.QColor('#85929f'),1,Qt.DotLine))
    p.drawLine(C.QPointF(cursor,box.top()),C.QPointF(cursor,box.bottom()))
    readout = f'{self.xmax*self.cursor_x:.2f} s' if self.xtitle=='s' else f'{self.xmax*self.cursor_x:.0f} rpm'
    text(box.left(),14,box.width(),readout,WHITE)
    for i,(units,color,points) in enumerate(self.paths):
      high = _ceiling(max(1,max(y for x,y in points)))
      low = min(0,min(y for x,y in points))
      if low<0:
        low = -_ceiling(-low)
      point = lambda x,y:C.QPointF(x_at(x),box.bottom()-(y-low)/(high-low)*box.height())
      if units=='gear':
        high = max(1,max(y for x,y in points))
        ticks = range(1,high+1,2 if high>10 else 1)
      else:
        ticks = (low+(high-low)*tick/5 for tick in range(6))
      for value in ticks:
        y = box.bottom()-(value-low)*box.height()/(high-low)
        text(4 if not i else box.right()+5,y-10,52,f'{value:g}',color,Qt.AlignRight if not i else Qt.AlignLeft)
      path = G.QPainterPath(point(*points[0]))
      sample = points[0][1]
      prev = points[0]
      at = self.cursor_x*self.xmax
      for x,y in points[1:]:
        path.lineTo(point(x,y))
        if prev[0]<=at<=x:
          sample = prev[1]+(y-prev[1])*(at-prev[0])/max(.000001,x-prev[0])
        prev = x,y
      p.setPen(G.QPen(G.QColor(color),2.6))
      p.drawPath(path)
      p.setBrush(G.QColor(color))
      if at>=points[0][0]:
        p.drawEllipse(point(at,sample),4,4)
      p.setBrush(Qt.NoBrush)
      count = f'{sample:.1f}' if at>=points[0][0] else '—'
      font.setBold(True)
      font.setPixelSize(14)
      p.setFont(font)
      title = f'Gear {int(sample)}' if units=='gear' else f'{count} {units}'
      text(18,14,self.width()-36,title,color,Qt.AlignRight if i else Qt.AlignLeft)
      font.setBold(False)
      font.setPixelSize(12)
      p.setFont(font)


class Dyno(W.QWidget):
  def __init__(self,engine,road,error=''):
    super().__init__()
    self.engine,self.road = engine,road
    self.clock = C.QElapsedTimer()
    self.timer = C.QTimer(self,interval=20)
    self.timer.timeout.connect(self.step)
    self.delay = C.QTimer(self,interval=110,singleShot=True)
    self.delay.timeout.connect(self.refresh)
    root = W.QVBoxLayout(self)
    root.setContentsMargins(13,14,13,12)
    root.setSpacing(13)
    row = W.QHBoxLayout()
    self.cards = []
    for title,color in [('Peak power',ORANGE),('Peak torque',CYAN),('0–100 km/h',WHITE),
                        ('100–200 km/h',WHITE),('Top speed',WHITE)]:
      self.cards.append(Stat(title,color))
      row.addWidget(self.cards[-1],1)
    root.addLayout(row)
    main = W.QHBoxLayout()
    root.addLayout(main,1)
    left = W.QVBoxLayout()
    main.addLayout(left,1)
    controls = W.QHBoxLayout()
    self.mode = W.QComboBox()
    self.mode.addItem('Power & torque')
    if road:
      self.mode.addItem('Speed & gear')
    self.mode.currentIndexChanged.connect(self.plot)
    controls.addWidget(self.mode)
    self.wheel = W.QCheckBox('After driveline loss')
    self.wheel.setEnabled(bool(road))
    self.wheel.setToolTip('Estimate output after losses, before multiplying by gear ratio.')
    self.wheel.toggled.connect(self.refresh)
    controls.addWidget(self.wheel)
    self.boost = W.QCheckBox('Estimated boost')
    self.boost.setChecked(bool(engine.turbos))
    self.boost.setVisible(engine.curve.turbo)
    self.boost.setEnabled(bool(engine.turbos))
    self.boost.toggled.connect(self.refresh)
    controls.addWidget(self.boost)
    self.gear = W.QComboBox()
    self.gear.setVisible(bool(engine.geared and road))
    if road:
      self.gear.addItems([f'Gear {i+1}' for i in range(len(road.ratios))])
      self.gear.setCurrentIndex(len(road.ratios)-1)
      self.gear.setToolTip('Gear to use for boost on the power plot. The road test uses each gear in turn.')
      self.gear.currentIndexChanged.connect(self.refresh)
    controls.addWidget(self.gear)
    controls.addStretch()
    self.run = button('Run sweep',self.sweep)
    controls.addWidget(self.run)
    left.addLayout(controls)
    self.graph = Plot()
    left.addWidget(self.graph,1)
    self.source = note('')
    left.addWidget(self.source)
    right = W.QWidget()
    right.setFixedWidth(310)
    main.addWidget(right)
    panel = W.QVBoxLayout(right)
    panel.setContentsMargins(6,0,0,0)
    self.settings = {}
    if road:
      panel.addWidget(label('Road estimates',15,WHITE,True))
      self.gears = W.QTreeWidget()
      self.gears.setHeaderLabels(['Gear','Ratio','At limiter','After shift'])
      self.gears.setRootIsDecorated(False)
      self.gears.setAlternatingRowColors(True)
      self.gears.setMinimumHeight(85)
      for i,w in enumerate((46,56,86)):
        self.gears.setColumnWidth(i,w)
      for gear,ratio in enumerate(road.ratios,1):
        speed = road.ceiling(gear)
        drop = f'{road.rpm(speed,gear+1):.0f} rpm' if gear<len(road.ratios) else '—'
        self.gears.addTopLevelItem(W.QTreeWidgetItem([str(gear),f'{ratio:g}',f'{speed*3.6:.0f} km/h',drop]))
      panel.addWidget(self.gears,1)
      panel.addWidget(note(f'{road.drive}   ·   {road.radius*1000:.0f} mm radius   ·   {road.final:g} final drive'))
      form = W.QFormLayout()
      for attr,title,lo,hi,scale,unit,step,prec in [
          ('mass','Mass incl. fuel',50,53000,1,'kg',5,1),
          ('cda','Drag area · CdA',.02,12,1,'m²',.01,3),
          ('mu','Longitudinal grip',.1,4,1,'',.05,2),
          ('efficiency','Driveline efficiency',10,100,100,'%',1,1),
          ('shift','Upshift delay',0,2000,1000,'ms',10,0),
          ('launch','Launch',engine.idle,engine.limit,1,'rpm',100,0)]:
        box = W.QDoubleSpinBox()
        box.setDecimals(prec)
        box.setRange(lo,hi)
        box.setSingleStep(step)
        box.setSuffix(' '+unit if unit else '')
        box.setKeyboardTracking(False)
        value = getattr(road,attr)
        box.setValue(value*scale)
        self.settings[attr] = box,value,scale
        box.valueChanged.connect(lambda *_:self.delay.start())
        form.addRow(title,box)
      panel.addLayout(form)
      panel.addWidget(button('Restore estimates',self.reset))
      origin = 'Fallback CdA' if road.estimated_drag else 'CdA from static aero tables'
      panel.addWidget(note(origin+'. Flat road and ideal clutch. Grip, aero and launch are estimates. '
                           'These inputs also apply to Engine test.'))
    else:
      panel.addWidget(note(error+' Power and torque remain available.'))
      panel.addStretch()
    self.refresh()

  def reset(self):
    for key,(box,value,scale) in self.settings.items():
      with C.QSignalBlocker(box):
        box.setValue(value*scale)
      setattr(self.road,key,value)
    self.refresh()

  def refresh(self):
    self.delay.stop()
    for key,(box,value,scale) in self.settings.items():
      setattr(self.road,key,box.value()/scale)
    engine,road = self.engine,self.road
    after = self.wheel.isChecked()
    self.gear.setEnabled(self.boost.isChecked())
    self.points = engine.dyno(self.boost.isChecked(),road.efficiency if after else 1,
                              max(1,self.gear.currentIndex()+1))
    rpm,_,ps = max(self.points,key=lambda p:p[2])
    revs,torque,_ = max(self.points,key=lambda p:p[1])
    self.cards[0].set(f'{ps:.1f} PS',f'{ps*.73549875:.1f} kW   ·   {rpm:.0f} rpm')
    self.cards[1].set(f'{torque:.1f} N·m',f'{revs:.0f} rpm')
    self.cards[0].title.setText('Wheel power' if after else 'Peak power')
    self.cards[1].title.setText('Torque after losses' if after else 'Peak torque')
    if road:
      road.boost = self.boost.isChecked()
      self.result = road.estimate()
      for card,t in zip(self.cards[2:4],(self.result.time100,self.result.split)):
        card.set(f'{t:.2f} s' if t is not None else '—','Estimated' if t is not None else 'Not reached')
      self.cards[4].set(f'{self.result.vmax:.1f} km/h','Estimated')
    source = f'{engine.curve.name}   ·   {engine.idle:g}–{engine.limit:g} rpm    '
    if engine.curve.turbo:
      source += ('Static boost estimate. No lag or active CSP scripts.'
                 if self.boost.isChecked() else 'Base curve without boost.' if engine.turbos
                 else 'Unsupported turbo map. All estimates use base torque only.')
    else:
      source += 'Full throttle. Hover over the graph to read values.'
    self.source.setText(source)
    self.plot()

  def plot(self):
    self.stop()
    if self.mode.currentIndex()==0:
      self.graph.plot([('PS',ORANGE,[(r,p) for r,n,p in self.points]),
                       ('N·m',CYAN,[(r,n) for r,n,p in self.points])],'rpm')
    else:
      trace = self.result.trace
      gears = []
      for t,_,g in trace:
        if gears and gears[-1][1]!=g:
          gears.append((t,gears[-1][1]))
        gears.append((t,g))
      marks = [(t,str(k)) for t,k in [(self.result.time100,100),(self.result.time200,200)] if t]
      self.graph.plot([('km/h',ORANGE,[(t,v) for t,v,g in trace]),('gear',CYAN,gears)],'s',marks)

  def sweep(self):
    if self.timer.isActive():
      self.stop()
    else:
      self.graph.running = True
      self.run.setText('Stop sweep')
      self.clock.start()
      self.timer.start()
      self.step()

  def stop(self):
    self.timer.stop()
    self.graph.running = False
    self.run.setText('Run sweep')

  def step(self):
    self.graph.cursor_x = min(1,self.clock.elapsed()/5500)
    self.graph.update()
    if self.graph.cursor_x>=1:
      self.stop()
