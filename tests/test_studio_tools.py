import copy
from dataclasses import replace
import json

import numpy as np
import pytest

from acsdk import ac_native, car_paint as paint, convert, kn5, project, studio_lights as rigs
from tests.test_ac_native import d3d11, _renderer


def test_paint_stock_export_shared_texture_and_fbx(model,tmp_path):
  m = model.materials[0]
  m.set_prop('ksSpecular',.5).d = (0.,4.,0.,1.)
  other = copy.deepcopy(m)
  other.name = 'Second'
  model.materials.append(other)
  original = model.textures[0].data
  style = paint.PRESETS['Amethyst pearl']
  paint.apply(model,m,style)
  assert m.shader=='ksPerPixelMultiMap' and convert.is_car_paint(m)
  assert m.prop('ksSpecular').d==(0.,4.,0.,1.)
  assert m.texture('txDiffuse')!=other.texture('txDiffuse')
  assert model.textures[0].data==original and not paint.read(model,other)
  assert paint.read(model,m)==style
  # Saving again reuses the dedicated DDS instead of adding a new texture.
  paint.apply(model,m,style)
  assert len(model.textures)==2
  full,_ = convert.fill_neutral_samplers(model)
  loaded = kn5.read(kn5.write(full))
  mat = loaded.materials[0]
  assert all(loaded.texture(mat.texture(slot)) for slot in ('txDiffuse','txMaps','txNormal'))
  np.testing.assert_allclose(paint.read(loaded,mat).parameters(),style.parameters(),rtol=1.e-6)
  dst = tmp_path/'body.fbx.acsdk.json'
  project.save(dst,model)
  restored = copy.deepcopy(model)
  restored.materials = []
  restored.textures = []
  project.apply(restored,project.load(dst))
  assert paint.read(restored,restored.materials[0])==style
  paint.clear(mat)
  assert not paint.read(loaded,mat)
  assert mat.prop('ksSpecular').d==(0.,4.,0.,1.)


def test_keep_livery_and_custom_channels(model):
  m = model.materials[0]
  data = model.textures[0].data
  paint.apply(model,m,paint.Finish(artwork=True))
  assert model.texture(m.texture('txDiffuse')).data==data
  assert paint.read(model,m).artwork
  assert len(model.textures)==1
  for prop in m.properties:
    prop.d = (1.,1.,1.,1.)
  before = kn5.write(model)
  with pytest.raises(ValueError):
    paint.apply(model,m,paint.Finish())
  assert kn5.write(model)==before


def test_studio_paint_respects_csp_variant(model,tmp_path):
  lib = tmp_path/'system/shaders/win'
  lib.mkdir(parents=True)
  for key in ('ksPerPixel','ksPerPixelMultiMap'):
    for stage in ('vs','ps'):
      (lib/f'{key}_{stage}.fxo').touch()
  paint.apply(model,model.materials[0],paint.Finish())
  mesh = copy.deepcopy(model.root.children[0])
  mesh.name = 'Bonnet'
  model.root.children.append(mesh)
  ext = tmp_path/'extension'
  ext.mkdir()
  (ext/'ext_config.ini').write_text('[SHADER_REPLACEMENT_0]\nMESHES = Bonnet\n'
                                    'SHADER = ksPerPixel\nPROP_0 = ksDiffuse, 0.9\n')
  doc,_ = ac_native.describe_materials(model,tmp_path,tmp_path)
  body,bonnet = [doc['materials'][i] for i in doc['bindings']]
  assert body['finish'] and not body['locked']
  assert 'finish' not in bonnet and 'ksDiffuse' in bonnet['locked']
  assert bonnet['props']['ksDiffuse'][0]==.9
  assert paint.read(model,model.materials[0])


def test_studio_rig_roundtrip_and_bounds():
  key = rigs.Light('Левый',(1,2,3),(0,0,0),'Spot','#ff4010',3.)
  rig = [key,replace(key,kind='Point',enabled=False)]
  assert rigs.decode(rigs.encode(rig))==rig
  assert key.gpu()[4]==3 and key.gpu()[11]>0 and rig[1].gpu()[11]==-1
  assert np.linalg.norm(key.gpu()[8:11])==pytest.approx(1.)
  for invalid in ([key]*9,[replace(key,power=-20)],[replace(key,target=(1.,2.))],
                  [replace(key,colour='missing')],[replace(key,kind='Laser')]):
    with pytest.raises(ValueError):
      rigs.decode(rigs.encode(invalid))
  doc = json.loads(rigs.encode(rig))
  doc['lights'][0]['reach'] = float('nan')
  with pytest.raises(ValueError):
    rigs.decode(json.dumps(doc))


@d3d11
def test_layered_paint_and_studio_rig(model,tmp_path):
  mesh = model.root.children[0]
  mesh.vertices['pos'] = [[-1,-1,0],[1,-1,0],[0,1,0]]
  mesh.vertices['normal'] = [0,0,1]
  mesh.vertices['tangent'] = [1,0,0]
  layer = paint.PRESETS['Candy red']
  paint.apply(model,model.materials[0],layer)
  req = dict(width=320,height=240,selected=-1,eye=[.9,.45,1.3],target=[0,0,0],
             fov=.75,exposure=1,lighting=2,filmic=False)
  bulb = rigs.Light('Red',(.3,.3,.45),(0,0,0),'Spot','#ff0000',.7)
  with _renderer(model,tmp_path) as draw:
    def frame(**kw):
      return draw(dict(req,**kw),hit=-1)[1][:,:,:3].astype(int)
    base = frame()
    stock = frame(paintIndex=0,preview=[])
    assert np.abs(stock-base).mean()>1
    for update in (dict(metallic=0),dict(pearl=1),dict(coat=0),dict(top=0),dict(flakes=1,size=5)):
      result = frame(paintIndex=0,preview=replace(layer,**update).gpu(True))
      assert np.count_nonzero(result!=base)>50
    for source in ({},dict(paintIndex=0,preview=[])):
      dark = frame(**source)
      bright = frame(fixtures=[bulb.gpu()],**source)
      assert (bright-dark)[:,:,0].max()>10
      assert np.count_nonzero(bright[:,:,1:]!=dark[:,:,1:])==0
      wrong = frame(fixtures=[replace(bulb,target=(1,1,2)).gpu()],**source)
      np.testing.assert_array_equal(wrong,dark)
    np.testing.assert_array_equal(frame(),base)


def test_studio_window_selection_and_drag(model,tmp_path,monkeypatch):
  from tests.test_effects import _qt_app
  app = _qt_app()
  from PySide6.QtCore import Qt, QPoint, QEvent
  from PySide6.QtTest import QTest
  from acsdk.ui.editor import Editor
  from acsdk.ui.studio_tools import open_paint, open_lighting
  monkeypatch.setattr(Editor,'_ac_dir',lambda self:None)
  e = Editor()
  try:
    e._set_model(model,str(tmp_path/'model.kn5'),'kn5',set())
    e._viewport_clicked(model.root.children[0])
    e.view.resize(1000,700)
    initial = kn5.write(model)
    panel = open_paint(e)
    assert panel.mat is model.materials[0]
    panel.presets.setCurrentIndex(1)
    panel.preset(1)
    assert e.showroom.paint_preview and kn5.write(model)==initial
    panel.apply_button.click()
    assert paint.read(model,model.materials[0])==paint.Finish()
    panel.close()
    assert e.undo_stack.count()==1
    e._undo()
    assert kn5.write(model)==initial
    lights = open_lighting(e)
    lights.add.click()
    start,end = QPoint(130,100),QPoint(240,150)
    QTest.mouseClick(e.view,Qt.LeftButton,Qt.NoModifier,start)
    assert lights.overlay.screen(lights.selected().position).toPoint()==start
    QTest.mousePress(e.view,Qt.LeftButton,Qt.NoModifier,start)
    QTest.mouseMove(e.view,end)
    QTest.mouseRelease(e.view,Qt.LeftButton,Qt.NoModifier,end)
    assert lights.overlay.screen(lights.selected().position).toPoint()==end
    before = np.array(lights.selected().position)
    QTest.mousePress(e.view,Qt.LeftButton,Qt.ShiftModifier,end)
    QTest.mouseMove(e.view,end+QPoint(0,40))
    QTest.mouseRelease(e.view,Qt.LeftButton,Qt.ShiftModifier,end+QPoint(0,40))
    assert not np.allclose(lights.selected().position,before)
    assert lights.overlay.screen(lights.selected().position).toPoint()==end
    lights.kind.setCurrentText('Spot')
    lights.aim.click()
    QTest.mouseClick(e.view,Qt.LeftButton,Qt.NoModifier,start)
    assert lights.overlay.screen(lights.selected().target).toPoint()==start
    lights.close()
    assert not e.dirty and kn5.write(model)==initial
    assert e.showroom.studio_lights[0].kind=='Spot'
  finally:
    e._set_dirty(False)
    e.close()
    e.deleteLater()
    app.sendPostedEvents(e,QEvent.DeferredDelete)
