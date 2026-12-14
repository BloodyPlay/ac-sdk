"""Checks the node structure a KN5 needs to work as an Assetto Corsa car.

AC drives a car through named dummy nodes (empties), not through meshes:

  WHEEL_LF/RF/LR/RR  tyre and rim are parented here; spins, steers, is
                     removed in pit stops
  SUSP_LF/RF/LR/RR   caliper / upright; steers with the wheel, does not spin
  STEER_HR           steering wheel (high-res cockpit)
  STEER_LR, COCKPIT_HR, COCKPIT_LR   common optional nodes

Axes: X is left/right (+X = left), Y up. Front/rear is detected from the
wheel names, not assumed from the sign of Z.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field

import numpy as np

from . import kn5

CORNERS = ('LF', 'RF', 'LR', 'RR')
CORNER_TITLES = {'LF': 'Left front', 'RF': 'Right front',
                 'LR': 'Left rear', 'RR': 'Right rear'}

# name -> (group, level if missing, description)
SLOTS = {}
for c in CORNERS:
  SLOTS[f'WHEEL_{c}'] = ('Wheels', 'error',
                         f'{CORNER_TITLES[c]} wheel: tyre and rim go here.')
for c in CORNERS:
  SLOTS[f'SUSP_{c}'] = ('Suspension', 'error',
                        f'{CORNER_TITLES[c]} upright/caliper: steers with '
                        'the wheel but does not spin.')
SLOTS['STEER_HR'] = ('Cockpit', 'error', 'Steering wheel (high detail).')
SLOTS['STEER_LR'] = ('Cockpit', 'info', 'Steering wheel (low detail), '
                     'optional.')
SLOTS['COCKPIT_HR'] = ('Cockpit', 'info', 'High-detail interior, optional; '
                       'switched by distance in lods.ini.')
SLOTS['COCKPIT_LR'] = ('Cockpit', 'info', 'Low-detail interior, optional.')

_CALIPER_WORDS = ('caliper', 'calliper', 'pinza', 'brake_cal')


@dataclass
class Issue:
  level: str      # 'error' | 'warning' | 'info'
  message: str
  target: str


@dataclass
class Slot:
  name: str
  group: str
  description: str
  missing_level: str
  node: kn5.Node | None = None
  is_dummy: bool = False          # a NODE (empty), as AC expects
  position: np.ndarray | None = None
  rotation_deg: float = 0.0       # deviation from no rotation
  meshes: list = field(default_factory=list)     # (name, vertices)
  bbox: tuple | None = None       # (min, max) of attached meshes, world
  parent: str = ''

  @property
  def found(self):
    return self.node is not None

  @property
  def size(self):
    if self.bbox is None:
      return None
    return self.bbox[1] - self.bbox[0]

  @property
  def center(self):
    if self.bbox is None:
      return None
    return (self.bbox[0] + self.bbox[1]) / 2


@dataclass
class CarReport:
  slots: dict
  issues: list
  bounds: tuple | None            # whole model (min, max), world
  wheelbase: float | None = None
  front_track: float | None = None
  rear_track: float | None = None

  def slot(self, name):
    return self.slots.get(name)


def _rotation_deviation(m3):
  """Angle (degrees) between a 3x3 matrix's rotation and identity."""
  scale = np.linalg.norm(m3, axis=1)
  scale[scale == 0] = 1
  r = m3 / scale[:, None]
  c = (np.trace(r) - 1) / 2
  return math.degrees(math.acos(max(-1.0, min(1.0, c))))


def _index(model):
  """name -> list of (node, world, path, parent_name)."""
  out = {}
  if model.root is None:
    return out

  def rec(node, parent_world, parent_name, path):
    world = parent_world
    if node.kind == kn5.NODE and node.matrix is not None:
      world = node.matrix.astype(np.float64) @ parent_world
    p = f'{path}/{node.name}' if path else node.name
    out.setdefault(node.name, []).append(
      (node, world if node.kind == kn5.NODE else parent_world, p, parent_name))
    for c in node.children:
      rec(c, world, node.name, p)
  rec(model.root, np.identity(4), '', '')
  return out


def _subtree_meshes(node, world):
  """Yields (mesh_node, world) for meshes under `node` (inclusive)."""
  def rec(n, w):
    nw = w
    if n.kind == kn5.NODE and n.matrix is not None and n is not node:
      nw = n.matrix.astype(np.float64) @ w
    if n.is_mesh:
      yield n, w if n is not node else world
    for c in n.children:
      yield from rec(c, nw)
  yield from rec(node, world)


def _mesh_bbox(items):
  lo = np.full(3, np.inf)
  hi = np.full(3, -np.inf)
  for mesh, w in items:
    if mesh.vertices is None or not len(mesh.vertices):
      continue
    p = mesh.vertices['pos'].astype(np.float64) @ w[:3, :3] + w[3, :3]
    lo = np.minimum(lo, p.min(axis=0))
    hi = np.maximum(hi, p.max(axis=0))
  if not np.all(np.isfinite(lo)):
    return None
  return lo, hi


def analyze(model: kn5.KN5) -> CarReport:
  index = _index(model)
  slots = {}
  issues = []
  for name, (group, level, desc) in SLOTS.items():
    s = Slot(name, group, desc, level)
    hits = index.get(name, [])
    dummies = [h for h in hits if h[0].kind == kn5.NODE]
    pick = dummies[0] if dummies else (hits[0] if hits else None)
    if pick:
      node, world, path, parent = pick
      s.node = node
      s.is_dummy = node.kind == kn5.NODE
      s.parent = parent
      s.position = world[3, :3].copy()
      if s.is_dummy:
        # Wheels spin around their node's X axis: only a tilt of that axis
        # matters (a 90° turn around X, common in Blender exports, is fine).
        x_axis = world[0, :3] / max(np.linalg.norm(world[0, :3]), 1e-9)
        s.rotation_deg = math.degrees(math.acos(
          max(-1.0, min(1.0, abs(float(x_axis[0]))))))
      meshes = list(_subtree_meshes(node, world))
      s.meshes = [(m.name, len(m.vertices) if m.vertices is not None else 0)
                  for m, _w in meshes]
      s.bbox = _mesh_bbox(meshes)
      if len(dummies) > 1:
        issues.append(Issue('warning', f'{len(dummies)} nodes are named '
                            f'{name}; AC uses only one.', name))
    slots[name] = s

  # Missing slots
  for name, s in slots.items():
    if not s.found:
      msg = 'Missing' if s.missing_level != 'info' else 'Not present'
      issues.append(Issue(s.missing_level, f'{msg}: {s.description}', name))
    elif not s.is_dummy:
      issues.append(Issue('error', f'{name} is a mesh, but AC needs an empty '
                          'node (dummy) with this name; put the mesh inside '
                          'it.', name))

  # Wheels
  wheels = {c: slots[f'WHEEL_{c}'] for c in CORNERS}
  for c, s in wheels.items():
    if not s.found or not s.is_dummy:
      continue
    if not s.meshes:
      issues.append(Issue('error', 'No tyre/rim meshes inside: the game '
                          'crashes loading the car (wheel radius 0). Move '
                          'the tyre and rim here ("Move wheel meshes here").',
                          s.name))
    if s.rotation_deg > 1.0:
      issues.append(Issue('warning', f'The wheel axis (the node\'s X axis) is '
                          f'tilted by {s.rotation_deg:.1f}° from the car\'s '
                          'X axis; the wheel will wobble when it spins.',
                          s.name))
    if s.bbox is not None and s.position is not None:
      off = s.center - s.position
      radial = float(np.hypot(off[1], off[2]))
      side = abs(float(off[0]))
      if radial > 0.02:
        issues.append(Issue(
          'warning', 'The node is {:.0f} mm off the wheel axis; the wheel '
          'will wobble when it spins. Use "Centre node on its meshes".'
          .format(radial * 1000), s.name))
      elif side > 0.02:
        issues.append(Issue(
          'warning', 'The node is {:.0f} mm to the side of its tyre; the '
          'physics wheel (the node) and the visible tyre will not line up. '
          'Use "Centre node on its meshes".'.format(side * 1000), s.name))
    for mname, _n in s.meshes:
      if any(w in mname.lower() for w in _CALIPER_WORDS):
        issues.append(Issue('warning', f'{mname!r} looks like a caliper; '
                            'calipers belong in SUSP_' + c + ' so they do '
                            'not spin.', s.name))
    side = 1 if c[0] == 'L' else -1
    if s.position is not None and abs(s.position[0]) > 0.05 and \
        np.sign(s.position[0]) != side:
      issues.append(Issue('warning', f'{CORNER_TITLES[c]} wheel is on the '
                          f'{"right" if side > 0 else "left"} side (X = '
                          f'{s.position[0]:+.3f}); in AC +X is the car\'s '
                          'left.', s.name))

  # Suspension near its wheel
  for c in CORNERS:
    w, su = wheels[c], slots[f'SUSP_{c}']
    if w.found and su.found and w.position is not None and \
        su.position is not None:
      d = float(np.linalg.norm(w.position - su.position))
      if d > 0.15:
        issues.append(Issue('warning', f'{d * 1000:.0f} mm away from '
                            f'WHEEL_{c}; it usually sits at the wheel centre.',
                            su.name))

  # Symmetry, wheelbase, track
  report = CarReport(slots, issues, None)
  pos = {c: wheels[c].position for c in CORNERS
         if wheels[c].found and wheels[c].position is not None}
  if 'LF' in pos and 'RF' in pos:
    report.front_track = abs(pos['LF'][0] - pos['RF'][0])
  if 'LR' in pos and 'RR' in pos:
    report.rear_track = abs(pos['LR'][0] - pos['RR'][0])
  fronts = [pos[c] for c in ('LF', 'RF') if c in pos]
  rears = [pos[c] for c in ('LR', 'RR') if c in pos]
  if fronts and rears:
    fz = np.mean([p[2] for p in fronts])
    rz = np.mean([p[2] for p in rears])
    report.wheelbase = abs(fz - rz)
  for a, b in (('LF', 'RF'), ('LR', 'RR')):
    if a in pos and b in pos:
      pa, pb = pos[a], pos[b]
      if abs(pa[0] + pb[0]) > 0.02 or abs(pa[1] - pb[1]) > 0.02 or \
          abs(pa[2] - pb[2]) > 0.02:
        issues.append(Issue('warning', f'WHEEL_{a} and WHEEL_{b} are not '
                            'mirror images of each other (X should be '
                            'opposite, Y and Z equal).', f'WHEEL_{a}'))
  for a, b in (('LF', 'RF'), ('LR', 'RR'), ('LF', 'LR')):
    sa, sb = wheels[a].size, wheels[b].size
    if sa is not None and sb is not None:
      da = max(sa[1], sa[2])
      db = max(sb[1], sb[2])
      if a[1] == b[1] and abs(da - db) > 0.01:
        issues.append(Issue('warning', f'WHEEL_{a} and WHEEL_{b} have '
                            f'different diameters ({da * 1000:.0f} vs '
                            f'{db * 1000:.0f} mm).', f'WHEEL_{a}'))
  allb = _mesh_bbox([(n, w) for n, w, _p in model.meshes()])
  report.bounds = allb
  if allb is not None:
    lo = allb[0][1]
    for c, s in wheels.items():
      if s.bbox is not None and s.bbox[0][1] - lo > 0.05:
        issues.append(Issue('info', f'Lowest point of this wheel is '
                            f'{(s.bbox[0][1] - lo) * 1000:.0f} mm above the '
                            'lowest point of the model.', s.name))
  order = {'error': 0, 'warning': 1, 'info': 2}
  issues.sort(key=lambda i: order.get(i.level, 3))
  return report


def wheel_dimensions(slot: Slot):
  """(diameter, width) in metres from the attached meshes, or None."""
  if slot.size is None:
    return None
  s = slot.size
  return float(max(s[1], s[2])), float(s[0])


# ---------------------------------------------------------------------------
# Fixes
# ---------------------------------------------------------------------------

def _car_root(model):
  """The node the wheel dummies live in (parent of WHEEL_LF or root)."""
  idx = _index(model)
  for c in CORNERS:
    for node, _w, _p, parent in idx.get(f'WHEEL_{c}', []):
      for n, _w2, _p2, _par in idx.get(parent, []):
        if n.kind == kn5.NODE:
          return n, _w2
  return model.root, np.identity(4)


def add_dummy(model, name, world_position, parent=None):
  """Adds an empty NODE named `name` at a world position."""
  if parent is None:
    parent, pworld = _car_root(model)
  else:
    pworld = np.identity(4)
    for n, w, _p in model.root.walk():
      if n is parent:
        pworld = w
  local = np.identity(4)
  # world = local @ parent_world  ->  local = world @ inv(parent_world)
  world = np.identity(4)
  world[3, :3] = world_position
  local = world @ np.linalg.inv(pworld)
  local[:3, :3] = np.identity(3)
  node = kn5.Node(kind=kn5.NODE, name=name, matrix=local.astype(np.float32))
  parent.children.append(node)
  return node


def create_missing_suspension(model) -> list:
  """Creates SUSP_xx dummies at the position of WHEEL_xx where missing."""
  report = analyze(model)
  made = []
  for c in CORNERS:
    w = report.slot(f'WHEEL_{c}')
    s = report.slot(f'SUSP_{c}')
    if w.found and w.position is not None and not s.found:
      add_dummy(model, f'SUSP_{c}', w.position)
      made.append(f'SUSP_{c}')
  return made


def wrap_mesh_in_dummy(model, mesh_node, name, pivot=None):
  """Replaces a mesh named like a slot with an empty node of that name
  containing the mesh (renamed <name>_MESH). The pivot defaults to the
  mesh's bounding-box centre so wheels spin around their centre."""
  holder = None
  world = np.identity(4)
  for n, w, _p in model.root.walk():
    if mesh_node in n.children:
      holder = n
    if n is mesh_node:
      world = w
  if holder is None:
    return None
  pos = mesh_node.vertices['pos'].astype(np.float64)
  if pivot is None:
    pivot = (pos.min(axis=0) + pos.max(axis=0)) / 2 if len(pos) else np.zeros(3)
  # mesh vertices are in holder space; move them to be relative to pivot
  dummy = kn5.Node(kind=kn5.NODE, name=name)
  m = np.identity(4)
  m[3, :3] = pivot
  dummy.matrix = m.astype(np.float32)
  v = mesh_node.vertices.copy()
  v['pos'] = (pos - pivot).astype(np.float32)
  mesh_node.vertices = v
  mesh_node.name = f'{name}_MESH'
  mesh_node.bounding_sphere = kn5.bounding_sphere(v['pos'])
  i = holder.children.index(mesh_node)
  holder.children[i] = dummy
  dummy.children.append(mesh_node)
  return dummy


def recentre_dummy(model, name, target=None):
  """Moves an empty to the centre of its meshes (or to `target`, a world
  position) without moving the meshes (compensates the children)."""
  report = analyze(model)
  s = report.slot(name)
  if not s or not s.found or not s.is_dummy:
    return False
  if target is None:
    if s.bbox is None:
      return False
    target = s.center
  delta_world = np.asarray(target, np.float64) - s.position
  node = s.node
  # world offset -> parent space offset (ignoring parent rotation scale)
  parent_world = np.identity(4)
  for n, w, _p in model.root.walk():
    if node in n.children:
      parent_world = w if n.kind == kn5.NODE else parent_world
  # convert to node-local direction to shift children back
  inv_rot = np.linalg.inv(node.matrix[:3, :3].astype(np.float64) @
                          parent_world[:3, :3])
  delta_local = delta_world @ inv_rot
  m = node.matrix.astype(np.float64)
  m[3, :3] += delta_world @ np.linalg.inv(parent_world[:3, :3])
  node.matrix = m.astype(np.float32)
  for c in node.children:
    if c.is_mesh and c.vertices is not None:
      v = c.vertices.copy()
      v['pos'] = (v['pos'] - delta_local).astype(np.float32)
      c.vertices = v
      c.bounding_sphere = kn5.bounding_sphere(v['pos'])
    elif c.kind == kn5.NODE and c.matrix is not None:
      cm = c.matrix.astype(np.float64)
      cm[3, :3] -= delta_local
      c.matrix = cm.astype(np.float32)
  return True


def _base_name(name):
  """'Plane.087' -> 'plane', 'por_wheellf.004' -> 'por_wheellf'."""
  import re
  n = re.sub(r'(\.\d+|_SUB\d+)+$', '', name).lower()
  return re.sub(r'(?<![a-z])(lf|rf|lr|rr)(?![a-z])|(?<=[a-z])(lf|rf|lr|rr)$',
                '', n)


_WHEEL_WORDS = ('tyre', 'tire', 'rim', 'wheel', 'michelin', 'pirelli',
                'spoke', 'lug', 'nut', 'disc', 'disk', 'rotor')


def wheel_mesh_candidates(model, corner):
  """Children of SUSP_<corner> that belong in WHEEL_<corner>: those whose
  base names match the mirrored wheel's contents, else tyre/rim words."""
  report = analyze(model)
  susp = report.slot(f'SUSP_{corner}')
  if not susp or not susp.found or not susp.node.children:
    return []
  mirror = {'LF': 'RF', 'RF': 'LF', 'LR': 'RR', 'RR': 'LR'}[corner]
  ref = report.slot(f'WHEEL_{mirror}')
  ref_names = set()
  if ref and ref.found:
    ref_names = {_base_name(c.name) for c in ref.node.children}
  other_susp = report.slot(f'SUSP_{mirror}')
  susp_names = set()
  if other_susp and other_susp.found:
    susp_names = {_base_name(c.name) for c in other_susp.node.children}
  out = [c for c in susp.node.children
         if _base_name(c.name) in ref_names and
         _base_name(c.name) not in susp_names]
  if not out:
    out = [c for c in susp.node.children
           if any(w in c.name.lower() for w in _WHEEL_WORDS)]
  return out


def move_wheel_meshes(model, corner, nodes=None):
  """Moves wheel meshes from SUSP_<corner> into WHEEL_<corner>, keeping
  their place in the world. Returns the names moved."""
  report = analyze(model)
  wheel = report.slot(f'WHEEL_{corner}')
  susp = report.slot(f'SUSP_{corner}')
  if not (wheel and wheel.found and wheel.is_dummy and susp and susp.found):
    return []
  nodes = wheel_mesh_candidates(model, corner) if nodes is None else nodes
  worlds = {}
  for n, w, _p in model.root.walk():
    if n is wheel.node or n is susp.node:
      worlds[id(n)] = w.astype(np.float64)
  from_w = worlds[id(susp.node)]
  to_w = worlds[id(wheel.node)]
  change = from_w @ np.linalg.inv(to_w)       # row vectors: p_new = p @ change
  moved = []
  for c in nodes:
    susp.node.children.remove(c)
    if c.kind == kn5.NODE and c.matrix is not None:
      c.matrix = (c.matrix.astype(np.float64) @ change).astype(np.float32)
    elif c.vertices is not None:
      v = c.vertices.copy()
      v['pos'] = (v['pos'].astype(np.float64) @ change[:3, :3] +
                  change[3, :3]).astype(np.float32)
      for k in ('normal', 'tangent'):
        if k in v.dtype.names:
          v[k] = (v[k].astype(np.float64) @ change[:3, :3]).astype(np.float32)
      c.vertices = v
      c.bounding_sphere = kn5.bounding_sphere(v['pos'])
    wheel.node.children.append(c)
    moved.append(c.name)
  return moved


AXIS_TOLERANCE = 0.005    # m: pivots further off the wheel axis are moved
SIDE_TOLERANCE = 0.02     # m: larger sideways pivot offsets are moved too
                          # (the same limit as the warning in analyze())


def pivot_plan(model, report=None):
  """Where Export KN5 moves the WHEEL_/SUSP_ pivots of a car whose wheels
  already hold their meshes: name -> new world position.

  The game puts each pivot at the physics wheel position, so a pivot away
  from its tyre centre puts the tyre beside the physics tyre (and off the
  axis it wobbles). WHEEL_ goes onto the tyre axis; sideways it moves only
  when off by more than SIDE_TOLERANCE, so a small intended offset stays.
  SUSP_ goes to the (new) WHEEL_ pivot, where the game puts it, by the
  same limits. Only the
  pivots move: the meshes stay where they are in the model."""
  report = report or analyze(model)
  plan = {}
  for c in CORNERS:
    w = report.slot(f'WHEEL_{c}')
    if not (w and w.found and w.is_dummy and w.position is not None and
            w.bbox is not None):
      continue
    centre = w.center
    wheel = w.position.copy()
    if np.hypot(*(centre[1:] - wheel[1:])) > AXIS_TOLERANCE:
      wheel[1:] = centre[1:]
    if abs(centre[0] - wheel[0]) > SIDE_TOLERANCE:
      wheel[0] = centre[0]
    if np.linalg.norm(wheel - w.position) > 1e-6:
      plan[w.name] = wheel
    s = report.slot(f'SUSP_{c}')
    if s and s.found and s.is_dummy and s.position is not None and (
        np.hypot(*(wheel[1:] - s.position[1:])) > AXIS_TOLERANCE or
        abs(wheel[0] - s.position[0]) > SIDE_TOLERANCE):
      plan[s.name] = wheel.copy()
  return plan


def centre_pivots_on_axes(model):
  """Applies pivot_plan(). Returns a list of what was done."""
  done = []
  for name, target in pivot_plan(model).items():
    before = analyze(model).slot(name).position
    if recentre_dummy(model, name, target):
      done.append('{}: pivot moved {:.0f} mm to the tyre centre'.format(
        name, float(np.linalg.norm(target - before)) * 1000))
  return done


def prepare_wheels(model):
  """One-click wheel fix: moves tyre/rim meshes that sit in SUSP_ into the
  empty WHEEL_, puts every WHEEL_ at the centre of its tyre, and SUSP_ at
  its wheel. Returns a list of what was done."""
  done = []
  for c in CORNERS:
    s = analyze(model).slot(f'WHEEL_{c}')
    if s and s.found and s.is_dummy and not s.meshes:
      moved = move_wheel_meshes(model, c)
      if moved:
        done.append(f'WHEEL_{c}: moved {len(moved)} mesh node(s) from SUSP_{c}')
  for c in CORNERS:
    s = analyze(model).slot(f'WHEEL_{c}')
    if s and s.found and s.is_dummy and s.bbox is not None and \
        np.linalg.norm(s.center - s.position) > 0.005:
      recentre_dummy(model, f'WHEEL_{c}')
      done.append(f'WHEEL_{c}: centred on its tyre')
  for c in CORNERS:
    r = analyze(model)
    w, su = r.slot(f'WHEEL_{c}'), r.slot(f'SUSP_{c}')
    if w.found and su.found and su.is_dummy and w.position is not None and \
        np.linalg.norm(su.position - w.position) > 0.005:
      recentre_dummy(model, f'SUSP_{c}', w.position)
      done.append(f'SUSP_{c}: moved to its wheel centre')
  return done

