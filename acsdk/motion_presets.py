"""Editable starting motions for common car mechanisms. AC cars face +Z."""
from dataclasses import dataclass
import re
import numpy as np

from .timeline import Key,Track


@dataclass(frozen=True)
class Preset:
  parts: tuple
  seconds: float
  filename: str
  trigger: str = ''


PRESETS = {
  'Left door':Preset(('Left door',),1,'car_door_L.ksanim'),
  'Right door':Preset(('Right door',),1,'car_door_R.ksanim'),
  'Hood':Preset(('Hood',),1.2,'hood.ksanim','EXTRA_A'),
  'Trunk':Preset(('Trunk',),1.2,'trunk.ksanim','EXTRA_B'),
  'Wipers':Preset(('Wiper L','Wiper R'),1.4,'wiper.ksanim','WIPERS_MODE'),
  'Folding roof':Preset(('Roof','Rear panel','Deck lid'),6,'roof.ksanim','EXTRA_C'),
  'Active aero':Preset(('Wing','Air flap'),1,'aero.ksanim','SPEED'),
}
_ALIASES = {
  'Left door':('DOOR_LF','DOOR_L','DOOR_FL','DOOR_LEFT','LEFT_DOOR','L_DOOR','DOOR_DSIDE_F'),
  'Right door':('DOOR_RF','DOOR_R','DOOR_FR','DOOR_RIGHT','RIGHT_DOOR','R_DOOR','DOOR_PSIDE_F'),
  'Hood':('BONNET','HOOD','ENGINE_COVER'),
  'Trunk':('BOOT','TRUNK','TAILGATE','TRUNK_LID','BOOT_LID'),
  'Wiper L':('WIPER_L','WIPER_LEFT','WIPER_0','WIPER_1','WIPER','WIPERS'),
  'Wiper R':('WIPER_R','WIPER_RIGHT','WIPER_2','WIPER_1'),
  'Roof':('ROOF_FRONT','ROOF','FOLDING_ROOF','HARDTOP','SOFT_TOP','TOP_FRONT'),
  'Rear panel':('ROOF_REAR','REAR_ROOF','ROOF_BACK','REAR_PANEL','TOP_REAR'),
  'Deck lid':('DECK_LID','ROOF_COVER','TONNEAU','DECKLID','TRUNK','BOOT'),
  'Wing':('WING','REAR_WING','SPOILER','WING_0','ACTIVE_AERO','AERO'),
  'Air flap':('FLAP','AIR_FLAP','WING_FLAP','AERO_FLAP','AIRBRAKE')
}


def suggest(nodes,preset):
  """Return proposals, never silently bind an ambiguous or unrelated object."""
  def normalize(s):
    return re.sub('[^A-Z0-9]','',s.upper())
  out = {}
  for part in PRESETS[preset].parts:
    candidates = []
    for name in nodes:
      if name in out.values():
        continue
      for i,text in enumerate(_ALIASES[part]):
        if normalize(name)==normalize(text):
          candidates.append((i,name))
        elif normalize(re.sub(r'\.\d+$','',name))==normalize(text):
          candidates.append((i+100,name))
    candidates.sort()
    if candidates and (len(candidates)==1 or candidates[0][0]!=candidates[1][0]):
      out[part] = candidates[0][1]
  return out


def _hinge(part,node,world):
  if part not in ('Left door','Right door','Hood','Trunk','Roof','Rear panel','Deck lid'):
    return (0.,0.,0.)
  # Estimate a hinge from the edge of the selected assembly. Trust an existing
  # author pivot when it is already near that edge.
  lower,upper = np.full(3,np.inf),np.full(3,-np.inf)
  def visit(n,current):
    nonlocal lower,upper
    if n.is_mesh and len(n.vertices):
      points = n.vertices['pos'] @ current[:3,:3]+current[3,:3]
      lower = np.minimum(lower,points.min(0))
      upper = np.maximum(upper,points.max(0))
    for c in n.children:
      visit(c,c.matrix @ current if not c.is_mesh and c.matrix is not None else current)
  visit(node,world)
  if not np.isfinite(lower).all():
    return (0.,0.,0.)
  edge = (lower+upper)/2
  edge[2] = lower[2] if part in ('Hood','Roof','Rear panel') else upper[2]
  if 'door' in part:
    edge[0] = upper[0] if part=='Left door' else lower[0]
  origin = world[3,:3]
  if abs(origin[2]-edge[2])<max(.04,.18*(upper[2]-lower[2])) and np.all(
      (origin>=lower-.22)&(origin<=upper+.22)):
    return (0.,0.,0.)
  return tuple((edge-origin) @ np.linalg.inv(world[:3,:3]))


def build(model,preset,assignment,frames,use_origins=False):
  """Map a set of synchronized normalized cues onto each node's own local axes."""
  if frames<6:
    raise ValueError('Use at least six frames for a preset.')
  slots = PRESETS[preset].parts
  names = [assignment.get(k) for k in slots if assignment.get(k)]
  if not assignment.get(slots[0]):
    raise ValueError('Select the main part first.')
  if len(set(names))!=len(names):
    raise ValueError('Choose a different node for each part.')
  found = {}
  for node,world,_ in model.root.walk():
    if not node.is_mesh and node is not model.root and node.name in names:
      if node.name in found:
        raise ValueError('Ambiguous node '+node.name)
      found[node.name] = node,world
  if found.keys()!=set(names):
    raise ValueError('Choose existing non-root transforms.')
  tracks = {}
  for part in slots:
    name = assignment.get(part)
    if not name:
      continue
    node,world = found[name]
    try:
      inv = np.linalg.inv(world[:3,:3])
      pivot = (0.,0.,0.) if use_origins else _hinge(part,node,world)
    except np.linalg.LinAlgError:
      raise ValueError('Cannot animate a zero-scale node.') from None
    track = Track(pivot=pivot)
    def cue(t,axis=0,angle=0.,offset=(0.,0.,0.)):
      direction = inv[axis]/np.linalg.norm(inv[axis])
      local = np.argmax(abs(direction))
      rotation = np.zeros(3)
      rotation[local] = angle*np.sign(direction[local]*np.linalg.det(inv))
      values = (*tuple(np.asarray(offset) @ inv),*tuple(rotation),1.,1.,1.)
      track.keys[round(t*frames)] = Key(values)
    if part in ('Left door','Right door'):
      cue(1,1,-65 if part=='Left door' else 65)
    elif part in ('Hood','Trunk'):
      cue(1,0,-58 if part=='Hood' else 67)
    elif part.startswith('Wiper'):
      cue(.5,2,-72 if part=='Wiper L' else -66)
      cue(1)
    elif part=='Roof':
      cue(.18)
      cue(.43,0,-38,(0,.07,-.12))
      cue(.64,0,-127,(0,.09,-.36))
      cue(.82,0,-174,(0,-.32,-.53))
    elif part=='Rear panel':
      cue(.2)
      cue(.48,0,42,(0,.02,-.08))
      cue(.8,0,94,(0,-.31,-.27))
    elif part=='Deck lid':
      cue(.2,0,62)
      cue(.8,0,62)
      cue(1)
    elif part=='Wing':
      cue(.4,0,0,(0,.08,-.035))
      cue(1,0,14,(0,.13,-.055))
    elif part=='Air flap':
      cue(.42)
      cue(1,0,36)
    tracks[name] = track
  return tracks
