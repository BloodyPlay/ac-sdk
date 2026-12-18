"""Editable AC suspension hardpoints in their original local coordinates."""
import copy
import math
import re

from . import carphysics
from .vehicle_dynamics import compound,number


FIELDS = ('STATIC_CAMBER','TOE_OUT','ROD_LENGTH')


class Suspension:
  def __init__(self,docs):
    self.original = docs.get('suspensions.ini')
    if not self.original:
      raise ValueError('This car has no suspensions.ini.')
    self.axles = {ax:Axle(docs,ax) for ax in ('FRONT','REAR') if ax in self.original.sections}
    if not self.axles:
      raise ValueError('No FRONT or REAR section found in suspensions.ini.')

  def changes(self):
    for ax in self.axles.values():
      for key,value in ax.values.items():
        old = ax.start[key]
        if value==old:
          continue
        yield ax.location[key],key,old,value

  def document(self):
    doc = copy.deepcopy(self.original)
    def render(n):
      return f'{n:.7f}'.rstrip('0').rstrip('.') if n else '0'
    for section,key,old,value in self.changes():
      if isinstance(value,tuple):
        source = doc.get(section,key).split(',')
        value = ','.join(token if x==y else token.replace(token.strip(),render(y))
                         for token,x,y in zip(source,old,value))
      else:
        value = render(value)
      doc.set(section,key,value)
    return doc


class Axle:
  def __init__(self,docs,axle):
    doc = docs['suspensions.ini']
    self.name = axle
    self.kind = doc.get(axle,'TYPE','').strip().upper()
    self.solid = self.kind=='AXLE' and 'AXLE' in doc.sections
    self.track = max(.3,min(6,number(doc,axle,'TRACK',1.55)))
    self.values,self.location = {},{}
    self.points,self.links = [],[]
    self.issues = []
    def register(section,key,point=False):
      entries = [e for e in doc.section_entries(section) if e.key==key]
      if len(entries)!=1:
        self.issues.append(key)
        return
      try:
        if point:
          value = tuple(float(n) for n in entries[0].value.split(','))
          if len(value)!=3 or not all(abs(n)<10 for n in value):
            raise ValueError
          self.points.append(key)
        else:
          value = float(entries[0].value)
          if not math.isfinite(value) or abs(value)>100:
            raise ValueError
      except ValueError:
        self.issues.append(key)
        return
      self.values[key] = value
      self.location[key] = section
    for key in FIELDS:
      register(axle,key)
    section = 'AXLE' if self.solid else axle
    for e in doc.section_entries(section):
      if ((self.solid and re.fullmatch(r'J\d+_(?:CAR|AXLE)',e.key)) or
          (not self.solid and e.key.startswith(('WBCAR_','WBTYRE_','STRUT_')))):
        register(section,e.key,True)
    self.start = self.values.copy()
    def link(a,b,kind):
      if a in self.points and b in self.points:
        self.links.append((a,b,kind))
    if self.solid:
      for key in self.points:
        if key.endswith('_CAR'):
          link(key,key[:-3]+'AXLE','arm')
    else:
      for height in ('TOP','BOTTOM'):
        for end in ('FRONT','REAR'):
          link(f'WBCAR_{height}_{end}',f'WBTYRE_{height}','arm')
      link('STRUT_CAR','STRUT_TYRE','strut')
      link('WBCAR_STEER','WBTYRE_STEER','steer')
      link('WBTYRE_TOP','WBTYRE_BOTTOM','upright')
      link('WBTYRE_BOTTOM','WBTYRE_STEER','upright')
      for key in self.points:
        if key.startswith('WBCAR_') and key!='WBCAR_STEER':
          link(key,key.replace('WBCAR_','WBTYRE_'),'arm')
    tyres,car = docs.get('tyres.ini'),docs.get('car.ini')
    tyre = compound(tyres,axle)
    self.radius = number(tyres,tyre,'RADIUS',0)
    self.width = number(tyres,tyre,'WIDTH',0)
    self.estimated_tyre = not (.05<self.radius<=2 and .025<self.width<=1.5)
    if self.estimated_tyre:
      self.radius,self.width = .325,.23
    self.rim = min(self.radius*.94,max(.1,number(tyres,tyre,'RIM_RADIUS',self.radius*.7)))
    self.pickup = number(car,'RIDE',f'PICKUP_{axle}_HEIGHT')
    self.base = number(doc,axle,'BASEY')
    self.sag = None
    mass = number(car,'BASIC','TOTALMASS',0)
    front = number(doc,'BASIC','CG_LOCATION',0)
    spring = number(doc,axle,'SPRING_RATE',0)
    hub = number(doc,axle,'HUB_MASS',0)
    if 0<front<1 and spring>0 and mass>0:
      share = front if axle=='FRONT' else 1-front
      force = max(0,mass*share/2-hub)*9.81
      self.sag = carphysics.spring_sag(force,spring,number(doc,axle,'PROGRESSIVE_SPRING_RATE',0))

  @property
  def lift(self):
    return self.values.get('ROD_LENGTH',0)-self.start.get('ROD_LENGTH',0)

  def height(self):
    if None not in (self.base,self.pickup,self.sag) and not self.estimated_tyre:
      return self.radius-self.base+self.pickup-self.sag+self.values.get('ROD_LENGTH',0.)

  def toe(self):
    # TOE_OUT is a steering rod displacement, not an angle. Estimate the
    # displayed wheel angle from the arm's longitudinal leverage.
    steer = self.values.get('WBTYRE_STEER')
    joint = self.values.get('WBTYRE_BOTTOM')
    arm = abs(steer[2]-joint[2]) if steer and joint else .14
    return math.atan2(self.values.get('TOE_OUT',0),max(.04,arm))

  def wheel(self,xyz,side=1):
    """Wheel-local to preview frame. +X inboard, +Y up, +Z forwards."""
    x,y,z = xyz
    camber = math.radians(self.values.get('STATIC_CAMBER',0))
    toe = self.toe()
    x,y = x*math.cos(camber)-y*math.sin(camber),x*math.sin(camber)+y*math.cos(camber)
    x,z = x*math.cos(toe)-z*math.sin(toe),x*math.sin(toe)+z*math.cos(toe)
    return (side*(x-self.track/2) if self.solid else x,y,z)

  def pivot(self,key):
    x,y,z = self.values[key]
    attached = key.startswith('WBCAR_') or key.endswith('_CAR')
    return (-x if self.solid else x,y+self.lift if attached else y,z)

  def move(self,key,dx,dy,dz):
    x,y,z = self.values[key]
    self.values[key] = tuple(round(max(-9.99,min(9.99,n)),6)
                             for n in (x-dx if self.solid else x+dx,y+dy,z+dz))
