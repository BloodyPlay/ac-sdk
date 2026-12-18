import os
from pathlib import Path

import pytest

from acsdk import kn5,carfolder
from tests.test_effects import _qt_app


@pytest.fixture
def editor(tmp_path,model):
  app = _qt_app()
  from acsdk.ui.editor import Editor, QtCore as C
  e = Editor()
  e.autosave.folder = tmp_path/'Recovery'
  source = tmp_path/'car.kn5'
  kn5.write(model,str(source))
  e._set_model(model,str(source),'kn5',set())
  try:
    yield e
  finally:
    e._set_dirty(False)
    e.close()
    e.deleteLater()
    C.QThreadPool.globalInstance().waitForDone(10000)
    app.processEvents()
    app.sendPostedEvents(e,C.QEvent.DeferredDelete)


def finish(e):
  from PySide6 import QtCore as C
  assert C.QThreadPool.globalInstance().waitForDone(10000)
  C.QCoreApplication.processEvents()
  assert not e.autosave.pending


def interrupt(a):
  path = a.path
  assert path and path.is_file()
  a.lock.unlock()
  a.path = a.lock = a.saved = None
  return path


def test_snapshot_is_independent_and_recoverable(editor):
  e = editor
  a = e.autosave
  assert a.timer.isActive()
  a.capture()
  assert a.path is None
  e.model.materials[0].name='edited'
  e._record('rename')
  a.capture()
  e.model.materials[0].name='later'
  e._record('later')
  finish(e)
  assert not a.available() and e.dirty
  path = interrupt(a)
  e._set_dirty(False)
  assert a.available()[0][1] == path
  assert a.restore(path)
  assert e.dirty and e.model.materials[0].name=='edited'
  assert kn5.read(e.source).materials[0].name=='road'
  assert e.model.textures[0].data==kn5.read(e.source).textures[0].data
  e._set_dirty(False)
  assert not path.exists()


def test_snapshot_failure_and_stale_completion(editor,monkeypatch):
  from acsdk.ui import recovery
  e = editor
  a = e.autosave
  e._set_dirty()
  a.capture()
  finish(e)
  path = a.path
  old = path.read_bytes()
  with monkeypatch.context() as m:
    def fail(*args):
      raise OSError('disk full')
    m.setattr(recovery.kn5,'write_stream',fail)
    a.capture(manual=True)
    finish(e)
    assert path.read_bytes()==old and 'disk full' in e.statusBar().currentMessage()
  a.capture(manual=True)
  e._set_dirty(False)
  finish(e)
  assert not path.exists() and not list(a.folder.glob('*.partial'))


def test_recover_imported_car(editor,tmp_path):
  e = editor
  source = tmp_path/'body.blend'
  source.write_bytes(b'original')
  e.car = carfolder.CarProject('demo',str(tmp_path),saved=True)
  e.fbx_options = ('Y',.01)
  e.material_options = dict(materials='classic',texture_dir='texture')
  e._set_model(e.model,str(source),'fbx',{'base.dds'})
  e._set_dirty()
  e.autosave.capture()
  finish(e)
  path = interrupt(e.autosave)
  e._set_dirty(False)
  e.fbx_options = (None,None)
  assert e.autosave.restore(path)
  assert e.source_kind=='fbx' and e.fbx_options==('Y',.01)
  assert e.car.saved and e.car.model_file=='demo.kn5'
  assert e.imported_textures=={'base.dds'} and e.material_options['texture_dir']=='texture'


def test_recover_external_change_to_new_copy(editor,monkeypatch,tmp_path):
  from PySide6.QtWidgets import QFileDialog
  e = editor
  e._set_dirty()
  e.autosave.capture()
  finish(e)
  path = interrupt(e.autosave)
  e._set_dirty(False)
  src = Path(e.source)
  src.write_bytes(b'updated')
  copy = tmp_path/'separate.kn5'
  monkeypatch.setattr(QFileDialog,'getSaveFileName',lambda *args:(str(copy),''))
  assert e.autosave.restore(path)
  assert os.path.samefile(e.source,copy) and src.read_bytes()==b'updated'
  assert path.exists() and not e.car


def test_external_change_during_save_prompt(editor,monkeypatch):
  from PySide6.QtWidgets import QFileDialog
  e = editor
  e._set_dirty()
  e.autosave.capture()
  finish(e)
  path = interrupt(e.autosave)
  def save_current():
    Path(e.source).write_bytes(b'current')
    return True
  monkeypatch.setattr(e,'_confirm_discard',save_current)
  monkeypatch.setattr(QFileDialog,'getSaveFileName',lambda *args:('',''))
  assert not e.autosave.restore(path)
  assert path.exists() and Path(e.source).read_bytes()==b'current'


def test_live_snapshot_protected_and_old_partial_removed(editor):
  from acsdk.ui.recovery import Autosave
  a = editor.autosave
  editor._set_dirty()
  a.capture()
  finish(editor)
  other = Autosave(editor)
  other.folder = a.folder
  partial = a.folder/(('c'*32)+'.partial')
  partial.write_bytes(b'partial')
  assert not other.available()
  assert not partial.exists() and a.path.is_file()
