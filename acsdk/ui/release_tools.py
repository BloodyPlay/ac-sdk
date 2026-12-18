"""Content Manager metadata, checkpoints, package checks and test drives."""
from datetime import datetime
import hashlib
import json
import os
from pathlib import Path
import tempfile
from uuid import uuid4
from zipfile import ZipFile,ZIP_DEFLATED

from PySide6 import QtCore as C, QtGui as G, QtWidgets as W
from PySide6.QtCore import Qt

from .. import kn5,practice,studio_files as files,viewer
from .production import Tool,button,guard_data,note,require_saved,row,spin,swap_model,work
from .panels import SearchCombo


class Card(Tool):
  def __init__(self,e):
    super().__init__(e,'Content Manager · preview and car card',True)
    self.folder = require_saved(e)
    self.path = 'ui/ui_car.json'
    self.skin = e.skin_box.currentText() if e.skin_box.currentData() else 'default'
    self.photo = 'skins/'+self.skin+'/preview.jpg'
    self.expected = files.snapshot(self.folder,[self.path,self.photo])
    obj = files.card(self.folder,{})
    self.curves = {}
    self.with_view()
    self.view.set_scene(viewer.build_from_model(e.model,skin_dir=e.skin_box.currentData()))
    self.view.environment = 'studio'
    self.view.pitch = .17
    self.view.distance *= .86
    self.panel.addWidget(note('Generate the car card and a 1022 × 575 preview for the active skin. Drag to rotate and scroll to zoom.'))
    self.form = W.QFormLayout()
    self.fields = {}
    for key,label in [('name','Name'),('brand','Brand'),('year','Year'),('country','Country'),
                      ('class','Class'),('tags','Tags'),('author','Author'),('version','Version'),
                      ('specs.bhp','Power'),('specs.torque','Torque'),('specs.weight','Weight'),
                      ('specs.topspeed','Top speed'),('specs.acceleration','Acceleration')]:
      val = obj['specs'].get(key[6:],'') if key.startswith('specs.') else obj.get(key,'')
      text = ', '.join(map(str,val)) if isinstance(val,list) else str(val or '')
      self.fields[key] = W.QLineEdit(text)
      self.form.addRow(label,self.fields[key])
    self.panel.addLayout(self.form)
    self.panel.addWidget(button('Calculate from dyno and road test',self.calculate))
    self.description = W.QPlainTextEdit(str(obj.get('description') or ''))
    self.description.setPlaceholderText('Description')
    self.description.setMaximumHeight(80)
    self.panel.addWidget(self.description)
    self.source = W.QComboBox()
    self.source.addItems(['Studio camera','Main viewport frame','Keep existing preview'])
    self.source.model().item(1).setEnabled(e.live_view is None)
    self.panel.addLayout(row('Preview',self.source))
    self.apply.setText('Save car card')
    self.status.setText(self.photo+'  ·  The image will be fitted to 16:9. Existing metadata fields are preserved.')
    if not self.expected[self.path]:
      self.calculate()

  def calculate(self):
    try:
      from .vehicle_lab import LabData
      from ..vehicle_dynamics import Engine,Road
      docs = LabData(self.folder).docs
      engine = Engine(docs)
      try:
        road = Road(docs,engine)
      except ValueError:
        road = None
      points = engine.dyno(gear=len(road.ratios) if road else 1)
      peak = max(ps for _,_,ps in points)
      self.fields['specs.bhp'].setText(f'{peak*.98632:.0f} bhp')
      self.fields['specs.torque'].setText(f'{max(v for _,v,_ in points):.0f} Nm')
      self.curves = {'powerCurve':[[round(x,2),round(y*.98632,2)] for x,_,y in points],
                     'torqueCurve':[[round(x,2),round(y,2)] for x,y,_ in points]}
      car = docs.get('car.ini')
      if car:
        mass = float(car.get('BASIC','TOTALMASS','0'))
        if mass>0:
          self.fields['specs.weight'].setText(f'{mass:.0f} kg')
      if road:
        result = road.estimate()
        self.fields['specs.topspeed'].setText(f'{result.vmax:.0f} km/h')
        self.fields['specs.acceleration'].setText(f'{result.time100:.2f} s' if result.time100 else '')
      self.status.setText('Dyno · saved physics, '+('with static boost. ' if engine.turbos else 'base curve. ')+
                          ('Top speed and 0–100 are estimates.' if road else 'No road estimate. Check gear and tyre data.'))
    except Exception as exc:
      self.status.setText(str(exc))

  def photo_bytes(self):
    view = self.view if not self.source.currentIndex() else self.editor.view
    if view.custom_showroom and not view.custom_showroom.ready():
      raise ValueError('Wait for the main viewport to finish rendering.')
    if view is self.editor.view and view.selected:
      raise ValueError('Clear the main selection first to avoid an orange highlight.')
    img = view.grabFramebuffer()
    if img.isNull():
      raise ValueError('No rendered frame available.')
    img = img.scaled(1022,575,Qt.KeepAspectRatioByExpanding,Qt.SmoothTransformation)
    img = img.copy((img.width()-1022)//2,(img.height()-575)//2,1022,575)
    buf = C.QBuffer()
    buf.open(C.QIODevice.WriteOnly)
    if not img.save(buf,'JPG',96):
      raise ValueError('Cannot encode preview.')
    return bytes(buf.data())

  def run(self):
    fields = {k:w.text().strip() for k,w in self.fields.items()}
    fields.update(self.curves)
    fields['description'] = self.description.toPlainText()
    obj = files.card(self.folder,fields)
    changes = {self.path:json.dumps(obj,ensure_ascii=False,indent=2).encode()}
    if self.source.currentIndex()!=2:
      changes[self.photo] = self.photo_bytes()
    if self.write(changes,self.expected):
      self.editor._fill_skins()


def save_version(path,model,meta,folder):
  fd,tmp = tempfile.mkstemp(dir=path.parent,suffix='.partial')
  os.close(fd)
  try:
    with ZipFile(tmp,'w') as archive:
      archive.writestr('metadata.json',json.dumps(meta,ensure_ascii=False).encode())
      with archive.open('model.kn5','w',force_zip64=True) as f:
        kn5.write_stream(model,f)
      if folder:
        paths = list(files.version_files(folder))
        before = {p:files.stamp(p) for name,p in paths}
        for name,p in paths:
          archive.write(p,'car/'+name,compress_type=ZIP_DEFLATED)
        if any(files.stamp(p)!=t for p,t in before.items()):
          raise ValueError('Car files changed during the snapshot. Try again.')
    os.replace(tmp,path)
  finally:
    Path(tmp).unlink(missing_ok=True)


def read_version(path,folder,restore_files):
  with ZipFile(path) as archive:
    meta = json.loads(archive.read('metadata.json'))
    model = kn5.read(archive.read('model.kn5'))
    changes,expected = {},{}
    if restore_files:
      if not folder or meta.get('folder')!=str(folder):
        raise ValueError('Only restore configuration into the original car folder.')
      # Restore only recognized existing files or whitelisted project documents.
      for name in archive.namelist():
        if not name.startswith('car/'):
          continue
        rel = name[4:]
        p = files.local(folder,rel)
        if not files.version_document(rel):
          continue
        expected[rel] = files.stamp(p)
        payload = archive.read(name)
        if not p.exists() or p.read_bytes()!=payload:
          changes[rel] = payload
    return meta,model,changes,expected


class Versions(Tool):
  def __init__(self,e):
    super().__init__(e,'Project versions')
    self.folder = Path(e.car.work_dir) if e.car and e.car.saved else None
    self.key = os.path.normcase(os.path.abspath(e.source))
    self.base = e.autosave.folder.parent/'Versions'/hashlib.sha256(self.key.encode()).hexdigest()[:24]
    self.label = W.QLineEdit()
    self.label.setPlaceholderText('Version name or note')
    self.panel.addLayout(row(self.label,button('Create version',self.create)))
    self.table = W.QTreeWidget()
    self.table.setRootIsDecorated(False)
    self.table.setHeaderLabels(['Saved','Version','Size'])
    self.table.header().setStretchLastSection(False)
    self.table.header().setSectionResizeMode(1,W.QHeaderView.Stretch)
    self.table.setColumnWidth(0,164)
    self.panel.addWidget(self.table,1)
    self.also = W.QCheckBox('Also restore saved physics, INIs, animations, collider and car card files')
    self.also.setEnabled(bool(self.folder))
    self.panel.addWidget(self.also)
    self.panel.addWidget(note('Model rollback is undoable until the project closes. File rollback writes to disk with backups and keeps newer extra files. '
                              'Versions exclude sound banks, LODs, data.acd and external textures.'))
    self.panel.addLayout(row(button('Open version folder',self.open_folder),None,button('Delete version…',self.remove)))
    self.apply.setText('Restore selected version')
    self.refresh()

  def open_folder(self):
    self.base.mkdir(parents=True,exist_ok=True)
    G.QDesktopServices.openUrl(C.QUrl.fromLocalFile(str(self.base)))

  def refresh(self):
    self.table.clear()
    for path in sorted(self.base.glob('*.acversion'),reverse=True):
      try:
        with ZipFile(path) as f:
          data = json.loads(f.read('metadata.json'))
        it = W.QTreeWidgetItem([data['date'],data['name'],f'{path.stat().st_size/1048576:.1f} MB'])
        it.setData(0,Qt.UserRole,str(path))
        it.setToolTip(1,data['name'])
        self.table.addTopLevelItem(it)
      except Exception:
        continue
    self.table.setCurrentItem(self.table.topLevelItem(0))
    self.apply.setEnabled(bool(self.table.currentItem()))
    self.status.setText(f'{self.table.topLevelItemCount()} versions · {self.key}')

  def create(self):
    try:
      e = self.editor
      guard_data(e,[])
      self.base.mkdir(parents=True,exist_ok=True)
      now = datetime.now()
      path = self.base/(now.strftime('%Y%m%d-%H%M%S-%f')+'-'+uuid4().hex[:6]+'.acversion')
      meta = dict(date=now.strftime('%d %b %Y  %H:%M:%S'),source=self.key,kind=e.source_kind,
                  name=self.label.text().strip() or Path(e.source).stem,folder=str(self.folder) if self.folder else None,
                  imported=sorted(e.imported_textures),options=e._settings_payload() if e.source_kind=='fbx' else {})
      work(self,'Creating version',save_version,path,e.model,meta,self.folder)
      self.label.clear()
      self.refresh()
    except Exception as exc:
      self.status.setText(str(exc))

  def remove(self):
    item = self.table.currentItem()
    if item and W.QMessageBox.question(self,'Delete version','Delete the selected version permanently?',
          W.QMessageBox.Yes|W.QMessageBox.No,W.QMessageBox.No)==W.QMessageBox.Yes:
      try:
        Path(item.data(0,Qt.UserRole)).unlink()
        self.refresh()
      except OSError as exc:
        self.status.setText(str(exc))

  def run(self):
    e = self.editor
    guard_data(e,[])
    path = Path(self.table.currentItem().data(0,Qt.UserRole))
    meta,model,changes,expected = work(self,'Reading version',read_version,path,self.folder,self.also.isChecked())
    if meta['source']!=self.key or meta['kind']!=e.source_kind:
      raise ValueError('This version belongs to a different project.')
    extra = []
    if e.source_kind=='fbx':
      options = meta['options']
      original = options['import']
      for k,v in dict(source_materials=options.get('source_materials',{}),imported_textures=set(meta['imported']),
                       material_options={k:original[k] for k in ('materials','texture_dir') if k in original},
                       use_ks_ini=original.get('ks_ini',True),fbx_options=(original.get('up'),original.get('scale')),
                       export_path=options.get('export_path')).items():
        extra.append((e,k,getattr(e,k),v))
    if changes:
      guard_data(e,changes)
      box = W.QMessageBox(W.QMessageBox.Question,'Restore version',
        f'Restore the model and replace {len(changes)} files on disk? File changes have a backup and are outside Ctrl+Z.',
        W.QMessageBox.Yes|W.QMessageBox.No,self)
      box.setDetailedText('\n'.join(changes))
      box.setDefaultButton(W.QMessageBox.No)
      if box.exec()!=W.QMessageBox.Yes:
        return
      work(self,'Restoring files',files.commit,self.folder,changes,expected)
    swap_model(e,model,'restore project version',extra)
    if changes:
      self.reload()
    self.message('Version restored. Review the model before saving. Ctrl+Z undoes model changes.')


class Package(Tool):
  def __init__(self,e):
    super().__init__(e,'Package car for Content Manager')
    self.folder = require_saved(e)
    self.panel.addWidget(note('ZIP layout · content/cars/'+self.folder.name+'/   ·   Saved files only'))
    self.table = W.QTreeWidget()
    self.table.setHeaderLabels(['Level','Dependency check'])
    self.table.setRootIsDecorated(False)
    self.table.setWordWrap(True)
    self.panel.addWidget(self.table,1)
    self.panel.addWidget(note('Includes the active models, car assets, sound, skins and local configuration. Skips SDK backups and source projects. '
                              'Check third-party redistribution rights and shared CSP dependencies before sharing.'))
    self.override = W.QCheckBox('Create an incomplete archive despite the errors')
    self.panel.addWidget(self.override)
    self.panel.addWidget(button('Check again',self.check))
    self.apply.setText('Build ZIP…')
    self.check()

  def check(self):
    self.table.clear()
    try:
      issues = work(self,'Checking dependencies',files.audit,self.folder,self.model)
      for level,text in issues:
        item = W.QTreeWidgetItem([level.title(),text])
        item.setToolTip(1,text)
        item.setForeground(0,G.QColor('#ff736e' if level=='error' else '#ffbf78'))
        self.table.addTopLevelItem(item)
      self.errors = sum(k=='error' for k,t in issues)
      self.override.setVisible(bool(self.errors))
      self.override.setChecked(False)
      self.status.setText(f'{self.errors} errors · {len(issues)-self.errors} warnings')
      self.apply.setEnabled(True)
    except Exception as exc:
      self.status.setText(str(exc))
      self.apply.setEnabled(False)

  def run(self):
    guard_data(self.editor,[])
    if self.editor.dirty:
      raise ValueError('Save the current model before creating a package.')
    if self.errors and not self.override.isChecked():
      raise ValueError('Resolve the errors or confirm an incomplete archive.')
    dest,_ = W.QFileDialog.getSaveFileName(self,'Build ZIP',str(Path.home()/(self.folder.name+'.zip')),'ZIP (*.zip)')
    if not dest:
      return
    if not dest.lower().endswith('.zip'):
      raise ValueError('Choose a .zip destination.')
    n = work(self,'Packaging car',files.package,self.folder,Path(dest))
    self.message(f'{n} files packed · {dest}')


class Practice(Tool):
  def __init__(self,e):
    super().__init__(e,'Test drive · offline practice')
    self.resize(540,335)
    self.folder = require_saved(e)
    self.root = Path(e._ac_dir() or '')
    if self.folder.resolve().parent!=(self.root/'content/cars').resolve():
      raise ValueError('Save the car in the game’s content/cars folder before starting a session.')
    self.ini = Path(C.QStandardPaths.writableLocation(C.QStandardPaths.DocumentsLocation))/'Assetto Corsa/cfg/race.ini'
    self.panel.addWidget(note('Practice in '+self.folder.name+' using the saved model. Start Steam first and close any running race.'))
    self.track,self.skin = SearchCombo(),SearchCombo()
    for track,layout in practice.tracks(self.root):
      self.track.addItem(track+(' · '+layout if layout else ''),(track,layout))
    self.track.setCurrentIndex(max(0,self.track.findText(e.settings.value('studio_track','drift'))))
    for p in sorted((self.folder/'skins').glob('*')):
      if p.is_dir():
        self.skin.addItem(p.name)
    self.skin.setCurrentText(e.skin_box.currentText())
    self.minutes = spin(0,0,180,' min')
    self.minutes.setSpecialValueText('Unlimited')
    form = W.QFormLayout()
    for name,w in [('Track and layout',self.track),('Skin',self.skin),('Session',self.minutes)]:
      form.addRow(name,w)
    self.panel.addLayout(form)
    self.panel.addWidget(note('Launches acs.exe. The current race.ini is backed up and restored after the session unless another application edits it.'))
    self.apply.setText('Start practice')
    self.apply.setEnabled(bool(self.track.count() and self.skin.count()))

  def run(self):
    e = self.editor
    guard_data(e,[])
    if e.dirty:
      raise ValueError('Save the model before testing.')
    active = files.active_models(self.folder)
    if not active or not (self.folder/active[0]).is_file():
      raise ValueError('Check LOD_0 and save a valid car before driving.')
    if e.car.model_file.lower()!=active[0].lower() and W.QMessageBox.question(self,'Test drive',
        'The active model is '+active[0]+'. Drive this version instead?')!=W.QMessageBox.Yes:
      return
    track,layout = self.track.currentData()
    backup = e.test_drive.launch(self.root,self.ini,self.folder.name,self.skin.currentText(),
                                 track,layout,int(self.minutes.value()))
    e.settings.setValue('studio_track',self.track.currentText())
    self.message('Started practice.'+(' Backup · '+str(backup) if backup else ''))
