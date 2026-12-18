"""Shared car data and staged suspension edits for the virtual test bench."""
import copy
from pathlib import Path

from PySide6 import QtWidgets as W

from .. import engine_power
from ..acdata import IniDoc,LutDoc,decode_text
from ..cardata import CarData
from ..vehicle_dynamics import Engine,Road
from .dyno import Dyno,button,note
from .engine_test import EngineBench
from .suspension_panel import SuspensionPanel


class LabData:
  """Use unsaved Car data values, including custom power tables, when available."""
  def __init__(self,folder,window=None):
    self.folder = Path(folder)
    self.window = window
    self.source = CarData(folder)
    if self.source.error:
      raise ValueError(self.source.error)
    self.data = self.folder/'data'
    self.docs = {}
    self.snapshot = None
    files = (self.source.files if self.source.packed else
             [p.name for p in self.data.iterdir() if p.is_file()] if self.data.is_dir() else [])
    names = {name.lower():name for name in files}
    if window and window.folder and Path(window.folder)!=self.data:
      raise ValueError('Car data belongs to a different car. Reopen Car data first.')
    dirty = {Path(p).name.lower():window.docs[p] for p in window.dirty} if window else {}
    def read(name):
      if name not in names and name not in dirty:
        return
      path = self.data/names.get(name,name)
      raw = self.source.read(path.name)
      if name=='suspensions.ini':
        self.path,self.snapshot = path,raw
      if name in dirty:
        self.docs[name] = copy.deepcopy(dirty[name])
      elif raw is not None:
        text,enc = decode_text(raw)
        doc = LutDoc(text) if name.endswith('.lut') else IniDoc(text)
        doc.path,doc.encoding = str(path),'utf-8' if enc=='utf-8-sig' else enc
        self.docs[name] = doc
    for stem in ('engine','drivetrain','tyres','suspensions','car','aero'):
      read(stem+'.ini')
    if 'engine.ini' in self.docs:
      try:
        table = engine_power.filename(self.docs['engine.ini'])
        if table!='engine.ini':
          read(table)
      except ValueError:
        pass  # Engine reports the bad reference. Suspension stays usable.
    controllers = [k for k in names if k.startswith('ctrl_turbo') and k.endswith('.ini') and k[10:-4].isdigit()]
    for key in controllers:
      read(key)
    for key in ['aero.ini',*controllers]:
      if key not in self.docs:
        continue
      for entry in self.docs[key].entries:
        if entry.key in ('LUT_AOA_CD','LUT') and entry.value.lower().endswith('.lut'):
          try:
            read(engine_power.local_name(entry.value))
          except ValueError:
            pass

  def stage(self,doc,save):
    w = self.window
    if not w or self.source.packed or not self.snapshot:
      raise ValueError('Open an unpacked data folder to save the suspension.')
    if Path(w.folder)!=self.data or self.path.is_symlink() or self.path.read_bytes()!=self.snapshot:
      raise ValueError('Suspension changed outside the editor. Reopen the preview.')
    w._check_preset_files()
    if save and w.dirty:
      raise ValueError('Other edits are pending. Stage the suspension and use Save all in Car data.')
    p = str(self.path)
    current = w._doc(p)
    if current.text()!=self.docs['suspensions.ini'].text():
      raise ValueError('Newer suspension edits exist. Reopen the preview.')
    w.preset_edits.append({p:(current,p in w.dirty,doc.text())})
    w.preset_files[p] = self.snapshot
    w.docs[p] = doc
    w.dirty.add(p)
    w._show_preset_edits({p:doc})
    if save and w.save_all():
      owner = w.parent()
      if owner and hasattr(owner,'statusBar'):
        owner.statusBar().showMessage(w.statusBar().currentMessage(),12000)
      return
    w.show()
    w.raise_()
    w.activateWindow()
    w.statusBar().showMessage('Suspension staged. Use Undo tuning to revert or Save all to write with a backup.',10000)


class VehicleLab(W.QDialog):
  def __init__(self,parent,data,game,page='dyno',*,sound=None,silent=False):
    super().__init__(parent)
    self.data = data
    self.setWindowTitle('Vehicle lab   ·   '+data.folder.name)
    self.resize(1140,700)
    layout = W.QVBoxLayout(self)
    layout.setContentsMargins(12,12,12,12)
    layout.setSpacing(10)
    self.tabs = W.QTabWidget()
    layout.addWidget(self.tabs,1)
    self.dyno = self.bench = self.suspension = None
    try:
      engine = Engine(data.docs)
      try:
        road = Road(data.docs,engine)
        problem = ''
      except ValueError as exc:
        road,problem = None,str(exc)
      self.dyno = Dyno(engine,road,problem)
      self.bench = EngineBench(engine,road,data.folder,game,sound=sound,silent=silent)
      self.tabs.addTab(self.dyno,'Dyno && acceleration')
      self.tabs.addTab(self.bench,'Engine test')
    except ValueError as exc:
      self.tabs.addTab(note(str(exc)),'Dyno && acceleration')
      self.tabs.addTab(note(str(exc)),'Engine test')
    try:
      self.suspension = SuspensionPanel(data.docs)
      self.tabs.addTab(self.suspension,'Suspension')
    except ValueError as exc:
      self.tabs.addTab(note(str(exc)),'Suspension')
    self.editable = bool(data.window and not data.source.packed and data.snapshot)
    row = W.QHBoxLayout()
    self.info = note('')
    row.addWidget(self.info,1)
    row.addWidget(button('Close',self.reject))
    self.stage = button('Stage in Car data',lambda:self.apply(False))
    self.save = button('Save suspension + backup',lambda:self.apply(True))
    row.addWidget(self.stage)
    row.addWidget(self.save)
    layout.addLayout(row)
    self.tabs.setCurrentIndex({'dyno':0,'test':1,'suspension':2}[page])
    self.tabs.currentChanged.connect(self.update_page)
    if self.suspension:
      self.suspension.changed.connect(self.buttons)
    self.update_page()

  def update_page(self):
    if self.bench and self.tabs.currentIndex()!=1:
      self.bench.pause()
    if self.dyno and self.tabs.currentIndex()!=0:
      self.dyno.stop()
      if self.dyno.delay.isActive():
        self.dyno.refresh()
    self.buttons()

  def buttons(self):
    suspension = self.tabs.currentIndex()==2 and bool(self.suspension)
    changed = bool(self.suspension and self.suspension.edits.count())
    dirty = self.data.window and self.data.window.dirty
    self.stage.setVisible(suspension and self.editable)
    self.save.setVisible(suspension and self.editable)
    self.stage.setEnabled(changed)
    self.save.setEnabled(bool(changed and not dirty))
    if self.data.source.packed:
      text = 'Packed data.acd   ·   Preview only. Unpack the physics data to save edits.'
    elif suspension and not self.editable:
      text = 'Preview only. Open this car in Car data to edit its suspension.'
    elif suspension:
      text = ('Other edits are pending. Stage these changes, then use Save all in Car data.' if dirty else
              'Saves only suspensions.ini. A full backup of data is created first.')
    elif changed:
      text = 'Suspension changes are pending on the Suspension tab.'
    else:
      text = ('Includes unsaved Car data edits.' if dirty else 'Using saved car data.')+' Test inputs are temporary.'
    self.info.setText(text)

  def apply(self,save):
    if not self.editable or not self.suspension or not self.suspension.edits.count():
      return
    try:
      self.data.stage(self.suspension.model.document(),save)
    except (OSError,ValueError) as exc:
      W.QMessageBox.warning(self,'Save suspension',str(exc))
      return
    self.accept()

  def reject(self):
    if (self.editable and self.suspension and self.suspension.edits.count()
        and W.QMessageBox.question(self,'Suspension','Discard the suspension edits in this preview?',
                                   W.QMessageBox.Discard|W.QMessageBox.Cancel,
                                   W.QMessageBox.Cancel)!=W.QMessageBox.Discard):
      return
    super().reject()

  def done(self,result):
    if self.bench:
      self.bench.pause()
    if self.dyno:
      self.dyno.stop()
    super().done(result)


def open_lab(editor,page='dyno',*,window=None,sound=None):
  """Open from the main editor, the active Car data buffer, or an unsaved sound mix."""
  from .data_window import DataWindow
  parent = sound or window or editor
  car = getattr(editor,'car',None)
  if window and window.folder:
    folder = Path(window.folder).parent
  elif sound:
    folder = sound.project.folder
  elif car:
    folder = Path(car.work_dir)
  else:
    W.QMessageBox.information(parent,'Vehicle lab','Open a car folder with physics data first.')
    return
  try:
    if not window and car and Path(car.work_dir)==folder:
      if editor.data_window is None:
        editor.data_window = DataWindow(editor)
        editor.data_window.data_changed.connect(editor._data_changed)
      window = editor.data_window
      if not window.dirty and (not window.folder or Path(window.folder)!=folder/'data'):
        window.set_folder(car.data_dir,car.car_id)
      elif Path(window.folder)!=folder/'data':
        window = None
    if window:
      window.reload_clean_files()
    game = sound.project.game if sound else editor._ac_dir() if hasattr(editor,'_ac_dir') else None
    data = LabData(folder,window)
    dialog = VehicleLab(parent,data,game,page,sound=sound,silent=bool(sound and sound.silent))
    try:
      dialog.exec()
    finally:
      dialog.deleteLater()
  except (ValueError,OSError) as exc:
    W.QMessageBox.warning(parent,'Vehicle lab',str(exc))
