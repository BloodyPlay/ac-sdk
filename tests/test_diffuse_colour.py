from io import BytesIO
import numpy as np

from PIL import Image
import pytest

from acsdk import convert, kn5, project


def test_generated_colour_survives_reimport_and_kn5(tmp_path):
  paint = kn5.Material('CarPaint')
  trim = kn5.Material('Trim')
  model = kn5.KN5(materials=[paint, trim], root=kn5.Node(kn5.NODE, 'root'))
  name = convert._color_texture(model, paint.name, (1, 1, 1), 1)
  paint.set_texture('txDiffuse', name)
  trim.set_texture('txDiffuse', name)
  original = kn5.write(model)
  colour = (34, 128, 232, 150)
  convert.set_diffuse_colour(model, paint, (1, 2, 3, 255))
  convert.set_diffuse_colour(model, paint, colour)
  assert len(model.textures) == 2
  assert convert.diffuse_colour(model, trim) == (255, 255, 255, 255)
  settings = tmp_path / 'model.fbx.acsdk.json'
  project.save(settings, model, [name])
  fresh = kn5.read(original)
  project.apply(fresh, project.load(settings))
  saved = kn5.read(kn5.write(fresh))
  assert convert.diffuse_colour(saved, saved.materials[0]) == colour


def test_custom_bitmap_is_protected():
  mat = kn5.Material('CarPaint')
  data = BytesIO()
  image = Image.new('RGBA', (4, 4), 'white')
  image.putpixel((1, 1), (12, 45, 99, 255))
  image.save(data, 'DDS')
  tex = kn5.Texture('CarPaint_color.dds', data.getvalue())
  mat.set_texture('txDiffuse', tex.name)
  model = kn5.KN5(materials=[mat], textures=[tex])
  assert convert.diffuse_colour(model, mat) is None
  with pytest.raises(ValueError):
    convert.set_diffuse_colour(model, mat, (2, 3, 4, 255))
  assert tex.data == data.getvalue()


def test_checker_can_be_replaced():
  mat = kn5.Material('Placeholder')
  tex = kn5.Texture('missing.dds', convert.checker_dds())
  mat.set_texture('txDiffuse', tex.name)
  model = kn5.KN5(materials=[mat], textures=[tex])
  convert.set_diffuse_colour(model, mat, (2, 3, 4, 255))
  assert convert.diffuse_colour(model, mat) == (2, 3, 4, 255)
  assert tex.data == convert.checker_dds()


def test_preview_decodes_each_new_colour():
  from acsdk import viewer
  mat = kn5.Material('CarPaint')
  model = kn5.KN5(materials=[mat], root=kn5.Node(kn5.NODE, 'root'))
  tex = convert.set_diffuse_colour(model, mat, (255, 0, 220, 255))
  for rgba in ((135, 255, 92, 255), (255, 0, 220, 255), (10, 20, 30, 255)):
    # Same name and size each time; the old buffer is freed before decoding.
    convert.set_diffuse_colour(model, mat, rgba)
    _w, _h, pixels = viewer._decode_cached(tex)
    assert tuple(np.frombuffer(bytes(pixels), np.uint8)[:4]) == rgba


def test_missing_samplers_on_export_match_the_viewport():
  from acsdk import carbase, validate
  paint = kn5.Material('CarPaint', shader='ksPerPixelMultiMap',
                       properties=[kn5.MaterialProperty('isAdditive', 1.0)])
  tyre = kn5.Material('Tire', shader='ksPerPixelMultiMap',
                      properties=[kn5.MaterialProperty('isAdditive', 0.0)])
  model = kn5.KN5(materials=[paint, tyre, kn5.Material('Plain')],
                  root=kn5.Node(kn5.NODE, 'root'))
  convert.set_diffuse_colour(model, paint, (10, 200, 30, 255))
  # Viewport: paint shines (export adds white maps), the tyre is matte like
  # the game with nothing bound, shaders without txMaps are unaffected.
  assert convert.maps_default(paint) == 1.0
  assert convert.maps_default(tyre) == 0.0
  assert convert.maps_default(model.materials[2]) == 1.0
  issues = {(i.target, i.level) for i in validate.validate(model)}
  assert ('Tire', 'warning') in issues and ('CarPaint', 'info') in issues
  assert ('CarPaint', 'warning') not in issues
  out, notes = carbase.prepare_export(model)
  assert out is not model and len(notes) == 2
  assert paint.texture('txMaps') is None              # caller untouched
  mat, tyre_out = out.materials[0], out.materials[1]
  assert {s.name: s.slot for s in mat.samplers} == \
    {'txDiffuse': 0, 'txNormal': 1, 'txMaps': 2}
  assert tyre_out.texture('txNormal') and tyre_out.texture('txMaps') is None
  for name, rgba in (('txNormal', (128, 128, 255, 255)),
                     ('txMaps', (255, 255, 255, 255))):
    data = out.texture(mat.texture(name)).data
    with Image.open(BytesIO(data)) as im:
      assert im.convert('RGBA').getpixel((1, 1)) == rgba
  saved = kn5.read(kn5.write(out))
  assert saved.materials[0].texture('txMaps') == 'sdk_neutral_maps.dds'
  # After export the viewport shows the same: maps bound for paint, tyre 0
  assert convert.maps_default(saved.materials[1]) == 0.0
  again, notes = carbase.prepare_export(saved)
  assert again is saved and notes == []
