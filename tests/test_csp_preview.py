"""CSP preview integration with real material variants, conditions and texture uploads."""
import copy
from pathlib import Path
import os

from PIL import Image
import pytest

from acsdk import ac_native, csp_rules, kn5


@pytest.fixture
def extension(tmp_path):
  path = tmp_path/'car'/'extension'
  path.mkdir(parents=True)
  return path


def test_nested_includes_conditions_and_mesh_scope(model, extension, tmp_path):
  side = copy.deepcopy(model.root.children[0])
  side.name = 'Other'
  model.root.children.append(side)
  original = kn5.write(model)
  (extension/'ext_config.ini').write_text("""
[INCLUDE]
INCLUDE=inner/main.ini
[SHADER_REPLACEMENT_...]
MATERIALS=road
PROP_...=ksDiffuse,.7
PROP_...=ksAmbient,.3
""")
  inner = extension/'inner'
  inner.mkdir()
  (inner/'main.ini').write_text("""
[INCLUDE: values.ini]
[CONDITION_0]
NAME=Dimmed
INPUT=HEADLIGHTS
LUT=(0=0|1=0.5)
[MATERIAL_ADJUSTMENT_...]
MATERIALS=R?d
MESHES=1R?
CONDITION=Dimmed
KEY_0=ksEmissive
VALUE_0=10,4,0,2
VALUE_0_OFF=0
""")
  (inner/'values.ini').write_text("""
[SHADER_REPLACEMENT_0]
MATERIALS=road
MESHES=1R?
RESOURCE_0=txDiffuse
RESOURCE_FILE_0=surface.png
PROP_0=ksDiffuse,.5
""")
  Image.new('RGB',(4,4),'red').save(inner/'surface.png')
  config = csp_rules.Config(extension.parent)
  assert config.controls == {'head'} and not config.skipped
  for inputs, expected in (([],(0,0,0)),(['head'],(10,4,0)),([],(0,0,0))):
    mats, src, ids, locked = config.resolve(model.materials, [('1ROAD',0),('Other',0)],inputs)
    left,right = [mats[i] for i in ids]
    assert len(mats)==len(model.materials)+1
    assert ids[0]!=ids[1] and src[ids[0]] == src[ids[1]] == 0
    assert left.prop('ksEmissive').c == expected and not right.prop('ksEmissive')
    assert left.prop('ksDiffuse').a == right.prop('ksDiffuse').a == .7
    assert left.prop('ksAmbient').a == .3
    assert config.images[left.texture('txDiffuse')] == (inner/'surface.png').read_bytes()
    assert right.texture('txDiffuse') == 'Road.DDS'
    assert 'ksEmissive' in locked[ids[0]] and 'ksEmissive' not in locked[ids[1]]
  assert kn5.write(model)==original


def test_include_cycle_paths_and_unknown_input_are_skipped(model, extension, tmp_path):
  (extension/'ext_config.ini').write_text("""
[INCLUDE: ext_config.ini]
[INCLUDE: ../escape.ini]
[INCLUDE: common/paint.ini]
[MATERIAL_ADJUSTMENT_1]
CONDITION=UNSUPPORTED
KEY_0=ksDiffuse
VALUE_0=12
VALUE_0_OFF=9
MATERIALS=road
[SHADER_REPLACEMENT_1]
MATERIALS=road
RESOURCE_0=txDiffuse
RESOURCE_FILE_0=../bad.png
PROP_1=ksDiffuse,50
[SHADER_REPLACEMENT_2]
MATERIALS=road
MESHES=?
PROP_0=ksDiffuse,6
""")
  (extension.parent/'escape.ini').write_text('[SHADER_REPLACEMENT_0]\nMATERIALS=road\nPROP_0=ksAmbient,1')
  Image.new('RGB',(2,2),'blue').save(extension.parent/'bad.png')
  shared = tmp_path/'game/extension/config/cars/common'
  shared.mkdir(parents=True)
  (shared/'paint.ini').write_text('[SHADER_REPLACEMENT_0]\nMATERIALS=road\nPROP_0=ksDiffuse,2')
  cfg = csp_rules.Config(extension.parent,tmp_path/'game')
  assert cfg.skipped==5 and not cfg.images
  mats,_,_,_ = cfg.resolve(model.materials,[('1ROAD',0)])
  assert mats[0].prop('ksDiffuse').a == 2 and not mats[0].prop('ksAmbient')


def test_conditional_resource_upload(model, extension, tmp_path):
  lib = tmp_path/'system/shaders/win'
  lib.mkdir(parents=True)
  for stage in ('vs','ps'):
    (lib/f'ksPerPixel_{stage}.fxo').touch()
  original = kn5.write(model)
  (extension/'ext_config.ini').write_text("""
[SHADER_REPLACEMENT_0]
MESHES=1ROAD
CONDITION=BRAKE
RESOURCE_0=txDiffuse
RESOURCE_COLOR_0=1,0,0,1
""")
  doc = ac_native.write_scene(tmp_path, model, {}, extension.parent, tmp_path, controls={'brake'})
  mat = doc['materials'][doc['meshes'][0]['mat']]
  tex = mat['slots']['txDiffuse']
  assert tex.startswith(':csp:') and mat['source']==0
  with Image.open(tmp_path/f"{doc['textures'].index(tex)}.image") as im:
    assert im.getpixel((0,0)) == (255,0,0,255)
  doc = ac_native.write_scene(tmp_path,model,{},extension.parent,tmp_path)
  assert doc['textures']==['road.dds'] and kn5.write(model)==original


@pytest.mark.skipif(os.name!='nt' or not os.getenv('ACSDK_TEST_CM'), reason='Requires local AC shaders')
def test_f6_condition_and_node_edits_reuse_host(model, extension, tmp_path, monkeypatch):
  import time
  from acsdk.ui.editor import configure_opengl, Editor, QtCore, QtWidgets
  if not QtWidgets.QApplication.instance():
    configure_opengl()
  app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
  prefs = QtCore.QSettings(str(tmp_path/'prefs.ini'),QtCore.QSettings.IniFormat)
  prefs.setValue('discord/enabled',False)
  monkeypatch.setattr(QtCore,'QSettings', lambda *args: prefs)
  root = Path(os.environ['ACSDK_TEST_CM']).parents[3]
  monkeypatch.setattr(Editor,'_ac_dir',lambda self:str(root))
  (extension/'ext_config.ini').write_text("""
[SHADER_REPLACEMENT_0]
MESHES=1ROAD
CONDITION=BRAKE
RESOURCE_0=txDiffuse
RESOURCE_COLOR_0=1,0,0,1
PROP_0=ksEmissive,2,0,0
""")
  node = model.root.children[0]
  inactive = copy.deepcopy(model.root)
  inactive.active = False
  inactive.children[0].name = 'Disabled'
  model.root.children.append(inactive)
  node.vertices['pos'] = [[-1,-1,0],[1,-1,0],[0,1,0]]
  node.vertices['normal'] = [0,0,1]
  node.vertices['tangent'] = [1,0,0]
  model.materials[0].set_prop('ksEmissive',0)
  e = Editor()
  e.discord.stop()
  try:
    e._select_environment('AC Native',remember=False)
    e._set_model(model,str(extension.parent/'car.kn5'),'kn5',set())
    v = e.view
    v.scene.car_folder = extension.parent
    v.resize(420,360)
    v.yaw = v.pitch = 0
    v.distance = 3
    b = v.custom_showroom
    def frame():
      deadline = time.monotonic()+15
      while time.monotonic()<deadline:
        b.request()
        app.processEvents()
        assert not b.closed,e.statusBar().currentMessage()
        if b.ready() and not b.busy:
          return b.image.pixelColor(b.image.width()//2,b.image.height()//2).red()
        time.sleep(.005)
      pytest.fail('AC Native timeout')
    first = frame()
    host = b.proc
    assert b.folder.uploaded=={0}
    assert not b.nodes_changed(inactive.children)
    btn = e.showroom.buttons['brake']
    assert btn.isEnabled()
    btn.click()
    assert frame()>first+60
    assert len(b.folder.loaded)==2
    e.node_panel.node = node
    node.name = 'Other'
    e._node_changed('name')
    assert frame()==first
    e.a_undo.trigger()
    assert frame()>first+60
    btn.click()
    assert frame()==first and len(b.folder.loaded)==2
    cached = dict(b.folder.variants)
    assert len(cached)==2
    btn.click()
    assert frame()>first+60
    btn.click()
    assert frame()==first
    assert all(b.folder.variants[key] is obj for key,obj in cached.items())
    (extension/'ext_config.ini').write_text("""
[SHADER_REPLACEMENT_0]
MESHES=1ROAD
RESOURCE_0=txDiffuse
RESOURCE_COLOR_0=1,1,1,1
PROP_0=ksEmissive,2,0,0
""")
    e.showroom.reload_preview()
    reloaded = frame()
    assert len(b.folder.loaded)==2  # replaced config retired its old image
    assert b.diagnostics['adjustments']==2 and not btn.isEnabled()
    assert reloaded>first+60
    e.node_panel.node = node
    node.visible = False
    e._node_changed('flags')
    assert frame()!=reloaded and not e._refresh_timer.isActive()
    e.a_undo.trigger()
    assert frame()>first+60 and node.visible
    assert b.proc is host and not e._refresh_timer.isActive()
  finally:
    if e.view.custom_showroom:
      e.view.custom_showroom.close()
    e.hide()
    e.deleteLater()
    app.processEvents()
