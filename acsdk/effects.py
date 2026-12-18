"""Local CSP preview and reversible file writes for car tools."""
import copy
import math
import os
import re
import tempfile
from datetime import datetime
from fnmatch import translate
from functools import lru_cache
from pathlib import Path

from .acdata import IniDoc

LIGHTS = {
  'Low beam': 'LIGHT', 'High beam (CSP)': 'EMISSIVE_HIGHBEAM', 'Rear lights': 'LIGHT', 'Brake': 'BRAKE',
  'Left indicator (CSP)': 'EMISSIVE_TURNSIGNAL_LEFT',
  'Right indicator (CSP)': 'EMISSIVE_TURNSIGNAL_RIGHT',
  'Reverse (CSP)': 'EMISSIVE_REVERSE',
}


@lru_cache(maxsize=1024)
def _patterns(pattern):
  # CSP uses ? as a wildcard matching zero or more characters.
  return tuple(re.compile(translate(p.strip().strip('"').replace('[','[[]').replace('?','*')),re.I)
               for p in pattern.split(','))


def _match(pattern,name):
  return any(p.fullmatch(name) for p in _patterns(pattern))


def overrides(model, text, controls=(), textures=None):
  """Direct numeric material overrides only. Never resolve external includes."""
  from . import csp_rules
  out, info = {}, []
  meshes = model.meshes()
  sections = list(csp_rules._sections(text))
  conditions = {name:(channel,0.,1.) for name,channel in csp_rules._INPUTS.items()}
  for section, props in sections:
    if not re.fullmatch(r'CONDITION(?:_[\w.]*)?',section,re.I):
      continue
    conditions.pop(props.get('NAME','').upper(),None)
    if props.get('ACTIVE','1').lower() in ('1','true','yes'):
      try:
        name, values = csp_rules._condition(props)
        conditions[name] = values
      except (KeyError,ValueError):
        pass
  for section, props in sections:
    if not section.upper().startswith(('SHADER_REPLACEMENT', 'MATERIAL_ADJUSTMENT')):
      if section.upper().startswith('INCLUDE'):
        info.append('External include skipped')
      continue
    if props.get('ACTIVE', '1').lower() not in ('1', 'true','yes','on'):
      continue
    if not (props.get('MATERIALS') or props.get('MESHES')):
      info.append(f'{section}: missing selector, skipped')
      continue
    amount = 1.
    if 'CONDITION' in props:
      cond = conditions.get(props['CONDITION'].upper())
      if not cond:
        info.append(f'{section}: unsupported condition, skipped')
        continue
      channel, off, on = cond
      amount = on if channel=='one' or channel in controls else off
    changes = {}
    for key, value in props.items():
      off = None
      if key.startswith('PROP_'):
        name, _, raw = value.partition(',')
      elif key.startswith('KEY_'):
        name, raw = value, props.get('VALUE_' + key[4:], '')
        off = props.get('VALUE_' + key[4:] + '_OFF')
      else:
        continue
      name = name.strip()
      try:
        vals = csp_rules._property(name,raw)
        if off is not None:
          off = csp_rules._property(name,off)
          if len(off)!=len(vals):
            raise ValueError
        if amount or off is not None:
          changes[name] = vals,off
      except ValueError:
        info.append(f'{section}: skipped {key}')
    resources = {}
    for key,value in props.items():
      if not amount or not re.fullmatch(r'RESOURCE_\d+',key):
        continue
      slot,_,inline = value.partition(',')
      file = props.get('RESOURCE_FILE_'+key[9:])
      color = props.get('RESOURCE_COLOR_'+key[9:])
      try:
        if not textures or sum(map(bool,(inline,file,color)))!=1:
          raise ValueError
        resources[slot.strip()] = textures.load(inline or file or color,bool(color))
      except (OSError,ValueError,RuntimeError,OverflowError):
        info.append(f'{section}: {key} unavailable in local preview')
    if not changes and not resources and not (amount and 'SHADER' in props):
      continue
    matched = 0
    for node, _, _ in meshes:
      if not 0 <= node.material < len(model.materials):
        continue
      base = model.materials[node.material]
      if not (_match(props.get('MATERIALS', '?'), base.name) and
              _match(props.get('MESHES', '?'), node.name)):
        continue
      key = id(node)
      if key not in out:
        out[key] = copy.deepcopy(base)
      mat = out[key]
      if amount and 'SHADER' in props:
        mat.shader = props['SHADER']
      for slot,resource in resources.items():
        mat.set_texture(slot,resource)
      for name,(vals,off) in changes.items():
        prop = mat.prop(name) or mat.set_prop(name,0.)
        attr = 'abcd'[len(vals)-1]
        if amount<1:
          original = getattr(prop,attr)
          base_values = off or ((original,) if len(vals)==1 else original)
          vals = tuple(a+(b-a)*amount for a,b in zip(base_values,vals))
        setattr(prop,attr,vals[0] if len(vals)==1 else vals)
      matched += 1
    info.append(f'{section}: {matched} mesh(es)')
  return out, info


def light_key(kind, section):
  if kind == 'Rear lights' and section.startswith('BRAKE_'):
    return 'OFF_COLOR'
  return 'COLOR'


def running_lights(doc):
  """All steady lights driven by the headlight switch, including shared brakes."""
  result = {}
  for sec in doc.sections:
    if not re.fullmatch(r'(LIGHT|BRAKE)_\d+', sec) or not light_active(doc, sec):
      continue
    name = doc.get(sec, 'NAME')
    key = light_key('Rear lights', sec)
    try:
      values = tuple(map(float, doc.get(sec, key, '').split(',')))
    except ValueError:
      continue
    if len(values) == 4:
      values = tuple(v * values[3] for v in values[:3])
    if name and len(values) == 3 and all(math.isfinite(x) for x in values) and any(values):
      result[name] = values
  return result


def light_active(doc, sec):
  return doc.get(sec, 'ACTIVE', '1').lower() not in ('0', 'false', 'off', 'no')


def light_section(doc, kind, mesh):
  if kind == 'Rear lights':
    for sec in doc.sections:
      if re.fullmatch(r'BRAKE_\d+', sec) and doc.get(sec, 'NAME') == mesh and light_active(doc, sec):
        return sec
  prefix = LIGHTS['Low beam' if kind == 'Headlight' else kind]
  for sec in doc.sections:
    if (re.fullmatch(prefix + r'_\d+', sec) and doc.get(sec, 'NAME') == mesh
        and light_active(doc, sec)):
      return sec
  n = 0
  while f'{prefix}_{n}' in doc.sections:
    n += 1
  return f'{prefix}_{n}'


def format_light_rgb(rgb):
  return ','.join(f'{v:.12g}' for v in rgb)


def set_light(text, kind, mesh, rgb):
  if not mesh.strip() or any(x in mesh for x in '\r\n;[],?*') or '//' in mesh:
    raise ValueError('This mesh name cannot be targeted literally in INI')
  doc = IniDoc(text)
  if kind == 'Headlight':
    kind = 'Low beam'
  sec = light_section(doc, kind, mesh)
  if kind == 'High beam (CSP)' and sec not in doc.sections:
    doc.set(sec, 'BIND_TO_HEADLIGHTS', 0)
    doc.set(sec, 'LOCATION', 'FRONT')
  if not LIGHTS[kind].startswith('EMISSIVE') and not doc.get('HEADER', 'VERSION'):
    doc.set('HEADER', 'VERSION', 2)
  doc.set(sec, 'NAME', mesh)
  doc.set(sec, light_key(kind, sec), format_light_rgb(rgb))
  if kind == 'Brake' and not doc.get(sec, 'OFF_COLOR'):
    doc.set(sec, 'OFF_COLOR', '0,0,0')
  return doc.text()


def decode(raw):
  if raw is None:
    return '', 'utf-8'
  for enc in ('utf-8-sig' if raw.startswith(b'\xef\xbb\xbf') else 'utf-8', 'cp1252', 'latin1'):
    try:
      return raw.decode(enc), enc
    except UnicodeDecodeError:
      continue


def read(path):
  return path.read_bytes() if path.exists() else None


def save(path, data, original):
  """Check for concurrent edits, then replace one file with a unique backup."""
  path = Path(path)
  if path.is_symlink() or read(path) != original:
    raise ValueError('File changed outside this window. Reopen it before saving.')
  path.parent.mkdir(parents=True, exist_ok=True)
  if original is not None:
    stamp = datetime.now().strftime('%Y%m%d_%H%M%S_%f')
    with path.with_name(path.name + '.' + stamp + '.bak').open('xb') as f:
      f.write(original)
  temp = tempfile.NamedTemporaryFile(dir=path.parent, delete=False)
  try:
    with temp:
      temp.write(data)
    os.replace(temp.name, path)
  finally:
    Path(temp.name).unlink(missing_ok=True)
