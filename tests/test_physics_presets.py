import numpy as np
import pytest

from acsdk import carbase, carcheck, carphysics, cleanbase, datarepair, universal
from acsdk import physics_presets as presets
from acsdk import physics_tuning as tuning
from acsdk.acdata import IniDoc
from tests.test_carbase import _car_model, _donor


def _docs():
  files = cleanbase.files()
  return {k: carbase._doc(files,k) for k in presets.FILES if k in files}


def _layout(docs, sign=1):
  return carphysics.layout_from_docs(docs['suspensions.ini'],docs['car.ini'],
                                     docs['tyres.ini'],sign)


@pytest.mark.parametrize('name', presets.PROFILES)
def test_preview_preserves_loaded_positions_and_is_repeatable(name):
  docs = _docs()
  docs['suspensions.ini'].set('FRONT','PROGRESSIVE_SPRING_RATE','125000')
  docs['suspensions.ini'].set('GRAPHICS_OFFSETS','WHEEL_LF','0.024')
  before = {k:v.text() for k,v in docs.items()}
  changes,rows,_ = presets.plan(docs,name)
  assert before == {k:v.text() for k,v in docs.items()}
  assert 'tyres.ini' not in changes and 'setup.ini' not in changes
  assert rows and 'suspensions.ini' in changes
  after = {**docs,**changes}
  old,new = _layout(docs),_layout(after)
  assert old.positions
  for node,pos in old.positions.items():
    np.testing.assert_allclose(new.positions[node],pos,atol=1e-6)
  assert presets.plan(after,name)[:2] == ({},[])


def test_switch_profiles_uses_current_mass_and_setup_limits():
  docs = _docs()
  docs['electronics.ini'].set('TRACTION_CONTROL','PRESENT','1')
  docs['electronics.ini'].set('TRACTION_CONTROL','ACTIVE','1')
  docs['setup.ini'] = IniDoc('[SPRING_RATE_LF]\nMIN=35\nMAX=55\n[DIFF_POWER]\nMIN=10\nMAX=80\n')
  drift = {**docs,**presets.plan(docs,'Drift')[0]}
  assert drift['suspensions.ini'].get('FRONT','SPRING_RATE') == '55000'
  assert drift['drivetrain.ini'].get('DIFFERENTIAL','POWER') == '0.8'
  assert drift['electronics.ini'].get('TRACTION_CONTROL','ACTIVE') == '0'
  racing = {**drift,**presets.plan(drift,'Racing')[0]}
  assert racing['electronics.ini'].get('TRACTION_CONTROL','ACTIVE') == '1'
  direct = {**docs,**presets.plan(docs,'Racing')[0]}
  for key in ('SPRING_RATE','DAMP_BUMP','STATIC_CAMBER'):
    assert racing['suspensions.ini'].get('REAR',key)==direct['suspensions.ini'].get('REAR',key)
  docs['car.ini'].set('BASIC','TOTALMASS','2000')
  heavier = presets.plan(docs,'Racing')[0]
  for key in ('SPRING_RATE','DAMP_BUMP'):
    assert float(heavier['suspensions.ini'].get('REAR',key)) > float(
        racing['suspensions.ini'].get('REAR',key))


def test_setup_steps_are_applied_before_ride_height_compensation():
  docs = _docs()
  docs['setup.ini'] = IniDoc('[SPRING_RATE_LF]\nMIN=52\nMAX=100\nSTEP=10\n'
                              '[SPRING_RATE_RF]\nMIN=52\nMAX=100\nSTEP=10\n')
  after = {**docs,**presets.plan(docs,'Drift')[0]}
  assert after['suspensions.ini'].get('FRONT','SPRING_RATE')=='72000'
  np.testing.assert_allclose(_layout(after).positions['WHEEL_LF'],
                             _layout(docs).positions['WHEEL_LF'],atol=1e-6)


@pytest.mark.parametrize('drive',['AWD','FWD'])
def test_drift_keeps_non_rwd_differential_and_absent_handbrake(drive):
  docs = _docs()
  docs['drivetrain.ini'].set('TRACTION','TYPE',drive)
  docs['brakes.ini'].set('DATA','HANDBRAKE_TORQUE','0')
  changes,rows,notes = presets.plan(docs,'Drift')
  assert 'drivetrain.ini' not in changes and any('Differential kept' in s for s in notes)
  assert not any(key=='HANDBRAKE_TORQUE' for _,_,key,_,_ in rows)


@pytest.mark.parametrize('name', presets.PROFILES)
def test_base_and_optional_refit_land_on_model_after_auto_repair(tmp_path,name):
  model = _car_model()
  report = carcheck.analyze(model)
  sign = carphysics.front_sign_of(report)
  result = carbase.build_base(model,tmp_path,model_file='model.kn5',preset=name)
  assert result['preset']==name
  data = tmp_path/'data'
  tuned = (data/'suspensions.ini').read_bytes()
  datarepair.repair(model,tmp_path/'model.kn5',car=True)
  assert (data/'suspensions.ini').read_bytes()==tuned
  docs = _docs()
  changes,_,_ = presets.plan(docs,name,model=model)
  for layout in (carphysics.load_layout(str(data),sign),_layout({**docs,**changes},sign)):
    for corner in carcheck.CORNERS:
      key = 'WHEEL_'+corner
      np.testing.assert_allclose(layout.positions[key],report.slot(key).position,atol=1e-3)


def test_donor_build_and_universal_save_as(tmp_path,monkeypatch):
  carbase.build_base(_car_model(),tmp_path/'mine',_donor(tmp_path),preset='Drift')
  car = IniDoc.load(tmp_path/'mine/data/car.ini')
  assert car.get('CONTROLS','STEER_LOCK')=='540'
  assert car.get('BASIC','TOTALMASS')=='1400'
  monkeypatch.setattr(universal,'REFERENCE',tmp_path/'unavailable')
  _,_,rep = universal.create(_car_model(),tmp_path/'new','new.kn5',preset='Racing')
  assert rep['preset']=='Racing'
  assert IniDoc.load(tmp_path/'new/data/car.ini').get('CONTROLS','STEER_LOCK')=='360'


def test_bad_input_leaves_original_untouched(tmp_path):
  docs = _docs()
  docs['car.ini'].set('BASIC','TOTALMASS','nan')
  with pytest.raises(ValueError,match='TOTALMASS'):
    presets.plan(docs,'Drift')
  (tmp_path/'data').mkdir()
  (tmp_path/'data/test.ini').write_bytes(b'old')
  with pytest.raises(carbase.BaseError,match='preset'):
    carbase.build_base(_car_model(),tmp_path,preset='unknown')
  assert (tmp_path/'data/test.ini').read_bytes()==b'old'


def test_car_data_preview_undo_backup_and_conflicts(tmp_path,monkeypatch):
  from acsdk.ui.editor import configure_opengl,QtWidgets as W
  from acsdk.ui.data_window import DataWindow
  from acsdk.ui.physics_preview import PhysicsPreview
  if not W.QApplication.instance():
    configure_opengl()
  app = W.QApplication.instance() or W.QApplication([])
  data = tmp_path/'data'
  data.mkdir()
  for name,raw in cleanbase.files().items():
    (data/name).write_bytes(raw)
  original = (data/'car.ini').read_bytes()
  win = DataWindow()
  win.set_folder(str(data))
  saved,warnings = [],[]
  win.data_changed.connect(lambda: saved.append(True))
  monkeypatch.setattr(W.QMessageBox,'warning',lambda *args: warnings.append(args[2]))
  win.physics_preset.setCurrentText('Drift')
  monkeypatch.setattr(PhysicsPreview,'exec',lambda d: W.QDialog.Rejected)
  win.preview_preset()
  assert not win.dirty and not warnings
  path = str(data/'car.ini')
  win._doc(path).set('BASIC','TOTALMASS','1600')
  win.dirty.add(path)
  monkeypatch.setattr(PhysicsPreview,'exec',lambda d: W.QDialog.Accepted)
  win.preview_preset()
  assert win.undo_preset_btn.isEnabled() and len(win.dirty)>1
  assert (data/'car.ini').read_bytes()==original
  win.undo_preset()
  assert win.dirty=={path} and win.docs[path].get('BASIC','TOTALMASS')=='1600'
  assert win.docs[path].get('CONTROLS','STEER_LOCK')=='450'
  win.preview_preset()
  (data/'car.ini').write_bytes(original+b'\n; external\n')
  assert not win.save_all() and warnings and not saved
  (data/'car.ini').write_bytes(original)
  assert win.save_all() and saved==[True]
  backup, = tmp_path.glob('data_backup_sdk_*')
  assert (backup/'car.ini').read_bytes()==original and (backup/'engine.ini').exists()
  assert IniDoc.load(path).get('BASIC','TOTALMASS')=='1600'
  assert IniDoc.load(path).get('CONTROLS','STEER_LOCK')=='540'
  win.set_folder(str(_donor(tmp_path)/'data'))
  assert not win.preview_btn.isEnabled() and not win.undo_preset_btn.isEnabled()
  assert not win.tune_btn.isEnabled()
  win.close()
  app.processEvents()


def test_current_car_changes_only_selected_fields_and_sag():
  docs = _docs()
  assert presets.plan(docs,presets.CURRENT)[:2]==({},[])
  docs['suspensions.ini'].set('REAR','PROGRESSIVE_SPRING_RATE','82500')
  docs['engine.ini'] = IniDoc('[ENGINE_DATA]\nLIMITER = 6500  ; original\nMINIMUM=800\n')
  original = {k:v.text() for k,v in docs.items()}
  edits = {('car.ini','BASIC','TOTALMASS'):1750,
           ('suspensions.ini','FRONT','SPRING_RATE'):88000,
           ('engine.ini','ENGINE_DATA','LIMITER'):7200}
  changes,rows,_ = presets.plan(docs,presets.CURRENT,edits=edits)
  assert {row[:3] for row in rows} == set(edits) | {
      ('suspensions.ini',axle,'BASEY') for axle in ('FRONT','REAR')}
  assert {k:v.text() for k,v in docs.items()}==original
  assert 'LIMITER = 7200  ; original' in changes['engine.ini'].text()
  after = _layout({**docs,**changes})
  for key,pos in _layout(docs).positions.items():
    np.testing.assert_allclose(pos,after.positions[key],atol=1e-6)


def test_tuning_controls_respect_car_features_setup_steps_and_gear_units():
  docs = _docs()
  docs['setup.ini'] = IniDoc('[SPRING_RATE_LF]\nMIN=52\nMAX=100\nSTEP=10\n'
                              '[FRONT_BIAS]\nMIN=46\nMAX=78\nSTEP=1\n')
  fields = tuning.fields(docs)
  assert fields['suspensions.ini','FRONT','SPRING_RATE'].normalize(69)==72000
  assert fields['brakes.ini','DATA','FRONT_SHARE'].normalize(90)==.78
  assert fields['brakes.ini','DATA','FRONT_SHARE'].normalize(63.2)==.63
  assert ('electronics.ini','ABS','ACTIVE') not in fields
  docs['electronics.ini'].set('ABS','PRESENT','1')
  docs['drivetrain.ini'].set('TRACTION','TYPE','AWD')
  fields = tuning.fields(docs)
  assert ('electronics.ini','ABS','ACTIVE') in fields
  assert not any(f.group=='Differential' for f in fields.values())
  docs['tyres.ini'].set('REAR','RADIUS','.30')
  docs['engine.ini'].set('ENGINE_DATA','LIMITER','6000')
  speeds = tuning.gear_speeds(docs)
  assert speeds['drivetrain.ini','GEARS','GEAR_1']==pytest.approx(
      6000*2*np.pi*.30*.06/(3.5*3.6))
  assert not tuning.gear_speeds({k:v for k,v in docs.items() if k!='engine.ini'})


def test_tune_preset_spring_recomputes_damping_and_respects_override():
  docs = _docs()
  edits = {('suspensions.ini','FRONT','SPRING_RATE'):105000}
  stock = presets.plan(docs,'Drift')[0]['suspensions.ini']
  tuned = presets.plan(docs,'Drift',edits=edits)[0]['suspensions.ini']
  assert float(tuned.get('FRONT','DAMP_BUMP'))>float(stock.get('FRONT','DAMP_BUMP'))
  edits['suspensions.ini','FRONT','DAMP_BUMP'] = 4990
  tuned = presets.plan(docs,'Drift',edits=edits,model=_car_model())[0]
  assert tuned['suspensions.ini'].get('FRONT','DAMP_BUMP')=='4990'
  assert tuned['suspensions.ini'].get('FRONT','SPRING_RATE')=='105000'
  assert tuned['suspensions.ini'].get('BASIC','WHEELBASE')=='2.6'


def test_tuner_direct_save_and_unsaved_car_data(tmp_path,monkeypatch):
  from acsdk.ui.editor import configure_opengl,QtWidgets as W
  from acsdk.ui.data_window import DataWindow
  from acsdk.ui.physics_preview import PhysicsPreview
  if not W.QApplication.instance():
    configure_opengl()
  app = W.QApplication.instance() or W.QApplication([])
  data = tmp_path/'data'
  data.mkdir()
  for name,raw in cleanbase.files().items():
    (data/name).write_bytes(raw)
  win = DataWindow()
  win.set_folder(str(data))
  saved,warnings = [],[]
  win.data_changed.connect(lambda: saved.append(True))
  monkeypatch.setattr(W.QMessageBox,'warning',lambda *a: warnings.append(a[-1]))
  final = 'drivetrain.ini','GEARS','FINAL'
  front = 'suspensions.ini','FRONT','SPRING_RATE'
  def adjust(d):
    assert d.profile==presets.CURRENT and not d.save.isEnabled()
    initial = next(iter(d.bars.values())).text()
    d.rows[final].spin.setValue(4.2)
    assert d.save.isEnabled() and next(iter(d.bars.values())).text()!=initial
    d.profiles.buttons()[2].click()
    assert d.profile=='Drift' and d.rows[final].spin.value()==3.5
    d.rows[front].spin.setValue(110)
    assert d.changes['suspensions.ini'].get('FRONT','SPRING_RATE')=='110000'
    d.rows[front].reset.click()
    assert d.rows[front].spin.value()!=110
    d.profiles.buttons()[0].click()
    assert d.rows[final].spin.value()==4.2
    assert d.table.topLevelItemCount()==1
    d.save.click()
    return d.result()
  monkeypatch.setattr(PhysicsPreview,'exec',adjust)
  win.tune_physics(direct=True)
  assert not warnings and saved==[True] and not win.dirty
  backup, = tmp_path.glob('data_backup_sdk_*')
  assert IniDoc.load(backup/final[0]).get(*final[1:])=='3.50'
  assert IniDoc.load(data/final[0]).get(*final[1:])=='4.2'
  engine = str(data/'engine.ini')
  win._doc(engine).set('ENGINE_DATA','LIMITER','8200')
  win.dirty.add(engine)
  def discard(d):
    assert d.save is None
    assert d.rows['engine.ini','ENGINE_DATA','LIMITER'].spin.value()==8200
    d.rows[final].spin.setValue(3.2)
    d.reset.click()
    assert not d.apply.isEnabled() and not d.changes
    return W.QDialog.Rejected
  monkeypatch.setattr(PhysicsPreview,'exec',discard)
  win.tune_physics(direct=True)
  assert win.dirty=={engine} and saved==[True]
  assert IniDoc.load(engine).get('ENGINE_DATA','LIMITER')=='7000'
  win.dirty.clear()
  win.close()
  app.processEvents()
