"""Power from the base engine torque curve, before boost and drivetrain losses."""
import copy
import math
import re
from pathlib import PureWindowsPath

from .acdata import LutDoc

PS = 2*math.pi / (60*735.49875)  # rpm * N m -> metric horsepower


def local_name(ref):
  if (not ref or PureWindowsPath(ref).name!=ref or any(c in ref for c in ':<>*?"|/\\')
      or ref.endswith((' ','.')) or re.match(r'(?i)^(con|prn|aux|nul|com[0-9]|lpt[0-9])\.',ref)):
    raise ValueError(f'Unsupported data file name: {ref}')
  return ref.lower()


def filename(engine):
  ref = engine.get('HEADER','POWER_CURVE','').strip()
  if ref.startswith('(') and ref.endswith(')'):
    return 'engine.ini'
  if not ref.lower().endswith('.lut'):
    raise ValueError('Check [HEADER] POWER_CURVE in engine.ini. Expected a local .lut or an inline curve.')
  return local_name(ref)


class Curve:
  def __init__(self,docs):
    engine = docs.get('engine.ini')
    if engine is None:
      raise ValueError('Missing engine.ini.')
    self.name = filename(engine)
    self.turbo = any(s.upper().startswith('TURBO_') for s in engine.sections)
    self.doc = docs.get(self.name)
    if self.doc is None:
      raise ValueError(f'Missing {self.name} referenced by engine.ini.')
    self.inline = self.name=='engine.ini'
    if self.inline:
      self.parts = engine.get('HEADER','POWER_CURVE').strip()[1:-1].split('|')
      raw = [pair.split('=') for pair in self.parts if pair.strip()]
    else:
      if not isinstance(self.doc,LutDoc):
        raise ValueError('Unsupported engine curve file.')
      raw = [(r.x,r.y) for r in self.doc.rows if not self.doc.lines[r.line].lstrip().startswith('#')]
      self.lines = [r.line for r in self.doc.rows if not self.doc.lines[r.line].lstrip().startswith('#')]
      if any(s.strip() and not s.lstrip().startswith(('#',';','//')) and '|' not in s
             for s in self.doc.lines):
        raise ValueError(f'Check the RPM and torque rows in {self.name}.')
    try:
      self.points = [(float(x),float(y)) for x,y in raw]
    except (TypeError,ValueError):
      raise ValueError(f'Invalid RPM or torque in {self.name}.') from None
    if (len(self.points)<2 or any(not abs(x)<=1e7 or not abs(y)<=1e8 for x,y in self.points)
        or any(a[0]>=b[0] for a,b in zip(self.points,self.points[1:]))):
      raise ValueError(f'Expected increasing RPM and finite torque in {self.name}.')

  def samples(self,limiter):
    """Include the limiter and interior peaks of RPM times linear torque."""
    end = min(limiter,self.points[-1][0]) if limiter>0 else self.points[-1][0]
    points = []
    for (x,y),(u,v) in zip(self.points,self.points[1:]):
      # Some stock LUTs begin with reverse-rotation rows. Keep their source
      # lines intact while measuring power only in the forward RPM range.
      if u<=0:
        continue
      if x>=end:
        break
      slope = (v-y)/(u-x)
      if x<0:
        x,y = 0.,y-slope*x
      stop = min(u,end)
      if not points:
        points.append((x,y))
      if slope<0:
        peak = (x-y/slope)/2
        if x<peak<stop:
          points.append((peak,y+slope*(peak-x)))
      points.append((stop,y+slope*(stop-x)))
    if not any(rpm*nm>0 for rpm,nm in points):
      raise ValueError('No positive engine power below the rev limiter.')
    return points

  def scaled(self,factor,engine):
    """Always start from the original values and keep coast torque untouched."""
    if not math.isfinite(factor) or not .1<=factor<=5:
      raise ValueError('Power must be between 10% and 500%.')
    doc = copy.deepcopy(engine if self.inline else self.doc)
    values = iter(self.points)
    def replace(token):
      rpm,nm = next(values)
      if rpm<0 or nm<=0 or factor==1:
        return token
      return token.replace(token.strip(),f'{nm*factor:.6f}'.rstrip('0').rstrip('.'),1)
    if self.inline:
      parts = [s.split('=')[0]+'='+replace(s.split('=')[1]) if s.strip() else s
               for s in self.parts]
      doc.set('HEADER','POWER_CURVE','('+'|'.join(parts)+')')
    else:
      for i in self.lines:
        left,tail = doc.lines[i].split('|',1)
        token = re.split(r';|//',tail,maxsplit=1)[0]
        doc.lines[i] = left+'|'+replace(token)+tail[len(token):]
      doc._parse()
    return doc
