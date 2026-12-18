import copy

import numpy as np
import pytest

from acsdk import driver, effects, extra_animation as extra, kn5, motion
from tests.test_effects import _qt_app


def test_extra_sections_are_independent():
  source = ('; keep\r\n[ANIMATION_...]\r\nFILE = wing.ksanim\r\nINPUT = SPEED\r\n'
            '[ANIMATION_...]\r\nFILE = EXT1.ksanim\r\nINPUT = EXTRA_A\r\ntime = 2 ; old\r\n'
            '[ANIMATION_...]\r\nFILE = other.ksanim\r\nINPUT = EXTRA_B\r\n')
  binding = extra.Binding(source,'ext1.ksanim')
  assert binding.seconds==2 and binding.render(2)==source
  updated = binding.render(1.25)
  assert updated==source.replace('time = 2','time = 1.25')
  second = extra.Binding(updated,'ext2.ksanim')
  assert 'other.ksanim' in second.warning
  new = second.render(3)
  assert new.startswith(updated) and new.count('ext2.ksanim')==1
  assert extra.Binding(new,'ext2.ksanim').render(3)==new
  assert 'INPUT = EXTRA_B\r\nTIME = 3\r\n' in new
  with pytest.raises(ValueError):
    extra.Binding(source.replace('EXTRA_A','LIGHT'),'ext1.ksanim')
  with pytest.raises(ValueError):
    extra.Binding(source+source,'ext1.ksanim')


def test_extra_atomic_write(tmp_path,monkeypatch):
  path = tmp_path/'animations/ext1.ksanim'
  ini = tmp_path/extra.CONFIG
  old = b'[AUDIO_VOLUME]\nENGINE_EXT=1.1'
  ini.parent.mkdir()
  ini.write_bytes(old)
  with pytest.raises(ValueError,match='changed'):
    extra.save(tmp_path,path.name,b'new',None,b'modified',None)
  assert not path.exists()
  save = effects.save
  def locked(file,*args):
    if file==ini:
      raise PermissionError('locked')
    return save(file,*args)
  monkeypatch.setattr(effects,'save',locked)
  for original in (None,b'old'):
    if original:
      path.write_bytes(original)
    with pytest.raises(PermissionError):
      extra.save(tmp_path,path.name,b'new',original,b'modified',old)
    assert effects.read(path)==original and ini.read_bytes()==old


def test_extra_workflow(tmp_path,model,monkeypatch):
  app = _qt_app()
  from acsdk.ui.editor import QtWidgets as W,Qt,Editor
  from acsdk.ui.effects_window import EffectsWindow
  mesh = model.root.children[0]
  other = copy.deepcopy(mesh)
  other.name = 'Second'
  first = kn5.Node(kn5.NODE,'BONNET',children=[mesh],matrix=np.eye(4))
  second = kn5.Node(kn5.NODE,'BOOT',children=[other],matrix=np.eye(4))
  model.root.children = [first,second]
  original = kn5.write(model)
  ini = tmp_path/extra.CONFIG
  ini.parent.mkdir()
  base = b'\xef\xbb\xbf[OTHER]\r\nVALUE = 17\r\n'
  ini.write_bytes(base)
  w = EffectsWindow(None,model,tmp_path)
  w.setAttribute(Qt.WA_DontShowOnScreen)
  w.show()
  w.tabs.setCurrentIndex(2)
  app.processEvents()
  try:
    w.file.setCurrentText('ext1.ksanim')
    assert w.extra_row.isVisible() and 'Extra A' in w.bind_extra.text()
    assert not w.save_motion.isEnabled()
    w.pick(mesh)
    w.angle.setValue(39)
    w.axis.setCurrentText('X')
    w.duration.setValue(1.5)
    assert w.timer.interval()==50 and w.save_motion.isEnabled()
    assert w.clip.frame_count==31 and not np.allclose(w.clip.local('BONNET',30),np.eye(4))
    w.time.setValue(30)
    w.tick()
    assert w.time.value()==30
    a = tmp_path/'animations/ext1.ksanim'
    b = tmp_path/'animations/ext2.ksanim'
    monkeypatch.setattr(W.QMessageBox,'question',lambda *args:W.QMessageBox.No)
    w.save_motion.click()
    assert not a.exists() and ini.read_bytes()==base
    monkeypatch.setattr(W.QMessageBox,'question',lambda *args:W.QMessageBox.Yes)
    w.save_motion.click()
    assert a.exists(),w.status.text()
    one = a.read_bytes()
    assert ini.read_bytes().startswith(base) and 'EXTRA_A' in w.config.toPlainText()
    assert not w.save_motion.isEnabled()
    w.duration.setValue(2.)
    w.save_motion.click()
    assert a.read_bytes()==one and 'TIME = 2\r\n' in ini.read_bytes().decode()
    w.pick(other)
    w.angle.setValue(-17)
    w.save_motion.click()
    clip = driver.read_ksanim(a.read_bytes())
    assert len(clip.tracks)==2
    np.testing.assert_array_equal(clip.track('BONNET').frames,driver.read_ksanim(one).tracks[0].frames)
    assert list(a.parent.glob('ext1.ksanim.*.bak'))
    w.file.setCurrentText('ext2.ksanim')
    assert 'Extra B' in w.bind_extra.text() and not w.last_pose
    w.pick(other)
    w.bind_extra.setChecked(False)
    w.save_motion.click()
    assert b.exists() and 'EXTRA_B' not in ini.read_text()
    w.bind_extra.setChecked(True)
    w.save_motion.click()
    assert ini.read_text().count('[ANIMATION_...]')==2
    assert 'EXTRA_B' in ini.read_text()
    w.file.setCurrentText('wiper.ksanim')
    w.pick(mesh)
    assert not w.extra_row.isVisible() and w.clip.frame_count==61
    w.file.setCurrentText('ext1.ksanim')
    assert w.duration.value()==2 and len(w.clip.tracks)==2
    w.config.appendPlainText('; pending')
    w.duration.setValue(3.)
    w.save_motion.click()
    assert 'CSP tab' in w.status.text() and 'TIME = 3' not in ini.read_text()
    assert kn5.write(model)==original
  finally:
    w.hide()
    w.deleteLater()
  monkeypatch.setattr(Editor,'_ac_dir',lambda self:None)
  e = Editor()
  e.setAttribute(Qt.WA_DontShowOnScreen)
  try:
    e._set_model(model,str(tmp_path/'model.kn5'),'kn5',set())
    room = e.showroom
    room.files.setCurrentText(a.name)
    assert room.clip_rate==15 and room.play.isEnabled()
    room.seek.setValue(30)
    assert len(room.last)==2
    room.files.setCurrentText(b.name)
    assert room.clip_rate==30 and not room.loop.isChecked()
  finally:
    e.hide()
    e.deleteLater()
    app.processEvents()


def test_extra_saved_file_without_csp(tmp_path,model,monkeypatch):
  app = _qt_app()
  from acsdk.ui.editor import QtWidgets as W
  from acsdk.ui.effects_window import EffectsWindow
  first = kn5.Node(kn5.NODE,'WING',children=model.root.children,matrix=np.eye(4))
  model.root.children = [first]
  path = tmp_path/'animations/ext2.ksanim'
  path.parent.mkdir()
  raw = driver.write_ksanim(motion.create(first,'Z',30,[0,0,0],False))
  path.write_bytes(raw)
  w = EffectsWindow(None,model,tmp_path)
  try:
    w.tabs.setCurrentIndex(2)
    w.file.setCurrentText(path.name)
    assert w.save_motion.isEnabled() and w.save_motion.text()=='Save CSP binding'
    monkeypatch.setattr(W.QMessageBox,'question',lambda *args:W.QMessageBox.Yes)
    w.save_motion.click()
    assert path.read_bytes()==raw and 'EXTRA_B' in (tmp_path/extra.CONFIG).read_text()
  finally:
    w.deleteLater()
    app.processEvents()
