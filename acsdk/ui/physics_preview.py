"""Tune a copy of the active car data and review the exact INI edits."""
import math
from pathlib import Path
from PySide6 import QtCore as C, QtWidgets as W
from PySide6.QtCore import Qt
from .. import carbase, physics_presets as pp, physics_tuning as tuning
from .engine_panel import EnginePanel


def _note(text):
  label = W.QLabel(text)
  label.setWordWrap(True)
  label.setStyleSheet('color: palette(placeholder-text)')
  return label


class Adjustment(W.QWidget):
  edited = C.Signal(object)

  def __init__(self,field):
    super().__init__()
    self.field = field
    self.setToolTip(f'{field.hint}\n{field.key[0]}  [{field.key[1]}]  {field.key[2]}')
    self.setAccessibleName(field.label)
    line = W.QHBoxLayout(self)
    line.setContentsMargins(0,0,0,0)
    self.slider = self.spin = self.check = None
    if field.group=='Assists':
      self.check = W.QCheckBox('Enabled')
      self.check.clicked.connect(lambda on:self.edited.emit(int(on)))
      line.addWidget(self.check,1)
    else:
      self.slider = W.QSlider(Qt.Horizontal)
      self.slider.setMinimumWidth(84)
      self.slider.setAccessibleName(field.label)
      self.spin = W.QDoubleSpinBox()
      self.spin.setAccessibleName(field.label)
      self.spin.setDecimals(field.decimals)
      self.spin.setKeyboardTracking(False)
      self.spin.setSingleStep(field.step)
      self.spin.setMinimumWidth(108)
      if field.unit:
        self.spin.setSuffix(' '+field.unit)
      self.start = field.low
      origin,step = field.limits
      if step:
        self.start = origin+math.ceil((field.low-origin)/step-1e-8)*step
      self.slider.setRange(0,min(2**31-1,round((field.high-self.start)/field.step)))
      for widget in (self.slider,self.spin):
        widget.setFocusPolicy(Qt.StrongFocus)
        widget.installEventFilter(self)
      self.slider.valueChanged.connect(self._drag)
      self.spin.valueChanged.connect(self._type)
      line.addWidget(self.slider,1)
      line.addWidget(self.spin)
    self.reset = W.QToolButton()
    self.reset.setText('↶')
    self.reset.setFixedSize(24,24)
    self.reset.setAutoRaise(True)
    self.reset.setToolTip('Remove this adjustment and follow the selected profile')
    self.reset.clicked.connect(lambda:self.edited.emit(None))
    line.addWidget(self.reset)

  def eventFilter(self,widget,event):
    if event.type()==C.QEvent.Wheel and not widget.hasFocus():
      event.ignore()
      return True
    return super().eventFilter(widget,event)

  def _drag(self,tick):
    self._type(self.start + tick*self.field.step)

  def _type(self,value):
    self.edited.emit(self.field.normalize(value))

  def display(self,value,manual):
    self.reset.setEnabled(manual)
    f = self.field
    if self.check:
      self.check.setChecked(bool(value))
      return
    shown = value*f.scale
    with C.QSignalBlocker(self.slider), C.QSignalBlocker(self.spin):
      self.spin.setRange(min(shown,f.low),max(shown,f.high))
      self.spin.setValue(shown)
      self.slider.setValue(round((shown-self.start)/f.step))
    self.spin.setToolTip(f'Current car  {f.original*f.scale:g} {f.unit}\n'
                         f'Range  {f.low:g} – {f.high:g} {f.unit}\n{f.hint}')
    self.spin.setStyleSheet('color: palette(highlight)' if manual else '')


class PhysicsPreview(W.QDialog):
  def __init__(self,parent,docs,name,model,*,direct=False,review=False,swap=None):
    super().__init__(parent)
    self.swap = swap
    self.replacement = None
    self.car_title = getattr(parent,'car_title','')
    self.docs = {key:doc for key,doc in docs.items() if key in pp.FILES}
    self.profile,self.model = name,model
    self.power = {}
    self.geometry_cache = None
    self.tweaks = {}
    self.rows,self.axles,self.bars = {},{},{}
    self.fields = tuning.fields(docs)
    self.save_now = False
    self.setWindowTitle('Physics · '+self.car_title)
    viewport = self.screen().availableGeometry()
    self.resize(min(936,viewport.width()-48),min(720,viewport.height()-64))
    layout = W.QVBoxLayout(self)
    layout.setContentsMargins(16,14,16,14)
    layout.setSpacing(10)
    if swap:
      source = W.QLabel(f'{swap.label}    {swap.donor.name}  →  {self.car_title}     ·     {swap.source.split(" (")[0]}')
      source.setTextFormat(Qt.PlainText)
      source.setWordWrap(True)
      source.setStyleSheet('font-weight:bold; color:palette(highlight)')
      layout.addWidget(source)
    header = W.QHBoxLayout()
    self.profiles = W.QButtonGroup(self)
    for key in (pp.CURRENT,*pp.PROFILES):
      button = W.QPushButton('Donor base' if swap and key==pp.CURRENT else key)
      button.setProperty('profile',key)
      button.setEnabled(not swap or not swap.engine_only or key==pp.CURRENT)
      button.setCheckable(True)
      button.setAutoDefault(False)
      button.setMinimumSize(104,32)
      button.setStyleSheet('QPushButton:checked {background: palette(highlight); color: palette(highlighted-text); font-weight:bold;}')
      self.profiles.addButton(button)
      button.setChecked(name==key)
      header.addWidget(button)
    self.profiles.buttonClicked.connect(self._switch)
    header.addStretch()
    if not swap:
      owner = parent.parent()
      car = getattr(owner,'car',None)
      if car and hasattr(owner,'open_sound') and parent.folder and Path(parent.folder)==Path(car.data_dir):
        self.sound_btn = W.QPushButton('Sound…')
        self.sound_btn.setMinimumHeight(30)
        self.sound_btn.setAutoDefault(False)
        self.sound_btn.setToolTip('Preview and save sound separately from the physics settings.')
        self.sound_btn.clicked.connect(owner.open_sound)
        header.addWidget(self.sound_btn)
      self.import_btn = W.QPushButton('Import physics…')
      self.import_btn.setMinimumHeight(30)
      self.import_btn.setAutoDefault(False)
      self.import_btn.setEnabled(not parent.dirty)
      self.import_btn.setToolTip('Save or discard pending Car data edits first.' if parent.dirty else
                                'Preview a full physics swap or import just the engine from another car.')
      self.import_btn.clicked.connect(self._import)
      header.addWidget(self.import_btn)
    self.reset = W.QPushButton('Reset tweaks')
    self.reset.setAutoDefault(False)
    self.reset.clicked.connect(self._reset)
    header.addWidget(self.reset)
    layout.addLayout(header)
    self.intro = _note('')
    layout.addWidget(self.intro)
    self.tabs = W.QTabWidget()
    layout.addWidget(self.tabs,1)
    handling = self._page('Handling')
    for i,group in enumerate(('Car & steering','Differential','Brakes','Assists')):
      handling.addWidget(self._group(group),i//2,i%2)
    self.engine = EnginePanel(docs)
    self.engine.edited.connect(self._power)
    self.tabs.addTab(self.engine,'Engine')
    suspension = self._page('Suspension')
    for i,axle in enumerate(('FRONT','REAR')):
      suspension.addWidget(self._group(axle),0,i)
    suspension.addWidget(_note('Spring changes compensate for static sag. In a preset, dampers and anti-roll bars follow the springs unless adjusted manually.'),1,0,1,2)
    gears = self._page('Gearing')
    gears.addWidget(self._group('Gearing'),0,0)
    gears.addWidget(self._group('Ratios'),1,0)
    gears.addWidget(_note('Speeds at the limiter use the base tyre radius and ignore drag and slip. Adjust power in Engine.'),2,0)
    self.refit = W.QCheckBox('Refit wheelbase, track, tyres and ride height to the model')
    self.refit.setEnabled(model is not None and not (swap and swap.engine_only))
    self.refit.setChecked(bool(swap and not swap.engine_only and model is not None))
    self.refit.setToolTip('Use the same geometry fit as Build car base. Resets wheel offsets and pitch.'
                          if model is not None else 'Open the matching car model first.')
    self.summary = W.QLabel()
    self.summary.setWordWrap(True)
    self.summary.setTextFormat(Qt.PlainText)
    self.summary.setTextInteractionFlags(Qt.TextSelectableByMouse)
    self.table = W.QTreeWidget()
    self.table.setRootIsDecorated(False)
    self.table.setAlternatingRowColors(True)
    self.table.setHeaderLabels(['File','Section','Parameter','Before tuning' if swap else 'Current','Proposed'])
    header = self.table.header()
    header.setStretchLastSection(False)
    header.setSectionResizeMode(W.QHeaderView.ResizeToContents)
    header.setSectionResizeMode(2,W.QHeaderView.Stretch)
    header.setMinimumSectionSize(125)
    for col in (3,4):
      self.table.headerItem().setTextAlignment(col,Qt.AlignRight | Qt.AlignVCenter)
    self.change_index = self.tabs.addTab(self.table,'Changes')
    if swap and swap.engine_only:
      for i in range(self.change_index):
        self.tabs.setTabEnabled(i,self.tabs.widget(i) is self.engine)
      self.refit.hide()
      self.tabs.setCurrentWidget(self.engine)
    if review:
      self.tabs.setCurrentWidget(self.table)
    layout.addWidget(self.summary)
    layout.addWidget(self.refit)
    buttons = W.QDialogButtonBox(W.QDialogButtonBox.Cancel)
    self.apply = buttons.addButton('Apply to Car data',W.QDialogButtonBox.AcceptRole)
    self.apply.clicked.connect(self.accept)
    self.apply.setVisible(swap is None)
    self.save = None
    if direct or swap:
      label = ('Replace engine' if swap.engine_only else 'Replace physics') if swap else 'Save physics'
      self.save = buttons.addButton(label,W.QDialogButtonBox.ActionRole)
      self.save.setMinimumWidth(118)
      self.save.setStyleSheet('QPushButton:enabled {background: palette(highlight); color: palette(highlighted-text); font-weight:bold;}')
      self.save.clicked.connect(self._save)
    for button in buttons.buttons():
      button.setAutoDefault(False)
      button.setMinimumHeight(28)
    buttons.rejected.connect(self.reject)
    footer = W.QHBoxLayout()
    caption = ('Replaces the selected data and saves a full backup. Cancel returns to your previous edits.' if swap else
               'Save physics creates a full backup of the data folder.' if direct else
               'Apply stages edits. Use Save all in Car data to write them.')
    footer.addWidget(_note(caption),1)
    footer.addWidget(buttons)
    layout.addLayout(footer)
    self.refit.toggled.connect(self.refresh)
    self.refresh()

  def _page(self,title):
    scroll = W.QScrollArea()
    scroll.setWidgetResizable(True)
    scroll.setFrameShape(W.QFrame.NoFrame)
    page = W.QWidget()
    scroll.setWidget(page)
    grid = W.QGridLayout(page)
    grid.setSpacing(12)
    grid.setContentsMargins(12,12,12,12)
    self.tabs.addTab(scroll,title)
    return grid

  def _group(self,group):
    box = W.QGroupBox(group.title() if group in ('FRONT','REAR') else group.replace('&','&&'))
    grid = W.QGridLayout(box)
    grid.setContentsMargins(12,16,12,12)
    grid.setHorizontalSpacing(12)
    grid.setColumnStretch(1,1)
    index = 0
    if group in ('FRONT','REAR'):
      self.axles[group] = _note('')
      grid.addWidget(self.axles[group],index,0,1,2)
      index += 1
    for key,f in self.fields.items():
      if f.group!=group:
        continue
      row = self.rows[key] = Adjustment(f)
      row.edited.connect(lambda value,k=key:self._edit(k,value))
      label = W.QLabel(f.label)
      label.setToolTip(row.toolTip())
      label.setBuddy(row.spin or row.check)
      grid.addWidget(label,index,0)
      grid.addWidget(row,index,1)
      if group=='Ratios':
        bar = self.bars[key] = W.QProgressBar()
        bar.setMinimumWidth(210)
        bar.setFixedHeight(19)
        bar.setAlignment(Qt.AlignCenter)
        grid.addWidget(bar,index,2)
      index += 1
    if not index:
      grid.addWidget(_note('Not available in this car’s data.'),0,0,1,2)
    return box

  def _save(self):
    self.save_now = True
    self.accept()

  def _import(self):
    from .physics_donor import DonorPicker
    picker = DonorPicker(self,self.parent())
    try:
      if picker.exec()!=W.QDialog.Accepted:
        return
      swap = picker.swap
      preview = PhysicsPreview(self,swap.docs,pp.CURRENT,self.model,swap=swap)
      try:
        if preview.exec()==W.QDialog.Accepted and preview.save_now:
          self.replacement = swap,preview.changes
          self.accept()
      finally:
        preview.deleteLater()
    except (ValueError,OSError,carbase.BaseError,ArithmeticError) as exc:
      W.QMessageBox.warning(self,'Import physics',str(exc))
    finally:
      picker.deleteLater()

  def _switch(self,button):
    self.profile = button.property('profile')
    self.refresh()

  def _reset(self):
    self.tweaks.pop(self.profile,None)
    self.power.pop(self.profile,None)
    self.refresh()

  def _power(self,factor):
    self.power[self.profile] = factor
    self.refresh()

  def _edit(self,key,value):
    edits = self.tweaks.setdefault(self.profile,{})
    if value is None or (self.profile==pp.CURRENT and value==self.fields[key].original):
      edits.pop(key,None)
    else:
      edits[key] = value
    self.refresh()

  def refresh(self):
    self.table.clear()
    self.changes = {}
    edits = self.tweaks.get(self.profile,{})
    factor = self.power.get(self.profile,1.)
    self.reset.setEnabled(bool(edits) or factor!=1)
    self.intro.setText(pp.PROFILES[self.profile].description if self.profile in pp.PROFILES else
                       'Start with the current settings. Each profile keeps its own tweaks until you close this window.')
    if self.swap and self.profile==pp.CURRENT:
      self.intro.setText('Review the donor settings. Changes lists file replacements and any adjustments to the donor values.')
    self.tabs.setTabText(self.change_index,'Changes')
    can_save = False
    try:
      if self.refit.isChecked() and self.geometry_cache is None:
        self.geometry_cache = carbase.model_geometry(self.model)
      if self.swap and self.swap.engine_only:
        changes,rows,notes = {},[],['Engine only · check clutch capacity and gearing after the swap.']
      else:
        changes,rows,notes = pp.plan(self.docs,self.profile,edits=edits,
            geometry=self.geometry_cache if self.refit.isChecked() else None)
        if self.swap:
          notes[0] = notes[0].replace(pp.CURRENT,'Donor base')
          if not self.refit.isChecked():
            notes[-1] = 'Using donor geometry. Check wheel alignment on the target car.'
      active = {**self.docs,**changes}
      self.engine.refresh(active,factor,changes,rows)
      for key,control in self.rows.items():
        control.display(tuning.number(active,*key),key in edits)
      for axle,label in self.axles.items():
        label.setText(tuning.suspension_info(active,axle))
      speeds = tuning.gear_speeds(active)
      for key,bar in self.bars.items():
        bar.setVisible(key in speeds)
        if key in speeds:
          bar.setValue(round(100*speeds[key]/max(speeds.values())))
          bar.setFormat(f'{speeds[key]:.0f} km/h')
      ratios = [tuning.number(active,*k) for k in self.bars]
      if any(a<=b for a,b in zip(ratios,ratios[1:])):
        notes.append('Check gearing. A higher gear has the same or a shorter ratio.')
      if self.swap:
        proposed = self.swap.proposed(changes)
        files = [(k,'Import','File','Existing' if k in self.swap.before else 'Missing',
                  'Replace' if k in self.swap.before else 'Add') for k in sorted(proposed)]
        files += [(k,'Import','File','Active','Backup only') for k in sorted(self.swap.retire)]
        can_save = bool(files)
        notes[0] += f'   ·   {len(files)} files affected'
        rows = files+rows
      else:
        can_save = bool(changes)
      self.tabs.setTabText(self.change_index,f'Changes ({len(rows)})')
      for filename,section,key,old,new in rows:
        item = W.QTreeWidgetItem([filename,section,key,old if old is not None else '—',new])
        for col in (3,4):
          item.setTextAlignment(col,Qt.AlignRight | Qt.AlignVCenter)
        item.setForeground(4,self.palette().highlight())
        self.table.addTopLevelItem(item)
      if rows and not self.swap:
        notes[0] += f'   ·   {len(rows)} change{"s" if len(rows)>1 else ""} in {len(changes)} file{"s" if len(changes)>1 else ""}'
      self.summary.setText('\n'.join(notes))
      self.changes = changes
    except (carbase.BaseError,ValueError,ArithmeticError) as exc:
      for key,control in self.rows.items():
        control.reset.setEnabled(key in edits)
      self.summary.setText(str(exc))
    self.apply.setEnabled(can_save)
    if self.save:
      self.save.setEnabled(can_save)
