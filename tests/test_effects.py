import io
import struct
import numpy as np
from PIL import Image
from acsdk import driver, kn5


def test_dds_export(model):
  from acsdk import dds
  b = io.BytesIO()
  Image.new('RGBA', (8, 4), (0, 0, 255, 115)).save(b, 'PNG')
  model.textures[0] = kn5.Texture('blue.png', b.getvalue())
  model.materials[0].set_texture('txDiffuse', 'BLUE.png')
  out, notes = dds.prepare(model)
  assert notes and model.textures[0].name == 'blue.png'
  assert model.materials[0].texture('txDiffuse') == 'BLUE.png'
  out = kn5.read(kn5.write(out))
  assert out.materials[0].texture('txDiffuse') == 'blue.dds'
  raw = out.textures[0].data
  assert raw[84:88] == b'DXT5' and len(raw) == 128 + 80
  assert struct.unpack_from('<I', raw, 28)[0] == 4
  assert Image.open(io.BytesIO(raw)).getpixel((0, 0))[3] == 115
  assert dds.prepare(out)[0].textures[0].data == raw


def test_csp_preview(model):
  from acsdk import effects
  overrides, info = effects.overrides(model, '''[SHADER_REPLACEMENT_...]
MATERIALS = ro?
PROP_0 = ksDiffuse, 0.1
[SHADER_REPLACEMENT_...]
MESHES = 1ROAD
PROP_0 = ksEmissive, 1, 2, 3
''')
  mat = overrides[id(model.root.children[0])]
  assert mat.prop('ksDiffuse').a == .1 and mat.prop('ksEmissive').c == (1, 2, 3)
  assert model.materials[0].prop('ksDiffuse').a == .75


def test_animation(model):
  from acsdk import motion
  anim = motion.create(model.root, 'Y', 90, [1, 0, 0], False)
  reread = driver.read_ksanim(driver.write_ksanim(anim))
  assert np.allclose(reread.local('root', 0), np.eye(4))
  assert np.allclose([1, 0, 0, 1] @ reread.local('root', 30), [1, 0, 0, 1])
  assert np.allclose([2, 0, 0, 1] @ reread.local('root', 30), [1, 0, -1, 1])
  sweep = motion.create(model.root, 'Z', -65, [0, 0, 0], True)
  assert np.allclose(sweep.local('root', 0), sweep.local('root', 60))
  assert not np.allclose(sweep.local('root', 30), np.eye(4))


def test_lights(tmp_path):
  import pytest
  from acsdk import effects
  original = '; comment\r\n[LIGHT_0]\r\nNAME=Lamp\r\nCOLOR=2,3,4 ; old\r\n'
  text = effects.set_light(original, 'Headlight', 'Lamp', (10, 9, 8))
  assert 'COLOR=10,9,8 ; old\r\n' in text and 'LIGHT_1' not in text
  path = tmp_path / 'data/lights.ini'
  effects.save(path, original.encode(), None)
  effects.save(path, text.encode(), original.encode())
  assert next(path.parent.glob('*.bak')).read_bytes() == original.encode()
  with pytest.raises(ValueError):
    effects.save(path, b'conflict', original.encode())
  assert path.read_bytes() == text.encode()
  with pytest.raises(ValueError):
    effects.set_light('', 'Brake', 'bad\n[SECTION]', (1, 0, 0))


def test_keep_other_tracks(model):
  from acsdk import motion
  clip = motion.create(model.root, 'X', 45, [0, 0, 0], True)
  other = driver.AnimTrack('other', np.ones((61, 10), np.float32))
  combined = motion.merge(driver.KsAnim(2, [other]), clip)
  assert combined.track('other') is other
  assert np.allclose(combined.local('root', 30), clip.local('root', 30), atol=1e-6)


def _qt_app():
  import os
  import sys
  import pytest
  if sys.platform.startswith('linux') and not (os.getenv('DISPLAY') or os.getenv('WAYLAND_DISPLAY')):
    pytest.skip('Requires a display')
  pytest.importorskip('PySide6')
  pytest.importorskip('OpenGL')
  from acsdk.ui.editor import configure_opengl, QtWidgets as W
  if not W.QApplication.instance():
    configure_opengl()
  return W.QApplication.instance() or W.QApplication([])


def test_light_intensity(tmp_path, model, monkeypatch):
  import copy
  import pytest
  app = _qt_app()
  from acsdk.ui.editor import QtWidgets as W
  from acsdk.ui.effects_window import EffectsWindow
  path = tmp_path / 'data/lights.ini'
  path.parent.mkdir()
  original = ('[HEADER]\nVERSION=2\n[LIGHT_0]\nNAME=1ROAD\nCOLOR=40.3,18,16\n'
              '[BRAKE_0]\nNAME=Other\nCOLOR=220,0,0\nOFF_COLOR=0.55,0,0\n')
  # Put the shared brake on a separate mesh so both can be previewed.
  other = copy.deepcopy(model.root.children[0])
  other.name = 'Other'
  model.root.children.append(other)
  path.write_text(original)
  before = kn5.write(model)
  d = EffectsWindow(None, model, tmp_path)
  try:
    updates = []
    d.light_preview.connect(updates.append)
    assert d.intensity.value() == 1 and d.mesh.currentText() == '1ROAD'
    d.intensity_slider.setValue(50)
    assert d.intensity.value() == .5
    assert updates[-1] == d.view.lamps == {'1ROAD': (20.15,9,8), 'Other': (.55,0,0)}
    assert d.output_rgb.text() == 'COLOR=20.15,9,8'
    d.intensity_slider.setValue(0)
    assert d.view.lamps['1ROAD'] == (0,0,0)
    d.intensity.setValue(2)
    assert d.intensity_slider.value() == 110
    assert tuple(s.value() for s in d.rgb) == (40.3,18,16)
    assert d.view.lamps['1ROAD'] == (80.6,36,32)
    d.enabled.setChecked(False)
    assert not d.view.lamps
    d.enabled.setChecked(True)
    d.dim_preview.setChecked(True)
    assert d.view.exposure == 1/16 and d.light_rgb() == (80.6,36,32)
    d.tabs.setCurrentIndex(1)
    assert not d.view.lamps and d.view.exposure == 1
    d.tabs.setCurrentIndex(0)
    assert d.view.lamps['1ROAD'] == (80.6,36,32) and d.view.exposure == 1/16
    d.reset_intensity.click()
    assert d.light_rgb() == (40.3,18,16)
    d.intensity.setValue(2)
    assert path.read_text() == original
    monkeypatch.setattr(W.QMessageBox, 'question', lambda *args: W.QMessageBox.No)
    d.save_light()
    assert path.read_text() == original and d.intensity.value() == 2
    monkeypatch.setattr(W.QMessageBox, 'question', lambda *args: W.QMessageBox.Yes)
    d.save_light()
    d.save_light()
    assert path.read_text() == original.replace('40.3,18,16', '80.6,36,32')
    d.mesh.setCurrentText('Other')
    assert d.intensity.value() == 1
    d.kind.setCurrentText('Rear lights')
    d.intensity.setValue(.001)
    assert d.output_rgb.text() == 'OFF_COLOR=0.00055,0,0'
    d.save_light()
    assert 'COLOR=220,0,0\nOFF_COLOR=0.00055,0,0' in path.read_text()
    d.kind.setCurrentText('Brake')
    d.intensity.setValue(10)
    d.save_light()
    d.kind.setCurrentText('Rear lights')
    assert d.light_rgb()[0] == pytest.approx(.00055)
    d.kind.setCurrentText('Brake')
    assert d.light_rgb() == (2200,0,0) and d.intensity.value() == 1
    d.intensity.setValue(0)
    d.save_light()
    d.load_light()
    assert d.intensity.value() == 0 and d.light_rgb() == (0,0,0)
    d.intensity.setValue(1)
    assert d.light_rgb()[0] > 0
    assert kn5.write(model) == before
  finally:
    d.deleteLater()
    app.processEvents()


def test_live_lamp_preview_closes_without_saving(tmp_path, model, monkeypatch):
  app = _qt_app()
  from acsdk.ui.editor import Editor, Qt
  from acsdk.ui.effects_window import EffectsWindow
  from acsdk import carfolder
  path = tmp_path / 'data/lights.ini'
  path.parent.mkdir()
  original = '[HEADER]\nVERSION=2\n[LIGHT_0]\nNAME=1ROAD\nCOLOR=1,2,3\n'
  path.write_text(original)
  monkeypatch.setattr(Editor, '_ac_dir', lambda self: None)
  e = Editor()
  e.setAttribute(Qt.WA_DontShowOnScreen)
  try:
    e.car = carfolder.CarProject.open_folder(tmp_path)
    e._set_model(model, str(tmp_path / 'test.kn5'), 'kn5', set())
    e.showroom.buttons['head'].click()
    assert e.view.lamps == {'1ROAD': (1,2,3)}
    checked = []
    def adjust(window):
      window.intensity.setValue(2.5)
      assert window.view.lamps == e.view.lamps == {'1ROAD': (2.5,5,7.5)}
      window.dim_preview.setChecked(True)
      assert e.view.exposure == 1
      checked.append(True)
      window.reject()
    monkeypatch.setattr(EffectsWindow, 'exec', adjust)
    e.open_effects()
    assert checked and e.view.lamps == {'1ROAD': (1,2,3)}
    assert path.read_text() == original and not list(path.parent.glob('*.bak'))
  finally:
    e.deleteLater()
    app.processEvents()


def test_shared_lamps(tmp_path, model, monkeypatch):
  app = _qt_app()
  from acsdk.ui.editor import QtWidgets as W
  from acsdk.ui.effects_window import EffectsWindow
  from acsdk import effects
  native = tmp_path / 'data/lights.ini'
  native.parent.mkdir()
  native.write_text('[BRAKE_0]\nNAME=1ROAD\nCOLOR=220,0,0\nOFF_COLOR=3.795,0,0\n')
  cfg = tmp_path / 'extension/ext_config.ini'
  cfg.parent.mkdir()
  original = b'\xef\xbb\xbf; original\r\n[OTHER]\r\nKEEP=1\r\n'
  cfg.write_bytes(original)
  prompts = []
  answer = W.QMessageBox.No
  def ask(*args):
    prompts.append(args[2])
    assert args[-1] == W.QMessageBox.No
    return answer
  monkeypatch.setattr(W.QMessageBox, 'question', ask)
  d = EffectsWindow(None, model, tmp_path)
  try:
    d.kind.setCurrentText('Left indicator (CSP)')
    assert d.combine.isChecked()
    d.light_state.setCurrentIndex(1)
    assert d.view.lamps['1ROAD'] == (3.795,0,0)
    d.light_state.setCurrentIndex(2)
    assert d.view.lamps['1ROAD'] == (220,0,0)
    d.combine.setChecked(False)
    assert 'FALLBACK_BRAKES_COLOR' in d.warning.text() and not d.view.lamps
    d.combine.setChecked(True)
    d.save_light()
    assert 'FALLBACK_BRAKES_COLOR=220,0,0' in prompts[-1] and cfg.read_bytes() == original
    answer = W.QMessageBox.Yes
    d.save_light()
    saved = cfg.read_bytes()
    assert saved.startswith(original) and b'FALLBACK_HEADLIGHTS_COLOR=3.795,0,0\r\n' in saved
    assert next(cfg.parent.glob('*.bak')).read_bytes() == original
    d.kind.setCurrentText('Reverse (CSP)')
    assert 'compete' in d.warning.text() and not d.combine.isChecked()
    answer = W.QMessageBox.No
    d.save_light()
    assert 'EMISSIVE_REVERSE_0' in prompts[-1] and cfg.read_bytes() == saved
    d.review_csp.click()
    assert d.tabs.currentIndex() == 1 and 'TURNSIGNAL_LEFT' in d.config.textCursor().selectedText()
    d.config.appendPlainText('[EMISSIVE_REVERSE_...]\nMESHES=1R?\nCOLOR=1,2,3')
    d.save_config()
    assert 'compete' in prompts[-1] and cfg.read_bytes() == saved
    d.tabs.setCurrentIndex(0)
    assert not d.save_light_button.isEnabled()
    d.config.setPlainText(effects.decode(saved)[0])
    d.kind.setCurrentText('Rear lights')
    d.intensity.setValue(2)
    answer = W.QMessageBox.Yes
    d.save_light()
    assert cfg.read_bytes() == saved and 'OFF_COLOR=7.59,0,0' in native.read_text()
    assert not d.sync_lights.isHidden()
    d.sync_lights.click()
    assert 'FALLBACK_HEADLIGHTS_COLOR=7.59,0,0' in cfg.read_text(encoding='utf-8-sig')
    native.write_text('; file changed outside the editor')
    d.kind.setCurrentText('Left indicator (CSP)')
    d.intensity.setValue(2)
    d.save_light()
    assert 'changed outside' in d.status.text() and b'COLOR=25,8,0' in cfg.read_bytes()
  finally:
    d.deleteLater()
    app.processEvents()


def test_dialog(tmp_path, model, monkeypatch):
  app = _qt_app()
  from acsdk.ui.editor import QtWidgets as W, Qt
  from acsdk.ui.effects_window import EffectsWindow
  (tmp_path / 'data').mkdir()
  monkeypatch.setattr(W.QMessageBox, 'question', lambda *args: W.QMessageBox.Yes)
  door = kn5.Node(kn5.NODE, 'DOOR_L', children=model.root.children, matrix=np.eye(4))
  model.root.children = [door]
  before = kn5.write(model)
  window = EffectsWindow(None, model, tmp_path)
  window.setAttribute(Qt.WA_DontShowOnScreen)
  window.show()
  try:
    app.processEvents()
    window.save_light()
    assert 'NAME=1ROAD' in (tmp_path / 'data/lights.ini').read_text()
    window.kind.setCurrentText('High beam (CSP)')
    window.intensity.setValue(1.5)
    window.save_light()
    assert 'EMISSIVE_HIGHBEAM_0' in (tmp_path / 'extension/ext_config.ini').read_text()
    assert 'COLOR=150,127.5,105' in (tmp_path / 'extension/ext_config.ini').read_text()
    window.kind.setCurrentText('Left indicator (CSP)')
    window.save_light()
    config = tmp_path / 'extension/ext_config.ini'
    assert 'EMISSIVE_TURNSIGNAL_LEFT_0' in config.read_text()
    window.tabs.setCurrentIndex(1)
    window.config.appendPlainText('[SHADER_REPLACEMENT_0]\nMESHES=1ROAD\nPROP_0=ksDiffuse,0.12')
    window.save_config()
    assert window.view.scene.batches[0].material.prop('ksDiffuse').a == .12
    window.tabs.setCurrentIndex(2)
    assert window.node.currentText() == 'DOOR_L'
    window.time.setValue(30)
    app.processEvents()
    if window.view.isValid():
      assert not window.view.grabFramebuffer().isNull()
      assert not window.view.gl_error
    window.save_clip()
    raw = (tmp_path / 'animations/car_door_L.ksanim').read_bytes()
    assert driver.read_ksanim(raw).frame_count == 31
    window.load_clip()
    target = tmp_path / 'animations/car_door_L.ksanim'
    legacy = tmp_path / 'animations/door_l.ksanim'
    target.rename(legacy)
    window.files.clear()
    window.choose_file()
    assert window.migrate.isVisible()
    window.migrate.click()
    assert target.read_bytes() == legacy.read_bytes() == raw
    assert not window.migrate.isVisible()
    window.parents[id(door.children[0])] = 'missing'
    window.pick(door.children[0])
    assert not window.save_motion.isEnabled()
    window.tabs.setCurrentIndex(0)
    assert not window.last_pose
    assert kn5.write(model) == before
  finally:
    window.hide()
    window.deleteLater()
    app.processEvents()


def test_dds_conflicts(tmp_path, model):
  from acsdk import dds
  b = io.BytesIO()
  Image.new('RGB', (4, 4), 'red').save(b, 'PNG')
  tex = kn5.Texture('Paint.png', b.getvalue())
  model.textures = [tex, kn5.Texture('paint.PNG', tex.data)]
  assert dds.prepare(model)[0] is model
  model.textures = [tex]
  assert dds.prepare(model)[0].textures[0].data[84:88] == b'DXT1'
  folder = tmp_path / 'extension'
  folder.mkdir()
  (folder / 'ext_config.ini').write_text('RESOURCE_FILE_0=paint.png')
  assert dds.prepare(model, tmp_path)[0] is model
  (folder / 'ext_config.ini').write_text('')
  skin = tmp_path / 'skins/red'
  skin.mkdir(parents=True)
  (skin / 'paint.png').write_bytes(tex.data)
  assert dds.prepare(model, tmp_path)[0] is model

def test_rear_lights():
  from acsdk import effects
  from acsdk.acdata import IniDoc
  text = ('[HEADER]\r\nVERSION=2\r\n[LIGHT_0]\r\nNAME=Front\r\nCOLOR=40,18,16\r\n'
          '[BRAKE_0]\r\nNAME=Tail\r\nCOLOR=22,0,0\r\nOFF_COLOR=0,0,0 ; dim\r\n')
  updated = effects.set_light(text, 'Rear lights', 'Tail', [3,0,0])
  assert updated == text.replace('OFF_COLOR=0,0,0', 'OFF_COLOR=3,0,0')
  updated = effects.set_light(updated, 'Rear lights', 'Strip', [2,0,0])
  assert effects.running_lights(IniDoc(updated)) == {
    'Front': (40,18,16), 'Tail': (3,0,0), 'Strip': (2,0,0)}
  updated = effects.set_light(updated, 'Brake', 'Tail', [29,0,0])
  assert IniDoc(updated).get('BRAKE_0', 'OFF_COLOR') == '3,0,0'
  assert IniDoc(updated).get('BRAKE_0', 'COLOR') == '29,0,0'
