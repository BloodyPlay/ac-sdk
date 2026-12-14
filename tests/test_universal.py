import pytest

from acsdk import carbase, carcheck, kn5, universal
from acsdk.acdata import IniDoc
from tests.test_carbase import _car_model
from tests.test_carcheck import _car


def test_new_car(tmp_path, monkeypatch):
  ref = tmp_path / 'base'
  carbase.build_base(_car_model(), ref)
  for asset in ('driver_base_pos.knh', 'animations/steer.ksanim', 'sfx/ac_base.bank',
                'sfx/GUIDs.txt'):
    path = ref / asset
    path.parent.mkdir(exist_ok=True)
    path.write_text('bank:/ac_base')
  monkeypatch.setattr(universal, 'REFERENCE', ref)
  model = _car_model()
  nodes = {n.name: n for n in model.root.children}
  nodes['SUSP_LF'].children.append(nodes['WHEEL_LF'].children.pop())
  for c in ('LF', 'RF'):
    for kind in ('WHEEL_', 'SUSP_'):
      nodes[kind + c].matrix[3, 2] += .2
  dst = tmp_path / 'coupe'
  dst.mkdir()
  car, fitted, result = universal.create(model, dst, 'model.kn5', 'My coupe')
  assert car.saved and not result['backup']
  assert not nodes['WHEEL_LF'].children
  assert carcheck.analyze(fitted).slot('WHEEL_LF').meshes
  assert not carbase.missing_references(kn5.read(car.model_path), dst)
  assert (dst / 'sfx/coupe.bank').is_file()
  assert (dst / 'sfx/GUIDs.txt').read_text() == 'bank:/coupe'
  assert IniDoc.load(dst / 'data/suspensions.ini').get('BASIC', 'WHEELBASE') == '2.8'
  assert IniDoc.load(dst / 'data/lods.ini').get('LOD_0', 'FILE') == 'model.kn5'
  with pytest.raises(carbase.BaseError):
    universal.create(model, dst, 'model.kn5')


def test_empty_wheel_blocks_save(tmp_path):
  model = _car()
  model.root.children[0].children.clear()
  with pytest.raises(carbase.BaseError, match='WHEEL_LF'):
    universal.create(model, tmp_path / 'car', 'model.kn5')
  assert not (tmp_path / 'car').exists()
