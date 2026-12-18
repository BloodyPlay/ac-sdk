import io
import struct
import numpy as np
from PIL import Image
import pytest
from acsdk import convert, fbx, kn5


def psd():
  # Four planar channels, uncompressed merged image.
  return (struct.pack('>4sH6xHIIHHIIIH', b'8BPS',1,4,2,2,8,3,0,0,0,0)
          + bytes([12,32,55,120]*3 + [0,32,192,255]))


def test_psd_import():
  data = convert.psd_image(psd())
  image = Image.open(io.BytesIO(data))
  assert image.format == 'PNG' and image.size == (2,2)
  assert image.getpixel((0,0)) == (12,12,12,0)
  assert image.getpixel((0,1)) == (55,55,55,192)
  assert convert.psd_image(psd(), 'panel.dds').startswith(b'DDS ')
  with pytest.raises(ValueError):
    convert.psd_image(psd()[:32])


def test_fbx_psd(tmp_path):
  path = tmp_path / 'door.PSD'
  path.write_bytes(psd())
  tex = fbx.SceneTexture(path.name, str(path), None)
  sibling = fbx.SceneTexture('door.png', None, b'other')
  mat = fbx.SceneMaterial('door',textures={'diffuse':tex})
  tri = np.eye(3,dtype=np.float32)
  mesh = fbx.SceneMesh(mat,tri,tri,tri[:,:2],np.arange(3))
  obj = fbx.SceneObject('part','Mesh',np.eye(4),meshes=[mesh])
  scene = fbx.Scene('car.fbx',[obj],[mat],[tex,sibling],1,'+Y')
  model, notes = convert.scene_to_kn5(scene)
  saved = kn5.read(kn5.write(model))
  name = saved.materials[0].texture('txDiffuse')
  assert name.endswith('.png') and name != 'door.png'
  assert saved.texture(name).data == convert.psd_image(psd())
  assert saved.texture('door.png').data == b'other' and path.read_bytes() == psd()
