"""Per-mesh interior lighting. The off palette is used when headlights are off."""
import math
import numpy as np
from PySide6 import QtCore as C, QtGui as G, QtWidgets as W
from PySide6.QtCore import Qt

from .. import carcheck, cardata, carphysics, effects, mirrors, viewer
from .. import interior_lights as cabin, studio_files as files
from .production import Tool,button,note,require_saved,row
from .studio_tools import Colour,control,group


class InteriorLights(Tool):
  def __init__(self,e):
    super().__init__(e,'Interior lighting · CSP',True)
    self.folder = require_saved(e)
    self.expected = files.snapshot(self.folder,[cabin.CONFIG,'data/lights.ini'])
    self.original = effects.read(files.local(self.folder,cabin.CONFIG))
    other,self.saved = cabin.parse(effects.decode(self.original)[0])
    self.undo = []
    self.loading = False
    data = cardata.CarData(self.folder)
    self.native = data.read('lights.ini')
    self.protected,self.bindings = cabin.conflicts(self.model,effects.decode(self.native)[0],other,not data.packed)
    self.bindings = {n:v for n,v in self.bindings.items() if n not in self.saved}
    self.saved.update({n:v[1] for n,v in self.bindings.items()})
    self.changes = self.saved.copy()
    self.with_view()
    self.view.environment = 'studio'
    self.view.ground = False
    self.view.set_scene(viewer.build_from_model(self.model,skin_dir=e.skin_box.currentData()))
    self.meshes = self.view.scene.mesh_nodes
    self.eye,self.exact = mirrors.eyes(data.read('car.ini'),self.view.scene.bounds)
    self.sign = carphysics.front_sign_of(carcheck.analyze(self.model))
    self.index = {id(n):i for i,n in enumerate(self.meshes)}
    self.mode = W.QComboBox()
    self.mode.addItems(['Day  ·  lights off','Night  ·  lights on'])
    self.mode.setCurrentIndex(1)
    self.highlight = W.QCheckBox('Highlight')
    self.panel.addLayout(row('Preview',self.mode,self.highlight))
    self.panel.addLayout(row(button('Driver view',self.driver),button('Cabin centre',self.centre),
                             button('Whole car',self.whole)))
    self.search = W.QLineEdit()
    self.search.setClearButtonEnabled(True)
    self.search.setPlaceholderText('Find mesh or material')
    self.filter_box = W.QComboBox()
    self.filter_box.addItems(['All meshes','Cabin suggestions','Assigned'])
    self.panel.addLayout(row(self.search,self.filter_box))
    self.table = W.QTreeWidget()
    self.table.setHeaderLabels(['Mesh','Material','Day','Night'])
    self.table.setSelectionMode(W.QAbstractItemView.ExtendedSelection)
    self.table.setRootIsDecorated(False)
    self.table.setMinimumWidth(420)
    self.table.setColumnWidth(0,145)
    self.table.setColumnWidth(1,142)
    self.table.setColumnWidth(2,52)
    self.table.setColumnWidth(3,52)
    self.suggested = []
    for i,n in enumerate(self.meshes):
      mat = self.model.materials[n.material].name if 0<=n.material<len(self.model.materials) else ''
      it = W.QTreeWidgetItem([n.name,mat])
      it.setData(0,Qt.UserRole,i)
      self.suggested.append(cabin.likely(n.name,mat))
      it.setToolTip(0,self.view.scene.mesh_names[i]+'\n'+self.protected.get(n.name,''))
      it.setToolTip(1,mat)
      self.table.addTopLevelItem(it)
      if n.name in self.bindings:
        it.setToolTip(0,it.toolTip(0)+'\nNative · data/lights.ini')
      self.swatches(i)
    self.panel.addWidget(self.table,1)
    self.same = button('Same material',self.same_material)
    self.remove_btn = button('Remove light',self.remove)
    self.undo_btn = button('Undo',self.revert)
    self.undo_btn.setEnabled(False)
    self.panel.addLayout(row(self.same,self.remove_btn,self.undo_btn))
    self.detail = note('Select a mesh in the view or table. Ctrl+click selects several.')
    self.panel.addWidget(self.detail)
    self.neutral = button('Remove diffuse tint from selected LEDs…',self.make_white)
    self.panel.addWidget(self.neutral)
    self.controls = W.QWidget()
    panel = W.QVBoxLayout(self.controls)
    panel.setContentsMargins(0,0,0,0)
    self.panel.addWidget(self.controls)
    self.colours,self.powers = [],[]
    for i,label in enumerate(('Day · headlights off','Night · headlights on')):
      form = group(panel,label)
      colour = Colour()
      colour.edited.connect(lambda k=i:self.edit(k))
      form.addRow('RGB',colour)
      power = control(form,'Brightness',lambda value,k=i:self.edit(k),0,100,'×',1,2,.1)
      self.colours.append(colour)
      self.powers.append(power)
    self.palette = W.QComboBox()
    for title,code in cabin.PRESETS.items():
      swatch = G.QPixmap(20,14)
      swatch.fill(G.QColor(code))
      self.palette.addItem(G.QIcon(swatch),title,code)
    panel.addLayout(row(self.palette,button('Use at night',self.preset),button('Assign both',self.assign)))
    self.panel.addWidget(note('Click a button or trim strip and adjust its colour. Changes preview instantly. The car switches palettes with its headlights.'))
    self.view.mesh_clicked.connect(self.pick)
    self.mode.currentIndexChanged.connect(self.render)
    self.highlight.toggled.connect(self.render)
    self.search.textChanged.connect(self.filter)
    self.filter_box.currentIndexChanged.connect(self.filter)
    self.table.itemSelectionChanged.connect(self.selection)
    G.QShortcut(G.QKeySequence.Undo,self).activated.connect(self.revert)
    self.apply.setText('Save cabin lights')
    self.driver()
    self.selection()
    chosen = [n for n in e._selected_nodes() if id(n) in self.index]
    if chosen:
      for n in chosen:
        self.pick(n,True)
    elif any(self.suggested):
      self.filter_box.setCurrentIndex(1)

  def swatches(self,i):
    it = self.table.topLevelItem(i)
    name = self.meshes[i].name
    light = self.changes.get(name)
    for k in (2,3):
      tone = (light.day if k==2 else light.night) if light else None
      icon = G.QIcon()
      if tone and tone.power:
        pixmap = G.QPixmap(20,14)
        pixmap.fill(G.QColor(tone.hex))
        icon.addPixmap(pixmap)
        icon.addPixmap(pixmap,G.QIcon.Selected)
      it.setIcon(k,icon)
      it.setText(k,('Off' if tone else '—') if not tone or not tone.power else '')
      it.setToolTip(k,f'{tone.hex} × {tone.power:g}' if tone else 'Unassigned')

  def orient(self,pos):
    self.view.fov = 74
    self.view.pitch = .23
    self.view.yaw = math.pi if self.sign>0 else 0
    self.view.distance = .72
    self.view.target = np.array(pos)+[0,-.72*math.sin(.23),self.sign*.72*math.cos(.23)]
    self.view.update()

  def driver(self):
    self.orient(self.eye)

  def centre(self):
    self.orient([0,self.eye[1]+.06,self.eye[2]-self.sign*.34])

  def whole(self):
    self.view.fov = 45
    self.view.yaw,self.view.pitch = .72,.24
    self.view.frame()

  def filter(self):
    mode = self.filter_box.currentIndex()
    text = self.search.text().casefold().strip()
    with C.QSignalBlocker(self.table):
      for i,n in enumerate(self.meshes):
        it = self.table.topLevelItem(i)
        hidden = ((mode==1 and not self.suggested[i]) or (mode==2 and n.name not in self.changes)
                  or text not in (n.name+' '+it.text(1)).casefold())
        it.setHidden(hidden)
        if hidden:
          it.setSelected(False)
    self.selection()

  def pick(self,n,toggle=False):
    if id(n) not in self.index:
      return
    it = self.table.topLevelItem(self.index[id(n)])
    if it.isHidden():
      self.search.clear()
      self.filter_box.setCurrentIndex(0)
    with C.QSignalBlocker(self.table):
      if not toggle:
        self.table.clearSelection()
      it.setSelected(not it.isSelected())
      self.table.scrollToItem(it)
    self.selection()

  def selected(self):
    return [it.data(0,Qt.UserRole) for it in self.table.selectedItems() if not it.isHidden()]

  def same_material(self):
    ids = {self.meshes[i].material for i in self.selected()}
    self.search.clear()
    self.filter_box.setCurrentIndex(0)
    with C.QSignalBlocker(self.table):
      for i,n in enumerate(self.meshes):
        self.table.topLevelItem(i).setSelected(n.material in ids and n.name not in self.protected)
    self.selection()

  def selection(self):
    indices = self.selected()
    names = [self.meshes[i].name for i in indices]
    lock = next((self.protected[n] for n in names if n in self.protected),'')
    self.same.setEnabled(bool(names))
    self.remove_btn.setEnabled(any(n in self.changes for n in names))
    self.controls.setEnabled(bool(names and not lock))
    self.neutral.setVisible(not lock and any(cabin.tinted(self.model,self.meshes[i]) for i in indices))
    has_native = any(n in self.bindings for n in names)
    self.colours[0].setEnabled(not has_native)
    self.powers[0].setEnabled(not has_native)
    self.remove_btn.setText('Reset light' if has_native else 'Remove light')
    if has_native and not lock:
      self.detail.setText('Existing light in data/lights.ini · only the night colour is editable.')
    elif names:
      self.detail.setText(lock or (names[0] if len(names)==1 else f'{len(names)} meshes · edits affect the selected rows'))
    else:
      self.detail.setText('Click a part or choose it in the table. Ctrl+click selects several.')
    light = self.changes.get(names[0],cabin.Light()) if names else cabin.Light()
    self.loading = True
    for i,tone in enumerate((light.day,light.night)):
      self.colours[i].set_colour(tone.hex)
      self.powers[i].set_value(tone.power)
    self.loading = False
    self.render()

  def make_white(self):
    from .inspector import change
    if W.QMessageBox.question(self,'Neutral LED base',
          'A coloured diffuse swatch filters the RGB light. Make solid tinted swatches white on these meshes? '
          'This changes the model separately from the lighting settings. Ctrl+Z in the editor undoes it. '
          'Save the KN5 with Ctrl+S to keep it.',
          W.QMessageBox.Yes|W.QMessageBox.No,W.QMessageBox.No)!=W.QMessageBox.Yes:
      return
    try:
      selected = [self.meshes[i] for i in self.selected()]
      change(self.editor,'neutral LED base',lambda:cabin.neutralize(self.model,selected))
      self.view.set_scene(viewer.build_from_model(self.model,skin_dir=self.editor.skin_box.currentData()),keep_camera=True)
      for i in self.selected():
        idx = self.meshes[i].material
        if 0<=idx<len(self.model.materials):
          self.table.topLevelItem(i).setText(1,self.model.materials[idx].name)
      self.selection()
      self.status.setText('LED base changed. Save the KN5 with Ctrl+S after closing this window.')
    except Exception as exc:
      self.status.setText(str(exc))

  def value(self,k):
    return cabin.Tone(self.colours[k].code,self.powers[k].value())

  def edit(self,channel=None):
    if self.loading or not self.controls.isEnabled():
      return
    if channel is not None:
      self.mode.setCurrentIndex(channel)
    self.highlight.setChecked(False)
    before = self.changes.copy()
    for i in self.selected():
      name = self.meshes[i].name
      old = self.changes.get(name,cabin.Light())
      self.changes[name] = cabin.Light(old.day if channel==1 or name in self.bindings else self.value(0),
                                       old.night if channel==0 else self.value(1))
      self.swatches(i)
    self.record(before)
    self.remove_btn.setEnabled(True)
    self.render()

  def assign(self):
    self.edit()

  def preset(self):
    self.colours[1].set_colour(self.palette.currentData())
    if not self.powers[1].value():
      self.powers[1].set_value(5)
    self.edit(1)

  def record(self,before):
    if self.changes!=before:
      self.undo = self.undo[-79:]+[before]
    self.undo_btn.setEnabled(bool(self.undo))

  def remove(self):
    before = self.changes.copy()
    for i in self.selected():
      name = self.meshes[i].name
      if name in self.bindings:
        self.changes[name] = self.saved[name]
      else:
        self.changes.pop(name,None)
      self.swatches(i)
    self.record(before)
    self.filter()

  def revert(self):
    if not self.undo:
      return
    self.changes = self.undo.pop()
    self.undo_btn.setEnabled(bool(self.undo))
    for i in range(len(self.meshes)):
      self.swatches(i)
    self.filter()

  def render(self):
    night = bool(self.mode.currentIndex())
    self.view.exposure = .42 if night else 1.
    self.view.set_selected(set(self.selected()) if self.highlight.isChecked() else set())
    self.view.set_lamps({k:(v.night if night else v.day).value() for k,v in self.changes.items()})
    self.apply.setEnabled(self.changes!=self.saved)
    self.status.setText(f'{len(self.changes)} cabin lights   ·   '+('Driver position' if self.exact else 'Estimated eye position')+
                        '   ·   '+('Unsaved changes' if self.apply.isEnabled() else cabin.CONFIG))

  def run(self):
    if self.folder!=require_saved(self.editor) or effects.read(files.local(self.folder,cabin.CONFIG))!=self.original:
      raise ValueError('The car or CSP configuration changed. Reopen Interior lighting.')
    if cardata.CarData(self.folder).read('lights.ini')!=self.native:
      raise ValueError('The lights changed. Reopen Interior lighting.')
    changes = {}
    csp = {k:v for k,v in self.changes.items() if k not in self.bindings}
    if csp!={k:v for k,v in self.saved.items() if k not in self.bindings}:
      changes[cabin.CONFIG] = cabin.encode(self.original,csp)
    if any(self.changes[k]!=self.saved[k] for k in self.bindings):
      changes['data/lights.ini'] = cabin.write_native(self.native,self.bindings,self.changes)
    if changes:
      self.write(changes,self.expected)

  def reject(self):
    if self.changes!=self.saved and W.QMessageBox.question(self,'Interior lighting','Discard unsaved cabin lights?',
          W.QMessageBox.Yes|W.QMessageBox.No,W.QMessageBox.No)!=W.QMessageBox.Yes:
      return
    super().reject()
