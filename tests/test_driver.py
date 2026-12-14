import os
import sys

import numpy as np
import pytest

from acsdk import driver, kn5


def _m(t, rot_x_deg=0.0):
  m = np.identity(4)
  a = np.radians(rot_x_deg)
  m[1:3, 1:3] = [[np.cos(a), np.sin(a)], [-np.sin(a), np.cos(a)]]
  m[3, :3] = t
  return m.astype(np.float32)


def driver_model():
  """A tiny skinned driver: one quad bound to DRIVER:RIG_Center."""
  v = np.zeros(4, kn5.SKINNED_VERTEX_DTYPE)
  v['pos'] = [(-.1, 0, 0), (.1, 0, 0), (.1, .5, 0), (-.1, .5, 0)]
  v['normal'] = (0, 0, 1)
  v['tangent'] = (1, 0, 0)
  v['weights'] = (1, 0, 0, 0)
  bind = _m((0, 0.4, 0))               # bone at 0.4 in the bind pose
  mesh = kn5.Node(kn5.SKINNED_MESH, 'DRIVER:suit', vertices=v,
                  indices=np.array([0, 1, 2, 0, 2, 3], np.uint16),
                  bones=[kn5.Bone('DRIVER:RIG_Center', np.linalg.inv(bind))])
  centre = kn5.Node(kn5.NODE, 'DRIVER:RIG_Center', matrix=bind)
  root = kn5.Node(kn5.NODE, 'DRIVER:DRIVER', matrix=_m((0, 0, 0)),
                  children=[centre, kn5.Node(kn5.NODE, 'DRIVER:suit_grp',
                                             matrix=_m((0, 0, 0)),
                                             children=[mesh])])
  fbx = kn5.Node(kn5.NODE, 'FBX: driver.FBX', matrix=_m((0, 0, 0)),
                 children=[root])
  return kn5.KN5(root=fbx, materials=[kn5.Material('RT_DriverSuit')])


def car_folder(tmp_path, root=(0.38, -0.07, 0.1)):
  (tmp_path / 'data').mkdir(exist_ok=True)
  (tmp_path / 'animations').mkdir(exist_ok=True)
  (tmp_path / 'data' / 'driver3d.ini').write_text(
    '[MODEL]\nNAME=driver_501\n\n[STEER_ANIMATION]\nNAME=steer.ksanim\n')
  knh = driver.KnhNode('SCENE_ROOT', _m((0, 0, 0)), [
    driver.KnhNode('DRIVER:DRIVER', _m((0.08, -0.16, 0.0), 3), [
      driver.KnhNode('DRIVER:RIG_Center', _m((0, 0.3, 0), -40))])])
  (tmp_path / driver.KNH).write_bytes(driver.write_knh(knh))
  frames = 5
  rootf = np.tile([0, 0, 0, 1, *root, 1, 1, 1], (frames, 1)).astype(np.float32)
  s = np.sin(np.radians(-20)); c = np.cos(np.radians(-20))
  centre = np.tile([s, 0, 0, c, 0, 0.32, 0, 1, 1, 1], (frames, 1)).astype(np.float32)
  anim = driver.KsAnim(2, [driver.AnimTrack('DRIVER:DRIVER', rootf),
                           driver.AnimTrack('DRIVER:RIG_Center', centre)])
  (tmp_path / 'animations' / 'steer.ksanim').write_bytes(driver.write_ksanim(anim))
  return tmp_path


def test_files_round_trip(tmp_path):
  folder = car_folder(tmp_path)
  for name, read, write in ((driver.KNH, driver.read_knh, driver.write_knh),
                            ('animations/steer.ksanim', driver.read_ksanim,
                             driver.write_ksanim)):
    data = (folder / name).read_bytes()
    assert write(read(data)) == data


def test_ksanim_quaternion_matches_matrix():
  q = (np.sin(np.radians(-20)), 0, 0, np.cos(np.radians(-20)))
  np.testing.assert_allclose(driver.trs_matrix(q, (1, 2, 3)), _m((1, 2, 3), -40),
                             atol=1e-6)


def test_position_comes_from_the_steer_animation(tmp_path):
  cd = driver.CarDriver.load(str(car_folder(tmp_path)))
  assert cd.problems == []
  np.testing.assert_allclose(cd.position(), (0.38, -0.07, 0.1), atol=1e-6)


def test_move_preview_and_save(tmp_path):
  folder = car_folder(tmp_path)
  cd = driver.CarDriver.load(str(folder))
  model = driver_model()
  before = np.concatenate([p for _n, p, _r, _t in driver.posed_driver(model, cd)])
  delta = np.array([0.02, -0.03, -0.05])
  moved = cd.moved(delta)
  np.testing.assert_allclose(cd.position(), (0.38, -0.07, 0.1), atol=1e-6)
  after = np.concatenate([p for _n, p, _r, _t in driver.posed_driver(model, moved)])
  np.testing.assert_allclose(after - before, np.tile(delta, (len(after), 1)), atol=1e-6)
  # Posed by the animation (not the knh): vertex -> bone space -> RIG_Center
  # keyed at 0.32 with -40 deg about X -> root keyed at (0.38, -0.07, 0.1)
  expect = np.array([-.1, -.4, 0, 1]) @ _m((0, 0.32, 0), -40) @ \
    _m((0.38, -0.07, 0.1))
  np.testing.assert_allclose(before[0], expect[:3], atol=1e-5)
  old_anim = (folder / 'animations/steer.ksanim').read_bytes()
  written = moved.save()
  assert sorted(written) == sorted([driver.KNH, os.path.join('animations', 'steer.ksanim')])
  assert (folder / 'animations/steer.ksanim.bak').read_bytes() == old_anim
  again = driver.CarDriver.load(str(folder))
  np.testing.assert_allclose(again.position(), (0.40, -0.10, 0.05), atol=1e-6)
  centre = again.anims['steer.ksanim'].track('DRIVER:RIG_Center').frames
  np.testing.assert_array_equal(centre, cd.anims['steer.ksanim'].track(
    'DRIVER:RIG_Center').frames)


def test_missing_files_are_reported(tmp_path):
  (tmp_path / 'data').mkdir()
  (tmp_path / 'data' / 'driver3d.ini').write_text(
    '[MODEL]\nNAME=x\n[STEER_ANIMATION]\nNAME=steer.ksanim\n')
  cd = driver.CarDriver.load(str(tmp_path))
  assert not cd.ok
  assert any('driver_base_pos.knh' in p for p in cd.problems)
  assert any('steer.ksanim' in p for p in cd.problems)


def test_find_driver_model_falls_back(tmp_path):
  d = tmp_path / 'content' / 'driver'
  d.mkdir(parents=True)
  (d / 'driver.kn5').write_bytes(b'')
  path, fallback = driver.find_driver_model(str(tmp_path), 'driver_501')
  assert path.endswith('driver.kn5') and fallback
  (d / 'driver_501.kn5').write_bytes(b'')
  path, fallback = driver.find_driver_model(str(tmp_path), 'driver_501')
  assert path.endswith('driver_501.kn5') and not fallback


@pytest.mark.skipif(sys.platform.startswith('linux') and not (
  os.getenv('DISPLAY') or os.getenv('WAYLAND_DISPLAY')), reason='Requires a desktop')
def test_driver_window_in_editor(tmp_path, monkeypatch):
  pytest.importorskip('PySide6')
  pytest.importorskip('OpenGL')
  from acsdk import carfolder, viewer
  from acsdk.ui.editor import Editor, QtWidgets, configure_opengl
  from tests.test_carbase import _car_model
  if not QtWidgets.QApplication.instance():
    configure_opengl()
  app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
  ac = tmp_path / 'ac'
  folder = ac / 'content' / 'cars' / 'car'
  folder.mkdir(parents=True)
  (ac / 'content' / 'driver').mkdir()
  kn5.write(driver_model(), str(ac / 'content' / 'driver' / 'driver.kn5'))
  car_folder(folder)
  source = folder / 'car.kn5'
  kn5.write(_car_model(), source)
  (folder / 'data' / 'lods.ini').write_text('[LOD_0]\nFILE=car.kn5\n')
  editor = Editor()
  monkeypatch.setattr(editor, '_error', lambda *args: pytest.fail(str(args)))
  monkeypatch.setattr(editor, '_check_car_health', lambda *a, **k: None)

  def driver_verts():
    b = next(b for b in editor.view.scene.batches
             if b.ranges[0][0] == viewer.DRIVER_RANGE)
    return b.vertices[:, :3].copy()
  try:
    editor.car = carfolder.CarProject.open_folder(str(folder))
    editor.car.model_file = source.name
    editor._set_model(kn5.read(str(source)), str(source), 'kn5', set())
    assert editor.a_driver.isEnabled()
    assert 'driver.kn5 instead' in editor._driver_note
    before = driver_verts()
    editor.open_driver_window()
    w = editor.driver_window
    w.rows[1].spin.setValue(-30)                 # 30 mm lower
    editor._driver_timer.timeout.emit()
    np.testing.assert_allclose(driver_verts() - before,
                               np.tile([0, -0.03, 0], (len(before), 1)), atol=1e-6)
    assert not (folder / 'animations' / 'steer.ksanim.bak').exists()
    assert w.save()
    assert (folder / 'animations' / 'steer.ksanim.bak').exists()
    np.testing.assert_allclose(editor.car_driver.position(), (0.38, -0.10, 0.1),
                               atol=1e-6)
    np.testing.assert_allclose(driver_verts() - before,
                               np.tile([0, -0.03, 0], (len(before), 1)), atol=1e-6)
    editor.a_show_driver.setChecked(False)
    editor._toggle_driver(False)
    assert not any(b.ranges[0][0] == viewer.DRIVER_RANGE
                   for b in editor.view.scene.batches)
  finally:
    if editor.driver_window is not None:
      editor.driver_window.hide()
    editor._set_dirty(False)
    editor.close()
    app.processEvents()
