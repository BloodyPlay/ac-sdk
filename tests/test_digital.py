from collections import Counter
import numpy as np
import pytest
from acsdk import digital as di,kn5

RAW = (b'\xef\xbb\xbf[HEADER]\r\nVERSION=1\r\n[ITEM_0]\r\nPARENT=DISPLAY_DATA\r\n'
       b'POSITION=0.01,0.02,0\r\nTYPE=SPEED\r\nSIZE=0.009  ; height\r\n'
       b'FONT=digital_big\r\nALIGN=RIGHT\r\nCOLOR=210,255,255\r\n'
       b'VERSION=2\r\n[ITEM_1]\r\nTYPE=RPM_GRAPH\r\nTEXTURE_TOP=LCD.png\r\n'
       b'[CUSTOM]\r\n; untouched\r\nKEY=x\r\n')
FRAMES = Counter(['DISPLAY_DATA'])


def test_edit_preserves_other_blocks():
  cfg = di.Instruments(RAW)
  assert len(cfg.items)==1
  assert cfg.render(FRAMES,{})==RAW
  cfg.items[0].data['SIZE'] = '.012'
  assert cfg.render(FRAMES,{})==RAW.replace(b'0.009',b'.012')
  cfg.items[0].data['UNITS'] = 'MPH'
  assert cfg.items[0].reading(6000,100,'R')=='62'
  assert b'UNITS=MPH\r\n' in cfg.render(FRAMES,{})
  with pytest.raises(ValueError):
    cfg.remove(cfg.items[0])


def test_real_items_and_shift_light():
  cfg = di.Instruments(RAW)
  speed,gear,rpm = cfg.preset('DISPLAY_DATA')
  assert speed.name=='ITEM_2'
  assert [b.reading(5310,124,'4') for b in (speed,gear,rpm)]==['124','4','5310']
  assert gear.reading(0,0,'N')=='N'
  label = cfg.add('PLACE_HOLDER','DISPLAY_DATA')
  assert label.reading(0,0,'N')=='RPM'
  led = cfg.add('LED','RPM_LAMP')
  assert not led.lamp(6200) and led.lamp(6600)==(75,8,0)
  with pytest.raises(ValueError):
    cfg.render(FRAMES,Counter(['RPM_LAMP']*2))
  out = cfg.render(FRAMES,Counter(['RPM_LAMP']))
  assert out.startswith(RAW)
  assert b'[LED_0]\r\nOBJECT_NAME=RPM_LAMP' in out
  saved = di.Instruments(out)
  assert saved.render(FRAMES,Counter(['RPM_LAMP']))==out
  assert saved.items[3].data==rpm.data
  cfg.remove(led)
  assert b'[LED_0]' not in cfg.render(FRAMES,{})


def test_duplicate_ini_sections_protected():
  raw = b'[ITEM_0]\nTYPE=GEAR\n[ITEM_0]\nTYPE=RPM\n[ITEM_1]\nTYPE=RPM\nTYPE=RPM'
  cfg = di.Instruments(raw)
  assert cfg.items==[]
  assert cfg.render({}, {})==raw
  assert cfg.add('GEAR','DISPLAY_DATA').name=='ITEM_2'


def test_unique_and_safe_bindings():
  cfg = di.Instruments(None)
  item = cfg.add('PLACE_HOLDER','DISPLAY_DATA')
  with pytest.raises(ValueError):
    cfg.render({}, {})
  with pytest.raises(ValueError):
    cfg.render(Counter(['DISPLAY_DATA']*2), {})
  item.data['TEXT'] = '10\n[ITEM_1]'
  with pytest.raises(ValueError):
    cfg.render(FRAMES, {})
  item.data['TEXT'] = 'RPM'
  item.data['FONT'] = '../other'
  with pytest.raises(ValueError):
    cfg.render(FRAMES, {})


def test_fit_display_anchor_preserves_source_model(model):
  mesh = model.meshes()[0][0]
  mesh.vertices['pos'] = [[0,0,0],[.15,0,0],[.15,.06,0]]
  model.root.matrix[:3,:3] *= 2
  model.root.matrix[3,:3] = [.4,.8,.42]
  parent,empty,world,size = di.anchor(model,mesh,model.root.matrix,'SDK_DISPLAY_1')
  assert parent is model.root and len(parent.children)==1
  assert np.allclose(size,[.3,.12])
  assert np.allclose(world[3,:3],[.55,.86,.419])
  assert np.allclose(world[:3,:3],np.eye(3))
  parent.children.append(empty)
  check = kn5.read(kn5.write(model))
  assert np.allclose(next(m for n,m,_ in check.root.walk() if n.name==empty.name),world)
  mesh.vertices['pos'] = 0
  with pytest.raises(ValueError):
    di.display_frame(mesh,model.root.matrix)


def test_plain_face_keeps_shared_texture_and_material(model):
  before = kn5.write(model)
  mat,texture = di.dark_face(model)
  assert mat.texture('txDiffuse')==texture.name
  assert texture.data.startswith(b'DDS ') and not model.texture(texture.name)
  assert kn5.write(model)==before


def test_optional_preset_captions():
  cfg = di.Instruments(None)
  cfg.preset('DISPLAY_DATA',captions=True)
  items = di.Instruments(cfg.render(FRAMES,{})).items
  assert [b.data.get('TEXT') for b in items[3:]]==['KM/H','GEAR','RPM']
  assert all(b.data['TYPE']=='PLACE_HOLDER' for b in items[3:])
