"""Shared Qt surface and process protocol for the two local D3D11 renderers.

Only one frame can be outstanding. UI events that arrive during rendering are
coalesced into the next request, except clicks which must stay in order.
"""
from collections import deque
from functools import partial
import copy
import json
import subprocess
import math
import mmap
from pathlib import Path
import tempfile
import uuid

import numpy as np
from PySide6 import QtCore, QtGui, QtWidgets

from .. import custom_showroom as cm


def _prepare(model, skins, car_folder):
  host = cm.prepare()
  folder = tempfile.TemporaryDirectory(prefix='acsdk-scene-', ignore_cleanup_errors=True)
  try:
    cm.write_scene(Path(folder.name)/'scene.kn5', model, skins, car_folder)
  except Exception:
    folder.cleanup()
    raise
  return host, folder


def _draw(proc, command, folder, uploads):
  for i, (data, colour) in enumerate(uploads):
    if colour is not None:
      data = cm.colour_bytes(colour, data)
    (Path(folder.name)/f'{i}.texture').write_bytes(data)
  try:
    proc.stdin.write(command)
    proc.stdin.flush()
    reply = proc.stdout.readline()
    if reply:
      try:
        return json.loads(reply)
      except ValueError:
        # The host reports startup/Direct3D errors on the merged pipe.
        raise RuntimeError(reply.decode(errors='replace').strip()) from None
  except BrokenPipeError:
    pass
  raise RuntimeError('The renderer exited.')


def _retire(proc, folder):
  """Pipe locks, D3D shutdown and large file deletion must not block Qt."""
  if proc:
    try:
      proc.stdin.close()
      proc.wait(timeout=.5)
    except (OSError, subprocess.TimeoutExpired):
      proc.kill()
      proc.wait(timeout=3)
    finally:
      proc.stdout.close()
  if folder:
    folder.cleanup()


class _FrameSurface(QtWidgets.QWidget):
  """Present the final D3D image in Qt, under the editor's overlay controls."""
  def __init__(self, view):
    super().__init__(view)
    self.setAttribute(QtCore.Qt.WA_TransparentForMouseEvents)
    self.setGeometry(view.rect())
    self.lower()
    self.show()

  def paintEvent(self, event):
    bridge = self.parentWidget().custom_showroom
    if not bridge or bridge.closed:
      return
    painter = QtGui.QPainter(self)
    try:
      if bridge.image.isNull():
        painter.fillRect(self.rect(), QtGui.QColor('#202327'))
        painter.setPen(QtCore.Qt.white)
        painter.drawText(self.rect(), QtCore.Qt.AlignCenter, f'Loading {bridge.title}…')
      else:
        painter.drawImage(self.rect(), bridge.image)
        if bridge.switching:
          badge = QtCore.QRect(14, self.height()-46, 178, 30)
          painter.fillRect(badge, QtGui.QColor(32, 35, 39, 220))
          painter.setPen(QtCore.Qt.white)
          painter.drawText(badge, QtCore.Qt.AlignCenter, 'Loading showroom…')
    finally:
      painter.end()


class CustomShowroom(QtCore.QObject):
  failed = QtCore.Signal(str)
  title = 'Custom Showroom'
  scene_name = 'scene.kn5'
  pages = 1

  def __init__(self, view):
    super().__init__(view)
    self.view = view
    self.surface = _FrameSurface(view)
    self.proc = self.folder = self.memory = self.job = self.scene = None
    self.busy = self.closed = False
    self.preset = None
    self.preset_revision = self.sent_preset = 0
    self.switching = False
    self.image = QtGui.QImage()
    self.display_projection = self.pending_projection = None
    self.clicks = deque()
    self.timeout = QtCore.QTimer(self, singleShot=True)
    self.idle = QtCore.QTimer(self, singleShot=True)
    self.idle.timeout.connect(self._refine)
    self.timeout.timeout.connect(lambda: self._fail('Rendering timed out.'))
    view.destroyed.connect(self.close)
    QtWidgets.QApplication.instance().aboutToQuit.connect(self.close)

  def set_preset(self, payload):
    if self.closed or self.preset == payload:
      return
    self.preset = payload
    self.preset_revision += 1
    self.switching = True
    self.idle.stop()
    self.surface.update()
    self.view.update()

  def _stop(self):
    self.timeout.stop()
    self.idle.stop()
    self.scene = self.job = None
    self.clicks.clear()
    proc, self.proc = self.proc, None
    folder, self.folder = self.folder, None
    if proc and self.busy:
      # Interrupt a pending pipe read before scheduling cleanup, even when
      # the pool has no spare threads. Never close a busy pipe on the GUI.
      proc.kill()
    if proc or folder:
      QtCore.QThreadPool.globalInstance().start(partial(_retire, proc, folder))
    self.busy = False
    self.image = QtGui.QImage()
    # Native QImages keep their mmap alive through their buffer reference.
    # Dropping our reference also works if a painter is still using a frame.
    self.memory = None
    self.display_projection = self.pending_projection = None
    self.surface.update()

  @QtCore.Slot()
  def close(self):
    if not self.closed:
      self.closed = True
      self._stop()
      self.surface.hide()
      self.surface.deleteLater()

  def _fail(self, reason):
    if not self.closed:
      self.close()
      self.failed.emit(str(reason).strip().split('\n')[0][:250])

  def _load(self):
    from .editor import _Job
    self._stop()
    v = self.view
    s = self.scene = v.scene
    snapshot = cm.snapshot(s.model)
    if v._preview is not None:
      for i, mat in enumerate(s.model.materials):
        if mat is v._preview_source:
          snapshot.materials[i] = copy.deepcopy(v._preview)
    self.structure, self.values = cm.material_state(snapshot)
    self.skins = cm.skin_files(snapshot, s.skin_dir)
    self.skin_key = s.skin_dir, v.skin_revision
    self.data = {t.name: t.data for t in s.model.textures if t.name not in self.skins}
    self.tint = None
    self.sent_preset = -1 if self.preset else self.preset_revision
    self.rest = [(id(n), m) for n, m, _ in s.model.meshes()]
    self.last = self.hidden = self.lamps = self.motion = self.revision = None
    self.had_pose = False
    self.job = _Job(self._prepare_scene(), snapshot, self.skins, s.car_folder)
    self.job.signals.result.connect(self._start)
    self.job.signals.error.connect(self._load_failed)
    QtCore.QThreadPool.globalInstance().start(self.job)

  def _prepare_scene(self):
    return _prepare

  @QtCore.Slot(str)
  def _load_failed(self, error):
    if self.job and self.sender() is self.job.signals:
      self._fail(error)

  @QtCore.Slot(object)
  def _start(self, result):
    exe, folder = result
    if not self.job or self.sender() is not self.job.signals:
      QtCore.QThreadPool.globalInstance().start(folder.cleanup)
      return
    self.job = None
    self.folder = folder
    try:
      name = uuid.uuid4().hex
      self.memory = mmap.mmap(-1, cm.FRAME_BYTES*self.pages, tagname=name)
      self.proc = subprocess.Popen(
        [exe, Path(folder.name)/self.scene_name, name], cwd=exe.parent,
        stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
        creationflags=subprocess.CREATE_NO_WINDOW)
      self.view.update()
    except Exception as exc:
      self._fail(exc)

  def pick(self, point, toggle=False, focus=False):
    if not self.image.isNull():
      self.clicks.append(([point.x()/self.view.width(), point.y()/self.view.height()], toggle, focus))
      self.view.update()

  def _materials(self, req, uploads):
    v = self.view
    model = self.scene.model
    structure, values = cm.material_state(model, v._preview_source, v._preview)
    data = {t.name: t.data for t in model.textures if t.name not in self.skins}
    if ((data.keys() != self.data.keys() or structure != self.structure)
        and not self._replace_materials(model, structure, req)):
      self._load()
      return False
    changed = [dict(id=i, name=k, a=a, c=c) for (i,k), (a,c) in values.items()
               if self.values.get((i,k)) != (a,c)]
    if changed:
      req['changes'] = changed
    self.values = values
    tint = None
    if v._colour_source is not None and v._colour is not None:
      name = v._colour_source.texture('txDiffuse')
      if name in data:
        tint = name, tuple(v._colour)
    names = [name for name, blob in data.items() if blob is not self.data.get(name)]
    if tint != self.tint:
      for override in (self.tint, tint):
        if override and override[0] in data and override[0] not in names:
          names.append(override[0])
    if names:
      req['textures'] = names
      for name in names:
        uploads.append((data[name], tint[1] if tint and name == tint[0] else None))
    self.tint = tint
    self.data = data
    self.revision = v.material_revision
    return True

  def _replace_materials(self, model, structure, req):
    return False

  def _hidden(self):
    return [i for i,visible in enumerate(self.view.visible) if not visible]

  def _request(self):
    v = self.view
    if v.scene is not self.scene or self.skin_key != (v.scene.skin_dir, v.skin_revision):
      self._load()
      return
    if self.busy or not self.proc:
      return
    w, h = max(1, v.width()), max(1, v.height())
    scale = min(v.devicePixelRatioF(), math.sqrt(cm.FRAME_BYTES / (4*w*h)), 8192/max(w,h))
    w, h = max(1, int(w*scale)), max(1, int(h*scale))
    req = dict(width=w, height=h, selected=min(v.selected, default=-1),
               eye=v._camera()[1].tolist(), target=v.target.tolist(), fov=math.radians(v.fov),
               exposure=v.exposure, wire=v.wireframe, ground=v.ground, shadows=v.shadows)
    self._options(req)
    hidden = self._hidden()
    key = (req.copy(), v.material_revision, v.motion_revision, hidden, v.lamps.copy(),
           self.preset_revision)
    if self.last == key and not self.clicks:
      return
    uploads = []
    if self.revision != v.material_revision and not self._materials(req, uploads):
      return
    if self.sent_preset != self.preset_revision:
      self.sent_preset = self.preset_revision
      req['profile'] = self.preset or dict(room=None, settings={})
    if self.hidden != hidden:
      self.hidden = req['hidden'] = hidden
    if self.lamps != v.lamps:
      self.lamps = req['lamps'] = v.lamps.copy()
    if self.motion != v.motion_revision:
      offsets = self.scene.mesh_offsets
      pose = {}
      for i, (node, rest) in enumerate(self.rest):
        if node in v.motion or node in offsets:
          delta = cm.pose_delta(rest, v.motion.get(node), offsets.get(node))
          if delta is not None:
            pose[i] = delta
      # An empty pose restores the native bind transforms after alignment is disabled.
      if pose or self.had_pose:
        req['pose'] = pose
      self.had_pose = bool(pose)
      self.motion = v.motion_revision
    self.click = self.clicks.popleft() if self.clicks else None
    if self.click:
      req['pick'] = self.click[0]
    self.last = key
    self.pending_projection = v._camera()[0]
    self.size = w, h
    self.samples = -1
    self.idle.stop()
    self._send(req, uploads)

  def _refine(self):
    if not self.busy and self.proc and self.scene is self.view.scene and self.view.isVisible():
      self.click = None
      self._send(dict(refine=True))

  def _options(self, req):
    pass

  def _reported(self, response):
    pass

  def _send(self, req, uploads=()):
    self.busy = True
    self.timeout.start(60000 if self.image.isNull() or 'profile' in req else 20000)
    from .editor import _Job
    command = (json.dumps(req, allow_nan=False) + '\n').encode()
    self.job = _Job(self._draw_job(), self.proc, command, self.folder, uploads)
    self.job.signals.result.connect(self._receive)
    self.job.signals.error.connect(self._load_failed)
    QtCore.QThreadPool.globalInstance().start(self.job)

  def _draw_job(self):
    return _draw

  def _frame_image(self,w,h):
    # Custom Showroom stores coverage in alpha. The desktop is opaque.
    data = memoryview(self.memory)[:w*h*4]
    return QtGui.QImage(data,w,h,w*4,QtGui.QImage.Format_RGBA8888).convertToFormat(
        QtGui.QImage.Format_RGBX8888)

  @QtCore.Slot(object)
  def _receive(self, response):
    if not self.job or self.sender() is not self.job.signals:
      return
    self.job = None
    try:
      self.timeout.stop()
      self.busy = False
      w, h = self.size
      self.image = self._frame_image(w,h)
      self.switching = self.sent_preset != self.preset_revision
      self.surface.update()
      v = self.view
      self.display_projection = self.pending_projection
      if v.node_overlay is not None:
        v.node_overlay.sync()
      count = response['samples']
      if self.samples < count < response.get('limit', 40):
        self.idle.start(120 if self.samples < 0 else 1)
      self.samples = count
      self._reported(response)
      if self.click and self.scene is v.scene:
        _, toggle, focus = self.click
        hit = response['hit']
        nodes = self.scene.mesh_nodes
        if focus:
          if response['point'] is not None:
            eye = v._camera()[1]
            v.target = np.array(response['point'])
            v.distance = max(float(np.linalg.norm(eye - v.target))*.6, v.radius*.002)
        else:
          v.mesh_clicked.emit(nodes[hit] if 0 <= hit < len(nodes) else None, toggle)
        # AcTools updates the outline on click, resync after Ctrl+click and focus.
        self.last = None
      # Input may have arrived while drawing. Request the latest state
      # directly, without repainting the underlying OpenGL widget.
      self.request()
    except Exception as exc:
      self._fail(exc)

  def ready(self):
    return (not self.switching and self.scene is self.view.scene and not self.image.isNull()
            and self.revision == self.view.material_revision
            and self.motion == self.view.motion_revision
            and (not self.busy or self.samples >= 0))

  def request(self):
    if self.closed or not self.view.scene:
      return
    try:
      self.surface.setGeometry(self.view.rect())
      self._request()
    except Exception as exc:
      self._fail(exc)
