"""Visual controls sharing one undoable document with the CSP source tab."""
import math
import re

from PySide6 import QtCore as C, QtGui as G, QtWidgets as W
from PySide6.QtCore import Qt

from .. import csp_edit as edit, csp_rules, effects, shaders


_PARAMS = {key:(value,hint) for preset in shaders.PRESETS.values()
           for key,value,hint in preset['properties']}
_LABELS = {'ksAmbient':'Ambient', 'ksDiffuse':'Diffuse', 'ksSpecular':'Highlights',
           'ksSpecularEXP':'Gloss', 'ksEmissive':'Glow RGB', 'ksAlphaRef':'Alpha cut-off',
           'fresnelC':'Reflection', 'fresnelEXP':'Fresnel power', 'fresnelMaxLevel':'Reflection limit',
           'isAdditive':'Additive', 'useDetail':'Use detail', 'detailUVMultiplier':'Detail scale',
           'MATERIALS':'Materials', 'MESHES':'Meshes', 'SHADER':'Shader',
           'CONDITION':'Condition', 'NAME':'Name', 'COLOR':'Colour RGB', 'TIME':'Time (s)',
           'INPUT':'Input','FILE':'File','INPUT_AS_PROGRESS':'Use progress',
           'LOOP_WHILE_ACTIVE':'Loop','ONLY_WITH_HEADLIGHTS':'Requires lights'}
_STATES = {'Switches off':(), 'Headlights':('head',), 'High beam':('head','high'),
           'Brake':('brake',), 'Reverse':('reverse',), 'Left indicator':('left',),
           'Right indicator':('right',), 'Hazards':('hazard','left','right'),
           'Extra A':('extra',), 'Day':('day',), 'Night':('night',)}


def _button(text,slot=None,tip=''):
  b = W.QPushButton(text)
  b.setAutoDefault(False)
  if tip:
    b.setToolTip(tip)
  if slot:
    b.clicked.connect(slot)
  return b


def _combo(items=(),editable=False):
  box = W.QComboBox()
  box.setSizeAdjustPolicy(W.QComboBox.AdjustToMinimumContentsLengthWithIcon)
  box.setMinimumContentsLength(5)
  box.setSizePolicy(W.QSizePolicy.Expanding,W.QSizePolicy.Fixed)
  if editable:
    box.setEditable(True)
    box.setInsertPolicy(W.QComboBox.NoInsert)
    box.completer().setCaseSensitivity(Qt.CaseInsensitive)
  box.addItems(list(items))
  return box


def _row(parent):
  row = W.QHBoxLayout()
  row.setSpacing(5)
  parent.addLayout(row)
  return row


def _label(text):
  label = W.QLabel(text)
  label.setTextFormat(Qt.PlainText)
  label.setWordWrap(True)
  return label


class CspPanel(W.QTabWidget):
  def __init__(self,window):
    super().__init__()
    self.host = window
    self.source = window.config
    self.textures = edit.PreviewTextures(window.folder) if window.folder else None
    self.doc = None
    self.picked = None
    self.writing = False
    visual = W.QWidget()
    self.addTab(visual,'Visual')
    self.addTab(self.source,'INI')
    self.source.setLineWrapMode(W.QPlainTextEdit.NoWrap)
    self.source.setFont(G.QFontDatabase.systemFont(G.QFontDatabase.FixedFont))
    actions = W.QWidget()
    buttons = W.QHBoxLayout(actions)
    buttons.setContentsMargins(0,0,0,0)
    for label,slot,signal in [('Undo',self.source.undo,self.source.undoAvailable),
                              ('Redo',self.source.redo,self.source.redoAvailable)]:
      b = _button(label,slot)
      b.setEnabled(False)
      signal.connect(b.setEnabled)
      buttons.addWidget(b)
    self.setCornerWidget(actions)
    layout = W.QVBoxLayout(visual)
    layout.setContentsMargins(7,7,7,7)
    self.picked_name = _label('Click a part on the car, then choose a new rule or use Picked below.')
    self.picked_name.setMinimumHeight(36)
    self.picked_name.setTextInteractionFlags(Qt.TextSelectableByMouse)
    pick_row = _row(layout)
    pick_row.addWidget(self.picked_name,1)
    self.find_rule = _button('Find',self.find,'Cycle through local rules targeting this part')
    self.find_rule.setEnabled(False)
    pick_row.addWidget(self.find_rule)
    row = _row(layout)
    self.scope = _combo(['Material','Mesh'])
    self.scope.setToolTip('New rules can target the picked material or the mesh name.')
    row.addWidget(self.scope,1)
    self.create = _button('+ New rule')
    menu = W.QMenu(self.create)
    for name in edit.TEMPLATES:
      if name=='Shader replacement':
        menu.addSeparator()
      menu.addAction(name,lambda checked=False,n=name:self.add_rule(n))
    self.create.setMenu(menu)
    self.create.setEnabled(False)
    row.addWidget(self.create,2)
    row = _row(layout)
    self.sections = _combo()
    self.sections.setAccessibleName('CSP section')
    self.sections.currentIndexChanged.connect(self.render)
    row.addWidget(self.sections,1)
    self.copy_rule = _button('Copy',self.duplicate,'Duplicate this rule with a new section number')
    self.remove_rule = _button('Delete',self.remove)
    row.addWidget(self.copy_rule)
    row.addWidget(self.remove_rule)
    self.area = W.QScrollArea()
    self.area.setWidgetResizable(True)
    self.area.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
    layout.addWidget(self.area,1)
    row = _row(layout)
    self.preview = W.QCheckBox('Preview CSP')
    self.preview.setChecked(True)
    self.preview.setToolTip('Compare local overrides with the original KN5.')
    self.simulate = _combo(_STATES)
    self.simulate.setToolTip('Simulate a switch for local conditions and emissives.')
    self.simulate.setAccessibleName('Preview switch')
    row.addWidget(self.preview)
    row.addWidget(self.simulate,1)
    self.delay = C.QTimer(self,singleShot=True,interval=80)
    self.delay.timeout.connect(self.update_preview)
    self.source.textChanged.connect(self.changed)
    self.currentChanged.connect(self.switch_mode)
    self.preview.toggled.connect(self.update_preview)
    self.simulate.currentIndexChanged.connect(self.update_preview)
    self.reload()

  def update_preview(self):
    self.delay.stop()
    if self.host.tabs.currentIndex()==1:
      self.simulate.setEnabled(self.preview.isChecked())
      self.host.refresh()

  def controls(self):
    return set(_STATES[self.simulate.currentText()]) if self.preview.isChecked() else set()

  def changed(self):
    if not self.writing:
      self.doc = None
      if self.currentIndex()==0 and self.host.tabs.currentIndex()==1:
        self.reload()
    self.delay.start()

  def switch_mode(self,index):
    if index==0:
      self.reload()
    elif self.doc is not None and self.sections.currentIndex()>=0:
      start = self.doc.sections[self.sections.currentIndex()].start
      self.source.setTextCursor(G.QTextCursor(self.source.document().findBlockByNumber(start)))
      self.source.centerCursor()

  def text(self):
    # toPlainText() turns non-breaking spaces in unrelated comments into spaces.
    return self.source.document().toRawText().replace('\u2029','\n')

  def pick(self,node):
    self.picked = node
    self.create.setEnabled(True)
    self.find_rule.setEnabled(True)
    if not self.material():
      self.scope.setCurrentIndex(1)
    label = f'Mesh   {node.name}\nMaterial   {self.material() or "—"}'
    self.picked_name.setToolTip(label)
    fm = self.picked_name.fontMetrics()
    self.picked_name.setText('\n'.join(fm.elidedText(s,Qt.ElideMiddle,220) for s in label.splitlines()))
    self.setCurrentIndex(0)
    self.render()

  def material(self):
    if self.picked and 0<=self.picked.material<len(self.host.model.materials):
      return self.host.model.materials[self.picked.material].name
    return ''

  def target(self,key):
    return self.material() if key=='MATERIALS' else (self.picked.name if self.picked else '')

  def find(self):
    start = self.sections.currentIndex()+1
    for i in [*range(start,len(self.doc.sections)),*range(start)]:
      s = self.doc.sections[i]
      meshes = s.value('MESHES')
      if s.kind.startswith('EMISSIVE'):
        meshes = s.value('NAME') or meshes
      materials = s.value('MATERIALS')
      if (meshes or materials) and (not meshes or effects._match(meshes,self.picked.name)) and (
          not materials or effects._match(materials,self.material())):
        self.sections.setCurrentIndex(i)
        self.host.status.setText(f'Rule {i+1}   ·   {s.name}')
        return
    self.host.status.setText('No local rule matches this part. Choose + New rule to add one.')

  def reload(self,index=None):
    if index is None:
      index = self.sections.currentIndex()
    self.doc = edit.Document(self.text())
    with C.QSignalBlocker(self.sections):
      self.sections.clear()
      for i,s in enumerate(self.doc.sections):
        self.sections.addItem(f'{i+1}   {s.title()}')
        self.sections.setItemData(i,f'[{s.name}]\n{s.title()}',Qt.ToolTipRole)
      self.sections.setCurrentIndex(min(max(index,0),len(self.doc.sections)-1))
    self.render()

  def commit(self,rebuild=True,index=None):
    """Keep edits on the source widget's undo stack, including structural changes."""
    data = self.doc.text()
    old = self.text()
    if data!=old:
      # Use block positions to account for UTF-16 offsets and non-BMP names.
      before,after = old.split('\n'),data.split('\n')
      start = 0
      while start<min(len(before),len(after))-1 and before[start]==after[start]:
        start += 1
      last,tail = len(before)-1,len(after)-1
      while last>start and tail>start and before[last]==after[tail]:
        last -= 1
        tail -= 1
      doc = self.source.document()
      cursor = G.QTextCursor(doc.findBlockByNumber(start))
      self.writing = True
      try:
        cursor.setPosition(doc.findBlockByNumber(last).position(),G.QTextCursor.KeepAnchor)
        cursor.movePosition(G.QTextCursor.EndOfBlock,G.QTextCursor.KeepAnchor)
        cursor.beginEditBlock()
        cursor.insertText('\n'.join(after[start:tail+1]))
        cursor.endEditBlock()
      finally:
        self.writing = False
    if rebuild:
      self.reload(index)
    else:
      i = self.sections.currentIndex()
      s = self.doc.sections[i]
      self.sections.setItemText(i,f'{i+1}   {s.title()}')
      self.sections.setItemData(i,f'[{s.name}]\n{s.title()}',Qt.ToolTipRole)

  def add_rule(self,preset):
    key = ('MATERIALS','MESHES')[self.scope.currentIndex()]
    try:
      self.doc.create(preset,key,self.target(key))
    except ValueError as exc:
      self.host.status.setText(str(exc))
      return
    self.commit(index=len(self.doc.sections))
    condition = self.doc.sections[-1].value('CONDITION')
    if condition:
      self.simulate.setCurrentText('Brake' if condition=='BRAKE' else 'Headlights')

  def duplicate(self):
    s = self.doc.sections[self.sections.currentIndex()]
    self.doc.append(s.kind,self.doc.lines[s.start+1:s.end])
    self.commit(index=len(self.doc.sections))

  def remove(self):
    s = self.doc.sections[self.sections.currentIndex()]
    if W.QMessageBox.question(self,'Delete rule',f'Remove [{s.name}] from the draft?',
          W.QMessageBox.Yes|W.QMessageBox.No,W.QMessageBox.No)==W.QMessageBox.Yes:
      del self.doc.lines[s.start:s.end]
      self.commit()

  def change(self,section,key,value,entry=None):
    if self.doc is None or self.sections.currentIndex()<0 or self.doc.sections[self.sections.currentIndex()] is not section:
      return
    field = entry or section.field(key)
    try:
      if not value and key in ('SHADER','CONDITION','MESHES','MATERIALS'):
        if not field:
          return
        if key in ('MESHES','MATERIALS') and not section.field('MESHES' if key=='MATERIALS' else 'MATERIALS'):
          raise ValueError('Keep at least one target.')
        remove = [field]
        if key=='CONDITION' and section.kind==edit.ADJUST:
          remove.extend(e for e in section.entries if re.fullmatch(r'VALUE_\d+_OFF',e.key,re.I))
          if len(remove)>1 and W.QMessageBox.question(self,'Clear condition',
              'Also remove the inactive values? Unconditional adjustments cannot use them.',
              W.QMessageBox.Yes|W.QMessageBox.No,W.QMessageBox.No)!=W.QMessageBox.Yes:
            self.reload()
            return
        self.remove_property(remove)
        return
      elif field:
        if value==field.value:
          return
        self.doc.update(field,value)
        self.commit(False)
        return
      else:
        if any(c in value for c in (';','//','\n','\r','\x00')):
          raise ValueError('Enter a single value without comments.')
        self.doc.lines.insert(section.end,f'{key} = {value}')
      self.commit()
    except ValueError as exc:
      self.host.status.setText(str(exc))
      self.reload()

  def use_pick(self,section,key):
    try:
      self.change(section,key,edit.selector(self.target(key)))
      self.render()
    except ValueError as exc:
      self.host.status.setText(str(exc))

  def add_property(self,section,name):
    value = '1, 1, 1' if name=='ksEmissive' else f'{_PARAMS[name][0]:g}'
    self.doc.add_property(section,name,value)
    self.commit()
    self.area.verticalScrollBar().setValue(self.area.verticalScrollBar().maximum())

  def texture(self,section,slot):
    path,_ = W.QFileDialog.getOpenFileName(self,'Choose a texture inside extension',str(self.textures.root),
                                            'Textures (*.dds *.png *.jpg *.jpeg *.tga *.bmp)')
    if path:
      try:
        name = self.textures.select(path)
        self.doc.set_texture(section,slot,name)
        self.commit()
        self.host.status.setText(f'{slot}   ·   {name}')
      except (ValueError,OSError,RuntimeError,OverflowError) as exc:
        self.host.status.setText(str(exc) or 'Unsupported texture file.')

  def remove_property(self,entries):
    for index in sorted({e.line for e in entries if e},reverse=True):
      del self.doc.lines[index]
    self.commit()

  def editable(self,section,key,values):
    box = _combo(values,True)
    box.setCurrentText(section.value(key))
    box.setAccessibleName(key)
    box.lineEdit().setPlaceholderText('Any' if key in ('MESHES','MATERIALS') else
                                      'Always' if key=='CONDITION' else 'Keep original')
    box.lineEdit().editingFinished.connect(lambda:self.change(section,key,box.currentText().strip()))
    box.textActivated.connect(lambda value:self.change(section,key,value))
    return box

  def render(self):
    if self.doc is None:
      return
    i = self.sections.currentIndex()
    s = self.doc.sections[i] if i>=0 else None
    material = s and s.kind in (edit.SHADER,edit.ADJUST)
    self.copy_rule.setEnabled(bool(material))
    self.remove_rule.setEnabled(bool(s))
    # A click can occur inside an editor. Defer destruction until its event returns.
    old = self.area.takeWidget()
    if old:
      old.hide()
      old.deleteLater()
    panel = W.QWidget()
    layout = W.QVBoxLayout(panel)
    layout.setContentsMargins(7,7,7,7)
    layout.setSpacing(6)
    self.area.setWidget(panel)
    if not s:
      layout.addWidget(_label('No local rules yet. Pick a part to create a finish, glow or shader override.'))
      layout.addStretch()
      return
    row = _row(layout)
    if material or s.field('ACTIVE') or s.kind.startswith('EMISSIVE'):
      active = W.QCheckBox('Enabled')
      active.setChecked(s.value('ACTIVE','1').lower() not in ('0','no','false','off'))
      active.toggled.connect(lambda on:self.change(s,'ACTIVE',str(int(on))))
      row.addWidget(active)
    row.addStretch()
    if material:
      if s.kind==edit.SHADER:
        texture = _button('+ Texture',tip='Add or replace a binding from this car’s extension folder')
        texture.setEnabled(bool(self.textures))
        menu = W.QMenu(texture)
        for slot in ('txDiffuse','txNormal','txMaps','txDetail'):
          menu.addAction(slot,lambda checked=False,n=slot:self.texture(s,n))
        texture.setMenu(menu)
        row.addWidget(texture)
      add = _button('+ Property')
      menu = W.QMenu(add)
      existing = {e.value.partition(',')[0].strip() for e in s.entries
                  if e.key.upper().startswith(('PROP_','KEY_'))}
      for name in _PARAMS:
        action = menu.addAction(_LABELS.get(name,name),lambda checked=False,n=name:self.add_property(s,n))
        action.setEnabled(name not in existing)
        action.setToolTip(_PARAMS[name][1])
      add.setMenu(menu)
      row.addWidget(add)
    handled = {'ACTIVE'}
    selectors = ['MATERIALS','MESHES'] if material else (
        ['NAME' if s.field('NAME') else 'MESHES'] if s.kind.startswith('EMISSIVE') else [])
    for key in selectors:
      row = self.field(layout,key)
      values = sorted({m.name for m in self.host.model.materials} if key=='MATERIALS'
                      else self.host.lamp_names,key=str.casefold)
      box = self.editable(s,key,['',*values])
      box.setToolTip('Comma-separated names. Use ? as a wildcard. Both filters must match when filled.')
      row.addWidget(box,1)
      pick = _button('Picked',lambda checked=False,k=key:self.use_pick(s,k),'Use the part picked in the preview')
      pick.setEnabled(bool(self.target(key)))
      row.addWidget(pick)
      handled.add(key)
    if material:
      if s.kind==edit.SHADER:
        self.field(layout,'SHADER').addWidget(self.editable(s,'SHADER',['',*shaders.PRESETS]))
      conditions = [b.value('NAME') for b in self.doc.sections if b.kind=='CONDITION' and b.value('NAME')]
      self.field(layout,'CONDITION').addWidget(self.editable(s,'CONDITION',['',*conditions,*csp_rules._INPUTS]))
      handled.update(('SHADER','CONDITION'))
      line = W.QFrame()
      line.setFrameShape(W.QFrame.HLine)
      layout.addWidget(line)
    else:
      layout.addWidget(_label('Direct fields only. Scripts and includes are not run in this window.'))
    for entry in s.entries:
      key = entry.key.upper()
      if key in handled:
        continue
      prefix = ''
      remove = []
      label = key
      value = entry.value
      if material and re.fullmatch(r'RESOURCE_\d+',key):
        slot,_,inline = value.partition(',')
        file = s.field('RESOURCE_FILE_'+key[9:])
        if file or inline:
          row = self.field(layout,slot.strip())
          image = _button('',lambda checked=False,n=slot.strip():self.texture(s,n))
          image.setSizePolicy(W.QSizePolicy.Ignored,W.QSizePolicy.Fixed)
          image.setEnabled(bool(self.textures))
          name = file.value if file else inline.strip()
          image.setText(image.fontMetrics().elidedText(name,Qt.ElideMiddle,132))
          image.setToolTip(name)
          row.addWidget(image,1)
          remove = [entry,file]
          b = _button('×',lambda checked=False,r=remove:self.remove_property(r),'Remove texture binding')
          b.setFixedWidth(23)
          row.addWidget(b)
          continue
      elif material and key.startswith('RESOURCE_FILE_') and s.field('RESOURCE_'+key[14:]):
        continue
      if material and key.startswith('PROP_') and ',' in value:
        label,_,value = value.partition(',')
        prefix = label+', '
        label = label.strip()
        remove = [entry]
      elif material and key.startswith('KEY_') and s.field('VALUE_'+key[4:]):
        continue
      elif material and key.startswith('VALUE_'):
        suffix = key[6:].removesuffix('_OFF')
        pair = s.field('KEY_'+suffix)
        if pair:
          label = pair.value
          if key.endswith('_OFF'):
            label = _LABELS.get(label,label)+' off'
            remove = [entry]
          else:
            remove = [pair,entry,s.field(key+'_OFF')]
      row = self.field(layout,label)
      self.value_editor(row,s,entry,label,prefix,value)
      if remove:
        b = _button('×',lambda checked=False,r=remove:self.remove_property(r),'Remove this property')
        b.setFixedWidth(23)
        row.addWidget(b)
    layout.addStretch()

  def field(self,layout,key):
    row = _row(layout)
    label = W.QLabel()
    label.setTextFormat(Qt.PlainText)
    label.setFixedWidth(96)
    label.setText(label.fontMetrics().elidedText(_LABELS.get(key,key),Qt.ElideRight,94))
    label.setToolTip(key+('\n'+_PARAMS[key][1] if key in _PARAMS else ''))
    row.addWidget(label)
    return row

  def value_editor(self,row,s,entry,label,prefix,value):
    def update(raw):
      self.change(s,entry.key.upper(),prefix+raw,entry)
    if label in ('LOOP_WHILE_ACTIVE','INPUT_AS_PROGRESS','ONLY_WITH_HEADLIGHTS','BIND_TO_HEADLIGHTS',
                 'useDetail','isAdditive') and value.strip().lower() in ('0','1','true','false'):
      b = W.QCheckBox()
      b.setAccessibleName(label)
      b.setChecked(value.strip().lower() in ('1','true'))
      b.toggled.connect(lambda on:update(str(int(on))))
      row.addWidget(b,1)
      return
    try:
      nums = [float(x) for x in value.split(',')]
      if len(nums) not in (1,3,4) or any(not math.isfinite(x) or abs(x)>1e8 for x in nums):
        raise ValueError
    except ValueError:
      field = W.QLineEdit(value)
      field.setMinimumWidth(30)
      field.setAccessibleName(label)
      field.editingFinished.connect(lambda:update(field.text().strip()))
      row.addWidget(field,1)
      return
    spins = []
    color = len(nums)>=3 and ('COLOR' in label.upper() or label.startswith(('ksEmissive','Glow RGB')))
    swatch = _button('') if color else None
    def tint():
      peak = max(1.,*(abs(b.value()) for b in spins[:3]))
      return G.QColor.fromRgbF(*(max(0.,b.value()/peak) for b in spins[:3]))
    def commit():
      if color:
        swatch.setStyleSheet('background-color: '+tint().name()+'; border: 1px solid #83868b')
      update(', '.join(f'{b.value():.9g}' for b in spins))
    def choose():
      c = W.QColorDialog.getColor(tint(),self,'Choose colour')
      if c.isValid():
        scale = max(1.,*(b.value() for b in spins[:3]))
        for b,v in zip(spins,c.getRgbF()[:3]):
          with C.QSignalBlocker(b):
            b.setValue(v*scale)
        commit()
    for i,number in enumerate(nums):
      b = W.QDoubleSpinBox()
      decimals = len(f'{number:.9f}'.rstrip('0').partition('.')[2])
      b.setDecimals(max(decimals,4 if len(nums)==1 else 2))
      b.setRange(-1e8,1e8)
      b.setSingleStep(.01 if abs(number)<2 else .1 if abs(number)<20 else 1.)
      b.setValue(number)
      b.setKeyboardTracking(False)
      b.setMinimumWidth(24)
      b.setSizePolicy(W.QSizePolicy.Ignored,W.QSizePolicy.Fixed)
      b.setAccessibleName(label+(' '+'RGB×'[i] if color else ''))
      if len(nums)>1:
        b.setButtonSymbols(W.QAbstractSpinBox.NoButtons)
        b.setToolTip(('Red','Green','Blue','Multiplier')[i] if color else label)
      spins.append(b)
      b.valueChanged.connect(commit)
      if len(nums)==1 and 0<=number<=10000:
        maximum = max(1.,number*2,200 if label in ('ksSpecularEXP','sunSpecularEXP') else 0.)
        slider = W.QSlider(Qt.Horizontal)
        slider.setRange(0,1000)
        slider.setValue(round(1000*number/maximum))
        slider.setAccessibleName(label)
        slider.valueChanged.connect(lambda pos:b.setValue(maximum*pos/1000))
        def move(v):
          with C.QSignalBlocker(slider):
            slider.setValue(round(1000*v/maximum))
        b.valueChanged.connect(move)
        row.addWidget(slider,3)
      row.addWidget(b,2)
    if color:
      swatch.setFixedSize(23,22)
      swatch.setToolTip('Choose RGB. Values above 1 retain their peak brightness.')
      swatch.setStyleSheet('background-color: '+tint().name()+'; border: 1px solid #83868b')
      swatch.clicked.connect(choose)
      row.addWidget(swatch)
