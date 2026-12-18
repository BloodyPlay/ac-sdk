"""Review missing textures, replacement batches and DDS conversions before applying."""
from pathlib import Path
import threading

from PySide6 import QtCore as C, QtGui as G, QtWidgets as W
from PySide6.QtCore import Qt

from .. import dds, texture_manager as tm
from .editor import _Job


def _size(n):
  return f'{n/1048576:.1f} MB' if n>=1048576 else f'{n/1024:.1f} KB'


def _label(text=''):
  label = W.QLabel(text)
  label.setTextFormat(Qt.PlainText)
  label.setTextInteractionFlags(Qt.TextSelectableByMouse)
  label.setWordWrap(True)
  label.setMinimumWidth(0)
  return label


def _preview(data,channel):
  if not data:
    return 'No image',None
  with dds.open_texture(data) as image:
    fmt = image.format
    if fmt=='DDS' and data[84:87]==b'DXT':
      fmt = data[84:88].decode('ascii','replace')
    description = f'{image.width} × {image.height} · {fmt}\n{_size(len(data))}'
    rgba = image.convert('RGBA')
    if channel==0:
      rgba = rgba.convert('RGB')
    elif channel==2:
      rgba = rgba.getchannel('A')
    rgba.thumbnail((192,192))
    img = G.QImage(rgba.convert('RGBA').tobytes(),rgba.width,rgba.height,
                   rgba.width*4,G.QImage.Format_RGBA8888).copy()
    return description,img


class _Progress(C.QObject):
  tick = C.Signal(int,int,str)

  def report(self,i,n,name):
    self.tick.emit(i,n,name)


class _TextureRow(W.QTreeWidgetItem):
  def __lt__(self,other):
    column = self.treeWidget().sortColumn()
    if column in (1,2):
      return self.data(column,Qt.UserRole)<other.data(column,Qt.UserRole)
    return self.text(column).lower()<other.text(column).lower()


class TextureManager(W.QDialog):
  def __init__(self,editor):
    super().__init__(editor)
    self.editor = editor
    self.model = editor.model
    self.entries = tm.inventory(self.model)
    self.original_size = sum(len(t.data) for t in self.model.textures)
    self.changes,self.issues = {},{}
    self.job = self.preview_job = None
    self.cancel = threading.Event()
    self.setWindowTitle('Texture manager')
    self.resize(1170,690)
    layout = W.QVBoxLayout(self)
    layout.setContentsMargins(15,14,15,14)
    layout.setSpacing(10)

    def button(row,text,fn,tip=''):
      b = W.QPushButton(text)
      b.setAutoDefault(False)
      b.clicked.connect(fn)
      b.setToolTip(tip)
      row.addWidget(b)
      return b

    self.summary = _label()
    self.summary.setStyleSheet('font-size: 15px; font-weight: bold;')
    layout.addWidget(self.summary)
    self.tools = W.QWidget()
    bar = W.QVBoxLayout(self.tools)
    bar.setContentsMargins(0,0,0,0)
    layout.addWidget(self.tools)
    row = W.QHBoxLayout()
    row.addWidget(W.QLabel('Source folder'))
    default = (getattr(editor,'material_options',{}) or {}).get('texture_dir')
    self.folder = W.QLineEdit(str(default or (Path(editor.source).parent if editor.source else '')))
    self.folder.setClearButtonEnabled(True)
    self.folder.setPlaceholderText('Empty searches only the model')
    row.addWidget(self.folder,1)
    button(row,'Browse…',self.browse)
    self.find = button(row,'Find missing',lambda:self.start('missing'),
        'Search every missing reference and checker in the model and folder tree. Skip skins and duplicate matches.')
    bar.addLayout(row)
    row = W.QHBoxLayout()
    self.search = W.QLineEdit()
    self.search.setClearButtonEnabled(True)
    self.search.setPlaceholderText('Search texture, material or shader slot')
    self.search.textChanged.connect(self.filter)
    row.addWidget(self.search,1)
    self.mode = W.QComboBox()
    self.mode.addItems(['All textures','Missing & checkers','Non-DDS','Unused','Staged changes','Needs review'])
    self.mode.currentIndexChanged.connect(self.filter)
    row.addWidget(self.mode)
    button(row,'Select visible',self.select_visible)
    self.match = button(row,'Match folder',lambda:self.start('folder'),
        'Replace the selected textures with matching files from the folder and subfolders.')
    self.replace = button(row,'Replace file…',self.replace_file,
        'Use one image for all selected textures.')
    self.dds = button(row,'Convert to DDS',lambda:self.start('dds'),
        'Convert selected images with mipmaps. Opaque images use DXT1, transparency uses DXT5.')
    self.revert = button(row,'Revert selected',self.revert_selected)
    bar.addLayout(row)

    middle = W.QHBoxLayout()
    layout.addLayout(middle,1)
    self.table = W.QTreeWidget()
    self.table.setRootIsDecorated(False)
    self.table.setAlternatingRowColors(True)
    self.table.setUniformRowHeights(True)
    self.table.setSelectionMode(W.QAbstractItemView.ExtendedSelection)
    self.table.setHeaderLabels(['Texture','Slots','Original','Action','Result'])
    self.table.header().setStretchLastSection(False)
    for col in (0,4):
      self.table.header().setSectionResizeMode(col,W.QHeaderView.Stretch)
    for col,width in [(1,50),(2,84),(3,105)]:
      self.table.setColumnWidth(col,width)
    self.rows = {}
    for key in sorted(self.entries,key=lambda k:(not self.entries[k].missing,k)):
      entry = self.entries[key]
      item = _TextureRow([entry.name,str(len(entry.users)),_size(len(entry.data or b''))])
      item.setData(0,Qt.UserRole,key)
      item.setData(1,Qt.UserRole,len(entry.users))
      item.setData(2,Qt.UserRole,len(entry.data or b''))
      item.setToolTip(0,entry.name)
      self.table.addTopLevelItem(item)
      self.rows[key] = item
    self.table.header().setSortIndicator(-1,Qt.AscendingOrder)
    self.table.setSortingEnabled(True)
    self.table.itemSelectionChanged.connect(self.buttons)
    self.table.currentItemChanged.connect(self.details)
    middle.addWidget(self.table,1)

    side = W.QWidget()
    side.setFixedWidth(405)
    info = W.QVBoxLayout(side)
    info.setContentsMargins(6,0,0,0)
    middle.addWidget(side)
    row = W.QHBoxLayout()
    row.addWidget(W.QLabel('Image preview'),1)
    self.channel = W.QComboBox()
    self.channel.addItems(['RGB','RGBA','Alpha'])
    self.channel.currentIndexChanged.connect(self.details)
    row.addWidget(self.channel)
    info.addLayout(row)
    pair = W.QGridLayout()
    self.images = []
    for i,title in enumerate(('Original','After applying')):
      pair.addWidget(W.QLabel(title),0,i,Qt.AlignCenter)
      preview = W.QLabel()
      preview.setAlignment(Qt.AlignCenter)
      preview.setFixedSize(194,194)
      preview.setStyleSheet('background: palette(base);')
      pair.addWidget(preview,1,i)
      caption = _label()
      caption.setAlignment(Qt.AlignCenter)
      caption.setMinimumHeight(36)
      pair.addWidget(caption,2,i)
      self.images.append((preview,caption))
    info.addLayout(pair)
    self.detail = _label()
    info.addWidget(self.detail)
    self.users = W.QListWidget()
    self.users.setAlternatingRowColors(True)
    info.addWidget(self.users,1)

    self.status = _label('Find missing images in the model and folder. For batch replacement, select rows and use Match folder.')
    layout.addWidget(self.status)
    row = W.QHBoxLayout()
    self.progress = W.QProgressBar()
    self.progress.hide()
    row.addWidget(self.progress,1)
    self.stop = button(row,'Stop',self.cancel.set)
    self.stop.hide()
    self.selection = W.QLabel()
    row.addWidget(self.selection)
    row.addStretch()
    self.reset = button(row,'Clear changes',self.clear_changes)
    button(row,'Cancel',self.reject)
    self.commit = button(row,'Apply changes',self.apply)
    self.commit.setToolTip('Update the model in memory. Ctrl+Z undoes the entire batch.')
    layout.addLayout(row)
    self.refresh()
    current = editor.tex_list.currentRow()
    if 0<=current<len(self.model.textures):
      self.table.setCurrentItem(self.rows[self.model.textures[current].name.lower()])

  def browse(self):
    folder = W.QFileDialog.getExistingDirectory(self,'Texture source folder',self.folder.text())
    if folder:
      self.folder.setText(folder)

  def replace_file(self):
    files = ' '.join('*'+s for s in tm.EXTENSIONS)
    file,_ = W.QFileDialog.getOpenFileName(self,f'Replace {len(self.selected())} selected texture(s)',
                                            self.folder.text(),f'Images ({files})')
    if file:
      self.start('replace',file)

  def selected(self):
    return [item.data(0,Qt.UserRole) for item in self.table.selectedItems() if not item.isHidden()]

  def select_visible(self):
    with C.QSignalBlocker(self.table):
      for item in self.rows.values():
        item.setSelected(not item.isHidden())
    self.buttons()

  def current(self):
    item = self.table.currentItem()
    if item and not item.isHidden():
      return item.data(0,Qt.UserRole)

  def buttons(self):
    keys = self.selected()
    self.selection.setText(f'{len(keys)} selected   ·   Ctrl or Shift for multiple rows')
    for b in (self.match,self.replace,self.dds):
      b.setEnabled(bool(keys))
    self.revert.setEnabled(any(k in self.changes or k in self.issues for k in keys))
    self.commit.setEnabled(bool(self.changes) and not self.job)
    self.commit.setText(f'Apply changes ({len(self.changes)})')
    self.reset.setEnabled(bool(self.changes or self.issues) and not self.job)

  def filter(self):
    mode,words = self.mode.currentIndex(),self.search.text().lower().split()
    first = None
    with C.QSignalBlocker(self.table):
      for key,item in self.rows.items():
        entry = self.entries[key]
        ok = [True,entry.missing,bool(entry.data and not entry.data.startswith(b'DDS ')),
              not entry.users,key in self.changes,key in self.issues or entry.duplicate][mode]
        haystack = key+' '+item.text(4).lower()+' '+' '.join(' '.join(u).lower() for u in entry.users)
        show = ok and all(word in haystack for word in words)
        item.setHidden(not show)
        if not show:
          item.setSelected(False)
        elif first is None:
          first = item
      if not self.current():
        self.table.setCurrentItem(first)
    self.buttons()
    self.details()

  def refresh(self):
    missing = sum(1 for k,e in self.entries.items() if e.missing and k not in self.changes)
    self.find.setEnabled(bool(missing))
    delta = 0
    for key,item in self.rows.items():
      old = self.entries[key]
      change = self.changes.get(key)
      new = tm.resolve(self.entries,self.changes,key)
      error = self.issues.get(key,'')
      if change:
        delta += (0 if change.link else len(new.data))-len(old.data or b'')
        action = 'Relink' if change.link else 'Restore' if old.missing else 'Replace'
        if not change.link and new.data.startswith(b'DDS ') and not (old.data or b'').startswith(b'DDS '):
          action += ' · DDS'
      else:
        action = ('Duplicate' if old.duplicate else 'Checker' if old.missing and old.data else
                  'Missing' if old.missing else 'Unused' if not old.users else 'Embedded')
      item.setText(3,('! ' if error else '')+action)
      color = ('#ffac72' if error or old.duplicate else '#73d9ac' if change else
               '#ff8785' if old.missing else '#adafb5')
      item.setForeground(3,G.QColor(color))
      item.setText(4,new.name if change else error)
      item.setToolTip(4,error or (change.source if change else ''))
      item.setToolTip(3,error)
    size = _size(self.original_size)
    if delta:
      size += ' → '+_size(self.original_size+delta)
    self.summary.setText(f'{len(self.model.textures)} embedded    ·    {missing} missing or checkers    ·    '
                         f'{len(self.changes)} staged    ·    {size}')
    self.filter()

  def details(self):
    key = self.current()
    self.users.clear()
    self.detail.clear()
    for preview,caption in self.images:
      preview.clear()
      caption.clear()
    self.wanted = None
    if not key:
      return
    old,change = self.entries[key],self.changes.get(key)
    new = tm.resolve(self.entries,self.changes,key)
    self.users.addItems([f'{m}   ·   {slot}' for m,slot in old.users] or ['No material assignments'])
    lines = [old.name+'  →  '+new.name if change else old.name]
    if change:
      lines.append(change.source)
    if key in self.issues:
      lines.append(self.issues[key]+(' Previous change retained.' if change else ''))
    self.detail.setText('\n'.join(lines))
    self.wanted = (key,self.channel.currentIndex(),id(new.data))
    if not self.preview_job:
      self.load_preview()

  def load_preview(self):
    self.loading = self.wanted
    key,channel,_ = self.loading
    old = self.entries[key]
    new = tm.resolve(self.entries,self.changes,key)
    def images():
      result = []
      for data in (old.data,new.data):
        if data is old.data and result:
          result.append(result[0])
          continue
        try:
          result.append(_preview(data,channel))
        except Exception:
          result.append(('No preview',None))
      return result
    self.preview_job = _Job(images)
    self.preview_job.signals.result.connect(self.preview_ready)
    C.QThreadPool.globalInstance().start(self.preview_job)

  @C.Slot(object)
  def preview_ready(self,result):
    self.preview_job = None
    if not self.wanted:
      return
    if self.wanted!=self.loading:
      self.load_preview()
      return
    for (preview,caption),(description,img) in zip(self.images,result):
      caption.setText(description)
      if img is not None:
        preview.setPixmap(G.QPixmap.fromImage(img).scaled(192,192,Qt.KeepAspectRatio,Qt.SmoothTransformation))

  def start(self,mode,file=None):
    if self.job:
      return
    self.finding = mode=='missing'
    self.keys = list(self.entries) if mode=='missing' else self.selected()
    if mode=='missing':
      self.keys = [k for k in self.keys if self.entries[k].missing and k not in self.changes]
    path = file or self.folder.text().strip() or None
    if mode=='folder' and not path:
      self.status.setText('Choose a folder for batch replacement.')
      return
    car = self.editor.car.work_dir if self.editor.car else None
    self.cancel.clear()
    self.report = _Progress()
    self.report.tick.connect(self.progress_tick)
    self.job = _Job(tm.plan,self.entries,self.changes,self.keys,mode,path,car,
                    set(self.editor.imported_textures),self.cancel.is_set,self.report.report)
    self.job.signals.result.connect(self.ready)
    self.job.signals.error.connect(self.failed)
    self.status.setText('Preparing changes…')
    self.tools.setEnabled(False)
    self.progress.setRange(0,0)
    self.progress.show()
    self.stop.show()
    self.buttons()
    C.QThreadPool.globalInstance().start(self.job)

  @C.Slot(int,int,str)
  def progress_tick(self,i,n,name):
    if self.job:
      self.status.setText(f'{i+1} / {n}   ·   {name}')
      self.progress.setRange(0,n)
      self.progress.setValue(i)

  @C.Slot(object)
  def ready(self,result):
    self.job = None
    self.tools.setEnabled(True)
    self.stop.hide()
    self.progress.hide()
    if self.cancel.is_set():
      self.status.setText('Stopped. Previous changes retained.')
    elif result:
      self.changes,errors = result
      for key in self.keys:
        self.issues.pop(key,None)
      self.issues.update(errors)
      self.status.setText('Review staged changes before applying. Ctrl+Z undoes the batch.'
                          if not errors else f'{len(errors)} skipped. Use Needs review for details. '
                          'Previous staged changes on skipped rows are retained.')
      staged = next((self.rows[k] for k in self.keys if k in self.changes and not self.rows[k].isHidden()),None)
      if staged and self.finding:
        self.table.setCurrentItem(staged)
    self.refresh()

  @C.Slot(str)
  def failed(self,message):
    self.ready(None)
    self.status.setText(message.splitlines()[0])

  def revert_selected(self):
    for key in self.selected():
      self.changes.pop(key,None)
      self.issues.pop(key,None)
    self.refresh()

  def clear_changes(self):
    self.changes.clear()
    self.issues.clear()
    self.status.setText('Changes cleared.')
    self.refresh()

  def reject(self):
    self.cancel.set()
    super().reject()

  def apply(self):
    if self.job or not self.changes:
      return
    e = self.editor
    if e.model is not self.model:
      self.status.setText('The active model changed. Reopen Texture manager.')
      return
    try:
      tm.apply(self.model,self.entries,self.changes)
    except ValueError as exc:
      self.status.setText(str(exc))
      return
    e._record('texture batch')
    key = self.current() or next(iter(self.changes))
    tex = self.model.texture(tm.resolve(self.entries,self.changes,key).name)
    if e.props.currentWidget() is e.tex_panel and not tex:
      e.props.setCurrentWidget(e.props_empty)
    e._fill_textures(tex if e.props.currentWidget() is e.tex_panel else None)
    if e.props.currentWidget() is e.mat_panel and e.mat_panel.material:
      e.mat_panel.show_material(e.mat_panel.material,self.model)
    e._refresh_textures()
    e.view.materials_changed()
    e._issues_timer.start()
    e._refresh_car_window()
    e.statusBar().showMessage(f'Applied {len(self.changes)} texture changes. Save to keep them.',6000)
    self.accept()


def open_texture_manager(editor):
  if not editor.model:
    return
  if editor._jobs or editor._saving:
    editor.statusBar().showMessage('Wait for the current model operation to finish.',4000)
    return
  dialog = TextureManager(editor)
  try:
    dialog.exec()
  finally:
    dialog.deleteLater()
