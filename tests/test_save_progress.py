import os
import sys
import threading
import time
import pytest

from acsdk import kn5

pytestmark = pytest.mark.skipif(sys.platform.startswith('linux') and not (
  os.getenv('DISPLAY') or os.getenv('WAYLAND_DISPLAY')), reason='Requires a desktop')


@pytest.mark.parametrize('fail', [False, True])
def test_save_progress(tmp_path, model, monkeypatch, fail):
  pytest.importorskip('PySide6')
  pytest.importorskip('OpenGL')
  from acsdk.ui.editor import Editor, QtWidgets, QtCore, configure_opengl
  if not QtWidgets.QApplication.instance():
    configure_opengl()
  app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
  editor = Editor()
  source = tmp_path / 'test.kn5'
  kn5.write(model, source)
  editor._set_model(model, str(source), 'kn5', set())
  editor._set_dirty(True)
  write = kn5.write
  events, workers, errors = [], [], []
  def slow_write(*args, **kwargs):
    workers.append(threading.get_ident())
    time.sleep(.15)
    if fail:
      raise OSError('disk full')
    return write(*args, **kwargs)

  def tick():
    if editor._saving and editor._saving.isVisible():
      events.append(editor._saving.label.text())

  timer = QtCore.QTimer()
  timer.timeout.connect(tick)
  monkeypatch.setattr(kn5, 'write', slow_write)
  monkeypatch.setattr(editor, '_error', lambda *args: errors.append(args))
  try:
    timer.start(10)
    assert editor.save() is not fail
    assert workers and threading.get_ident() not in workers
    assert sum('KN5' in event for event in events) > 2
    assert editor.dirty == fail and bool(errors) == fail
    assert editor._saving is None and editor._poll_timer.isActive()
  finally:
    timer.stop()
    editor.deleteLater()
    app.processEvents()
