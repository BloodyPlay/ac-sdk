import copy
from pathlib import Path
from types import SimpleNamespace
import threading
import time
from zipfile import ZipFile

import numpy as np
import pytest

from acsdk import (blend_source, carbase, convert, datarepair, kn5, model_tools as models,
                   practice, project, recognition, studio_files as files)


@pytest.mark.parametrize('action',['Add','Attach','Replace','Replace group'])
def test_donor_round_trip(model,action,tmp_path):
  donor = copy.deepcopy(model)
  donor.textures[0].data = b'another texture'
  donor.root.matrix[3,0] = 3
  model.root.matrix[3,0] = -1
  mesh = model.root.children[0]
  hub = kn5.Node(kn5.NODE,'WHEEL_LF',matrix=np.eye(4),children=[mesh])
  hub.matrix[3,2] = 1.5
  model.root.children = [hub]
  base = copy.deepcopy(model)
  target = hub if action.endswith('group') else mesh
  group = models.attach(model,donor,[donor.root.children[0]],target,action.split()[0],offset=(0,.2,0))
  assert len(model.meshes())==(1 if action.startswith('Replace') else 2)
  added,world,path = next(row for row in model.meshes() if group.name in row[2])
  assert np.allclose(world[3,:3],[3,.2,0] if action=='Add' else [-1,.2,1.5])
  assert donor.root.children[0].name=='1ROAD'
  assert added.material==1 and model.materials[1].name!='road'
  tex = model.materials[1].texture('txDiffuse')
  assert tex.lower()!='road.dds' and model.texture(tex).data==b'another texture'
  saved = tmp_path/'saved.json'
  project.save(saved,model,['road.dds'])
  settings = project.load(saved)
  assert 'imported_parts' not in blend_source.overrides(settings,False)
  base.materials.append(kn5.Material('Unrelated'))
  for _ in range(2):
    project.apply(base,blend_source.overrides(settings,True))
    assert len(base.meshes())==len(model.meshes())
    item = next(row for row in base.meshes() if row[2]==path)
    assert np.allclose(item[1],world)
    assert item[0].material==2 and base.texture(tex).data==b'another texture'


def test_link_options_belong_to_original_source(tmp_path):
  pytest.importorskip('PySide6')
  from acsdk.ui.blender_link import source_options
  original = tmp_path/'source.fbx'
  editor = SimpleNamespace(source_kind='fbx',source=str(original),fbx_options=('Z',.001),
                           material_options={'texture_dir':'overrides'})
  assert source_options(editor,original)==dict(force_up='Z',scale_override=.001,texture_dir='overrides')
  for other in ['other.fbx','source.blend']:
    assert source_options(editor,tmp_path/other)=={}


def test_duplicate_donor_material_names(model):
  base = copy.deepcopy(model)
  models.attach(model,base,[base.meshes()[0][0]])
  model.materials[1].name = 'road'
  model.materials[1].set_prop('ksDiffuse',.125)
  settings = project.extract(model)
  assert [m.name for m in model.materials]==['road','road']
  other = copy.deepcopy(base)
  project.apply(base,settings)
  assert [base.materials[n.material].prop('ksDiffuse').a for n,_,_ in base.meshes()]==[.75,.125]
  alias = settings['imported_parts'][0]['materials'][0]
  other.materials.extend([kn5.Material(alias),kn5.Material(alias)])
  with pytest.raises(ValueError,match='conflicts'):
    project.apply(other,settings)
  other.materials.pop()
  settings['source_materials'] = {'road':{}}
  with pytest.raises(ValueError,match='conflicts'):
    project.apply(other,settings)


def test_link_geometry_in_parent_space(model):
  pytest.importorskip('PySide6')
  from acsdk.ui.blender_link import transfer
  source = copy.deepcopy(model)
  source.root.matrix[3,0] = 1.5
  model.materials[0].shader = 'ksPerPixelReflection'
  new,count = transfer(model,source)
  assert count==1 and new is not model
  assert new.materials[0].shader=='ksPerPixelReflection'
  assert np.allclose(new.meshes()[0][0].vertices['pos'],np.eye(3)+[1.5,0,0])
  assert np.allclose(model.meshes()[0][0].vertices['pos'],np.eye(3))


def test_grid_lods(model,tmp_path):
  x,y = np.meshgrid(np.arange(12),np.arange(12))
  pos = np.column_stack((x.ravel(),y.ravel(),np.zeros(x.size)))
  n = np.arange(x.size).reshape(x.shape)[:-1,:-1].ravel()
  tri = np.stack((n,n+1,n+12,n+1,n+13,n+12),axis=1).ravel()
  grid = convert.make_mesh_node('floor',pos,np.tile([0.,0.,1.],(len(pos),1)),pos[:,:2],tri,0)
  model.root.children.append(grid)
  names = ['body.kn5','body_lod_b.kn5']
  kn5.write(model,tmp_path/names[0])
  raw = (tmp_path/names[0]).read_bytes()
  config = tmp_path/'data/lods.ini'
  config.parent.mkdir()
  config.write_bytes(b'[LOD_HR]\nFILE=dash.kn5\n[LOD_2]\nFILE=obsolete.kn5\n')
  expected = files.snapshot(tmp_path,names+['data/lods.ini'])
  counts,backup = models.build_lods(tmp_path,model,names,[15,500],[.5],expected)
  assert 1<counts[0]<len(tri)//3+1
  assert (tmp_path/names[0]).read_bytes()==raw
  assert b'obsolete' in (backup/'data/lods.ini').read_bytes() and 'obsolete' not in config.read_text()
  assert files.active_models(tmp_path)==names+['dash.kn5']
  out = kn5.read(tmp_path/names[1]).meshes()[-1][0]
  assert out.indices.max()<len(out.vertices)
  assert np.allclose(out.vertices['pos'][:,:2],out.vertices['uv'])
  with pytest.raises(ValueError):
    models.lod_config(None,names,[21,20])
  with pytest.raises(ValueError):
    models.lod_config(None,['A.kn5','a.kn5'],[1,2])


def test_hull(tmp_path):
  lo,hi = np.array([-1,.1,-2]),np.array([1,1.5,2])
  model = models.collider(lo,hi,.12)
  out = tmp_path/'collider.kn5'
  kn5.write(model,out)
  assert datarepair._collider_kind(out,carbase.collider_kn5(lo,hi))=='custom'
  v = kn5.read(out).meshes()[0][0].vertices
  assert np.isclose(v['pos'][v['pos'][:,1]>1,0].max(),.76)
  assert np.isfinite(v['normal']).all()


def test_light_and_surface_suggestions(model):
  a = model.root.children[0]
  a.name = 'Window_glass'
  for name in ['rear_indicator_l','Headlight_trim','Body_Paint','headlight_beam']:
    n = copy.deepcopy(a)
    n.name = name
    model.root.children.append(n)
  glass,blink,trim,paint,beam = recognition.analyse(model)
  assert blink.light=='Left indicator (CSP)' and not trim.light
  assert beam.light=='Low beam' and glass.profile=='Clear glass' and paint.profile=='Body paint'
  recognition.assign(model,[(a,glass.profile)])
  assert a.transparent and a.material!=paint.node.material
  assert model.materials[a.material].texture('txDiffuse').lower()=='road.dds'
  before = {'extension/ext_config.ini':b'[OTHER]\nKEEP=1\n','data/lights.ini':None}
  out = recognition.light_files(before,[(i.node.name,i.light) for i in [blink,beam]],False)
  assert b'KEEP=1' in out['extension/ext_config.ini']
  assert b'rear_indicator_l' in out['extension/ext_config.ini']
  assert b'headlight_beam' in out['data/lights.ini']
  with pytest.raises(ValueError):
    recognition.light_files(before,[(beam.node.name,beam.light)],True)


def test_commit_staged_and_conflicts(tmp_path):
  def fail(f):
    raise OSError('failed generation')
  p = tmp_path/'a.ini'
  p.write_bytes(b'original')
  changes = {'a.ini':b'new','b.ini':fail}
  expected = files.snapshot(tmp_path,changes)
  with pytest.raises(OSError):
    files.commit(tmp_path,changes,expected)
  assert p.read_bytes()==b'original' and not (tmp_path/'b.ini').exists()
  p.write_bytes(b'external')
  with pytest.raises(ValueError):
    files.commit(tmp_path,changes,expected)
  assert p.read_bytes()==b'external'
  for name in ['..\\bad','..//bad','c:bad','some/CON.ttf:bad','/outside']:
    with pytest.raises(ValueError):
      files.local(tmp_path,name)


def test_package_versions_and_card(tmp_path,model):
  root = tmp_path/'car'
  root.mkdir()
  data = {'extension/ext_config.ini':b'[MODEL_REPLACEMENT_0]\nINSERT=wing.kn5\n',
          'ui/ui_car.json':b'{"untouched":5,"specs":{"weight":"900 kg"}}',
          'data/lods.ini':b'[LOD_0]\nFILE=car.kn5\n','car.kn5':kn5.write(model),
          'wing.kn5':b'w','old_model.kn5':b'other','animations/test.ksanim.acsdk.json':b'{}',
          'data/curve.csv':b'1,2','skins/red/preview.jpg':b'jpg','backup_sdk_10/secret.txt':b'ignore'}
  files.commit(root,data,files.snapshot(root,data))
  card = files.card(root,{'name':'Great','specs.bhp':'300','tags':'red, test'})
  assert card['untouched']==5 and card['specs']['weight']=='900 kg' and card['tags']==['red','test']
  archive = tmp_path/'mod.zip'
  files.package(root,archive)
  with ZipFile(archive) as z:
    names = z.namelist()
    assert 'content/cars/car/wing.kn5' in names and 'content/cars/car/car.kn5' in names
    assert not any('backup' in k or 'old_model' in k or 'acsdk.json' in k for k in names)
  with pytest.raises(ValueError):
    files.package(root,root/'mod.zip')
  pytest.importorskip('PySide6')
  from acsdk.ui.release_tools import read_version,save_version
  path = tmp_path/'version.acversion'
  save_version(path,model,{'folder':str(root)},root)
  (root/'data/curve.csv').write_bytes(b'changed')
  (root/'animations/test.ksanim.acsdk.json').write_bytes(b'changed')
  _,_,changes,expected = read_version(path,root,True)
  assert set(changes)=={'data/curve.csv','animations/test.ksanim.acsdk.json'}
  files.commit(root,changes,expected)
  assert (root/'data/curve.csv').read_bytes()==b'1,2'


@pytest.mark.parametrize('external',[False,True])
def test_practice_restore(tmp_path,monkeypatch,external):
  (tmp_path/'acs.exe').touch()
  (tmp_path/'content/cars/test/skins/red').mkdir(parents=True)
  track = tmp_path/'content/tracks/drift/models_short.ini'
  track.parent.mkdir(parents=True)
  track.touch()
  assert ('drift','short') in practice.tracks(tmp_path)
  ini = tmp_path/'race.ini'
  original = b'[REMOTE]\nACTIVE=1\n[remote]\nactive=1\n[CAR_1]\nMODEL=ai\n[SESSION_2]\nTYPE=2\n'
  ini.write_bytes(original)
  stop = threading.Event()
  class Process:
    def wait(self):
      stop.wait(3)
      return 0
  def launch(args,cwd):
    assert Path(args[0])==tmp_path/'acs.exe' and cwd==tmp_path
    return Process()
  monkeypatch.setattr(practice.subprocess,'check_output',lambda *a,**kw:b'')
  monkeypatch.setattr(practice.subprocess,'Popen',launch)
  drive = practice.Drive()
  params = (tmp_path,ini,'test','red','drift','short',5)
  backup = drive.launch(*params)
  try:
    data = ini.read_text()
    assert 'ACTIVE=1' not in data.upper() and data.upper().count('[REMOTE]')==1
    assert '[CAR_1]' not in data and '[SESSION_2]' not in data
    assert 'ACTIVE=0' in data and 'MODEL=test' in data and 'CONFIG_TRACK=short' in data
    assert backup.read_bytes()==original
    with pytest.raises(ValueError):
      drive.launch(*params)
    if external:
      ini.write_bytes(b'external edits')
  finally:
    stop.set()
  for _ in range(100):
    if not drive.running:
      break
    time.sleep(.01)
  assert not drive.running
  assert ini.read_bytes()==(b'external edits' if external else original)
  assert backup.exists()==external
