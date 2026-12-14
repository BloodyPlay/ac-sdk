import pytest

from acsdk import carbase, cleanbase, datarepair, kn5
from acsdk.acdata import IniDoc
from tests.test_carbase import _car_model


def test_repair_roadster_dependencies(tmp_path):
  model = _car_model()
  path = tmp_path / 'roadster.kn5'
  carbase.build_base(model, tmp_path, model_file=path.name)
  data = tmp_path / 'data'
  (data / 'tyres.ini').write_text(
    '[FRONT]\nRADIUS=0.36\nWIDTH=0.28\nWEAR_CURVE=front.lut\n'
    '[FRONT_1]\nRADIUS=0\nWEAR_CURVE=wear_1.lut\n'
    '[THERMAL_FRONT_1]\nPERFORMANCE_CURVE=temp_1.lut\n'
    '[REAR]\nRADIUS=0.35\nWIDTH=0.27\nWEAR_CURVE=tyre_wear.lut\n')
  (data / 'front.lut').write_bytes(b'0|98\n100|77\n')
  (data / 'temp_1.lut').write_text('broken')
  (data / 'electronics.ini').write_text(
    '[TRACTION_CONTROL]\nCURVE=traction_control.lut\nSLIP_RATIO_LIMIT=0.08\nACTIVE=1\n')
  (data / 'aero.ini').write_text('[WING_1]\nNAME=Custom\nCL_GAIN=9 ; keep\n')
  (data / 'drivetrain.ini').write_text('[TRACTION]\nTYPE=AWD\n[GEARS]\nCOUNT=7\n')
  (data / 'power.lut').unlink()
  before = {p.name: p.read_bytes() for p in data.iterdir()}
  result = datarepair.repair(model, path)
  backup, = tmp_path.glob('data_backup_sdk_*')
  assert before == {p.name: p.read_bytes() for p in backup.iterdir()}
  assert not [msg for level, msg in result if level == 'warning']
  base = cleanbase.files()
  assert (data / 'power.lut').read_bytes() == base['power.lut']
  assert (data / 'front.lut').read_bytes() == before['front.lut']
  assert (data / 'wear_1.lut').read_bytes() == base['tyre_wear.lut']
  assert (data / 'temp_1.lut').read_bytes() == base['tyre_temperature.lut']
  tyres = IniDoc.load(data / 'tyres.ini')
  assert tyres.get('FRONT', 'RADIUS') == '0.36'
  assert tyres.get('FRONT_1', 'RADIUS') == '0.33'
  tc = IniDoc.load(data / 'electronics.ini')
  assert tc.get('TRACTION_CONTROL', 'SLIP_RATIO_LIMIT') == '0.08'
  assert tc.get('TRACTION_CONTROL', 'CURVE') == ''
  assert 'CL_GAIN=9 ; keep' in (data / 'aero.ini').read_text()
  assert IniDoc.load(data / 'aero.ini').get('WING_1', 'YAW_CL_GAIN') == '0'
  drive = IniDoc.load(data / 'drivetrain.ini')
  assert drive.get('GEARBOX', 'SUPPORTS_SHIFTER') == '1'
  assert drive.get('TRACTION', 'TYPE') == 'AWD'
  assert datarepair.repair(model, path) == []
  assert list(tmp_path.glob('data_backup_sdk_*')) == [backup]


def test_fitted_defaults_and_unknown_reference(tmp_path):
  model = _car_model()
  path = tmp_path / 'coupe.kn5'
  data = tmp_path / 'data'
  data.mkdir()
  (data / 'setup.ini').write_text('[FINAL_GEAR_RATIO]\nRATIOS=custom.rto\n')
  (data / 'engine.ini').write_text('[HEADER]\nPOWER_CURVE=../outside.lut\n')
  log = datarepair.repair(model, path)
  assert any('custom.rto' in msg for level, msg in log if level == 'warning')
  assert not (tmp_path / 'outside.lut').exists()
  assert IniDoc.load(data / 'suspensions.ini').get('BASIC', 'WHEELBASE') == '2.6'
  assert IniDoc.load(data / 'lods.ini').get('LOD_0', 'FILE') == path.name


def test_skip_packed_and_non_car(tmp_path):
  output = tmp_path / 'model.kn5'
  assert not datarepair.repair(_car_model(), output)
  (tmp_path / 'data').mkdir()
  assert not datarepair.repair(kn5.KN5(root=kn5.Node(kn5.NODE, 'track')), output)
  (tmp_path / 'data.acd').write_bytes(b'packed')
  assert datarepair.repair(_car_model(), output)[0][0] == 'warning'
  assert not list((tmp_path / 'data').iterdir())


def test_rollback(tmp_path, monkeypatch):
  data = tmp_path / 'data'
  data.mkdir()
  (data / 'car.ini').write_bytes(b'original')
  replace = datarepair.os.replace

  def fail_second(src, dest):
    if dest.name == 'brakes.ini':
      raise PermissionError()
    replace(src, dest)

  monkeypatch.setattr(datarepair.os, 'replace', fail_second)
  with pytest.raises(PermissionError):
    datarepair.repair(_car_model(), tmp_path / 'car.kn5')
  assert list(data.iterdir()) == [data / 'car.ini']
  assert (data / 'car.ini').read_bytes() == b'original'


def test_legacy_collider_replaced_and_backed_up(tmp_path):
  model = _car_model()
  path = tmp_path / 'car.kn5'
  carbase.build_base(model, tmp_path, model_file=path.name)
  collider = tmp_path / 'collider.kn5'
  expected = collider.read_bytes()
  # Old SDK boxes had a single eight-vertex mesh under the root.
  mesh = model.meshes()[-1][0]
  mesh.name = 'collider'
  mesh.indices = mesh.indices.repeat(3)
  old = kn5.KN5(root=kn5.Node(kn5.NODE, 'collider', children=[mesh]),
                materials=[kn5.Material('collider')])
  collider.write_bytes(kn5.write(old))
  ini = tmp_path / 'data/colliders.ini'
  ini.write_text('[COLLIDER_0]\nCENTRE=0,0,0\nSIZE=2,1.3,4\nGROUND_ENABLE=1\n')
  car = tmp_path / 'data/car.ini'
  settings = IniDoc.load(car)
  settings.set('BASIC', 'GRAPHICS_OFFSET', '1,0,0')
  settings.save(backup=False)
  report = datarepair.repair(model, path)
  assert any('legacy' in msg for _, msg in report)
  assert collider.read_bytes() == expected
  assert next(tmp_path.glob('*.collider.kn5.bak')).read_bytes() == kn5.write(old)
  plate = IniDoc.load(ini)
  assert plate.get('COLLIDER_0', 'SIZE').split(',')[1] == '0.1'
  assert plate.get('COLLIDER_0', 'CENTRE').split(',')[0] == '1'
  assert datarepair.repair(model, path) == []


@pytest.mark.parametrize('bad', [b'broken', b'', carbase.collider_kn5((-1, 0, -1), (1, 1, 1))])
def test_bad_or_outdated_box(tmp_path, bad):
  model = _car_model()
  path = tmp_path / 'car.kn5'
  carbase.build_base(model, tmp_path, model_file=path.name)
  collider = tmp_path / 'collider.kn5'
  expected = collider.read_bytes()
  collider.write_bytes(bad)
  datarepair.repair(model, path)
  assert collider.read_bytes() == expected
  assert datarepair.repair(model, path) == []


def test_keep_custom_and_secondary_lod(tmp_path):
  model = _car_model()
  path = tmp_path / 'car.kn5'
  carbase.build_base(model, tmp_path, model_file=path.name)
  kn5.write(model, path)
  collider = tmp_path / 'collider.kn5'
  custom = kn5.write(model)
  collider.write_bytes(custom)
  assert any('custom' in msg for _, msg in datarepair.repair(model, path))
  assert collider.read_bytes() == custom
  collider.write_bytes(b'old')
  messages = datarepair.repair(model, tmp_path / 'lod_b.kn5')
  assert any('LOD_0' in msg for _, msg in messages)
  assert collider.read_bytes() == b'old'
