import os
from pathlib import Path

import pytest

from acsdk import acdfile,carbase,cleanbase,engine_power as ep
from acsdk import physics_presets as pp,physics_swap as swap
from acsdk.acdata import IniDoc,LutDoc
from tests.test_carbase import _car_model


def _car(root,files=None):
  data = root/'data'
  data.mkdir(parents=True)
  for name,raw in (files or cleanbase.files()).items():
    (data/name).write_bytes(raw)
  return data


def _donor():
  files = cleanbase.files()
  files['engine.ini'] = files['engine.ini'].replace(b'power.lut',b'custom.LUT')
  files['custom.lut'] = b'0|400\n4000|400\n8000|0\n'
  files['car.ini'] = files['car.ini'].replace(b'TOTALMASS=1450',b'TOTALMASS=1150')
  files['car.ini'] = files['car.ini'].replace(b'SCREEN_NAME=Car',b'SCREEN_NAME=Other')
  files['drivetrain.ini'] = files['drivetrain.ini'].replace(b'FINAL=3.50',b'FINAL=3.75')
  files['engine.ini'] += b'\n[TURBO_0]\nMAX_BOOST=1\n'
  files['ctrl_turbo0.ini'] = b'[CONTROLLER_0]\nLUT=turbo.lut\n'
  files['turbo.lut'] = b'0|0\n7000|1\n'
  files['lights.ini'] = b'[LIGHT_0]\nNAME=Donor\n'
  files['driver3d.ini'] = b'[MODEL]\nNAME=Donor\n'
  files['lods.ini'] = b'[LOD_0]\nFILE=other.kn5\n'
  return files


def test_base_power_curve_exact_peak_limiter_and_formatting():
  source = '; example\r\n0 | -10\r\n1000 | 300  ; torque\r\n5000| 100 // tail\r\n'
  docs = {'engine.ini':IniDoc('[HEADER]\nPOWER_CURVE=Custom.lut\n[TURBO_0]\nMAX_BOOST=2'),
          'custom.lut':LutDoc(source)}
  curve = ep.Curve(docs)
  assert curve.turbo and curve.name=='custom.lut'
  assert (3500,175) in curve.samples(0)
  assert curve.samples(2500)[-1]==(2500,225)
  scaled = curve.scaled(1.5,docs['engine.ini'])
  assert scaled.text()==source.replace('300 ','450 ').replace('| 100','| 150')
  assert docs['custom.lut'].text()==source
  assert curve.scaled(2,docs['engine.ini']).points()[1]==(1000,600)
  with pytest.raises(ValueError):
    curve.scaled(float('nan'),docs['engine.ini'])


def test_inline_scaling_preserves_other_engine_edits():
  raw = '[HEADER]\nPOWER_CURVE=(|0=0|3000=200|7000=125|) ; map\n[ENGINE_DATA]\nLIMITER=6000\n'
  docs = {'engine.ini':IniDoc(raw)}
  curve = ep.Curve(docs)
  updated = IniDoc(raw.replace('6000','6500'))
  out = curve.scaled(1.2,updated)
  assert out.get('ENGINE_DATA','LIMITER')=='6500'
  assert '(|0=0|3000=240|7000=150|) ; map' in out.text()
  assert docs['engine.ini'].text()==raw


@pytest.mark.parametrize('bad',['../map.lut',r'C:\map.lut','NUL.lut','missing.lut','(0=1|0=4)',
                                 '(1=2|5=nan)','(1=bad|4=7)'])
def test_reject_bad_power_curves(bad):
  with pytest.raises(ValueError):
    ep.Curve({'engine.ini':IniDoc('[HEADER]\nPOWER_CURVE='+bad)})


@pytest.mark.parametrize('packed',[False,True])
@pytest.mark.parametrize('engine_only',[False,True])
def test_swap_backup_dependencies_and_original_car(tmp_path,packed,engine_only):
  data = _car(tmp_path/'target')
  (data/'ctrl_turbo1.ini').write_bytes(b'old controller')
  (data/'notes.txt').write_bytes(b'keep')
  before = swap._snapshot(data)
  donor = tmp_path/'another'
  files = _donor()
  if packed:
    donor.mkdir()
    (donor/'data.acd').write_bytes(acdfile.write_bytes(files,acdfile.new_crypt_key('another')))
  else:
    _car(donor,files)
  job = swap.Swap(data,donor,engine_only)
  assert job.retire=={'ctrl_turbo1.ini'}
  assert job.files['turbo.lut']==files['turbo.lut']
  assert swap._snapshot(data)==before
  curve = ep.Curve(job.docs)
  assert curve.turbo
  mods = {} if engine_only else pp.plan(job.docs,'Drift',model=_car_model())[0]
  mods[curve.name] = curve.scaled(1.5,job.docs['engine.ini'])
  backup = job.commit(mods)
  assert swap._snapshot(backup)==before
  assert (backup/'notes.txt').read_bytes()==b'keep'
  assert not (data/'ctrl_turbo1.ini').exists()
  assert (data/'custom.lut').read_bytes()==b'0|600\n4000|600\n8000|0\n'
  for name in ['lights.ini','lods.ini','driver3d.ini','cameras.ini','sounds.ini']:
    assert (data/name).read_bytes()==before[name]
  doc = IniDoc.load(data/'car.ini')
  assert doc.get('INFO','SCREEN_NAME')=='Car'
  assert doc.get('BASIC','TOTALMASS')==('1450' if engine_only else '1150')
  if engine_only:
    for k in ('car.ini','tyres.ini','drivetrain.ini','suspensions.ini'):
      assert (data/k).read_bytes()==before[k]
  else:
    assert IniDoc.load(data/'drivetrain.ini').get('GEARS','FINAL')=='3.75'
    assert doc.get('CONTROLS','STEER_LOCK')=='540'
  assert carbase.read_donor(donor)[0]['custom.lut']==files['custom.lut']


def test_shared_lut_does_not_change_other_systems(tmp_path):
  data = _car(tmp_path/'target')
  (data/'custom.lut').write_bytes(b'0|0\n1|1\n')
  (data/'lights.ini').write_text('[LIGHT_0]\nCURVE=custom.lut\n')
  other = _car(tmp_path/'another',_donor())
  job = swap.Swap(data,other,True)
  job.commit({})
  assert IniDoc.load(data/'engine.ini').get('HEADER','POWER_CURVE')=='sdk_swap_custom.lut'
  assert (data/'custom.lut').read_bytes()==b'0|0\n1|1\n'
  assert (data/'sdk_swap_custom.lut').read_bytes()==_donor()['custom.lut']
  assert not swap.Swap(data,other,True).proposed({})


def test_plate_keeps_model_position_and_custom_colliders_are_preserved():
  before = {'car.ini':b'[BASIC]\nGRAPHICS_OFFSET=0,-0.5,0\n',
            'colliders.ini':b'[COLLIDER_0]\nCENTRE=0,-0.2,0\nSIZE=2,0.1,3\n'}
  patch = {'car.ini':b'[BASIC]\nGRAPHICS_OFFSET=0,-0.4,0.15\n'}
  swap._align_plate(before,patch)
  assert b'CENTRE=0,-0.1,0.15' in patch.pop('colliders.ini')
  before['colliders.ini'] += b'[COLLIDER_1]\nCENTRE=1,2,3\n'
  swap._align_plate(before,patch)
  assert 'colliders.ini' not in patch


def test_reject_missing_lut_packed_target_and_stale_preview(tmp_path):
  data = _car(tmp_path/'target')
  other = _car(tmp_path/'another',_donor())
  with pytest.raises(ValueError,match='different'):
    swap.Swap(data,data.parent)
  job = swap.Swap(data,other)
  (data/'engine.ini').write_bytes(b'new edit')
  with pytest.raises(ValueError,match='changed'):
    job.commit({})
  assert (data/'engine.ini').read_bytes()==b'new edit'
  (other/'turbo.lut').unlink()
  with pytest.raises(ValueError,match='turbo.lut'):
    swap.Swap(data,other)
  (data.parent/'data.acd').write_bytes(b'archive')
  with pytest.raises(ValueError,match='read-only'):
    swap.Swap(data,other)
  assert not list(data.parent.glob('data_backup_sdk_*'))


def test_rollback_includes_retired_controllers(tmp_path,monkeypatch):
  data = _car(tmp_path/'target')
  (data/'ctrl_turbo1.ini').write_bytes(b'a')
  (data/'ctrl_turbo2.ini').write_bytes(b'b')
  old = swap._snapshot(data)
  other = _car(tmp_path/'another',_donor())
  job = swap.Swap(data,other,True)
  replace = os.replace
  def fail(src,dst):
    if Path(src).name=='ctrl_turbo2.ini':
      raise OSError('busy')
    return replace(src,dst)
  monkeypatch.setattr(os,'replace',fail)
  with pytest.raises(OSError,match='busy'):
    job.commit({})
  assert swap._snapshot(data)==old


def test_power_staging_undo_and_save(tmp_path,monkeypatch):
  from acsdk.ui.editor import configure_opengl,QtWidgets as W
  from acsdk.ui.data_window import DataWindow,ROLE_PATH
  from acsdk.ui.physics_preview import PhysicsPreview
  if not W.QApplication.instance():
    configure_opengl()
  app = W.QApplication.instance() or W.QApplication([])
  data = _car(tmp_path/'car')
  win = DataWindow()
  win.set_folder(str(data))
  path = str(data/'power.lut')
  original = Path(path).read_bytes()
  for group in range(win.files.topLevelItemCount()):
    items = win.files.topLevelItem(group)
    for i in range(items.childCount()):
      if items.child(i).data(0,ROLE_PATH)==path:
        win.files.setCurrentItem(items.child(i))
  assert win.current==path
  def adjust(d):
    d.engine.percent.setValue(150)
    assert d.changes['power.lut'].points()[0]==(0,225)
    d.profiles.buttons()[2].click()
    assert d.engine.percent.value()==100
    d.profiles.buttons()[0].click()
    assert d.engine.percent.value()==150
    d.engine.reset.click()
    assert not d.changes
    d.engine.target.setValue(350)
    assert d.table.topLevelItemCount()==1
    return W.QDialog.Accepted
  monkeypatch.setattr(PhysicsPreview,'exec',adjust)
  win.tune_physics()
  assert win.dirty=={path} and Path(path).read_bytes()==original
  win.undo_preset()
  assert not win.dirty and win.table.item(0,1).text()=='150'
  win.tune_physics()
  assert win.save_all()
  curve = ep.Curve(swap._docs(swap._snapshot(data)))
  assert max(r*t*ep.PS for r,t in curve.samples(7000))==pytest.approx(350)
  backup, = data.parent.glob('data_backup_sdk_*')
  assert (backup/'power.lut').read_bytes()==original
  win.close()
  app.processEvents()
