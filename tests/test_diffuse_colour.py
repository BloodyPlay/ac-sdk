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
