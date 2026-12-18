import math
from pathlib import Path
import pytest

from acsdk import acdfile,cleanbase
from acsdk.acdata import IniDoc,LutDoc
from acsdk.suspension import Suspension
from acsdk.vehicle_dynamics import Engine,EngineTest,Road,PS,drag_area
from tests.test_effects import _qt_app


def docs():
  return {name:(IniDoc if name.endswith('.ini') else LutDoc)(raw.decode())
          for name,raw in cleanbase.files().items() if name.endswith(('.ini','.lut'))}


def test_exact_dyno_peaks_reverse_rows_and_inline_curve():
  text = '[HEADER]\nPOWER_CURVE=sdk_swap_power.lut\n[ENGINE_DATA]\nLIMITER=4500\nMINIMUM=800'
  lut = '-1700|100\n0|130\n1000|300\n5000|100\n'
  source = {'engine.ini':IniDoc(text),'sdk_swap_power.lut':LutDoc(lut)}
  e = Engine(source)
  pts = e.dyno()
  assert pts[0][0]==0 and pts[-1][:2]==(4500,125)
  assert max(pts,key=lambda p:p[2])==pytest.approx((3500,175,3500*175*PS))
  assert max(p[1] for p in pts)==300
  assert e.curve.scaled(2,source['engine.ini']).text().startswith('-1700|100\n0|260')
  assert source['sdk_swap_power.lut'].text()==lut
  source['engine.ini'].set('HEADER','POWER_CURVE','(|0=25|4000=175|6000=125|)')
  assert Engine(source).torque(4250)==pytest.approx(168.75)


def test_boost_maps_by_gear_and_rpm():
  d = docs()
  for i in range(2):
    ini = d['engine.ini']
    ini.set('TURBO_'+str(i),'MAX_BOOST','1.4')
    ini.set('TURBO_'+str(i),'REFERENCE_RPM','1300')
    d[f'ctrl_turbo{i}.ini'] = IniDoc('[CONTROLLER_0]\nINPUT=RPMS\nLUT=boost.lut\nCOMBINATOR=ADD\n'
         '[CONTROLLER_1]\nINPUT=GEAR\nCOMBINATOR=MULT\nLUT='+
         ('(|1=1|2=0|)' if i==0 else '(|1=0|2=0.5|)'))
  d['boost.lut'] = LutDoc('0|0\n4000|1\n7000|1\n')
  e = Engine(d)
  base = e.torque(4000,False)
  assert e.geared and e.torque(4000,gear=1)==pytest.approx(base*2)
  assert e.torque(4000,gear=2)==pytest.approx(base*1.5)
  d['ctrl_turbo0.ini'].set('CONTROLLER_0','INPUT','CUSTOM')
  assert Engine(d).torque(4000)==base


def test_road_uses_compound_gearing_and_drag_tables():
  d = docs()
  tyres = d['tyres.ini']
  tyres.set('COMPOUND_DEFAULT','INDEX',2)
  tyres.set('REAR_2','RADIUS','.34')
  tyres.set('REAR_2','DX_REF','1.2')
  d['aero.ini'] = IniDoc('[WING_0]\nSPAN=2\nCHORD=1\nANGLE=2\nLUT_AOA_CD=body.lut\n'
                          '[WING_1]\nCHORD=.5\nSPAN=1\nCD_GAIN=2\nLUT_AOA_CD=(|0=0.05|1=0.06|)')
  d['body.lut'] = LutDoc('-1|0.28\n5|0.32\n')
  assert drag_area(d)==pytest.approx(.65)
  r = Road(d,Engine(d))
  assert r.radius==.34 and r.mu==1.2 and not r.estimated_drag
  assert r.rpm(r.ceiling(2),2)==pytest.approx(r.engine.limit)
  assert r.ceiling(1)==pytest.approx(r.engine.limit*math.tau*.34/60/r.final/r.ratios[0])
  run = r.estimate()
  assert 0<run.time100<run.time200 and run.split==pytest.approx(run.time200-run.time100)
  assert 200<run.vmax<=r.ceiling(6)*3.6
  r.shift += .5
  assert r.estimate().time100>run.time100
  r.cda = 5.
  slow = r.estimate()
  assert slow.vmax<200 and slow.time200 is None and slow.split is None
  r.mass *= 2
  assert r.estimate().time100>run.time100
  r.ratios = r.ratios[:1]
  assert r.estimate().time100 is None


def test_engine_revs_shift_cutoff_and_coasting():
  d = docs()
  e = Engine(d)
  r = Road(d,e)
  sim = EngineTest(e,r)
  sim.advance(.2,1,0)
  assert e.idle<sim.rpm<=e.limit and sim.speed==0
  assert sim.shift_to(1)
  for _ in range(12):
    sim.advance(.2,1,0)
  assert sim.speed>0 and sim.shift_to(2)
  sim.advance(.01,1,0)
  assert sim.gas==0 and sim.shift_left>0
  for _ in range(80):
    sim.advance(.2,1,0,True)
    assert e.idle<=sim.rpm<=e.limit
  assert sim.gear>2 and sim.speed>100/3.6
  assert not sim.shift_to(1)
  speed = sim.speed
  sim.advance(.2,0,1)
  assert sim.speed<speed
  assert EngineTest(e).shift_to(1) is False


def test_suspension_dimensions_and_format_preservation():
  raw = ('[FRONT]\r\nTYPE=STRUT\r\nSTRUT_CAR=0.10, 0.240, -0.040 ; anchor\r\n'
         'STRUT_TYRE=0.1,0.2,0.1\r\nSTATIC_CAMBER = -1 ; keep\r\nTOE_OUT=0.0004\r\nROD_LENGTH=0\r\n'
         '[REAR]\r\nTYPE=AXLE\r\nTRACK=1.6\r\n[AXLE]\r\nJ0_CAR=0.4,0,0.2\r\nJ0_AXLE=0.4,0,0\r\n')
  d = {'suspensions.ini':IniDoc(raw)}
  model = Suspension(d)
  front,rear = model.axles.values()
  assert front.links==[('STRUT_CAR','STRUT_TYRE','strut')]
  assert rear.links==[('J0_CAR','J0_AXLE','arm')]
  assert front.wheel((0,.3,0))[0]>0 and front.toe()>0
  assert rear.pivot('J0_CAR')==(-.4,0,.2)
  front.move('STRUT_CAR',.015,0,0)
  front.values['STATIC_CAMBER'] = -2.25
  rear.move('J0_CAR',-.01,0,0)
  assert model.document().text()==raw.replace('0.10,','0.115,').replace('-1 ;','-2.25 ;').replace(
      'J0_CAR=0.4,','J0_CAR=0.41,')
  assert d['suspensions.ini'].text()==raw


@pytest.fixture
def bench(tmp_path):
  app = _qt_app()
  from acsdk.ui.data_window import DataWindow
  from PySide6 import QtCore as C
  car = tmp_path/'test_car'
  data = car/'data'
  data.mkdir(parents=True)
  for name,raw in cleanbase.files().items():
    if name=='suspensions.ini':
      raw = b'\xef\xbb\xbf'+raw
    (data/name).write_bytes(raw)
  window = DataWindow()
  window.setAttribute(C.Qt.WA_DontShowOnScreen)
  window.set_folder(str(data),'test')
  try:
    yield car,window,app
  finally:
    window.dirty.clear()
    window.close()
    window.deleteLater()
    app.sendPostedEvents(window,C.QEvent.DeferredDelete)


def test_staged_tune_undo_and_save_backup(bench):
  from acsdk.ui.vehicle_lab import LabData
  car,w,_ = bench
  path = car/'data/suspensions.ini'
  original = path.read_bytes()
  session = LabData(car,w)
  model = Suspension(session.docs)
  a = model.axles['FRONT']
  before = a.height()
  a.values['ROD_LENGTH'] += .005
  assert a.height()==pytest.approx(before+.005)
  session.stage(model.document(),False)
  assert w.dirty=={str(path)} and path.read_bytes()==original
  assert LabData(car,w).docs['suspensions.ini'].get('FRONT','ROD_LENGTH')=='0.125'
  w.undo_preset()
  assert not w.dirty and w._doc(str(path)).get('FRONT','ROD_LENGTH')=='0.12'
  session.stage(model.document(),True)
  assert path.read_bytes().startswith(b'\xef\xbb\xbf') and not w.dirty
  backup = next(car.glob('data_backup_sdk_*'))
  assert (backup/'suspensions.ini').read_bytes()==original
  assert IniDoc.load(path).get('FRONT','ROD_LENGTH')=='0.125'


def test_reject_stale_snapshot_and_packed_edits(bench):
  from acsdk.ui.vehicle_lab import LabData
  car,w,_ = bench
  session = LabData(car,w)
  doc = Suspension(session.docs).document()
  path = car/'data/suspensions.ini'
  path.write_bytes(b'changed elsewhere')
  with pytest.raises(ValueError,match='outside'):
    session.stage(doc,True)
  assert path.read_bytes()==b'changed elsewhere' and not w.dirty
  packed = car/'data.acd'
  raw = acdfile.write_bytes(cleanbase.files(),acdfile.new_crypt_key(car.name))
  packed.write_bytes(raw)
  session = LabData(car,w)
  assert session.source.packed and Engine(session.docs).dyno()
  with pytest.raises(ValueError,match='unpacked'):
    session.stage(doc,True)
  assert packed.read_bytes()==raw


def test_live_tabs_unsaved_map_keyboard_and_drag(bench):
  from acsdk.ui.vehicle_lab import LabData,VehicleLab
  from PySide6.QtTest import QTest
  from PySide6.QtCore import Qt,QPoint,QEvent
  car,w,app = bench
  path = str(car/'data/power.lut')
  w.docs[path] = LutDoc('0|245\n7000|245\n')
  w.dirty.add(path)
  d = VehicleLab(w,LabData(car,w),None,silent=True)
  d.setAttribute(Qt.WA_DontShowOnScreen)
  try:
    d.show()
    app.processEvents()
    assert d.dyno.cards[1].value.text()=='245.0 N·m'
    d.dyno.wheel.setChecked(True)
    assert d.dyno.cards[1].value.text()=='220.5 N·m'
    d.dyno.run.click()
    assert d.dyno.timer.isActive()
    d.tabs.setCurrentIndex(1)
    b = d.bench
    b.start.click()
    assert not d.dyno.timer.isActive() and b.timer.isActive() and b.proc is None
    QTest.keyClick(b,Qt.Key_E)
    QTest.keyPress(b,Qt.Key_W)
    assert b.sim.gear==1 and Qt.Key_W in b.pressed
    QTest.keyRelease(b,Qt.Key_W)
    assert not b.pressed
    d.tabs.setCurrentIndex(2)
    assert not b.timer.isActive()
    app.processEvents()
    panel = d.suspension
    panel.rig.set_camera('Front')
    panel.rig.transform()
    pos = panel.rig.screen(panel.axle.pivot('WBCAR_TOP_FRONT')).toPoint()
    QTest.mousePress(panel.rig,Qt.LeftButton,Qt.NoModifier,pos)
    QTest.mouseMove(panel.rig,pos+QPoint(10,5))
    QTest.mouseRelease(panel.rig,Qt.LeftButton,Qt.NoModifier,pos+QPoint(10,5))
    assert panel.edits.count()==1 and d.stage.isEnabled() and not d.save.isEnabled()
    assert panel.axle.values['WBCAR_TOP_FRONT'][2]==.10
    panel.reset_point.click()
    assert not panel.edits.count()
    panel.rows['TOE_OUT'].spin.setValue(1.5)
    panel.rows['STATIC_CAMBER'].spin.setValue(-3.4)
    assert panel.edits.count()==2 and panel.axle.values['TOE_OUT']==.0015
    before = panel.axle.height()
    panel.target.spin.setValue(before*1000-12)
    assert panel.axle.height()==pytest.approx(before-.012,abs=.00006)
    assert panel.axle.values['ROD_LENGTH']==pytest.approx(.108,abs=.00006)
  finally:
    d.done(0)
    d.deleteLater()
    app.sendPostedEvents(d,QEvent.DeferredDelete)
