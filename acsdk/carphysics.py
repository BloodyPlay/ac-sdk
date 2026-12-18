"""Where Assetto Corsa puts the wheels, computed from the car's data files.

In the game the wheel and suspension nodes are moved to the positions the
physics gives them; the 3D model only provides the meshes. This module
reproduces the static ("design") position, like Content Manager's "Align
using data":

  suspensions.ini [BASIC] WHEELBASE, CG_LOCATION (front weight fraction)
                  [FRONT]/[REAR] TRACK, BASEY (height of the wheel centre
                  relative to the CG: negative = below the CG)
                  [GRAPHICS_OFFSETS] WHEEL_xx / SUSP_xx  (x offset, + = left)
  car.ini         [BASIC] GRAPHICS_OFFSET  x,y,z offset of the 3D model from
                  the physics centre (CG)
  tyres.ini       [FRONT]/[REAR] (or _N for the default compound) RADIUS,
                  WIDTH

Static sag (`with_sag`, on by default): the car sitting on its springs moves
each wheel up by x from (sprung corner load) = k x + p x^2, with the load from
car.ini TOTALMASS, CG_LOCATION and HUB_MASS, k = SPRING_RATE and
p = PROGRESSIVE_SPRING_RATE. car.ini GRAPHICS_PITCH_ROTATION (degrees) tilts
the model about the CG. Checked on a real car against Content Manager's
"Align using data": within 2 mm. Not modelled: ROD_LENGTH, bump stops,
camber and toe. Positions are in model space: +X left,
+Y up; the front direction is taken from the model's own wheels.
"""

from __future__ import annotations

from dataclasses import dataclass, field

import numpy as np

from .cardata import data_ini

CORNERS = ('LF', 'RF', 'LR', 'RR')


def _num(v, default=None):
  if v is None:
    return default
  try:
    return float(str(v).split(';')[0].strip())
  except ValueError:
    return default


def _vec(v):
  try:
    parts = [float(x) for x in str(v).split(';')[0].split(',')]
    return np.array((parts + [0, 0, 0])[:3])
  except ValueError:
    return None


@dataclass
class PhysicsLayout:
  positions: dict = field(default_factory=dict)   # node name -> np.array(3)
  tyres: dict = field(default_factory=dict)       # 'front'/'rear' -> (r, w)
  cg: np.ndarray | None = None                    # model space
  values: dict = field(default_factory=dict)      # what was read
  missing: list = field(default_factory=list)     # 'file: SECTION/KEY'
  front_sign: int = 1

  @property
  def ok(self):
    return bool(self.positions)


def tyre_sizes(data_dir):
  return tyre_sizes_of(data_ini(data_dir, 'tyres.ini'))


def tyre_sizes_of(doc):
  if doc is None:
    return {}
  idx = int(_num(doc.get('COMPOUND_DEFAULT', 'INDEX'), 0) or 0)
  out = {}
  for axle, base in (('front', 'FRONT'), ('rear', 'REAR')):
    section = base if idx == 0 else f'{base}_{idx}'
    if section not in doc.sections:
      section = base
    r = _num(doc.get(section, 'RADIUS'))
    w = _num(doc.get(section, 'WIDTH'))
    if r:
      out[axle] = (r, w or 0.0)
  return out


def load_layout(data_dir, front_sign=1, with_sag=True) -> PhysicsLayout | None:
  """Physics wheel/suspension positions in model space, or None when the
  data folder has no suspensions.ini."""
  susp = data_ini(data_dir, 'suspensions.ini')
  if susp is None:
    return None
  return layout_from_docs(susp, data_ini(data_dir, 'car.ini'),
                          data_ini(data_dir, 'tyres.ini'),
                          front_sign, with_sag)


def spring_sag(load, rate, progressive):
  """Static wheel travel for a linear or progressive spring."""
  if rate <= 0 or load <= 0:
    return 0.
  if progressive > 0:
    return 2*load/(rate+(rate*rate+4*progressive*load)**.5)
  return load/rate


def layout_from_docs(susp, car, tyres=None, front_sign=1,
                     with_sag=True) -> PhysicsLayout | None:
  """load_layout() from IniDoc objects, e.g. values not saved yet."""
  if susp is None:
    return None
  lay = PhysicsLayout(front_sign=1 if front_sign >= 0 else -1)

  def need(doc, fname, section, key, default):
    v = _num(doc.get(section, key)) if doc else None
    if v is None:
      lay.missing.append(f'{fname}: [{section}] {key}')
      return default
    lay.values[f'{section}/{key}'] = v
    return v

  mass = _num(car.get('BASIC', 'TOTALMASS')) if car is not None else None
  wb = need(susp, 'suspensions.ini', 'BASIC', 'WHEELBASE', 2.6)
  cgl = need(susp, 'suspensions.ini', 'BASIC', 'CG_LOCATION', 0.5)
  axles = {}
  sag = {}
  for axle in ('FRONT', 'REAR'):
    axles[axle] = (need(susp, 'suspensions.ini', axle, 'TRACK', 1.5),
                   need(susp, 'suspensions.ini', axle, 'BASEY', 0.0))
    k = _num(susp.get(axle, 'SPRING_RATE'))
    p = _num(susp.get(axle, 'PROGRESSIVE_SPRING_RATE'), 0.0) or 0.0
    hub = _num(susp.get(axle, 'HUB_MASS'), 0.0) or 0.0
    frac = cgl if axle == 'FRONT' else 1 - cgl
    x = 0.0
    if mass and k and k > 0:
      load = max(0.0, mass * frac / 2 - hub) * 9.81
      x = spring_sag(load,k,p)
    sag[axle] = x
    lay.values[f'{axle}/SAG'] = x
  offset = np.zeros(3)
  if car is not None and car.get('BASIC', 'GRAPHICS_OFFSET') is not None:
    v = _vec(car.get('BASIC', 'GRAPHICS_OFFSET'))
    if v is not None:
      offset = v
      lay.values['BASIC/GRAPHICS_OFFSET'] = tuple(v)
  else:
    lay.missing.append('car.ini: [BASIC] GRAPHICS_OFFSET')

  pitch = _num(car.get('BASIC', 'GRAPHICS_PITCH_ROTATION'), 0.0) \
    if car is not None else 0.0
  lay.values['BASIC/GRAPHICS_PITCH_ROTATION'] = pitch or 0.0
  a = np.radians(-(pitch or 0.0))
  ca, sa = np.cos(a), np.sin(a)
  # The model sits at CG + GRAPHICS_OFFSET, so the CG is at -offset in
  # model space.
  cg = -offset
  lay.cg = cg
  s = lay.front_sign
  for c in CORNERS:
    axle = 'FRONT' if c[1] == 'F' else 'REAR'
    track, basey = axles[axle]
    z = (wb * (1 - cgl)) if c[1] == 'F' else -(wb * cgl)
    side = 1 if c[0] == 'L' else -1
    lift = sag[axle] if with_sag else 0.0
    # Relative to the CG, in the physics frame (z forward), then tilted by
    # the model's pitch rotation into model space.
    y_rel, z_rel = basey + lift, z
    y_m = y_rel * ca - z_rel * sa
    z_m = y_rel * sa + z_rel * ca
    centre = cg + np.array([side * track / 2, y_m, s * z_m])
    for kind in ('WHEEL', 'SUSP'):
      name = f'{kind}_{c}'
      gx = _num(susp.get('GRAPHICS_OFFSETS', name), 0.0)
      lay.positions[name] = centre + np.array([gx, 0.0, 0.0])
  lay.tyres = tyre_sizes_of(tyres)
  return lay


def front_sign_of(report) -> int:
  """+1 if the model's front wheels have larger Z than the rear ones."""
  def z(names):
    v = [report.slot(n).position[2] for n in names
         if report.slot(n).found and report.slot(n).position is not None]
    return np.mean(v) if v else None
  fz = z(['WHEEL_LF', 'WHEEL_RF'])
  rz = z(['WHEEL_LR', 'WHEEL_RR'])
  if fz is None or rz is None:
    return 1
  return 1 if fz >= rz else -1


def mesh_offsets(model, report, layout) -> dict:
  """id(mesh node) -> world offset that moves each WHEEL_/SUSP_ subtree
  from where the model has it to where the physics puts it, for the model
  as Export KN5 writes it (carbase.prepare_export):

  - a car with an empty WHEEL_ gets the full wheel repair: tyre meshes left
    in SUSP_ go with WHEEL_, WHEEL_ is centred on its tyre and SUSP_ on it;
  - otherwise pivots away from the tyre centre are moved to it, sideways
    offsets up to 20 mm are kept (carcheck.pivot_plan).

  The game moves the pivot to the physics position, so the tyre lands
  wherever it sits relative to that pivot."""
  from . import carcheck
  out = {}
  if layout is None or not layout.ok:
    return out
  worlds = {id(n): w for n, w, _p in model.root.walk()}

  def subtree(slot):
    world = worlds.get(id(slot.node))
    return [] if world is None else list(carcheck._subtree_meshes(slot.node, world))

  def usable(slot):
    return slot is not None and slot.found and slot.is_dummy and \
      slot.position is not None

  full = any(usable(report.slot(f'WHEEL_{c}')) and
             not report.slot(f'WHEEL_{c}').meshes for c in CORNERS)
  plan = {} if full else carcheck.pivot_plan(model, report)
  for c in CORNERS:
    wheel = report.slot(f'WHEEL_{c}')
    susp = report.slot(f'SUSP_{c}')
    wheel_ok, susp_ok = usable(wheel), usable(susp)
    wheel_meshes = subtree(wheel) if wheel_ok else []
    susp_meshes = subtree(susp) if susp_ok else []
    if full:
      if wheel_ok and not wheel_meshes and susp_ok:
        moving = {id(n) for n in carcheck.wheel_mesh_candidates(model, c)}
        sw = worlds.get(id(susp.node))
        moved = []
        for n in susp.node.children:
          if id(n) in moving:
            moved += list(carcheck._subtree_meshes(
              n, sw if n.is_mesh else worlds.get(id(n), sw)))
        ids = {id(m) for m, _w in moved}
        wheel_meshes = moved
        susp_meshes = [(m, w) for m, w in susp_meshes if id(m) not in ids]
      wheel_ref = None
      if wheel_ok:
        box = carcheck._mesh_bbox(wheel_meshes)
        wheel_ref = (box[0] + box[1]) / 2 if box is not None else wheel.position
      susp_ref = (wheel_ref if wheel_ref is not None else susp.position) \
        if susp_ok else None
    else:
      wheel_ref = plan.get(wheel.name, wheel.position) if wheel_ok else None
      susp_ref = plan.get(susp.name, susp.position) if susp_ok else None
    for slot_name, ref, meshes in ((f'SUSP_{c}', susp_ref, susp_meshes),
                                   (f'WHEEL_{c}', wheel_ref, wheel_meshes)):
      target = layout.positions.get(slot_name)
      if ref is None or target is None:
        continue
      delta = target - ref
      for mesh, _w in meshes:
        out[id(mesh)] = delta
  return out


def ghost_tyres(layout, segments=40):
  """Cylinders (axis X) for the physics tyres: list of (pos, nrm, idx)."""
  out = []
  if layout is None:
    return out
  for c in CORNERS:
    p = layout.positions.get(f'WHEEL_{c}')
    size = layout.tyres.get('front' if c[1] == 'F' else 'rear')
    if p is None or not size:
      continue
    r, w = size
    w = max(w, 0.05)
    a = np.linspace(0, 2 * np.pi, segments, endpoint=False)
    ring = np.c_[np.zeros(segments), np.cos(a) * r, np.sin(a) * r]
    nrm_ring = np.c_[np.zeros(segments), np.cos(a), np.sin(a)]
    pos = np.r_[ring + [w / 2, 0, 0], ring - [w / 2, 0, 0]] + p
    nrm = np.r_[nrm_ring, nrm_ring]
    idx = []
    for i in range(segments):
      j = (i + 1) % segments
      idx += [i, j, segments + i, j, segments + j, segments + i]
    out.append((pos.astype(np.float32), nrm.astype(np.float32),
                np.array(idx, np.uint32)))
  return out
