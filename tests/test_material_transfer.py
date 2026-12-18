import io
import struct
import numpy as np
from PIL import Image

from acsdk import blend_source, convert, dds, fbx, kn5, pbr, project
from acsdk.material_transfer import _bump,_mono


def _texture(name,pixels,mode='RGBA'):
  image = Image.new(mode,(2,1))
  image.putdata(pixels)
  raw = io.BytesIO()
  image.save(raw,'PNG')
  return fbx.SceneTexture(name,None,raw.getvalue())


def _scene(m,keep=()):
  tri = np.eye(3,dtype=np.float32)
  mesh = fbx.SceneMesh(m,tri,tri,tri[:,:2],np.arange(3))
  obj = fbx.SceneObject('part','Mesh',np.eye(4),meshes=[mesh])
  images = list({s.name:s for s in m.textures.values()}.values())
  scene = fbx.Scene('car.blend',[obj],[m],images,1,'+Y')
  model,notes = convert.scene_to_kn5(scene,keep_textures=keep)
  return model,model.materials[0]


def _pixels(model,m,slot):
  with dds.open_texture(model.texture(m.texture(slot)).data) as im:
    return [im.convert('RGBA').getpixel((x,0)) for x in range(2)]


def test_blender_linear_solids_and_reimport():
  sm = fbx.SceneMaterial('Steel',(.18,.5,1.),blender=True,roughness=.28,metallic=.7)
  model,m = _scene(sm)
  assert convert.diffuse_colour(model,m)==(118,188,255,255)
  assert m.shader=='ksPerPixelReflection'
  assert .27<pbr.read(m)['roughness']<.29
  before = project.extract(model)
  original = {t.name for t in model.textures}
  convert.set_diffuse_colour(model,m,(12,14,16,255))
  saved = project.extract(model)
  saved['source_materials'] = before['materials']
  saved['extra_textures'] = project.extra_textures(model,original)
  fresh,mat = _scene(sm)
  project.apply(fresh,blend_source.overrides(saved,True))
  assert convert.diffuse_colour(fresh,mat)==(12,14,16,255)
  assert not blend_source.overrides(saved,False)['materials']
  before['source_materials'] = before['materials']
  assert not blend_source.overrides(before,True)['materials']


def test_blender_slots_do_not_confuse_alpha_and_colour():
  assert fbx._texture_role('TransparencyFactor',True)=='alpha'
  assert fbx._texture_role('ShininessExponent',True)=='roughness'
  assert fbx._texture_role('ReflectionFactor',True)=='metallic'
  assert fbx._texture_role('SpecularFactor',True)=='specular'
  assert fbx._texture_role('ShininessExponent',False)=='maps'
  assert fbx._texture_role('AmbientColor',True) is None


def test_blender_separate_alpha_cutout_and_smooth_blend():
  diff = _texture('base.png',[(33,55,77,255),(11,12,13,255)])
  alpha = _texture('mask.png',[0,255],'L')
  normal = _texture('normal.png',[(128,128,255,255)]*2)
  sm = fbx.SceneMaterial('decal',textures=dict(diffuse=diff,alpha=alpha,normal=normal),
                         blender=True,roughness=.8)
  model,m = _scene(sm)
  assert m.alpha_tested and not m.blend and m.shader=='ksPerPixelAT_NM'
  assert not model.meshes()[0][0].transparent
  assert _pixels(model,m,'txDiffuse')==[(33,55,77,0),(11,12,13,255)]
  assert not model.texture(alpha.name)
  sm.opacity = .5
  model,m = _scene(sm,keep=[alpha.name])
  assert m.blend==kn5.BLEND_ALPHA and model.meshes()[0][0].transparent
  assert _pixels(model,m,'txDiffuse')[1][3]==128
  assert model.texture(alpha.name)


def test_blender_alpha_and_colour_shared_image():
  tex = _texture('tag.png',[(34,50,73,255),(96,91,14,65)])
  sm = fbx.SceneMaterial('tag',textures=dict(diffuse=tex,alpha=tex),blender=True)
  model,m = _scene(sm)
  assert m.blend==kn5.BLEND_ALPHA and m.texture('txDiffuse')=='tag.png'
  assert _pixels(model,m,'txDiffuse')[1]==(96,91,14,65)
  assert sm.channels=={}


def test_blender_indexed_png_opacity_uses_palette_alpha():
  image = Image.new('P',(2,1))
  image.putpalette([255,255,255,0,0,0])
  image.putdata([0,1])
  stream = io.BytesIO()
  image.save(stream,'PNG',transparency=bytes([0,255]))
  mask = fbx.SceneTexture('alpha.png',None,stream.getvalue())
  model,m = _scene(fbx.SceneMaterial('Stitch',blender=True,textures={'alpha':mask}))
  assert [rgba[3] for rgba in _pixels(model,m,'txDiffuse')]==[0,255]
  assert m.alpha_tested


def test_blender_packed_channels_and_uv_survive_kn5():
  tex = _texture('orm.png',[(40,0,255,255),(50,255,0,255)])
  sm = fbx.SceneMaterial('Trim',textures=dict(roughness=tex,metallic=tex),blender=True,
                         channels={'roughness':{'channel':'G'},'metallic':{'channel':'B'}},
                         uv_transform=(2,0,0,3,.1,.25))
  model,m = _scene(sm)
  assert m.shader=='ksPerPixelMultiMap'
  assert [s.name for s in m.samplers]==['txDiffuse','txNormal','txMaps']
  assert [s.slot for s in m.samplers]==[0,1,2]
  assert model.texture('orm.png') is None
  a,b = _pixels(model,m,'txMaps')
  assert a[0]>b[0] and a[1]>b[1] and a[2]>b[2]
  assert _pixels(model,m,'txNormal')[0]==(128,128,255,255)
  saved = kn5.read(kn5.write(model))
  assert _pixels(saved,saved.materials[0],'txMaps')==[a,b]
  assert np.allclose(saved.meshes()[0][0].vertices['uv'][0],(2.1,-2.25))


def test_blender_glass_and_paint():
  model,m = _scene(fbx.SceneMaterial('clear',blender=True,transmission=1))
  assert m.blend and m.shader=='ksPerPixelSimpleRefl' and model.meshes()[0][0].transparent
  assert convert.diffuse_colour(model,m)[3]<50
  model,m = _scene(fbx.SceneMaterial('custom',blender=True,coat=.04,coat_roughness=.1))
  assert m.shader=='ksPerPixelMultiMap' and m.prop('isAdditive').a==1
  assert m.prop('fresnelC').a>=.04


def test_blender_16bit_and_height_maps():
  raw = struct.pack('>4sH6xHIIHHIIIH',b'8BPS',1,3,1,2,16,3,0,0,0,0)
  raw += struct.pack('>6H',0,65535,32768,0,65535,0)
  assert Image.open(io.BytesIO(convert.psd_image(raw))).getpixel((0,0))==(0,128,255,255)
  im = Image.fromarray(np.array([[0,32768,65535]],dtype='uint16'))
  assert _mono(im,None).getpixel((1,0))==128
  assert _bump(_mono(im,None),1).getpixel((1,0))[0]<128


def test_texture_library_moved_ambiguous_and_colliding_images(tmp_path):
  root = tmp_path/'moved'
  for folder,data in [('red',b'red'),('blue',b'blue')]:
    path = root/folder/'Body.PNG'
    path.parent.mkdir(parents=True)
    path.write_bytes(data)
  lib = fbx.TextureLibrary(tmp_path/'model.fbx',root)
  assert lib.resolve('body.png') is None
  first = lib.texture('Body.PNG',None,'old/red/Body.PNG')
  other = lib.texture('Body.PNG',None,'old/blue/Body.PNG')
  assert first.name!=other.name and convert._texture_bytes(other)==b'blue'
  assert first is lib.texture('Body.PNG',None,'old/red/Body.PNG')
  assert lib.texture('Body.PNG',b'x').name!=lib.texture('Body.PNG',b'y').name
  (root/'blue/Body.PNG').write_bytes(b'red')
  assert fbx.TextureLibrary(tmp_path/'model.fbx',root).resolve('body.png')


def test_texture_library_fbm_and_missing_map_fallback(tmp_path):
  (tmp_path/'car.fbm').mkdir()
  (tmp_path/'car.fbm/screen.jpg').write_bytes(b'test')
  assert fbx.TextureLibrary(tmp_path/'car.fbx').resolve('screen.jpg')
  bad = fbx.SceneTexture('missing.png',None,None)
  model,m = _scene(fbx.SceneMaterial('Trim',blender=True,textures={'alpha':bad,'metallic':bad}))
  assert model.import_report['missing_textures']=={'missing.png':['Trim']}
  assert model.texture(m.texture('txDiffuse')) and not m.blend
