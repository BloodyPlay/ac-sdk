from acsdk import kn5


def test_light_groups():
  from acsdk.showroom import read_lamps
  lights = read_lamps('''[LIGHT_0]
NAME=Front
COLOR=12,10,9
[BRAKE_0]
NAME=Tail
COLOR=22,0,0
OFF_COLOR=3,0,0''', '''[EMISSIVE_TURNSIGNAL_LEFT_...]
NAME=Left
COLOR=1,0.3,0,20
[EMISSIVE_TURNSIGNAL_LEFT_...]
NAME=Left2
COLOR=2,1,0
[EMISSIVE_TURNSIGNAL_RIGHT_0]
NAME=R?
COLOR=9,4,0''', ['Front','Tail','Left','Left2','Right'])
  assert lights['head']['Tail'] == (3,0,0)
  assert lights['brake']['Tail'] == (22,0,0)
  assert lights['left'] == {'Left': (20,6,0), 'Left2': (2,1,0)}
  assert lights['right'] == {'Right': (9,4,0)}



def test_lamp_issues_and_car_data(tmp_path, model, monkeypatch):
  import os
  import sys
  import pytest
  if sys.platform.startswith('linux') and not (os.getenv('DISPLAY') or os.getenv('WAYLAND_DISPLAY')):
    pytest.skip('Requires a display')
  pytest.importorskip('PySide6')
  pytest.importorskip('OpenGL')
  from acsdk.ui.editor import configure_opengl, QtWidgets as W, Qt, Editor
  from acsdk.ui.data_window import DataWindow
  from acsdk.acdata import IniDoc
  if not W.QApplication.instance():
    configure_opengl()
  app = W.QApplication.instance() or W.QApplication([])
  native = tmp_path / 'data/lights.ini'
  native.parent.mkdir()
  native.write_text('[LIGHT_0]\nNAME=1ROAD\nCOLOR=3,0,0\n')
  cfg = tmp_path / 'extension/ext_config.ini'
  cfg.parent.mkdir()
  cfg.write_text('[EMISSIVE_REVERSE_0]\nNAME=1ROAD\nCOLOR=20,5,0\n')
  e = Editor()
  e.setAttribute(Qt.WA_DontShowOnScreen)
  try:
    e._set_model(model, str(tmp_path / 'car.kn5'), 'kn5', set())
    items = [e.issues.topLevelItem(i) for i in range(e.issues.topLevelItemCount())]
    issue = next(it for it in items if 'FALLBACK_HEADLIGHTS_COLOR' in it.text(1))
    assert issue.text(2) == '1ROAD'
    e._issue_clicked(issue, 0)
    assert e.tree.currentItem().text(0) == '1ROAD'
    data = DataWindow(e)
    data.set_folder(str(native.parent))
    data.docs[str(native)] = IniDoc(native.read_text().replace('3,0,0', '5,0,0'))
    data.dirty = {str(native)}
    monkeypatch.setattr(W.QMessageBox, 'question', lambda *args: W.QMessageBox.No)
    assert data.save_all() is False and '3,0,0' in native.read_text()
    assert data.dirty
    data.dirty.clear()
    cfg.write_text(cfg.read_text() + 'FALLBACK_HEADLIGHTS_COLOR=3,0,0\n')
    e.showroom.reload()
    assert not e.showroom.lamps.issues
    e.showroom.front = {'1ROAD'}
    e.showroom.buttons['high'].setChecked(True)
    e.showroom.buttons['reverse'].setChecked(True)
    e.showroom.light()
    assert e.view.lamps['1ROAD'] == (20,5,0)
  finally:
    e.hide()
    e.deleteLater()
    app.processEvents()


def test_native_switches(tmp_path, model, monkeypatch):
  import copy
  import pytest
  pytest.importorskip('PySide6')
  pytest.importorskip('OpenGL')
  from acsdk.ui.editor import configure_opengl, QtWidgets as W, Editor, Qt
  from acsdk.ui.effects_window import EffectsWindow
  from acsdk.ui.native_view import NativeView
  if not W.QApplication.instance():
    configure_opengl()
  app = W.QApplication.instance() or W.QApplication([])
  front = model.root.children[0]
  front.vertices['pos'][:,2] = 2
  rear = copy.deepcopy(front)
  rear.name = 'Tail'
  rear.vertices['pos'][:,2] = -2
  model.root.children.append(rear)
  (tmp_path/'data').mkdir()
  (tmp_path/'extension').mkdir()
  path = tmp_path/'data/lights.ini'
  source = ('[LIGHT_0]\nNAME=1ROAD\nCOLOR=20,18,16\n'
            '[BRAKE_0]\nNAME=Tail\nCOLOR=40,0,0\nOFF_COLOR=3,0,0\n')
  path.write_text(source)
  (tmp_path/'extension/ext_config.ini').write_text(
      '[EMISSIVE_TURNSIGNAL_LEFT_0]\nNAME=Tail\nCOLOR=25,8,0\n'
      'FALLBACK_HEADLIGHTS_COLOR=3,0,0\nFALLBACK_BRAKES_COLOR=40,0,0\n')
  monkeypatch.setattr(Editor,'_ac_dir',lambda self:None)
  e = Editor()
  e.setAttribute(Qt.WA_DontShowOnScreen)
  try:
    e._set_model(model,str(tmp_path/'car.kn5'),'kn5',set())
    room = e.showroom
    bridge = NativeView(e)
    def options():
      req = {}
      bridge._options(req)
      return req['beam'],req['headlamps'],req['bloom']
    room.buttons['rear'].click()
    assert e.view.lamps == {'Tail':(3,0,0)} and options()==(0,[],1)
    room.buttons['brake'].click()
    assert e.view.lamps == {'Tail':(40,0,0)} and options()==(0,[],1)
    room.buttons['brake'].click()
    for key in ('left','hazard'):
      room.buttons[key].click()
      assert e.view.lamps == {'Tail':(25,8,0)} and options()==(0,[],1)
      room.flash()
      assert e.view.lamps == {'Tail':(3,0,0)} and options()==(0,[],1)
      room.buttons[key].click()
    room.buttons['head'].click()
    assert not room.buttons['rear'].isChecked() and options()==(1,['1ROAD'],1)
    room.buttons['high'].click()
    assert options()==(2,['1ROAD'],1) and e.view.lamps['1ROAD']==(50,45,40)
    def preview(window):
      assert options()==(1,['1ROAD'],1) and 'high' not in bridge._controls()
      window.kind.setCurrentText('High beam (CSP)')
      assert options()==(2,['1ROAD'],1) and 'high' in bridge._controls()
      window.enabled.setChecked(False)
      assert options()==(0,[],1) and 'head' not in bridge._controls()
    monkeypatch.setattr(EffectsWindow,'exec',preview)
    e.open_effects()
    assert options()==(2,['1ROAD'],1) and path.read_text()==source
    room.project.setChecked(False)
    room.bloom.setValue(0)
    assert options()==(0,['1ROAD'],0)
    room.reset()
    assert options()==(0,[],1) and room.project.isChecked()
    bridge.close()
  finally:
    e.deleteLater()
    app.processEvents()


def test_showroom(tmp_path, model):
  import copy
  import os
  import sys
  import pytest
  import numpy as np
  from acsdk import driver, effects
  if sys.platform.startswith('linux') and not (os.getenv('DISPLAY') or os.getenv('WAYLAND_DISPLAY')):
    pytest.skip('Requires a display')
  pytest.importorskip('PySide6')
  pytest.importorskip('OpenGL')
  from acsdk.ui.editor import configure_opengl, QtWidgets as W, Qt, Editor
  if not W.QApplication.instance():
    configure_opengl()
  app = W.QApplication.instance() or W.QApplication([])
  mesh = copy.deepcopy(model.root.children[0])
  mesh.name = 'Tail'
  model.root.children.append(kn5.Node(kn5.NODE, 'DOOR_L', children=[mesh], matrix=np.eye(4)))
  before = kn5.write(model)
  for sub in ('animations', 'data', 'extension'):
    (tmp_path / sub).mkdir()
  frames = np.stack([np.eye(4), np.eye(4)])
  frames[1, 3, 0] = 2.
  anim = driver.KsAnim(1, [driver.AnimTrack('DOOR_L', frames)])
  (tmp_path / 'animations/car_door_L.ksanim').write_bytes(driver.write_ksanim(anim))
  native = effects.set_light('', 'Low beam', '1ROAD', [12,10,9])
  native = effects.set_light(native, 'Brake', 'Tail', [22,0,0])
  native = effects.set_light(native, 'Rear lights', 'Tail', [3,0,0])
  (tmp_path / 'data/lights.ini').write_text(native)
  config = effects.set_light('', 'High beam (CSP)', '1ROAD', [80,70,60])
  config += '\nFALLBACK_HEADLIGHTS_COLOR=12,10,9\n'
  assert '[EMISSIVE_HIGHBEAM_0]' in config
  config = effects.set_light(config, 'Left indicator (CSP)', 'Tail', [25,8,0])
  config += '\nFALLBACK_HEADLIGHTS_COLOR=3,0,0\nFALLBACK_BRAKES_COLOR=22,0,0\n'
  (tmp_path / 'extension/ext_config.ini').write_text(config)
  e = Editor()
  e.setAttribute(Qt.WA_DontShowOnScreen)
  try:
    e._set_model(model, str(tmp_path / 'car.kn5'), 'kn5', set())
    e.show()
    app.processEvents()
    p, v = e.showroom, e.view
    p.header.click()
    assert p.body.isVisible()
    p.buttons['head'].click()
    assert v.lamps == {'1ROAD': (12,10,9), 'Tail': (3,0,0)}
    p.buttons['high'].click()
    assert not p.buttons['head'].isChecked()
    assert v.lamps == {'1ROAD': (80,70,60), 'Tail': (3,0,0)}
    assert v.beam[-1] == 2
    p.buttons['brake'].click()
    assert v.lamps['Tail'] == (22,0,0)
    p.buttons['brake'].click()
    p.buttons['hazard'].click()
    assert v.lamps['Tail'] == (25,8,0)
    p.flash()
    assert v.lamps['Tail'] == (3,0,0)
    p.tabs.setCurrentIndex(1)
    p.play.click()
    assert p.direction == 1
    p.seek.setValue(1)
    assert p.direction == 0
    batch = v.scene.batches[0]
    offset = 3 * 11 * 4
    np.testing.assert_allclose(v._pose_updates[batch][offset][:,0], mesh.vertices['pos'][:,0]+2)
    if v.isValid():
      assert len(v._gl_batches[0].draw_ranges) == 2
      assert not v.grabFramebuffer().isNull()
      assert not v.gl_error
    p.back.click()
    assert p.direction == -1
    p.reset()
    assert not v.lamps and not p.last and not p.timer.isActive()
    np.testing.assert_allclose(v._pose_updates[batch][offset][:,0], mesh.vertices['pos'][:,0])
    assert kn5.write(model) == before
    assert (tmp_path / 'extension/ext_config.ini').read_text() == config
  finally:
    e.hide()
    e.deleteLater()
    app.processEvents()
