import numpy as np

from acsdk import carphysics

SUSP = """[BASIC]
WHEELBASE=3.0
CG_LOCATION=0.6

[FRONT]
TRACK=1.6
BASEY=-0.1

[REAR]
TRACK=1.5
BASEY=-0.12

[GRAPHICS_OFFSETS]
WHEEL_LF=0.02
SUSP_RR=-0.03
"""
CAR = "[BASIC]\nGRAPHICS_OFFSET=0,-0.2,0.1\n"
TYRES = """[COMPOUND_DEFAULT]
INDEX=1
[FRONT]
RADIUS=0.30
WIDTH=0.2
[FRONT_1]
RADIUS=0.34
WIDTH=0.25
[REAR_1]
RADIUS=0.35
WIDTH=0.3
"""


def test_layout(tmp_path):
  (tmp_path / 'suspensions.ini').write_text(SUSP)
  (tmp_path / 'car.ini').write_text(CAR)
  (tmp_path / 'tyres.ini').write_text(TYRES)
  lay = carphysics.load_layout(str(tmp_path), front_sign=1, with_sag=False)
  cg = np.array([0, 0.2, -0.1])
  np.testing.assert_allclose(lay.cg, cg)
  # front axle 3.0 * (1 - 0.6) = 1.2 ahead of the CG, rear 1.8 behind
  np.testing.assert_allclose(lay.positions['WHEEL_LF'],
                             cg + [0.8 + 0.02, -0.1, 1.2])
  np.testing.assert_allclose(lay.positions['SUSP_RR'],
                             cg + [-0.75 - 0.03, -0.12, -1.8])
  assert lay.tyres == {'front': (0.34, 0.25), 'rear': (0.35, 0.3)}
  assert lay.missing == []
  back = carphysics.load_layout(str(tmp_path), front_sign=-1, with_sag=False)
  assert back.positions['WHEEL_LF'][2] < back.positions['WHEEL_LR'][2]
  assert len(carphysics.ghost_tyres(lay)) == 4


def test_missing_data(tmp_path):
  assert carphysics.load_layout(str(tmp_path)) is None
  (tmp_path / 'suspensions.ini').write_text('[BASIC]\nWHEELBASE=2.5\n')
  lay = carphysics.load_layout(str(tmp_path))
  assert 'car.ini: [BASIC] GRAPHICS_OFFSET' in lay.missing
  assert 'suspensions.ini: [FRONT] TRACK' in lay.missing


def test_static_sag(tmp_path):
  (tmp_path / 'suspensions.ini').write_text(
    SUSP.replace('BASEY=-0.1\n', 'BASEY=-0.1\nSPRING_RATE=100000\nHUB_MASS=50\n'))
  (tmp_path / 'car.ini').write_text(CAR + 'TOTALMASS=1000\n')
  lay = carphysics.load_layout(str(tmp_path), with_sag=True)
  # front corner: (1000 * 0.6 / 2 - 50) kg * 9.81 / 100000 N/m = 0.02453 m
  assert abs(lay.values['FRONT/SAG'] - 0.02453) < 1e-5
  assert abs(lay.positions['WHEEL_LF'][1] - (0.2 - 0.1 + 0.02453)) < 1e-5
  plain = carphysics.load_layout(str(tmp_path), with_sag=False)
  assert abs(plain.positions['WHEEL_LF'][1] - (0.2 - 0.1)) < 1e-5
  assert lay.values['REAR/SAG'] == 0.0      # no spring rate given


def test_pitch(tmp_path):
  (tmp_path / 'suspensions.ini').write_text(SUSP)
  (tmp_path / 'car.ini').write_text(CAR + 'GRAPHICS_PITCH_ROTATION=-1\n')
  lay = carphysics.load_layout(str(tmp_path), with_sag=False)
  a = np.radians(1.0)
  y, z = -0.1, 1.2           # front wheel relative to the CG
  expect = np.array([0.2 + (y * np.cos(a) - z * np.sin(a)),
                     -0.1 + (y * np.sin(a) + z * np.cos(a))])
  np.testing.assert_allclose(lay.positions['WHEEL_LF'][1:], expect, atol=1e-9)
