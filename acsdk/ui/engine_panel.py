"""Power and torque preview for the base engine map."""
from PySide6 import QtCore as C, QtGui as G, QtWidgets as W
from PySide6.QtCore import Qt
from ..engine_power import Curve,PS
from ..physics_tuning import number


class Plot(W.QWidget):
  def __init__(self):
    super().__init__()
    self.points = []
    self.setMinimumSize(360,165)

  def paintEvent(self,_event):
    p = G.QPainter(self)
    p.setRenderHint(G.QPainter.Antialiasing)
    p.fillRect(self.rect(),self.palette().base())
    if not self.points:
      p.end()
      return
    rpm = self.points[-1][0]
    top = max(max(row[1:]) for row in self.points)*1.08
    left,w,h = 56,self.width()-86,self.height()-48
    def point(x,y):
      return C.QPointF(left+w*x/rpm,18+h*(1-y/top))
    for i in range(5):
      y = i*top/4
      x = i*rpm/4
      p.setPen(self.palette().mid().color())
      p.drawLine(point(0,y),point(rpm,y))
      p.drawLine(point(x,0),point(x,top))
      p.setPen(self.palette().text().color())
      p.drawText(C.QRectF(0,point(0,y).y()-10,left-9,20),Qt.AlignRight|Qt.AlignVCenter,f'{y:.0f}')
      p.drawText(C.QRectF(point(x,0).x()-30,21+h,60,21),Qt.AlignCenter,f'{x:,.0f}')
    for index,color,style in [(1,'#969fae',Qt.DashLine),(3,'#58bed6',Qt.SolidLine),
                              (2,'#ef814d',Qt.SolidLine)]:
      pen = G.QPen(G.QColor(color),1.6 if index==1 else 2.4)
      pen.setStyle(style)
      p.setPen(pen)
      p.drawPolyline(G.QPolygonF([point(row[0],row[index]) for row in self.points]))
    p.end()


class EnginePanel(W.QWidget):
  edited = C.Signal(float)

  def __init__(self,docs):
    super().__init__()
    grid = W.QGridLayout(self)
    grid.setContentsMargins(16,14,16,12)
    grid.setSpacing(10)
    self.curve = None
    self.base = 0
    try:
      self.curve = Curve(docs)
    except ValueError as exc:
      note = W.QLabel(str(exc))
      note.setTextFormat(Qt.PlainText)
      note.setWordWrap(True)
      grid.addWidget(note)
      return
    self.slider = W.QSlider(Qt.Horizontal)
    self.slider.setRange(100,5000)
    self.slider.setAccessibleName('Engine power scale')
    self.percent = W.QDoubleSpinBox()
    self.percent.setRange(10,500)
    self.percent.setDecimals(1)
    self.percent.setSuffix(' %')
    self.target = W.QDoubleSpinBox()
    self.target.setDecimals(1)
    self.target.setSuffix(' PS')
    self.target.setToolTip('Metric horsepower at the base curve peak, before turbo boost')
    for box in (self.percent,self.target):
      box.setKeyboardTracking(False)
      box.setMinimumWidth(105)
    self.reset = W.QPushButton('Reset power')
    self.reset.setAutoDefault(False)
    grid.addWidget(W.QLabel('Engine power'),0,0)
    grid.addWidget(self.slider,0,1)
    grid.addWidget(self.percent,0,2)
    grid.addWidget(W.QLabel('Target peak'),0,3)
    grid.addWidget(self.target,0,4)
    grid.addWidget(self.reset,0,5)
    grid.setColumnStretch(1,1)
    self.stats = W.QLabel()
    self.stats.setTextFormat(Qt.RichText)
    self.stats.setWordWrap(True)
    grid.addWidget(self.stats,1,0,1,6)
    self.plot = Plot()
    grid.addWidget(self.plot,2,0,1,6)
    grid.setRowStretch(2,1)
    self.note = W.QLabel()
    self.note.setTextFormat(Qt.PlainText)
    self.note.setWordWrap(True)
    grid.addWidget(self.note,3,0,1,6)
    self.slider.valueChanged.connect(lambda value:self.edited.emit(value/1000))
    self.percent.valueChanged.connect(lambda value:self.edited.emit(value/100))
    self.target.valueChanged.connect(self._target)
    self.reset.clicked.connect(lambda:self.edited.emit(1.0))

  def _target(self,value):
    if self.base>0:
      self.edited.emit(max(.1,min(5.,value/self.base)))

  def refresh(self,active,factor,changes,rows):
    if self.curve is None:
      return
    limit = number(active,'engine.ini','ENGINE_DATA','LIMITER') or 0
    try:
      points = self.curve.samples(limit)
    except ValueError as exc:
      self.base = 0
      self.note.setText(str(exc))
      self.stats.clear()
      self.plot.points = []
      self.plot.update()
      self.target.setEnabled(False)
      if factor!=1:
        raise
      return
    self.target.setEnabled(True)
    self.base,rpm = max((x*y*PS,x) for x,y in points)
    torque,trpm = max((y,x) for x,y in points)
    with C.QSignalBlocker(self.slider),C.QSignalBlocker(self.percent),C.QSignalBlocker(self.target):
      self.slider.setValue(round(factor*1000))
      self.percent.setValue(factor*100)
      self.target.setRange(self.base*.1,self.base*5)
      self.target.setValue(self.base*factor)
    self.reset.setEnabled(factor!=1)
    self.stats.setText(f'<span style="color:#969fae">– –  Base {self.base:.1f} PS</span>'
                       f' &nbsp; · &nbsp; <b style="color:#ef814d">Power {self.base*factor:.1f} PS</b> at {rpm:,.0f} rpm'
                       f' &nbsp; · &nbsp; <b style="color:#58bed6">Torque {torque*factor:.1f} N·m</b> at {trpm:,.0f} rpm')
    self.plot.points = [(x,x*y*PS,x*y*PS*factor,max(0,y)*factor) for x,y in points]
    self.plot.update()
    self.note.setText(f'{self.curve.name}   ·   RPM along the bottom. Scales positive torque only. '
                      + ('Turbo engine. Power and torque shown before boost. Turbo controllers stay unchanged.'
                         if self.curve.turbo else 'PS is metric horsepower calculated from the torque curve.'))
    if factor!=1:
      changes[self.curve.name] = self.curve.scaled(factor,active['engine.ini'])
      rows.append((self.curve.name,'Engine','Base peak power',f'{self.base:.1f} PS',
                   f'{self.base*factor:.1f} PS'))
