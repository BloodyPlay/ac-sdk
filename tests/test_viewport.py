"""Run with the editor dependencies and an OpenGL 3.3 desktop."""
import os
import sys

import numpy as np
import pytest

from acsdk import convert, kn5


@pytest.mark.skipif(sys.platform.startswith('linux') and not (
  os.getenv('DISPLAY') or os.getenv('WAYLAND_DISPLAY')), reason='Requires a desktop')
def test_viewport_material(tmp_path):
  pytest.importorskip('PySide6')
  pytest.importorskip('OpenGL')
  from PySide6.QtTest import QTest
  from acsdk.ui.editor import Editor, configure_opengl, QtWidgets, QtCore, Qt

  if not QtWidgets.QApplication.instance():
    configure_opengl()
  app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
  editor = Editor()
  editor.setAttribute(Qt.WA_DontShowOnScreen)
  editor.resize(1350, 880)
  editor.show()
  try:
    def triangle(name, z):
      pos = np.array([[-1, -1, z], [1, -1, z], [0, 1, z]], np.float32)
      return convert.make_mesh_node(name, pos, np.tile([0, 0, 1], (3, 1)),
                                    np.zeros((3, 2)), np.arange(3), 0)

    rear, front = triangle('rear', 0), triangle('front', .15)
    model = kn5.KN5(root=kn5.Node(kn5.NODE, 'root', children=[rear, front]),
                    materials=[kn5.Material('red'), kn5.Material('blue')])
    path = str(tmp_path / 'model.kn5')
    kn5.write(model, path)
    editor._set_model(model, path, 'kn5', set())
    view = editor.view
    view.yaw = view.pitch = 0
    view.use_textures = False
    app.processEvents()
    if not view.isValid():
      pytest.skip('OpenGL widget unavailable')
    view.grabFramebuffer()
    assert not view.gl_error
    center = view.rect().center()
    QTest.mouseClick(view, Qt.LeftButton, pos=center)
    assert view.selected == {1}
    assert editor.pick_bar.isVisible() and editor.pick_name.text() == 'front'
    assert editor.pick_material.currentText().startswith('red')
    editor.pick_material.setCurrentIndex(1)
    editor.pick_material.activated.emit(1)
    assert editor.tree.currentItem().text(1) == 'blue'
    assert editor.dirty and editor.save()
    assert [n.material for n, _, _ in kn5.read(path).meshes()] == [0, 1]
    editor._refresh_timer.stop()
    editor._rebuild_view()
    view.grabFramebuffer()
    view.set_visible(1, False)
    QTest.mouseClick(view, Qt.LeftButton, pos=center)
    assert view.selected == {0}
    QTest.mousePress(view, Qt.LeftButton, pos=center)
    QTest.mouseMove(view, QtCore.QPoint(3, 3))
    QTest.mouseRelease(view, Qt.LeftButton, pos=QtCore.QPoint(3, 3))
    assert view.selected == {0}
    QTest.mouseClick(view, Qt.LeftButton, pos=QtCore.QPoint(3, 3))
    assert not view.selected and not editor.pick_bar.isVisible()
  finally:
    editor.hide()
    editor.deleteLater()
    app.processEvents()
