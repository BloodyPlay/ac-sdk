"""Static checks and switch colours for local AC/CSP mesh emissives."""
from collections import Counter, defaultdict
from dataclasses import dataclass
import math
import re

from . import effects
from .acdata import IniDoc

GROUPS = {'LIGHT': 'head', 'BRAKE': 'brake', 'REVERSE': 'reverse',
          'TURNSIGNAL_LEFT': 'left', 'TURNSIGNAL_RIGHT': 'right',
          'HIGHBEAM': 'high', 'EXTRA_A': 'extra'}
HEAD = 'FALLBACK_HEADLIGHTS_COLOR'
CABIN_DESCRIPTION = 'AC SDK cabin'
BRAKE = 'FALLBACK_BRAKES_COLOR'


def rgb(value):
  try:
    values = tuple(map(float, value.split(',')))
  except ValueError:
    return None
  if len(values) == 4:
    values = tuple(v * values[3] for v in values[:3])
  if len(values) == 3 and all(math.isfinite(x) and x >= 0 for x in values):
    return values


@dataclass
class Rule:
  section: str
  group: str
  selector: str
  fields: dict
  editable: bool

  def color(self, key='COLOR'):
    return rgb(self.fields.get(key, ''))

  def active_color(self, keys):
    on = (self.group in keys and
          (self.fields.get('ONLY_WITH_HEADLIGHTS') != '1' or 'head' in keys))
    brakes = self.color(BRAKE) if 'brake' in keys else None
    if on and self.color() is not None and (
        brakes is None or self.fields.get(BRAKE + '_HIGHER', '').lower() not in ('1', 'true')):
      return self.color()
    if brakes is not None:
      return brakes
    if 'head' in keys:
      beam = 'HIGH' if 'high' in keys else 'LOW'
      fallback = self.color('FALLBACK_' + beam + 'BEAM_COLOR') or self.color(HEAD)
      if fallback is not None:
        return fallback
    return self.color('FALLBACK_BASE_COLOR') or self.color('OFF_COLOR')


def rules(text, csp):
  # IniDoc merges identical headers. CSP allows repeated [EMISSIVE_...].
  parts = re.split(r'(?m)(?=^[ \t]*\[)', text)
  prefix = re.compile(r'^\s*\[\s*' + ('EMISSIVE' if csp else r'(?:LIGHT|BRAKE)_'), re.I)
  docs = [IniDoc(part) for part in parts if prefix.match(part)]
  counts = Counter(d.sections[0].upper() for d in docs if d.sections)
  for doc in docs:
    if not doc.sections:
      continue
    section = doc.sections[0]
    upper = section.upper()
    if not csp and not re.fullmatch(r'(LIGHT|BRAKE)_\d+', upper):
      continue
    fields = {e.key.upper(): e.value for e in doc.entries}
    active = fields.get('ACTIVE', '1').lower()
    if active in ('0', 'false', 'no', 'off'):
      continue
    selector = fields.get('NAME') or fields.get('MESHES')
    if not selector:
      continue
    kind = re.sub(r'_(\d+|\.\.\.)$', '', upper).removeprefix('EMISSIVE_')
    if kind == 'EMISSIVE':
      kind = fields.get('INPUT', fields.get('BIND_TO', '')).upper()
    editable = (counts[upper] == 1 and len(fields) == len(doc.entries)
                and active in ('1', 'true', 'yes', 'on') and 'CONDITION' not in fields
                and not ('NAME' in fields and 'MESHES' in fields)
                and not any(c in selector for c in '?*,$')
                and all(e.key == e.key.upper() for e in doc.entries))
    yield Rule(section, GROUPS.get(kind, kind), selector, fields, editable)


class Lamps(dict):
  """Per-switch palettes with the source rules retained for shared meshes."""

  def __init__(self, native, config, names):
    super().__init__((k, {}) for k in GROUPS.values())
    self.native = defaultdict(list)
    self.csp = defaultdict(list)
    self.cabin = set()
    self.issues = {}
    names = set(names)
    lookup = defaultdict(list)
    for name in names:
      lookup[name.casefold()].append(name)
    for rule in rules(native, False):
      name = rule.selector
      if name in names:
        self.native[name].append(rule)
        color = rule.color()
        if color and (rule.group == 'brake' or any(color)):
          self[rule.group][name] = color
        if rule.group == 'brake':
          running = rule.color('OFF_COLOR')
          if running and any(running):
            self['head'][name] = running
    for rule in rules(config, True):
      selector = rule.selector
      matches = ([n for n in names if effects._match(selector, n)]
                 if any(c in selector for c in ',?*') else lookup.get(selector.casefold(), []))
      if len(matches) > 1:
        rule.editable = False
      for name in matches:
        self.csp[name].append(rule)
        if rule.group=='head' and rule.fields.get('DESCRIPTION')==CABIN_DESCRIPTION:
          self.cabin.add(name)
        if rule.group in self and rule.color():
          self[rule.group][name] = rule.color()
        for key, group in [(HEAD, 'head'), (BRAKE, 'brake'),
                           ('FALLBACK_HIGHBEAM_COLOR', 'high'), ('FALLBACK_LOWBEAM_COLOR', 'head')]:
          if rule.color(key) is not None:
            self[group].setdefault(name, rule.color(key))
    for name in sorted(self.native.keys() | self.csp.keys()):
      problem = self.problem(name)
      if problem:
        self.issues[name] = problem

  def native_colors(self, name, include_black=False):
    out = {}
    for rule in self.native.get(name, ()):
      if rule.group == 'brake':
        out[BRAKE] = rule.color()
        out[HEAD] = rule.color('OFF_COLOR')
      else:
        out[HEAD] = rule.color()
    return {k: v for k, v in out.items() if v and (include_black or any(v))}

  def problem(self, name):
    ac, csp = self.native.get(name, ()), self.csp.get(name, ())
    sources = ' + '.join('[' + r.section + ']' for r in [*ac, *csp])
    if len(csp) > 1:
      return f'{sources} compete for one mesh. Keep one CSP function or split the meshes.'
    if len(ac) > 1:
      if len({r.group for r in ac}) > 1:
        return f'{sources} share a mesh. Use one BRAKE section with OFF_COLOR for running lights.'
      return f'{sources} assign the same function twice in lights.ini.'
    if not csp:
      return ''
    rule = csp[0]
    colors = self.native_colors(name)
    if ac and (rule.group == ac[0].group or (rule.group == 'head' and HEAD in colors)):
      return f'{sources} assign the same function twice. Check which should control the mesh.'
    if any('CONDITION' in r.fields or r.fields.get('ACTIVE', '1').lower()
           not in ('1', 'true', 'yes', 'on') for r in [*ac, *csp]):
      return f'{sources} use a condition. Check these rules in CSP.'
    if rule.color() is None:
      return f'Check COLOR in [{rule.section}]. It is missing or non-numeric.'
    missing = [k for k in colors if k not in rule.fields]
    if missing:
      return f'{sources} may go dark. Missing ' + ' and '.join(missing) + '.'
    invalid = [k for k in colors if rule.color(k) is None]
    if invalid:
      return f'{sources} use a non-numeric fallback. Check it in CSP.'
    return ''

  def changes(self, name, sync=False):
    """Offer only a single literal target. Never propagate one mesh's RGB to a group."""
    ac, csp = self.native.get(name, ()), self.csp.get(name, ())
    if len(ac) != 1 or len(csp) != 1 or not ac[0].editable or not csp[0].editable:
      return {}
    rule = csp[0]
    if rule.group not in ('left', 'right', 'reverse', 'high', 'extra'):
      return {}
    out = {}
    for k, color in self.native_colors(name, include_black=sync).items():
      if ((k not in rule.fields and any(color)) or
          (sync and rule.color(k) is not None and rule.color(k) != color)):
        out[k] = effects.format_light_rgb(color)
    return out

  def with_fallbacks(self, config, name, sync=False):
    changes = self.changes(name, sync)
    if not changes:
      return config
    doc = IniDoc(config)
    for key, value in changes.items():
      doc.set(self.csp[name][0].section, key, value)
    return doc.text()

  def resolve(self, keys, phase=True):
    keys = set(keys)
    if 'high' in keys:
      keys.add('head')
    if 'hazard' in keys:
      keys.update(('left', 'right'))
    if not phase:
      keys.difference_update(('left', 'right'))
    out = {}
    for key in ('head', 'high', 'extra', 'reverse', 'brake', 'left', 'right'):
      if key in keys:
        out.update(self[key])
    for name, assigned in self.csp.items():
      # There is no reliable winner for conflicting CSP writes. When all
      # known rules are idle and dark, don't show a masked native lamp.
      if any(r.group not in self for r in assigned):
        continue
      values = {r.active_color(keys) or (0, 0, 0) for r in assigned}
      if len(values) != 1:
        continue
      value = values.pop()
      if any(value) or name in self.cabin:
        out[name] = value
      elif name in out:
        del out[name]
    return out

  def summary(self, limit=5, selected=None):
    names = sorted(self.issues, key=lambda n: n != selected)
    rows = [f'{name} — {self.issues[name]}' for name in names]
    if len(rows) > limit:
      rows = rows[:limit] + [f'… and {len(rows) - limit} more. See Issues.']
    return '\n'.join(rows)
