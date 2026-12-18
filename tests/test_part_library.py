import copy
import numpy as np
import pytest
from acsdk import kn5, model_tools, part_library as lib, project


def test_pedal_profiles_in_version_snapshots():
  from acsdk import driver_motion,studio_files
  for key in driver_motion.PEDALS:
    for path in driver_motion.paths(key):
      assert studio_files.version_document(path)
  assert not studio_files.version_document('animations/unrelated.acsdk.json')


def test_library_preserves_assemblies_resources_and_world(model,tmp_path):
  mesh = model.meshes()[0][0]
  other = copy.deepcopy(mesh)
  other.name = 'spoke'
  a = kn5.Node(kn5.NODE,'axle',children=[mesh],matrix=model_tools.transform((1,2,-3),(10,32,93),.4))
  b = kn5.Node(kn5.NODE,'axle',children=[other],matrix=np.diag([-1.,1.,1.,1.]))
  model.root.children = [a,b]
  for i in range(40):
    model.root = kn5.Node(kn5.NODE,'A',children=[model.root],
                          matrix=model_tools.transform((.03,.01,-.02),(1,3,-4),1.01))
  model.materials[0].set_texture('txNormal','absent.dds')
  model.materials.append(kn5.Material('Unrelated'))
  model.textures.append(kn5.Texture('other.dds',b'unrelated pixels'))
  before = kn5.write(model)
  part,missing = lib.extract(model,[mesh,b,a,mesh])
  assert missing==['absent.dds'] and len(part.meshes())==2
  assert len(part.materials)==len(part.textures)==1
  assert len({n.name for n in part.root.children})==2
  out = lib.save(tmp_path,part,'Кованый диск','Wheels','sport','source.kn5',missing)
  result = kn5.read(lib.model_path(out))
  for (n,m,_),(orig,world,_) in zip(result.meshes(),model.meshes()):
    assert np.allclose(m,world,atol=1.e-6)
    assert np.sign(np.linalg.det(m))==np.sign(np.linalg.det(world))
    assert n.name==orig.name and n.material==0
  assert result.textures[0].data==model.textures[0].data
  assert before==kn5.write(model)
  assert lib.catalog(tmp_path)[0][0][1]['name']=='Кованый диск'


def test_part_storage_distinct_ids_and_recovery(model,tmp_path):
  a,b = [lib.save(tmp_path,model,'A/../B','Wheels','','car.kn5',[]) for _ in range(2)]
  assert a!=b and a.parent==b.parent==tmp_path
  initial = lib.metadata(a)
  lib.update(a,initial,archived=True)
  with pytest.raises(ValueError):
    lib.update(a,initial,name='stale')
  lib.update(a,lib.metadata(a),archived=False,name='Restored')
  assert not lib.metadata(a)['archived'] and lib.metadata(a)['name']=='Restored'
  (b/'info.json').write_bytes(b'invalid')
  assert lib.catalog(tmp_path)==([(a,lib.metadata(a))],1)


def test_reject_invalid_assemblies(model):
  n = model.meshes()[0][0]
  for selection in ([],[copy.deepcopy(n)]):
    with pytest.raises(ValueError):
      lib.extract(model,selection)
  n.kind = kn5.SKINNED_MESH
  with pytest.raises(ValueError,match='skinned'):
    lib.extract(model,[n])
  n.kind = kn5.MESH
  model.root.matrix[0,0] = 0
  with pytest.raises(ValueError,match='transform'):
    lib.extract(model,[n])


def test_dashboard_anchor_survives_full_sync(model):
  fresh = copy.deepcopy(model)
  model.root.children.append(kn5.Node(kn5.NODE,'SDK_DISPLAY_1',matrix=model_tools.transform((.75,.3,.2),(0,90,0),1)))
  settings = project.extract(model)
  project.apply(fresh,settings)
  project.apply(fresh,settings)
  anchors = [n for n,_,_ in fresh.root.walk() if n.name=='SDK_DISPLAY_1']
  assert len(anchors)==1 and np.allclose(anchors[0].matrix,model.root.children[-1].matrix)
