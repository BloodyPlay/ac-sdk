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
    # Reopen an already-current material after returning to the mesh.
    for _ in range(2):
      QTest.mouseClick(editor.node_panel.mat_btn, Qt.LeftButton)
      assert editor.props.currentWidget() is editor.mat_panel
      assert editor.mat_panel.material is model.materials[0]
      QTest.mouseClick(view, Qt.LeftButton, pos=center)
    view.set_visible(1, True)
    QTest.mouseClick(view, Qt.LeftButton, Qt.ControlModifier, center)
    assert view.selected == {0, 1}
    assert editor.pick_material.currentIndex() == -1
    assert editor.multi_material.currentIndex() == -1
    assert not editor.multi_edit.isEnabled()
    QTest.mouseClick(view, Qt.LeftButton, Qt.ControlModifier, center)
    assert view.selected == {0}
    QTest.mouseClick(view, Qt.LeftButton, Qt.ControlModifier, center)
    editor.pick_material.setCurrentIndex(1)
    editor.pick_material.activated.emit(1)
    assert editor.multi_material.currentIndex() == 1
    assert editor.multi_edit.isEnabled()
    assert view.selected == {0, 1}
    assert all(it.text(1) == 'blue' for it in editor.tree.selectedItems())
    assert editor.save()
    assert [n.material for n, _, _ in kn5.read(path).meshes()] == [1, 1]
    editor.multi_material.setCurrentIndex(0)
    editor.multi_material.activated.emit(0)
    assert editor.pick_material.currentIndex() == 0
    assert rear.material == front.material == 0
    QTest.mouseClick(view, Qt.LeftButton, Qt.ControlModifier, center)
    assert view.selected == {0}
    QTest.mousePress(view, Qt.LeftButton, pos=center)
    QTest.mouseMove(view, QtCore.QPoint(3, 3))
    QTest.mouseRelease(view, Qt.LeftButton, pos=QtCore.QPoint(3, 3))
    assert view.selected == {0}
    QTest.mouseClick(view, Qt.LeftButton, pos=QtCore.QPoint(3, 3))
    assert not view.selected and not editor.pick_bar.isVisible()

    # A live edit affects the framebuffer before committing any KN5 changes.
    mat = model.materials[0]
    mat.set_prop('ksAmbient', 0.1)
    mat.set_prop('ksDiffuse', 0)
    mat.set_prop('ksSpecular', 0)
    editor._open_material(0)
    editor._refresh_timer.stop()
    editor._rebuild_view()
    view.yaw = view.pitch = 0
    view.shadows = False
    assert not view.selected
    table = editor.mat_panel.props
    def pixel():
      image = view.grabFramebuffer()
      return image.pixelColor(image.rect().center())

    def type_value(row, col, text):
      item = table.item(row, col)
      table.setCurrentItem(item)
      center = table.visualItemRect(item).center()
      QTest.mouseClick(table.viewport(), Qt.LeftButton, pos=center)
      QTest.mouseDClick(table.viewport(), Qt.LeftButton, pos=center)
      assert table.state() == QtWidgets.QAbstractItemView.State.EditingState
      app.processEvents()
      line = table.viewport().findChild(QtWidgets.QLineEdit)
      line.selectAll()
      QTest.keyClicks(line, text)
      return line

    original = pixel()
    scene = view.scene
    # Dragging updates the rendered pixels before release and Shift changes
    # sensitivity mid-drag without changing the starting value.
    from PySide6.QtGui import QMouseEvent
    cell = table.visualItemRect(table.item(0, 1)).center()

    def move_slider(dx, modifiers=Qt.NoModifier):
      point = QtCore.QPointF(cell + QtCore.QPoint(dx, 0))
      move = QMouseEvent(QtCore.QEvent.MouseMove, point, point, Qt.NoButton,
                         Qt.LeftButton, modifiers)
      app.sendEvent(table.viewport(), move)

    QTest.mousePress(table.viewport(), Qt.LeftButton, pos=cell)
    move_slider(20)
    first = view._preview.prop('ksAmbient').a
    assert pixel().red() > original.red()
    assert mat.prop('ksAmbient').a == 0.1
    move_slider(40, Qt.ShiftModifier)
    fine = view._preview.prop('ksAmbient').a
    assert fine - first == pytest.approx((first - .1) / 10, abs=1e-5)
    QTest.keyClick(table, Qt.Key_Escape)
    QTest.mouseRelease(table.viewport(), Qt.LeftButton, pos=cell)
    assert pixel() == original
    QTest.mousePress(table.viewport(), Qt.LeftButton, pos=cell)
    move_slider(20)
    QTest.mouseRelease(table.viewport(), Qt.LeftButton, pos=cell + QtCore.QPoint(20, 0))
    assert mat.prop('ksAmbient').a == first
    assert view._preview is None
    table.item(0, 1).setText('0.1')
    assert pixel() == original
    line = type_value(0, 1, '4')
    assert pixel().red() > original.red()
    assert mat.prop('ksAmbient').a == 0.1
    QTest.keyClick(line, Qt.Key_Escape)
    QTest.qWait(20)
    assert pixel() == original
    line = type_value(0, 1, '1,5')
    QTest.keyClick(line, Qt.Key_Return)
    QTest.qWait(20)
    assert mat.prop('ksAmbient').a == 1.5
    assert pixel().red() > original.red()
    assert view.scene is scene

    mat.set_prop('ksEmissive', 0)
    editor._open_material(0)
    line = type_value(3, 2, '0, 0, 8')
    assert pixel().blue() > pixel().red()
    QTest.keyClick(line, Qt.Key_Escape)
    QTest.qWait(20)
    assert mat.prop('ksEmissive').c == (0, 0, 0)

    # Exercise the actual modal picker, including live preview and Cancel.
    from PySide6.QtGui import QColor
    view.use_textures = True
    previews = []

    def choose(accept):
      def update_dialog():
        dialog = app.activeModalWidget()
        dialog.setCurrentColor(QColor('#10de12'))
        previews.append(pixel())
        dialog.accept() if accept else dialog.reject()
      QtCore.QTimer.singleShot(0, update_dialog)
      editor.mat_panel.colour.click()

    choose(False)
    assert previews[0].green() > previews[0].red()
    assert not mat.texture('txDiffuse') and view._colour is None
    choose(True)
    assert mat.texture('txDiffuse') and editor.tex_list.count() == 1
    assert pixel().green() > pixel().red()
    assert view.scene is scene

    from PIL import Image
    skin = tmp_path / 'skin'
    skin.mkdir()
    mat.set_texture('txDiffuse', 'paint.png')
    editor._open_material(0)
    assert not editor.mat_panel.colour.isEnabled()
    view.use_textures = True
    Image.new('RGB', (4, 4), 'red').save(skin / 'paint.png')
    editor.skin_box.addItem('test', str(skin))
    editor.skin_box.setCurrentIndex(editor.skin_box.count() - 1)
    scene = view.scene
    assert pixel().red() > pixel().blue()
    assert editor.mat_panel.colour.text() == "Skin texture"
    Image.new('RGB', (8, 8), 'blue').save(skin / 'paint.png')
    QTest.qWait(550)
    assert pixel().blue() > pixel().red()
    assert view.scene is scene
  finally:
    editor.hide()
    editor.deleteLater()
    app.processEvents()


@pytest.mark.skipif(sys.platform.startswith('linux') and not (
  os.getenv('DISPLAY') or os.getenv('WAYLAND_DISPLAY')), reason='Requires a desktop')
def test_glass_over_opaque_insert(model):
  """A solid lamp insert in an alpha material must not obscure a nearer lens."""
  import copy
  pytest.importorskip('PySide6')
  pytest.importorskip('OpenGL')
  from acsdk.ui.editor import configure_opengl, QtWidgets, Qt
  from acsdk import viewer
  if not QtWidgets.QApplication.instance():
    configure_opengl()
  app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
  view = viewer.ModelView()
  view.setAttribute(Qt.WA_DontShowOnScreen)
  view.resize(180, 180)
  view.yaw = view.pitch = 0
  view.ground = False
  view.shadows = False
  view.game_shading = False
  model.materials.append(copy.deepcopy(model.materials[0]))
  parts = []
  for i, z in enumerate((.1, 0.)):
    mat = model.materials[i]
    mat.blend = kn5.BLEND_ALPHA
    mat.set_texture('txDiffuse', str(i))
    pos = np.array([[-1,-1,z],[1,-1,z],[0,1,z]], np.float32)
    parts.append(convert.make_mesh_node(str(i), pos, np.tile([0,0,1], (3,1)),
                                        np.zeros((3,2)), np.arange(3), i))
  try:
    colors = []
    for order in (parts, parts[::-1]):
      model.root.children = order
      scene = viewer.build_from_model(model)
      scene.decoded.update({'0': (1,1,bytes([255,0,0,128])), '1': (1,1,bytes([0,0,255,255]))})
      view.set_scene(scene)
      view.show()
      app.processEvents()
      if not view.isValid():
        pytest.skip('OpenGL widget unavailable')
      image = view.grabFramebuffer()
      assert not view.gl_error
      colors.append(image.pixelColor(image.width()//2, image.height()//2).getRgb())
    assert colors[0] == colors[1]
    assert min(colors[0][0], colors[0][2]) > 25
  finally:
    view.hide()
    view.deleteLater()
    app.processEvents()


def test_kn5_passes_keep_file_order_and_split_shared_material(model):
  import copy
  from types import SimpleNamespace
  pytest.importorskip('PySide6')
  from acsdk import viewer
  original = model.root.children[0]
  model.materials.append(copy.deepcopy(model.materials[0]))
  model.root.children = [copy.deepcopy(original) for _ in range(4)]
  for i,node in enumerate(model.root.children):
    node.material = i % 2
    node.transparent = i != 0
  scene = viewer.build_from_model(model)
  view = SimpleNamespace(scene=scene, visible=[True]*4, selected=set(), lamps={},
                         _gl_batches=[SimpleNamespace(src=b) for b in scene.batches])
  viewer.ModelView._rebuild_ranges(view)
  assert [i for i,_,_ in view._transparent_draws] == [1,2,3]
  assert view._gl_batches[0].opaque_ranges == [[0,3,False,None]]
  assert not view._gl_batches[1].opaque_ranges
  view.visible[2] = False
  viewer.ModelView._rebuild_ranges(view)
  assert [i for i,_,_ in view._transparent_draws] == [1,3]


@pytest.mark.skipif(sys.platform.startswith('linux') and not (
  os.getenv('DISPLAY') or os.getenv('WAYLAND_DISPLAY')), reason='Requires a desktop')
def test_glass_transmission():
  """Read actual pixel contrast of an emissive insert through a single cover."""
  pytest.importorskip('PySide6')
  pytest.importorskip('OpenGL')
  from acsdk.ui.editor import configure_opengl, QtWidgets, Qt
  from acsdk import viewer
  if not QtWidgets.QApplication.instance():
    configure_opengl()
  app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
  view = viewer.ModelView()
  view.setAttribute(Qt.WA_DontShowOnScreen)
  view.resize(180, 180)
  view.ground = view.shadows = False
  view.game_shading = True
  lens = kn5.Material('cover', blend=kn5.BLEND_ALPHA)
  insert = kn5.Material('emitter')
  nodes = []
  for i, mat in enumerate((lens, insert)):
    mat.set_texture('txDiffuse', mat.name)
    for k in ('ksAmbient', 'ksDiffuse', 'ksSpecular'):
      mat.set_prop(k, 0)
    z = .1 if i == 0 else 0
    pos = np.array([[-1,-1,z],[1,-1,z],[0,1,z]], np.float32)
    node = convert.make_mesh_node(mat.name, pos, np.tile([0,0,1],(3,1)),
                                  np.zeros((3,2)), np.arange(3), i)
    node.transparent = i == 0
    nodes.append(node)
  lens.set_prop('fresnelC', .84)
  lens.set_prop('fresnelMaxLevel', .84)
  lens.set_prop('fresnelEXP', 3)
  model = kn5.KN5(root=kn5.Node(kn5.NODE, 'root', children=nodes), materials=[lens,insert])
  try:
    for shader in ('ksPerPixelSimpleRefl','ksPerPixelReflection'):
      lens.shader = shader
      scene = viewer.build_from_model(model)
      scene.decoded.update({'cover': (1,1,bytes([70,0,0,99])), 'emitter': (1,1,b'\xff'*4)})
      view.set_scene(scene)
      view.yaw = view.pitch = 0
      view.show()
      app.processEvents()
      if not view.isValid():
        pytest.skip('OpenGL widget unavailable')

      def contrast():
        pixels = []
        for red in (0., .6):
          view.set_lamps({'emitter':(red,0,0)})
          image = view.grabFramebuffer()
          assert not view.gl_error
          pixels.append(image.pixelColor(image.rect().center()).red())
        return pixels[1] - pixels[0]

      view.set_visible(0, False)
      bare = contrast()
      assert bare > 100
      view.set_visible(0, True)
      for additive, c, effective in ((0, .84, .84), (0, .06, .06), (.01, .84, 0)):
        lens.set_prop('isAdditive', additive)
        lens.set_prop('fresnelC', c)
        assert contrast() / bare == pytest.approx((1 - 99/255) * (1 - effective), abs=.02)
  finally:
    view.hide()
    view.deleteLater()
    app.processEvents()
