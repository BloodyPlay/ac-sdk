import copy

import numpy as np
import pytest

from acsdk import driver,effects,extra_animation,kn5,motion,motion_presets as presets,timeline as tl,timeline_io as io
from tests.test_effects import _qt_app


@pytest.fixture
def rig(model):
  parts = ['DOOR_LF','DOOR_RF','BONNET','TRUNK','WIPER_L','WIPER_R','ROOF_FRONT',
           'ROOF_REAR','DECK_LID','REAR_WING','FLAP']
  nodes = {}
  for index,part in enumerate(parts):
    child = copy.deepcopy(model.root.children[0])
    child.name = f'panel_{index}'
    m = np.eye(4)
    m[3,0] = index*.1
    nodes[part] = kn5.Node(kn5.NODE,part,matrix=m,children=[child])
  model.root.children = list(nodes.values())
  return model,nodes


def test_motion_curves_and_pivot(rig):
  model,nodes = rig
  node = nodes['DOOR_LF']
  t = tl.Timeline(40,20)
  rest = tl.Key()
  end = tl.Key((2.,.4,-1.,0.,0.,90.,2.,3.,1.))
  line = t.tracks[node.name] = tl.Track({0:rest,20:end},(1.,0.,0.))
  for curve,expected in [('Linear',.5),('Smooth',.3125),('Ease in',.125),('Ease out',.875),('Hold',0)]:
    line.keys[0] = tl.Key(tl.REST,curve)
    assert line.at(5).values[0]==expected
    assert line.at(20)==line.at(40)==end
  result = t.clip(nodes).local(node.name,20)
  np.testing.assert_allclose([1,0,0,1] @ result,[3,.4,-1,1],atol=1e-6)
  np.testing.assert_allclose([2,0,0,1] @ result,[3,2.4,-1,1],atol=1e-6)
  line.shift(7)
  line.move(27,30)
  line.move(30,40,True)
  with pytest.raises(ValueError):
    line.move(7,30)
  for frame in range(41):
    np.testing.assert_array_equal(t.clip(nodes,frame).local(node.name,0),t.clip(nodes).local(node.name,frame))
  line.retime(73)
  assert set(line.keys)=={7,53,73}
  with pytest.raises(ValueError):
    line.retime(8)


@pytest.mark.parametrize('name',list(presets.PRESETS))
def test_motion_templates_and_roundtrip(rig,name):
  model,nodes = rig
  before = kn5.write(model)
  assigned = presets.suggest(nodes,name)
  assert set(assigned)==set(presets.PRESETS[name].parts)
  t = tl.Timeline(90,30,presets.build(model,name,assigned,90))
  raw,meta = t.encode(nodes)
  clip = driver.read_ksanim(raw)
  assert clip.frame_count==91 and len(clip.tracks)==len(assigned)
  for track in clip.tracks:
    assert np.isfinite(track.frames).all() and not np.allclose(track.frames,track.frames[0])
    np.testing.assert_allclose(track.frames[0],nodes[track.name].matrix.ravel(),atol=1e-6)
    if name=='Wipers':
      np.testing.assert_allclose(track.frames[0],track.frames[-1],atol=1e-6)
  if name=='Folding roof':
    assert len(clip.tracks)==3
    deck = clip.track('DECK_LID').frames
    assert not np.allclose(deck[0],deck[18]) and np.allclose(deck[18],deck[72])
    np.testing.assert_allclose(deck[0],deck[-1])
  restored,_ = tl.Timeline.read(raw,meta,nodes)
  assert restored.tracks==t.tracks and restored.encode(nodes)==(raw,meta)
  assert kn5.write(model)==before


def test_motion_existing_nested_tracks_and_stale_metadata(rig):
  model,nodes = rig
  parent,child = nodes['ROOF_FRONT'],nodes['ROOF_REAR']
  model.root.children = [parent]
  parent.children.append(child)
  key = tl.Key((1.,.04,0.,20.,90.,50.,.5,2.,3.))
  t = tl.Timeline(10,20,{n.name:tl.Track({0:tl.Key(),10:key}) for n in (parent,child)})
  raw,meta = t.encode(nodes)
  clip = t.clip(nodes)
  poses = motion.pose(model,clip,10)
  np.testing.assert_allclose(poses[id(child.children[0])],
                             clip.local(child.name,10) @ clip.local(parent.name,10))
  imported,message = tl.Timeline.read(raw,meta.replace(b'"clip":"',b'"clip":"STALE'),nodes)
  assert len(imported.baked)==2 and not imported.tracks and 'changed' in message
  imported.edit(parent.name,parent)
  assert len(imported.tracks[parent.name].keys)==11
  child_raw = driver.read_ksanim(imported.encode(nodes)[0]).track(child.name)
  np.testing.assert_array_equal(clip.track(child.name).frames,child_raw.frames)
  with pytest.raises(ValueError):
    tl.Timeline.read(b'bad',None,nodes)


def test_motion_unbound_showroom_rate(rig,tmp_path):
  _,nodes = rig
  raw,meta = tl.Timeline(24,12,{'DOOR_LF':tl.Track()}).encode(nodes)
  path = tmp_path/'clip.ksanim'
  assert io.saved_fps(path,raw)==30
  (tmp_path/'clip.ksanim.acsdk.json').write_bytes(meta)
  assert io.saved_fps(path,raw)==12 and io.saved_fps(path,raw+b'changed')==30


@pytest.mark.parametrize('key',['SPEED','RPM','BRAKE','WIPERS_MODE','EXTRA_A','EXTRA_T'])
def test_motion_binding_modes_and_preservation(key):
  name = 'roof.ksanim'
  base = ('[ANIMATION_...]\r\nFILE = other.ksanim\r\nINPUT = EXTRA_A\r\n'
          '[OTHER]\r\nKEPT=1\r\n')
  _,low,high,_ = io.INPUTS[key]
  text = base
  for mode in ('Trigger','Progress','Loop','Trigger'):
    trigger = io.Trigger(key,mode,low,high if mode=='Progress' else 1.,True)
    text = io.bind(text,name,trigger,3.5)
    assert text.startswith(base) and text.count(name)==1
    assert io.read_binding(text,name)==trigger and io.bind(text,name,trigger,3.5)==text
    assert extra_animation.timing(text,name)==(3.5,mode=='Loop')
    if mode=='Progress':
      assert 'INPUT_AS_PROGRESS = 1' in text and 'INPUT_LUT' in text and 'THRESHOLD' not in text
      assert trigger.fraction((low+high)*.5)==pytest.approx(.5)
    else:
      assert 'INPUT_LUT' not in text and trigger.fraction(0)==1
  for bad in [text+text,text+'INPUT_LAG_UP=0.9\n',text+'ACTIVE=0\n',text+'INPUT=RPM\n']:
    with pytest.raises(ValueError):
      io.bind(bad,name,trigger,1)
    assert io.bind(bad,name,None,1)==bad
  with pytest.raises(ValueError):
    io.Trigger('SPEED','Progress',55,40).fields(2)


def test_motion_transaction_and_paths(tmp_path,monkeypatch):
  for bad in ('../clip','NUL','A\\bad','steer.ksanim','bad;name','C:/x'):
    with pytest.raises(ValueError):
      io.snapshot(tmp_path,bad)
  name = 'aero.ksanim'
  ini = tmp_path/io.CONFIG
  ini.parent.mkdir()
  old = b'\xef\xbb\xbf[ORIGINAL]\r\nKEPT=1\r\n'
  ini.write_bytes(old)
  original = io.snapshot(tmp_path,name)
  updates = io.changes(name,original,b'clip',b'keys',io.Trigger('SPEED','Progress',80,160),2.)
  assert updates[io.CONFIG].startswith(old)
  save = effects.save
  def locked(path,*args):
    if path==ini:
      raise PermissionError
    save(path,*args)
  monkeypatch.setattr(effects,'save',locked)
  with pytest.raises(PermissionError):
    io.write(tmp_path,name,original,updates)
  assert io.snapshot(tmp_path,name)==original
  ini.write_bytes(b'; external')
  with pytest.raises(ValueError,match='changed'):
    io.write(tmp_path,name,original,updates)
  assert ini.read_bytes()==b'; external'


def test_motion_timeline_mouse_edit_save_and_load(rig,tmp_path,monkeypatch):
  app = _qt_app()
  from PySide6 import QtCore as C,QtWidgets as W
  from PySide6.QtCore import Qt
  from PySide6.QtTest import QTest
  from acsdk.ui.motion_studio import MotionStudio
  model,nodes = rig
  original = kn5.write(model)
  monkeypatch.setattr(W.QMessageBox,'question',lambda *args:W.QMessageBox.Yes)
  d = MotionStudio(None,model,tmp_path)
  d.setAttribute(Qt.WA_DontShowOnScreen)
  try:
    d.show()
    app.processEvents()
    d.pick(nodes['DOOR_LF'].children[0])
    d.add_button.click()
    d.seek(18)
    for i,value in ((0,.45),(4,55),(8,1.3)):
      d.fields[i].setValue(value)
    track = lambda:d.timeline.tracks['DOOR_LF']
    assert track().keys[18].values==(.45,0,0,0,55,0,1,1,1.3)
    d.copy_button.click()
    d.seek(45)
    d.paste_button.click()
    d.delete_button.click()
    assert 45 not in track().keys
    d.undo()
    assert track().keys[18]==track().keys[45]
    d.redo()
    r = d.ruler
    def point(frame):
      return C.QPoint(r.x(frame),r.HEAD+r.ROW//2)
    QTest.mousePress(r.viewport(),Qt.LeftButton,Qt.NoModifier,point(18))
    QTest.mouseMove(r.viewport(),point(24))
    QTest.mouseRelease(r.viewport(),Qt.LeftButton,Qt.NoModifier,point(24))
    assert set(track().keys)=={0,24}
    d.start.setValue(6)
    assert set(track().keys)=={6,30}
    d.finish.setValue(54)
    assert set(track().keys)=={6,54}
    assert d.apply_preset('Folding roof',presets.suggest(nodes,'Folding roof'),0,90,True,True)
    assert len(d.timeline.names())==4 and d.trigger.key=='EXTRA_C'
    d.input.setCurrentText('Engine RPM')
    d.mode.setCurrentText('Progress')
    d.sim.setValue(500)
    assert 0<d.frame<d.timeline.end
    assert d.save(),d.status.text()
    raw = (tmp_path/'animations'/d.path).read_bytes()
    cfg = (tmp_path/io.CONFIG).read_text()
    assert io.read_binding(cfg,d.path).key=='RPM'
    assert len(driver.read_ksanim(raw).tracks)==4
    assert d.load(d.path) and len(d.timeline.tracks)==4
    assert kn5.write(model)==original
  finally:
    d.close()
    d.deleteLater()
    app.sendPostedEvents(d,C.QEvent.DeferredDelete)


def test_motion_quick_hinge_and_dirty_config(rig,tmp_path,monkeypatch):
  app = _qt_app()
  from PySide6 import QtCore as C,QtWidgets as W
  from acsdk.ui.effects_window import EffectsWindow
  from acsdk.ui.motion_studio import MotionStudio
  model,nodes = rig
  monkeypatch.setattr(W.QMessageBox,'question',lambda *args:W.QMessageBox.Yes)
  d = EffectsWindow(None,model,tmp_path)
  d.tabs.setCurrentIndex(2)
  def check(studio):
    assert studio.name=='TRUNK' and studio.timeline.tracks['TRUNK'].keys[30].values[3]==52
    assert studio.allow_bindings==(studio.path=='ext2.ksanim')
    assert studio.save()
  monkeypatch.setattr(MotionStudio,'exec',check)
  try:
    for i in [1,2]:
      if i==1:
        d.config.appendPlainText('; draft')
      else:
        d.config.setPlainText('')
      d.file.setCurrentText(f'ext{i}.ksanim')
      d.pick(nodes['TRUNK'])
      d.axis.setCurrentText('X')
      d.angle.setValue(52)
      d.open_timeline()
      assert (tmp_path/f'animations/ext{i}.ksanim.acsdk.json').exists()
      if i==1:
        assert not (tmp_path/io.CONFIG).exists()
        assert d.config.document().isModified() and 'draft' in d.config.toPlainText()
      else:
        assert 'EXTRA_B' in d.config.toPlainText()
  finally:
    d.close()
    d.deleteLater()
    app.sendPostedEvents(d,C.QEvent.DeferredDelete)


def test_motion_binding_only_preserves_baked_version(rig,tmp_path,monkeypatch):
  app = _qt_app()
  from PySide6 import QtCore as C,QtWidgets as W
  from acsdk.ui.motion_studio import MotionStudio
  model,nodes = rig
  monkeypatch.setattr(W.QMessageBox,'question',lambda *args:W.QMessageBox.Yes)
  path = tmp_path/'animations'/'extra.ksanim'
  path.parent.mkdir()
  frames = np.asarray([[0,0,0,1,dx,0,0,1,1,1] for dx in (0,1,2)],'<f4')
  raw = driver.write_ksanim(driver.KsAnim(2,[driver.AnimTrack('DOOR_LF',frames)]))
  path.write_bytes(raw)
  d = MotionStudio(None,model,tmp_path,filename=path.name)
  try:
    d.input.setCurrentText('Brake')
    d.save_button.click()
    assert path.read_bytes()==raw
    assert not list(path.parent.glob('*.json'))
    assert io.read_binding((tmp_path/io.CONFIG).read_text(),path.name).key=='BRAKE'
    d.convert()
    assert len(d.timeline.tracks['DOOR_LF'].keys)==3
  finally:
    d.close()
    d.deleteLater()
    app.sendPostedEvents(d,C.QEvent.DeferredDelete)
