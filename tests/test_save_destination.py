"""Saving an existing car must never redirect subsequent edits to the donor."""
from pathlib import Path
import os
import sys

import pytest

from acsdk import carfolder, kn5, project
from tests.test_carbase import _car_model


@pytest.mark.skipif(sys.platform.startswith('linux') and not (
  os.getenv('DISPLAY') or os.getenv('WAYLAND_DISPLAY')), reason='Requires a desktop')
def test_ctrl_s_follows_saved_car(tmp_path,monkeypatch):
  pytest.importorskip('PySide6')
  pytest.importorskip('OpenGL')
  from acsdk.ui.editor import Editor, QtWidgets, configure_opengl
  if not QtWidgets.QApplication.instance():
    configure_opengl()
  app=QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
  e=Editor()
  try:
    model=_car_model()
    a=tmp_path/'source_car'
    b=tmp_path/'new_car'
    src=a/'source_car.kn5'
    target=b/'new_car.kn5'
    for d in (a,b):
      car=carfolder.CarProject(d.name,str(d),saved=True)
      car.make_structure()
      kn5.write(model,car.model_path)
    e.car=carfolder.CarProject.open_folder(str(a))
    e._set_model(model,str(src),'kn5',set())
    monkeypatch.setattr(e,'_error',lambda *args:pytest.fail(str(args)))
    monkeypatch.setattr(e,'_check_car_health',lambda *a,**k:None)
    monkeypatch.setattr(e,'_write_preview',lambda:None)
    monkeypatch.setattr(QtWidgets.QMessageBox,'warning',lambda *a,**k:pytest.fail(str(a[1:])))
    assert e._save_as(dict(donor=None,dest=str(b),model_file=target.name,brand='',name=''))
    assert Path(e.source)==target and e.car.car_id==b.name
    e.model.materials[0].name='edited_after_save_as'
    e._set_dirty(True)
    assert e.save()
    assert kn5.read(src).materials[0].name!='edited_after_save_as'
    assert kn5.read(target).materials[0].name=='edited_after_save_as'
  finally:
    e.deleteLater()
    app.processEvents()


def test_existing_backup(tmp_path):
  src=tmp_path/'sampleA'
  dst=tmp_path/'sampleB'
  p=carfolder.CarProject('sampleA',str(src),saved=True)
  p.make_structure()
  d=carfolder.CarProject('sampleB',str(dst),saved=True)
  d.make_structure()
  kn5.write(_car_model(),d.model_path)
  for folder in (src,dst):
    for f in ('sampleB.kn5.bak','sfx/GUIDs.txt','extension/config/details.ini','data/old.ini'):
      file=folder/f
      file.parent.mkdir(exist_ok=True,parents=True)
      file.write_text(folder.name)
  p.save_to(str(dst),_car_model(),'sampleB.kn5')
  values={f:(dst/f).read_text() for f in ('sampleB.kn5.bak','sfx/GUIDs.txt','extension/config/details.ini','data/old.ini')}
  assert set(values.values())=={'sampleB'}


def test_save_as_failed(tmp_path,monkeypatch):
  src=tmp_path/'src'
  dst=tmp_path/'dst'
  p=carfolder.CarProject('src',str(src),saved=True)
  p.make_structure()
  d=carfolder.CarProject('dst',str(dst),saved=True)
  d.make_structure()
  kn5.write(_car_model(),d.model_path)
  def fail(*a): raise OSError('simulated full disk')
  monkeypatch.setattr(kn5,'write',fail)
  with pytest.raises(OSError):
    p.save_to(str(dst),_car_model(),'replacement.kn5')
  assert Path(p.work_dir)==src
  assert p.model_file=='src.kn5'
  assert carfolder.lods_model(dst)=='dst.kn5'


def test_settings_are_atomic(tmp_path,model,monkeypatch):
  path=tmp_path/'body.fbx.acsdk.json'
  path.write_bytes(b'old')
  def broken(data,fp,**kwargs):
    fp.write('{')
    raise OSError('disk full')
  monkeypatch.setattr(project.json,'dump',broken)
  with pytest.raises(OSError):
    project.save(path,model)
  assert path.read_bytes()==b'old'
  assert list(tmp_path.iterdir())==[path]


def test_failed_final_rename_restores_lod(tmp_path,model,monkeypatch):
  car=carfolder.CarProject('original',str(tmp_path/'original'),saved=True)
  car.make_structure()
  dest=tmp_path/'other'
  dest.mkdir()
  original=os.replace
  def fail(src,dst):
    if Path(dst)==dest/'new.kn5':
      raise PermissionError('locked')
    return original(src,dst)
  monkeypatch.setattr(os,'replace',fail)
  def repair(path):
    carfolder.write_lods(str(dest),'new.kn5')
  with pytest.raises(PermissionError):
    car.save_to(str(dest),model,'new.kn5',before_write=repair)
  assert not (dest/'data/lods.ini').exists()
  assert car.model_file=='original.kn5' and not (dest/'new.kn5').exists()


def test_interrupted_backup_is_not_reused(tmp_path,model,monkeypatch):
  car = carfolder.CarProject('original',str(tmp_path/'original'),saved=True)
  car.make_structure()
  kn5.write(model,car.model_path)
  old = Path(car.model_path).read_bytes()
  backup = Path(car.model_path+'.bak')
  def fail(src,dst,*a,**kw):
    dst.write(b'partial')
    raise OSError('disk full')
  with monkeypatch.context() as patch:
    patch.setattr(carfolder.shutil,'copyfileobj',fail)
    with pytest.raises(OSError):
      car.write_model(model)
  assert not backup.exists()
  assert Path(car.model_path).read_bytes()==old
  car.write_model(model)
  assert backup.read_bytes()==old
