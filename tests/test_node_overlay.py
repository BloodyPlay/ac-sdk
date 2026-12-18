import numpy as np

from acsdk import kn5, motion
from tests.test_effects import _qt_app


def dispose(app,dialog):
  from PySide6.QtCore import QEvent
  dialog.close()
  dialog.deleteLater()
  app.sendPostedEvents(dialog,QEvent.DeferredDelete)


def transform(name, x=0, children=()):
  matrix = np.eye(4)
  matrix[3,0] = x
  return kn5.Node(kn5.NODE, name, matrix=matrix, children=list(children))


def test_animated_origins_and_axis_hit_area(model):
  app = _qt_app()
  from types import SimpleNamespace
  from PySide6.QtCore import QPointF
  from acsdk.ui.node_overlay import _origins, _project
  mesh = model.root.children[0]
  part = transform('Part', .4, [mesh])
  group = transform('Door', .1, [part])
  model.root.children = [group]
  scene = SimpleNamespace(model=model, mesh_offsets={id(mesh):(.1,0,0)})
  origins = _origins(scene, [])
  vp = np.eye(4)
  handles = _project(origins,vp,400,300,30,False,set())
  assert len(handles)==1 and handles[0].nodes[0] is group
  h = handles[0]
  assert h.center==QPointF(240,150)
  assert h.distance(QPointF(269,157))==7
  assert h.distance(QPointF(280,150))==10
  assert len(_project(origins,vp,400,300,30,False,{id(part)}))==2
  assert not _project(origins,-vp,400,300,30,True,set())
  clip = motion.create(group,'Z',90,[0,0,0],False)
  poses = _origins(scene, [(clip,30)])
  moved = _project(poses,vp,400,300,30,True,set())
  tip = next(h for h in moved if h.nodes[0] is part)
  assert np.allclose(tip.center.toTuple(),(240,90))
  assert np.isclose(max((t-tip.center).manhattanLength() for t in tip.tips),30)


def test_click_cycles_and_alt_picks_geometry(model,tmp_path,monkeypatch):
  app = _qt_app()
  from PySide6.QtCore import Qt, QPoint
  from PySide6.QtTest import QTest
  from acsdk.ui.effects_window import EffectsWindow
  mesh = model.root.children[0]
  part = transform('Panel', .6, [mesh])
  door = transform('DOOR_LF',0,[part])
  empty = transform('Pivot')
  model.root.children = [door,empty]
  before = kn5.write(model)
  d = EffectsWindow(None,model,tmp_path)
  try:
    d.tabs.setCurrentIndex(2)
    d.file.setCurrentText('ext1.ksanim')
    d.view.resize(800,600)
    d.view.frame()
    d.handles.sync()
    assert len(d.handles.handles)==1
    h = d.handles.handles[0]
    point = max(h.tips,key=lambda tip:(tip-h.center).manhattanLength()).toPoint()
    monkeypatch.setattr(d.view,'_pick',lambda p:mesh)
    def click(mod=Qt.NoModifier):
      QTest.mouseClick(d.view,Qt.LeftButton,mod,point)
    click()
    assert d.node.currentText()==door.name and d.view.selected=={0}
    click()
    assert d.node.currentText()==empty.name and not d.view.selected
    assert d.save_motion.isEnabled() and 'no child meshes' in d.status.text()
    click(Qt.AltModifier)
    assert d.node.currentText()==part.name and d.up_node.isEnabled()
    d.up_node.click()
    assert d.node.currentText()==door.name
    d.origins.setChecked(True)
    d.handle_size.setValue(28)
    assert d.handles.radius==28 and len(d.handles.handles)==2
    QTest.mousePress(d.view,Qt.LeftButton,Qt.NoModifier,point)
    QTest.mouseMove(d.view,point+QPoint(40,0))
    QTest.mouseRelease(d.view,Qt.LeftButton,Qt.NoModifier,point+QPoint(40,0))
    assert d.node.currentText()==door.name
    d.empties.setChecked(False)
    click()
    assert d.node.currentText()==part.name
    d.empties.setChecked(True)
    d.tabs.setCurrentIndex(0)
    assert d.handles.isHidden() and not d.view.selected
    assert kn5.write(model)==before
  finally:
    dispose(app,d)


def test_no_track_for_ambiguous_empty_or_root_mesh(model,tmp_path):
  app = _qt_app()
  from acsdk.ui.effects_window import EffectsWindow
  mesh = model.root.children[0]
  a = transform('Empty')
  model.root.children.extend([a,transform('Empty')])
  d = EffectsWindow(None,model,tmp_path)
  try:
    d.tabs.setCurrentIndex(2)
    d.pick(a)
    assert d.handles.selected=={id(a)}
    assert not d.save_motion.isEnabled() and not d.clip
    d.pick(mesh)
    assert d.view.selected=={0}
    assert not d.save_motion.isEnabled() and not d.clip
  finally:
    dispose(app,d)
