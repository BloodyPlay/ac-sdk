import json
import os

import numpy as np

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
