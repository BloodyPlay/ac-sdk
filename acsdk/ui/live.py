"""Direct3D game output, with bounded asynchronous readback and optional SDK camera."""
import mmap
import subprocess
import sys
import threading
import time
import uuid

from PySide6 import QtCore, QtGui, QtWidgets
from PySide6.QtCore import Qt

from .. import live, custom_showroom as cm
from .cm_view import _retire
from .editor import _Job


class Reader:
  def __init__(self, path, size):
    tag = uuid.uuid4().hex
    self.lock = threading.Lock()
    self.memory = mmap.mmap(-1, size, tagname=tag)
    self.proc = subprocess.Popen([path, tag], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                 stderr=subprocess.STDOUT, creationflags=subprocess.CREATE_NO_WINDOW)

  def read(self, handle, width, height):
    self.proc.stdin.write(f'{handle}\n'.encode())
    self.proc.stdin.flush()
    reply = self.proc.stdout.readline().strip()
    if reply != f'{width} {height}'.encode():
      raise OSError(reply.decode(errors='replace')[:240] or 'D3D11 reader stopped.')
    # Detach while still on the worker. Screen alpha is not transparency.
    with self.lock:
      return QtGui.QImage(memoryview(self.memory), width, height, 4*width,
                          QtGui.QImage.Format_RGBA8888).convertToFormat(QtGui.QImage.Format_RGBX8888)

  def close(self):
    QtCore.QThreadPool.globalInstance().start(self._release)

  def _release(self):
    _retire(self.proc, None)
    with self.lock:
      self.memory.close()


class Screen(QtWidgets.QWidget):
  def __init__(self, panel):
    super().__init__(panel)
    self.panel = panel
    self.view = panel.editor.view

  def paintEvent(self, event):
    p = QtGui.QPainter(self)
    try:
      p.fillRect(self.rect(), QtGui.QColor('#16181b'))
      image = self.panel.image
      if image.isNull():
        p.setPen(Qt.lightGray)
        p.drawText(self.rect().adjusted(20, 10, -20, -10),
                   Qt.AlignCenter | Qt.TextWordWrap, self.panel.message)
      else:
        size = image.size()
        if not self.panel.actual.isChecked():
          size.scale(self.size(), Qt.KeepAspectRatio)
          p.setRenderHint(QtGui.QPainter.SmoothPixmapTransform)
        else:
          size /= self.devicePixelRatioF()
        rect = QtCore.QRect(QtCore.QPoint(), size)
        rect.moveCenter(self.rect().center())
        p.drawImage(rect, image)
    finally:
      p.end()

  def mousePressEvent(self, e):
    if self.panel.orbit.isChecked():
      self.view.mousePressEvent(e)

  def mouseMoveEvent(self, e):
    if self.panel.orbit.isChecked():
      self.view.mouseMoveEvent(e)

  def mouseReleaseEvent(self, e):
    self.view._last = self.view._click = None

  def wheelEvent(self, e):
    if self.panel.orbit.isChecked():
      self.view.wheelEvent(e)


class LiveView(QtWidgets.QWidget):
  WAIT = ('Start an offline session in Assetto Corsa with CSP and AC SDK Live enabled.\n'
          'The game image will appear here automatically.')

  def __init__(self, editor):
    super().__init__()
    self.editor = editor
    self.image = QtGui.QImage()
    self.message = self.WAIT
    self.reader = self.source = self.job = self.exe = None
    self.control = self.frame = self.snapshot = self.export = None
    self.pending = False
    self.token = self.last = self.since = self.retry = 0
    self.car = b''
    self.closed = False
    self.lock = QtCore.QSharedMemory('ACSDKLive.Client.1', self)
    self.timer = QtCore.QTimer(self, interval=33)
    self.timer.timeout.connect(self.tick)
    box = QtWidgets.QVBoxLayout(self)
    box.setContentsMargins(0, 0, 0, 0)
    bar = QtWidgets.QHBoxLayout()
    box.addLayout(bar)
    self.original = QtWidgets.QPushButton('Game car')
    self.send = QtWidgets.QPushButton('Preview SDK model')
    self.orbit = QtWidgets.QCheckBox('Orbit camera')
    self.actual = QtWidgets.QCheckBox('1:1')
    self.send.setToolTip('Send a static snapshot with the selected skin. Click again to update edits.')
    self.original.setToolTip('Restore the original game car and its CSP configuration.')
    self.actual.setToolTip('Show the centre of the frame at native resolution.')
    self.orbit.setToolTip('Temporarily control the game camera. Drag to rotate, right-drag to pan, scroll to zoom.')
    for widget in (self.original, self.send, self.orbit, self.actual):
      bar.addWidget(widget)
    bar.addStretch()
    self.screen = Screen(self)
    box.addWidget(self.screen, 1)
    self.status = QtWidgets.QLabel('AC Live  ·  Assetto Corsa + CSP')
    self.status.setTextFormat(Qt.PlainText)
    self.status.setSizePolicy(QtWidgets.QSizePolicy.Ignored, QtWidgets.QSizePolicy.Preferred)
    box.addWidget(self.status)
    self.actual.toggled.connect(self.screen.update)
    self.original.clicked.connect(self.reset_model)
    self.send.clicked.connect(self.preview)
    self._buttons()
    try:
      if sys.platform != 'win32':
        raise OSError('AC Live requires Windows and Direct3D 11.')
      if not self.lock.create(1):
        raise OSError('AC Live is in use in another editor window.')
      self.folder = live.app_dir(editor._ac_dir())
      if not (self.folder/'ACSDKLive.lua').is_file():
        raise OSError('Install AC SDK Live with python -m acsdk.live, then reopen this mode.')
      self.control = mmap.mmap(-1, live.CONTROL.size, tagname=r'Local\ACSDKLive.Control.1')
      self.frame = mmap.mmap(-1, live.FRAME.size, tagname=r'Local\ACSDKLive.Frame.1')
      self.ack = self.last = live.FRAME.unpack(self.frame[:])[1]
      live.collect(self.folder)
      self._prepare()
    except OSError as err:
      self.message = str(err)

  def _prepare(self):
    if not self.closed:
      self.job = _Job(live.prepare)
      self.job.signals.result.connect(self._prepared)
      self.job.signals.error.connect(self._failed)
      QtCore.QThreadPool.globalInstance().start(self.job)

  def _buttons(self):
    ready = bool(self.car and not self.image.isNull())
    self.send.setEnabled(ready and self.editor.model is not None and not self.export and not self.pending)
    self.original.setEnabled(bool(self.token or self.export))
    self.orbit.setEnabled(ready)

  def reset_model(self):
    self.token = 0
    self.export = None
    self._discard()
    self.send.setText('Preview SDK model')
    self._buttons()

  def _discard(self):
    self.pending = False
    if self.snapshot:
      QtCore.QThreadPool.globalInstance().start(self.snapshot.cleanup)
      self.snapshot = None

  def preview(self):
    model = self.editor.model
    if not self.send.isEnabled() or model is None:
      return
    self.export = _Job(live.Snapshot, self.folder, cm.snapshot(model),
                       cm.skin_files(model, self.editor.skin_box.currentData()))
    self.export.signals.result.connect(self._published)
    self.export.signals.error.connect(self._failed)
    self.send.setText('Preparing…')
    self._buttons()
    QtCore.QThreadPool.globalInstance().start(self.export)

  @QtCore.Slot(object)
  def _published(self, snapshot):
    if self.export and self.sender() is self.export.signals and not self.closed:
      self.export = None
      self._discard()
      self.token, self.snapshot, self.pending = snapshot.token, snapshot, True
      self.requested = time.monotonic()
      self.send.setText('Loading…')
      self._buttons()
    else:
      QtCore.QThreadPool.globalInstance().start(snapshot.cleanup)

  @QtCore.Slot(object)
  def _prepared(self, path):
    if not self.closed:
      self.exe = path
      self.job = None
      self.timer.start()

  def _clear(self, message):
    self.ack = self.last
    if self.reader:
      self.reader.close()
      self.reader = self.source = self.job = None
    if self.car:
      self.car = b''
      self.reset_model()
      self.orbit.setChecked(False)
    self.image = QtGui.QImage()
    self.status.setText('AC Live  ·  Assetto Corsa + CSP')
    self.message = message
    self.screen.update()

  @QtCore.Slot(str)
  def _failed(self, reason):
    if self.closed:
      return
    if self.export and self.sender() is self.export.signals:
      self.reset_model()
      self.editor.statusBar().showMessage(reason.splitlines()[0], 12000)
    elif self.job and self.sender() is self.job.signals:
      self._failed_reader(reason.splitlines()[0])
      if not self.exe:
        self.job = None
        QtCore.QTimer.singleShot(15000, self, self._prepare)

  @QtCore.Slot(object)
  def _received(self, image):
    if self.job and self.sender() is self.job.signals and not self.closed:
      self.job = None
      self.ack = self.last
      self.control[-4:] = self.ack.to_bytes(4, 'little')
      self.image = image
      self.screen.update()
      self._buttons()

  def tick(self):
    now = time.monotonic()
    if now < self.retry:
      return
    if not self.isVisible() or self.window().isMinimized():
      self.control[:] = bytes(live.CONTROL.size)
      if self.car:
        self._clear(self.WAIT)
      return
    version, frame, handle, w, h, flags, revision, build, *fields = live.FRAME.unpack(self.frame[:])
    car, skin, track, error = (f.split(b'\0', 1)[0] for f in fields)
    if self.car and (version != live.VERSION or car != self.car or now - self.since > (6 if self.pending else 1.5)):
      self._clear(self.WAIT)
    v = self.editor.view
    mode = live.RENDER | (live.ORBIT if self.orbit.isChecked() else 0) | (live.SNAPSHOT if self.token else 0)
    packet = live.CONTROL.pack(int(now*1000) % 2147483647, mode, *v._camera()[1],
                               *v.target, v.fov, self.token, self.car, self.ack)
    self.control[4:] = packet[4:]
    self.control[:4] = packet[:4]  # Publish the heartbeat last.
    if version != live.VERSION or not handle:
      message = ('Update AC SDK Live and restart the session.' if version and version != live.VERSION else
                 error.decode(errors='replace') or self.WAIT)
      if message != self.message or self.car:
        self._clear(message)
      return
    if frame == self.last:
      return
    self.last, self.since, self.car = frame, now, car
    active = bool(flags & live.SNAPSHOT)
    if self.pending and revision == self.token:
      if active:
        self.pending = False
        self.send.setText('Update SDK model')
        self._buttons()
      elif error or now - self.requested > 20:
        self.editor.statusBar().showMessage(error.decode(errors='replace') or 'CSP load timed out.', 12000)
        self.reset_model()
    label = ('SDK snapshot' if active else 'Game car · session skin ' + skin.decode(errors='replace'))
    if self.pending or self.export or active != bool(self.token):
      label = 'Switching model…'
    detail = f'{label}  ·  {car.decode(errors="replace")}  /  {track.decode(errors="replace")}  ·  CSP {build}  ·  {w}×{h}'
    self.status.setText(error.decode(errors='replace') or detail)
    self.status.setToolTip(detail)
    if self.job:
      return
    if not (1 <= w <= 16384 and 1 <= h <= 16384 and 4*w*h <= live.MAX_BYTES):
      self._failed_reader('Unsupported frame dimensions.')
      return
    try:
      if self.source != (handle, w, h):
        if self.reader:
          self.reader.close()
        self.reader = Reader(self.exe, w*h*4)
        self.source = (handle, w, h)
      self.job = _Job(self.reader.read, handle, w, h)
      self.job.signals.result.connect(self._received)
      self.job.signals.error.connect(self._failed)
      QtCore.QThreadPool.globalInstance().start(self.job)
    except OSError as err:
      self._failed_reader(str(err))

  def _failed_reader(self, message):
    self._clear(message)
    self.control[:] = bytes(live.CONTROL.size)
    self.retry = time.monotonic() + 3

  def shutdown(self):
    self.closed = True
    self.timer.stop()
    if self.control:
      self.control[:] = bytes(live.CONTROL.size)
      self.control.close()
      self.control = None
    if self.frame:
      self.frame.close()
      self.frame = None
    self._clear(self.WAIT)
    if self.lock.isAttached():
      self.lock.detach()
