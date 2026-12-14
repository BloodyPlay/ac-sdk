import numpy as np

from acsdk import carphysics, wheelsetup
from tests.test_carphysics import CAR, SUSP, TYRES


def _data(tmp_path):
  (tmp_path / 'suspensions.ini').write_text(
    SUSP.replace('TRACK=1.6', 'TRACK=1.6 ; front track (m)'))
  (tmp_path / 'car.ini').write_text(CAR)
  (tmp_path / 'tyres.ini').write_text(TYRES)
  return wheelsetup.WheelSetup(str(tmp_path))


def test_read_values(tmp_path):
  ws = _data(tmp_path)
  assert ws.ok
  assert ws.get(wheelsetup.TRACK['FRONT']) == 1.6
  assert ws.get(wheelsetup.BODY[1]) == -0.2
  assert ws.outward('WHEEL', 'LF') == 0.02
  assert ws.outward('SUSP', 'RR') == 0.03      # -0.03 on the right is outwards
  assert ws.outward('WHEEL', 'RF') == 0.0      # missing key: 0


def test_edit_preview_then_save(tmp_path):
  ws = _data(tmp_path)
  ws.set_outward('WHEEL', 'RF', 0.05)
  ws.set(wheelsetup.TRACK['FRONT'], 1.62)
  ws.set(wheelsetup.BODY[1], -0.25)
  lay = ws.layout(with_sag=False)
  disk = carphysics.load_layout(str(tmp_path), with_sag=False)
  # Preview moved, files untouched until save
  assert lay.positions['WHEEL_RF'][0] < disk.positions['WHEEL_RF'][0] - 0.05
  assert ws.dirty == {'suspensions.ini', 'car.ini'}
  assert ws.save() == ['car.ini', 'suspensions.ini']
  saved = carphysics.load_layout(str(tmp_path), with_sag=False)
  for k, v in lay.positions.items():
    np.testing.assert_allclose(saved.positions[k], v)
  text = (tmp_path / 'suspensions.ini').read_text()
  assert 'TRACK=1.62 ; front track (m)' in text
  assert 'WHEEL_RF=-0.05' in text
  assert 'GRAPHICS_OFFSET=0,-0.25,0.1' in (tmp_path / 'car.ini').read_text()
  assert (tmp_path / 'car.ini.bak').read_text() == CAR


def test_unchanged_value_is_not_dirty(tmp_path):
  ws = _data(tmp_path)
  assert not ws.set(wheelsetup.TRACK['FRONT'], 1.6)
  assert ws.dirty == set()


def test_no_data(tmp_path):
  ws = wheelsetup.WheelSetup(str(tmp_path))
  assert not ws.ok
  assert ws.missing_files() == ['suspensions.ini', 'car.ini']
