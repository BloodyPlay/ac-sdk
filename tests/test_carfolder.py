import json
import os

import numpy as np
import pytest

from acsdk import carfolder, kn5
from acsdk.acdata import IniDoc


def _model():
  return kn5.KN5(root=kn5.Node(kn5.NODE, 'root', matrix=np.eye(4)),
                 materials=[kn5.Material('m')])


def test_car_id():
  assert carfolder.car_id('Audi RS7 Subdiv (final)') == 'audi_rs7_subdiv_final'
  assert carfolder.car_id('***') == 'new_car'


def test_temp_project_structure_and_save(tmp_path):
  proj = carfolder.CarProject.create_temp('Audi RS7 Subdiv')
  assert os.path.basename(proj.work_dir) == 'audi_rs7_subdiv'
  for d in carfolder.SUBDIRS:
    assert os.path.isdir(os.path.join(proj.work_dir, d))
  assert carfolder.lods_model(proj.work_dir) == 'audi_rs7_subdiv.kn5'
  ui = json.load(open(os.path.join(proj.work_dir, 'ui', 'ui_car.json')))
  assert ui['name'] == 'Audi RS7 Subdiv'
  temp_parent = os.path.dirname(proj.work_dir)
  dest = tmp_path / 'content' / 'cars' / 'audi_rs7_subdiv'
  path = proj.save_to(str(dest), _model())
  assert os.path.isfile(path) and proj.work_dir == str(dest)
  assert kn5.read(path).root.name == 'root'
  assert os.path.isfile(dest / 'skins' / 'default' / 'ui_skin.json')
  assert not os.path.exists(temp_parent)


def test_save_into_existing_car_keeps_its_files(tmp_path):
  car = tmp_path / 'my_car'
  (car / 'data').mkdir(parents=True)
  (car / 'ui').mkdir()
  (car / 'data' / 'lods.ini').write_text(
    '[COCKPIT_HR]\nDISTANCE_SWITCH=0\n\n[LOD_0]\nFILE=old.kn5\nIN=0\nOUT=500\n')
  (car / 'data' / 'car.ini').write_text('[BASIC]\nTOTALMASS=1500\n')
  (car / 'ui' / 'ui_car.json').write_text('{"name": "Mine"}')
  proj = carfolder.CarProject.create_temp('new model')
  proj.save_to(str(car), _model(), model_file='old.kn5')
  assert (car / 'data' / 'car.ini').read_text() == '[BASIC]\nTOTALMASS=1500\n'
  assert json.loads((car / 'ui' / 'ui_car.json').read_text())['name'] == 'Mine'
  assert carfolder.lods_model(str(car)) == 'old.kn5'
  assert (car / 'old.kn5').is_file()
  # switching the model file updates lods.ini, keeping other sections
  proj.model_file = 'new.kn5'
  proj.write_model(_model())
  doc = IniDoc.load(str(car / 'data' / 'lods.ini'))
  assert doc.get('LOD_0', 'FILE') == 'new.kn5'
  assert doc.get('COCKPIT_HR', 'DISTANCE_SWITCH') == '0'


def test_donor(tmp_path):
  donor = tmp_path / 'donor'
  (donor / 'data').mkdir(parents=True)
  (donor / 'data' / 'engine.ini').write_text('[HEADER]\nVERSION=1\n')
  (donor / 'collider.kn5').write_bytes(b'x')
  dest = tmp_path / 'dest'
  dest.mkdir()
  done = carfolder.copy_donor(str(donor), str(dest))
  assert sorted(done) == ['collider.kn5', 'data/engine.ini']
  try:
    carfolder.copy_donor(str(tmp_path / 'nothing'), str(dest))
    assert False
  except FileNotFoundError as exc:
    assert 'data.acd' in str(exc)


def test_export_default(tmp_path):
  source = str(tmp_path / 'model.kn5')
  old = str(tmp_path / 'model_edited.kn5')
  assert carfolder.export_default(source, previous=old) == source
  folder = tmp_path / 'car'
  (folder / 'data').mkdir(parents=True)
  car = carfolder.CarProject('car', str(folder), saved=True)
  ini = folder / 'data/lods.ini'
  ini.write_text('[LOD_1]\nFILE=low.kn5\n[LOD_0]\nFILE=main.kn5\n')
  assert carfolder.export_default(source, car, old) == str(folder / 'main.kn5')
  for bad in ('../other.kn5', r'..\other.kn5', 'C:other.kn5', 'collider.kn5', 'x.txt'):
    ini.write_text('[LOD_0]\nFILE=' + bad)
    assert carfolder.export_default(source, car) == car.model_path


def test_staged_export(tmp_path, monkeypatch):
  path = tmp_path / 'car.kn5'
  with carfolder.staged_export(_model(), path) as backup:
    assert backup is None
  for old in (b'first', b'second'):
    path.write_bytes(old)
    with carfolder.staged_export(_model(), path) as backup:
      assert path.read_bytes() == old
      assert os.path.isfile(backup)
    assert kn5.read(path).root.name == 'root'
  assert {p.read_bytes() for p in tmp_path.glob('*.bak')} == {b'first', b'second'}

  def fail(src, dst):
    dst.write(b'partial')
    raise OSError('disk full')

  monkeypatch.setattr(carfolder.shutil, 'copyfileobj', fail)
  path.write_bytes(b'original')
  with pytest.raises(OSError, match='disk full'):
    with carfolder.staged_export(_model(), path):
      pytest.fail('must stop before repairs')
  assert path.read_bytes() == b'original'
  assert len(list(tmp_path.glob('*.bak'))) == 2
  assert not list(tmp_path.glob('*.tmp'))


def test_prune_backups_keeps_newest_and_the_original(tmp_path):
  path = tmp_path / 'car.kn5'
  path.write_bytes(b'model')
  (tmp_path / 'car.kn5.bak').write_bytes(b'original')
  (tmp_path / 'other.kn5.20260101_000000_000000.bak').write_bytes(b'x')
  (tmp_path / 'car.kn5.20261214_bad.bak').write_bytes(b'x')
  stamps = ['20261214_123718_643658', '20261214_124152_844249',
            '20261214_131045_614799', '20261214_140715_475114',
            '20261214_141550_258061']
  for st in stamps:
    (tmp_path / f'car.kn5.{st}.bak').write_bytes(st.encode())
  assert carfolder.prune_backups(path, 0) == ([], [])
  removed, failed = carfolder.prune_backups(path, 3)
  assert failed == []
  assert sorted(os.path.basename(p) for p in removed) == \
    [f'car.kn5.{st}.bak' for st in stamps[:2]]
  left = sorted(p.name for p in tmp_path.iterdir())
  assert left == sorted(['car.kn5', 'car.kn5.bak', 'car.kn5.20261214_bad.bak',
                         'other.kn5.20260101_000000_000000.bak'] +
                        [f'car.kn5.{st}.bak' for st in stamps[2:]])
  assert carfolder.prune_backups(path, 3) == ([], [])
