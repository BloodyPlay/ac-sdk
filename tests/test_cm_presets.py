import base64
import json
import os
import sys
import zlib

import pytest

from acsdk import cm_presets as cm


@pytest.fixture
def library(tmp_path):
  root = tmp_path/'CM'
  folder = root/'Data/Built-in Presets/Custom Showroom/Default'
  (folder/'Collection').mkdir(parents=True)
  (folder/'Collection/Missing.cmpreset').write_text('{"ShowroomId":"absent"}')
  (folder/'Empty.cmpreset').write_text('{"ToneExposure":1.1}')
  (folder/'Industrial.cmpreset').write_text('{"ShowroomId":"industrial"}')
  (folder/'Bad.cmpreset').write_text('[')
  (folder/'Outside.cmpreset').write_text('{"ShowroomId":"../outside"}')
  for name in ('Industrial', 'Beach'):
    room = tmp_path/'content/showroom'/name
    room.mkdir(parents=True)
    (room/(name.lower()+'.kn5')).write_bytes(b'test')
  return tmp_path, root


def test_catalog(library):
  base, root = library
  items = cm.discover(base, root)
  industrial = items['cm/Default/Industrial']
  assert industrial.label == r'Default\Industrial'
  assert industrial.room.name == 'industrial.kn5'
  assert 'room/industrial' not in items
  assert items['room/beach'].room.name == 'beach.kn5'
  assert items['cm/Default/Collection/Missing'].group == ('Collection',)
  assert items['cm/Default/Empty'].payload() == dict(room=None, settings={'ToneExposure':1.1})
  for key in ('Bad', 'Outside', 'Collection/Missing'):
    with pytest.raises(ValueError):
      items['cm/Default/'+key].payload()
  industrial.room.unlink()
  with pytest.raises(ValueError):
    industrial.payload()


def test_user_preset_and_compressed_lut(library):
  base, root = library
  mine = root/'Presets/Custom Showroom'
  mine.mkdir(parents=True)
  raw = b'colour grading'
  zipper = zlib.compressobj(wbits=-15)
  packed = base64.b64encode(zipper.compress(raw) + zipper.flush()).decode()
  (mine/'Night.cmpreset').write_text(json.dumps(dict(UseColorGrading=True, ColorGrading=packed)))
  preset = cm.discover(base, root)['cm/Night']
  assert preset.group == ('My Presets',)
  settings = preset.payload()['settings']
  assert base64.b64decode(settings['GradingPng']) == raw
  assert 'ColorGrading' not in settings


@pytest.mark.skipif(sys.platform.startswith('linux') and not (
  os.getenv('DISPLAY') or os.getenv('WAYLAND_DISPLAY')), reason='Requires a display')
def test_toolbar_preserves_selection_and_camera(library, monkeypatch):
  pytest.importorskip('PySide6')
  pytest.importorskip('OpenGL')
  from acsdk.ui.editor import configure_opengl, Editor, QtCore, QtWidgets
  if not QtWidgets.QApplication.instance():
    configure_opengl()
  app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
  base, root = library
  prefs = QtCore.QSettings(str(base/'prefs.ini'), QtCore.QSettings.IniFormat)
  monkeypatch.setattr(QtCore, 'QSettings', lambda *args: prefs)
  discover = cm.discover
  monkeypatch.setattr(cm, 'discover', lambda _: discover(base, root))
  editor = Editor()
  try:
    editor._select_environment('Custom Showroom')
    button = editor.preset_button
    button.populate()
    assert editor.preset_action.isVisible()
    bridge = editor.view.custom_showroom
    editor.view.yaw = .25
    actions = {a.text(): a for a in button._menu.actions()}
    assert not actions['Collection'].menu().actions()[0].isEnabled()
    actions['Industrial'].trigger()
    assert editor.view.custom_showroom is bridge and editor.view.yaw == .25
    assert bridge.preset['room'].endswith('industrial.kn5')
    assert prefs.value('custom_showroom_preset') == 'cm/Default/Industrial'
    assert button.currentText() == r'Default\Industrial'
    editor._select_environment('Showroom')
    assert not editor.preset_action.isVisible()
    editor._select_environment('Custom Showroom')
    assert editor.view.custom_showroom.preset == bridge.preset
    editor.view.custom_showroom._fail('bad room')
    app.processEvents()
    assert editor.view.custom_showroom.preset is None
    assert button.currentText() == 'SDK Studio'
    assert prefs.value('custom_showroom_preset') == 'cm/Default/Industrial'
  finally:
    editor.close()
    editor.deleteLater()
    app.processEvents()
