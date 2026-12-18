"""A throttle and gearbox test driving the selected car's FMOD event."""
import json
import math
from pathlib import Path
import sys

from PySide6 import QtCore as C, QtGui as G, QtWidgets as W
from PySide6.QtCore import Qt

from .. import audio_preview,car_audio as audio
from ..vehicle_dynamics import EngineTest,PS
from .dyno import CYAN,MUTED,ORANGE,PANEL,WHITE,Stat,button,label,note
from .wheel_window import ValueRow


class Instruments(W.QWidget):
  def __init__(self,sim):
    super().__init__()
    self.sim = sim
    self.setMinimumSize(440,260)
    self.running = False

  def paintEvent(self,_event):
    p = G.QPainter(self)
    try:
      p.fillRect(self.rect(),G.QColor(PANEL))
      p.setRenderHint(G.QPainter.Antialiasing)
      scale = min(self.width()/660,self.height()/350)
      p.translate((self.width()-660*scale)/2,(self.height()-350*scale)/2)
      p.scale(scale,scale)
      def write(x,y,text,size,color=WHITE,weight=500):
        font = p.font()
        font.setPixelSize(size)
        font.setWeight(G.QFont.Weight(weight))
        p.setFont(font)
        p.setPen(G.QColor(color))
        p.drawText(C.QRectF(x-125,y-size,250,2*size),Qt.AlignCenter,text)
      sim = self.sim
      limit = sim.engine.limit
      rpm = sim.rpm if self.running or sim.elapsed>0 else 0
      red = '#ff525b'
      region = C.QRectF(39,31,292,292)
      for s,span,color in ((0,1,'#343c47'),(.90,.10,'#823841'),
                           (0,rpm/limit,red if rpm>.93*limit else ORANGE)):
        if span:
          p.setPen(G.QPen(G.QColor(color),12,Qt.SolidLine,Qt.FlatCap))
          p.drawArc(region,round((220-260*s)*16),round(-260*span*16))
      ticks = max(4,min(14,round(limit/1000)))
      for i in range(ticks*5+1):
        a = math.radians(220-260*i/(ticks*5))
        def at(r):
          return C.QPointF(185+math.cos(a)*r,177-math.sin(a)*r)
        p.setPen(G.QPen(G.QColor(MUTED),1 if i%5 else 2))
        p.drawLine(at(135),at(130 if i%5 else 122))
        if i%5==0:
          pt = at(107)
          n = limit*i/(ticks*5000)
          write(pt.x(),pt.y(),f'{round(n,1):g}',13,MUTED)
      write(185,168,f'{rpm:,.0f}',44,WHITE,700)
      write(185,205,'RPM',14,MUTED)
      state = ('IGNITION OFF' if not self.running and not sim.elapsed else 'PAUSED' if not self.running else
               'SHIFT' if sim.shift_left else 'LIMITER' if sim.cut else 'IN GEAR' if sim.gear else 'NEUTRAL')
      write(185,282,state,14,red if sim.cut else CYAN,600)
      write(493,61,'GEAR',14,MUTED)
      write(493,130,str(sim.gear or 'N'),82,ORANGE,700)
      write(493,239,f'{sim.speed*3.6:.1f}',56,WHITE,700)
      write(493,288,'km/h',18,MUTED)
    finally:
      p.end()


class EngineBench(W.QWidget):
  def __init__(self,engine,road,folder,game,*,sound=None,silent=False):
    super().__init__()
    self.sim = EngineTest(engine,road)
    self.bank = self.proc = None
    self.game,self.silent = game,silent
    problem = ''
    try:
      if sound is not None:
        self.bank,self.values = sound.bank,sound.values.copy()
        problem = sound.project.problem
      else:
        source = audio.SoundProject(folder,game)
        self.bank,self.values = source.current,source.mix.values
        problem = source.problem
    except (ValueError,OSError) as exc:
      problem = str(exc)
    self.timer = C.QTimer(self,interval=25)
    self.timer.timeout.connect(self.tick)
    self.clock = C.QElapsedTimer()
    self.pressed = set()
    root = W.QHBoxLayout(self)
    root.setContentsMargins(14,14,14,14)
    root.setSpacing(18)
    left = W.QVBoxLayout()
    root.addLayout(left,1)
    self.cluster = Instruments(self.sim)
    left.addWidget(self.cluster,1)
    self.metrics = [Stat('Power',ORANGE),Stat('Torque',CYAN),Stat('Throttle'),Stat('Brake')]
    row = W.QHBoxLayout()
    for metric in self.metrics:
      row.addWidget(metric,1)
    left.addLayout(row)
    left.addWidget(note('Hold W for full throttle and S for the brake. Shift with Q / E or use N for neutral. '
                        'This bench uses the road estimates in Dyno. Clutch engagement is simulated.'))
    side = W.QWidget()
    side.setFixedWidth(328)
    root.addWidget(side)
    panel = W.QVBoxLayout(side)
    panel.setContentsMargins(0,0,0,0)
    panel.setSpacing(9)
    actions = W.QHBoxLayout()
    self.start = button('Start engine',self.toggle)
    self.start.setStyleSheet('background:palette(highlight);color:palette(highlighted-text);font-weight:bold;')
    self.start.setMinimumHeight(36)
    actions.addWidget(self.start,2)
    actions.addWidget(button('Reset',self.reset),1)
    panel.addLayout(actions)
    panel.addWidget(label('Transmission',15,WHITE,True))
    shifts = W.QHBoxLayout()
    self.down = button('−   Down  Q',lambda:self.shift(-1))
    neutral = button('N',lambda:self.shift(0))
    self.up = button('+   Up  E',lambda:self.shift(1))
    for b in (self.down,neutral,self.up):
      shifts.addWidget(b)
      b.setEnabled(bool(road))
    panel.addLayout(shifts)
    self.automatic = W.QCheckBox('Automatic shifts after first gear')
    self.automatic.setEnabled(bool(road))
    panel.addWidget(self.automatic)
    self.hint = note('Select first gear to pull away.' if road else 'No valid driveline. Neutral revs only.')
    panel.addWidget(self.hint)
    self.throttle = ValueRow(0,100,'%',0,100)
    self.brake = ValueRow(0,100,'%',0,100)
    self.brake.setEnabled(bool(road))
    for title,control in [('Throttle',self.throttle),('Brake',self.brake)]:
      panel.addWidget(label(title,13))
      panel.addWidget(control)
    panel.addStretch()
    panel.addWidget(label('Engine sound',15,WHITE,True))
    self.channels = W.QComboBox()
    self.channels.addItem('Muted',None)
    for name,key in zip(('Exterior','Cockpit'),audio.ENGINES):
      if self.bank and key in self.bank.events and self.game:
        self.channels.addItem(name,key)
    self.channels.setCurrentIndex(1 if self.channels.count()>1 else 0)
    self.channels.currentIndexChanged.connect(self.change_channel)
    panel.addWidget(self.channels)
    self.volume = ValueRow(0,50,'%',0,100)
    self.volume.set_value(.12)
    self.volume.setEnabled(bool(self.channels.currentData()))
    panel.addWidget(label('Monitor volume',12))
    panel.addWidget(self.volume)
    self.default = ((self.bank.path.name if self.game else 'Set the Assetto Corsa folder for sound.')
                    if self.bank else problem or 'Missing car sound bank.')
    self.status = note(self.default)
    panel.addWidget(self.status)
    self.readings()

  def shift(self,step):
    target = self.sim.gear+step if step else 0
    if self.sim.shift_to(target):
      self.hint.setText('Free revs in neutral.' if target==0 else
                        'Gear selected. Use the throttle to accelerate.')
    else:
      self.hint.setText('Shift unavailable. Check engine speed and gear range.')
    self.readings()

  def eventFilter(self,obj,event):
    if not self.timer.isActive():
      return False
    kind = event.type()
    if kind==C.QEvent.WindowDeactivate and obj is self.window():
      self.pause()
      return False
    if kind not in (C.QEvent.KeyPress,C.QEvent.KeyRelease):
      return False
    key = event.key()
    if key not in (Qt.Key_W,Qt.Key_S,Qt.Key_N,Qt.Key_E,Qt.Key_Q) or event.modifiers() & (
        Qt.ControlModifier|Qt.AltModifier|Qt.MetaModifier):
      return False
    if not event.isAutoRepeat():
      if kind==C.QEvent.KeyRelease:
        self.pressed.discard(key)
      elif key in (Qt.Key_W,Qt.Key_S):
        self.pressed.add(key)
      else:
        self.shift({Qt.Key_N:0,Qt.Key_Q:-1,Qt.Key_E:1}[key])
    return True

  def toggle(self):
    if self.timer.isActive():
      self.pause()
      return
    self.cluster.running = True
    self.start.setText('Pause')
    W.QApplication.instance().installEventFilter(self)
    self.clock.start()
    self.timer.start()
    self.change_channel()
    self.readings()

  def pause(self):
    self.timer.stop()
    self.cluster.running = False
    W.QApplication.instance().removeEventFilter(self)
    self.pressed.clear()
    self.stop_sound()
    self.start.setText('Resume' if self.sim.elapsed else 'Start engine')
    self.cluster.update()

  def reset(self):
    self.sim = self.cluster.sim = EngineTest(self.sim.engine,self.sim.road)
    self.pause()
    self.throttle.set_value(0)
    self.brake.set_value(0)
    self.status.setText(self.default)
    self.readings()

  def tick(self):
    throttle = 1. if Qt.Key_W in self.pressed else self.throttle.value()
    brake = 1. if Qt.Key_S in self.pressed else self.brake.value()
    self.sim.advance(self.clock.restart()/1000,throttle,brake,self.automatic.isChecked())
    self.readings()
    self.send()

  def readings(self):
    sim = self.sim
    torque = sim.engine.torque(sim.rpm,bool(sim.gear and sim.road.boost),sim.gear)*sim.gas
    self.metrics[0].set(f'{torque*sim.rpm*PS:.0f} PS','Estimated')
    self.metrics[1].set(f'{torque:.0f} N·m','Estimated')
    self.metrics[2].set(f'{sim.gas*100:.0f}%','W to hold')
    self.metrics[3].set(f'{100 if Qt.Key_S in self.pressed else self.brake.value()*100:.0f}%','S to hold')
    self.down.setEnabled(bool(sim.gear))
    self.up.setEnabled(bool(sim.road and sim.gear<len(sim.road.ratios)))
    self.cluster.update()

  def change_channel(self):
    event = self.channels.currentData()
    self.volume.setEnabled(bool(event))
    if not event:
      self.stop_sound()
      return
    if not self.timer.isActive() or self.proc:
      return
    proc = self.proc = C.QProcess(self)
    proc.started.connect(self.send)
    proc.readyReadStandardOutput.connect(lambda:self.read(proc))
    proc.finished.connect(lambda *_:self.ended(proc))
    proc.errorOccurred.connect(lambda *_:self.ended(proc))
    self.status.setText('Loading '+self.bank.path.name+'…')
    args = ['-I','-B','-u',str(Path(audio_preview.__file__).resolve()),str(self.game),str(self.bank.path)]
    if self.silent:
      args.append('--silent')
    proc.start(sys.executable,args)

  def send(self):
    key = self.channels.currentData()
    if key and self.proc and self.proc.state()==C.QProcess.Running and self.proc.bytesToWrite()<1024:
      command = dict(guid=self.bank.events[key],rpm=self.sim.rpm,gas=self.sim.gas,
                     volume=self.volume.value()*self.values[audio.VOLUME,key],
                     pitch=self.values[audio.PITCH,key])
      self.proc.write((json.dumps(command)+'\n').encode())

  def read(self,proc):
    while self.proc is proc and proc.canReadLine():
      try:
        result = json.loads(bytes(proc.readLine()))
      except ValueError:
        continue
      if 'error' in result:
        self.stop_sound()
        self.status.setText(result['error'])
      elif 'playing' in result:
        self.status.setText(self.default if {'rpm','rpms'} & set(result['playing']) else
                            'This engine event has no RPM parameter.')

  def ended(self,proc):
    self.read(proc)
    if self.proc is proc:
      self.stop_sound()
      self.status.setText('FMOD stopped. Check the bank and AC installation.')

  def stop_sound(self):
    proc,self.proc = self.proc,None
    if proc:
      proc.closeWriteChannel()
      if not proc.waitForFinished(800):
        proc.kill()
        proc.waitForFinished(500)
      proc.deleteLater()
    self.status.setText(self.default)
