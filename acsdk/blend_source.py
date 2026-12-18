"""Import a Blender file through a temporary FBX plus the original material links."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile

from . import carfolder, fbx


def assigned(settings):
  return {s.get('texture','') for mat in settings.get('materials',{}).values()
          for s in mat.get('samplers',[]) if s.get('texture')}


def overrides(settings,restore):
  """Only edited materials should mask changes to the next source export."""
  before = settings.get('source_materials',{})
  saved = settings.get('materials',{})
  keep = {name:m for name,m in saved.items() if restore and m!=before.get(name)}
  nodes = {}
  for path,entry in settings.get('nodes',{}).items():
    node = entry.copy()
    name = node.get('material')
    if not restore:
      node.pop('material',None)
      node.pop('transparent',None)
    elif name in before and name not in keep and node.get('transparent')==bool(before[name].get('blend')):
      node.pop('transparent',None)
    nodes[path] = node
  result = dict(settings,materials=keep,nodes=nodes)
  if not restore:
    result.pop('imported_parts',None)
  return result


def blender_exe():
  candidates = []
  if sys.platform=='win32':
    base = Path(os.environ.get('ProgramFiles',r'C:\Program Files'))/'Blender Foundation'
    candidates.extend(sorted(base.glob('Blender */blender.exe'),reverse=True))
    for steam in carfolder._steam_dirs():
      for lib in carfolder._libraries(steam):
        candidates.append(Path(lib)/'steamapps/common/Blender/blender.exe')
  else:
    import shutil
    exe = shutil.which('blender')
    if exe:
      candidates.append(Path(exe))
  return next((exe for exe in candidates if exe.is_file()),None)


def _apply(scene,path,folder,texture_dir):
  mats,images = json.loads((folder/'inputs.json').read_text(encoding='utf-8'))
  library = fbx.TextureLibrary(path,texture_dir)
  seen = {}
  def get(index):
    if index not in seen:
      rec = images[index]
      data = None
      if rec.get('packed'):
        data = (folder/str(index)).read_bytes()
      if rec.get('generated'):
        data = (folder/(str(index)+'.png')).read_bytes()
      seen[index] = library.texture(rec['name'],data,rec['path'])
    return seen[index]
  for m in scene.materials:
    data = mats.get(m.name)
    if not data:
      data = dict(values={},textures={},warnings=['Unmatched material. Using FBX fallback'])
    v = data['values']
    if v:
      m.textures.clear()
      m.diffuse_color = tuple(v.get('diffuse',m.diffuse_color))
      m.opacity = v.get('alpha',1.) if 'alpha' not in data['textures'] else 1.
      m.ao_factor = v.get('ao_factor',1.)
      for key in ('roughness','metallic','strength','transmission','specular','emission_strength','coat','coat_roughness'):
        if key in v:
          setattr(m,key,v[key])
      m.emissive = tuple(c*m.emission_strength for c in v.get('emissive',(0,0,0)))
      for role,(index,opts) in data['textures'].items():
        m.textures[role] = get(index)
        m.channels[role] = opts
      m.uv_transform = data.get('uv')
    else:
      for role,tex in list(m.textures.items()):
        m.textures[role] = library.texture(tex.name,tex.data,tex.path)
    scene.warnings.extend(f'{m.name} · {note}' for note in data['warnings'])
  scene.textures = list(library.sources.values())
  scene.path = str(path)
  return scene


def load(path,force_up=None,scale_override=None,*,materials='auto',texture_dir=None):
  if Path(path).suffix.lower()!='.blend':
    return fbx.load(path,force_up,scale_override,materials=materials,texture_dir=texture_dir)
  exe = blender_exe()
  if not exe:
    raise fbx.FBXError('Install Blender via Steam or Blender Foundation, or export the model as FBX.')
  with tempfile.TemporaryDirectory(prefix='acsdk-blend-') as tmp:
    folder = Path(tmp)
    args = [str(exe),'--background','--factory-startup','--disable-autoexec',str(Path(path).resolve()),
            '--python-exit-code','1','--python',str(Path(__file__).with_name('blend_export.py').resolve()),'--',tmp]
    result = subprocess.run(args,cwd=tmp,stdin=subprocess.DEVNULL,stdout=subprocess.PIPE,
                            stderr=subprocess.STDOUT,timeout=600,creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
    if result.returncode or not (folder/'scene.fbx').is_file():
      raise fbx.FBXError('Blender export failed.\n'+result.stdout.decode('utf-8','replace')[-1200:])
    scene = fbx.load(str(folder/'scene.fbx'),force_up,scale_override,materials='blender')
    scene.warnings = [w for w in scene.warnings if 'Different texture transforms' not in w]
    return _apply(scene,path,folder,texture_dir)
