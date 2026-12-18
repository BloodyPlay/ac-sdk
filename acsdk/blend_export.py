"""Runs inside a private background Blender. Only writes to the staging directory."""
import json
import math
from pathlib import Path
import sys


def source(socket):
  seen = set()
  while socket and socket.is_linked:
    out = socket.links[0].from_socket
    if out.node.type!='REROUTE':
      return out
    if out.node in seen:
      break
    seen.add(out.node)
    socket = out.node.inputs[0]


def value(socket):
  out = source(socket)
  if out and out.node.type in {'VALUE','RGB'}:
    socket = out
  val = socket.default_value
  return list(val)[:3] if hasattr(val,'__len__') else float(val)


def mapping(node):
  out = source(node.inputs.get('Vector'))
  if not out:
    return
  m = out.node
  if m.type in {'TEX_COORD','UVMAP'} and out.name=='UV':
    return
  if m.type!='MAPPING' or m.vector_type!='POINT':
    return 'unsupported'
  inp = source(m.inputs['Vector'])
  if not inp or inp.name!='UV':
    return 'unsupported'
  x,y,_ = value(m.inputs['Location'])
  sx,sy,_ = value(m.inputs['Scale'])
  angle = value(m.inputs['Rotation'])[2]
  c,s = math.cos(angle),math.sin(angle)
  return [sx*c,-sy*s,sx*s,sy*c,x,y]


def material(mat,images,store):
  tree = mat.node_tree
  output = next((n for n in tree.nodes if n.type=='OUTPUT_MATERIAL' and n.is_active_output),None) if tree else None
  shader = source(output.inputs.get('Surface')) if output else None
  data = {'textures':{},'values':{},'warnings':[]}
  if not shader:
    data['values'].update(diffuse=list(mat.diffuse_color[:3]),roughness=mat.roughness,metallic=mat.metallic)
    return data
  node = shader.node
  # Camera rays describe the visible branch in common glass/light-path setups.
  for _ in range(5):
    if node.type!='MIX_SHADER':
      break
    factor = source(node.inputs[0])
    if not factor or factor.node.type!='LIGHT_PATH':
      break
    branch = source(node.inputs[2 if factor.name=='Is Camera Ray' else 1])
    if not branch:
      break
    node = branch.node
  if node.type=='BSDF_TRANSPARENT':
    data['values'].update(diffuse=value(node.inputs['Color']),transmission=1.,roughness=.03)
    return data
  if node.type=='GROUP' and 'Light Color' in node.inputs and 'Light Intensity' in node.inputs:
    colour = value(node.inputs['Light Color'])
    intensity = max(0.,value(node.inputs['Light Intensity']))
    # Group units are not AC emissive multipliers. Bound the bloom response.
    data['values'].update(diffuse=colour,emissive=[1.,1.,1.] if max(colour)>0 else [0.]*3,
                          emission_strength=min(4.,math.log10(1.+intensity)),roughness=.35)
    data['warnings'].append('Light group intensity approximated for ksEmissive. Check bloom')
    return data
  if node.type=='GROUP' and 'Color 1' in node.inputs and 'Roughness' in node.inputs:
    data['values'].update(diffuse=value(node.inputs['Color 1']),roughness=value(node.inputs['Roughness']),
                          metallic=1. if 'metal' in node.node_tree.name.lower() else 0.)
    data['warnings'].append('Layered group reduced to its first colour. Bake for a closer match')
    return data
  mask = None
  if node.type=='MIX_SHADER':
    branches = [source(i) for i in node.inputs[1:]]
    main = next((b for b in branches if b and b.node.type in {'BSDF_PRINCIPLED','BSDF_DIFFUSE'}),None)
    if main:
      factor = source(node.inputs[0])
      other = branches[1] if branches[0]==main else branches[0]
      if other and other.node.type=='BSDF_TRANSPARENT':
        mask = node.inputs[0],branches[0]==main
      elif factor and factor.node.type=='FRESNEL' and other and other.node.type=='BSDF_PRINCIPLED':
        ior = max(1.,value(factor.node.inputs['IOR']))
        data['values']['coat'] = ((ior-1)/(ior+1))**2
        data['values']['coat_roughness'] = value(other.node.inputs['Roughness'])
        data['warnings'].append('Fresnel mix approximated with AC reflections')
      else:
        data['warnings'].append('Mix Shader approximated with one branch. Bake for a closer match')
      node = main.node
  metal = node.bl_idname=='ShaderNodeBsdfMetallic' or ('Base Color' in node.inputs and 'Edge Tint' in node.inputs)
  if not metal and node.type not in {'BSDF_PRINCIPLED','BSDF_GLASS','BSDF_DIFFUSE','BSDF_SHEEN','BSDF_GLOSSY','EMISSION'}:
    data['warnings'].append(node.name+' needs baking. Using FBX fallback')
    return data
  if node.type=='BSDF_GLASS':
    data['values']['transmission'] = 1.
  if node.type=='BSDF_GLOSSY' or metal:
    data['values']['metallic'] = 1.
  if 'Coat Weight' in node.inputs and value(node.inputs['Coat Weight'])>0:
    data['values']['coat'] = .04*value(node.inputs['Coat Weight'])
    data['values']['coat_roughness'] = value(node.inputs['Coat Roughness'])
  inputs = {'diffuse':('Base Color','Color'),'metallic':('Metallic',),'roughness':('Roughness',),
            'specular':('Specular IOR Level','Specular'),'alpha':('Alpha',),
            'transmission':('Transmission Weight','Transmission'),'normal':('Normal',),
            'emissive':('Emission Color','Emission'),'emission_strength':('Emission Strength',)}
  if node.type=='EMISSION':
    inputs = {'emissive':('Color',),'emission_strength':('Strength',)}
    data['values']['diffuse'] = [1.,1.,1.]
  transforms = []
  for role,names in inputs.items():
    sock = next((node.inputs[k] for k in names if k in node.inputs),None)
    if role=='alpha' and mask:
      sock = mask[0]
    if sock is None:
      continue
    if role!='normal':
      data['values'][role] = value(sock)
      if role=='alpha' and mask and mask[1]:
        data['values'][role] = 1.-value(sock)
    out = source(sock)
    if not out or out.node.type in {'VALUE','RGB'}:
      continue
    opts = {'invert':True} if role=='alpha' and mask and mask[1] else {}
    if role=='diffuse' and out.node.type in {'MIX','MIX_RGB'} and out.node.blend_type=='MULTIPLY':
      mix = out.node
      a,b = (mix.inputs[6],mix.inputs[7]) if mix.type=='MIX' else (mix.inputs[1],mix.inputs[2])
      base,ao = source(a),source(b)
      if base and ao and ao.node.type=='TEX_IMAGE' and ao.node.image and not mix.inputs[0].is_linked:
        im = ao.node.image
        if im not in images:
          images[im] = store(im,len(images))
        data['textures']['occlusion'] = [images[im]['id'],{'srgb':im.colorspace_settings.name=='sRGB'}]
        data['values']['ao_factor'] = value(mix.inputs[0])
        transforms.append(mapping(ao.node))
        out = base
    for _ in range(10):
      if not out:
        break
      n = out.node
      if n.type=='NORMAL_MAP':
        data['values']['strength'] = value(n.inputs['Strength'])
        out = source(n.inputs['Color'])
      elif n.type=='BUMP' and source(n.inputs['Height']) and source(n.inputs['Height']).node.type=='TEX_IMAGE':
        opts['height'] = -1 if n.invert else 1
        data['values']['strength'] = value(n.inputs['Strength'])
        out = source(n.inputs['Height'])
      elif n.type=='MATH' and n.inputs[0].is_linked and not n.inputs[1].is_linked and n.operation in {'MULTIPLY','ADD','SUBTRACT','POWER'}:
        k = value(n.inputs[1])
        op = {'MULTIPLY':lambda x:x*k,'ADD':lambda x:x+k,'SUBTRACT':lambda x:x-k,
              'POWER':lambda x:x**max(.001,min(100.,k))}[n.operation]
        opts['curve'] = [min(1.,max(0.,op(j/255))) for j in range(256)]
        out = source(n.inputs[0])
      elif n.type=='GAMMA':
        opts['gamma'] = max(.001,min(100.,value(n.inputs['Gamma'])))
        out = source(n.inputs['Color'])
      elif n.type=='INVERT' and value(n.inputs[0])==1:
        opts['invert'] = True
        out = source(n.inputs['Color'])
      elif n.type in {'SEPARATE_COLOR','SEPRGB'}:
        opts['channel'] = out.name[0]
        out = source(n.inputs[0])
      elif n.type=='CURVE_RGB' and role in ('metallic','roughness','specular'):
        curve = n.mapping
        curve.initialize()
        opts['curve'] = [max(0.,min(1.,curve.evaluate(curve.curves[3],j/255))) for j in range(256)]
        out = source(n.inputs['Color'])
      elif n.type=='BRIGHTCONTRAST' and role in ('metallic','roughness','specular'):
        bright,contrast = value(n.inputs[1]),value(n.inputs[2])
        opts['curve'] = [max(0.,min(1.,(j/255-.5)*(1+contrast)+.5+bright)) for j in range(256)]
        out = source(n.inputs[0])
      elif n.type in {'COMBINE_COLOR','COMBRGB'} and role=='normal':
        parts = []
        for i,socket in enumerate(n.inputs[:3]):
          part = source(socket)
          invert = False
          if part and part.node.type=='INVERT':
            part = source(part.node.inputs['Color'])
            invert = True
          elif part and part.node.type=='MATH' and part.node.operation=='SUBTRACT' and value(part.node.inputs[0])==1:
            part = source(part.node.inputs[1])
            invert = True
          if not part or part.node.type not in {'SEPARATE_COLOR','SEPRGB'} or part.name[0]!='RGB'[i]:
            break
          parts.append(source(part.node.inputs[0]))
          if invert:
            opts['invert'+'RGB'[i]] = True
        if len(parts)!=3 or len(set(parts))!=1:
          break
        out = parts[0]
      else:
        break
    if not out or out.node.type!='TEX_IMAGE' or not out.node.image:
      data['warnings'].append(role+' uses '+sock.links[0].from_node.name+' and may need baking')
      continue
    tex = out.node
    im = tex.image
    if im not in images:
      record = store(im,len(images))
      images[im] = record
    if out.name=='Alpha':
      opts['channel'] = 'A'
    elif role=='alpha':
      opts.setdefault('channel','L')
    if im.colorspace_settings.name=='sRGB' and role not in ('diffuse','emissive','normal'):
      opts['srgb'] = True
    if im.colorspace_settings.name in ('Non-Color','Linear Rec.709','Raw') and role=='diffuse':
      opts['linear'] = True
    data['textures'][role] = [images[im]['id'],opts]
    transforms.append(mapping(tex))
  if transforms and all(t==transforms[0] for t in transforms) and transforms[0]!='unsupported':
    data['uv'] = transforms[0]
  elif transforms:
    data['warnings'].append('Multiple or procedural UV mappings need baking to one UV set')
  return data


def main():
  import bpy
  folder = Path(sys.argv[sys.argv.index('--')+1])
  def store(im,index):
    src = bpy.path.abspath(im.filepath,library=im.library)
    record = dict(id=index,path=src,name=bpy.path.basename(im.filepath) or im.name)
    if im.packed_file:
      (folder/str(index)).write_bytes(im.packed_file.data)
      record['packed'] = True
    elif im.source=='GENERATED' and im.has_data:
      im.save(filepath=str(folder/(str(index)+'.png')),save_copy=True)
      record.update(generated=True,name=im.name+'.png')
    return record
  images,mats = {},{}
  for mat in bpy.data.materials:
    try:
      mats[mat.name] = material(mat,images,store)
    except Exception as exc:
      mats[mat.name] = dict(values={},textures={},warnings=[str(exc)])
  # FBX reader consumes layer zero. Match Blender's active render layer.
  for mesh in bpy.data.meshes:
    if mesh.library or len(mesh.uv_layers)<2:
      continue
    active = next((layer for layer in mesh.uv_layers if layer.active_render),None)
    if active and active!=mesh.uv_layers[0]:
      import numpy as np
      coords = np.empty(2*len(mesh.loops),dtype='f')
      active.data.foreach_get('uv',coords)
      mesh.uv_layers[0].data.foreach_set('uv',coords)
  (folder/'inputs.json').write_text(json.dumps([mats,list(images.values())]),encoding='utf-8')
  result = bpy.ops.export_scene.fbx(filepath=str(folder/'scene.fbx'),use_visible=True,
      object_types={'MESH','EMPTY','OTHER','ARMATURE'},
      bake_anim=False,add_leaf_bones=False,path_mode='ABSOLUTE',embed_textures=False)
  if 'FINISHED' not in result:
    raise RuntimeError('No visible meshes to export')


if __name__=='__main__':
  main()
