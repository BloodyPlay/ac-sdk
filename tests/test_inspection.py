import copy
import numpy as np
import pytest
from acsdk import kn5, convert, project, inspection as ins


def pair(model):
  one = model.root.children[0]
  two = copy.deepcopy(one)
  two.name = 'other'
  model.root.children.append(two)
  return one, two


def test_isolated_preset(model):
  one, two = pair(model)
  raw = model.textures[0].data
  ins.apply(model, [one], 'Clear glass', replace=True)
  assert one.transparent and not two.transparent and one.material != two.material
  assert model.materials[0].texture('txDiffuse') == 'Road.DDS'
  assert model.textures[0].data == raw
  assert convert.diffuse_colour(model, model.materials[one.material])[3] < 55
  assert kn5.write(kn5.read(kn5.write(model))) == kn5.write(model)
  fresh = kn5.read(kn5.write(model))
  settings = project.extract(model)
  settings['extra_textures'] = project.extra_textures(model, {'road.dds'})
  fresh.materials.pop()
  fresh.textures.pop()
  project.apply(fresh, settings)
  assert fresh.root.children[0].material == 1 and len(fresh.textures) == 2


def test_presets(model):
  mesh = model.root.children[0]
  for name, spec in ins.PRESETS.items():
    ins.apply(model, [mesh], name)
    mat = model.materials[mesh.material]
    assert mat.texture('txDiffuse') == 'Road.DDS'
    assert mesh.transparent == spec.glass == (mat.blend == kn5.BLEND_ALPHA)
    assert mat.prop('ksEmissive').c == (0,0,0)


def test_inspect(model):
  one, two = pair(model)
  mat = model.materials[0]
  mat.name = 'Front_Window'
  mat.blend = kn5.BLEND_ALPHA
  mat.set_prop('ksEmissive', 0).c = (4,2,1)
  mat.set_texture('txDiffuse', '')
  convert.set_diffuse_colour(model, mat, (180,180,180,90))
  found = ins.scan(model)
  assert {'Glass','Transparency','Lights'} <= {f.group for f in found}
  ins.fix(model, next(f for f in found if f.action == 'flag'))
  assert one.transparent != two.transparent
  ins.fix(model, next(f for f in found if f.action == 'unlight' and f.mesh is one))
  assert model.materials[one.material].prop('ksEmissive').c == (0,0,0)
  assert model.materials[two.material].prop('ksEmissive').c == (4,2,1)


def test_rear_by_geometry(model):
  one, two = pair(model)
  for sign in (-1, 1):
    one.vertices['pos'][:,2] = -sign*2
    two.vertices['pos'][:,2] = sign*2
    model.root.children = [one,two]
    for key in ('LF','RF','LR','RR'):
      w = np.eye(4)
      w[3,2] = sign if key.endswith('F') else -sign
      model.root.children.append(kn5.Node(kn5.NODE,'WHEEL_'+key,matrix=w))
    raw = b'[LIGHT_0]\r\nNAME=1ROAD\r\nCOLOR=20,18,16 ; keep\r\n[LIGHT_1]\r\nNAME=other\r\nCOLOR=20,18,16\r\n'
    rows = [f for f in ins.scan(model, raw) if f.action == 'red']
    assert len(rows) == 1 and rows[0].mesh is one
    assert ins.red(raw,rows[0]) == raw.replace(b'20,18,16',b'3,0,0',1)
    reverse = '[EMISSIVE_REVERSE_0]\nNAME=1ROAD\nCOLOR=10,10,10'
    assert not any(f.action == 'red' for f in ins.scan(model,raw,reverse))
    assert not any(f.action == 'red' for f in ins.scan(model,raw,packed=True))


def test_bitmap(model):
  mat = model.materials[0]
  mat.name = 'Glass'
  mat.set_texture('txNormal','other.dds')
  mat.blend = kn5.BLEND_ALPHA
  bitmap = model.textures[0].data
  ins.fix(model, next(r for r in ins.scan(model) if r.action == 'clear'))
  assert model.textures[0].data == bitmap
  assert [(s.name,s.slot) for s in mat.samplers] == [('txDiffuse',0),('txNormal',1)]


def test_opaque_insert_under_tinted_cover(model):
  from acsdk import carbase, validate
  cover, insert = pair(model)
  insert.material = 1
  model.materials.append(copy.deepcopy(model.materials[0]))
  for mat in model.materials:
    mat.blend = kn5.BLEND_ALPHA
    mat.shader = 'ksPerPixelSimpleRefl'
  cover.transparent = insert.transparent = True
  convert.set_diffuse_colour(model, model.materials[0], (80,0,0,90), fresh=True)
  original = kn5.write(model)
  assert any(i.target == insert.name and 'opaque insert' in i.message for i in validate.validate(model))
  row, = [r for r in ins.scan(model) if r.action == 'insert']
  assert row.mesh is insert and not any(r.action == 'clear' and r.mesh is insert for r in ins.scan(model))
  assert kn5.write(model) == original
  ins.fix(model, row)
  for _ in range(2):
    model = kn5.read(kn5.write(carbase.prepare_export(model)[0]))
    assert model.materials[1].blend == kn5.BLEND_OPAQUE
    assert not model.root.children[1].transparent and model.root.children[0].transparent
    assert model.materials[1].texture('txDiffuse') == 'Road.DDS'
    assert convert.diffuse_colour(model, model.materials[0]) == (80,0,0,90)
    assert not any(r.action == 'insert' for r in ins.scan(model))
  model = kn5.read(original)
  model.root.children[1].vertices['pos'][:,0] += 12
  assert not any(r.action == 'insert' for r in ins.scan(model))


@pytest.mark.parametrize('shader', ['ksPerPixelSimpleRefl', 'ksPerPixelReflection'])
def test_fresnel_cover_isolated_fix(model, shader):
  one, two = pair(model)
  ins.apply(model, [one,two], 'Red lens', replace=True)
  mat = model.materials[0]
  mat.shader = shader
  mat.properties = [p for p in mat.properties if p.name != 'isAdditive']
  mat.set_prop('ksAmbient', .4)
  mat.set_prop('fresnelC', .84)
  mat.set_prop('fresnelMaxLevel', .84)
  convert.set_diffuse_colour(model, mat, (70,0,0,99))
  before = kn5.write(model)
  rows = [r for r in ins.scan(model) if r.action == 'fresnel']
  assert len(rows) == 2 and '39%' in rows[0].message and '90%' in rows[0].message
  assert before == kn5.write(model)
  ins.fix(model, rows[0])
  fixed = model.materials[one.material]
  assert two.material == 0 and mat.prop('fresnelC').a == .84
  assert fixed.prop('fresnelC').a == .06
  assert fixed.prop('ksAmbient').a == .4 and fixed.prop('fresnelMaxLevel').a == .84
  assert fixed.texture('txDiffuse') == mat.texture('txDiffuse')
  assert fixed.blend == mat.blend == kn5.BLEND_ALPHA and one.transparent
  reread = kn5.read(kn5.write(model))
  assert [r.mesh.name for r in ins.scan(reread) if r.action == 'fresnel'] == [two.name]
  mat.set_prop('isAdditive', .01)
  assert not any(r.action == 'fresnel' for r in ins.scan(model))
  mat.set_prop('isAdditive', 0)
  mat.set_prop('fresnelMaxLevel', .08)
  assert not any(r.action == 'fresnel' for r in ins.scan(model))


def test_reflection_bitmap_and_masks(model):
  import io
  from PIL import Image
  mat = model.materials[0]
  mat.shader = 'ksPerPixelReflection'
  mat.blend = kn5.BLEND_ALPHA
  mat.set_prop('fresnelC', .7)
  mat.set_prop('fresnelMaxLevel', .65)
  model.root.children[0].transparent = True
  for value, mixed, expected in ((95, False, True), (95, True, False), (255, False, False)):
    img = Image.new('RGBA', (8,8), (20,60,10,value))
    if mixed:
      img.putpixel((1,1), (80,80,20,0))
    data = io.BytesIO()
    img.save(data, 'DDS')
    model.textures[0].data = data.getvalue()
    rows = ins.scan(model)
    assert any(r.action == 'fresnel' for r in rows) == expected
    assert not any(r.action == 'clear' for r in rows)
    if expected:
      assert '78%' in rows[0].message


def test_insert_warning_includes_cover_opacity(model):
  cover, insert = pair(model)
  ins.apply(model, [cover], 'Red lens', replace=True)
  mat = model.materials[cover.material]
  mat.set_prop('fresnelC', .84)
  mat.set_prop('fresnelMaxLevel', .84)
  insert.transparent = True
  model.materials[insert.material].blend = kn5.BLEND_ALPHA
  row, = ins.insert_conflicts(model)
  assert row.mesh is insert and cover.name in row.message and '90%' in row.message
  ins.fix(model, row)
  assert mat.prop('fresnelC').a == .84 and cover.transparent
  assert any(r.action == 'fresnel' and r.mesh is cover for r in ins.scan(model))
