"""Car-specific virtual dynamometer and longitudinal road-load estimate.

The torque table is the source of truth. Boost, wheel output and acceleration
are estimates, not telemetry. All dynamics use SI units internally.
"""
from bisect import bisect_right
from dataclasses import dataclass
import math

from . import engine_power
from .acdata import LutDoc

G = 9.81
PS = engine_power.PS
RAD = math.tau/60


def number(doc,section,key,default=None):
  if doc:
    try:
      n = float(doc.get(section,key))
      if math.isfinite(n):
        return n
    except (TypeError,ValueError):
      pass
  return default


def compound(tyres,axle):
  idx = number(tyres,'COMPOUND_DEFAULT','INDEX',0)
  name = f'{axle}_{int(idx)}'
  return name if idx and tyres and name in tyres.sections else axle


def _interpolate(x,xs,ys):
  if x<=xs[0]:
    return ys[0]
  if x>=xs[-1]:
    return ys[-1]
  i = bisect_right(xs,x)
  return ys[i-1]+(ys[i]-ys[i-1])*(x-xs[i-1])/(xs[i]-xs[i-1])


def _lookup(docs,ref):
  try:
    ref = ref.strip()
    if ref.startswith('(') and ref.endswith(')'):
      raw = [pair.split('=') for pair in ref[1:-1].split('|') if pair.strip()]
    else:
      doc = docs.get(engine_power.local_name(ref))
      if not isinstance(doc,LutDoc):
        return None
      raw = [(r.x,r.y) for r in doc.rows]
    points = sorted((float(a),float(b)) for a,b in raw)
    if not points or any(not math.isfinite(a+b) for a,b in points):
      return None
    return tuple(zip(*points))
  except (TypeError,ValueError):
    return None


def drag_area(docs):
  """Static, straight-ahead wing drag at the configured angles, without active aero."""
  aero = docs.get('aero.ini')
  if not aero:
    return None
  result = 0.
  for wing in aero.sections:
    if not wing.startswith('WING_'):
      continue
    gain = number(aero,wing,'CD_GAIN',1.)
    if not gain:
      continue
    chord = number(aero,wing,'CHORD',0)
    span = number(aero,wing,'SPAN',0)
    table = _lookup(docs,aero.get(wing,'LUT_AOA_CD',''))
    if not table or min(chord,span)<=0:
      return None
    cd = _interpolate(number(aero,wing,'ANGLE',0),*table)
    result += chord*span*gain*cd
  return result if .05<result<12 else None


def _controllers(docs,section):
  """Static full-throttle requests. Some cars use a turbo pair for each gear."""
  doc = docs.get('ctrl_turbo'+section[6:]+'.ini')
  if not doc:
    return []
  controls = []
  for group in doc.sections:
    if not group.startswith('CONTROLLER_'):
      continue
    table = _lookup(docs,doc.get(group,'LUT',''))
    source = doc.get(group,'INPUT','').strip().upper()
    combine = doc.get(group,'COMBINATOR','ADD').strip().upper()
    if (not table or source not in ('RPMS','RPM','GEAR','GAS','THROTTLE')
        or combine not in ('ADD','MULT')):
      return None
    controls.append((source,combine,table,number(doc,group,'DOWN_LIMIT',-1e4),number(doc,group,'UP_LIMIT',1e4)))
  return controls


def _boost(turbo,rpm,gear):
  peak,gate,ref,gamma,controls = turbo
  if controls:
    gate = 0.
    for source,combine,table,lo,hi in controls:
      x = gear if source=='GEAR' else rpm if source in ('RPMS','RPM') else 1.
      value = _interpolate(x,*table)
      gate = min(hi,max(lo,gate+value if combine=='ADD' else gate*value))
    if gate<=0:
      return 0.
  return min(gate,peak*min(max(0,rpm)/ref,1)**gamma)


class Engine:
  def __init__(self,docs):
    self.curve = engine_power.Curve(docs)
    self.xs,self.ys = zip(*self.curve.points)
    doc = docs['engine.ini']
    self.limit = number(doc,'ENGINE_DATA','LIMITER',0) or self.xs[-1]
    self.idle = number(doc,'ENGINE_DATA','MINIMUM',min(900,self.limit*.3))
    if not 0<=self.idle<self.limit<=60000:
      raise ValueError('Check MINIMUM, LIMITER and the last RPM row in the engine curve.')
    self.samples = self.curve.samples(self.limit)
    self.inertia = max(.025,min(10,number(doc,'ENGINE_DATA','INERTIA',.2)))
    self.coast = max(0,number(doc,'COAST_REF','TORQUE',max(self.ys)*.2))
    self.coast_ref = max(1,number(doc,'COAST_REF','RPM',self.limit))
    self.turbos = []
    self.geared = False
    for section in doc.sections:
      if section.startswith('TURBO_') and section[6:].isdigit():
        boost = number(doc,section,'MAX_BOOST',0)
        gate = number(doc,section,'WASTEGATE',0)
        ref = number(doc,section,'REFERENCE_RPM',0)
        gamma = number(doc,section,'GAMMA',1)
        controls = _controllers(docs,section)
        if not (0<boost<=20 and ref>0) or controls is None:
          # Never assume that all gear-specific turbos run simultaneously.
          self.turbos.clear()
          self.geared = False
          break
        self.geared |= any(c[0]=='GEAR' for c in controls)
        self.turbos.append((boost,gate if gate>0 else boost,ref,max(.1,min(gamma,10)),controls))

  def torque(self,rpm,boost=True,gear=1):
    base = _interpolate(rpm,self.xs,self.ys)
    if boost and self.turbos and base>0:
      base *= 1+sum(_boost(t,rpm,gear) for t in self.turbos)
    return base

  def dyno(self,boost=True,factor=1,gear=1):
    """Include original breakpoints and analytic peak-power RPMs."""
    xs = {p[0] for p in self.samples}
    xs.update(self.samples[0][0]+i*(self.samples[-1][0]-self.samples[0][0])/320 for i in range(321))
    if boost and self.turbos:
      for peak,gate,ref,gamma,controls in self.turbos:
        for source,_,table,_,_ in controls:
          if source in ('RPMS','RPM'):
            xs.update(x for x in table[0] if self.samples[0][0]<x<self.samples[-1][0])
        x = ref*min(1,gate/peak)**(1/gamma)
        if self.samples[0][0]<x<self.samples[-1][0]:
          xs.add(x)
    result = []
    for rpm in sorted(xs):
      torque = self.torque(rpm,boost,gear)*factor
      result.append((rpm,torque,rpm*torque*PS))
    return result


@dataclass(frozen=True)
class Run:
  time100: float | None
  time200: float | None
  vmax: float
  trace: list

  @property
  def split(self):
    if self.time200 is not None and self.time100 is not None:
      return self.time200-self.time100


class Road:
  def __init__(self,docs,engine):
    self.engine = engine
    self.boost = bool(engine.turbos)
    car,box,tyres,susp = (docs.get(k+'.ini') for k in ('car','drivetrain','tyres','suspensions'))
    drive = box.get('TRACTION','TYPE','').strip().upper() if box else ''
    self.drive = 'AWD' if drive.startswith('AWD') else drive
    axle = 'FRONT' if self.drive=='FWD' else 'REAR'
    tyre = compound(tyres,axle)
    self.radius = number(tyres,tyre,'RADIUS',0)
    self.mass = number(car,'BASIC','TOTALMASS',0)
    self.final = number(box,'GEARS','FINAL',0)
    count = number(box,'GEARS','COUNT',0)
    if not 1<=count<=16 or int(count)!=count or not .1<self.final<=40:
      raise ValueError('Check COUNT and FINAL in drivetrain.ini.')
    self.ratios = [number(box,'GEARS',f'GEAR_{i}',0) for i in range(1,int(count)+1)]
    if any(not .01<=n<=40 for n in self.ratios):
      raise ValueError('Missing or invalid forward gear ratio in drivetrain.ini.')
    if not .05<self.radius<=2 or not 50<=self.mass<=50000:
      raise ValueError('Check TOTALMASS in car.ini and the driven tyre radius in tyres.ini.')
    if self.drive not in ('AWD','FWD','RWD'):
      raise ValueError('Check TRACTION / TYPE in drivetrain.ini.')
    self.mass += min(2000,max(0,number(car,'FUEL','FUEL',0)))*.745
    self.efficiency = .85 if self.drive=='AWD' else .90
    self.mu = number(tyres,tyre,'DX_REF') or number(tyres,tyre,'DX0',1.1)
    if not .1<=self.mu<=4:
      self.mu = 1.1
    self.cda = drag_area(docs)
    self.estimated_drag = self.cda is None
    self.cda = self.cda or .66
    self.rolling = min(.05,max(0,number(tyres,tyre,'ROLLING_RESISTANCE_0',12)/1000))
    self.shift = max(0,min(2,number(box,'GEARBOX','CHANGE_UP_TIME',200)/1000))
    self.down = max(0,min(2,number(box,'GEARBOX','CHANGE_DN_TIME',230)/1000))
    self.front = min(.95,max(.05,number(susp,'BASIC','CG_LOCATION',.50)))
    self.wheelbase = max(.8,number(susp,'BASIC','WHEELBASE',2.6))
    self.height = min(2.,max(.1,self.radius-number(susp,axle,'BASEY',-.17)))
    self.wheel_mass = 0
    for ax in ('FRONT','REAR'):
      section = compound(tyres,ax)
      radius = max(.05,number(tyres,section,'RADIUS',self.radius))
      self.wheel_mass += 2*min(100,max(0,number(tyres,section,'ANGULAR_INERTIA',1)))/radius**2
    self.launch = max(engine.idle,min(3500,engine.limit*.4))

  def rpm(self,v,gear):
    return v*self.ratios[gear-1]*self.final/(RAD*self.radius) if gear else 0

  def ceiling(self,gear):
    return self.engine.limit/self.rpm(1.,gear)

  def load(self,v):
    return .5*1.225*self.cda*v*v+self.mass*G*self.rolling

  def acceleration(self,v,gear,gas=1.,brake=0.):
    """Load transfer, rotating inertia, ideal launch clutch and a tyre grip cap."""
    drag = self.load(v)
    ratio = self.rpm(1.,gear)*RAD
    e = self.engine
    spin_mass = self.mass+self.wheel_mass
    if gear:
      rpm = self.rpm(v,gear)
      target = max(e.idle,self.launch*gas) if gear==1 else e.idle
      torque = e.torque(max(target,rpm),self.boost,gear)*gas
      if rpm>=target:
        spin_mass += e.inertia*ratio*ratio
        torque -= e.coast*rpm/e.coast_ref*(1-gas)
      force = torque*ratio*self.efficiency
    else:
      force = 0
    if self.drive=='RWD':
      share,transfer = 1-self.front,self.height/self.wheelbase
    elif self.drive=='FWD':
      share,transfer = self.front,-self.height/self.wheelbase
    else:
      share,transfer = 1.,0.
    grip = self.mu*self.mass*G
    cap = (grip*share-drag)/max(.2*self.mass,spin_mass-self.mu*self.mass*transfer)
    a = min((force-drag)/spin_mass,cap,grip/self.mass)
    return max(a-brake*self.mu*G,-self.mu*G-drag/self.mass)

  def upshift(self,v,gear):
    if gear==len(self.ratios) or self.rpm(v,gear+1)>self.engine.limit:
      return False
    if self.rpm(v,gear)>=self.engine.limit*.998 and self.acceleration(v,gear+1)>0:
      return True
    return (self.rpm(v,gear)>.62*self.engine.limit and
            self.acceleration(v,gear+1)>max(0,self.acceleration(v,gear))*1.005)

  def estimate(self):
    """Integrate a standing start with shifts. Refine terminal speed by force balance."""
    v,t,gear = 0.,0.,1
    trace = [(t,v,gear)]
    times = [None,None]
    dt = .025
    reached = 0.
    for i in range(7200):
      if self.upshift(v,gear):
        gear += 1
        v = max(0.,v-self.shift*self.load(v)/(self.mass+self.wheel_mass))
        t += self.shift
        trace.append((t,v*3.6,gear))
      a = self.acceleration(v,gear)
      if a<=.015 or v>=self.ceiling(gear):
        break
      end = min(self.ceiling(gear),v+a*dt)
      for index,target in enumerate((100/3.6,200/3.6)):
        if times[index] is None and v<target<=end:
          times[index] = t+(target-v)/a
      t += (end-v)/a
      v = end
      reached = max(v,reached)
      if i%4==0:
        trace.append((t,v*3.6,gear))
    # Inspect higher gears too. An overdrive may top out below the speed
    # attained in the previous gear, so retain the highest reachable speed.
    vmax = reached
    for g in range(gear,len(self.ratios)+1):
      lo,hi = vmax,self.ceiling(g)
      if hi<=lo or self.acceleration(lo,g)<=0:
        continue
      for step in range(1,81):
        test = vmax+(hi-vmax)*step/80
        if self.acceleration(test,g)<=0:
          hi = test
          break
        lo = test
      for _ in range(24):
        mid = (lo+hi)/2
        if self.acceleration(mid,g)>0:
          lo = mid
        else:
          hi = mid
      vmax = lo
    trace.append((t,v*3.6,gear))
    return Run(*times,vmax*3.6,trace)


class EngineTest:
  """A running engine in neutral or under the same load used by the road test."""
  def __init__(self,engine,road=None):
    self.engine,self.road = engine,road
    self.gear = 0
    self.speed = self.shift_left = self.cut = self.gas = self.elapsed = 0.
    self.rpm = engine.idle

  def shift_to(self,gear):
    if not self.road or not 0<=gear<=len(self.road.ratios):
      return False
    if self.shift_left>0 or self.road.rpm(self.speed,gear)>self.engine.limit:
      return False
    if self.gear and self.gear!=gear:
      self.shift_left = self.road.shift if gear>self.gear else self.road.down
    self.gear = gear
    return True

  def advance(self,dt,throttle,brake,automatic=False):
    dt = min(max(dt,0.),.25)
    while dt>0:
      step = min(dt,.01)
      self._tick(step,throttle,brake,automatic)
      dt -= step

  def _tick(self,dt,throttle,brake,automatic):
    road,e = self.road,self.engine
    self.elapsed += dt
    self.shift_left = max(0,self.shift_left-dt)
    self.cut = max(0,self.cut-dt)
    if road and automatic and self.gear and not self.shift_left:
      if throttle>.3 and road.upshift(self.speed,self.gear):
        self.shift_to(self.gear+1)
      elif self.gear>1 and self.rpm<max(e.idle*1.4,e.limit*.22):
        self.shift_to(self.gear-1)
    if self.rpm>=e.limit and throttle:
      self.cut = .055
    self.gas = 0. if self.cut or self.shift_left else throttle
    gear = 0 if self.shift_left else self.gear
    if road:
      self.speed = max(0.,self.speed+dt*road.acceleration(self.speed,gear,self.gas,brake))
    if gear:
      rpm = road.rpm(self.speed,gear)
      if gear==1:
        rpm = max(rpm,road.launch*self.gas)
      self.rpm += (rpm-self.rpm)*min(1.,dt*24)
      if rpm>=e.limit:
        self.rpm = e.limit
    else:
      torque = e.torque(self.rpm,False)*self.gas
      drag = max(12.,e.coast*self.rpm/e.coast_ref)*(1-self.gas)
      self.rpm += dt*(torque-drag)/e.inertia/RAD
    self.rpm = min(e.limit,max(e.idle,self.rpm))
