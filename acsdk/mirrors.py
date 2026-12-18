"""AC mirror mesh bindings and planar reflections in KN5 world coordinates."""
from dataclasses import dataclass
import math
import re

import numpy as np

from . import effects
from .acdata import IniDoc

FILE = 'data/mirrors.ini'
_HEADER = re.compile(r'^[ \t]*\[([^\]\r\n]+)\]',re.M)
_MIRROR = re.compile(r'MIRROR_(\d+)',re.I)
_NAME = re.compile(r'^([ \t]*NAME[ \t]*=[ \t]*)(.*?)([ \t]*(?:;|//).*)?$',re.I)


def check_name(name):
  if not name or name.strip()!=name or re.search(r'[\x00-\x1f;\[\]=]|//',name):
    raise ValueError(f'Cannot use {name!r} in mirrors.ini. Rename that mesh first.')


class Bindings:
  """Keep unedited sections, comments, unknown keys, encoding and line endings."""
  def __init__(self,raw):
    self.text,self.encoding = effects.decode(raw)
    self.newline = '\r\n' if '\r\n' in self.text else '\n'
    self.entries = []
    headers = list(_HEADER.finditer(self.text))
    for i,header in enumerate(headers):
      found = _MIRROR.fullmatch(header[1].strip())
      if not found:
        continue
      end = headers[i+1].start() if i+1<len(headers) else len(self.text)
      block = self.text[header.start():end]
      lines = block.splitlines(True)
      keys = [(j,m) for j,line in enumerate(lines)
              if (m:=_NAME.fullmatch(line.rstrip('\r\n')))]
      if len(keys)>1:
        raise ValueError(f'Duplicate NAME in [{header[1]}]. Resolve it before editing.')
      name = keys[0][1][2].strip() if keys else ''
      number = int(found[1])
      if any(entry[0]==number for entry in self.entries):
        raise ValueError(f'Duplicate [{header[1]}]. Resolve it before editing.')
      self.entries.append((number,header.start(),end,name,lines,keys))
    self.names = [entry[3] for entry in sorted(self.entries)]

  def render(self,names):
    names = list(names)
    for name in names:
      check_name(name)
    if len(set(n.casefold() for n in names))!=len(names):
      raise ValueError('Each mirror needs a different mesh.')
    # Keep settings attached to their mesh when removing or reordering mirrors.
    # A renamed mirror inherits the old section, including any extra keys.
    slots = list(enumerate(names))
    assigned = {}
    for number,_,_,name,*_ in self.entries:
      for slot in slots:
        if slot[1]==name:
          assigned[number] = slot
          slots.remove(slot)
          break
    out = []
    pos = 0
    for number,start,end,_,lines,keys in self.entries:
      out.append(self.text[pos:start])
      pos = end
      if number not in assigned and not slots:
        # Keep free-standing comments and spacing around the removed section.
        out.extend(s for s in lines[1:] if not s.strip() or s.lstrip().startswith((';','#','//')))
        continue
      index,name = assigned[number] if number in assigned else slots.pop(0)
      lines = lines.copy()
      lines[0] = _HEADER.sub(lambda m:m[0].replace(m[1],f'MIRROR_{index}'),lines[0],count=1)
      if keys:
        line,m = keys[0]
        lines[line] = m[1]+name+(m[3] or '')+lines[line][m.end():]
      else:
        lines[0] = lines[0].rstrip('\r\n')+self.newline+'NAME='+name+self.newline
      out.extend(lines)
    out.append(self.text[pos:])
    result = ''.join(out)
    for i,name in slots:
      if result and not result.endswith(('\n','\r')):
        result += self.newline
      if result and not result.endswith(self.newline*2):
        result += self.newline
      result += f'[MIRROR_{i}]'+self.newline+'NAME='+name+self.newline
    return result.encode(self.encoding)


def eyes(raw,bounds):
  doc = IniDoc(effects.decode(raw)[0])
  for entry in doc.entries:
    if entry.section.upper()=='GRAPHICS' and entry.key.upper()=='DRIVEREYES':
      try:
        v = np.array([float(x) for x in entry.value.split(',')])
        if v.shape==(3,) and np.all(np.isfinite(v)):
          return v,True
      except ValueError:
        pass
  lo,hi = bounds
  return lo+(hi-lo)*[.68,.78,.46],False


def unit(v):
  length = np.linalg.norm(v)
  if not np.isfinite(length) or length<1.e-7:
    raise ValueError('View direction is undefined. Move the eye or choose a different surface.')
  return v/length


def angles(n):
  return np.degrees([math.atan2(n[0],-n[2]),math.asin(float(np.clip(n[1],-1,1)))])


def normal(yaw,pitch):
  a,b = np.radians([yaw,pitch])
  return np.array([np.sin(a)*np.cos(b),np.sin(b),-np.cos(a)*np.cos(b)])


@dataclass
class Surface:
  center: np.ndarray
  axis: np.ndarray
  points: np.ndarray
  error: float

  @classmethod
  def fit(cls,node,world,eye):
    # Weight triangles by area. Dense bevels must not dominate the glass face.
    p = node.vertices['pos'].astype(float)@world[:3,:3]+world[3,:3]
    idx = node.indices
    if len(idx)<3 or len(idx)%3 or idx.max()>=len(p) or not np.isfinite(p).all():
      raise ValueError('Pick a mesh with valid triangles.')
    tri = p[idx.reshape(-1,3)]
    weights = np.linalg.norm(np.cross(tri[:,1]-tri[:,0],tri[:,2]-tri[:,0]),axis=1)
    if weights.sum()<1.e-10:
      raise ValueError('This mesh has no surface area.')
    center = np.average(tri.mean(axis=1),axis=0,weights=weights)
    v = (tri-center).reshape(-1,3)
    cov = (v.T*np.repeat(weights,3))@v/(3*weights.sum())
    values,axes = np.linalg.eigh(cov)
    axis = axes[:,0]
    if np.dot(eye-center,axis)<0:
      axis = -axis
    return cls(center,axis,p[np.unique(idx)],math.sqrt(max(values[0],0)))

  def rear_angles(self,eye):
    # Reflect the ray towards the adjacent lane for an exterior mirror.
    rear = unit(np.array([.14*np.sign(self.center[0]) if abs(self.center[0])>.3 else 0.,-.035,-1.]))
    return angles(unit(unit(eye-self.center)+rear))

  def projection(self,eye,axis,aspect):
    """Reflect the driver's view, fitting its FOV to the glass.

    Coordinates at the mirror plane stay fixed. Its plane replaces the usual
    near clip so that the housing behind the glass cannot obscure the view.
    """
    center = self.center
    distance = np.dot(eye-center,axis)
    if abs(distance)<.003:
      raise ValueError('The selected plane is edge-on. Adjust the angle or eye position.')
    if distance<0:
      axis = -axis
    plane = np.r_[axis,-np.dot(axis,center)]
    reflect = np.eye(4)-2*np.outer(np.r_[axis,0],plane)
    virtual = (reflect@np.r_[eye,1])[:3]
    forward = unit(center-eye)
    up = [0.,1.,0.] if abs(forward[1])<.999 else [0.,0.,1.]
    right = unit(np.cross(forward,up))
    basis = np.stack((right,np.cross(right,forward),forward))
    view = np.column_stack((basis,-basis@eye))
    # Rotate the footprint along with the preview plane.
    a = unit(np.cross(up,self.axis)) if abs(np.dot(up,self.axis))<.999 else unit(np.cross([1.,0.,0.],self.axis))
    b = unit(np.cross(up,axis)) if abs(np.dot(up,axis))<.999 else unit(np.cross([1.,0.,0.],axis))
    adjust = np.eye(4)
    adjust[:3,:3] = (np.stack((b,np.cross(axis,b))).T @
                     np.stack((a,np.cross(self.axis,a))))
    adjust[:3,3] = center-adjust[:3,:3]@center
    glass = (self.points-center)@adjust[:3,:3].T+center
    screen = (glass-eye)@basis.T
    if np.min(screen[:,2])<.002:
      raise ValueError('The eye is inside this mesh. Pick a smaller, separate piece of glass.')
    screen = screen[:,:2]/screen[:,2:]
    scale = max(.003,np.max(np.abs(screen)/[aspect,1]))*1.07
    screen /= [scale*aspect,scale]
    vp = np.empty((4,4))
    vp[[0,1,3]] = view@reflect
    vp[0] /= scale*aspect
    vp[1] /= scale
    # Perspective depth is -w on the mirror, approaching +w at the farthest ray.
    rays = np.array([[x*aspect*scale,y*scale,1.] for x in (-1,1) for y in (-1,1)])
    max_cos = np.max((rays@basis@reflect[:3,:3])@axis)
    vp[2] = 2*plane/max_cos-vp[3]
    return vp,virtual,screen,vp@adjust
