"""One independent, atomically replaced recovery archive per dirty editor."""
import json
import os
from datetime import datetime
from pathlib import Path
from uuid import uuid4
from zipfile import ZipFile

from PySide6 import QtCore as C, QtWidgets as W
from PySide6.QtCore import Qt

from .. import carfolder, effects, kn5, project
from ..cardata import CarData


def stamp(path):
  try:
    s = Path(path).stat()
    return [s.st_size, s.st_mtime_ns]
  except OSError:
    return None


def sources(source, kind, car):
  paths = [source]
  if kind == 'fbx':
    paths.append(project.settings_path(source))
    if car and car.saved:
      paths.append(car.model_path)
  return [stamp(p) for p in paths]


def write_temp(path, model, meta, lamps):
  # Geometry and texture bytes are immutable while the worker streams them.
  with path.open('xb') as f:
    with ZipFile(f,'w') as archive:
      archive.writestr('project.json',json.dumps(meta,ensure_ascii=False).encode())
      if lamps:
        if lamps[0] is not None:
          archive.writestr('lights.old',lamps[0])
        archive.writestr('lights.new',lamps[1])
      with archive.open('model.kn5','w',force_zip64=True) as out:
        kn5.write_stream(model,out)
    f.flush()
    os.fsync(f.fileno())


def metadata(archive):
  meta = json.loads(archive.read('project.json'))
  if (meta.get('format') != 1 or meta.get('kind') not in ('kn5','fbx')
      or not Path(meta['source']).is_absolute() or 'model.kn5' not in archive.namelist()):
    raise ValueError('Unrecognized snapshot')
  return meta


def acquire(path):
  lock = C.QLockFile(str(path)+'.lock')
  lock.setStaleLockTime(0)  # Only consider an exited process stale.
  return lock if lock.tryLock(0) else None


class Autosave(C.QObject):
  def __init__(self, editor):
    super().__init__(editor)
    self.editor = editor
    self.folder = Path(C.QStandardPaths.writableLocation(C.QStandardPaths.AppLocalDataLocation))/'Recovery'
    self.path = self.lock = self.pending = self.saved = None
    self.revision = 0
    self.original = None
    self.timer = C.QTimer(self)
    self.timer.timeout.connect(self.capture)
    self.minutes = max(0,min(60,editor.settings.value('autosave_minutes',2,type=int)))
    if self.minutes:
      self.timer.start(self.minutes*60000)

  def track(self):
    e = self.editor
    self.original = sources(str(e.source),e.source_kind,e.car) if e.source else None

  def changed(self):
    self.revision += 1
    if not self.editor.dirty:
      self.clear()

  def clear(self):
    # A worker may still be writing its private temp file. Only a matching
    # session may publish it in finish(), even if the same model reopens.
    if self.path:
      try:
        self.path.unlink(missing_ok=True)
      except OSError as exc:
        self.message('Could not remove old snapshot. '+str(exc))
      self.lock.unlock()
    self.path = self.lock = self.saved = None

  def message(self, text):
    self.editor.statusBar().showMessage(text,7000)

  def capture(self, manual=False):
    from .editor import _Job, _validation_snapshot
    e = self.editor
    if self.pending or e._jobs or e._saving or not e.model or not e.source:
      return
    if not e.dirty or (not manual and self.saved==self.revision):
      return
    try:
      if not self.path:
        self.folder.mkdir(parents=True,exist_ok=True)
        path = self.folder/(uuid4().hex+'.acsnapshot')
        self.lock = acquire(path)
        if not self.lock:
          raise OSError('Recovery folder is locked.')
        self.path = path
      meta = dict(format=1, source=os.path.abspath(e.source), kind=e.source_kind,
                  original=self.original, imported=sorted(e.imported_textures),
                  options=e._settings_payload() if e.source_kind=='fbx' else {})
      if e.car:
        meta['car'] = [os.path.abspath(e.car.work_dir),e.car.model_file,e.car.saved]
      lamps = (e.lamp_edit.disk,e.lamp_edit.current) if e._pending_lamps() else None
      tmp = self.path.with_suffix('.partial')
      job = _Job(write_temp,tmp,_validation_snapshot(e.model),meta,lamps)
      job.signals.error.connect(self.finish)
      job.signals.result.connect(self.finish)
      self.pending = job, self.path, tmp, self.revision
      C.QThreadPool.globalInstance().start(job)
      if manual:
        self.message('Creating recovery snapshot…')
    except Exception as exc:
      self.message('Autosave failed. '+str(exc))

  @C.Slot(str)
  @C.Slot(object)
  def finish(self,error):
    job,path,tmp,revision = self.pending
    self.pending = None
    try:
      if path != self.path:
        return
      if error:
        raise OSError(error.splitlines()[0])
      os.replace(tmp,path)
      self.saved = revision
      self.message('Recovery snapshot saved at '+datetime.now().strftime('%H:%M:%S'))
    except OSError as exc:
      self.message('Autosave failed. '+str(exc))
    finally:
      try:
        tmp.unlink(missing_ok=True)
      except OSError:
        pass

  def available(self):
    results = []
    # A terminated process can leave a large incomplete archive. Do not
    # touch files still owned by another instance or any completed snapshot.
    for tmp in self.folder.glob('*.partial'):
      if len(tmp.stem)!=32 or any(ch not in '0123456789abcdef' for ch in tmp.stem):
        continue
      lock = acquire(tmp.with_suffix('.acsnapshot'))
      if lock:
        try:
          tmp.unlink(missing_ok=True)
        except OSError:
          pass
        finally:
          lock.unlock()
    for path in self.folder.glob('*.acsnapshot'):
      if path==self.path:
        continue
      lock = acquire(path)
      if not lock:
        continue
      try:
        with ZipFile(path) as archive:
          source = metadata(archive)['source']
        results.append((path.stat().st_mtime,path,source))
      except Exception:
        results.append((0,path,'Unreadable snapshot · '+path.name))
      finally:
        lock.unlock()
    return sorted(results,reverse=True)

  def restore(self,path):
    from .inspector import LampEdit
    e = self.editor
    lock = acquire(path)
    if not lock:
      raise ValueError('Another editor is using this snapshot.')
    try:
      with ZipFile(path) as archive:
        meta = metadata(archive)
        model = kn5.read(archive.read('model.kn5'))
        old = archive.read('lights.old') if 'lights.old' in archive.namelist() else None
        lamps = (old,archive.read('lights.new')) if 'lights.new' in archive.namelist() else None
      source,kind = meta['source'],meta['kind']
      if not source.lower().endswith('.kn5' if kind=='kn5' else ('.fbx','.blend')):
        raise ValueError('Snapshot does not match the project type.')
      opts = meta['options']
      imported = set(meta['imported'])
      car = None
      if 'car' in meta:
        folder,filename,saved = meta['car']
        if not Path(folder).is_absolute() or Path(filename).name!=filename or not filename.lower().endswith('.kn5'):
          raise ValueError('Invalid car folder or model filename.')
        if Path(folder).is_dir():
          car = carfolder.CarProject(Path(folder).name,folder,saved=saved)
          car.model_file = filename
      if e._jobs or e._saving or not e._confirm_discard():
        return False
      # Confirming a save of the open project may itself have changed the source.
      changed = (not Path(source).is_file() or sources(source,kind,car)!=meta['original']
                 or ('car' in meta and not car))
      if lamps and car:
        lights = Path(car.work_dir)/'data/lights.ini'
        if lights.is_symlink() or CarData(car.work_dir).packed or effects.read(lights)!=old:
          W.QMessageBox.warning(e,'Recovery','The lamp file changed. Recover the model separately. '
                                'The lamp draft stays in the original snapshot.')
          changed = True
      if changed:
        copy,_ = W.QFileDialog.getSaveFileName(e,
            'Source changed or missing · choose a NEW file for the recovered model',
            Path(source).stem+'-recovered.kn5','KN5 (*.kn5)')
        if not copy:
          return False
        if not copy.lower().endswith('.kn5'):
          raise ValueError('Choose a new KN5 file.')
        with open(copy,'xb') as f:
          kn5.write_stream(model,f)
        source,kind,car,opts,imported = copy,'kn5',None,{},set()
      settings = opts.get('import',{})
      e.fbx_options = settings.get('up'),settings.get('scale')
      e.material_options = {k:settings[k] for k in ('materials','texture_dir') if k in settings}
      e.use_ks_ini = settings.get('ks_ini',True)
      e.source_materials = opts.get('source_materials',{})
      e.export_path = opts.get('export_path')
      e.import_notes = []
      e.car = car
      e._set_model(model,source,kind,imported)
      if lamps and car:
        e.lamp_edit = LampEdit(Path(car.work_dir)/'data/lights.ini',*lamps)
        e.showroom.reload()
      e._set_dirty(True)
      if not changed:
        self.path,self.lock,self.saved = path,lock,self.revision
        lock = None
      self.message('Recovered a separate model copy. Original snapshot kept.' if changed else
                   'Project restored. Review the model before saving.')
      return True
    finally:
      if lock:
        lock.unlock()

  def manage(self,startup=False):
    entries = self.available()
    if startup and not entries:
      return False
    e = self.editor
    e.mat_panel._commit_opacity()
    dlg = W.QDialog(e)
    dlg.setWindowTitle('Autosave and recovery')
    dlg.resize(680,360)
    layout = W.QVBoxLayout(dlg)
    top = W.QHBoxLayout()
    top.addWidget(W.QLabel('Save a recovery copy every'))
    interval = W.QSpinBox()
    interval.setRange(0,60)
    interval.setSuffix(' min')
    interval.setSpecialValueText('Off')
    interval.setValue(self.minutes)
    top.addWidget(interval)
    top.addStretch()
    now = W.QPushButton('Create snapshot now')
    now.setEnabled(bool(e.dirty and not (self.pending or e._jobs or e._saving)))
    top.addWidget(now)
    layout.addLayout(top)
    text = W.QLabel('Includes the edited model, materials, embedded textures and import settings. '
                    'Save separate tool windows individually. Saving or discarding a project clears its active snapshot.')
    text.setWordWrap(True)
    layout.addWidget(text)
    if self.path and self.path.exists():
      layout.addWidget(W.QLabel('Current project · '+datetime.fromtimestamp(self.path.stat().st_mtime).strftime('%d %b %Y  %H:%M')))
    layout.addWidget(W.QLabel('Recover an interrupted session' if entries else 'No interrupted sessions'))
    table = W.QTreeWidget()
    table.setRootIsDecorated(False)
    table.setHeaderLabels(['Last snapshot','Project','Size'])
    table.header().setStretchLastSection(False)
    table.header().setSectionResizeMode(1,W.QHeaderView.Stretch)
    table.setColumnWidth(0,160)
    table.setColumnWidth(2,90)
    layout.addWidget(table)
    for t,path,source in entries:
      when = datetime.fromtimestamp(t).strftime('%d %b %Y  %H:%M') if t else 'Unreadable'
      item = W.QTreeWidgetItem([when,Path(source).name,f'{(stamp(path) or [0])[0]/1048576:.1f} MB'])
      item.setData(0,Qt.UserRole,str(path))
      item.setToolTip(1,source)
      table.addTopLevelItem(item)
    label = W.QLabel()
    label.setWordWrap(True)
    label.setTextFormat(Qt.PlainText)
    layout.addWidget(label)
    buttons = W.QDialogButtonBox()
    remove = buttons.addButton('Delete snapshot…',W.QDialogButtonBox.DestructiveRole)
    close = buttons.addButton('Later' if startup else 'Close',W.QDialogButtonBox.RejectRole)
    restore = buttons.addButton('Restore project',W.QDialogButtonBox.AcceptRole)
    layout.addWidget(buttons)
    def selected():
      it = table.currentItem()
      label.setText(it.toolTip(1) if it else str(self.folder))
      remove.setEnabled(it is not None)
      restore.setEnabled(it is not None and it.text(0)!='Unreadable' and not e._jobs and not e._saving)
    def forget():
      item = table.currentItem()
      if not item or W.QMessageBox.question(dlg,'Delete snapshot','Permanently remove this recovery copy?',
          W.QMessageBox.Yes|W.QMessageBox.No,W.QMessageBox.No)!=W.QMessageBox.Yes:
        return
      path = Path(item.data(0,Qt.UserRole))
      lock = acquire(path)
      if not lock:
        return
      try:
        path.unlink(missing_ok=True)
        table.takeTopLevelItem(table.indexOfTopLevelItem(item))
        selected()
      except OSError as exc:
        W.QMessageBox.warning(dlg,'Recovery',str(exc))
      finally:
        lock.unlock()
    table.currentItemChanged.connect(selected)
    table.setCurrentItem(table.topLevelItem(0))
    selected()
    remove.clicked.connect(forget)
    restore.clicked.connect(dlg.accept)
    close.clicked.connect(dlg.reject)
    now.clicked.connect(lambda: dlg.done(2))
    result = dlg.exec()
    self.minutes = interval.value()
    e.settings.setValue('autosave_minutes',self.minutes)
    if self.minutes:
      self.timer.start(self.minutes*60000)
    else:
      self.timer.stop()
    dlg.deleteLater()
    if result==2:
      self.capture(manual=True)
    elif result==W.QDialog.Accepted and table.currentItem():
      try:
        return self.restore(Path(table.currentItem().data(0,Qt.UserRole)))
      except Exception as exc:
        W.QMessageBox.warning(e,'Could not restore project',str(exc))
    return False
