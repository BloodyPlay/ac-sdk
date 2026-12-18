import os
import sys

import numpy as np
import pytest

from acsdk import convert, kn5, orient

needs_gl = pytest.mark.skipif(
  sys.platform.startswith('linux') and not (
    os.getenv('DISPLAY') or os.getenv('WAYLAND_DISPLAY')),
  reason='Requires a desktop')


def _cube(name, centre, size=0.4, inside_out=False):
  """A closed box, 24 vertices (flat normals), outward unless inside_out."""
  s = size / 2
  pos, nrm, idx = [], [], []
  for axis in range(3):
    for sign in (1, -1):
      n = np.zeros(3)
      n[axis] = sign
      u = np.zeros(3)
      u[(axis + 1) % 3] = 1
      v = np.cross(n, u)
      base = len(pos)
      for a, b in ((-1, -1), (1, -1), (1, 1), (-1, 1)):
        pos.append(n * s + u * a * s + v * b * s)
        nrm.append(n)
      idx += [base, base + 1, base + 2, base, base + 2, base + 3]
  pos = np.array(pos, np.float32) + np.array(centre, np.float32)
  nrm = np.array(nrm, np.float32)
  idx = np.array(idx, np.uint32).reshape(-1, 3)
  if inside_out:
    idx = idx[:, [0, 2, 1]]
    nrm = -nrm
  return convert.make_mesh_node(name, pos, nrm, np.zeros((len(pos), 2), np.float32),
                                idx.reshape(-1), 0)


def _node(name, matrix, children):
  return kn5.Node(kn5.NODE, name, matrix=np.asarray(matrix, np.float32),
                  children=children)


def _model():
  mirror = np.diag([-1.0, 1, 1, 1])
  mirror[3, :3] = (-1.0, 0, 0)
  good = _cube('GOOD', (1.0, 0, 0))
  bad = _cube('BAD', (0, 0, 1.0), inside_out=True)
  # Correct in its own space; the mirrored parent turns it inside out
  # unless the engine compensates for mirroring.
  mirrored = _cube('MIRRORED', (1.0, 0, 0))
  root = _node('root', np.identity(4), [
    _node('g', np.identity(4), [good]),
    _node('b', np.identity(4), [bad]),
    _node('m', mirror, [mirrored]),
    _node('WHEEL_LF', mirror, [_cube('KEPT', (0, 0, -1.0))]),
  ])
  return kn5.KN5(root=root, materials=[kn5.Material('m')])


def _world(model):
  out = {}
  for n, w, _p in model.meshes():
    p = n.vertices['pos'].astype(np.float64) @ w[:3, :3] + w[3, :3]
    nr = n.vertices['normal'].astype(np.float64) @ w[:3, :3]
    out[n.name] = (p, nr)
  return out


def test_remove_mirrors_keeps_the_world_and_the_kept_nodes():
  model = _model()
  before = _world(model)
  done = orient.remove_mirrors(model, keep={'WHEEL_LF'})
  assert done == ['m']
  after = _world(model)
  for name in before:
    np.testing.assert_allclose(after[name][0], before[name][0], atol=1e-6)
    np.testing.assert_allclose(after[name][1], before[name][1], atol=1e-6)
  dets = {p.split('/')[-2]: np.linalg.det(w[:3, :3]) for _n, w, p in model.meshes()}
  assert dets['m'] > 0 and dets['WHEEL_LF'] < 0


def test_components_split_pieces():
  tris = np.array([[0, 1, 2], [2, 1, 3], [4, 5, 6]])
  labels = orient._components(tris, 7)
  assert labels[0] == labels[1] != labels[2]


@needs_gl
def test_fix_inside_out_with_gl():
  pytest.importorskip('PySide6')
  from PySide6 import QtWidgets
  app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
  model = _model()
  before = _world(model)
  report = orient.fix_inside_out(model, orient.offscreen_render,
                                 directions_count=26, resolution=256)
  flipped = {p.split('/')[-1] for p, *_ in report.flipped}
  assert flipped == {'BAD'}
  assert report.unmirrored == ['m']
  assert [p.split('/')[-1] for p in report.still_mirrored] == ['KEPT']
  # every visible cube now shows its front from outside, normals outward
  for n, w, _p in model.meshes():
    if n.name == 'KEPT':
      continue
    p = n.vertices['pos'].astype(np.float64) @ w[:3, :3] + w[3, :3]
    nr = n.vertices['normal'].astype(np.float64) @ w[:3, :3]
    t = n.indices.astype(np.int64).reshape(-1, 3)
    geo = np.cross(p[t[:, 1]] - p[t[:, 0]], p[t[:, 2]] - p[t[:, 0]])
    out = p[t].mean(axis=1) - p.mean(axis=0)
    assert (np.einsum('ij,ij->i', geo, out) > 0).all(), n.name
    assert (np.einsum('ij,ij->i', nr[t[:, 0]], out) > 0).all(), n.name
  np.testing.assert_allclose(_world(model)['GOOD'][0], before['GOOD'][0])
  again = orient.fix_inside_out(model, orient.offscreen_render,
                                directions_count=26, resolution=256)
  assert again.flipped == [] and again.unmirrored == []
  app.processEvents()


@needs_gl
def test_fix_command_in_editor(monkeypatch):
  pytest.importorskip('PySide6')
  pytest.importorskip('OpenGL')
  from acsdk.ui.editor import Editor, QtWidgets, configure_opengl
  if not QtWidgets.QApplication.instance():
    configure_opengl()
  app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
  editor = Editor()
  shown = []
  monkeypatch.setattr(QtWidgets.QMessageBox, 'exec', lambda box: shown.append(box.text()))
  monkeypatch.setattr(editor, '_error', lambda *a: pytest.fail(str(a)))
  try:
    editor._set_model(_model(), 'x.kn5', 'kn5', set())
    before = kn5.write(editor.model)
    assert editor.view.cull_back
    editor.fix_inside_out()
    assert 'Turned 6 surface' in shown[0]   # 6 faces, separate pieces and editor.dirty
    editor.fix_inside_out()
    assert 'Nothing to fix' in shown[1]
    after = kn5.write(editor.model)
    assert before != after
    editor.a_undo.trigger()
    assert kn5.write(editor.model) == before
    editor.a_redo.trigger()
    assert kn5.write(editor.model) == after
  finally:
    editor._set_dirty(False)
    editor.close()
    app.processEvents()


@needs_gl
def test_import_orientation(tmp_path, monkeypatch):
  pytest.importorskip('PySide6')
  pytest.importorskip('OpenGL')
  from acsdk.ui.editor import Editor, QtWidgets, QtCore, configure_opengl
  if not QtWidgets.QApplication.instance():
    configure_opengl()
  app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
  settings = QtCore.QSettings(str(tmp_path / 'prefs.ini'), QtCore.QSettings.IniFormat)
  monkeypatch.setattr(QtCore, 'QSettings', lambda *args: settings)
  e = Editor()
  prompts = []
  def respond(box):
    prompts.append(box.text())
    if len(prompts) == 1:
      box.defaultButton().click()
    return 0
  monkeypatch.setattr(QtWidgets.QMessageBox, 'exec', respond)
  try:
    assert e.a_auto_orient.isChecked() and 'On' in e.a_auto_orient.text()
    original = kn5.write(_model())
    e._import_model(_model(), 'x.kn5', 'kn5', set())
    fixed = kn5.write(e.model)
    assert len(prompts) == 1 and '6' in prompts[0] and 'normal' in prompts[0]
    assert e.dirty and fixed != original
    e.a_undo.trigger()
    assert not e.dirty and kn5.write(e.model) == original
    e.a_redo.trigger()
    assert kn5.write(e.model) == fixed
    e._import_model(kn5.read(fixed), 'ok.kn5', 'kn5', set())
    assert len(prompts) == 1 and not e.dirty
    e._import_model(_model(), 'x.fbx', 'fbx', set())
    assert len(prompts) == 2 and kn5.write(e.model) == original and not e.dirty
    e.a_auto_orient.trigger()
    assert 'Off' in e.a_auto_orient.text() and not settings.value('auto_orient', True, type=bool)
    e._import_model(_model(), 'x.fbx', 'fbx', set(), keep_camera=True)
    assert len(prompts) == 2 and kn5.write(e.model) == original
    e.a_auto_orient.trigger()
    def fail(*args):
      raise RuntimeError('No GL')
    monkeypatch.setattr(orient, 'offscreen_render', fail)
    e._import_model(_model(), 'bad.kn5', 'kn5', set())
    assert kn5.write(e.model) == original and not e.dirty
    assert any('No GL' in msg for _, msg, _ in e.import_notes)
  finally:
    e._set_dirty(False)
    e.close()
    app.processEvents()
