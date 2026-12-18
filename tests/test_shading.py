import copy

import numpy as np

from acsdk import kn5, shading
from tests.test_effects import _qt_app


def test_face_checks_keep_source_ids_and_hide_illegal_indices(model):
  n = model.root.children[0]
  n.indices = np.array([0,2,1, 0,1,2, 1,1,1, 2,1,10, 0],np.uint16)
  raw = n.indices.copy()
  report,v,idx = shading.inspect_mesh(n,np.eye(4))
  assert report.flags.tolist()==[shading.REVERSED,0,shading.FLAT|shading.UV,shading.INVALID,shading.INVALID]
  assert report.count==4
  assert report.counts()==[2,1,0,1,1]
  assert idx.reshape(-1,3).tolist()==[[0,1,2],[0,2,1],[1,1,1]]
  assert report.face_ids.tolist()==[1,0,2]
  assert np.array_equal(n.indices,raw)


def test_non_finite_attributes_and_world_normals(model):
  n = model.root.children[0]
  v = n.vertices
  report,out,_ = shading.inspect_mesh(n,np.diag([2.,1.,1.,1.]))
  assert not report.count and np.allclose(out[0,3:6],[1/3,2/3,2/3])
  v['normal'][0] = 0
  v['uv'][1] = np.nan
  report,out,_ = shading.inspect_mesh(n,np.eye(4))
  assert report.flags[0]==shading.NORMAL|shading.UV and np.isfinite(out).all()
  v['pos'][1,0] = np.inf
  report,out,idx = shading.inspect_mesh(n,np.eye(4))
  assert report.flags[0]==shading.INVALID and not len(idx) and np.isfinite(out).all()


def test_shading_view_filter_focus_and_selection(model):
  app = _qt_app()
  from PySide6 import QtCore as C, QtWidgets as W
  from acsdk.ui.diagnostics import Diagnostics,LAYOUT,ISSUES
  a = model.root.children[0]
  b = copy.deepcopy(a)
  b.name = 'Bonnet'
  b.vertices['uv'][:] = 0
  model.root.children.append(b)
  before = kn5.write(model)
  parent = W.QWidget()
  parent.model = model
  parent.view = type('Camera',(),dict(yaw=.3,pitch=.6))()
  parent._selected_nodes = lambda:[a]
  d = Diagnostics(parent)
  try:
    assert d.node is a and not d.next_face.isEnabled()
    d.checks.setCurrentItem(d.checks.topLevelItem(5))
    d.only.setChecked(True)
    assert d.items[0].isHidden() and not d.items[1].isHidden()
    d.pick(b)
    assert d.view.mode==ISSUES and d.view.check==shading.UV
    d.next_face.click()
    assert d.view.marked==(1,0) and d.view.visible==[False,True]
    assert np.allclose(d.view.target,[1/3,1/3,1/3])
    d.modes.setCurrentIndex(LAYOUT)
    assert d.view.extent>=1
    d.pick(a)
    assert not d.items[0].isHidden() and d.view.marked is None
    assert kn5.write(model)==before
  finally:
    d.close()
    parent.deleteLater()
    app.sendPostedEvents(parent,C.QEvent.DeferredDelete)
