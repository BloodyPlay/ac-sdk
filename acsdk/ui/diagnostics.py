"""A read-only GL inspection view independent of the active preview renderer."""
import ctypes
import math

import numpy as np
from PySide6 import QtCore as C, QtGui as G, QtWidgets as W
from PySide6.QtCore import Qt

from .. import viewer, shading


NORMALS, CHECKER, FACING, ISSUES, LAYOUT = range(5)
MODES = ('Normals','UV checker','Face orientation','Problem faces','UV layout')
HINTS = (
  'World normals · RGB encodes X, Y, Z. Select a mesh to inspect its normal vectors.',
  'A regular grid should stay square. Look for stretching, seams and collapsed cells.',
  'Blue faces the camera. Red shows the back of a face. Check double-sided parts before editing.',
  'Select a check to highlight its triangles. The table counts each affected face once.',
  'UVs of the selected mesh. The square marks the 0–1 tile. Drag to pan and scroll to zoom.',
)
VERTEX = """
#version 330 core
layout(location=0) in vec3 aPos;
layout(location=1) in vec3 aNormal;
layout(location=2) in vec2 aUv;
uniform mat4 uVp;
uniform float uLength;
uniform bool uLayout;
out vec3 normal;
out vec2 uv;
void main() {
  normal = aNormal;
  uv = aUv;
  vec3 p = uLayout ? vec3(aUv.x, 1.-aUv.y, 0.) : aPos;
  if (uLength>0. && gl_VertexID==1) p += aNormal*uLength;
  gl_Position = uVp * vec4(p,1.);
}
"""
FRAGMENT = """
#version 330 core
in vec3 normal;
in vec2 uv;
uniform int uMode;
uniform int uCells;
uniform bool uSel;
uniform vec3 uColor;
out vec4 fragColor;
void main() {
  vec3 n = normal / max(.0001,length(normal));
  float light = .43+.57*abs(dot(n,normalize(vec3(.4,.8,.5))));
  vec3 color;
  if (uMode==0) color = n*.5+.5;
  else if (uMode==1) {
    vec2 p = uv*float(uCells);
    vec2 d = abs(fract(p-.5)-.5) / max(fwidth(p),vec2(.0001));
    float line = 1.-smoothstep(.15,.95,min(d.x,d.y));
    float check = mod(floor(p.x)+floor(p.y),2.);
    color = mix(vec3(.16,.28,.39),vec3(.86,.91,.94),check)*light;
    color = mix(color,vec3(.19,.85,.88),.48*line);
  } else if (uMode==2) {
    color = (gl_FrontFacing ? vec3(.2,.6,1.) : vec3(1.,.18,.24))*light;
  } else if (uMode==3 && uColor.r<0.) {
    color = (uSel ? vec3(.49,.65,.76) : vec3(.36,.41,.47))*light;
  } else color = uColor;
  fragColor = vec4(color,1.);
}
"""


def build(model):
  scene = viewer.Scene()
  scene.model,scene.mesh_offsets,scene.skin_dir = model,{},None
  reports = []
  for i,(node,world,path) in enumerate(model.meshes()):
    b = viewer.Batch()
    report,b.vertices,b.indices = shading.inspect_mesh(node,world)
    reports.append(report)
    b.ranges = [(i,0,len(b.indices))]
    b.ghost = False
    b.material = None
    scene.mesh_default_visible.append(True)
    scene.mesh_nodes.append(node)
    scene.mesh_names.append(path)
    scene.batches.append(b)
  bounds = [r.bounds for r in reports if r.bounds]
  if bounds:
    scene.bounds = np.min([b[0] for b in bounds],axis=0),np.max([b[1] for b in bounds],axis=0)
  return scene,reports


class ShadingView(viewer.ModelView):
  def __init__(self,model):
    super().__init__()
    self.mode = NORMALS
    self.marked = None
    self.use_textures = self.wireframe = self.vectors = self.xray = False
    self.cells,self.length,self.check = 16,.02,0
    self.colors = {mask:G.QColor(color).getRgbF()[:3] for mask,_,color in shading.CHECKS}
    self.uv_center = np.array([.5,.5])
    self.extent = 1.12
    scene,self.reports = build(model)
    self.vertex_counts = [len(n.vertices) for n in scene.mesh_nodes]
    self.set_scene(scene)

  def initializeGL(self):
    from OpenGL import GL
    try:
      self._programs = {'pick':self._link(GL,viewer.MAIN_VS,viewer.PICK_FS),
                        'inspect':self._link(GL,VERTEX,FRAGMENT)}
    except Exception as exc:
      self._programs = None
      self.gl_error = str(exc)
      C.QTimer.singleShot(0,lambda: W.QMessageBox.warning(self,'Diagnostics',self.gl_error))

  def fit_uv(self):
    uv = self.reports[next(iter(self.selected))].uv_bounds if self.selected else None
    lo,hi = (np.minimum(uv[0],0),np.maximum(uv[1],1)) if uv else (np.zeros(2),np.ones(2))
    self.uv_center = (lo+hi)*.5
    self.uv_center[1] = 1-self.uv_center[1]
    self.extent = float(np.max(hi-lo))*1.12
    self.update()

  def frame(self):
    if self.mode==LAYOUT:
      self.fit_uv()
    else:
      super().frame()

  def mouseMoveEvent(self,event):
    if self.mode!=LAYOUT:
      return super().mouseMoveEvent(event)
    if self._last is not None:
      d = event.position()-self._last
      self._last = event.position()
      self.uv_center += np.array([-d.x(),d.y()])*self.extent/max(1,min(self.width(),self.height()))
      self.update()

  def mouseReleaseEvent(self,event):
    if self.mode==LAYOUT:
      self._click = None
    super().mouseReleaseEvent(event)

  def mouseDoubleClickEvent(self,event):
    if self.mode==LAYOUT:
      self.fit_uv()
    else:
      super().mouseDoubleClickEvent(event)

  def wheelEvent(self,event):
    if self.mode!=LAYOUT:
      return super().wheelEvent(event)
    self.extent = max(.0001,min(10000.,self.extent*.84**(event.angleDelta().y()/120.)))
    self.update()

  def _pick(self,point):
    if self.mode!=ISSUES or not self.xray:
      return super()._pick(point)
    # The depth picker must skip the same faces that the diagnostic pass hides.
    saved = [(g.src,g.src.ranges) for g in self._gl_batches]
    try:
      for batch,ranges in saved:
        i = ranges[0][0]
        batch.ranges = [(i,off,n) for mask,off,n in self.reports[i].spans
                        if mask and (not self.check or mask & self.check)]
      return super()._pick(point)
    finally:
      for batch,ranges in saved:
        batch.ranges = ranges

  def _render(self,gl,target_fbo,size=None):
    ratio = self.devicePixelRatioF()
    w,h = size or (int(self.width()*ratio),int(self.height()*ratio))
    if min(w,h)<1:
      return
    gl.glBindFramebuffer(gl.GL_FRAMEBUFFER,target_fbo)
    gl.glViewport(0,0,w,h)
    gl.glDisable(gl.GL_CULL_FACE)
    gl.glDisable(gl.GL_BLEND)
    gl.glEnable(gl.GL_DEPTH_TEST)
    gl.glDepthMask(True)
    gl.glDepthFunc(gl.GL_LESS)
    gl.glClearColor(.085,.096,.115,1)
    gl.glClear(gl.GL_COLOR_BUFFER_BIT|gl.GL_DEPTH_BUFFER_BIT)
    prog,loc = self._programs['inspect']
    gl.glUseProgram(prog)
    layout = self.mode==LAYOUT
    vp = self._camera()[0]
    if layout:
      x,y = self.uv_center
      a,b = np.array([w,h])*.5*self.extent/min(w,h)
      vp = viewer._ortho(x-a,x+a,y-b,y+b,-1,1)
    gl.glUniformMatrix4fv(loc('uVp'),1,gl.GL_TRUE,vp.astype(np.float32))
    gl.glUniform1i(loc('uLayout'),int(layout))
    gl.glUniform1i(loc('uCells'),self.cells)
    gl.glUniform1f(loc('uLength'),0.)
    gl.glUniform1i(loc('uMode'),self.mode)
    def color(rgb):
      gl.glUniform3f(loc('uColor'),*rgb)
    if layout:
      gl.glDisable(gl.GL_DEPTH_TEST)
      gl.glBindVertexArray(self._ground[0])
      color((.18,.23,.29))
      gl.glDrawElements(gl.GL_TRIANGLES,6,gl.GL_UNSIGNED_INT,None)
    if self.wireframe or layout:
      gl.glPolygonMode(gl.GL_FRONT_AND_BACK,gl.GL_LINE)
    points = []
    for batch in self._gl_batches:
      i,_,count = batch.src.ranges[0]
      if not self.visible[i] or (layout and i not in self.selected):
        continue
      gl.glBindVertexArray(batch.vao)
      gl.glUniform1i(loc('uSel'),int(i in self.selected))
      if self.mode not in (ISSUES,LAYOUT):
        gl.glDrawElements(gl.GL_TRIANGLES,count,gl.GL_UNSIGNED_INT,None)
        continue
      for flags,off,n in self.reports[i].spans:
        match = flags & self.check if self.check else flags
        if self.xray and self.mode==ISSUES and not match:
          continue
        color(self.colors[match & -match] if match else
              ((.44,.83,.97) if layout else (-1.,0.,0.)))
        ptr = ctypes.c_void_p(off*4)
        gl.glDrawElements(gl.GL_TRIANGLES,n,gl.GL_UNSIGNED_INT,ptr)
        if match & (shading.UV if layout else shading.FLAT):
          points.append((batch.vao,n,ptr))
    gl.glPolygonMode(gl.GL_FRONT_AND_BACK,gl.GL_FILL)
    if points:
      gl.glDisable(gl.GL_DEPTH_TEST)
      gl.glPointSize(4*ratio)
      color(self.colors[shading.UV if layout else shading.FLAT])
      for vao,n,ptr in points:
        gl.glBindVertexArray(vao)
        gl.glDrawElements(gl.GL_POINTS,n,gl.GL_UNSIGNED_INT,ptr)
      gl.glPointSize(1)
    if self.vectors and self.selected and not layout:
      gl.glEnable(gl.GL_DEPTH_TEST)
      gl.glDepthFunc(gl.GL_LEQUAL)
      gl.glUniform1f(loc('uLength'),self.length)
      gl.glUniform1i(loc('uMode'),4)
      color((.36,1.,.53))
      for batch in self._gl_batches:
        i = batch.src.ranges[0][0]
        if i not in self.selected:
          continue
        gl.glBindVertexArray(batch.vao)
        # Two endpoints per instance, one instance per source vertex.
        for attr in (0,1,2):
          gl.glVertexAttribDivisor(attr,1)
        gl.glDrawArraysInstanced(gl.GL_LINES,0,2,self.vertex_counts[i])
        for attr in (0,1,2):
          gl.glVertexAttribDivisor(attr,0)
    gl.glBindVertexArray(0)
    if self.marked and self.mode==ISSUES:
      mesh,offset = self.marked
      gl.glDisable(gl.GL_DEPTH_TEST)
      gl.glUniform1i(loc('uMode'),4)
      gl.glUniform1f(loc('uLength'),0.)
      color((.23,1.,.92))
      for batch in self._gl_batches:
        if batch.src.ranges[0][0]==mesh:
          gl.glBindVertexArray(batch.vao)
          ptr = ctypes.c_void_p(offset*12)
          gl.glDrawElements(gl.GL_LINE_LOOP,3,gl.GL_UNSIGNED_INT,ptr)
          gl.glPointSize(6*ratio)
          gl.glDrawElements(gl.GL_POINTS,3,gl.GL_UNSIGNED_INT,ptr)
          gl.glPointSize(1)
          gl.glBindVertexArray(0)
          break
    gl.glUseProgram(0)
    gl.glDepthFunc(gl.GL_LESS)
    gl.glEnable(gl.GL_DEPTH_TEST)


class Diagnostics(W.QDialog):
  def __init__(self,editor):
    super().__init__(editor)
    self.setWindowTitle('Shading diagnostics')
    self.resize(1340,790)
    self.node = None
    self.model = editor.model
    self.view = v = ShadingView(editor.model)
    v.yaw,v.pitch = editor.view.yaw,editor.view.pitch
    root = W.QHBoxLayout(self)
    left = W.QVBoxLayout()
    root.addLayout(left,1)
    self.modes = W.QTabBar()
    for mode in MODES:
      self.modes.addTab(mode)
    left.addWidget(self.modes)
    left.addWidget(v,1)
    self.hint = W.QLabel()
    self.hint.setWordWrap(True)
    left.addWidget(self.hint)
    bar = W.QHBoxLayout()
    left.addLayout(bar)
    self.wire = W.QCheckBox('Wireframe')
    self.vectors = W.QCheckBox('Vertex normals')
    self.length = W.QSpinBox()
    self.length.setRange(1,500)
    self.length.setSuffix(' mm')
    self.length.setValue(20)
    self.cells = W.QSpinBox()
    self.cells.setRange(2,256)
    self.cells.setPrefix('Grid  ')
    self.cells.setValue(16)
    self.xray = W.QCheckBox('Only flagged faces')
    for control in (self.wire,self.vectors,self.length,self.cells,self.xray):
      bar.addWidget(control)
    bar.addStretch()
    fit = W.QPushButton('Fit view   F')
    fit.clicked.connect(v.frame)
    bar.addWidget(fit)
    pane = W.QWidget()
    pane.setFixedWidth(360)
    side = W.QVBoxLayout(pane)
    side.setContentsMargins(2,0,0,0)
    root.addWidget(pane)
    self.reports = v.reports
    total = sum(len(r.flags) for r in self.reports)
    flagged = sum(r.count for r in self.reports)
    title = W.QLabel(f'<b>{flagged:,}</b> flagged / {total:,} triangles')
    title.setStyleSheet('font-size: 15px; padding: 5px 0')
    side.addWidget(title)
    self.checks = W.QTreeWidget()
    self.checks.setRootIsDecorated(False)
    self.checks.setHeaderLabels(['Check','Car','Mesh'])
    self.checks.setFixedHeight(157)
    self.checks.header().setStretchLastSection(False)
    self.checks.header().setSectionResizeMode(0,W.QHeaderView.Stretch)
    for j in (1,2):
      self.checks.setColumnWidth(j,64)
    counts = [r.counts() for r in self.reports]
    for j,(bit,name,rgb) in enumerate(((0,'All checks','#b8cedb'),*shading.CHECKS)):
      count = sum(c[j-1] for c in counts) if bit else flagged
      item = W.QTreeWidgetItem([name,f'{count:,}','—'])
      item.setData(0,Qt.UserRole,bit)
      item.setForeground(0,G.QColor(rgb))
      self.checks.addTopLevelItem(item)
    self.checks.setCurrentItem(self.checks.topLevelItem(0))
    side.addWidget(self.checks)
    note = W.QLabel('Select a check to highlight it. Collapsed UVs can be intentional on plain materials.')
    note.setWordWrap(True)
    side.addWidget(note)
    self.search = W.QLineEdit()
    self.search.setPlaceholderText('Find mesh or material')
    self.search.setClearButtonEnabled(True)
    side.addWidget(self.search)
    self.only = W.QCheckBox('Show only meshes with findings')
    side.addWidget(self.only)
    self.meshes = W.QTreeWidget()
    self.meshes.setRootIsDecorated(False)
    self.meshes.setHeaderLabels(['Mesh','Flagged','Faces'])
    self.meshes.header().setStretchLastSection(False)
    self.meshes.header().setSectionResizeMode(0,W.QHeaderView.Stretch)
    for j in (1,2):
      self.meshes.setColumnWidth(j,70)
    side.addWidget(self.meshes,1)
    self.items,self.lookup = [],{}
    for i,n in enumerate(v.scene.mesh_nodes):
      r = self.reports[i]
      item = W.QTreeWidgetItem([n.name,'',f'{len(r.flags):,}'])
      item.setData(0,Qt.UserRole,i)
      item.setToolTip(0,v.scene.mesh_names[i]+'\n'+self.material(n))
      self.meshes.addTopLevelItem(item)
      self.items.append(item)
      self.lookup[id(n)] = item
    self.info = W.QLabel()
    self.info.setTextFormat(Qt.PlainText)
    self.info.setWordWrap(True)
    self.info.setMinimumHeight(56)
    side.addWidget(self.info)
    nav = W.QHBoxLayout()
    self.prev_face = W.QPushButton('‹ Previous face')
    self.next_face = W.QPushButton('Next face ›')
    self.prev_face.clicked.connect(lambda: self.jump(-1))
    self.next_face.clicked.connect(lambda: self.jump(1))
    nav.addWidget(self.prev_face)
    nav.addWidget(self.next_face)
    side.addLayout(nav)
    row = W.QHBoxLayout()
    self.solo = W.QCheckBox('Isolate mesh')
    row.addWidget(self.solo)
    self.focus = W.QPushButton('Focus mesh')
    self.focus.clicked.connect(self.focus_mesh)
    row.addWidget(self.focus)
    side.addLayout(row)
    self.choose = W.QPushButton('Select in editor')
    self.choose.clicked.connect(self.accept)
    side.addWidget(self.choose)
    close = W.QPushButton('Close')
    close.clicked.connect(self.reject)
    side.addWidget(close)
    for btn in self.findChildren(W.QPushButton):
      btn.setAutoDefault(False)
    self.modes.currentChanged.connect(self.mode)
    self.checks.currentItemChanged.connect(self.check)
    self.checks.itemClicked.connect(self.check)
    self.search.textChanged.connect(self.filter)
    self.only.toggled.connect(self.filter)
    self.meshes.currentItemChanged.connect(self.select)
    self.meshes.itemDoubleClicked.connect(self.focus_mesh)
    self.solo.toggled.connect(self.visibility)
    v.mesh_clicked.connect(self.pick)
    for box in (self.wire,self.xray,self.vectors):
      box.toggled.connect(self.settings)
    for spin in (self.length,self.cells):
      spin.valueChanged.connect(self.settings)
    self.filter()
    self.select()
    self.mode()
    for n in editor._selected_nodes():
      if id(n) in self.lookup:
        self.pick(n)
        break

  def material(self,n):
    mats = self.model.materials
    if 0<=n.material<len(mats):
      m = mats[n.material]
      return m.name+' · '+m.shader
    return 'No material'

  def mode(self):
    m = self.modes.currentIndex()
    self.view.mode = m
    self.hint.setText(HINTS[m])
    self.wire.setVisible(m!=LAYOUT)
    self.cells.setVisible(m==CHECKER)
    self.xray.setVisible(m==ISSUES)
    self.vectors.setVisible(m!=LAYOUT)
    self.length.setVisible(m!=LAYOUT)
    self.solo.setEnabled(m!=LAYOUT)
    if m==LAYOUT:
      if self.node is None and self.items:
        self.meshes.setCurrentItem(next((i for i in self.items if not i.isHidden()),self.items[0]))
      self.view.fit_uv()
    self.settings()

  def settings(self):
    v = self.view
    v.wireframe,v.xray = self.wire.isChecked(),self.xray.isChecked()
    v.vectors,v.length = self.vectors.isChecked(),self.length.value()/1000
    v.cells = self.cells.value()
    self.length.setEnabled(v.vectors)
    v.update()

  def check(self):
    item = self.checks.currentItem()
    if item:
      bit = item.data(0,Qt.UserRole)
      if self.view.check==bit and self.view.mode==ISSUES:
        return
      self.view.check = bit
      self.modes.setCurrentIndex(ISSUES)
      self.filter()
      self.details()
      self.view.update()

  def filter(self):
    text = self.search.text().lower()
    bit = self.view.check
    for item,r in zip(self.items,self.reports):
      n = int(np.count_nonzero(r.flags & bit)) if bit else r.count
      item.setText(1,f'{n:,}')
      item.setForeground(1,G.QColor('#ffac65' if n else '#93a5b3'))
      item.setHidden((not n and self.only.isChecked()) or text not in item.toolTip(0).lower())

  def pick(self,node,toggle=False):
    if node is None and self.solo.isChecked():
      return
    item = self.lookup.get(id(node))
    if item and item.isHidden():
      self.only.setChecked(False)
      self.search.clear()
    self.meshes.setCurrentItem(item)
    if item:
      self.meshes.scrollToItem(item)

  def select(self):
    item = self.meshes.currentItem()
    i = item.data(0,Qt.UserRole) if item else None
    self.node = self.view.scene.mesh_nodes[i] if item else None
    self.view.set_selected({i} if item else set())
    self.choose.setEnabled(bool(item))
    self.focus.setEnabled(bool(item))
    self.visibility()
    self.details()
    if self.view.mode==LAYOUT:
      self.view.fit_uv()

  def details(self):
    self.view.marked = None
    self.cursor = None
    self.findings = []
    self.prev_face.setEnabled(False)
    self.next_face.setEnabled(False)
    r = self.reports[next(iter(self.view.selected))] if self.node else None
    for i,count in enumerate([r.count,*r.counts()] if r else [None]*6):
      self.checks.topLevelItem(i).setText(2,'—' if count is None else f'{count:,}')
    if not r:
      self.info.setText('Click a part in the viewport or select a mesh from the list.')
      return
    faces = np.flatnonzero(r.flags & self.view.check if self.view.check else r.flags)
    self.findings = faces[r.flags[faces]!=shading.INVALID]
    self.prev_face.setEnabled(bool(len(self.findings)))
    self.next_face.setEnabled(bool(len(self.findings)))
    msg = 'No matching findings'
    if len(faces):
      msg = 'Face IDs (from 1) · '+', '.join(str(f+1) for f in faces[:6])+(' …' if len(faces)>6 else '')
    self.info.setText(self.node.name+'  /  '+self.material(self.node)+'\n'+msg)
    self.view.update()

  def jump(self,step):
    if not len(self.findings):
      return
    v = self.view
    self.modes.setCurrentIndex(ISSUES)
    self.solo.setChecked(True)
    i = next(iter(v.selected))
    report = self.reports[i]
    if self.cursor is None:
      self.cursor = -1 if step>0 else 0
    self.cursor = (self.cursor+step)%len(self.findings)
    face = int(self.findings[self.cursor])
    v.marked = i,int(np.flatnonzero(report.face_ids==face)[0])
    ids = self.node.indices[face*3:face*3+3]
    xyz = self.node.vertices['pos'][ids] @ report.world[:3,:3] + report.world[3,:3]
    v.target = xyz.mean(axis=0)
    v.distance = max(.012,4*float(np.linalg.norm(xyz-v.target,axis=1).max()))
    self.info.setText(f'{self.node.name} · Face {face+1} ({self.cursor+1}/{len(self.findings)})\n'+
                      ' / '.join(label for bit,label,_ in shading.CHECKS if report.flags[face]&bit))
    v.update()

  def visibility(self):
    v = self.view
    solo = self.solo.isChecked() and bool(v.selected)
    v.set_all_visible([not solo or i in v.selected for i in range(len(self.reports))])

  def focus_mesh(self):
    v = self.view
    if not v.selected:
      return
    if v.mode==LAYOUT:
      v.fit_uv()
      return
    bounds = self.reports[next(iter(v.selected))].bounds
    if bounds:
      self.details()
      lo,hi = bounds
      v.target = (lo+hi)/2
      v.distance = max(.01,float(np.linalg.norm(hi-lo))*.57/math.tan(math.radians(v.fov*.5)))
      v.update()
