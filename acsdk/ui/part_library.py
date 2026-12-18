"""Reuse complete assemblies between projects. Capture never mutates the source."""
from pathlib import Path

from PySide6 import QtCore as C, QtGui as G, QtWidgets as W
from PySide6.QtCore import Qt

from .. import kn5, part_library as lib, studio_files, viewer
from .production import Parts,Tool,button,note,row,work


def location(editor):
  return editor.autosave.folder.parent/'Parts'


def missing_text(names):
  if not names:
    return ''
  return f'\n{len(names)} missing textures · '+', '.join(names[:3])+('…' if len(names)>3 else '')


def fields(panel,data):
  name,tags = W.QLineEdit(data.get('name','')),W.QLineEdit(data.get('tags',''))
  name.setPlaceholderText('Part name')
  tags.setPlaceholderText('Optional search terms')
  for widget in (name,tags):
    widget.setMaxLength(120)
  category = W.QComboBox()
  category.addItems(lib.CATEGORIES)
  category.setCurrentText(data.get('category','Other'))
  form = W.QFormLayout()
  form.addRow('Name',name)
  form.addRow('Category',category)
  form.addRow('Tags',tags)
  panel.addLayout(form)
  return name,category,tags


class Capture(Tool):
  def __init__(self,e,source,selection,path):
    super().__init__(e,'Add to parts library',True)
    self.source,self.path = source,path
    self.saved = self.part = None
    self.selected = {id(n):n for n in selection}
    self.parent_of = {id(child):n for n,_,_ in source.root.walk() for child in n.children}
    self.with_view()
    self.view.environment = 'studio'
    self.view.mesh_clicked.connect(self.pick)
    self.view.set_scene(viewer.build_from_model(source))
    self.panel.addWidget(note('Click a part. Ctrl+click adds or removes a mesh. Select a parent for a complete assembly.'))
    self.list = W.QListWidget()
    self.list.setMinimumWidth(310)
    self.panel.addWidget(self.list,1)
    self.panel.addLayout(row(button('↑ Parent',self.parent_item),button('Remove',self.remove),
                             button('Clear',self.clear)))
    self.name,self.category,self.tags = fields(self.panel,{})
    self.auto_name = True
    self.name.textEdited.connect(self.edited)
    self.isolate = W.QCheckBox('Preview isolated selection')
    self.panel.addLayout(row(self.isolate,button('Fit',self.view.frame)))
    self.isolate.toggled.connect(self.preview)
    self.panel.addWidget(note('The library stores rigid parts with their original pivots, materials and embedded textures. External skins and CSP files stay with the car.'))
    self.apply.setText('Save to library')
    self.refresh()

  def edited(self):
    self.auto_name = False

  def pick(self,n,toggle=False):
    if not n or self.isolate.isChecked():
      return
    if not toggle:
      self.selected.clear()
    if id(n) in self.selected:
      self.selected.pop(id(n))
    else:
      self.selected[id(n)] = n
    self.refresh()

  def parent_item(self):
    i = self.list.currentRow()
    if i<0:
      return
    key = list(self.selected)[i]
    parent = self.parent_of.get(key)
    if parent is None:
      return
    self.selected.pop(key)
    self.selected[id(parent)] = parent
    self.refresh()

  def remove(self):
    i = self.list.currentRow()
    if i>=0:
      self.selected.pop(list(self.selected)[i])
      self.refresh()

  def clear(self):
    self.selected.clear()
    self.refresh()

  def refresh(self):
    self.part = None
    self.list.clear()
    self.list.addItems([n.name for n in self.selected.values()])
    self.list.setCurrentRow(len(self.selected)-1)
    if self.auto_name and self.selected:
      text = next(iter(self.selected.values())).name
      self.name.setText(text)
      self.category.setCurrentText(next((name for token,name in [
          ('wheel','Wheels'),('rim','Wheels'),('steer','Steering wheels'),('seat','Seats'),
          ('lamp','Lights'),('light','Lights'),('bumper','Body kits')] if token in text.lower()),'Other'))
    self.apply.setEnabled(bool(self.selected))
    self.isolate.setEnabled(bool(self.selected))
    if self.isolate.isChecked() and not self.selected:
      self.isolate.setChecked(False)
    else:
      self.preview()

  def assemble(self):
    if self.part is None:
      self.part,self.missing = lib.extract(self.source,self.selected.values())
    return self.part

  def preview(self):
    if self.isolate.isChecked():
      try:
        model = self.assemble()
        self.view.set_scene(viewer.build_from_model(model))
        self.view.set_selected(set())
        self.status.setText(lib.summary(model)+missing_text(self.missing))
        return
      except Exception as exc:
        self.isolate.setChecked(False)
        self.status.setText(str(exc))
        return
    if self.view.scene.model is not self.source:
      self.view.set_scene(viewer.build_from_model(self.source))
    chosen = {id(child) for n in self.selected.values() for child,_,_ in n.walk()}
    ids = {i for i,n in enumerate(self.view.scene.mesh_nodes) if id(n) in chosen}
    self.view.set_selected(ids)
    self.status.setText(f'{len(ids)} meshes selected   ·   {Path(self.path).name}')

  def run(self):
    if not self.name.text().strip():
      raise ValueError('Enter a part name.')
    model = self.assemble()
    if self.missing and W.QMessageBox.question(self,'Missing textures',
          'Some source textures are missing. Save this part with unresolved references?\n'+
          '\n'.join(self.missing[:12]),W.QMessageBox.Yes|W.QMessageBox.No,W.QMessageBox.No)!=W.QMessageBox.Yes:
      return
    self.isolate.setChecked(True)
    if not self.isolate.isChecked():
      return
    frame = self.view.grabFramebuffer()
    buf = C.QBuffer()
    buf.open(C.QIODevice.WriteOnly)
    if not frame.isNull():
      frame.scaled(192,128,Qt.KeepAspectRatio,Qt.SmoothTransformation).save(buf,'PNG')
    self.saved = work(self,'Saving reusable part',lib.save,location(self.editor),model,
                      self.name.text(),self.category.currentText(),self.tags.text(),self.path,
                      self.missing,bytes(buf.data()))
    self.message('Saved to Parts library · '+self.name.text())


def capture(e,model,selected,path):
  dialog = Capture(e,model,selected,path)
  try:
    dialog.exec()
    return dialog.saved
  finally:
    dialog.deleteLater()


class PartLibrary(Tool):
  def __init__(self,e):
    super().__init__(e,'Parts library',True)
    self.base = location(e)
    self.current = self.part = None
    self.with_view()
    self.view.environment = 'studio'
    self.empty = note('Select a part to preview it.')
    self.empty.setAlignment(Qt.AlignCenter)
    self.main.insertWidget(0,self.empty,1)
    self.panel.addLayout(row(button('+ Add from current car…',self.add),button('Open folder',self.open_folder)))
    self.search = W.QLineEdit()
    self.search.setPlaceholderText('Search by name, car or tag')
    self.search.setClearButtonEnabled(True)
    self.category = W.QComboBox()
    self.category.addItems(['All categories',*lib.CATEGORIES])
    self.panel.addLayout(row(self.search,self.category))
    self.list = W.QListWidget()
    self.list.setMinimumWidth(390)
    self.list.setIconSize(C.QSize(100,68))
    self.list.setSpacing(3)
    self.panel.addWidget(self.list,1)
    self.archived = W.QCheckBox('Archived')
    self.rename = button('Edit details…',self.edit)
    self.archive = button('Archive',self.toggle_archive)
    self.panel.addLayout(row(self.archived,None,self.rename,self.archive))
    self.panel.addWidget(note('Double-click a part to position, attach or replace it. The saved library copy stays unchanged.'))
    self.apply.setText('Place in car…')
    self.list.currentItemChanged.connect(self.load)
    self.list.itemDoubleClicked.connect(self.execute)
    self.archived.toggled.connect(self.redraw)
    self.category.currentIndexChanged.connect(self.redraw)
    self.search.textChanged.connect(self.redraw)
    self.reload()

  def reload(self,path=None):
    self.items,self.errors = lib.catalog(self.base)
    self.redraw(wanted=path)

  def redraw(self,*_,wanted=None):
    target = wanted or self.current
    index = 0
    with C.QSignalBlocker(self.list):
      self.list.clear()
      for i,(folder,data) in enumerate(self.items):
        if self.archived.isChecked()!=bool(data.get('archived')):
          continue
        if self.category.currentIndex() and self.category.currentText()!=data['category']:
          continue
        text = ' '.join(data[k] for k in ('name','category','tags','source')).casefold()
        if not all(word in text for word in self.search.text().casefold().split()):
          continue
        if folder==target:
          index = self.list.count()
        icon = G.QIcon()
        if not studio_files.linked(folder/'preview.png'):
          icon = G.QIcon(str(folder/'preview.png'))
        label = data['name']+'\n'+data['category']+'   ·   '+data['source']
        it = W.QListWidgetItem(icon,label)
        it.setToolTip(data['tags'] or label)
        it.setData(Qt.UserRole,i)
        it.setSizeHint(C.QSize(295,72))
        self.list.addItem(it)
      self.list.setCurrentRow(index)
    self.load()

  def load(self,*args):
    it = self.list.currentItem()
    self.archive.setText('Restore' if self.archived.isChecked() else 'Archive')
    for b in (self.archive,self.rename):
      b.setEnabled(bool(it))
    if it and self.part is not None:
      folder,data = self.items[it.data(Qt.UserRole)]
      if self.current==folder and self.data==data:
        return
    self.apply.setEnabled(False)
    self.part = self.current = None
    self.empty.show()
    self.view.hide()
    self.empty.setText('No matches.' if self.items else
                       'Your library is empty.\nUse + Add from current car to save your first part.')
    self.status.setText(f'{self.list.count()} parts   ·   {self.errors} unavailable')
    if not it:
      return
    self.current,self.data = self.items[it.data(Qt.UserRole)]
    try:
      self.part = kn5.read(lib.model_path(self.current))
      self.view.set_scene(viewer.build_from_model(self.part))
      self.status.setText(lib.summary(self.part)+missing_text(self.data.get('missing',[])))
      self.empty.hide()
      self.view.show()
      self.apply.setEnabled(not self.archived.isChecked())
    except Exception as exc:
      self.part = None
      self.empty.setText('Preview unavailable')
      self.status.setText(str(exc))

  def add(self):
    e = self.editor
    path = capture(e,e.model,e._selected_nodes(),e.source or 'Unsaved')
    if path:
      self.search.clear()
      self.category.setCurrentIndex(0)
      self.archived.setChecked(False)
      self.reload(path)

  def open_folder(self):
    try:
      self.base.mkdir(parents=True,exist_ok=True)
      G.QDesktopServices.openUrl(C.QUrl.fromLocalFile(str(self.current or self.base)))
    except OSError as exc:
      self.status.setText(str(exc))

  def edit(self):
    dlg = W.QDialog(self)
    dlg.setWindowTitle('Part details')
    dlg.resize(420,165)
    box = W.QVBoxLayout(dlg)
    name,category,tags = fields(box,self.data)
    box.addLayout(row(None,button('Cancel',dlg.reject),button('Save',dlg.accept)))
    if dlg.exec():
      self.change(name=name.text().strip(),category=category.currentText(),tags=tags.text().strip())
    dlg.deleteLater()

  def change(self,**kwargs):
    try:
      lib.update(self.current,self.data,**kwargs)
      self.reload(self.current)
    except Exception as exc:
      self.status.setText(str(exc))

  def toggle_archive(self):
    self.change(archived=not self.archived.isChecked())

  def run(self):
    if not self.apply.isEnabled() or not self.part:
      return
    dlg = Parts(self.editor,self.part,self.data['name'],library=True)
    try:
      if dlg.exec():
        self.accept()
    finally:
      dlg.deleteLater()
