import copy
import io
import time

from PIL import Image
import pytest

from acsdk import convert, kn5, project, texture_manager as tm
from tests.test_effects import _qt_app
from tests.test_psd import psd


def png(alpha=255):
  out = io.BytesIO()
  Image.new('RGBA',(16,8),(120,60,30,alpha)).save(out,'PNG')
  return out.getvalue()


def test_missing_links_and_placeholders(model,tmp_path):
  mat = model.materials[0]
  mat.set_texture('txNormal','Trim.PSD')
  mat.set_texture('txMaps','maps.dds')
  mat.set_texture('txDetail','FABRIC.psd')
  model.textures.extend([kn5.Texture('trim.png',png()),
                         kn5.Texture('MAPS.dds',convert.checker_dds())])
  sub = tmp_path/'t'/'t'
  sub.mkdir(parents=True)
  (sub/'Maps.PNG').write_bytes(png(170))
  (sub/'fabric.psd').write_bytes(psd())
  original = kn5.write(model)
  entries = tm.inventory(model)
  assert not entries['road.dds'].missing and entries['maps.dds'].missing
  assert entries['trim.psd'].users==(('road','txNormal'),)
  staged,errors = tm.plan(entries,{},entries,'missing',tmp_path)
  assert not errors
  assert staged['trim.psd'].link=='trim.png'
  assert staged['fabric.psd'].name=='FABRIC.png'
  assert staged['maps.dds'].data[84:88]==b'DXT5'
  # A relink follows a subsequent rename, even when both were separate actions.
  staged,errors = tm.plan(entries,staged,['trim.png'],'dds')
  assert not errors and kn5.write(model)==original
  tm.apply(model,entries,staged)
  assert len(model.textures)==4 and not model.texture('Trim.PSD')
  assert mat.texture('txNormal')=='trim.dds' and mat.texture('txMaps')=='MAPS.dds'
  assert model.texture('trim.dds').data[84:88]==b'DXT1'
  assert int.from_bytes(model.texture('trim.dds').data[28:32],'little')==5
  assert model.texture('FABRIC.png').data==convert.psd_image(psd())
  assert (sub/'fabric.psd').read_bytes()==psd()
  assert not any(e.missing for e in tm.inventory(kn5.read(kn5.write(model))).values())


def test_batch_matches_ambiguous_failed_and_stale(model,tmp_path):
  model.textures.extend([kn5.Texture('x.png',png()),kn5.Texture('bad.jpg',png())])
  for directory in ('a','b','skins/paint'):
    (tmp_path/directory).mkdir(parents=True)
  (tmp_path/'a/ROAD.dds').write_bytes(png())
  (tmp_path/'b/road.png').write_bytes(png(0))
  (tmp_path/'skins/paint/road.dds').write_bytes(png(120))
  (tmp_path/'a/x.png').write_bytes(png(100))
  (tmp_path/'b/x.png').write_bytes(png(50))
  (tmp_path/'bad.jpg').write_bytes(b'broken')
  entries = tm.inventory(model)
  changes,errors = tm.plan(entries,{},entries,'folder',tmp_path)
  assert set(errors)=={'x.png','bad.jpg'} and 'Several' in errors['x.png']
  assert list(changes)==['road.dds'] and changes['road.dds'].data[84:88]==b'DXT1'
  retry,errors = tm.plan(entries,changes,['road.dds'],'replace',tmp_path/'bad.jpg')
  assert retry==changes and errors
  stop,_ = tm.plan(entries,changes,entries,'dds',cancelled=lambda:True)
  assert stop==changes
  model.materials[0].set_texture('txNormal','x.png')
  baseline = kn5.write(model)
  with pytest.raises(ValueError,match='changed'):
    tm.apply(model,entries,changes)
  assert kn5.write(model)==baseline


def test_conflicting_names_and_car_overrides(model,tmp_path):
  model.textures.extend(kn5.Texture(n,png()) for n in
      ['road.png','logo.png','leather.png','mask.png','a.png','a.jpg','b.png','B.PNG'])
  (tmp_path/'skins/black').mkdir(parents=True)
  (tmp_path/'skins/black/logo.png').write_bytes(png())
  (tmp_path/'skins/black/leather.dds').write_bytes(png())
  (tmp_path/'extension').mkdir()
  (tmp_path/'extension/ext_config.ini').write_text('[SHADER_REPLACEMENT_...]\nRESOURCE_FILE_0 = Mask.PNG')
  entries = tm.inventory(model)
  staged,errors = tm.plan(entries,{},entries,'dds',car=tmp_path)
  assert list(staged)==['a.png']
  assert set(errors)=={'road.png','logo.png','leather.png','mask.png','a.jpg','b.png'}
  assert all('skin or CSP' in errors[n] for n in ('logo.png','leather.png','mask.png'))


def test_fbx_override_survives_project_reload(model,tmp_path):
  baseline = copy.deepcopy(model)
  source = tmp_path/'new.png'
  source.write_bytes(png(153))
  entries = tm.inventory(model)
  staged,errors = tm.plan(entries,{},entries,'replace',source,imported={'road.dds'})
  assert not errors
  tm.apply(model,entries,staged)
  file = tmp_path/'test.fbx.acsdk.json'
  project.save(file,model,{'road.dds'})
  project.apply(baseline,project.load(file))
  assert baseline.materials[0].texture('txDiffuse')=='road_sdk.dds'
  assert baseline.texture('road_sdk.dds').data==model.texture('road_sdk.dds').data
  assert baseline.texture('road.dds').data==entries['road.dds'].data


def test_manager_batch_preview_undo_redo(model,tmp_path):
  app = _qt_app()
  from PySide6 import QtCore as C
  from acsdk.ui.editor import Editor
  from acsdk.ui.texture_manager import TextureManager
  model.textures.append(kn5.Texture('trim.png',png()))
  model.materials[0].set_texture('txNormal','Trim.PSD')
  (tmp_path/'road.png').write_bytes(png())
  original = kn5.write(model)
  e = Editor()
  e._set_model(model,str(tmp_path/'model.kn5'),'kn5',set())
  e.mat_list.setCurrentRow(0)
  d = TextureManager(e)
  def settle():
    deadline = time.monotonic()+10
    while (d.job or d.preview_job) and time.monotonic()<deadline:
      app.processEvents()
      time.sleep(.005)
    assert not d.job and not d.preview_job
  try:
    d.find.click()
    settle()
    assert list(d.changes)==['trim.psd']
    d.table.setCurrentItem(d.rows['trim.png'])
    d.dds.click()
    settle()
    assert 'DXT1' in d.images[1][1].text()
    d.search.setText('road.dds')
    d.select_visible()
    assert d.selected()==['road.dds']
    d.match.click()
    settle()
    assert len(d.changes)==3
    d.revert.click()
    assert len(d.changes)==2 and kn5.write(model)==original
    d.commit.click()
    assert e.dirty and e.undo_stack.count()==1
    assert model.materials[0].texture('txNormal')=='trim.dds'
    assert e.tex_list.count()==len(model.textures)
    e.a_undo.trigger()
    assert not e.dirty and kn5.write(model)==original
    e.a_redo.trigger()
    assert e.dirty and model.texture('trim.dds')
  finally:
    d.close()
    d.deleteLater()
    app.sendPostedEvents(d,C.QEvent.DeferredDelete)
    e._set_dirty(False)
    e.close()
    e.deleteLater()
    app.sendPostedEvents(e,C.QEvent.DeferredDelete)
