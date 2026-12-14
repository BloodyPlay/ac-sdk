import pytest

from acsdk import kn5, pbr, shaders


def _mat(shader='ksPerPixelMultiMap'):
  m = kn5.Material('m', shader=shader)
  shaders.apply_preset(m, shader)
  return m


@pytest.mark.parametrize('r', [0.0, 0.25, 0.5, 0.8, 1.0])
def test_roughness_round_trip(r):
  m = _mat()
  pbr.write(m, 'roughness', r)
  assert pbr.read(m)['roughness'] == pytest.approx(r, abs=1e-3)
  assert m.prop('sunSpecularEXP').a == pytest.approx(4 * m.prop('ksSpecularEXP').a, rel=1e-4)


def test_roughness_ends():
  m = _mat()
  pbr.write(m, 'roughness', 0)
  assert m.prop('ksSpecularEXP').a == pytest.approx(400)
  pbr.write(m, 'roughness', 1)
  assert m.prop('ksSpecularEXP').a == pytest.approx(2)


def test_metallic_and_reflections():
  m = _mat()
  pbr.write(m, 'reflections', 0.8)
  pbr.write(m, 'metallic', 0.0)
  assert m.prop('fresnelC').a == pytest.approx(0.04)          # 5 % of 0.8
  pbr.write(m, 'metallic', 1.0)
  assert m.prop('fresnelC').a == pytest.approx(0.8)
  pbr.write(m, 'metallic', 0.5)
  pbr.write(m, 'reflections', 0.4)                             # keeps metallic
  v = pbr.read(m)
  assert v['reflections'] == pytest.approx(0.4)
  assert v['metallic'] == pytest.approx(0.5, abs=1e-4)


def test_brightness_keeps_ambient_ratio():
  m = _mat()
  m.set_prop('ksAmbient', 0.2)
  m.set_prop('ksDiffuse', 0.4)
  pbr.write(m, 'brightness', 0.8)
  assert m.prop('ksDiffuse').a == pytest.approx(0.8)
  assert m.prop('ksAmbient').a == pytest.approx(0.4)


def test_shader_without_reflections():
  m = _mat('ksPerPixel')
  v = pbr.read(m)
  assert v['metallic'] is None and v['reflections'] is None
  before = [(p.name, p.a) for p in m.properties]
  pbr.write(m, 'metallic', 1.0)
  assert [(p.name, p.a) for p in m.properties] == before


def test_every_preset_property_has_a_meaning():
  names = {n for p in shaders.PRESETS.values() for n, _d, _h in p['properties']}
  assert names - set(pbr.MEANINGS) == set()


def test_panel_simple_controls():
  pytest.importorskip('PySide6')
  from PySide6 import QtWidgets
  from acsdk.ui.panels import MaterialPanel
  app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
  m = _mat()
  model = kn5.KN5(materials=[m], root=kn5.Node(kn5.NODE, 'root'))
  panel = MaterialPanel()
  kinds = []
  panel.changed.connect(kinds.append)
  panel.show_material(m, model)
  assert panel.props.item(0, 3).text() == 'Brightness in shade'
  row = panel.simple['roughness']
  row.spin.setValue(50)                      # %
  assert m.prop('ksSpecularEXP').a == pytest.approx(2 * 200 ** 0.5, rel=1e-3)
  names = [panel.props.item(r, 0).text() for r in range(panel.props.rowCount())]
  shown = panel.props.item(names.index('ksSpecularEXP'), 1).text()
  assert float(shown) == pytest.approx(28.284, rel=1e-3)
  assert kinds and kinds[-1] == 'values'
  plain = _mat('ksPerPixel')
  model.materials.append(plain)
  panel.show_material(plain, model)
  assert not panel.simple['metallic'].isEnabled()
  assert panel.simple['roughness'].isEnabled()
  panel.deleteLater()
  app.processEvents()


def test_search_combo_popup():
  pytest.importorskip('PySide6')
  from PySide6 import QtCore, QtGui, QtWidgets
  from PySide6.QtCore import Qt
  from acsdk.ui.panels import SearchCombo
  app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
  combo = SearchCombo()
  combo.addItems(['CarPaint  (ksPerPixelMultiMap)', 'Glass Windshield  (ksPerPixelSimpleRefl)',
                  'Glass Windshield Texture  (ksPerPixelSimpleRefl)', 'Chrome  (ksPerPixelReflection)'])
  combo.setCurrentIndex(0)
  picked = []
  combo.activated.connect(picked.append)
  combo.show()
  combo.showPopup()
  popup = combo._popup
  assert popup.isVisible() and popup.search.text() == ''
  assert popup.proxy.rowCount() == 4
  popup.search.setText('TEXTURE')                    # any case, mid-name
  assert popup.proxy.rowCount() == 1
  popup.search.setText('glass')
  assert popup.proxy.rowCount() == 2
  QtWidgets.QApplication.sendEvent(popup.search, QtGui.QKeyEvent(
    QtCore.QEvent.KeyPress, Qt.Key_Down, Qt.NoModifier))
  QtWidgets.QApplication.sendEvent(popup.search, QtGui.QKeyEvent(
    QtCore.QEvent.KeyPress, Qt.Key_Return, Qt.NoModifier))
  assert combo.currentIndex() == 2 and picked == [2]
  assert not popup.isVisible()
  # typing on the closed box opens the search with that text
  QtWidgets.QApplication.sendEvent(combo, QtGui.QKeyEvent(
    QtCore.QEvent.KeyPress, Qt.Key_C, Qt.NoModifier, 'c'))
  assert combo._popup.isVisible() and combo._popup.search.text() == 'c'
  combo._popup.search.setText('nothing like this')
  assert combo._popup.proxy.rowCount() == 0 and not combo._popup.empty.isHidden()
  combo._popup.close()
  combo.deleteLater()
  app.processEvents()
