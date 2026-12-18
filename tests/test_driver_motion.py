from dataclasses import replace
import numpy as np
import pytest

from acsdk import driver as drv, driver_motion as dm, kn5
from .test_driver import _arm_rig, _m


def test_grip_roll_and_reach_non_destructive():
  cd,model = _arm_rig()
  wheel = drv.Wheel(np.zeros(3),np.eye(3),90)
  hand = drv.ARM_CHAIN['L'][-1]
  before = drv.write_ksanim(cd.steer_anim())
  adjusted,report = dm.steering(cd,model,wheel,{'L':(0,.01,0)},{'L':25})
  assert report['L']==pytest.approx(0)
  a,b = cd.pose(model)[hand],adjusted.pose(model)[hand]
  np.testing.assert_allclose(b[3,:3],a[3,:3]+[0,.01,0],atol=1e-5)
  assert not np.allclose(a[:3,:3],b[:3,:3])
  assert drv.write_ksanim(cd.steer_anim())==before
  _,report = dm.steering(cd,model,wheel,{'L':(0,0,2),'R':(.1,0,0)},{})
  assert report['L']>1. and report['R'] is None


@pytest.mark.parametrize('version',[1,2])
def test_shift_out_and_back_or_edit_existing(version):
  cd,model = _arm_rig()
  if version==1:
    anim = cd.steer_anim()
    for tr in anim.tracks:
      tr.frames = np.array([anim.local(tr.name,i).reshape(16) for i in range(5)],dtype=np.float32)
    anim.version = 1
  hand = drv.ARM_CHAIN['L'][-1]
  before = drv.write_knh(cd.knh)
  settings = dm.Shift('L',True,(-.08,.04,-.07),.05,10)
  new,report = dm.shift(cd,model,settings)
  assert report['L']==pytest.approx(0)
  assert drv.write_knh(new.knh)==before
  anim = drv.read_ksanim(drv.write_ksanim(new.steer_anim()))
  assert anim.frame_count==100 and anim.version==version
  start = cd.pose(model)[hand]
  np.testing.assert_allclose(new.pose(model,0)[hand],start,atol=1e-5)
  np.testing.assert_allclose(new.pose(model,99)[hand][3,:3],start[3,:3]+settings.offset,atol=1e-5)
  assert new.pose(model,50)[hand][3,1]>new.pose(model,99)[hand][3,1]
  cd.anims['shift.ksanim'] = anim
  edit,_ = dm.shift(cd,model,dm.Shift('L',False,(.015,0,0)))
  np.testing.assert_allclose(edit.pose(model,99)[hand][3,:3],
                             new.pose(model,99)[hand][3,:3]+[.015,0,0],atol=1e-5)
  assert [dm.shift_fraction(i,dm.TIMES) for i in (0,150,300,370,400,550,700)]==[0,.5,1,1,1,.5,0]


def test_driver_ini_layout_and_limits():
  original = b'\xef\xbb\xbf[MODEL]\r\nNAME=foo\r\n[SHIFT_ANIMATION]\r\nPOSITIVE_TIME = 125 ; comment\r\n'
  after = dm.shift_ini(original,dm.TIMES,True)
  assert after.startswith(original.replace(b'125',b'300'))
  assert b'INVERT_SHIFTING_HANDS=1\r\n' in after
  assert dm.shift_ini(after,dm.TIMES,True)==after
  with pytest.raises(ValueError):
    dm.shift_ini(original+b'POSITIVE_TIME=150\r\n',dm.TIMES,False)
  with pytest.raises(ValueError):
    dm.shift_ini(original,{'NEGATIVE_TIME':-5},False)


def test_leg_chain_preserved():
  child = None
  for part,t in [('Foot',(0.,0.,.05)),('Hill',(0.,-.25,.25)),
                 ('Shin',(0.,.10,.35)),('Leg',(0.,.30,0.))]:
    child = kn5.Node(kn5.NODE,'DRIVER:RIG_'+part+'_L',matrix=_m(t),children=[child] if child else [])
  model = kn5.KN5(root=child,materials=[])
  world = {n.name:w for n,w,_ in child.walk()}
  foot = dm.Pedal(foot='L',travel=.03,ankle=15,offset=(.025,0.,0.))
  pose,error = dm.foot_pose(model,world,foot,1.)
  assert error==pytest.approx(0)
  hip,knee,heel,_ = list(world)
  np.testing.assert_allclose(pose[heel][3,:3],world[heel][3,:3]+[.025,0,.03],atol=1e-6)
  for a,b in [(hip,knee),(knee,heel)]:
    assert np.linalg.norm(pose[a][3,:3]-pose[b][3,:3])==pytest.approx(
        np.linalg.norm(world[a][3,:3]-world[b][3,:3]),abs=1e-6)
  assert dm.foot_pose(model,world,replace(foot,foot='R'),1.)[1] is None


@pytest.mark.parametrize('key',list(dm.PEDALS))
def test_pedal_export_protects_unknown_files(tmp_path,key):
  files = dm.Files(tmp_path,'steer.ksanim')
  node = kn5.Node(kn5.NODE,'PEDAL_'+key,matrix=_m((0,0,0),30))
  assert dm.pedal_candidates(['OTHER',node.name],key)==node.name
  pedal = dm.Pedal(node=node.name)
  clip = dm.pedal_clip(node,node.matrix,pedal)
  np.testing.assert_allclose(clip.local(node.name,0),node.matrix)
  np.testing.assert_allclose(clip.local(node.name,30)[3,:3],[0,0,.03],atol=1e-6)
  motion,profile = dm.paths(key)
  preview_only = dm.pedal_files(files.original,key,dm.Pedal())
  assert list(preview_only)==[profile]
  files.save(preview_only)
  data = dm.pedal_files(files.original,key,pedal,clip)
  files.save(data)
  assert dm.profile(data[profile])[0].node==node.name
  assert ('INPUT = '+key).encode() in data[dm.CSP]
  assert drv.read_ksanim(data[motion]).frame_count==31
  other = next(k for k in dm.PEDALS if k!=key)
  with pytest.raises(ValueError,match='already assigned'):
    dm.pedal_files(files.original,other,pedal,clip)
  second = dm.pedal_files(files.original,key,replace(pedal,invert=True),clip)
  assert b'(|0=1|1=0|)' in second[dm.CSP]
  assert second[dm.CSP].count(b'[ANIMATION_...]')==1
  with pytest.raises(ValueError):
    dm.pedal_files({**files.original,motion:b'other'},key,pedal,clip)
  with pytest.raises(ValueError):
    dm.pedal_files({**files.original,dm.CSP:data[dm.CSP]+b'TIME=1\n'},key,pedal,clip)


def test_conflict_backup_and_rollback(tmp_path,monkeypatch):
  (tmp_path/'animations').mkdir()
  (tmp_path/dm.SHIFT).write_bytes(b'old')
  files = dm.Files(tmp_path,'steer.ksanim')
  (tmp_path/dm.SHIFT).write_bytes(b'external')
  with pytest.raises(ValueError):
    files.save({dm.SHIFT:b'new'})
  assert (tmp_path/dm.SHIFT).read_bytes()==b'external'
  files = dm.Files(tmp_path,'steer.ksanim')
  save = dm.effects.save
  def fail_second(path,data,old):
    if path.name=='driver3d.ini':
      raise OSError('injected')
    save(path,data,old)
  monkeypatch.setattr(dm.effects,'save',fail_second)
  with pytest.raises(OSError):
    files.save({dm.SHIFT:b'new',dm.INI:b'broken'})
  assert (tmp_path/dm.SHIFT).read_bytes()==b'external'
  assert b'external' in [p.read_bytes() for p in (tmp_path/'animations').glob('*.bak')]
  with pytest.raises(ValueError):
    dm.Files(tmp_path,'../outside.ksanim')


def test_packed_settings_cannot_be_overwritten(tmp_path,monkeypatch):
  (tmp_path/'data.acd').write_bytes(b'packed')
  monkeypatch.setattr('acsdk.cardata._archive',lambda *_:({'driver3d.ini':b'original'},''))
  files = dm.Files(tmp_path,'steer.ksanim')
  assert files.original[dm.INI]==b'original'
  with pytest.raises(ValueError,match='packed'):
    files.save({dm.INI:b'new',dm.SHIFT:b'clip'})
  assert not (tmp_path/dm.INI).exists()
  assert not (tmp_path/dm.SHIFT).exists()
