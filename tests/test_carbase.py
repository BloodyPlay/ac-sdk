import json
import os

import numpy as np
import pytest

from acsdk import acdfile, carbase, carcheck, carphysics, kn5
from acsdk.acdata import IniDoc
from acsdk import convert
from tests.test_carcheck import _car


def _car_model():
  model = _car()
  pos = np.array([[x, y, z] for x in (-0.9, 0.9) for y in (0.2, 1.3)
                  for z in (-2.2, 2.2)], np.float32)
  idx = np.array([0, 1, 3, 0, 3, 2, 4, 6, 7, 4, 7, 5], np.uint32)
  body = convert.make_mesh_node('BODY', pos, pos / 2, np.zeros((8, 2),
                                np.float32), idx, 0)
  model.root.children.append(body)
  return model

DONOR = {
  'car.ini': b'[HEADER]\nVERSION=2\n[INFO]\nSCREEN_NAME=Donor\n[BASIC]\n'
             b'GRAPHICS_OFFSET=0,-0.5,0\nGRAPHICS_PITCH_ROTATION=1\n'
             b'TOTALMASS=1400\nINERTIA=1.8,1.2,4.5\n[CONTROLS]\nSTEER_LOCK=400\n'
             b'STEER_RATIO=15\n[FUEL]\nMAX_FUEL=60\n',
  'suspensions.ini': b'[BASIC]\nWHEELBASE=2.5\nCG_LOCATION=0.55\n'
                     b'[FRONT]\nTRACK=1.5\nBASEY=-0.10\nSPRING_RATE=80000\n'
                     b'HUB_MASS=40\n[REAR]\nTRACK=1.5\nBASEY=-0.12\n'
                     b'SPRING_RATE=70000\nHUB_MASS=40\n[GRAPHICS_OFFSETS]\n'
                     b'WHEEL_LF=0.02\n',
  'tyres.ini': b'[FRONT]\nNAME=Street\nRADIUS=0.30\nRIM_RADIUS=0.20\nWIDTH=0.2\n'
               b'[REAR]\nRADIUS=0.30\nWIDTH=0.2\n[FRONT_1]\nRADIUS=0.31\n',
  'engine.ini': b'[HEADER]\nPOWER_CURVE=power.lut\n[ENGINE_DATA]\nLIMITER=7000\n',
  'drivetrain.ini': b'[TRACTION]\nTYPE=RWD\n[GEARS]\nCOUNT=6\n',
  'brakes.ini': b'[DATA]\nMAX_TORQUE=2000\n',
  'aero.ini': b'[HEADER]\nVERSION=3\n',
  'lods.ini': b'[LOD_0]\nFILE=donor.kn5\nIN=0\nOUT=500\n[LOD_1]\nFILE=x.kn5\n',
  'lights.ini': b'[HEADER]\nVERSION=3\n[LIGHT_0]\nNAME=DONOR_LIGHT\n'
                b'[LIGHT_1]\nNAME=BODY\n[BRAKE_0]\nNAME=NOPE\n',
  'digital_instruments.ini': b'[LED_0]\nOBJECT_NAME=X\n',
}


def _donor(tmp_path, packed_as=None):
  d = tmp_path / 'donor_car'
  d.mkdir()
  key = acdfile.new_crypt_key(packed_as or 'donor_car')
  (d / 'data.acd').write_bytes(acdfile.write_bytes(DONOR, key))
  return d


def test_reads_acd_and_falls_back_to_kn5_name(tmp_path):
  d = _donor(tmp_path, 'orig_name')
  with pytest.raises(carbase.BaseError):
    carbase.read_donor(d)
  (d / 'orig_name.kn5').write_bytes(b'x')
  files, src = carbase.read_donor(d)
  assert files['car.ini'] == DONOR['car.ini'] and 'orig_name' in src


def test_build_fits_wheels_and_writes_everything(tmp_path):
  model = _car_model()
  donor = _donor(tmp_path)
  car = tmp_path / 'my_car'
  (car / 'ui').mkdir(parents=True)
  (car / 'ui' / 'ui_car.json').write_text('{"name": "Mine", "year": null}')
  (car / 'data').mkdir()
  (car / 'data' / 'lods.ini').write_text('[LOD_0]\nFILE=my_car.kn5\n')
  assert any(lv == 'error' for lv, _ in carbase.check_folder(car))
  kn5.write(model, str(car / 'my_car.kn5'))

  rep = carbase.build_base(model, car, donor, 'my_car.kn5')
  assert rep['backup'] and os.path.isdir(rep['backup'])
  assert carbase.check_folder(car) == []

  report = carcheck.analyze(model)
  lay = carphysics.load_layout(str(car / 'data'),
                               carphysics.front_sign_of(report))
  for c in carcheck.CORNERS:
    want = report.slot('WHEEL_' + c).position
    assert np.allclose(lay.positions['WHEEL_' + c], want, atol=1e-3), c

  data = car / 'data'
  assert IniDoc.load(data / 'lods.ini').sections == ['LOD_0']
  assert IniDoc.load(data / 'car.ini').get('INFO', 'SCREEN_NAME') == 'Mine'
  lights = IniDoc.load(data / 'lights.ini').sections
  assert 'LIGHT_0' in lights and 'LIGHT_1' not in lights \
    and 'BRAKE_0' not in lights
  assert IniDoc.load(data / 'tyres.ini').get('FRONT_1', 'RADIUS') == \
    IniDoc.load(data / 'tyres.ini').get('FRONT', 'RADIUS')
  assert b'LED_0' not in (data / 'digital_instruments.ini').read_bytes()
  assert kn5.read(str(car / 'collider.kn5')).meshes()
  assert json.loads((car / 'ui' / 'ui_car.json').read_text())['year']
  assert (car / 'body_shadow.png').is_file()


def test_damage_objects_and_collider(tmp_path):
  model = _car_model()
  donor = _donor(tmp_path)
  car = tmp_path / 'c2'
  car.mkdir()
  DONOR_EXTRA = dict(DONOR)
  DONOR_EXTRA['damage.ini'] = (b'[DAMAGE]\nINITIAL_LEVEL=20\n[VISUAL_OBJECT_0]\n'
                               b'NAME=donor_bumper ; x\n[VISUAL_OBJECT_1]\n'
                               b'NAME=BODY\n')
  (donor / 'data.acd').write_bytes(acdfile.write_bytes(
    DONOR_EXTRA, acdfile.new_crypt_key('donor_car')))
  # an old broken data folder is reported
  (car / 'data').mkdir()
  (car / 'data' / 'damage.ini').write_text('[VISUAL_OBJECT_0]\nNAME=nope\n')
  (car / 'data' / 'colliders.ini').write_text('[COLLIDER_0]\nCENTER=0,0,0\n')
  bad = carbase.missing_references(model, car)
  assert sum(lv == 'error' for lv, _ in bad) == 2

  carbase.build_base(model, car, donor, 'c2.kn5')
  assert carbase.missing_references(model, car) == []
  dmg = IniDoc.load(car / 'data' / 'damage.ini')
  assert dmg.get('VISUAL_OBJECT_0', 'NAME').startswith('BODY')
  assert 'VISUAL_OBJECT_1' not in dmg.sections
  col = IniDoc.load(car / 'data' / 'colliders.ini')
  centre = [float(v) for v in col.get('COLLIDER_0', 'CENTRE').split(',')]
  size = [float(v) for v in col.get('COLLIDER_0', 'SIZE').split(',')]
  off = [float(v) for v in IniDoc.load(car / 'data' / 'car.ini')
         .get('BASIC', 'GRAPHICS_OFFSET').split(',')]
  # box bottom in model space is above the tyre contact patch (y=0)
  assert centre[1] - off[1] - size[1] / 2 >= 0.09


def test_clean_base(tmp_path):
  model = _car_model()
  car = tmp_path / 'clean_car'
  car.mkdir()
  (car / 'animations').mkdir()
  (car / 'animations' / 'steer.ksanim').write_bytes(b'x')
  kn5.write(model, str(car / 'clean_car.kn5'))
  rep = carbase.build_base(model, car, None, 'clean_car.kn5')
  assert rep['source'] == 'built-in clean base'
  assert carbase.check_folder(car) == []
  assert carbase.missing_references(model, car) == []
  report = carcheck.analyze(model)
  lay = carphysics.load_layout(str(car / 'data'),
                               carphysics.front_sign_of(report))
  for c in carcheck.CORNERS:
    assert np.allclose(lay.positions['WHEEL_' + c],
                       report.slot('WHEEL_' + c).position, atol=1e-3)
  data = car / 'data'
  # every file referenced from an ini exists
  for f in os.listdir(data):
    if f.endswith('.ini'):
      for line in (data / f).read_text().splitlines():
        v = line.split('=', 1)[-1].strip()
        if v.endswith('.lut'):
          assert (data / v).is_file(), (f, v)
  col = kn5.read(str(car / 'collider.kn5'))
  assert col.root.children[0].children[0].vertices is not None
  assert col.materials[0].shader == 'GL'


def test_empty_wheel_blocks_build(tmp_path):
  model = _car_model()
  wheel = [n for n, _w, _p in model.root.walk() if n.name == 'WHEEL_LF'][0]
  susp = [n for n, _w, _p in model.root.walk() if n.name == 'SUSP_LF'][0]
  tyre = wheel.children.pop()
  susp.children.append(tyre)
  with pytest.raises(carbase.BaseError):
    carbase.build_base(model, tmp_path, None)
  # the RF wheel has TYRE_RF; base names differ by corner, so use words
  assert [c.name for c in carcheck.wheel_mesh_candidates(model, 'LF')] == \
    ['TYRE_LF']
  carcheck.move_wheel_meshes(model, 'LF')
  assert not [i for i in carcheck.analyze(model).issues if i.level == 'error']


def test_prepare_export_preserves_healthy_car_and_generic_model():
  car = _car_model()
  car.root.children[0].matrix[3, 0] += .02
  assert carbase.prepare_export(car)[0] is car
  scene = kn5.KN5(root=kn5.Node(kn5.NODE, 'track'))
  assert carbase.prepare_export(scene)[0] is scene


def test_reject_zero_radius_before_export():
  car = _car_model()
  tyre = car.root.children[0].children[0]
  tyre.vertices['pos'][:, 1:] = 0
  with pytest.raises(carbase.BaseError, match='WHEEL_LF'):
    carbase.prepare_export(car)
