"""CSP material preview. Resolve a bounded, declarative subset on private materials.

Never evaluate Lua, templates or expressions. Unsupported sections are skipped
as a unit. Includes and images must stay inside the local extension directory
or a known shared CSP directory. Mesh-specific variants never enter the KN5.
"""
from __future__ import annotations

import copy
from collections import Counter
from dataclasses import dataclass
from fnmatch import translate
import hashlib
from io import BytesIO
import math
from pathlib import Path
import re
import struct

from .acdata import decode_text
from .shaders import PRESETS

SUPPORTED = frozenset(PRESETS)
SHADER_KEY = ':shader'
MAX_BYTES = 1 << 20
_SECTION = re.compile(r'(SHADER_REPLACEMENT|MATERIAL_ADJUSTMENT)(_[\w.]*)?', re.I)
_NAME = re.compile(r'[A-Za-z_]\w{0,63}')
_INPUTS = {
  'LIGHTS':'head', 'HEADLIGHTS':'head', 'LOW_BEAM':'head', 'HIGH_BEAM':'high',
  'HIGHBEAM':'high', 'BRAKE':'brake', 'BRAKES':'brake', 'BRAKE_LIGHTS':'brake',
  'REVERSE':'reverse', 'REVERSE_LIGHTS':'reverse', 'TURN_LEFT':'left',
  'TURN_RIGHT':'right', 'TURN_SIGNAL_LEFT':'left', 'TURN_SIGNAL_RIGHT':'right',
  'HAZARD':'hazard', 'EXTRA_A':'extra', 'NIGHT':'night', 'DAY':'day', 'ONE':'one',
  'ZERO':'zero'
}
_INVALID = object()


def _sections(text):
  name, keys = None, {}
  for line in text.lstrip('\ufeff').splitlines():
    line = re.split(r';|//', line, maxsplit=1)[0].strip()
    if not line:
      continue
    if line.startswith('['):
      if name is not None:
        yield name, keys
      name, keys = (line[1:-1].strip() if line.endswith(']') else ''), {}
    elif name is None and line.partition('=')[0].strip().upper()=='INCLUDE':
      yield 'INCLUDE', {'INCLUDE#0':line.partition('=')[2].strip()}
    elif name is not None:
      key, eq, value = line.partition('=')
      key = key.strip().upper() if eq else '\0'
      if key in ('PROP_...', 'INCLUDE'):
        key += '#' + str(len(keys))
      keys[key] = value.strip()
  if name is not None:
    yield name, keys


def _floats(raw):
  values = tuple(float(x) for x in raw.split(','))
  if not 1 <= len(values) <= 4 or not all(math.isfinite(x) and abs(x) <= 1e15 for x in values):
    raise ValueError(raw)
  return values


def _patterns(raw):
  if raw is None:
    return ()
  out = []
  for token in raw.split(','):
    token = token.strip().strip('"').strip()
    if not token.strip('?') or len(token)>256 or re.search(r'[*!{}\[\]:\\$]', token):
      raise ValueError(token)
    # CSP '?' matches a substring of any length, including zero.
    out.append(re.compile(translate(token.replace('?', '*')), re.I))
  return out


def _matches(patterns, name):
  return not patterns or any(p.fullmatch(name) for p in patterns)


def _condition(keys):
  if set(keys) - {'NAME','INPUT','LUT','ACTIVE','DESCRIPTION'}:
    raise ValueError
  name = keys['NAME'].upper()
  channel = _INPUTS[keys['INPUT'].upper()]
  off, on = 0., 1.
  if 'LUT' in keys:
    lut = keys['LUT'].strip()
    if not (lut.startswith('(') and lut.endswith(')')):
      raise ValueError
    points = [_floats(item.replace('=', ',')) for item in lut[1:-1].split('|')]
    if len(points)<2 or any(len(p)!=2 for p in points) or any(
        p[0]>=q[0] for p,q in zip(points,points[1:])):
      raise ValueError
    def at(x):
      for (a,y), (b,z) in zip(points,points[1:]):
        if x<=b:
          return y+(z-y)*max(0,(x-a)/(b-a))
      return points[-1][1]
    off, on = at(0), at(1)
  if not _NAME.fullmatch(name) or not (0<=off<=1 and 0<=on<=1):
    raise ValueError
  return name, (channel,off,on)


def _property(name, raw):
  vals = _floats(raw)
  if name == 'ksEmissive':
    if len(vals)==4:
      return tuple(v*vals[3] for v in vals[:3])
    if len(vals)==1:
      return vals*3
  return vals


@dataclass
class Rule:
  materials: tuple
  meshes: tuple
  condition: tuple | None
  shader: str | None
  replace: bool
  props: list
  resources: dict


class Config:
  def __init__(self, car_folder=None, ac_dir=None):
    self.rules, self.images, self.conditions = [], {}, {}
    self.controls, self.visited = set(), set()
    self.skipped = self.size = self.image_size = 0
    if not car_folder:
      return
    self.local = Path(car_folder).resolve()
    self.shared = Path(ac_dir).resolve()/'extension' if ac_dir else None
    self._resources = {}
    sections = list(self._read('ext_config.ini', self.local/'extension', 0))
    for section, keys, base in sections:
      if re.fullmatch(r'CONDITION(?:_[\w.]*)?', section, re.I):
        name = keys.get('NAME','').upper()
        self.conditions[name] = _INVALID
        try:
          if keys.get('ACTIVE','1').lower() in ('1','true','yes'):
            name, cond = _condition(keys)
            self.conditions[name] = cond
        except (KeyError, ValueError):
          pass
    for section, keys, base in sections:
      kind = _SECTION.fullmatch(section)
      if not kind or keys.get('ACTIVE','1').lower() not in ('1','true','yes'):
        continue
      try:
        if len(self.rules)>=512:
          self.skipped += 1
          break
        rule = self._rule(kind[1].upper()=='SHADER_REPLACEMENT', keys, base)
      except (KeyError, ValueError, OSError, OverflowError, RuntimeError):
        self.skipped += 1
        continue
      self.rules.append(rule)
      if rule.condition:
        self.controls.add(rule.condition[0])

  def _path(self, raw, base, image=False):
    name = raw.strip().strip('\'"').replace('\\','/')
    if not name or ':' in name or '$' in name or '\0' in name or name.startswith('/') or '..' in name.split('/'):
      raise ValueError
    roots = [(base/name,self.local/'extension'), (self.local/'extension'/name,self.local/'extension')]
    if self.shared:
      common = self.shared/'config/cars/common'
      roots.extend([(base/name,common), (common.parent/name,common)])
      if image:
        roots.append((self.shared/name.lstrip('?'), self.shared/'textures'))
    for candidate, root in roots:
      if not candidate.is_relative_to(root):
        continue
      real = candidate.resolve()
      if real.is_relative_to(root) and real.is_file() and not candidate.is_symlink():
        return real
    raise ValueError

  def _read(self, name, base, depth):
    try:
      if depth>8 or len(self.visited)>=48 or self.skipped>=256:
        raise ValueError
      path = self._path(name, base)
      if path.suffix.lower()!='.ini' or path in self.visited:
        raise ValueError
      self.visited.add(path)
      with path.open('rb') as fp:
        data = fp.read(MAX_BYTES-self.size+1)
      if len(data)>MAX_BYTES-self.size:
        raise ValueError
      self.size += len(data)
      text = decode_text(data)[0]
    except (ValueError, OSError, RuntimeError):
      if depth:
        self.skipped += 1
      return
    for section, keys in _sections(text):
      group, sep, arg = section.partition(':')
      if group.strip().upper()!='INCLUDE':
        yield section, keys, path.parent
        continue
      if keys.get('ACTIVE','1').lower() not in ('1','true','yes'):
        continue
      if any(not (k.startswith('INCLUDE#') or k=='ACTIVE') for k in keys):
        self.skipped += 1
        continue
      files = [arg] if sep else [v for k,v in keys.items() if k.startswith('INCLUDE#')]
      for item in files:
        for child in item.split(','):
          yield from self._read(child, path.parent, depth+1)

  def _image(self, base, value, solid):
    key = (base,value,solid)
    if key in self._resources:
      return self._resources[key]
    if len(self._resources)>=128:
      raise ValueError
    if solid:
      from PIL import Image
      rgba = _floats(value)
      if len(rgba) not in (3,4):
        raise ValueError
      stream = BytesIO()
      Image.new('RGBA',(4,4),tuple(round(255*min(1,max(0,x))) for x in (*rgba,1)[:4])).save(stream,'DDS')
      data = stream.getvalue()
    else:
      path = self._path(value, base, True)
      if path.suffix.lower() not in ('.dds','.png','.jpg','.jpeg','.bmp','.tga'):
        raise ValueError
      limit = min(64<<20, (192<<20)-self.image_size)
      if not 0<path.stat().st_size<=limit:
        raise ValueError
      with path.open('rb') as fp:
        data = fp.read(limit+1)
      if not data or len(data)>limit:
        raise ValueError
      if data.startswith(b'DDS ') and len(data)>=128:
        size = struct.unpack_from('<II',data,12)
      else:
        from PIL import Image
        try:
          with Image.open(BytesIO(data)) as im:
            size = im.size
            im.verify()
        except Exception as exc:
          raise ValueError from exc
      if min(size)<1 or max(size)>8192:
        raise ValueError
    self.image_size += len(data)
    name = ':csp:' + hashlib.sha256(data).hexdigest()
    self.images[name] = data
    self._resources[key] = name
    return name

  def _rule(self, replace, keys, base):
    mats, meshes = _patterns(keys.get('MATERIALS')), _patterns(keys.get('MESHES'))
    if not (mats or meshes) or any('$' in k+v for k,v in keys.items()):
      raise ValueError
    cond = None
    if 'CONDITION' in keys:
      name = keys['CONDITION'].upper()
      cond = self.conditions.get(name, (_INPUTS.get(name),0.,1.))
      if cond is _INVALID or not cond[0]:
        raise ValueError
    shader = keys.get('SHADER')
    if shader is not None and (not replace or shader not in SUPPORTED):
      raise ValueError
    props, resources = [], {}
    consumed = {'ACTIVE','DESCRIPTION','MATERIALS','MESHES','CONDITION','SHADER'}
    for key, raw in keys.items():
      if replace and re.fullmatch(r'PROP_(?:\d+|\.\.\.#\d+)', key):
        name, _, raw = raw.partition(',')
        name = name.strip()
        if not _NAME.fullmatch(name):
          raise ValueError
        props.append((name,_property(name,raw),None))
      elif not replace and re.fullmatch(r'KEY_\d+',key):
        name, k = raw, 'VALUE_'+key[4:]
        if not _NAME.fullmatch(name):
          raise ValueError
        on = _property(name,keys[k])
        off = _property(name,keys[k+'_OFF']) if k+'_OFF' in keys else None
        if off and (not cond or len(off)!=len(on)):
          raise ValueError
        props.append((name,on,off))
        consumed.update((k,k+'_OFF'))
      elif replace and re.fullmatch(r'RESOURCE_\d+',key):
        slot, _, inline = raw.partition(',')
        slot = slot.strip()
        file, color = 'RESOURCE_FILE_'+key[9:], 'RESOURCE_COLOR_'+key[9:]
        if not re.fullmatch(r'tx\w+',slot) or sum([bool(inline),file in keys,color in keys])!=1:
          raise ValueError
        resources[slot] = self._image(base, inline or keys.get(file) or keys.get(color,''),color in keys)
        consumed.update((file,color))
      else:
        continue
      consumed.add(key)
    if set(keys)-consumed or not (shader or props or resources):
      raise ValueError
    return Rule(mats,meshes,cond,shader,replace,props,resources)

  def resolve(self, materials, nodes, controls=()):
    """Return preview materials, source IDs, per-mesh bindings and locked values."""
    mats = list(materials)
    sources = list(range(len(mats)))
    bindings = [idx for _,idx in nodes]
    locked = [set() for _ in mats]
    changed = set()
    for rule in self.rules:
      amount = 1.
      if rule.condition:
        channel, off, on = rule.condition
        amount = on if channel=='one' or channel in controls else off
        if amount==0 and not any(p[2] for p in rule.props):
          continue
      if rule.meshes:
        selected = {}
        for j,(name,_) in enumerate(nodes):
          i = bindings[j]
          if (not 0<=i<len(mats) or mats[i].shader not in SUPPORTED
              or not _matches(rule.meshes,name) or not _matches(rule.materials,mats[i].name)):
            continue
          selected.setdefault(i,[]).append(j)
        # A second rule for the same set of meshes can edit its private
        # variant in place. Each split now creates at most one per mesh.
        counts = Counter(bindings)
        targets = []
        for i, indices in selected.items():
          if i>=len(materials) and len(indices)==counts[i]:
            targets.append(i)
            continue
          variant = len(mats)
          mats.append(copy.deepcopy(mats[i]))
          sources.append(sources[i])
          locked.append(locked[i].copy())
          changed.add(variant)
          targets.append(variant)
          for j in indices:
            bindings[j] = variant
      else:
        targets = [i for i,m in enumerate(mats) if _matches(rule.materials,m.name)]
      for i in targets:
        if mats[i].shader not in SUPPORTED:
          continue
        if i not in changed:
          mats[i] = copy.deepcopy(mats[i])
          changed.add(i)
        m = mats[i]
        if rule.shader and amount and rule.shader!=m.shader:
          m.shader = rule.shader
          locked[i].add(SHADER_KEY)
        for slot, tex in rule.resources.items():
          if amount:
            m.set_texture(slot,tex)
            locked[i].add(slot)
        for prop, on, off in rule.props:
          if not amount and off is None:
            continue
          p = m.prop(prop)
          if p is None and not rule.replace and prop!='ksEmissive':
            continue
          p = p or m.set_prop(prop,0)
          attr = 'abcd'[len(on)-1]
          if amount<1:
            if off is None:
              orig = getattr(p,attr)
              off = (orig,) if len(on)==1 else orig
            on = tuple(a+(b-a)*amount for a,b in zip(off,on))
          setattr(p, attr, on[0] if len(on)==1 else on)
          locked[i].add(prop)
    return mats, sources, bindings, locked


def apply(model, car_folder):
  """Compatibility helper for callers that supply a private snapshot."""
  from .kn5 import Texture
  config = Config(car_folder)
  nodes = [n for n,_,_ in model.meshes()]
  mats, _, bindings, locked = config.resolve(model.materials,[(n.name,n.material) for n in nodes])
  model.materials[:] = mats
  for node, index in zip(nodes, bindings):
    node.material = index
  model.textures.extend(Texture(k,v) for k,v in config.images.items())
  return {(i,name) for i,keys in enumerate(locked) for name in keys}
