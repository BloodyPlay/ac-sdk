"""Driver motion in car coordinates. Driver bones and car pedal nodes are separate rigs."""
from dataclasses import dataclass,asdict
import hashlib
import json
import math
from pathlib import Path
import re
import numpy as np

from . import driver as drv,effects,extra_animation
from .acdata import IniDoc
from .cardata import CarData

SHIFT = 'animations/shift.ksanim'
INI = 'data/driver3d.ini'
CSP = extra_animation.CONFIG
TIMES = {'BLEND_TIME':100,'POSITIVE_TIME':300,'STATIC_TIME':100,'NEGATIVE_TIME':300,'PRELOAD_RPM':6500}
PEDALS = {'GAS':('Throttle','R',('GAS','THROTTLE','ACCELERATOR','ACCEL')),
          'BRAKE':('Brake','R',('BRAKE','FRENO')),
          'CLUTCH':('Clutch','L',('CLUTCH','FRIZIONE'))}


def _single(base,name,anim):
  return drv.CarDriver(base.folder,base.model_name,base.knh,{name:anim},name)


def steering(base,model,wheel,offsets,roll,hold=False,frame=None):
  """Position the wrists in wheel axes, and optionally roll around each forearm."""
  clip = base.steer_anim()
  if not clip or clip.frame_count<2:
    raise ValueError('No valid steering clip.')
  source = _single(base,base.steer,clip)
  def adjust(side,f,world,target,rotation):
    axis = target-world[drv.ARM_CHAIN[side][1]][3,:3]
    return target,rotation @ drv._axis_rotation(axis,math.radians(roll.get(side,0)))
  active = {s:v for s,v in offsets.items() if hold or np.any(v) or roll.get(s)}
  if not active:
    return source,{}
  return drv.fit_hands(source,model,wheel,active,None if frame is None else [frame],
                       hold,target_fn=adjust)


@dataclass(frozen=True)
class Shift:
  side: str = 'R'
  rebuild: bool = False
  offset: tuple = (0.,0.,0.)
  arc: float = 0.
  yaw: float = 0.


def shift_source(base,rebuild):
  if not rebuild:
    return next((a for n,a in base.anims.items() if n.lower()=='shift.ksanim'),None)
  steer = base.steer_anim()
  if steer is None:
    return None
  mid = steer.frame_count//2
  tracks = [drv.AnimTrack(t.name,np.repeat(t.frames[[min(mid,len(t.frames)-1)]],100,axis=0))
            for t in steer.tracks if len(t.frames)]
  return drv.KsAnim(steer.version,tracks)


def shift(base,model,settings,progress=None):
  """Author the outward motion. The game returns along it during NEGATIVE_TIME."""
  anim = shift_source(base,settings.rebuild)
  if anim is None or anim.frame_count<2:
    raise ValueError('No usable shift clip. Choose Build from steering.')
  source = _single(base,'shift.ksanim',anim)
  if not (np.any(settings.offset) or settings.arc or settings.yaw):
    return source,{}
  def goal(side,f,world,target,rotation):
    t = f/(anim.frame_count-1)
    ease = t*t*(3-2*t)
    offset = np.asarray(settings.offset,dtype=float)*ease
    offset[1] += settings.arc*math.sin(math.pi*t)
    turn = drv._axis_rotation([0,1,0],math.radians(settings.yaw)*ease)
    return target+offset,rotation @ turn
  frames = None if progress is None else [round(progress*(anim.frame_count-1))]
  wheel = drv.Wheel(np.zeros(3),np.eye(3),0)
  return drv.fit_hands(source,model,wheel,{settings.side:(0.,0.,0.)},frames=frames,
                       target_fn=goal,sync_base=False)


def shift_fraction(elapsed,times):
  out,hold,back = (times[k] for k in ('POSITIVE_TIME','STATIC_TIME','NEGATIVE_TIME'))
  if elapsed<out:
    return max(0.,elapsed/max(1,out))
  return max(0.,min(1.,1-(elapsed-out-hold)/max(1,back)))


def shift_ini(raw,times,left):
  text,encoding = effects.decode(raw)
  doc = IniDoc(text)
  headers = re.findall(r'(?im)^\s*\[\s*(SHIFT_ANIMATION)\s*\]',text)
  if len(headers)>1 or headers and headers[0]!='SHIFT_ANIMATION':
    raise ValueError('Ambiguous SHIFT_ANIMATION section. Check driver3d.ini.')
  for key,value in {**times,'INVERT_SHIFTING_HANDS':int(left)}.items():
    if key not in TIMES and key!='INVERT_SHIFTING_HANDS':
      raise ValueError('Unknown driver setting.')
    if not 0<=value<=100000:
      raise ValueError('Timing or RPM out of range.')
    found = [e.key for e in doc.section_entries('SHIFT_ANIMATION') if e.key.upper()==key]
    if found and found!=[key]:
      raise ValueError('Duplicate shift setting '+key)
    if doc.get('SHIFT_ANIMATION',key)!=str(int(value)):
      doc.set('SHIFT_ANIMATION',key,int(value))
  return doc.text().encode(encoding)


@dataclass(frozen=True)
class Pedal:
  node: str = ''
  axis: str = 'X'
  degrees: float = -12.
  travel: float = .03
  foot: str = 'R'
  ankle: float = 12.
  offset: tuple = (0.,0.,0.)
  invert: bool = False


def pedal_candidates(nodes,key):
  aliases = PEDALS[key][2]
  result = []
  for name in nodes:
    label = re.sub('[^A-Z0-9]','',name.upper())
    if any(label in ('PEDAL'+s,s+'PEDAL','PEDALE'+s,s+'PEDALE') for s in aliases):
      result.append(name)
  return result[0] if len(result)==1 else ''


def pedal_clip(node,world,settings):
  axis = np.eye(3)['XYZ'.index(settings.axis)]
  try:
    step = np.array([0.,0.,settings.travel]) @ np.linalg.inv(world[:3,:3])
  except np.linalg.LinAlgError:
    raise ValueError('Pedal transform is singular.') from None
  frames = []
  for t in np.linspace(0,1,31):
    m = np.eye(4)
    m[:3,:3] = drv._axis_rotation(axis,math.radians(t*settings.degrees))
    m[3,:3] = step*t
    frames.append((m @ node.matrix).reshape(16))
  return drv.KsAnim(1,[drv.AnimTrack(node.name,np.asarray(frames,'<f4'))])


def foot_pose(model,world,settings,progress):
  """Preview-only leg IK. Rotate each subtree around the hip, knee and heel."""
  out = dict(world)
  leg,shin,heel,foot = [f'DRIVER:RIG_{k}_{settings.foot}' for k in ('Leg','Shin','Hill','Foot')]
  if not all(name in world for name in (leg,shin,heel,foot)):
    return out,None
  nodes = {n.name:n for n,_,_ in model.root.walk() if not n.is_mesh}
  def rotate(node,origin,rot):
    m = np.eye(4)
    m[:3,:3] = rot
    m[3,:3] = origin-origin @ rot
    for child,_,_ in nodes[node].walk():
      if not child.is_mesh:
        out[child.name] = out[child.name] @ m
  a,b,c = (world[name][3,:3] for name in (leg,shin,heel))
  l1,l2 = np.linalg.norm(b-a),np.linalg.norm(c-b)
  if min(l1,l2)<.001:
    return out,None
  target = c+np.asarray(settings.offset)+[0.,0.,settings.travel*progress]
  reach = np.linalg.norm(target-a)
  direction = (target-a)/reach if reach>1e-6 else (b-a)/l1
  distance = np.clip(reach,abs(l1-l2)+1e-5,l1+l2-1e-5)
  projection = (l1*l1+distance*distance-l2*l2)/(2*distance)
  normal = b-a-direction*np.dot(b-a,direction)
  if np.linalg.norm(normal)<1e-6:
    normal = np.cross(direction,np.eye(3)[np.argmin(abs(direction))])
  knee = a+projection*direction+normal/np.linalg.norm(normal)*math.sqrt(max(0,l1*l1-projection**2))
  first = drv._min_rotation(b-a,knee-a)
  second = drv._min_rotation((c-b) @ first,a+direction*distance-knee)
  rotate(leg,a,first)
  rotate(shin,knee,second)
  rotate(heel,out[heel][3,:3],(first @ second).T @ drv._axis_rotation([1,0,0],math.radians(settings.ankle*progress)))
  return out,float(abs(distance-reach))


def paths(key):
  base = 'animations/sdk_pedal_'+key.lower()
  return base+'.ksanim',base+'.acsdk.json'


def profile(raw):
  doc = json.loads(raw)
  if doc['version']!=1:
    raise ValueError('Unknown pedal profile.')
  settings = Pedal(**doc['pedal'])
  if (settings.foot not in ('L','R') or settings.axis not in ('X','Y','Z') or not isinstance(settings.node,str)
      or not isinstance(settings.invert,bool)
      or len(settings.offset)!=3 or not all(math.isfinite(x) and abs(x)<=1000 for x in
                                           (*settings.offset,settings.travel,settings.ankle,settings.degrees))):
    raise ValueError('Invalid pedal profile.')
  return settings,doc['sha256']


def pedal_files(snapshot,key,settings,clip=None):
  if key not in PEDALS or bool(settings.node)!=(clip is not None):
    raise ValueError('A car pedal needs a matching animation.')
  path,sidecar = paths(key)
  if snapshot[sidecar] is not None:
    profile(snapshot[sidecar])
  data = {}
  digest = None
  if clip is not None:
    if len(clip.tracks)!=1 or clip.tracks[0].name!=settings.node:
      raise ValueError('Clip targets another pedal.')
    for other in PEDALS.keys()-{key}:
      raw = snapshot.get(paths(other)[1])
      if raw is not None:
        try:
          linked = profile(raw)[0].node
        except (ValueError,TypeError,KeyError):
          continue
        if linked==settings.node:
          raise ValueError(f'This hinge is already assigned to {other}. Choose a separate hinge.')
    raw = drv.write_ksanim(clip)
    digest = hashlib.sha256(raw).hexdigest()
    if snapshot[path] is not None:
      current = hashlib.sha256(snapshot[path]).hexdigest()
      if snapshot[sidecar] is None or profile(snapshot[sidecar])[1]!=current:
        raise ValueError('Existing pedal animation changed or belongs to the car. It was preserved.')
    data[path] = raw
    text,encoding = effects.decode(snapshot[CSP])
    name = Path(path).name
    blocks = list(extra_animation.animation_blocks(text,name))
    lut = '(|0=1|1=0|)' if settings.invert else '(|0=0|1=1|)'
    if blocks:
      parts,i,doc,fields = blocks[0]
      if (len(blocks)>1 or len(fields)!=len(doc.entries) or fields.get('INPUT')!=key or
          fields.get('INPUT_AS_PROGRESS')!='1' or fields.get('INPUT_LUT') not in ('(|0=1|1=0|)','(|0=0|1=1|)')
          or fields.keys()-{'FILE','INPUT','INPUT_AS_PROGRESS','INPUT_LUT'}):
        raise ValueError('Existing custom pedal binding preserved. Check the CSP tab.')
      if fields['INPUT_LUT']!=lut:
        doc.set(doc.sections[0],next(e.key for e in doc.entries if e.key.upper()=='INPUT_LUT'),lut)
        parts[i] = doc.text()
        text = ''.join(parts)
    else:
      nl = '\r\n' if '\r\n' in text else '\n'
      text += (nl if text.endswith('\n') else nl*2 if text else '')+nl.join(
          ['[ANIMATION_...]','FILE = '+name,'INPUT = '+key,'INPUT_AS_PROGRESS = 1','INPUT_LUT = '+lut,''])
    data[CSP] = text.encode(encoding)
  elif snapshot[path] is not None:
    raise ValueError('Choose a pedal node to update its existing motion.')
  data[sidecar] = json.dumps(dict(version=1,pedal=asdict(settings),sha256=digest),
                             allow_nan=False,indent=2).encode()
  return data


class Files:
  """Snapshot driver files before editing. Reject external changes before a grouped write."""
  def __init__(self,folder,steer):
    self.folder = Path(folder)
    self.steer = 'animations/'+steer
    if (not steer or '/' in steer or '\\' in steer or ':' in steer or not steer.lower().endswith('.ksanim')
        or steer.lower()=='shift.ksanim'):
      raise ValueError('Invalid steering animation name in driver3d.ini.')
    self.source = CarData(self.folder)
    self.original = {name:self.read(name) for name in [self.steer,SHIFT,drv.KNH,CSP,
                     *(p for k in PEDALS for p in paths(k))]}
    self.original[INI] = self.source.read('driver3d.ini')

  def read(self,name):
    path = self.folder/name
    if path.is_symlink() or not path.resolve().is_relative_to(self.folder.resolve()):
      raise ValueError('Driver path outside the car folder.')
    return effects.read(path)

  def save(self,data):
    if not data.keys()<=self.original.keys():
      raise ValueError('Unexpected driver path.')
    current = CarData(self.folder)
    if (current.packed!=self.source.packed or current.read('driver3d.ini')!=self.original[INI] or
        INI in data and current.packed):
      raise ValueError('Driver data changed or packed. Reopen this window before saving.')
    for name in {self.steer,SHIFT,drv.KNH,*data.keys()}:
      if self.read(name)!=self.original[name]:
        raise ValueError('Changed outside the editor: '+name)
    written = []
    try:
      for name,raw in data.items():
        if raw!=self.original[name]:
          effects.save(self.folder/name,raw,self.original[name])
          written.append(name)
    except (OSError,ValueError):
      for name in reversed(written):
        if self.read(name)==data[name]:
          old = self.original[name]
          if old is None:
            (self.folder/name).unlink()
          else:
            effects.save(self.folder/name,old,data[name])
      raise
    self.original.update(data)
    return written
