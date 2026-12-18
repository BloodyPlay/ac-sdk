import numpy as np
from acsdk import kn5


def test_pit_space(model, tmp_path):
  from acsdk import circuit
  mesh = model.root.children[0]
  mesh.vertices['pos'] = [[9, 2, -1], [10, 2, 1], [11, 2, -1]]
  pit = np.eye(4)
  pit[3, :3] = [10, 2.5, 0]
  model.root.children.append(kn5.Node(kn5.NODE, 'AC_PIT_0', matrix=pit))
  path = tmp_path / 'test.kn5'
  kn5.write(model, str(path))
  scene = circuit.load(path)
  assert len(scene.parts) == 1
  assert np.allclose(scene.parts[0][0][:, :3], [[-1, 0, -1], [0, 0, 1], [1, 0, -1]])
  assert scene.parts[0][2] == 'road.dds'


def test_track_and_icon(model, tmp_path, monkeypatch):
  import os
  import sys
  import pytest
  if sys.platform.startswith('linux') and not (os.getenv('DISPLAY') or os.getenv('WAYLAND_DISPLAY')):
    pytest.skip('Requires a display')
  pytest.importorskip('PySide6')
  pytest.importorskip('OpenGL')
  from acsdk import viewer, circuit
  from acsdk.ui.editor import configure_opengl, QtCore, QtWidgets, Qt, Editor
  if not QtWidgets.QApplication.instance():
    configure_opengl()
  app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
  # Tracks are only drawn in the sky environment. Isolate this GL fixture
  # from the renderer selected in the actual desktop editor.
  prefs = QtCore.QSettings(str(tmp_path/'prefs.ini'), QtCore.QSettings.IniFormat)
  prefs.setValue('preview_environment', 'Sky')
  prefs.setValue('renderer_chosen', True)
  monkeypatch.setattr(QtCore, 'QSettings', lambda *args: prefs)
  editor = Editor()
  assert not editor.windowIcon().pixmap(32, 32).isNull()
  v = editor.view
  editor.setAttribute(Qt.WA_DontShowOnScreen)
  path = tmp_path / 'track.kn5'
  model.root.name = 'AC_PIT_0'
  kn5.write(model, str(path))
  editor._set_model(model, str(path), 'kn5', set())
  editor.show()
  try:
    app.processEvents()
    if not v.isValid():
      pytest.skip('Requires OpenGL')
    assert not v.gl_error
    before = v.grabFramebuffer()
    v.set_circuit(circuit.load(path))
    after = v.grabFramebuffer()
    assert v._track and after != before
    assert v._track.cube
    v.use_circuit(False)
    assert v.grabFramebuffer() == before
    assert kn5.write(model) == path.read_bytes()
  finally:
    editor.hide()
    editor.deleteLater()
    app.processEvents()


def test_alpha_is_independent(monkeypatch):
  from io import BytesIO
  from PIL import Image
  import pytest
  pytest.importorskip('PySide6')
  pytest.importorskip('OpenGL')
  from acsdk import viewer
  monkeypatch.setattr(viewer, 'MAX_TEXTURE_SIZE', 2)
  b = BytesIO()
  Image.new('RGBA', (4, 4), (205, 107, 72, 1)).save(b, 'PNG')
  w, h, rgba = viewer.decode_texture(b.getvalue())
  assert (w, h) == (2, 2)
  assert rgba[:4] == bytes([205, 107, 72, 1])
