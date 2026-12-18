"""Regression tests for large texture previews and renderer teardown."""
from io import BytesIO
import os
import struct
import sys
import threading
import time

from PIL import Image
import pytest

from acsdk import dds


@pytest.mark.parametrize('mode', ['RGB', 'RGBA'])
@pytest.mark.parametrize('order', ['red', 'blue'])
def test_raw_dds_matches_pillow(mode, order):
  image = Image.frombytes(mode, (5, 3), bytes(range(15 * len(mode))))
  stream = BytesIO()
  image.save(stream, 'DDS')
  data = bytearray(stream.getvalue())
  if order == 'red':
    struct.pack_into('<III', data, 92, 0xff, 0xff00, 0xff0000)
    data[128:] = image.tobytes()
  struct.pack_into('<I', data, 20, len(data) - 128)
  raw = bytes(data) + b'extra mip level'
  with dds.open_texture(raw) as fast, Image.open(BytesIO(raw)) as reference:
    assert fast.format == reference.format == 'DDS'
    assert fast.mode == reference.mode == mode
    assert fast.tobytes() == reference.tobytes() == image.tobytes()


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


def test_native_skips_gl_and_unrelated_skin_changes(editor, model, tmp_path, monkeypatch):
  from acsdk import viewer
  e = editor
  e._select_environment('Custom Showroom')
  with monkeypatch.context() as patch:
    patch.setattr(viewer, 'decode_inputs', lambda *args: pytest.fail('Unexpected GL decode'))
    e._set_model(model, str(tmp_path/'test.kn5'), 'kn5', set())
    e.skin_box.addItem('test', str(tmp_path))
    e.skin_box.setCurrentIndex(e.skin_box.count()-1)
    revision = e.view.skin_revision
    (tmp_path/'preview.jpg').write_bytes(b'preview')
    e._poll_skin()
    assert e.view.skin_revision == revision
    (tmp_path/'Road.DDS').write_bytes(model.textures[0].data)
    e._poll_skin()
    assert e.view.skin_revision == revision + 1
    assert not e.view.scene.decoded
  e._select_environment('Sky')
  assert e.view.scene.decoded['Road.DDS'][:2] == (4, 4)


def test_late_gl_result_and_thumbnail_cannot_replace_new_texture(editor, model, tmp_path, monkeypatch):
  from acsdk import viewer
  from PySide6.QtWidgets import QApplication
  e = editor
  original = viewer.decode_inputs
  started, release, finished = threading.Event(), threading.Event(), threading.Event()
  def blocked(inputs, cancelled=None):
    if cancelled is not None:
      started.set()
      release.wait(5)
      finished.set()
      return {'stale': None}, []
    return original(inputs)
  monkeypatch.setattr(viewer, 'decode_inputs', blocked)
  tex = model.textures[0]
  old = tex.data
  tex.data += bytes(600000)
  try:
    e._set_model(model, str(tmp_path/'test.kn5'), 'kn5', set())
    assert started.wait(2)
    tex.data = old
    e._fill_textures()
    e._refresh_textures()
    assert e.view.scene.decoded['Road.DDS'][:2] == (4, 4)
  finally:
    release.set()
  assert finished.wait(2)
  deadline = time.monotonic() + 3
  while (e._thumb_job or e._thumb_queue) and time.monotonic() < deadline:
    QApplication.processEvents()
    time.sleep(.002)
  QApplication.processEvents()
  assert 'stale' not in e.view.scene.decoded
  assert '4×4' in e.tex_list.item(0).text()
  assert not e.tex_list.item(0).icon().isNull()


def test_busy_pipe_teardown_runs_outside_gui(editor):
  from unittest.mock import Mock
  editor._select_environment('Custom Showroom')
  bridge = editor.view.custom_showroom
  proc = bridge.proc = Mock()
  bridge.busy = True
  owner = threading.get_ident()
  threads = []
  done = threading.Event()
  proc.wait.side_effect = lambda **kwargs: threads.append(threading.get_ident())
  proc.stdout.close.side_effect = done.set
  bridge.close()
  proc.kill.assert_called_once()
  assert done.wait(3)
  assert len(threads) == 1 and threads[0] != owner
