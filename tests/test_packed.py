import pytest
from acsdk import acdfile, carfolder, carphysics, cleanbase, driver, wheelsetup


@pytest.fixture
def packed(tmp_path):
  folder = tmp_path / 'test_car'
  folder.mkdir()
  files = cleanbase.files()
  files['lights.ini'] = b'[LIGHT_0]\nNAME=1ROAD\nCOLOR=9,8,7'
  files['driver3d.ini'] = b'[MODEL]\nNAME=pilot\n[STEER_ANIMATION]\nLOCK=270'
  files['LODS.INI'] = files.pop('lods.ini').replace(b'model.kn5', b'small.kn5')
  (folder / 'small.kn5').write_bytes(b'x')
  (folder / 'big.kn5').write_bytes(b'big')
  acdfile.write_file(files, folder / 'data.acd')
  return folder


def test_packed_sources(packed):
  assert carfolder.find_model(packed).endswith('small.kn5')
  assert driver.CarDriver.load(packed).model_name == 'pilot'
  assert driver.steer_lock(packed) == 270
  assert carphysics.load_layout(packed / 'data').values['BASIC/WHEELBASE'] == 2.7
  ws = wheelsetup.WheelSetup(packed / 'data')
  assert ws.ok and ws.packed
  with pytest.raises(OSError):
    ws.save()
  assert not (packed / 'data').exists()


def test_mixed_and_refresh(packed):
  from acsdk.cardata import CarData
  data = packed / 'data'
  data.mkdir()
  (data / 'lights.ini').write_bytes(b'loose')
  assert b'1ROAD' in CarData(packed).read('lights.ini')
  acdfile.write_file({'car.ini': b'[HEADER]', 'lights.ini': b'changed'}, packed / 'data.acd')
  assert CarData(packed).read('lights.ini') == b'changed'
  (packed / 'data.acd').write_bytes(b'bad')
  broken = CarData(packed)
  assert broken.error and broken.read('lights.ini') is None
  (packed / 'data.acd').rename(packed / 'old.acd')
  assert CarData(packed).read('lights.ini') == b'loose'


def test_packed_ui(packed, model):
  import os
  import sys
  if sys.platform.startswith('linux') and not (os.getenv('DISPLAY') or os.getenv('WAYLAND_DISPLAY')):
    pytest.skip('Requires display')
  pytest.importorskip('PySide6')
  pytest.importorskip('OpenGL')
  from acsdk.ui.editor import configure_opengl, QtWidgets as W, Qt, Editor
  from acsdk.ui.effects_window import EffectsWindow
  if not W.QApplication.instance():
    configure_opengl()
  app = W.QApplication.instance() or W.QApplication([])
  original = (packed / 'data.acd').read_bytes()
  e = Editor()
  e.setAttribute(Qt.WA_DontShowOnScreen)
  e.car = carfolder.CarProject.open_folder(packed)
  e._set_model(model, str(packed / 'small.kn5'), 'kn5', set())
  try:
    assert e.showroom.lamps['head']['1ROAD'] == (9,8,7)
    assert e.layout
    w = EffectsWindow(e, model, packed)
    assert not w.save_light_button.isEnabled()
    assert w.rgb[0].value() == 9
    w.kind.setCurrentText('High beam (CSP)')
    assert w.save_light_button.isEnabled()
    e.open_data_window()
    d = e.data_window
    assert d.text.isReadOnly()
    d.files.setCurrentItem(d.files.topLevelItem(0).child(0))
    assert '[BASIC]' in d.text.toPlainText()
    assert not (packed / 'data').exists()
    assert (packed / 'data.acd').read_bytes() == original
  finally:
    e.hide()
    e.deleteLater()
    app.processEvents()


def test_save_copy_protects_active_data(packed, tmp_path, model):
  original = (packed / 'data.acd').read_bytes()
  assert not carfolder.write_lods(packed, 'example.kn5')
  assert not (packed / 'data').exists()
  dest = tmp_path / 'data_renamed'
  project = carfolder.CarProject.open_folder(packed)
  project.save_to(str(dest), model, 'new.kn5')
  assert (packed / 'data.acd').read_bytes() == original
  assert b'[BASIC]' in acdfile.read_file(dest / 'data.acd')['car.ini']
  assert carfolder.lods_model(dest) == 'new.kn5'
  assert not (dest / 'data').exists()
  other = (dest / 'data.acd').read_bytes()
  project = carfolder.CarProject.open_folder(packed)
  project.save_to(str(dest), model, 'new.kn5')
  assert (dest / 'data.acd').read_bytes() == other


def test_key_retry(packed):
  from acsdk.cardata import CarData
  path = packed / 'data.acd'
  path.write_bytes(acdfile.write_bytes(cleanbase.files(), acdfile.new_crypt_key('original')))
  assert CarData(packed).error
  (packed / 'original.kn5').touch()
  assert CarData(packed).ini('car.ini')
