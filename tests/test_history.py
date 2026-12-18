import os
import sys

import pytest

from acsdk import kn5

pytestmark = pytest.mark.skipif(sys.platform.startswith('linux') and not (
  os.getenv('DISPLAY') or os.getenv('WAYLAND_DISPLAY')), reason='Requires a desktop')


@pytest.fixture
def editor(model, tmp_path):
  pytest.importorskip('PySide6')
  pytest.importorskip('OpenGL')
  from acsdk.ui.editor import Editor, QtWidgets, configure_opengl
  if not QtWidgets.QApplication.instance():
    configure_opengl()
  app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
  window = Editor()
  source = str(tmp_path / 'test.kn5')
  kn5.write(model, source)
  window._set_model(model, source, 'kn5', set())
  yield window
  window.hide()
  window.deleteLater()
  app.processEvents()


def test_material_history(editor, model):
  e = editor
  e.mat_list.setCurrentRow(0)
  mesh = model.root.children[0]
  vertices = mesh.vertices
  p = e.mat_panel
  p.name.setText('Paint')
  p.name.editingFinished.emit()
  assert e.dirty and e.a_undo.isEnabled()
  assert e.a_undo.shortcut().toString() == 'Ctrl+Z'
  assert e.a_redo.shortcut().toString() == 'Ctrl+Y'
  e.a_undo.trigger()
  assert not e.dirty and p.name.text() == 'road'
  e.a_redo.trigger()
  assert p.name.text() == 'Paint' and e.save()
  e.a_undo.trigger()
  assert e.dirty and p.name.text() == 'road'
  e.a_redo.trigger()
  assert not e.dirty and p.name.text() == 'Paint'
  e._dup_material()
  e.a_undo.trigger()
  assert len(model.materials) == 1
  e._new_material()
  assert not e.a_redo.isEnabled()
  assert mesh.vertices is vertices
  e._set_model(model, e.source, 'kn5', set())
  assert not e.a_undo.isEnabled() and not e.dirty


def test_properties_presets(editor,model):
  from acsdk import inspection
  editor._open_material(0)
  button = editor.material_presets
  actions = {a.text():a for a in button.menu().actions()}
  assert set(inspection.PRESETS) <= actions.keys()
  original = kn5.write(model)
  actions['Clear glass'].trigger()
  assert editor.mat_panel.material is model.materials[0]
  assert model.root.children[0].transparent
  assert model.materials[0].texture('txDiffuse') == 'Road.DDS'
  assert editor.undo_stack.count()==1
  editor.a_undo.trigger()
  assert kn5.write(model)==original
  editor._new_material()
  actions['Chrome'].trigger()
  assert model.materials[-1].shader=='ksPerPixelReflection'
  assert editor.mat_panel.material is model.materials[-1]
  editor.a_undo.trigger()
  editor.a_undo.trigger()
  assert kn5.write(model)==original


def test_hdri_panel_keeps_last_map(editor,tmp_path):
  import time
  from PySide6.QtWidgets import QApplication
  panel = editor.showroom.hdri
  source = tmp_path/'studio.hdr'
  source.write_bytes(b'#?RADIANCE\nFORMAT=32-bit_rle_rgbe\n\n-Y 2 +X 4\n'+bytes([128,64,32,129])*8)
  def load(path):
    panel.load(str(path))
    end = time.monotonic()+5
    while panel.job and time.monotonic()<end:
      QApplication.processEvents()
      time.sleep(.005)
    assert not panel.job
  load(source)
  panel.brightness.setValue(-10)
  panel.rotation.setValue(90)
  panel.reflections.setValue(120)
  panel.background.setChecked(False)
  req = {}
  panel.options(req)
  assert req['hdriYaw']==90 and req['hdriGain']==.5 and not req['hdriBackground']
  assert editor.showroom.reflections.value()==120
  panel.reported({'hdriRequest':req['hdri']})
  assert not panel.uploading and panel.recent.count()==1
  load(source)
  assert not panel.uploading and panel.recent.count()==1
  bad = tmp_path/'bad.hdr'
  bad.write_bytes(b'broken')
  load(bad)
  fallback = {}
  panel.options(fallback)
  assert fallback==req and 'failed' in panel.status.text()
  editor.native_lights.activated.emit(0)
  preset = {}
  panel.options(preset)
  assert not preset and not editor.dirty


def test_wheel_history(editor):
  from tests.test_carbase import _car_model
  from acsdk import carcheck
  model = _car_model()
  nodes = {n.name: n for n in model.root.children}
  tyre = nodes['WHEEL_LF'].children.pop()
  nodes['SUSP_LF'].children.append(tyre)
  editor._set_model(model, 'wheel.kn5', 'kn5', set())
  before = kn5.write(model)
  assert carcheck.prepare_wheels(model)
  editor._car_fixed()
  after = kn5.write(model)
  assert after != before
  editor.a_undo.trigger()
  assert kn5.write(model) == before
  editor.a_redo.trigger()
  assert kn5.write(model) == after


def test_shortcuts(editor, model):
  from PySide6.QtCore import Qt
  from PySide6.QtTest import QTest
  from PySide6.QtWidgets import QApplication
  editor.setAttribute(Qt.WA_DontShowOnScreen)
  editor.show()
  editor.activateWindow()
  QApplication.processEvents()
  editor._new_material()
  editor.mat_list.setFocus()
  QTest.keyClick(editor.mat_list, Qt.Key_Z, Qt.ControlModifier)
  assert len(model.materials) == 1
  QTest.keyClick(editor.mat_list, Qt.Key_Y, Qt.ControlModifier)
  assert len(model.materials) == 2


def test_opacity_save_and_undo(editor, model):
  from acsdk import convert
  mat = model.materials[0]
  mat.samplers.clear()
  convert.set_diffuse_colour(model, mat, (10, 20, 30, 255))
  editor._set_model(model, editor.source, 'kn5', set())
  editor.mat_list.setCurrentRow(0)
  row = editor.mat_panel.opacity
  row.spin.setValue(30)
  editor.a_undo.trigger()
  assert convert.diffuse_colour(model, mat)[3] == 255 and not editor.dirty
  row.slider.setSliderDown(True)
  row.slider.setValue(0)
  row.slider.setValue(row.slider.maximum() // 2)
  row.slider.setSliderDown(False)
  assert editor.undo_stack.count() == 1
  assert editor.save()
  saved = kn5.read(editor.source)
  assert convert.diffuse_colour(saved, saved.materials[0]) == (10, 20, 30, 128)
  editor.a_undo.trigger()
  assert convert.diffuse_colour(model, mat)[3] == 255
  editor.a_redo.trigger()
  assert convert.diffuse_colour(model, mat)[3] == 128


def test_node_and_material_properties(editor, model):
  node = model.root.children[0]
  editor._select_node(node)
  editor.node_panel.visible.click()
  assert not node.visible
  editor.a_undo.trigger()
  assert node.visible and editor.node_panel.visible.isChecked()
  editor.mat_list.setCurrentRow(0)
  panel = editor.mat_panel
  panel.props.item(0, 1).setText('0.4')
  assert model.materials[0].prop('ksDiffuse').a == .4
  editor.a_undo.trigger()
  assert float(panel.props.item(0, 1).text()) == .75
  editor.a_redo.trigger()
  assert float(panel.props.item(0, 1).text()) == .4


def test_texture_history(editor, model, monkeypatch, tmp_path):
  from PySide6.QtWidgets import QFileDialog
  original = model.textures[0].data
  path = tmp_path / 'new.dds'
  path.write_bytes(b'changed')
  monkeypatch.setattr(QFileDialog, 'getOpenFileName', lambda *a: (str(path), ''))
  editor.tex_list.setCurrentRow(0)
  editor._replace_texture()
  editor.a_undo.trigger()
  assert model.textures[0].data is original
  editor.a_redo.trigger()
  assert model.textures[0].data == b'changed'


def test_bulk_assignment(editor, model):
  from copy import deepcopy
  other = deepcopy(model.root.children[0])
  other.name = 'Second'
  model.root.children.append(other)
  model.materials.append(kn5.Material('Other'))
  editor._set_model(model, 'two.kn5', 'kn5', set())
  for n in model.root.children:
    editor._node_items[id(n)].setSelected(True)
  editor._assign_material(1)
  assert [n.material for n in model.root.children] == [1, 1]
  editor.a_undo.trigger()
  assert [n.material for n in model.root.children] == [0, 0]
  assert len(editor._selected_nodes()) == 2
  editor.a_redo.trigger()
  assert [n.material for n in model.root.children] == [1, 1]


def test_export_repair_is_reversible(editor, model):
  mat = model.materials[0]
  mat.shader = 'ksPerPixelMultiMap'
  editor._set_model(model, editor.source, 'kn5', set())
  editor.mat_list.setCurrentRow(0)
  editor.mat_panel.name.setText('Changed')
  editor.mat_panel.name.editingFinished.emit()
  assert editor.save()
  saved = kn5.write(editor.model)
  assert editor.model.materials[0].texture('txNormal')
  editor.a_undo.trigger()
  assert editor.model is model and not mat.texture('txNormal')
  editor.a_undo.trigger()
  assert mat.name == 'road'
  editor.a_redo.trigger()
  editor.a_redo.trigger()
  assert not editor.dirty and kn5.write(editor.model) == saved


def test_inspector_history(editor, model):
  from acsdk.ui.inspector import Inspector
  e = editor
  e.mat_list.setCurrentRow(0)
  d = Inspector(e)
  assert e.a_inspect.shortcut().toString() == 'F7'
  assert d.apply.isEnabled()
  d.replace.setChecked(True)
  d.apply.click()
  mesh = model.root.children[0]
  assert mesh.transparent and e.dirty
  e._undo()
  assert not mesh.transparent and not e.dirty and len(model.textures) == 1
  e._redo()
  assert mesh.transparent and len(model.textures) == 2


def test_lamp_history(editor, tmp_path, model):
  from acsdk.ui.inspector import stage
  from acsdk.inspection import Finding
  e = editor
  path = tmp_path / 'data/lights.ini'
  path.parent.mkdir(exist_ok=True)
  raw = b'[LIGHT_0]\nNAME=1ROAD\nCOLOR=20,18,16\n'
  path.write_bytes(raw)
  row = Finding('Lights',model.root.children[0],'','red','LIGHT_0','COLOR')
  source = tmp_path / 'test.kn5'
  stamp = source.stat().st_mtime_ns
  stage(e,raw,row)
  assert path.read_bytes() == raw and e.showroom.lamps['head']['1ROAD'] == (3,0,0)
  e._undo()
  assert not e.dirty and e.showroom.lamps['head']['1ROAD'] == (20,18,16)
  e._redo()
  assert e.save() and b'3,0,0' in path.read_bytes()
  assert source.stat().st_mtime_ns == stamp and next(path.parent.glob('*.bak')).read_bytes() == raw
  e._undo()
  assert e.save() and path.read_bytes() == raw
  e._redo()
  path.write_bytes(b'changed')
  with pytest.raises(ValueError):
    e.lamp_edit.check(e)


def test_sample_button(editor, model, monkeypatch):
  from PySide6 import QtGui, QtWidgets
  from acsdk import convert
  mat = model.materials[0]
  mat.set_texture('txNormal', 'Road.DDS')
  editor._set_model(model, editor.source, 'kn5', set())
  editor.mat_list.setCurrentRow(0)
  panel = editor.mat_panel
  assert not panel.colour.isEnabled() and panel.sample.isEnabled()
  before = kn5.write(model)
  dialog = QtWidgets.QColorDialog
  monkeypatch.setattr(dialog, 'exec', lambda d: dialog.Rejected)
  panel.sample.click()
  assert kn5.write(model) == before and not editor.dirty
  rgba = (125, 64, 87, 100)

  def pick(d):
    d.setCurrentColor(QtGui.QColor(*rgba))
    return dialog.Accepted

  monkeypatch.setattr(dialog, 'exec', pick)
  panel.sample.click()
  assert mat.texture('txDiffuse').endswith('_sdk_color.dds')
  assert convert.diffuse_colour(model, mat) == rgba
  assert mat.texture('txNormal') == 'Road.DDS' and len(model.textures) == 2
  assert panel.colour.isEnabled() and panel.opacity.isEnabled()
  assert editor.undo_stack.count() == 1
  editor._undo()
  assert kn5.write(model) == before
  editor._redo()
  assert editor.save()
  saved = kn5.read(editor.source)
  assert convert.diffuse_colour(saved, saved.materials[0]) == rgba


@pytest.mark.parametrize('kind', ['PNG', 'DDS', 'uniform', 'skin', 'RGB'])
def test_sample_inherits_alpha(editor, model, monkeypatch, tmp_path, kind):
  from io import BytesIO
  from PIL import Image
  from PySide6 import QtGui, QtWidgets
  src = Image.new('RGB' if kind == 'RGB' else 'RGBA', (8, 4), 'white')
  if kind != 'RGB':
    alpha = Image.new('L', src.size)
    alpha.putdata([73]*32 if kind == 'uniform' else [0,1,128,255]*8)
    src.putalpha(alpha)
  buf = BytesIO()
  src.save(buf, 'DDS' if kind == 'DDS' else 'PNG')
  if kind == 'skin':
    (tmp_path/'road.dds').write_bytes(buf.getvalue())
  else:
    model.textures[0].data = buf.getvalue()
  editor._set_model(model, editor.source, 'kn5', set())
  editor.mat_list.setCurrentRow(0)
  panel = editor.mat_panel
  if kind == 'skin':
    panel.set_skin_overrides(['Road.DDS'], tmp_path)
  seen = []
  def pick(d):
    colour = d.currentColor()
    seen.append(colour.alpha())
    d.setCurrentColor(QtGui.QColor(88, 123, 230, colour.alpha()))
    return QtWidgets.QDialog.Accepted
  monkeypatch.setattr(QtWidgets.QColorDialog, 'exec', pick)
  panel.sample.click()
  assert seen == [73 if kind == 'uniform' else 255]
  saved = kn5.read(kn5.write(model))
  tex = saved.texture(saved.materials[0].texture('txDiffuse'))
  result = Image.open(BytesIO(tex.data)).convert('RGBA')
  assert result.convert('RGB').getcolors() == [(result.width*result.height,(88,123,230))]
  if kind in ('RGB','uniform'):
    assert result.getchannel('A').getextrema() == (seen[0],seen[0])
  else:
    assert result.size == src.size
    assert result.getchannel('A').tobytes() == alpha.tobytes()


@pytest.mark.parametrize('masked', [True, False])
def test_edit_generated_colour(editor, model, monkeypatch, masked):
  from io import BytesIO
  from PIL import Image
  from PySide6 import QtGui, QtWidgets
  from acsdk import convert
  mat = model.materials[0]
  mask = Image.new('L', (8, 4)) if masked else None
  if masked:
    mask.putdata([0, 7, 126, 255]*8)
  tex = convert.set_diffuse_colour(model, mat, (21, 32, 54, 255), fresh=True, mask=mask)
  saved = kn5.read(kn5.write(model))
  editor._set_model(saved, editor.source, 'kn5', set())
  editor.mat_list.setCurrentRow(0)
  panel = editor.mat_panel
  assert panel.edit_sample.isEnabled() and panel.colour.isEnabled()
  original = saved.texture(tex.name).data
  seen = []
  def pick(dialog):
    seen.append(dialog.currentColor().getRgb())
    dialog.setCurrentColor(QtGui.QColor(88, 55, 77))
    return QtWidgets.QDialog.Accepted
  monkeypatch.setattr(QtWidgets.QColorDialog, 'exec', pick)
  panel.edit_sample.click()
  assert seen == [(21,32,54,255)]
  assert len(saved.textures) == 2 and saved.materials[0].texture('txDiffuse') == tex.name
  updated = saved.texture(tex.name).data
  result = Image.open(BytesIO(updated))
  assert result.convert('RGB').getcolors() == [(result.width*result.height,(88,55,77))]
  if masked:
    assert result.getchannel('A').tobytes() == mask.tobytes()
  editor._undo()
  assert saved.texture(tex.name).data == original
  editor._redo()
  assert saved.texture(tex.name).data == updated
  panel.set_skin_overrides([tex.name])
  assert not panel.edit_sample.isEnabled()


def test_environment_switch(editor, tmp_path):
  from PySide6.QtCore import QSettings
  e = editor
  e.settings = QSettings(str(tmp_path/'env.ini'), QSettings.IniFormat)
  v = e.view
  camera = v.yaw, v.pitch, v.distance
  e._select_environment('Showroom')
  assert v.environment == 'studio' and not v._use_track
  assert e.env_box.currentText() == 'Showroom' and not e.a_circuit.isChecked()
  e._select_environment('Drift')
  assert e.a_game_light.isChecked() and e.a_circuit.isChecked() and v.environment == 'sky'
  e.a_sky.trigger()
  assert e.env_box.currentText() == 'Showroom' and not e.a_circuit.isChecked()
  assert camera == (v.yaw,v.pitch,v.distance) and not e.dirty


def test_shader_switch_ignores_stale_properties():
  from acsdk import viewer
  mat = kn5.Material('Door',shader='ksPerPixelAT_NM')
  mat.set_prop('fresnelMaxLevel', .5)
  mat.set_prop('sunSpecular', 1)
  assert not viewer._uses_property(mat, 'fresnelMaxLevel')
  assert not viewer._uses_property(mat, 'sunSpecular')
  mat.shader = 'ksPerPixelMultiMap'
  assert viewer._uses_property(mat, 'fresnelMaxLevel')
  assert viewer._uses_property(mat, 'sunSpecular')


def test_psd_add_replace(editor, model, tmp_path, monkeypatch):
  from PySide6.QtWidgets import QFileDialog
  from .test_psd import psd
  source = tmp_path / 'door.PSD'
  source.write_bytes(psd())
  monkeypatch.setattr(QFileDialog, 'getOpenFileNames', lambda *args: ([str(source)], ''))
  editor._add_textures()
  assert model.texture('door.png').data.startswith(b'\x89PNG')
  editor._undo()
  assert model.texture('door.png') is None
  editor.tex_list.setCurrentRow(0)
  old = model.textures[0].data
  monkeypatch.setattr(QFileDialog, 'getOpenFileName', lambda *args: (str(source), ''))
  editor._replace_texture()
  assert model.textures[0].data.startswith(b'DDS ') and model.textures[0].data != old
  editor._undo()
  assert model.textures[0].data == old and source.read_bytes() == psd()


def test_blend_changes_pass_explicitly(editor, model):
  panel = editor.mat_panel
  editor.mat_list.setCurrentRow(0)
  mesh = model.root.children[0]
  panel.blend.setCurrentIndex(panel.blend.findData(kn5.BLEND_ALPHA))
  assert mesh.transparent and editor.undo_stack.count() == 1
  editor._undo()
  assert not mesh.transparent and model.materials[0].blend == kn5.BLEND_OPAQUE
  editor._redo()
  assert mesh.transparent and editor.save()
  assert kn5.read(editor.source).root.children[0].transparent
  panel.blend.setCurrentIndex(panel.blend.findData(kn5.BLEND_OPAQUE))
  assert not mesh.transparent
