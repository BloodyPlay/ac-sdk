"""AC Native uses the existing one-frame Qt transport, with its own scene and renderer."""
from functools import partial
from pathlib import Path
import copy
import json
import math
import numpy as np
from PySide6 import QtGui

from .cm_view import CustomShowroom, _draw
from .. import ac_native, csp_rules, custom_showroom as cm


def _update(snapshot, root, nodes, textures, skins, inputs, reload_from, geometry,
            proc, command, folder, uploads):
  # Resolve CSP settings and newly assigned textures outside the GUI thread.
  req = json.loads(command)
  if reload_from is not False:
    folder.config = csp_rules.Config(reload_from,root)
  inputs = frozenset(folder.config.controls.intersection(inputs))
  if inputs not in folder.variants:
    if len(folder.variants) >= 4:
      folder.variants.pop(next(iter(folder.variants)))
    folder.variants[inputs] = ac_native.describe_materials(
        snapshot, None, root, config=folder.config, nodes=[n[:2] for n in nodes], controls=inputs)
  doc, needed = folder.variants[inputs]
  # A null entry tells the host to keep its existing D3D buffers at this index.
  previous = folder.previous
  patch = [None if i<len(previous) and mat==previous[i] else mat
           for i,mat in enumerate(doc['materials'])]
  req['update'] = dict(doc, materials=patch)
  if geometry:
    previous, current = geometry
    req['update']['meshes'] = ac_native.write_geometry(
        Path(folder.name)/'geometry.patch', current, doc['bindings'], previous)
  if nodes is not None:
    req['update']['nodes'] = [dict(name=name, shadow=shadow, transparent=transparent)
                              for name,_,shadow,transparent in nodes]
  folder.previous = doc['materials']
  folder.inputs = inputs
  # Slider deltas and new textures may accompany a binding change.
  # The snapshot already contains these values on all matching variants.
  req.pop('changes',None)
  loaded = folder.loaded | set(req.get('textures',()))
  # A blink can temporarily hide both tinted originals and replacement maps.
  # Retire images only when the model or the configuration loses the asset.
  dropped = loaded.difference((name for name,_ in textures), folder.config.images)
  if dropped:
    req['drop'] = sorted(dropped)
    loaded -= dropped
  for name, blob in [*textures,*folder.config.images.items()]:
    if name.casefold() not in needed or name in loaded:
      continue
    path = skins.get(name)
    req.setdefault('textures',[]).append(name)
    uploads.append((path.read_bytes() if path else blob, None))
    loaded.add(name)
  folder.loaded = loaded
  command = (json.dumps(req, allow_nan=False) + '\n').encode()
  return _draw(proc, command, folder, uploads)


class NativeView(CustomShowroom):
  title = 'AC Native'
  scene_name = 'scene.json'
  pages = 2

  def __init__(self, editor):
    super().__init__(editor.view)
    self.editor = editor
    self.diagnostics = {}
    self.page = 0
    self._refining = False
    self._remaining = 0

  def _send(self,req,uploads=()):
    # Exactly one request is outstanding. Keep the displayed frame intact
    # until the host has finished writing the other half of the mapping.
    if not self._refining:
      accumulate = (req['temporalAO'] and req['shadows'] and not req['wire']
                    and (req['ssao'] or req['contact']))
      self._remaining = 7 if accumulate else 0
    req['page'] = 1-self.page
    super()._send(req,uploads)

  def _refine(self):
    # Rebuild from current state instead of resending deltas (pose, pick,
    # material uploads). A real input always supersedes the idle request.
    if not self._remaining or self.busy or not self.proc or not self.view.isVisible():
      return
    self.request()
    if self.busy or not self.proc or self.closed:
      return
    self._refining = True
    self._remaining -= 1
    self.last = None
    try:
      self.request()
    finally:
      self._refining = False

  def _frame_image(self,w,h):
    self.page = 1-self.page
    offset = self.page*cm.FRAME_BYTES
    data = memoryview(self.memory)[offset:offset+w*h*4]
    # PostPS always writes alpha 1. No need to convert 32 MiB at 4K.
    return QtGui.QImage(data,w,h,w*4,QtGui.QImage.Format_RGBX8888)

  def _prepare_scene(self):
    self.last_paint = self._finishes()
    self.pending = False
    self.reload_from = False
    self.source = self.editor.source
    self.disabled = set()
    self.geometry = ac_native.mesh_inputs(self.scene.model)
    self.geometry_patch = None
    self.node_state = self._nodes()
    return partial(ac_native.build, ac_dir=self.editor._ac_dir(), controls=self._controls())

  def _nodes(self):
    return [(n.name,n.material,n.cast_shadows,n.transparent) for n in self.scene.mesh_nodes]

  def _request(self):
    v = self.view
    # Export repairs and undo can replace the model object within a document.
    if self.scene is not None and (self.scene.model is v.scene.model or
        (self.source and self.source == self.editor.source and
         self.scene.car_folder == v.scene.car_folder)):
      # Never overwrite files in use by the one outstanding frame. Its reply
      # (or the startup job) will request the latest editor state again.
      if self.busy or not self.proc:
        return
      if self.scene is not v.scene:
        if self.scene.car_folder != v.scene.car_folder or self.scene.model is not v.scene.model:
          self.reload_from = v.scene.car_folder
          self.skin_key = None
          self.pending = True
        self.scene = v.scene
        self.source = self.editor.source
        self.clicks.clear()
        current = ac_native.mesh_inputs(v.scene.model)
        if ac_native.geometry_changed(self.geometry,current):
          self.geometry_patch = self.geometry,current
          self.folder.uploaded = {i for i,m in enumerate(current) if m is not None}
          self.pending = True
        self.geometry = current
        self.disabled.clear()
        self.rest = [(id(n),world) for n,world,_ in v.scene.model.meshes()]
        self.pending |= self._nodes() != self.node_state
        # Car data and wheel placement usually change only the pose.
        self.last = self.motion = self.revision = None
      skin_key = v.scene.skin_dir,v.skin_revision
      if self.skin_key != skin_key:
        self.skin_key = skin_key
        self.skins = cm.skin_files(v.scene.model,v.scene.skin_dir)
        # The worker reads overrides on demand. Removed overrides become
        # ordinary embedded textures again in _materials().
        self.folder.loaded.difference_update(self.skins)
        self.pending = True
        self.last = self.revision = None
    super()._request()

  def reload_config(self):
    if self.scene is self.view.scene and self.scene and self.scene.car_folder:
      self.reload_from = self.scene.car_folder
      self.pending = True
      self.view.materials_changed()

  def nodes_changed(self, nodes):
    # Geometry omitted from the original upload must be loaded when enabled.
    if not self.scene or self.scene is not self.view.scene or not self.folder:
      return False
    present = {id(self.scene.mesh_nodes[i]) for i in self.folder.uploaded}
    if any(id(n) not in present for n in nodes):
      return False
    self.disabled = {i for i,n in enumerate(self.scene.mesh_nodes)
                     if not (n.active and n.visible and n.renderable)}
    self.scene.native_edits = True
    self.pending = True
    self.view.materials_changed()
    return True

  def _hidden(self):
    if not self.disabled:
      return super()._hidden()
    return sorted(self.disabled.union(super()._hidden()))

  def _controls(self):
    room = self.editor.showroom
    values = (set(room.preview_controls) if room.preview_controls is not None else
              {key for key,btn in room.buttons.items() if btn.isChecked()})
    if 'high' in values:
      values.add('head')
    if 'hazard' in values:
      values.update(('left','right'))
    if room.preview_controls is None and not getattr(room,'phase',False):
      values.difference_update(('left','right','hazard'))
    values.add('night' if self.editor.native_lights.currentIndex()==2 else 'day')
    return values

  def _replace_materials(self, model, structure, req):
    # The native host accepts a resized material table and remapped bindings.
    self.pending = True
    self.structure = structure
    return True

  def _materials(self, req, uploads):
    if not super()._materials(req, uploads):
      return False
    self.folder.loaded.update(req.get('textures',()))
    if 'changes' in req:
      # Slider deltas go straight to the host, bypassing cached descriptions.
      self.folder.previous = []
      self.folder.variants.clear()
    # Scalar slider messages carry A/C only. Layer recipes occupy otherwise
    # unused D fields, including when a finish is removed or restored by Undo.
    layers = self._finishes()
    if self.last_paint != layers:
      self.pending = True
      self.last_paint = layers
    return True

  def _finishes(self):
    from ..car_paint import _chunks
    return [(i,tuple(tuple(p.d) for p in _chunks(m).values()))
            for i,m in enumerate(self.scene.model.materials) if m.shader=='ksPerPixelMultiMap']

  def _draw_job(self):
    inputs = self._controls()
    state = frozenset(self.folder.config.controls.intersection(inputs))
    if not self.pending and self.folder.inputs==state:
      return _draw
    if self.pending:
      self.folder.variants.clear()
    self.pending = False
    reload_from, self.reload_from = self.reload_from, False
    model = self.scene.model
    snapshot = nodes = None
    if state not in self.folder.variants:
      snapshot = copy.copy(model)
      snapshot.materials = copy.deepcopy([
        self.view._preview if self.view._preview is not None and m is self.view._preview_source else m
        for m in model.materials])
      nodes = self.node_state = self._nodes()
    textures = [(t.name,t.data) for t in model.textures]
    geometry, self.geometry_patch = self.geometry_patch, None
    return partial(_update, snapshot, self.editor._ac_dir(), nodes, textures, self.skins,
                   inputs, reload_from, geometry)

  def _options(self, req):
    req['lighting'] = self.editor.native_lights.currentIndex()
    req['cull'] = self.view.cull_back
    room = self.editor.showroom
    model = self.editor.model
    if model and room.paint_preview is not None:
      mat,finish = room.paint_preview
      index = next((i for i,m in enumerate(model.materials) if m is mat),-1)
      if index>=0:
        req.update(paintIndex=index,preview=finish,selected=-1)
    if room.studio_enabled:
      req['fixtures'] = [light.gpu() for light in room.studio_lights if light.enabled]
    req['bloom'] = room.bloom.value()/100
    req.update(msaaMode=room.msaa_mode.currentData(),halfAO=room.half_ao.isChecked(),
               temporalAO=room.temporal_ao.isChecked(),frustum=room.frustum.isChecked(),
               occlusionCull=room.occlusion_cull.isChecked(),instancing=room.instancing.isChecked())
    req.update(ssao=room.ssao.value()/100,aoRadius=room.ao_radius.value()/100,
               contact=room.contact.value()/100,contactLength=room.contact_length.value()/100)
    req['beam'] = int(self.view.beam[-1]) if room.project.isChecked() else 0
    req['headlamps'] = sorted(room.headlamps)
    room.hdri.options(req)
    req.update(reflections=room.reflections.value()/100,fill=room.fill.value()/100,
               softness=room.softness.value()/100,filmic=room.filmic.isChecked())
    if self.folder:
      req['controls'] = sorted(self.folder.config.controls.intersection(self._controls()))

  def fit(self):
    """Fit the mesh in perspective with a margin on both axes, including portrait panes."""
    v = self.view
    axis = (v._camera()[1] - v.target) / v.distance
    right = np.array([math.cos(v.yaw), 0., -math.sin(v.yaw)])
    up = np.cross(axis, right)
    tangent = math.tan(math.radians(v.fov/2)) * .8
    tx = tangent * max(v.width(), 1) / max(v.height(), 1)
    planes = np.array([axis+right/tx, axis-right/tx, axis+up/tangent, axis-up/tangent], dtype='f')
    limits = np.zeros(4)
    offset = planes @ v.target
    for batch in v.scene.batches:
      if batch.ghost or not len(batch.vertices):
        continue
      dots = np.einsum('ij,kj->ki', batch.vertices[:, :3], planes)
      limits = np.maximum(limits, dots.max(axis=1)-offset)
    v.distance = max(v.radius*1.05, (limits[0]+limits[1])/2, (limits[2]+limits[3])/2)
    v.target += right*(limits[0]-limits[1])*tx/2 + up*(limits[2]-limits[3])*tangent/2

  def _reported(self, response):
    if self._remaining:
      self.idle.start(120 if self._remaining==7 else 1)
    self.csp_materials = set(response.get('cspMaterials',()))
    paint = getattr(self.editor.showroom,'paint_window',None)
    if paint is not None:
      paint.check_overrides()
    lights = getattr(self.editor.showroom,'lighting_window',None)
    if lights is not None:
      lights.overlay.update()
    self.editor.showroom.hdri.reported(response)
    self.editor.showroom.config_controls(self.folder.config.controls)
    usage = response.get('aoBytes',0)
    stats = f'Screen shadows · {usage/1048576:.1f} MiB' if usage else 'Screen shadows off'
    frames = response.get('aoFrames',0)
    if frames:
      stats += f' · {frames} frame' + ('s' if frames!=1 else '')
    counters = response.get('stats')
    if counters:
      stats += (f"\nMeshes · {counters['drawn']} drawn · {counters['frustumCulled']} outside"
                f" · {counters['occlusionCulled']} occluded"
                f"\nShadow map · {counters['shadowDraws']} draws · {counters['shadowInstances']} instanced")
    label = self.editor.showroom.quality_stats
    if label.text()!=stats:
      label.setText(stats)
    previous, self.diagnostics = self.diagnostics, response
    if previous.get('msaa')!=response['msaa']:
      self.editor.showroom.msaa_actual.setText(f"Active MSAA · {response['msaa']}×")
    keys = ('msaa','shaders','failedTextures','ignored','skipped','adjustments','csp')
    if all(previous.get(key)==response.get(key) for key in keys):
      return
    count, csp = len(response['shaders']), response['csp']
    info = (f"AC Native · Direct3D 11 · {count-csp} Kunos · {csp} CSP SDK"
            f" · {response['msaa']}× MSAA · {response['adjustments']} config overrides")
    fallback = response.get('skipped')
    if response.get('ignored'):
      info += f"\nSkipped CSP sections or includes: {response['ignored']}"
    bad = response.get('failedTextures')
    if fallback:
      info += '\nUsing ksPerPixel for ' + ', '.join(fallback)
    if bad:
      info += '\nTexture load failed for ' + ', '.join(bad)
    self.editor.native_lights.setToolTip(info + '\n' + ', '.join(response['shaders']))
    if fallback or bad:
      self.editor.statusBar().showMessage(info.replace('\n', '  ·  '), 16000)
