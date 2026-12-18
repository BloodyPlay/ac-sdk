"""Engine audition, per-car CSP mix and optional whole-bank replacement."""
import json
from pathlib import Path
import sys

from PySide6 import QtCore as C, QtWidgets as W
from PySide6.QtCore import Qt

from .. import audio_preview
from ..car_audio import Bank, SoundProject, ENGINES, CHANNELS, VOLUME, PITCH, rev_range
from .wheel_window import ValueRow


def _label(text='',muted=False):
  label = W.QLabel(text)
  label.setTextFormat(Qt.PlainText)
  label.setWordWrap(True)
  if muted:
    label.setStyleSheet('color: palette(placeholder-text)')
  return label


def _button(text,slot):
  b = W.QPushButton(text)
  b.setAutoDefault(False)
  b.setMinimumHeight(28)
  b.clicked.connect(slot)
  return b


def _row(name,low,high,value,scale=100):
  r = ValueRow(min(low,value*scale),max(high,value*scale),'%' if scale==100 else '',
               decimals=0,scale=scale,step=1 if scale==100 else 100)
  r.slider.setMinimumWidth(84)
  r.spin.setMinimumWidth(82)
  for w in (r.slider,r.spin):
    w.setAccessibleName(name)
  r.set_value(value)
  return r


class BankPicker(W.QDialog):
  def __init__(self,parent,project):
    super().__init__(parent)
    self.project = project
    self.bank = None
    self.setWindowTitle('Choose a car sound bank')
    self.resize(540,480)
    layout = W.QVBoxLayout(self)
    search = W.QLineEdit()
    search.setPlaceholderText('Find a car by folder name…')
    search.setClearButtonEnabled(True)
    layout.addWidget(search)
    self.cars = W.QListWidget()
    self.cars.setAlternatingRowColors(True)
    layout.addWidget(self.cars)
    self.note = _label('Select a sound bank to try it in the engine preview.')
    layout.addWidget(self.note)
    buttons = W.QDialogButtonBox(W.QDialogButtonBox.Cancel)
    buttons.addButton('Browse folder…',W.QDialogButtonBox.ActionRole).clicked.connect(self._browse)
    self.use = buttons.addButton('Use in preview',W.QDialogButtonBox.AcceptRole)
    self.use.setDefault(True)
    buttons.accepted.connect(lambda:self._load(self.root/self.cars.currentItem().text()))
    buttons.rejected.connect(self.reject)
    self.cars.itemDoubleClicked.connect(lambda item:self._load(self.root/item.text()))
    layout.addWidget(buttons)
    self.root = project.game/'content/cars' if project.game else project.folder.parent
    try:
      self.cars.addItems(sorted((p.name for p in self.root.iterdir() if p!=project.folder and
                                 (p/'sfx'/(p.name+'.bank')).is_file()),key=str.lower))
    except OSError as exc:
      self.note.setText(str(exc))
    search.textChanged.connect(self._filter)
    self._filter('')

  def _filter(self,text):
    words = text.lower().replace('_',' ').split()
    first = None
    for i in range(self.cars.count()):
      item = self.cars.item(i)
      item.setHidden(not all(w in item.text().lower() for w in words))
      if first is None and not item.isHidden():
        first = item
    self.cars.setCurrentItem(first)
    self.use.setEnabled(first is not None)

  def _browse(self):
    path = W.QFileDialog.getExistingDirectory(self,'Car or sfx folder',str(self.root))
    if path:
      p = Path(path)
      self._load(p.parent if p.name.lower()=='sfx' else p)

  def _load(self,folder):
    try:
      if folder.resolve()==self.project.folder.resolve():
        raise ValueError('Choose another car or select Use current in Sound.')
      bank = Bank.load(folder,self.project.game)
      bank.retarget(self.project.folder.name)
    except (ValueError,OSError) as exc:
      self.note.setText(str(exc))
      return
    self.bank = bank
    self.accept()


class SoundWindow(W.QDialog):
  def __init__(self,parent,folder,game,*,allow_swap=True,silent=False):
    super().__init__(parent)
    self.project = p = SoundProject(folder,game)
    self.silent = silent
    self.backup = self.donor = self.process = None
    self.values = p.mix.values.copy()
    self.rows = {}
    self.flush = C.QTimer(self,interval=25,singleShot=True)
    self.flush.timeout.connect(self._send)
    self.setWindowTitle('Engine sound · '+p.folder.name)
    self.resize(808,504)
    layout = W.QVBoxLayout(self)
    layout.setContentsMargins(16,14,16,14)
    layout.setSpacing(10)
    source = W.QHBoxLayout()
    self.title = _label()
    self.title.setStyleSheet('font-size:15px; font-weight:bold')
    source.addWidget(self.title,1)
    self.restore = _button('Use current',lambda:self._source(None))
    source.addWidget(self.restore)
    choose = _button('Choose sound…',self._choose)
    choose.setEnabled(allow_swap)
    if not allow_swap:
      choose.setToolTip('Save the car folder first to replace its sound bank.')
    source.addWidget(choose)
    layout.addLayout(source)
    self.warning = _label()
    self.warning.setStyleSheet('color:palette(highlight)')
    layout.addWidget(self.warning)

    preview = W.QGroupBox('Engine preview')
    grid = W.QGridLayout(preview)
    grid.setContentsMargins(14,14,14,12)
    grid.setHorizontalSpacing(12)
    controls = W.QHBoxLayout()
    self.views = W.QButtonGroup(self)
    for i,name in enumerate(('Exterior','Cockpit')):
      b = _button(name,self._send)
      b.setCheckable(True)
      b.setStyleSheet('QPushButton:checked {background: palette(highlight); color: palette(highlighted-text); font-weight:bold;}')
      b.setMinimumWidth(96)
      self.views.addButton(b,i)
      controls.addWidget(b)
    self.views.button(0).setChecked(True)
    controls.addStretch()
    self.low,self.high = rev_range(folder)
    self.sweep = C.QTimer(self,interval=30)
    self.sweep.timeout.connect(self._step)
    self.clock = C.QElapsedTimer()
    self.rev = _button(f'Rev to {self.high} RPM',self._rev)
    self.rev.setToolTip('Play a short throttle sweep using the saved engine range. Falls back to 900–7000 RPM.')
    controls.addWidget(self.rev)
    controls.addWidget(_button('Engine test…',self._bench))
    self.play = _button('Play engine',self._toggle)
    self.play.setMinimumWidth(120)
    controls.addWidget(self.play)
    grid.addLayout(controls,0,0,1,4)
    self.rpm = _row('RPM',min(500,self.low),max(10000,self.high),1800,1)
    self.gas = _row('Throttle',0,100,.25)
    self.level = _row('Preview level',0,50,.15)
    for row,col,name,control in ((1,0,'RPM',self.rpm),(1,2,'Throttle',self.gas),(2,2,'Monitor',self.level)):
      grid.addWidget(W.QLabel(name),row,col)
      grid.addWidget(control,row,col+1)
      control.edited.connect(self._queue)
    grid.setColumnStretch(1,1)
    grid.setColumnStretch(3,1)
    self.status = _label('',True)
    grid.addWidget(self.status,2,0,1,2)
    self.level.setToolTip('Preview volume only. This does not change your game mix.')
    layout.addWidget(preview)

    tabs = W.QTabWidget()
    engine = W.QWidget()
    columns = W.QHBoxLayout(engine)
    columns.setSpacing(12)
    for channel,name in zip(ENGINES,('Exterior','Cockpit')):
      box = W.QGroupBox(name)
      form = W.QGridLayout(box)
      form.setVerticalSpacing(12)
      self._channel(form,0,'Volume',VOLUME,channel)
      self._channel(form,1,'Pitch',PITCH,channel)
      columns.addWidget(box)
    tabs.addTab(engine,'Engine')
    other = W.QWidget()
    extras = W.QHBoxLayout(other)
    extras.setSpacing(18)
    self.effects = {}
    for start in (0,4):
      form = W.QGridLayout()
      for i,(key,name) in enumerate(list(CHANNELS.items())[start:start+4]):
        self.effects[key] = self._channel(form,i,name,VOLUME,key)
      form.setRowStretch(4,1)
      extras.addLayout(form,1)
    tabs.addTab(other,'Other sounds · in game')
    layout.addWidget(tabs,1)
    note = 'In-game volume and pitch require CSP. 100% keeps the original sound. Preview uses the bank without game effects.'
    if p.mix.locked:
      note += ' Custom expressions and duplicate settings are read-only.'
    layout.addWidget(_label(note,True))
    actions = W.QHBoxLayout()
    actions.addWidget(_button('Reset to 100%',lambda:self._reset(True)))
    actions.addWidget(_button('Undo mix',lambda:self._reset(False)))
    actions.addStretch()
    actions.addWidget(_button('Cancel',self.reject))
    self.save_btn = _button('Save sound',self._save)
    self.save_btn.setMinimumWidth(152)
    self.save_btn.setStyleSheet('QPushButton:enabled {background:palette(highlight); color:palette(highlighted-text); font-weight:bold;}')
    actions.addWidget(self.save_btn)
    layout.addLayout(actions)
    self._source(None)

  def _channel(self,grid,i,name,section,event):
    key = section,event
    label = W.QLabel(name)
    grid.addWidget(label,i,0)
    low,high = (50,150) if section==PITCH else (0,200)
    row = self.rows[key] = _row(event+' '+name,low,high,self.values[key])
    grid.addWidget(row,i,1)
    grid.setColumnStretch(1,1)
    reset = W.QToolButton()
    reset.setText('↶')
    reset.setToolTip('Restore saved value')
    reset.setAutoRaise(True)
    reset.clicked.connect(lambda:self._edit(key,self.project.mix.values[key]))
    grid.addWidget(reset,i,2)
    row.edited.connect(lambda v:self._edit(key,v))
    if key in self.project.mix.locked:
      row.setDisabled(True)
      reset.setDisabled(True)
      row.spin.setSpecialValueText('Custom')
      row.spin.setMinimum(row.spin.value())
      row.setToolTip('Custom or duplicate CSP entry. Preserved on save.')
    return label

  def _edit(self,key,value):
    self.values[key] = value
    if self.rows[key].value()!=value:
      self.rows[key].set_value(value)
    self._refresh()
    self._queue()

  def _reset(self,defaults):
    for key in self.rows:
      if key not in self.project.mix.locked:
        self._edit(key,1. if defaults else self.project.mix.values[key])

  def _refresh(self):
    self.save_btn.setEnabled(self.donor is not None or self.values!=self.project.mix.values)
    for key,row in self.rows.items():
      row.spin.setStyleSheet('color:palette(highlight)' if self.values[key]!=self.project.mix.values[key] else '')

  def _choose(self):
    picker = BankPicker(self,self.project)
    if picker.exec()==W.QDialog.Accepted:
      self._source(picker.bank)
    picker.deleteLater()

  def _source(self,donor):
    self._stop()
    self.donor = donor
    self.bank = donor or self.project.current
    self.title.setText(self.bank.path.name if self.bank else self.project.folder.name)
    self.title.setToolTip(str(self.bank.path if self.bank else self.project.folder))
    self.restore.setVisible(bool(donor))
    self.warning.setVisible(bool(donor))
    self.warning.setText('Saving replaces the entire sound bank, including non-engine sounds. The previous files will be backed up.')
    self.save_btn.setText('Replace sound bank' if donor else 'Save sound')
    events = self.bank.events if self.bank else {}
    for i,ch in enumerate(ENGINES):
      self.views.button(i).setEnabled(ch in events)
    if ENGINES[self.views.checkedId()] not in events and events:
      self.views.button(1).setChecked(True)
    for key,label in self.effects.items():
      missing = self.bank and key not in events
      label.setStyleSheet('color:palette(placeholder-text)' if missing else '')
      label.setToolTip('No matching event in this bank.' if missing else key)
    ok = bool(self.bank and self.project.game)
    self.play.setEnabled(ok)
    self.rev.setEnabled(False)
    self.idle = ('Monitor changes preview volume only.' if ok else
                 'Set the Assetto Corsa folder to preview.' if self.bank else self.project.problem)
    self.status.setText(self.idle)
    self._refresh()

  def _queue(self):
    if self.process and not self.flush.isActive():
      self.flush.start()

  def _bench(self):
    from .vehicle_lab import open_lab
    self._stop()
    self.status.setText(self.idle)
    open_lab(self.parent(),'test',sound=self)

  def _rev(self):
    if self.sweep.isActive():
      self._end_rev()
      self._send()
      return
    self.before = self.rpm.value(),self.gas.value()
    self.rev.setText('End rev')
    self.rpm.setDisabled(True)
    self.gas.setDisabled(True)
    self.clock.start()
    self.sweep.start()
    self._step()

  def _step(self):
    t = self.clock.elapsed()/1000
    if t>=4:
      self._end_rev()
    else:
      fraction = t/2.5 if t<2.5 else ((4-t)/1.5)**2
      self.rpm.set_value(self.low+fraction*(self.high-self.low))
      self.gas.set_value(min(1,t*5) if t<2.5 else 0)
    self._send()

  def _end_rev(self):
    if self.sweep.isActive():
      self.sweep.stop()
      self.rpm.set_value(self.before[0])
      self.gas.set_value(self.before[1])
      self.rpm.setEnabled(self.has_rpm)
      self.gas.setEnabled(self.has_gas)
      self.rev.setText(f'Rev to {self.high} RPM')

  def _send(self):
    proc = self.process
    if not proc or proc.state()!=C.QProcess.Running:
      return
    event = ENGINES[self.views.checkedId()]
    request = dict(guid=self.bank.events[event],rpm=self.rpm.value(),gas=self.gas.value(),
                   volume=self.level.value()*self.values[VOLUME,event],pitch=self.values[PITCH,event])
    proc.write((json.dumps(request)+'\n').encode())

  def _toggle(self):
    if self.process:
      self._stop()
      self.status.setText(self.idle)
      return
    proc = self.process = C.QProcess(self)
    proc.started.connect(self._send)
    proc.readyReadStandardOutput.connect(lambda:self._read(proc))
    proc.finished.connect(lambda *_:self._ended(proc))
    proc.errorOccurred.connect(lambda *_:self._ended(proc))
    self.status.setText('Loading bank…')
    self.play.setText('Stop')
    args = ['-I','-B','-u',str(Path(audio_preview.__file__).resolve()),str(self.project.game),str(self.bank.path)]
    if self.silent:
      args.append('--silent')
    proc.start(sys.executable,args)

  def _read(self,proc):
    while self.process is proc and proc.canReadLine():
      try:
        msg = json.loads(bytes(proc.readLine()))
      except ValueError:
        continue
      if 'error' in msg:
        self.status.setText(msg['error'])
        self._stop()
      elif 'playing' in msg:
        params = set(msg['playing'])
        self.has_rpm = bool(params & {'rpm','rpms'})
        self.has_gas = bool(params & {'throttle','gas'})
        if not self.has_rpm:
          self._end_rev()
        self.rev.setEnabled(self.has_rpm)
        self.rpm.setEnabled(self.has_rpm and not self.sweep.isActive())
        self.gas.setEnabled(self.has_gas and not self.sweep.isActive())
        self.status.setText('Playing · '+self.views.checkedButton().text())

  def _ended(self,proc):
    if self.process is proc:
      self._read(proc)
    if self.process is proc:
      self.status.setText('Preview stopped. Check the FMOD bank and AC installation.')
      self._stop()

  def _stop(self):
    proc,self.process = self.process,None
    self._end_rev()
    self.rev.setEnabled(False)
    self.flush.stop()
    self.play.setText('Play engine')
    self.rpm.setEnabled(True)
    self.gas.setEnabled(True)
    if proc:
      proc.closeWriteChannel()
      if proc.state()!=C.QProcess.NotRunning and not proc.waitForFinished(800):
        proc.kill()
        proc.waitForFinished(500)
      proc.deleteLater()

  def _save(self):
    self._stop()
    self.status.setText(self.idle)
    try:
      self.backup = self.project.save(self.values,self.donor)
    except (ValueError,OSError) as exc:
      W.QMessageBox.warning(self,'Save sound',str(exc))
      return
    self.accept()

  def done(self,result):
    self._stop()
    super().done(result)
