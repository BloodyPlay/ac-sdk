"""Session-local AC Native environment controls."""
from pathlib import Path
from PySide6 import QtCore as C, QtWidgets as W
from PySide6.QtCore import Qt

from .. import hdri
from .effects_window import button, combo, note


class HdriPanel(W.QWidget):
  def __init__(self, room):
    super().__init__()
    self.room = room
    self.job = self.current = self.confirmed = None
    self.uploading = self.was_active = False
    self.filename = ''
    layout = W.QVBoxLayout(self)
    layout.addWidget(button('Load HDRI…', self.choose))
    self.recent = combo([])
    self.recent.setMinimumContentsLength(8)
    self.recent.setPlaceholderText('Recent panoramas')
    self.recent.activated.connect(lambda i: self.load(self.recent.itemData(i)))
    layout.addWidget(self.recent)
    self.enabled = W.QCheckBox('Use HDRI')
    self.enabled.setEnabled(False)
    self.enabled.toggled.connect(self.toggle)
    layout.addWidget(self.enabled)
    self.background = W.QCheckBox('Show background')
    self.background.setChecked(True)
    self.background.toggled.connect(self.changed)
    layout.addWidget(self.background)
    grid = W.QGridLayout()
    layout.addLayout(grid)
    self.rotation = self.control(grid,0,'Rotation',0,360,0,'°')
    self.brightness = self.control(grid,1,'Brightness',-60,60,0,' EV',10)
    self.reflections = self.control(grid,2,'Reflections',0,200,100,'%')
    self.reflections.valueChanged.connect(room.reflections.setValue)
    room.reflections.valueChanged.connect(self.reflections.setValue)
    layout.addWidget(button('Reset HDRI settings', self.reset))
    self.status = note('Choose a 2:1 panorama in Radiance HDR or OpenEXR format.')
    layout.addWidget(self.status)
    layout.addStretch()
    self.toggle(False)

  def control(self, grid, row, name, lo, hi, initial, unit, scale=1):
    label = W.QLabel(name)
    grid.addWidget(label,2*row,0)
    slider = W.QSlider(Qt.Horizontal)
    slider.setRange(lo,hi)
    slider.setValue(initial)
    slider.setAccessibleName(name)
    slider.setTracking(False)
    field = W.QDoubleSpinBox()
    field.setDecimals(1 if scale==10 else 0)
    field.setRange(lo/scale,hi/scale)
    field.setSingleStep(1/scale)
    field.setSuffix(unit)
    field.setValue(initial/scale)
    field.setKeyboardTracking(False)
    label.setBuddy(field)
    def show(n):
      with C.QSignalBlocker(field):
        field.setValue(n/scale)
    slider.sliderMoved.connect(show)
    slider.valueChanged.connect(show)
    field.valueChanged.connect(lambda n: slider.setValue(round(n*scale)))
    slider.valueChanged.connect(self.changed)
    grid.addWidget(field,2*row,1)
    grid.addWidget(slider,2*row+1,0,1,2)
    return slider

  def toggle(self, on):
    self.background.setEnabled(on)
    if not on and (self.job or self.uploading):
      self.cancel_load()
    self.changed()

  def cancel_load(self):
    # Ignore late worker replies after the user switches back to a preset.
    self.job = None
    self.uploading = False
    self.current = self.confirmed
    self.filename = self.last_file if self.current else ''
    self.recent.setCurrentIndex(self.recent.findData(self.filename))
    self.enabled.setEnabled(bool(self.current))
    self.status.setText('Choose a panorama.' if not self.current else
                        f'{self.current[2]} × {self.current[3]}  ·  Linear HDR')

  def use_preset(self):
    if self.job or self.uploading:
      self.cancel_load()
    self.enabled.setChecked(False)

  def changed(self):
    self.room.view.update()

  def reset(self):
    self.rotation.setValue(0)
    self.brightness.setValue(0)
    self.reflections.setValue(100)
    self.background.setChecked(True)

  def choose(self):
    path,_ = W.QFileDialog.getOpenFileName(self,'Load HDRI',self.filename,
                                          'Environment maps (*.hdr *.exr)')
    if path:
      self.load(path)

  def load(self, path):
    from .editor import _Job
    self.pending = str(path)
    self.status.setText('Loading panorama…')
    self.job = _Job(hdri.prepare,self.pending)
    self.job.signals.result.connect(self.loaded)
    self.job.signals.error.connect(self.failed)
    C.QThreadPool.globalInstance().start(self.job)

  @C.Slot(object)
  def loaded(self, result):
    if not self.job or self.sender() is not self.job.signals:
      return
    self.job = None
    if not self.uploading:
      self.was_active = self.enabled.isChecked()
    self.uploading = True
    self.current = result
    self.filename = self.pending
    self.enabled.setEnabled(True)
    self.enabled.setChecked(True)
    self.status.setText('Preparing reflections…')
    if self.current is self.confirmed and self.was_active:
      # The transport coalesces identical frames, so no reply is due.
      self.reported({'hdriRequest':self.current[1]})
    self.changed()

  @C.Slot(str)
  def failed(self, reason):
    if not self.job or self.sender() is not self.job.signals:
      return
    self.job = None
    self.error(reason)

  def error(self, reason):
    self.recent.setCurrentIndex(self.recent.findData(self.filename))
    message = 'HDRI load failed. ' + reason.splitlines()[0][:220]
    self.status.setText(message)
    self.room.editor.statusBar().showMessage(message,10000)

  def options(self, req):
    if self.enabled.isChecked() and self.current:
      req.update(hdri=self.current[1],hdriYaw=self.rotation.value()%360,
                 hdriGain=2**(self.brightness.value()/10),
                 hdriBackground=self.background.isChecked())

  def reported(self, reply):
    if not self.current or reply.get('hdriRequest')!=self.current[1]:
      return
    if reply.get('hdriError'):
      if self.current is self.confirmed:
        self.confirmed = None
      self.uploading = False
      self.current = self.confirmed
      self.filename = self.last_file if self.current else ''
      self.enabled.setChecked(bool(self.current and self.was_active))
      self.enabled.setEnabled(bool(self.current))
      self.error(reply['hdriError'])
      self.changed()
    elif self.uploading:
      self.uploading = False
      self.confirmed = self.current
      self.last_file = self.filename
      _,_,w,h = self.current
      if not self.job:
        self.status.setText(f'{w} × {h}  ·  Linear HDR')
      i = self.recent.findData(self.filename)
      if i>=0:
        self.recent.removeItem(i)
      self.recent.insertItem(0,Path(self.filename).name,self.filename)
      self.recent.setItemData(0,self.filename,Qt.ToolTipRole)
      if self.recent.count()>8:
        self.recent.removeItem(8)
      self.recent.setCurrentIndex(0)
      self.recent.setToolTip(self.filename)
