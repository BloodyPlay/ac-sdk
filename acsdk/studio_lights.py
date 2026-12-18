"""Portable, editor-only point and spot light rigs for AC Native."""
from dataclasses import dataclass, asdict
import json
import math
import re

from .car_paint import rgb


LIMIT = 8


@dataclass
class Light:
  name: str
  position: tuple
  target: tuple
  kind: str = 'Point'
  colour: str = '#fff0d9'
  power: float = 2.
  reach: float = 6.
  size: float = .24
  cone: float = 55.
  enabled: bool = True

  def gpu(self):
    direction = [b-a for a,b in zip(self.position,self.target)]
    length = math.hypot(*direction)
    aim = [v/length for v in direction] if length>.0001 else [0,-1,0]
    return [*self.position,self.reach,*(c*self.power for c in rgb(self.colour)),self.size,
            *aim,math.cos(math.radians(.5*self.cone)) if self.kind=='Spot' else -1.]


def encode(lights):
  return json.dumps({'format':'AC SDK studio 1','lights':[asdict(l) for l in lights]},
                    indent=2,ensure_ascii=False,allow_nan=False).encode('utf-8')


def decode(data):
  doc = json.loads(data)
  if not isinstance(doc,dict) or doc.get('format')!='AC SDK studio 1':
    raise ValueError('Choose an AC SDK studio light rig.')
  rows = doc.get('lights')
  if not isinstance(rows,list) or len(rows)>LIMIT:
    raise ValueError('A rig can contain up to eight lights.')
  def number(x,lo,hi):
    if type(x) not in (int,float) or not lo<=x<=hi:
      raise ValueError(f'Light value outside {lo} to {hi}.')
    return float(x)
  def vector(x):
    if not isinstance(x,list) or len(x)!=3:
      raise ValueError('Expected three light coordinates.')
    return tuple(number(v,-1000,1000) for v in x)
  lights = []
  for row in rows:
    if not isinstance(row,dict) or not isinstance(row.get('name'),str):
      raise ValueError('Expected a named light.')
    if (row.get('kind') not in ('Point','Spot') or not isinstance(row.get('enabled'),bool)
        or not isinstance(row.get('colour'),str) or not re.fullmatch('#[0-9a-fA-F]{6}',row['colour'])):
      raise ValueError('Invalid light type, colour or switch.')
    lights.append(Light(row['name'][:40],vector(row.get('position')),vector(row.get('target')),
                        row['kind'],row['colour'],number(row.get('power'),0,50),
                        number(row.get('reach'),.1,50),number(row.get('size'),.01,3),
                        number(row.get('cone'),5,160),row['enabled']))
  return lights
