"""Sparse local TRS curves and lossless passthrough of untouched KSANIM tracks."""
from bisect import bisect_right
from dataclasses import dataclass, field
import hashlib
import json
import math
import struct
import numpy as np

from . import driver


CURVES = ('Smooth','Linear','Ease in','Ease out','Hold')
REST = (0.,0.,0., 0.,0.,0., 1.,1.,1.)
MAX_FRAME = 7200
MAX_TRACKS = 256
MAX_SAMPLES = 500000


@dataclass(frozen=True)
class Key:
  values: tuple = REST
  curve: str = 'Smooth'

  def __post_init__(self):
    if (len(self.values)!=9 or not all(math.isfinite(x) and abs(x)<=1e5 for x in self.values)
        or min(self.values[6:])<.0001 or self.curve not in CURVES):
      raise ValueError('Invalid key. Use finite values and positive XYZ scales.')


def interpolate(a,b,t):
  if a.curve=='Hold':
    return a
  if a.curve=='Smooth':
    t = t*t*(3-2*t)
  elif a.curve=='Ease in':
    t *= t
  elif a.curve=='Ease out':
    t *= 2-t
  return Key(tuple(x+(y-x)*t for x,y in zip(a.values,b.values)),a.curve)


def matrix(key,pivot):
  """S, Rx, Ry, Rz about a common local pivot, followed by translation (row vectors)."""
  tx,ty,tz,x,y,z,sx,sy,sz = key.values
  x,y,z = math.radians(x),math.radians(y),math.radians(z)
  a,b = math.cos(x),math.sin(x)
  c,d = math.cos(y),math.sin(y)
  e,f = math.cos(z),math.sin(z)
  m = np.eye(4)
  m[:3,:3] = ((sx*c*e, sx*c*f, -sx*d),
              (sy*(b*d*e-a*f), sy*(b*d*f+a*e), sy*b*c),
              (sz*(a*d*e+b*f), sz*(a*d*f-b*e), sz*a*c))
  m[3,:3] = np.asarray(pivot) - np.asarray(pivot) @ m[:3,:3] + (tx,ty,tz)
  return m


def _rest(node):
  return np.asarray(node.matrix,float) if node.matrix is not None else np.eye(4)


@dataclass
class Track:
  keys: dict = field(default_factory=lambda:{0:Key()})
  pivot: tuple = (0.,0.,0.)

  def at(self,frame,frames=None):
    if frame in self.keys:
      return self.keys[frame]
    if frames is None:
      frames = sorted(self.keys)
    i = bisect_right(frames,frame)
    if i==0:
      return self.keys[frames[0]]
    if i==len(frames):
      return self.keys[frames[-1]]
    a,b = frames[i-1:i+1]
    return interpolate(self.keys[a],self.keys[b],(frame-a)/(b-a))

  def move(self,source,dest,copy=False):
    if source==dest:
      return
    if dest in self.keys:
      raise ValueError('A key already exists at that frame.')
    if not 0<=dest<=MAX_FRAME:
      raise ValueError('Key outside the timeline.')
    self.keys[dest] = self.keys[source] if copy else self.keys.pop(source)

  def shift(self,delta):
    if min(self.keys)+delta<0 or max(self.keys)+delta>MAX_FRAME:
      raise ValueError('Track outside the timeline.')
    self.keys = {frame+delta:key for frame,key in self.keys.items()}

  def retime(self,last):
    a,b = min(self.keys),max(self.keys)
    if b==a or not a<last<=MAX_FRAME:
      raise ValueError('Track end must be after its start.')
    keys = {a+round((f-a)*(last-a)/(b-a)):key for f,key in self.keys.items()}
    if len(keys)!=len(self.keys):
      raise ValueError('That duration would merge keys. Choose a longer track.')
    self.keys = keys

  def sample(self,node,frames):
    if len(self.pivot)!=3 or not all(math.isfinite(v) and abs(v)<=1e5 for v in self.pivot):
      raise ValueError('Invalid pivot.')
    base = _rest(node)
    ordered = sorted(self.keys)
    samples = np.asarray([matrix(self.at(i,ordered),self.pivot) @ base for i in frames],dtype='<f4')
    if not np.isfinite(samples).all():
      raise ValueError('Invalid transform in '+node.name)
    return samples.reshape(-1,16)

  @classmethod
  def from_matrices(cls,node,frames):
    """Convert a baked clip only when every relative matrix admits positive TRS."""
    try:
      values = frames.reshape(-1,4,4) @ np.linalg.inv(_rest(node))
    except np.linalg.LinAlgError:
      raise ValueError('The rest matrix is singular.') from None
    scales = np.linalg.norm(values[:,:3,:3],axis=2)
    if np.min(scales)<.0001:
      raise ValueError('Cannot edit zero-scale keys.')
    r = values[:,:3,:3]/scales[:,:,None]
    cos_y = np.hypot(r[:,0,0],r[:,0,1])
    angles = np.stack((np.arctan2(r[:,1,2],r[:,2,2]),
                       np.arctan2(-r[:,0,2],cos_y),
                       np.arctan2(r[:,0,1],r[:,0,0])),axis=1)
    singular = cos_y<1e-7
    angles[singular,0] = np.arctan2(-r[singular,2,1],r[singular,1,1])
    angles[singular,2] = 0.
    angles = np.rad2deg(np.unwrap(angles,axis=0))
    data = np.column_stack((values[:,3,:3],angles,scales))
    track = cls({i:Key(tuple(row),'Linear') for i,row in enumerate(data)})
    if not np.allclose(frames,track.sample(node,range(len(frames))),atol=2e-5,rtol=2e-5):
      raise ValueError('This track contains shear or mirrored transforms. Kept as baked.')
    return track


@dataclass
class Timeline:
  end: int = 60
  fps: int = 30
  tracks: dict = field(default_factory=dict)
  baked: dict = field(default_factory=dict)

  def names(self):
    return [*self.tracks,*self.baked]

  @property
  def duration(self):
    return self.end/self.fps

  def last_key(self):
    return max([1]+[max(t.keys) for t in self.tracks.values()]+[len(m)-1 for m in self.baked.values()])

  def edit(self,name,node):
    self.tracks[name] = Track.from_matrices(node,self.baked[name])
    del self.baked[name]

  def validate(self):
    count = len(self.tracks)+len(self.baked)
    if not 1<=self.fps<=120 or not self.last_key()<=self.end<=MAX_FRAME:
      raise ValueError('The end frame must include all keys.')
    if count>MAX_TRACKS or count*(self.end+1)>MAX_SAMPLES:
      raise ValueError('Too many samples. Shorten this clip or split the tracks.')
    if self.tracks.keys() & self.baked.keys():
      raise ValueError('Duplicate animation tracks.')
    for name in self.names():
      try:
        name.encode('latin1')
      except UnicodeError:
        raise ValueError(f'KSANIM requires a Latin-1 node name for {name}.') from None

  def clip(self,nodes,frame=None):
    """A one-sample clip previews by the exact same path used at export."""
    self.validate()
    frames = range(self.end+1) if frame is None else [frame]
    result = []
    for name,track in self.tracks.items():
      if name not in nodes:
        raise ValueError('Missing or ambiguous node '+name)
      result.append(driver.AnimTrack(name,track.sample(nodes[name],frames)))
    for name,raw in self.baked.items():
      if frame is None:
        data = np.pad(raw,((0,self.end+1-len(raw)),(0,0)),mode='edge')
      else:
        data = raw[[min(frame,len(raw)-1)]]
      result.append(driver.AnimTrack(name,data))
    return driver.KsAnim(1,result)

  def encode(self,nodes):
    if not self.names():
      raise ValueError('Add a track first.')
    data = driver.write_ksanim(self.clip(nodes))
    tracks = {name:{'pivot':track.pivot,'keys':[[i,k.values,k.curve] for i,k in sorted(track.keys.items())]}
              for name,track in self.tracks.items()}
    meta = dict(version=1,clip=hashlib.sha256(data).hexdigest(),fps=self.fps,tracks=tracks)
    return data,json.dumps(meta,allow_nan=False,separators=(',',':')).encode('utf-8')

  @classmethod
  def read(cls,raw,meta,nodes):
    try:
      clip = driver.read_ksanim(raw)
    except (ValueError,struct.error,UnicodeError,OverflowError) as exc:
      raise ValueError('Invalid KSANIM file.') from exc
    timeline = cls(max(1,clip.frame_count-1))
    if (not clip.tracks or clip.frame_count>MAX_FRAME+1 or len(clip.tracks)>MAX_TRACKS
        or len(clip.tracks)*clip.frame_count>MAX_SAMPLES):
      raise ValueError('Empty or oversized clip.')
    for track in clip.tracks:
      name = track.name
      if not name or name in timeline.baked or not len(track.frames) or not np.isfinite(track.frames).all():
        raise ValueError('Duplicate or malformed track '+name)
      if name.startswith('DRIVER:'):
        raise ValueError('Open driver tracks with Driver position.')
      if clip.version==1:
        frames = track.frames
      else:
        frames = np.asarray([driver.trs_matrix(r[:4],r[4:7],r[7:]) for r in track.frames],
                            dtype='<f4').reshape(-1,16)
      frames.setflags(write=False)
      timeline.baked[name] = frames
    if not meta:
      return timeline,'Baked tracks. Choose Edit keys to convert a selected track.'
    try:
      source = json.loads(meta)
      if source['version']!=1 or source['clip']!=hashlib.sha256(raw).hexdigest():
        raise ValueError
      restored = cls(timeline.end,int(source['fps']),{},dict(timeline.baked))
      for name,doc in source['tracks'].items():
        keys = {int(i):Key(tuple(map(float,values)),curve) for i,values,curve in doc['keys']}
        if (not keys or len(keys)!=len(doc['keys']) or min(keys)<0 or max(keys)>timeline.end
            or name not in nodes or name not in restored.baked):
          raise ValueError
        track = Track(keys,tuple(map(float,doc['pivot'])))
        if not np.allclose(track.sample(nodes[name],range(timeline.end+1)),restored.baked[name],atol=1e-5):
          raise ValueError
        restored.tracks[name] = track
        del restored.baked[name]
      restored.validate()
      return restored,'Restored editable keys.'
    except (ValueError,KeyError,AttributeError,TypeError,OverflowError,RecursionError):
      return timeline,'The key file or model changed. Loaded baked tracks only.'
