"""Editable controls for the INI values actually present in this car."""
from dataclasses import dataclass
import math

from . import physics_presets as presets, carphysics


@dataclass(frozen=True)
class Field:
  key: tuple
  group: str
  label: str
  hint: str
  unit: str
  low: float
  high: float
  step: float
  decimals: int
  scale: float
  limits: tuple
  original: float

  def normalize(self, shown):
    if not math.isfinite(shown):
      raise ValueError(f'Check {self.label}.')
    shown = min(self.high,max(self.low,shown))
    origin,step = self.limits
    if step:
      tick = round((shown-origin)/step)
      tick = min(math.floor((self.high-origin)/step+1e-8),
                 max(math.ceil((self.low-origin)/step-1e-8),tick))
      shown = origin+tick*step
    return round(shown/self.scale,7)


def number(docs, filename, section, key):
  if filename not in docs:
    return None
  try:
    return presets._number(docs[filename],section,key)
  except ValueError:
    return None


def fields(docs):
  result = {}
  def add(filename,section,key,group,label,hint,unit,low,high,step=1,decimals=0,
          scale=1,sections=(),factor=1):
    path = (filename,section,key)
    original = number(docs,*path)
    if original is None:
      return
    a,b,grid = presets.limits(docs.get('setup.ini'),sections,factor)
    if math.isfinite(a):
      low,high = max(a*scale,low),b*scale
    else:
      # Show unusual existing values without writing a clipped replacement.
      low,high = min(low,original*scale),max(high,original*scale)
    if unit=='%':
      low,high = max(0,low),min(100,high)
    if high<=low:
      return
    ticks = (0,0)
    if grid:
      ticks = (grid[0]*scale,grid[1]*scale)
      step = ticks[1]
      if math.ceil((low-ticks[0])/step-1e-8)>math.floor((high-ticks[0])/step+1e-8):
        return
    result[path] = Field(path,group,label,hint,unit,low,high,step,decimals,scale,ticks,original)

  minimum = 300
  front = number(docs,'suspensions.ini','BASIC','CG_LOCATION')
  if front and 0<front<1:
    for axle,share in [('FRONT',front),('REAR',1-front)]:
      hub = number(docs,'suspensions.ini',axle,'HUB_MASS') or 0
      minimum = max(minimum,math.floor(2*hub/share)+1)
  add('car.ini','BASIC','TOTALMASS','Car & steering','Total mass',
      'Presets recalculate spring and damping targets when mass changes.','kg',minimum,3500,5)
  add('car.ini','CONTROLS','STEER_LOCK','Car & steering','Steering lock',
      'Steering wheel rotation from centre to one stop.','°',90,900,5)
  add('car.ini','CONTROLS','STEER_RATIO','Car & steering','Steering ratio',
      'Lower ratios give a quicker steering response.','',3,28,.1,2)
  add('brakes.ini','DATA','FRONT_SHARE','Brakes','Front bias',
      'Share of braking force on the front axle.','%',20,90,.5,1,100,('FRONT_BIAS',),.01)
  add('brakes.ini','DATA','MAX_TORQUE','Brakes','Brake torque',
      'Maximum brake torque in brakes.ini.','N·m',100,10000,50)
  if (number(docs,'brakes.ini','DATA','HANDBRAKE_TORQUE') or 0)>0:
    add('brakes.ini','DATA','HANDBRAKE_TORQUE','Brakes','Handbrake',
        'Maximum handbrake torque.','N·m',0,6000,50)
  gearbox = docs.get('drivetrain.ini')
  drive = gearbox.get('TRACTION','TYPE','').strip().upper() if gearbox else ''
  if drive in ('RWD','FWD'):
    for key,label,hint in [('POWER','Power lock','Lock under acceleration.'),
                           ('COAST','Coast lock','Lock when lifting off the throttle.')]:
      add('drivetrain.ini','DIFFERENTIAL',key,'Differential',label,hint,
          '%',0,100,1,1,100,('DIFF_'+key,),.01)
    add('drivetrain.ini','DIFFERENTIAL','PRELOAD','Differential','Preload',
        'Initial locking torque.','N·m',0,400,5,sections=('DIFF_PRELOAD',))
  for section,label in [('ABS','ABS'),('TRACTION_CONTROL','Traction control')]:
    if number(docs,'electronics.ini',section,'PRESENT')==1:
      add('electronics.ini',section,'ACTIVE','Assists',label,
          'Default state for this car. The simulator may override it.','',0,1)
  for axle,corners in [('FRONT',('LF','RF')),('REAR',('LR','RR'))]:
    for key,label,top in [('SPRING_RATE','Spring rate',300),('DAMP_BUMP','Bump',18000),
                          ('DAMP_REBOUND','Rebound',24000),('DAMP_FAST_BUMP','Fast bump',12000),
                          ('DAMP_FAST_REBOUND','Fast rebound',16000)]:
      spring = key=='SPRING_RATE'
      hint = ('Stiffer springs reduce static compression.' if spring else
              ('Resistance to compression.' if 'BUMP' in key else 'Resistance to extension.'))
      add('suspensions.ini',axle,key,axle,label,hint,'N/mm' if spring else 'N·s/m',
          1 if spring else 0,top,1 if spring else 50,2 if spring else 0,
          .001 if spring else 1,tuple(key+'_'+c for c in corners),1000 if spring else 1)
    add('suspensions.ini','ARB',axle,axle,'Anti-roll bar','Resistance to body roll.',
        'N/mm',0,150,1,2,.001,('ARB_'+axle,))
    add('suspensions.ini',axle,'STATIC_CAMBER',axle,'Camber',
        'Negative angles tilt the wheel tops inwards.','°',-10,5,.1,2)
  idle = number(docs,'engine.ini','ENGINE_DATA','MINIMUM') or 0
  if (number(docs,'engine.ini','ENGINE_DATA','LIMITER') or 0)>idle:
    add('engine.ini','ENGINE_DATA','LIMITER','Gearing','Rev limiter',
        'Engine speed at the cut. The power curve is unchanged.','rpm',max(1000,idle+1),15000,100)
  add('drivetrain.ini','GEARS','FINAL','Gearing','Final drive',
      'A higher number shortens all forward gears.','',.5,8,.01,3)
  count = number(docs,'drivetrain.ini','GEARS','COUNT') or 0
  for i in range(1,min(16,int(count))+1):
    add('drivetrain.ini','GEARS',f'GEAR_{i}','Ratios',f'Gear {i}',
        'A higher ratio gives less speed per engine revolution.','',.1,8,.01,3)
  return result


def suspension_info(docs,axle):
  mass = number(docs,'car.ini','BASIC','TOTALMASS')
  share = number(docs,'suspensions.ini','BASIC','CG_LOCATION')
  hub = number(docs,'suspensions.ini',axle,'HUB_MASS') or 0
  rate = number(docs,'suspensions.ini',axle,'SPRING_RATE')
  progressive = number(docs,'suspensions.ini',axle,'PROGRESSIVE_SPRING_RATE') or 0
  if not (mass and share and rate and rate>0):
    return ''
  sprung = mass*(share if axle=='FRONT' else 1-share)/2-hub
  if sprung<=0:
    return ''
  sag = carphysics.spring_sag(sprung*9.81,rate,progressive)
  hz = math.sqrt(rate/sprung)/(2*math.pi)
  return f'{hz:.2f} Hz   ·   {sag*1000:.1f} mm sag'


def gear_speeds(docs):
  """Theoretical km/h at the limiter, ignoring slip and drag."""
  box = docs.get('drivetrain.ini')
  if not box:
    return {}
  axle = 'FRONT' if box.get('TRACTION','TYPE','').strip().upper()=='FWD' else 'REAR'
  radius = number(docs,'tyres.ini',axle,'RADIUS')
  rpm = number(docs,'engine.ini','ENGINE_DATA','LIMITER')
  final = number(docs,'drivetrain.ini','GEARS','FINAL')
  if not all(v and v>0 for v in (radius,rpm,final)):
    return {}
  speeds = {}
  count = number(docs,'drivetrain.ini','GEARS','COUNT') or 0
  for i in range(1,min(16,int(count))+1):
    key = 'drivetrain.ini','GEARS',f'GEAR_{i}'
    ratio = number(docs,*key)
    if ratio and ratio>0:
      speeds[key] = rpm*2*math.pi*radius*.06/(final*ratio)
  return speeds
