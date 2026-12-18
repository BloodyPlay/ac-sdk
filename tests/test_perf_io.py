"""Atomic streaming KN5 saves and background validation on the edit timer."""
from io import BytesIO
import os
import pathlib
import stat
import sys
import threading
import time

import pytest

from acsdk import kn5


# KN5 writing ----------------------------------------------------------------

def _siblings(path):
  return sorted(p.name for p in path.parent.iterdir())


def test_in_memory_and_filelike_unchanged(model):
  data = kn5.write(model)
  assert isinstance(data, bytes) and data.startswith(kn5.MAGIC)
  fp = BytesIO()
  assert kn5.write(model, fp) is None
  assert fp.getvalue() == data
  assert kn5.write(kn5.read(data)) == data


def test_filelike_untouched_on_failure(model):
  model.root = None
  fp = BytesIO()
  with pytest.raises(kn5.KN5Error):
    kn5.write(model, fp)
  assert fp.getvalue() == b''


@pytest.mark.parametrize('kind', [str, pathlib.Path])
def test_path_write_matches_bytes(model, tmp_path, kind):
  target = tmp_path/'car.kn5'
  assert kn5.write(model, kind(target)) is None
  assert target.read_bytes() == kn5.write(model)
  assert _siblings(target) == ['car.kn5']


def test_replaces_existing_file_atomically(model, tmp_path):
  target = tmp_path/'car.kn5'
  target.write_bytes(b'old contents')
  kn5.write(model, target)
  assert target.read_bytes() == kn5.write(model)
  assert _siblings(target) == ['car.kn5']


def test_streams_to_unique_sibling_temp(model, tmp_path, monkeypatch):
  target = tmp_path/'car.kn5'
  target.write_bytes(b'old')
  seen = []
  original = kn5.write_stream

  def spy(k, fp):
    original(k, fp)
    seen.append((target.read_bytes(), [n for n in _siblings(target) if n != 'car.kn5']))
  monkeypatch.setattr(kn5, 'write_stream', spy)
  kn5.write(model, target)
  kn5.write(model, target)
  # The target keeps its old contents while the model streams to a temp.
  assert seen[0][0] == b'old'
  temps = [t for _, ts in seen for t in ts]
  assert len(temps) == 2 and len(set(temps)) == 2
  assert all(t.startswith('.car.kn5.') and t.endswith('.tmp') for t in temps)
  assert target.read_bytes() == kn5.write(model)
  assert _siblings(target) == ['car.kn5']


@pytest.mark.parametrize('existing', [True, False])
def test_failure_keeps_original_and_cleans_temp(model, tmp_path, monkeypatch, existing):
  target = tmp_path/'car.kn5'
  if existing:
    target.write_bytes(b'original')
  original = kn5._write_node

  def broken(w, n):
    if n.kind == kn5.MESH:      # fails after the header and root were streamed
      raise OSError('disk full')
    original(w, n)
  monkeypatch.setattr(kn5, '_write_node', broken)
  with pytest.raises(OSError, match='disk full'):
    kn5.write(model, target)
  if existing:
    assert target.read_bytes() == b'original'
    assert _siblings(target) == ['car.kn5']
  else:
    assert _siblings(target) == []


def test_replace_failure_cleans_temp(model, tmp_path, monkeypatch):
  target = tmp_path/'car.kn5'
  target.write_bytes(b'original')

  def refuse(src, dst):
    raise PermissionError('locked')
  monkeypatch.setattr(kn5.os, 'replace', refuse)
  with pytest.raises(PermissionError):
    kn5.write(model, target)
  assert target.read_bytes() == b'original'
  assert _siblings(target) == ['car.kn5']


@pytest.mark.skipif(sys.platform == 'win32', reason='POSIX permission bits')
@pytest.mark.parametrize('mode', [0o600, 0o640, 0o755])
def test_preserves_permission_bits(model, tmp_path, mode):
  target = tmp_path/'car.kn5'
  target.write_bytes(b'old')
  os.chmod(target, mode)
  kn5.write(model, target)
  assert stat.S_IMODE(os.stat(target).st_mode) == mode


@pytest.mark.skipif(sys.platform == 'win32', reason='POSIX umask')
def test_new_file_respects_umask(model, tmp_path):
  old = os.umask(0o027)
  try:
    kn5.write(model, tmp_path/'new.kn5')
  finally:
    os.umask(old)
  assert stat.S_IMODE(os.stat(tmp_path/'new.kn5').st_mode) == 0o640


@pytest.mark.skipif(sys.platform != 'win32', reason='Windows read-only attribute')
def test_read_only_target_fails_cleanly(model, tmp_path):
  target = tmp_path/'car.kn5'
  target.write_bytes(b'original')
  os.chmod(target, stat.S_IREAD)
  try:
    with pytest.raises(PermissionError):
      kn5.write(model, target)
    assert target.read_bytes() == b'original'
    assert _siblings(target) == ['car.kn5']
  finally:
    os.chmod(target, stat.S_IREAD | stat.S_IWRITE)


def test_writes_through_symlink(model, tmp_path):
  real = tmp_path/'real.kn5'
  real.write_bytes(b'old')
  link = tmp_path/'link.kn5'
  try:
    link.symlink_to(real)
  except (OSError, NotImplementedError):
    pytest.skip('Symlinks unavailable')
  kn5.write(model, link)
  assert link.is_symlink()
  assert real.read_bytes() == kn5.write(model)


def test_read_path_streams_large_textures(tmp_path, model):
  import tracemalloc
  path = tmp_path / 'large.kn5'
  model.textures[0].data = b'x' * (4 << 20)
  kn5.write(model, path)
  started = not tracemalloc.is_tracing()
  if started:
    tracemalloc.start()
  try:
    memory = tracemalloc.get_traced_memory()[0]
    restored = kn5.read(path)
    if started:
      # No second full-size copy while constructing Texture objects.
      assert tracemalloc.get_traced_memory()[1] - memory < 6 << 20
  finally:
    if started:
      tracemalloc.stop()
  assert kn5.write(restored) == path.read_bytes()
  path.unlink()  # No lingering Windows file handles.
  restored.root.children[0].vertices['pos'] += 1
  assert isinstance(restored.textures[0].data, bytes)


def test_stream_rewinds_after_empty_slots(tmp_path, model):
  model.empty_texture_slots = (0,)
  path = tmp_path / 'slots.kn5'
  kn5.write(model, path)
  assert kn5.write(kn5.read(path)) == path.read_bytes()
  path.write_bytes(path.read_bytes()[:-2])
  with pytest.raises(kn5.KN5Error):
    kn5.read(path)


# Background validation ------------------------------------------------------

@pytest.fixture
def editor(tmp_path, monkeypatch):
  if sys.platform.startswith('linux') and not (os.getenv('DISPLAY') or os.getenv('WAYLAND_DISPLAY')):
    pytest.skip('Requires a display')
  pytest.importorskip('PySide6')
  pytest.importorskip('OpenGL')
  from acsdk.ui.editor import configure_opengl, Editor, QtCore, QtWidgets
  if not QtWidgets.QApplication.instance():
    configure_opengl()
  app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
  prefs = QtCore.QSettings(str(tmp_path/'prefs.ini'), QtCore.QSettings.IniFormat)
  prefs.setValue('renderer_chosen', True)
  prefs.setValue('drift_preview', False)
  monkeypatch.setattr(QtCore, 'QSettings', lambda *args: prefs)
  e = Editor()
  yield e
  e.close()
  e.deleteLater()
  app.processEvents()


class Gate:
  """Replaces run_validation: blocks worker calls until released."""
  def __init__(self):
    self.main = threading.get_ident()
    self.calls = []           # (thread ident, snapshot)
    self.started = threading.Event()
    self.release = threading.Event()
    self.lock = threading.Lock()

  def __call__(self, model):
    with self.lock:
      n = len(self.calls)
      self.calls.append((threading.get_ident(), model))
    if threading.get_ident() == self.main:
      return [('warning', 'sync', 'main')]
    self.started.set()
    assert self.release.wait(5)
    return [('warning', f'async {n}', 'worker')]

  def worker_calls(self):
    return [m for t, m in self.calls if t != self.main]


def _messages(e):
  return [e.issues.topLevelItem(i).text(1) for i in range(e.issues.topLevelItemCount())]


def _settle(e, timeout=5):
  from PySide6.QtWidgets import QApplication
  deadline = time.monotonic() + timeout
  while (e._validation_job or e._validation_pending) and time.monotonic() < deadline:
    QApplication.processEvents()
    time.sleep(.002)
  QApplication.processEvents()
  assert not e._validation_job and not e._validation_pending


@pytest.fixture
def gate(monkeypatch):
  from acsdk.ui import editor as module
  g = Gate()
  monkeypatch.setattr(module, 'run_validation', g)
  yield g
  g.release.set()


def _load(e, model, tmp_path):
  e._set_model(model, str(tmp_path/'test.kn5'), 'kn5', set())


def test_timer_validates_snapshot_off_gui_thread(editor, gate, model, tmp_path):
  e = editor
  _load(e, model, tmp_path)
  assert 'sync' in _messages(e)       # loading stays synchronous
  from PySide6.QtWidgets import QApplication
  e._issues_timer.start(0)
  deadline = time.monotonic() + 3
  while not gate.started.is_set() and time.monotonic() < deadline:
    QApplication.processEvents()
    time.sleep(.002)
  assert gate.started.is_set()
  assert 'sync' in _messages(e)       # the GUI thread did not wait for it
  snap = gate.worker_calls()[0]
  assert snap is not model
  # Metadata is private, heavy data is shared.
  assert snap.materials[0] is not model.materials[0]
  assert snap.materials[0].samplers[0] is not model.materials[0].samplers[0]
  assert snap.textures[0] is not model.textures[0]
  assert snap.textures[0].data is model.textures[0].data
  mesh, live = snap.root.children[0], model.root.children[0]
  assert mesh is not live and snap.root.children is not model.root.children
  assert mesh.vertices is live.vertices and mesh.indices is live.indices
  model.materials[0].name = 'renamed'
  model.materials[0].samplers[0].texture = 'other.dds'
  assert snap.materials[0].name == 'road'
  assert snap.materials[0].samplers[0].texture == 'Road.DDS'
  gate.release.set()
  _settle(e)
  assert 'async 1' in _messages(e) and 'sync' not in _messages(e)


def test_newer_timer_discards_stale_result_without_backlog(editor, gate, model, tmp_path):
  e = editor
  _load(e, model, tmp_path)
  e._start_validation()
  assert gate.started.wait(2)
  for _ in range(5):
    e._start_validation()
  gate.release.set()
  _settle(e)
  assert len(gate.worker_calls()) == 2   # running job + one latest request
  assert 'async 2' in _messages(e) and 'async 1' not in _messages(e)


@pytest.mark.parametrize('event', ['model', 'sync', 'save', 'close'])
def test_running_result_discarded(editor, gate, model, tmp_path, event):
  e = editor
  _load(e, model, tmp_path)
  e._start_validation()
  assert gate.started.wait(2)
  e._start_validation()                  # queued request must go too
  if event == 'model':
    other = kn5.read(kn5.write(model))
    _load(e, other, tmp_path)
  elif event == 'sync':
    e._refresh_issues()
  elif event == 'save':
    e._with_save_progress('x', lambda: None)
  else:
    e._issues_timer.start()
    e.dirty = False
    e.close()
    assert not e._issues_timer.isActive()
  before = _messages(e)
  gate.release.set()
  _settle(e)
  assert len(gate.worker_calls()) == 1
  assert _messages(e) == before
  assert not any(m.startswith('async') for m in _messages(e))


def test_result_for_replaced_model_object_is_discarded(editor, gate, model, tmp_path):
  e = editor
  _load(e, model, tmp_path)
  e._start_validation()
  assert gate.started.wait(2)
  e.model = kn5.read(kn5.write(model))   # e.g. export repairs swap the document
  gate.release.set()
  _settle(e)
  assert not any(m.startswith('async') for m in _messages(e))


def test_no_validation_while_saving(editor, gate, model, tmp_path):
  e = editor
  _load(e, model, tmp_path)
  e._saving = object()
  try:
    e._start_validation()
  finally:
    e._saving = None
  assert not e._validation_job and not gate.worker_calls()


def test_validation_slots_are_registered(editor):
  meta = editor.metaObject()
  names = {bytes(meta.method(i).name()).decode() for i in range(meta.methodCount())}
  assert {'_start_validation', '_validation_ready', '_validation_error'} <= names


def test_heavy_import_checks_normals_off_gui_thread(editor, model, tmp_path, monkeypatch):
  from acsdk import orient
  calls = []
  monkeypatch.setattr(orient, 'fix_inside_out',
                      lambda *args, **kwargs: calls.append(threading.get_ident()))
  editor.a_auto_orient.setChecked(True)
  model.textures[0].data += bytes(16 << 20)
  editor._import_model(model, str(tmp_path/'heavy.kn5'), 'kn5', set())
  assert editor.model is model and not editor._saving
  assert len(calls)==1 and calls[0]!=threading.get_ident()
