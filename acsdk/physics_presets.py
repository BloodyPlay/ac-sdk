"""Handling starting points for AC data. Work on private INI copies only."""
from dataclasses import dataclass
import copy
import math

from . import carbase, carphysics
from .acdata import IniDoc


@dataclass(frozen=True)
class Profile:
  description: str
  frequency: tuple       # target Hz at each axle, front first
  damping: tuple         # compression and rebound as fractions of critical
  roll: tuple            # bar stiffness relative to wheel rate
  camber: tuple
  steering: tuple        # wheel lock and ratio
  differential: tuple    # power, coast, preload
  bias: float            # offset from static front load fraction
  handbrake: float


PROFILES = {
  'Street': Profile('Softer suspension, moderate steering and low differential lock.',
                    (1.65,1.8),(.28,.50),(.36,.22),(-1.,-1.3),
                    (450,15),(.30,.20,30),.12,.85),
  'Drift': Profile('More steering travel, high rear differential lock and less rear camber. Best suited to RWD.',
                   (2.25,2.1),(.34,.59),(.34,.40),(-3.5,-.6),
                   (540,11),(.90,.65,100),.10,1.65),
  'Racing': Profile('Firmer suspension, more negative camber and a moderate limited-slip setting for grip.',
                    (2.6,2.75),(.42,.68),(.44,.30),(-2.8,-2.),
                    (360,13),(.45,.25,60),.08,.95),
}
CURRENT = 'Current car'
FILES = ('car.ini','suspensions.ini','drivetrain.ini','brakes.ini','electronics.ini','engine.ini',
         'tyres.ini','setup.ini')


def _number(doc, section, key, fallback=None):
  try:
    value = float(doc.get(section,key,fallback))
    if math.isfinite(value):
      return value
  except (ValueError,TypeError):
    pass
  raise ValueError(f'Check [{section}] {key}. A finite numeric value is required.')


def _set(doc, section, key, value):
  if doc is None or section not in doc.sections:
    return
  old = doc.get(section,key)
  if old is None:
    return
  if _number(doc,section,key)==value:
    return
  doc.set(section,key,f'{value:.7f}'.rstrip('0').rstrip('.'))


def limits(setup, sections, scale=1):
  """Common per-corner range and slider grid in stored units."""
  if not setup:
    return -math.inf,math.inf,None
  lo,hi = -math.inf,math.inf
  grids = set()
  for name in sections:
    if setup.get(name,'MIN') is None or setup.get(name,'MAX') is None:
      continue
    a,b = _number(setup,name,'MIN')*scale, _number(setup,name,'MAX')*scale
    if b>a>=0:
      lo,hi = max(lo,a),min(hi,b)
      step = _number(setup,name,'STEP',0)*scale
      if step>0:
        grids.add((a,step))
  if lo>hi:
    raise ValueError(f'Incompatible setup.ini limits for {", ".join(sections)}.')
  return lo,hi,grids.pop() if len(grids)==1 else None


def _limit(setup, sections, value, scale=1):
  lo,hi,grid = limits(setup,sections,scale)
  value = max(lo,min(value,hi))
  # Match the setup slider when both corners use the same increments.
  if grid:
    start,step = grid
    low = math.ceil((lo-start)/step-1e-8)
    high = math.floor((hi-start)/step+1e-8)
    if low<=high:
      tick = max(low,min(round((value-start)/step),high))
      return round(start+step*tick,7)
  return value


def plan(source, name, *, model=None, building=False, edits=None, geometry=None):
  """Return changed documents, preview rows and notes. No disk or model writes.

  A base build runs the regular fit immediately afterwards. In Car data
  either fit to the supplied mesh or preserve the current loaded centres.
  """
  if name not in PROFILES and (name!=CURRENT or building):
    raise ValueError('Select a physics preset.')
  if not {'car.ini','suspensions.ini'} <= source.keys():
    raise ValueError('Missing car.ini or suspensions.ini. Build a car base first.')
  profile = PROFILES.get(name)
  edits = edits or {}
  # setup.ini is read-only. Only a refit edits the large tyre tables.
  refit = model is not None or geometry is not None
  docs = {k:(v if k=='setup.ini' or (k=='tyres.ini' and not refit)
             else copy.deepcopy(v)) for k,v in source.items()}
  car,susp = docs['car.ini'],docs['suspensions.ini']
  gearbox = docs.get('drivetrain.ini')
  setup = docs.get('setup.ini')
  original_mass = _number(car,'BASIC','TOTALMASS')
  mass = edits.get(('car.ini','BASIC','TOTALMASS'),original_mass)
  front = _number(susp,'BASIC','CG_LOCATION')
  if not (0 < front < 1 and 0 < mass <= 100000):
    raise ValueError('Check TOTALMASS and CG_LOCATION in the base data.')
  drive = (gearbox.get('TRACTION','TYPE','') if gearbox else '').strip().upper()
  notes = [f'{name} · {drive or "unknown drive"} · {mass:g} kg · {front:.1%} front load']
  keep = not building and not refit
  for i,axle in enumerate(('FRONT','REAR')):
    hub = _number(susp,axle,'HUB_MASS',0)
    sprung = mass*(front if i==0 else 1-front)/2 - hub
    if hub<0 or sprung<=0:
      raise ValueError(f'Check {axle} HUB_MASS and weight distribution.')
    old_rate = _number(susp,axle,'SPRING_RATE')
    progressive = _number(susp,axle,'PROGRESSIVE_SPRING_RATE',0)
    base = _number(susp,axle,'BASEY')
    if old_rate<=0 or progressive<0:
      raise ValueError(f'Check {axle} spring rates before tuning.')
    corners = ('LF','RF') if i==0 else ('LR','RR')
    def bounded(key, target, scale=1):
      return _limit(setup,[f'{key}_{c}' for c in corners],target,scale)
    # Absolute targets avoid accumulating multipliers on repeated use.
    if profile:
      target = round(sprung*(2*math.pi*profile.frequency[i])**2)
      rate = bounded('SPRING_RATE',target,1000)
    else:
      rate = old_rate
    rate = edits.get(('suspensions.ini',axle,'SPRING_RATE'),rate)
    if rate<=0:
      raise ValueError(f'Invalid {axle} wheel rate.')
    if keep and (old_rate!=rate or mass!=original_mass):
      old_sprung = original_mass*(front if i==0 else 1-front)/2 - hub
      before = carphysics.spring_sag(old_sprung*9.81,old_rate,progressive)
      after = carphysics.spring_sag(sprung*9.81,rate,progressive)
      _set(susp,axle,'BASEY',base+before-after)
    if not profile:
      continue
    _set(susp,axle,'SPRING_RATE',rate)
    critical = 2*math.sqrt(sprung*rate)
    for key,ratio in zip(('BUMP','REBOUND'),profile.damping):
      for prefix,factor in (('DAMP_',1),('DAMP_FAST_',.5)):
        field = prefix+key
        _set(susp,axle,field,bounded(field,round(critical*ratio*factor)))
    _set(susp,'ARB',axle,_limit(setup,['ARB_'+axle],round(rate*profile.roll[i])))
    _set(susp,axle,'STATIC_CAMBER',profile.camber[i])
  if profile:
    _handling(docs,profile,name,drive,front,mass,notes)
  for (filename,section,key),value in edits.items():
    if filename in ('setup.ini','tyres.ini') or not math.isfinite(value):
      raise ValueError('Invalid manual adjustment.')
    doc = docs.get(filename)
    if doc is None or doc.get(section,key) is None:
      raise ValueError(f'Cannot adjust missing {filename} [{section}] {key}.')
    if _number(source[filename],section,key)==value:
      doc.set(section,key,source[filename].get(section,key))
    else:
      _set(doc,section,key,value)
  if refit:
    if 'tyres.ini' not in docs:
      raise ValueError('tyres.ini is required to fit the model.')
    wheels,_,sign = geometry if geometry is not None else carbase.model_geometry(model)
    if any(not all(math.isfinite(x) for x in center) for center,_ in wheels.values()):
      raise ValueError('Invalid wheel nodes. Check Car structure.')
    info,_,_ = carbase.fit_running_gear(car,susp,docs['tyres.ini'],wheels,sign)
    if any(_number(susp,s,k)<=0 for s,k in
           [('BASIC','WHEELBASE'),('FRONT','TRACK'),('REAR','TRACK')]):
      raise ValueError('Wheelbase and both tracks must be positive. Check Car structure.')
    notes.append(info[0])
    notes.append('Refit resets visual wheel offsets and pitch. Check custom collider placement.')
  elif keep:
    notes.append('Existing wheel positions preserved by compensating spring sag.')
  changes,rows = _changes(source,docs)
  return changes,rows,notes


def _handling(docs,profile,name,drive,front,mass,notes):
  car,gearbox = docs['car.ini'],docs.get('drivetrain.ini')
  setup,brakes = docs.get('setup.ini'),docs.get('brakes.ini')
  for key,value in zip(('STEER_LOCK','STEER_RATIO'),profile.steering):
    _set(car,'CONTROLS',key,value)
  if drive=='RWD' and 'DIFFERENTIAL' in gearbox.sections:
    for key,value in zip(('POWER','COAST','PRELOAD'),profile.differential):
      _set(gearbox,'DIFFERENTIAL',key,
           _limit(setup,['DIFF_'+key],value,1 if key=='PRELOAD' else .01))
  else:
    notes.append('Differential kept by the preset. Automatic lock settings require a standard RWD differential.')
  if name=='Drift' and drive!='RWD':
    notes.append('Drift keeps the original drivetrain. It does not convert the car to RWD.')
  bias = max(.5,min(.78,round(front+profile.bias,3)))
  _set(brakes,'DATA','FRONT_SHARE',_limit(setup,['FRONT_BIAS'],bias,.01))
  if brakes and _number(brakes,'DATA','HANDBRAKE_TORQUE',0)>0:
    _set(brakes,'DATA','HANDBRAKE_TORQUE',round(mass*profile.handbrake))
  electronics = docs.get('electronics.ini')
  if electronics and electronics.get('TRACTION_CONTROL','PRESENT')=='1':
    _set(electronics,'TRACTION_CONTROL','ACTIVE',int(name!='Drift'))


def _changes(source,docs):
  changes,rows = {},[]
  for filename in FILES:
    if filename not in docs:
      continue
    doc = docs[filename]
    old = source[filename]
    if old is doc or old.text()==doc.text():
      continue
    changes[filename] = doc
    for entry in doc.entries:
      prior = old.get(entry.section,entry.key)
      if prior!=entry.value:
        rows.append((filename,entry.section,entry.key,prior,entry.value))
  return changes,rows


def apply_to_base(files,name):
  from .acdata import decode_text
  docs = {key: IniDoc(decode_text(files[key])[0]) for key in FILES if key in files}
  changes,_,notes = plan(docs,name,building=True)
  for key,doc in changes.items():
    files[key] = doc.text().encode('utf-8')
  return notes
