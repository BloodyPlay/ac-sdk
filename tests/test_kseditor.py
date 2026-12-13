import numpy as np

from acsdk import convert, kn5, kseditor

INI = """[HEADER]
VERSION=3

[MATERIAL_LIST]
COUNT=1

[MATERIAL_0]
NAME=Rims
SHADER=ksPerPixelReflection
ALPHABLEND=0
ALPHATEST=1
DEPTHMODE=0
VARCOUNT=2
VAR_0_NAME=ksAmbient
VAR_0_FLOAT1=0.5
VAR_0_FLOAT2=0,0
VAR_0_FLOAT3=0,0,0
VAR_0_FLOAT4=0,0,0,0
VAR_1_NAME=ksEmissive
VAR_1_FLOAT1=0
VAR_1_FLOAT2=0,0
VAR_1_FLOAT3=1,0.5,0
VAR_1_FLOAT4=0,0,0,0
RESCOUNT=2
RES_0_NAME=txDiffuse
RES_0_SLOT=0
RES_0_TEXTURE=gray.png
RES_1_NAME=txNormal
RES_1_SLOT=1
RES_1_TEXTURE=NULL

[model_FBX: car.fbx_WHEEL_LF_RIM]
ACTIVE=1
PRIORITY=0
VISIBLE=0
TRANSPARENT=0
CAST_SHADOWS=0
LOD_IN=0
LOD_OUT=150
RENDERABLE=1
"""


def test_apply(tmp_path):
  from PIL import Image
  (tmp_path / 'texture').mkdir()
  Image.new('RGB', (2, 2), (150, 150, 150)).save(tmp_path / 'texture' / 'gray.png')
  (tmp_path / 'car.fbx.ini').write_text(INI)
  pos = np.eye(3, dtype=np.float32)
  mesh = convert.make_mesh_node('RIM', pos, pos, pos[:, :2], np.arange(3), 0)
  wheel = kn5.Node(kn5.NODE, 'WHEEL_LF', matrix=np.eye(4), children=[mesh])
  root = kn5.Node(kn5.NODE, 'car', matrix=np.eye(4), children=[wheel])
  model = kn5.KN5(root=root, materials=[kn5.Material('Rims ')],
                  textures=[kn5.Texture('Rims_color.dds', b'x')])
  fbx = str(tmp_path / 'car.fbx')
  assert kseditor.ini_path(fbx)
  rep = kseditor.apply(model, str(tmp_path / 'car.fbx.ini'), fbx)
  m = model.materials[0]
  assert rep['materials'] == 1 and rep['nodes'] == 1 and rep['textures'] == 1
  assert m.name == 'Rims ' and m.shader == 'ksPerPixelReflection'
  assert m.alpha_tested and m.prop('ksAmbient').a == 0.5
  assert m.prop('ksEmissive').c == (1.0, 0.5, 0.0)
  assert [(s.name, s.texture) for s in m.samplers] == [('txDiffuse', 'gray.png')]
  assert [t.name for t in model.textures] == ['gray.png']   # unused pruned
  assert mesh.visible is False and mesh.cast_shadows is False
  assert mesh.lod_out == 150
