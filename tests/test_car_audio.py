import os
from pathlib import Path
import uuid

import pytest

from acsdk import car_audio as audio
from acsdk.car_audio import Bank, Mix, SoundProject, VOLUME, PITCH


def _car(folder,game=None,events=('engine_ext','engine_int','turbo')):
  sfx = folder/'sfx'
  sfx.mkdir(parents=True)
  body = b'FEV '+folder.name.encode()
  path = sfx/(folder.name+'.bank')
  path.write_bytes(b'RIFF'+len(body).to_bytes(4,'little')+body)
  ids = game/'content/sfx/GUIDs.txt' if game else sfx/'GUIDs.txt'
  ids.parent.mkdir(parents=True,exist_ok=True)
  paths = [f'event:/cars/{folder.name}/{event}' for event in events]
  paths += [f'bank:/{folder.name}',f'event:/cars/{folder.name}_drift/engine_int',
            'bus:/grp_engine_ext','bank:/common','bank:/other']
  ids.write_text(''.join(f'{{{uuid.uuid4()}}} {key}\n' for key in paths))
  return path,ids


def test_audio_preserves_unedited_csp():
  raw = (b'\xef\xbb\xbf[LIGHT_SERIES_0]\r\nMESHES=Lamp\r\n[audio_volume]\r\n'
         b'  engine_ext = 0.657   ; track\r\nENGINE_INT=0.88555\r\nWIND=0.39\r\n')
  m = Mix(raw)
  assert m.values[VOLUME,'ENGINE_EXT']==.657
  assert m.render(m.values)==raw
  assert m.render({(VOLUME,'ENGINE_EXT'):1.08})==raw.replace(b'0.657',b'1.08')
  fresh = m.render({(PITCH,'ENGINE_INT'):.95,(VOLUME,'TURBO'):0})
  assert b'TURBO=0\r\n' in fresh and b'[AUDIO_PITCH]\r\nENGINE_INT=0.95\r\n' in fresh
  assert fresh.count(b'audio_volume')==1 and b'ENGINE_INT=0.88555' in fresh


@pytest.mark.parametrize('bad',[b'$MY_GAIN',b'NaN',b'1\nENGINE_EXT=1.5'])
def test_audio_preserves_ambiguous_values(bad):
  raw = b'[AUDIO_VOLUME]\nENGINE_EXT='+bad+b'\n'
  m = Mix(raw)
  assert (VOLUME,'ENGINE_EXT') in m.locked
  with pytest.raises(ValueError):
    m.render({(VOLUME,'ENGINE_EXT'):.5})
  assert m.render({(VOLUME,'ENGINE_INT'):.8}).startswith(raw)


def test_mix_without_bank_or_unpacked_data(tmp_path):
  (tmp_path/'data.acd').write_bytes(b'packed')
  project = SoundProject(tmp_path,None)
  assert project.current is None and project.problem
  assert project.save(project.mix.values) is None
  assert not (tmp_path/'extension').exists()
  project.save({(VOLUME,'ENGINE_INT'):0,(PITCH,'ENGINE_EXT'):1.15})
  assert (tmp_path/'data.acd').read_bytes()==b'packed'
  assert not (tmp_path/'sfx').exists()
  current = SoundProject(tmp_path,None)
  assert current.mix.values[VOLUME,'ENGINE_INT']==0
  assert current.mix.values[PITCH,'ENGINE_EXT']==1.15
  assert current.save(current.mix.values) is None


def test_sound_donor_remaps_only_matching_events_and_backs_up(tmp_path):
  a = tmp_path/'my_car'
  b = tmp_path/'gt'
  old,oldids = _car(a)
  source,ids = _car(b,tmp_path)
  before = {p:p.read_bytes() for p in (old,oldids,source,ids)}
  project = SoundProject(a,tmp_path)
  bank = Bank.load(b,tmp_path)
  assert len(bank.events)==3
  backup = project.save(project.mix.values,bank)
  current = Bank.load(a,tmp_path)
  assert current.events==bank.events and current.mapping['']==bank.mapping['']
  assert b'event:/cars/my_car/engine_ext' in oldids.read_bytes()
  assert b'bank:/my_car' in oldids.read_bytes() and b'bus:/grp_engine_ext' in oldids.read_bytes()
  assert b'gt_drift' not in oldids.read_bytes() and b'bank:/other' not in oldids.read_bytes()
  assert old.read_bytes()==before[source]
  assert not (a/project.ext).exists()
  for p in (old,oldids):
    assert (backup/p.relative_to(a)).read_bytes()==before[p]
  assert ids.read_bytes()==before[ids] and source.read_bytes()==before[source]


def test_sound_bad_banks_and_same_car(tmp_path):
  path,ids = _car(tmp_path,events=('engine_ext',))
  project = SoundProject(tmp_path,None)
  with pytest.raises(ValueError,match='both'):
    project.current.retarget('another')
  with pytest.raises(ValueError,match='different'):
    project.save({},project.current)
  ids.write_text('invalid guid')
  with pytest.raises(ValueError,match='No engine events'):
    Bank.load(tmp_path)
  path.write_bytes(b'RIFF\xff\xff\xff\xffFEV ')
  with pytest.raises(ValueError,match='incomplete'):
    Bank.load(tmp_path)


def test_sound_detect_external_edits(tmp_path):
  a,b = tmp_path/'a',tmp_path/'b'
  path,_ = _car(a)
  _,ids = _car(b)
  project = SoundProject(a,None)
  before = path.read_bytes()
  donor = Bank.load(b)
  ids.write_text(ids.read_text().replace('turbo','gear_int'))
  with pytest.raises(ValueError,match='donor'):
    project.save({},donor)
  (a/'extension').mkdir()
  (a/project.ext).write_bytes(b'[OTHER]\n')
  with pytest.raises(ValueError,match='outside'):
    project.save({(VOLUME,'TURBO'):1.4},Bank.load(b))
  assert path.read_bytes()==before and (a/project.ext).read_bytes()==b'[OTHER]\n'


def test_sound_rollback(tmp_path,monkeypatch):
  a,b = tmp_path/'a',tmp_path/'b'
  path,ids = _car(a)
  _car(b)
  before = path.read_bytes(),ids.read_bytes()
  project = SoundProject(a,None)
  replace = os.replace
  def failure(src,dst):
    if Path(dst)==ids:
      raise PermissionError('locked')
    return replace(src,dst)
  monkeypatch.setattr(os,'replace',failure)
  with pytest.raises(PermissionError):
    project.save({(PITCH,'ENGINE_INT'):.95},Bank.load(b))
  assert (path.read_bytes(),ids.read_bytes())==before
  assert not (a/project.ext).exists()


def test_audio_rev_range(tmp_path):
  assert audio.rev_range(tmp_path)==(900,7000)
  (tmp_path/'data').mkdir()
  ini = tmp_path/'data/engine.ini'
  ini.write_bytes(b'[ENGINE_DATA]\nMINIMUM=930\nLIMITER=8500\n')
  assert audio.rev_range(tmp_path)==(930,8500)
  ini.write_bytes(b'[ENGINE_DATA]\nMINIMUM=900\nLIMITER=0\n')
  assert audio.rev_range(tmp_path)==(900,7000)


def test_audio_window_edits_and_cancel(tmp_path):
  from acsdk.ui.editor import configure_opengl,QtWidgets as W
  from acsdk.ui.sound_window import SoundWindow
  if not W.QApplication.instance():
    configure_opengl()
  app = W.QApplication.instance() or W.QApplication([])
  _car(tmp_path)
  d = SoundWindow(None,tmp_path,None,silent=True)
  assert not d.save_btn.isEnabled() and not d.play.isEnabled()
  d.gas.spin.setValue(72)
  d.rpm.spin.setValue(4900)
  assert not d.save_btn.isEnabled()
  d.rows[PITCH,'ENGINE_EXT'].spin.setValue(112)
  assert d.save_btn.isEnabled() and d.values[PITCH,'ENGINE_EXT']==1.12
  assert d.values[PITCH,'ENGINE_INT']==1
  d._reset(False)
  assert not d.save_btn.isEnabled()
  d.rows[VOLUME,'ENGINE_INT'].spin.setValue(0)
  d.reject()
  assert not (tmp_path/'extension').exists()
  d.deleteLater()
  app.processEvents()
