"""Debounced Blender/FBX file link. Only commit a completed, current import."""
from collections import Counter
import copy
from pathlib import Path
import numpy as np
from PySide6 import QtCore as C, QtWidgets as W
from .. import blend_source, convert, kn5, project
from ..studio_files import stamp
from .production import button,note,row,swap_model


def load(path,options,materials):
  scene = blend_source.load(str(path),**options)
  return convert.scene_to_kn5(scene,keep_textures=materials)[0]


def source_options(editor,path):
  if editor.source_kind!='fbx' or not editor.source or Path(editor.source).resolve()!=path.resolve():
    return {}
  up,scale = editor.fbx_options
  return dict(editor.material_options,force_up=up,scale_override=scale)


def transfer(target,source):
  """Update rigid meshes with a unique matching path or name in both models."""
  out = copy.deepcopy(target)
  src = source.meshes()
  dst = out.meshes()
  matches = []
  for key in (lambda n,p:p.casefold(),lambda n,p:n.name.casefold()):
    left,right = [Counter(key(n,p) for n,_,p in items) for items in (src,dst)]
    matches.append((key,{key(n,p):(n,m) for n,m,p in src if left[key(n,p)]==right[key(n,p)]==1}))
  count = 0
  used = set()
  for n,m,path in dst:
    if any(project.PART.fullmatch(segment) for segment in path.split('/')[:-1]):
      continue
    pair = next((lookup[key(n,path)] for key,lookup in matches if key(n,path) in lookup),None)
    if not pair or n.kind!=kn5.MESH:
      continue
    part,world = pair
    if part.kind!=kn5.MESH or id(part) in used or not len(part.vertices):
      continue
    used.add(id(part))
    transform = world @ np.linalg.inv(m)
    rotation = transform[:3,:3]
    v = part.vertices.copy()
    v['pos'] = v['pos'] @ rotation + transform[3,:3]
    for name,matrix in (('normal',np.linalg.inv(rotation).T),('tangent',rotation)):
      data = v[name] @ matrix
      v[name] = data/np.maximum(np.linalg.norm(data,axis=1,keepdims=True),1.e-12)
    indices = part.indices.copy()
    if np.linalg.det(rotation)<0:
      indices = indices.reshape(-1,3)[:,[0,2,1]].ravel()
    if not np.isfinite(v['pos']).all():
      raise ValueError(f'Invalid geometry on {n.name}')
    n.vertices,n.indices,n.bounding_sphere = v,indices,kn5.bounding_sphere(v['pos'])
    count += 1
  if not count:
    raise ValueError('No matching rigid meshes. Use unique mesh names in Blender and the SDK.')
  return out,count


def full_import(editor,model):
  if not model.meshes():
    raise ValueError('The linked scene contains no meshes.')
  keep = project.extract(editor.model)
  keep['extra_textures'] = project.extra_textures(editor.model,editor.imported_textures)
  keep['source_materials'] = editor.source_materials
  baseline = project.extract(model)['materials']
  textures = {t.name for t in model.textures}
  project.apply(model,blend_source.overrides(keep,True))
  # An edited sampler can still refer to a now-unassigned source image.
  for name in blend_source.assigned(project.extract(model,include_parts=False)):
    if not model.texture(name) and editor.model.texture(name):
      model.textures.append(copy.copy(editor.model.texture(name)))
  return model,[(editor,'imported_textures',editor.imported_textures,textures),
                (editor,'source_materials',editor.source_materials,baseline)]


class BlenderLink(C.QObject):
  def __init__(self,e):
    super().__init__(e)
    self.editor = e
    self.job = self.pending = self.path = None
    self.token = 0
    self.full = False
    self.last_info = 'Off'
    e._poll_timer.timeout.connect(self.tick)

  def stop(self):
    self.token += 1
    self.path = self.pending = None
    self.last_info = 'Off'
    self.editor.studio_actions['link'].setText('Blender Live Link…')

  def watch(self,path,full=False,now=False):
    path = Path(path)
    if not path.is_file() or path.suffix.lower() not in ('.blend','.fbx'):
      raise ValueError('Choose an existing .blend or .fbx source.')
    self.stop()
    self.path,self.full = path,full
    self.seen = None if now else stamp(path)
    self.candidate = None
    self.editor.studio_actions['link'].setText('Blender Live Link   •   On')
    self.info('Watching '+str(path))

  def info(self,msg):
    self.last_info = msg
    self.editor.statusBar().showMessage('Live Link · '+msg,11000)

  def tick(self):
    e = self.editor
    if (not self.path or self.job or e._saving or e._jobs or not e.model or e._pending_lamps()
        or W.QApplication.activeModalWidget() or W.QApplication.activePopupWidget() or W.QApplication.mouseButtons()):
      return
    try:
      file = stamp(self.path)
      if self.pending is not None:
        token,version,model = self.pending
        self.pending = None
        if token==self.token and file==version:
          e.mat_panel._commit_opacity()
          if self.full:
            out,extra = full_import(e,model)
            total = len(out.meshes())
          else:
            out,total = transfer(e.model,model)
            extra = []
          swap_model(e,out,'Blender Live Link',extra)
          self.info(f'Updated {total} meshes. Ctrl+Z to undo.')
      if not file or file[0]==0 or file==self.seen:
        self.candidate = None
        return
      if self.candidate!=file:
        self.candidate = file
        return
      from .editor import _Job
      options = source_options(e,self.path)
      self.active = self.token,file
      self.seen = file
      self.job = _Job(load,self.path,options,blend_source.assigned(project.extract(e.model,include_parts=False)))
      self.job.signals.result.connect(self.done)
      self.job.signals.error.connect(self.failed)
      self.info('Reading '+self.path.name+'…')
      C.QThreadPool.globalInstance().start(self.job)
    except Exception as exc:
      self.info('Update skipped · '+str(exc))

  @C.Slot(object)
  def done(self,model):
    self.job = None
    if self.active[0]==self.token:
      self.pending = (*self.active,model)
      self.tick()

  @C.Slot(str)
  def failed(self,error):
    self.job = None
    if self.active[0]==self.token:
      self.info('Import failed. Save again to retry. '+error.splitlines()[0])

  def dialog(self):
    e = self.editor
    dlg = W.QDialog(e)
    dlg.setWindowTitle('Blender Live Link')
    dlg.resize(580,260)
    layout = W.QVBoxLayout(dlg)
    layout.addWidget(note('Save your .blend file in Blender or export the same FBX again. The SDK refreshes after the file stops changing. Each update is undoable.'))
    source = W.QLineEdit(str(self.path or (e.source if e.source_kind=='fbx' else '')))
    def choose():
      path,_ = W.QFileDialog.getOpenFileName(dlg,'Watch source',source.text() or e._last_dir(),'Models (*.blend *.fbx)')
      if path:
        source.setText(path)
    layout.addLayout(row(source,button('Browse…',choose)))
    mode = W.QComboBox()
    mode.addItems(['Matched geometry · keep SDK hierarchy and materials','Full scene · keep edited materials and matching assignments'])
    mode.setCurrentIndex(int(self.full if self.path else e.source_kind=='fbx'))
    layout.addWidget(mode)
    layout.addWidget(note('Matched mode updates rigid meshes with unique paths or names. Full scene also adds and removes objects. Use it with the original import source.'))
    details = note(self.last_info)
    layout.addWidget(details)
    def start(now=False):
      try:
        if mode.currentIndex() and (e.source_kind!='fbx' or Path(source.text()).resolve()!=Path(e.source).resolve()):
          raise ValueError('Full scene requires the original FBX or Blend project. Choose Matched geometry for other sources.')
        self.watch(source.text(),bool(mode.currentIndex()),now)
        dlg.accept()
      except Exception as exc:
        details.setText(str(exc))
    def stop():
      self.stop()
      dlg.accept()
    layout.addLayout(row(button('Stop link',stop),None,button('Watch saves',lambda:start()),
                         button('Sync now and watch',lambda:start(True))))
    dlg.exec()
    dlg.deleteLater()
