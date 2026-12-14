"""Builds a car's base data from another car, fitted to the model.

`build_base(model, car_dir, donor_dir)`:
  1. reads the donor's physics from its data/ folder, or decrypts its
     data.acd (key from the folder name; also tries the names of its .kn5
     files, since renamed mods keep the original key);
  2. writes everything into car_dir/data (the old folder is kept as
     data_backup_<time>);
  3. fits it to the model: WHEELBASE and TRACK from the WHEEL_ nodes, tyre
     RADIUS/WIDTH from the wheel meshes, GRAPHICS_OFFSET and rear BASEY so
     the physics wheels sit where the model's are, GRAPHICS_OFFSETS = 0,
     GRAPHICS_PITCH_ROTATION = 0, lods.ini → the model, names in car.ini;
  4. removes references to meshes the model does not have (lights,
     mirrors, blurred objects, animations, instruments);
  5. writes a box collider.kn5 + colliders.ini from the body size, copies
     driver_base_pos.knh and shadows from the donor, fixes ui_car.json.

`check_folder(car_dir)` lists what the game needs and is missing — the
crash that started this module was a car saved with an empty data folder
(AC exits in Car::Car when car.ini has no TOTALMASS).
"""

from __future__ import annotations

import datetime
import json
import os
import re
import shutil

import numpy as np

from . import acdfile, carcheck, carphysics, convert, kn5
from .acdata import IniDoc

# Files that must exist (with these keys) for AC to create the car
REQUIRED = {
  'car.ini': [('BASIC', 'TOTALMASS'), ('BASIC', 'INERTIA'),
              ('BASIC', 'GRAPHICS_OFFSET'), ('CONTROLS', 'STEER_LOCK'),
              ('CONTROLS', 'STEER_RATIO'), ('FUEL', 'MAX_FUEL')],
  'engine.ini': [('HEADER', 'POWER_CURVE'), ('ENGINE_DATA', 'LIMITER')],
  'drivetrain.ini': [('TRACTION', 'TYPE'), ('GEARS', 'COUNT')],
  'suspensions.ini': [('BASIC', 'WHEELBASE'), ('BASIC', 'CG_LOCATION'),
                      ('FRONT', 'TRACK'), ('REAR', 'TRACK'),
                      ('FRONT', 'BASEY'), ('REAR', 'BASEY')],
  'tyres.ini': [('FRONT', 'RADIUS'), ('REAR', 'RADIUS')],
  'brakes.ini': [('DATA', 'MAX_TORQUE')],
  'aero.ini': [],
  'lods.ini': [('LOD_0', 'FILE')],
}

# Sections that point at meshes/nodes of the donor's model
_MESH_SECTIONS = {
  'lights.ini': (r'(LIGHT|BRAKE)_(\d+)', ('NAME',)),
  'mirrors.ini': (r'(MIRROR)_(\d+)', ('NAME',)),
  'blurred_objects.ini': (r'(OBJECT)_(\d+)', ('NAME',)),
  # AC crashes in CarAvatar::initPhysics when a damage object is missing
  'damage.ini': (r'(VISUAL_OBJECT)_(\d+)', ('NAME',)),
}
# Files whose content is all about the donor's model: emptied
_RESET = ('animations.ini', 'extra_animations.ini', 'wing_animations.ini',
          'digital_instruments.ini', 'analog_instruments.ini',
          'proview_nodes.ini', 'suspension_graphics.ini')


class BaseError(Exception):
  pass


# ---------------------------------------------------------------------------
# Reading a donor
# ---------------------------------------------------------------------------

def _looks_valid(files):
  # A wrong key still gives text-like bytes; real car.ini has these headers
  # and no control characters.
  car = files.get('car.ini', b'')
  if not car or not any(h in car.upper() for h in (b'[BASIC]', b'[HEADER]')):
    return False
  bad = sum(1 for c in car if c < 32 and c not in (9, 10, 13))
  return bad <= len(car) // 200


def read_donor(donor_dir) -> tuple[dict, str]:
  """{file name: bytes} of the donor's data, and where it came from."""
  data = os.path.join(donor_dir, 'data')
  if os.path.isdir(data):
    out = {}
    for f in os.listdir(data):
      p = os.path.join(data, f)
      if os.path.isfile(p) and not f.lower().endswith('.bak'):
        with open(p, 'rb') as fp:
          out[f] = fp.read()
    if 'car.ini' in out:
      return out, 'data folder'
  acds = [f for f in os.listdir(donor_dir)
          if f.lower().startswith('data') and f.lower().endswith('.acd')]
  acds.sort(key=lambda f: f.lower() != 'data.acd')
  if not acds:
    raise BaseError('The donor car has neither a data folder nor data.acd.')
  with open(os.path.join(donor_dir, acds[0]), 'rb') as fp:
    raw = fp.read()
  names = [os.path.basename(os.path.normpath(donor_dir))]
  names += [os.path.splitext(f)[0] for f in os.listdir(donor_dir)
            if f.lower().endswith('.kn5') and not f.lower().startswith(
              ('collider', 'driver'))]
  for name in dict.fromkeys(n.lower() for n in names):
    try:
      files = acdfile.read_bytes(raw, acdfile.new_crypt_key(name))
    except (EOFError, ValueError, UnicodeDecodeError):
      continue
    if _looks_valid(files):
      return files, f'{acds[0]} (key "{name}")'
  raise BaseError(f'{acds[0]} could not be decrypted: it was packed for a '
                  'different folder name. Rename the donor folder to its '
                  'original name, or unpack it with Content Manager.')


# ---------------------------------------------------------------------------
# Fitting
# ---------------------------------------------------------------------------

def _doc(files, name):
  text = files.get(name)
  if text is None:
    return IniDoc('')
  for enc in ('utf-8-sig', 'cp1252', 'latin-1'):
    try:
      return IniDoc(text.decode(enc))
    except UnicodeDecodeError:
      continue
  return IniDoc(text.decode('latin-1', 'replace'))


def _f(v, default=0.0):
  try:
    return float(str(v).split(';')[0].split(',')[0])
  except (TypeError, ValueError):
    return default


def _fmt(v):
  return f'{v:.4f}'.rstrip('0').rstrip('.') if abs(v) >= 1e-9 else '0'


def model_geometry(model):
  """Wheel centres, tyre sizes and body box from the model."""
  report = carcheck.analyze(model)
  wheels = {}
  for c in carcheck.CORNERS:
    s = report.slot(f'WHEEL_{c}')
    if not s.found or s.position is None:
      raise BaseError(f'WHEEL_{c} is missing: the physics cannot be fitted '
                      'without the four wheel nodes (see Car structure).')
    dims = carcheck.wheel_dimensions(s)
    wheels[c] = (s.position.copy(), dims)
  # body box without the wheel subtrees
  wheel_meshes = set()
  for c in carcheck.CORNERS:
    s = report.slot(f'WHEEL_{c}')
    for m, _w in carcheck._subtree_meshes(s.node, np.identity(4)):
      wheel_meshes.add(id(m))
  lo = np.full(3, np.inf)
  hi = np.full(3, -np.inf)
  for n, w, _p in model.meshes():
    if id(n) in wheel_meshes or n.vertices is None or not len(n.vertices):
      continue
    p = n.vertices['pos'].astype(np.float64) @ w[:3, :3] + w[3, :3]
    lo = np.minimum(lo, p.min(axis=0))
    hi = np.maximum(hi, p.max(axis=0))
  if not np.all(np.isfinite(lo)):
    lo, hi = report.bounds
  return wheels, (lo, hi), carphysics.front_sign_of(report)


def fit(files, model, model_file, car_name, clean=False):
  """Edits the donor files in place to fit the model. Returns notes."""
  notes = []
  wheels, (blo, bhi), s = model_geometry(model)
  pos = {c: wheels[c][0] for c in wheels}
  fz = (pos['LF'][2] + pos['RF'][2]) / 2
  rz = (pos['LR'][2] + pos['RR'][2]) / 2
  wb = abs(fz - rz)
  tf = abs(pos['LF'][0] - pos['RF'][0])
  tr = abs(pos['LR'][0] - pos['RR'][0])

  susp = _doc(files, 'suspensions.ini')
  car = _doc(files, 'car.ini')
  tyres = _doc(files, 'tyres.ini')
  old = {k: susp.get(*k.split('/')) for k in
         ('BASIC/WHEELBASE', 'FRONT/TRACK', 'REAR/TRACK')}
  cgl = _f(susp.get('BASIC', 'CG_LOCATION'), 0.55)
  susp.set('BASIC', 'WHEELBASE', _fmt(wb))
  susp.set('FRONT', 'TRACK', _fmt(tf))
  susp.set('REAR', 'TRACK', _fmt(tr))
  for k in ('WHEEL_LF', 'WHEEL_RF', 'WHEEL_LR', 'WHEEL_RR',
            'SUSP_LF', 'SUSP_RF', 'SUSP_LR', 'SUSP_RR'):
    susp.set('GRAPHICS_OFFSETS', k, '0')
  notes.append(f'Wheelbase {old["BASIC/WHEELBASE"]} → {_fmt(wb)} m, track '
               f'{old["FRONT/TRACK"]}/{old["REAR/TRACK"]} → {_fmt(tf)}/'
               f'{_fmt(tr)} m (from the WHEEL_ nodes).')

  # Tyre sizes from the wheel meshes
  sizes = {}
  for axle, corners in (('FRONT', ('LF', 'RF')), ('REAR', ('LR', 'RR'))):
    dims = [wheels[c][1] for c in corners if wheels[c][1]]
    if not dims:
      continue
    r = float(np.mean([d[0] for d in dims])) / 2
    w = float(np.mean([d[1] for d in dims]))
    sizes[axle] = (r, w)
    for sec in tyres.sections:
      if sec == axle or re.fullmatch(rf'{axle}_\d+', sec):
        old_r = _f(tyres.get(sec, 'RADIUS'), r)
        tyres.set(sec, 'RADIUS', _fmt(r))
        if w > 0.05:
          tyres.set(sec, 'WIDTH', _fmt(w))
        rim = tyres.get(sec, 'RIM_RADIUS')
        if rim is not None and old_r > 0:
          tyres.set(sec, 'RIM_RADIUS', _fmt(_f(rim) * r / old_r))
    notes.append(f'{axle.title()} tyres: radius {_fmt(r)} m, width '
                 f'{_fmt(w)} m (from the wheel meshes).')

  # Height and position: CG so the physics wheels land on the model's.
  mass = _f(car.get('BASIC', 'TOTALMASS'), 0)
  sag = {}
  for axle in ('FRONT', 'REAR'):
    k = _f(susp.get(axle, 'SPRING_RATE'), 0)
    p = _f(susp.get(axle, 'PROGRESSIVE_SPRING_RATE'), 0)
    hub = _f(susp.get(axle, 'HUB_MASS'), 0)
    frac = cgl if axle == 'FRONT' else 1 - cgl
    load = max(0.0, mass * frac / 2 - hub) * 9.81
    x = 0.0
    if k > 0 and load > 0:
      x = (-k + (k * k + 4 * p * load) ** 0.5) / (2 * p) if p > 0 else load / k
    sag[axle] = x
  basey_f = _f(susp.get('FRONT', 'BASEY'), -0.1)
  fy = (pos['LF'][1] + pos['RF'][1]) / 2
  ry = (pos['LR'][1] + pos['RR'][1]) / 2
  cg_y = fy - (basey_f + sag['FRONT'])
  basey_r = ry - cg_y - sag['REAR']
  susp.set('REAR', 'BASEY', _fmt(basey_r))
  cg_z = fz - s * wb * (1 - cgl)
  cg_x = float(np.mean([p[0] for p in pos.values()]))
  offset = -np.array([cg_x, cg_y, cg_z])
  car.set('BASIC', 'GRAPHICS_OFFSET', ','.join(_fmt(v) for v in offset))
  car.set('BASIC', 'GRAPHICS_PITCH_ROTATION', '0')
  notes.append('GRAPHICS_OFFSET = ' + ', '.join(_fmt(v) for v in offset) +
               f'; rear BASEY {_fmt(basey_r)} so both axles sit on the model.')
  if s < 0:
    notes.append('The model faces -Z; AC cars usually face +Z. Check the '
                 'direction in the game.')
  car.set('INFO', 'SCREEN_NAME', car_name)
  car.set('INFO', 'SHORT_NAME', car_name[:12])
  if clean:
    _fit_clean(car, files, model, pos, (blo, bhi), s)

  # lods.ini: only our model
  lods = _doc(files, 'lods.ini')
  out = []
  if 'COCKPIT_HR' in lods.sections:
    out.append('[COCKPIT_HR]\nDISTANCE_SWITCH=' +
               (lods.get('COCKPIT_HR', 'DISTANCE_SWITCH') or '6') + '\n')
  out.append(f'[LOD_0]\nFILE={model_file}\nIN=0\nOUT=' +
             (lods.get('LOD_0', 'OUT') or '600') + '\n')
  files['lods.ini'] = '\n'.join(out).encode()

  for name, doc in (('suspensions.ini', susp), ('car.ini', car),
                    ('tyres.ini', tyres)):
    files[name] = doc.text().encode('utf-8')

  # References to the donor's meshes
  names = {n.name for n, _w, _p in model.root.walk()}
  for fname, (pattern, keys) in _MESH_SECTIONS.items():
    if fname in files:
      files[fname], dropped = _drop_missing(_doc(files, fname), pattern, keys,
                                            names)
      if dropped:
        notes.append(f'{fname}: removed {dropped} entr'
                     f'{"y" if dropped == 1 else "ies"} for meshes the model '
                     'does not have.')
  for fname in _RESET:
    if fname in files:
      files[fname] = b'[HEADER]\nVERSION=1\n'
  # Collision box: body footprint, from a little above the tyre contact
  # patch to the roof (a box reaching the ground would lift the car).
  ground = min(pos[c][1] - (wheels[c][1][0] / 2 if wheels[c][1] else 0.3)
               for c in pos)
  clo = blo.copy()
  chi = bhi.copy()
  clo[1] = max(blo[1], ground + 0.10)
  if chi[1] - clo[1] < 0.1:
    chi[1] = clo[1] + 0.3
  shadows = _doc(files, 'ambient_shadows.ini')
  if 'ambient_shadows.ini' in files:
    shadows.set('SETTINGS', 'WIDTH', _fmt((bhi[0] - blo[0]) / 2))
    shadows.set('SETTINGS', 'LENGTH', _fmt((bhi[2] - blo[2]) / 2))
    files['ambient_shadows.ini'] = shadows.text().encode('utf-8')
  return notes, sizes, (clo, chi), offset


def _fit_clean(car, files, model, pos, bounds, s):
  """Model-derived values the clean base needs beyond fit(): inertia from
  the body size, driver eyes and dash camera behind the steering wheel."""
  blo, bhi = bounds
  size = bhi - blo
  car.set('BASIC', 'INERTIA', ','.join(_fmt(v) for v in
                                       (size[0], size[1] * 0.95,
                                        size[2] * 0.88)))
  report = carcheck.analyze(model)
  steer = report.slot('STEER_HR')
  if steer and steer.found and steer.position is not None:
    eyes = steer.position + np.array([0, 0.28, -0.42 * s])
  else:
    x = (pos['LF'][0] + pos['LR'][0]) / 2 * 0.45
    eyes = np.array([x, blo[1] + size[1] * 0.80,
                     (blo[2] + bhi[2]) / 2 - 0.1 * s])
  e = ','.join(_fmt(v) for v in eyes)
  car.set('GRAPHICS', 'DRIVEREYES', e)
  front = bhi[2] if s > 0 else blo[2]
  car.set('GRAPHICS', 'BUMPER_CAMERA_POS',
          f'0,{_fmt(blo[1] + size[1] * 0.35)},{_fmt(front)}')
  car.set('GRAPHICS', 'BONNET_CAMERA_POS',
          f'0,{_fmt(bhi[1] - 0.25)},{_fmt(front * 0.35)}')
  files['dash_cam.ini'] = f'[DASH_CAM]\nPOS={e}\nEXP=25\n'.encode()


def prepare_export(model, *, car=False, fit=False):
  """Repair empty wheels before writing. Never mutate the caller on failure.

  Ordinary saves move WHEEL_/SUSP_ pivots that are away from the tyre centre
  to it (carcheck.pivot_plan); sideways offsets up to 20 mm are kept. Building a base
  requests full centring and validation, including the cockpit.
  """
  model, sampler_notes = convert.fill_neutral_samplers(model)
  model, notes = _prepare_wheels_for_export(model, car=car, fit=fit)
  return model, sampler_notes + notes


def _prepare_wheels_for_export(model, *, car=False, fit=False):
  from copy import deepcopy
  names = {f'WHEEL_{c}' for c in carcheck.CORNERS}
  if not (car or fit):
    found = {n.name for n, _, _ in model.root.walk() if n.name in names}
    if len(found) < 3:
      return model, []

  report = carcheck.analyze(model)
  notes = []
  if fit or any(not report.slot(name).meshes for name in names):
    model = deepcopy(model)
    notes = carcheck.prepare_wheels(model)
    report = carcheck.analyze(model)
  elif carcheck.pivot_plan(model, report):
    # Pivots away from the tyre centre put the tyres beside the physics
    # wheels in the game (carcheck.pivot_plan).
    model = deepcopy(model)
    notes = carcheck.centre_pivots_on_axes(model)
    report = carcheck.analyze(model)

  errors = [f'{issue.target}: {issue.message}' for issue in report.issues
            if issue.level == 'error' and (fit or issue.target in names)]
  if errors:
    raise BaseError('Fix the model in Car structure before saving:\n' +
                    '\n'.join(errors))
  for corner in carcheck.CORNERS:
    dims = carcheck.wheel_dimensions(report.slot('WHEEL_' + corner))
    if not dims or not all(np.isfinite(x) and x > 0 for x in dims):
      raise BaseError(f'WHEEL_{corner}: invalid tyre diameter or width.')
  if not all(x is not None and np.isfinite(x) and x > 0 for x in
             (report.wheelbase, report.front_track, report.rear_track)):
    raise BaseError('Check wheelbase and track in Car structure.')
  return model, notes


def model_problems(model):
  """Model structure errors that crash the game: [(level, text)]."""
  out = []
  for i in carcheck.analyze(model).issues:
    if i.level == 'error':
      out.append(('error', f'{i.target}: {i.message}' if i.target
                  else i.message))
  return out


def _drop_missing(doc, pattern, keys, names):
  """Removes [PREFIX_n] sections whose NAME is not in the model and
  renumbers the rest (AC stops at the first missing index)."""
  rx = re.compile(rf'^\[{pattern}\]\s*$')
  blocks = []        # (prefix, lines) or (None, lines)
  current = (None, [])
  for line in doc.lines:
    m = rx.match(line.strip())
    if m or re.match(r'^\s*\[', line):
      blocks.append(current)
      current = (m.group(1) if m else None, [line])
    else:
      current[1].append(line)
  blocks.append(current)
  out = []
  counters = {}
  dropped = 0
  for prefix, lines in blocks:
    if prefix is None:
      out += lines
      continue
    vals = {}
    for line in lines[1:]:
      if '=' in line:
        k, v = line.split('=', 1)
        vals[k.strip().upper()] = v.split(';')[0].strip()
    refs = [vals[k] for k in keys if k in vals]
    if refs and not all(r in names for r in refs):
      dropped += 1
      continue
    n = counters.get(prefix, 0)
    counters[prefix] = n + 1
    out.append(f'[{prefix}_{n}]')
    out += lines[1:]
  text = '\n'.join(out) + '\n'
  return text.encode('utf-8'), dropped


# ---------------------------------------------------------------------------
# Collider, shadows, UI
# ---------------------------------------------------------------------------

def collider_kn5(lo, hi) -> bytes:
  """A box collider model around the body, laid out like Kunos ones:
  NODE 'FBX: collision box.FBX' > NODE 'collision box' > mesh, shader GL,
  one quad per face with its own vertices, normals and UVs."""
  lo = np.asarray(lo, np.float64)
  hi = np.asarray(hi, np.float64)
  pos, nrm, uv, idx = [], [], [], []
  for axis in range(3):
    for sign in (-1, 1):
      n = np.zeros(3)
      n[axis] = sign
      u_ax, v_ax = [a for a in range(3) if a != axis]
      quad = []
      for du, dv in ((0, 0), (1, 0), (1, 1), (0, 1)):
        p = np.where(n > 0, hi, lo).astype(np.float64)
        p[u_ax] = (lo, hi)[du][u_ax]
        p[v_ax] = (lo, hi)[dv][v_ax]
        quad.append(p)
      # outward winding (AC/DirectX: clockwise when seen from outside)
      a, b, c = quad[0], quad[1], quad[2]
      if np.dot(np.cross(b - a, c - a), n) > 0:
        quad = quad[::-1]
      base = len(pos)
      for k, p in enumerate(quad):
        pos.append(p)
        nrm.append(n)
        uv.append(((0, 0), (1, 0), (1, 1), (0, 1))[k])
      idx += [base, base + 1, base + 2, base, base + 2, base + 3]
  mesh = convert.make_mesh_node('collision box',
                                np.array(pos, np.float32),
                                np.array(nrm, np.float32),
                                np.array(uv, np.float32),
                                np.array(idx, np.uint32), 0)
  inner = kn5.Node(kn5.NODE, 'collision box',
                   matrix=np.identity(4, np.float32), children=[mesh])
  root = kn5.Node(kn5.NODE, 'FBX: collision box.FBX',
                  matrix=np.identity(4, np.float32), children=[inner])
  mat = kn5.Material('collider')
  mat.shader = 'GL'
  model = kn5.KN5(version=5, root=root, materials=[mat])
  return kn5.write(model)


def colliders_ini(lo, hi, graphics_offset=(0, 0, 0)):
  """colliders.ini: like Kunos cars, a 10 cm plate under the floor
  (85% of the body's width and length), its bottom at the lowest point of
  the collision box. Coordinates are relative to the CG (model space +
  GRAPHICS_OFFSET); the key is CENTRE, AC ignores CENTER."""
  lo = np.asarray(lo, float)
  hi = np.asarray(hi, float)
  c = (lo + hi) / 2
  size = (hi - lo) * [0.85, 0, 0.85]
  size[1] = 0.10
  c[1] = lo[1] + 0.05
  c = c + np.asarray(graphics_offset, float)
  return ('[COLLIDER_0]\nCENTRE=' + ','.join(_fmt(v) for v in c) +
          '\nSIZE=' + ','.join(_fmt(v) for v in size) +
          '\nGROUND_ENABLE=1\n').encode()


def _shadow_png(path, size=(256, 512), soft=0.35):
  from PIL import Image, ImageDraw, ImageFilter
  im = Image.new('L', size, 0)
  d = ImageDraw.Draw(im)
  m = int(min(size) * 0.12)
  d.rounded_rectangle([m, m, size[0] - m, size[1] - m], radius=m * 2,
                      fill=255)
  im = im.filter(ImageFilter.GaussianBlur(int(min(size) * soft * 0.25)))
  rgba = Image.merge('RGBA', (Image.new('L', size, 0),) * 3 + (im,))
  rgba.save(path)


def fix_ui_car(path, name):
  try:
    with open(path, encoding='utf-8-sig') as fp:
      data = json.load(fp)
  except (OSError, ValueError):
    data = {}
  data.setdefault('name', name)
  if not data.get('name'):
    data['name'] = name
  for key, default in (('brand', ''), ('description', ''), ('tags', []),
                       ('class', 'street'), ('country', ''), ('author', ''),
                       ('version', '1.0'), ('url', ''), ('torqueCurve', []),
                       ('powerCurve', []), ('specs', {})):
    if data.get(key) is None:
      data[key] = default
  if not isinstance(data.get('year'), int):
    data['year'] = datetime.date.today().year
  for k in ('bhp', 'torque', 'weight', 'topspeed', 'acceleration', 'pwratio'):
    if data['specs'].get(k) is None:
      data['specs'][k] = ''
  os.makedirs(os.path.dirname(path), exist_ok=True)
  with open(path, 'w', encoding='utf-8') as fp:
    json.dump(data, fp, indent=2, ensure_ascii=False)


# ---------------------------------------------------------------------------
# Entry points
# ---------------------------------------------------------------------------

def build_base(model, car_dir, donor_dir=None, model_file=None,
               car_name=None, *, reference=None):
  """Rebuilds car_dir/data from the donor (None: the built-in clean base),
  fitted to the model.

  Returns a dict: source, notes, backup (path or None), copied files.
  """
  car_dir = os.path.normpath(car_dir)
  car_id = os.path.basename(car_dir)
  model_file = model_file or f'{car_id}.kn5'
  ui = os.path.join(car_dir, 'ui', 'ui_car.json')
  if not car_name:
    try:
      with open(ui, encoding='utf-8-sig') as fp:
        car_name = json.load(fp).get('name') or car_id
    except (OSError, ValueError):
      car_name = car_id
  if donor_dir:
    files, source = read_donor(donor_dir)
  elif reference is not None:
    files, _ = read_donor(reference)
    source = 'Universal clean base'
  else:
    from . import cleanbase
    files, source = cleanbase.files(), 'built-in clean base'
  problems = [m for lv, m in model_problems(model) if lv == 'error']
  if problems:
    raise BaseError('Fix the model first (Car structure):\n• ' +
                    '\n• '.join(problems))
  notes, sizes, (lo, hi), offset = fit(files, model, model_file, car_name,
                                       clean=not donor_dir)

  data = os.path.join(car_dir, 'data')
  backup = None
  if os.path.isdir(data) and os.listdir(data):
    stamp = datetime.datetime.now().strftime('%Y%m%d_%H%M%S')
    backup = os.path.join(car_dir, f'data_backup_{stamp}')
    shutil.move(data, backup)
  os.makedirs(data, exist_ok=True)
  for name, content in files.items():
    with open(os.path.join(data, name), 'wb') as fp:
      fp.write(content)
  with open(os.path.join(data, 'colliders.ini'), 'wb') as fp:
    fp.write(colliders_ini(lo, hi, offset))
  # data.acd beats the data folder in the game: move it out of the way
  acd = os.path.join(car_dir, 'data.acd')
  if os.path.isfile(acd):
    os.replace(acd, acd + '.disabled')
    notes.append('data.acd renamed to data.acd.disabled so the game reads '
                 'the data folder.')

  copied = []
  with open(os.path.join(car_dir, 'collider.kn5'), 'wb') as fp:
    fp.write(collider_kn5(lo, hi))
  copied.append('collider.kn5 (generated box)')
  for f in ('driver_base_pos.knh',) if donor_dir else ():
    src = os.path.join(donor_dir, f)
    dst = os.path.join(car_dir, f)
    if os.path.isfile(src) and not os.path.isfile(dst):
      shutil.copy2(src, dst)
      copied.append(f)
  anim_src = os.path.join(donor_dir or car_dir, 'animations')
  d3d = _doc(files, 'driver3d.ini')
  for e in d3d.entries:
    if e.value.lower().endswith('.ksanim'):
      src = os.path.join(anim_src, e.value)
      dst = os.path.join(car_dir, 'animations', e.value)
      if os.path.isfile(src) and not os.path.isfile(dst):
        os.makedirs(os.path.dirname(dst), exist_ok=True)
        shutil.copy2(src, dst)
        copied.append(f'animations/{e.value}')
  shadows = [('body_shadow.png', (256, 512))] + \
    [(f'tyre_{i}_shadow.png', (64, 128)) for i in range(4)]
  for f, size in shadows:
    dst = os.path.join(car_dir, f)
    if os.path.isfile(dst):
      continue
    src = os.path.join(donor_dir, f) if donor_dir else ''
    if src and os.path.isfile(src):
      shutil.copy2(src, dst)
      copied.append(f)
    else:
      _shadow_png(dst, size)
      copied.append(f'{f} (generated)')
  fix_ui_car(ui, car_name)
  return {'source': source, 'notes': notes, 'backup': backup,
          'copied': copied, 'tyres': sizes}


def check_folder(car_dir):
  """Problems that stop the game from loading the car: [(level, text)]."""
  out = []
  data = os.path.join(car_dir, 'data')
  if not os.path.isdir(data):
    if os.path.isfile(os.path.join(car_dir, 'data.acd')):
      return out
    return [('error', 'No data folder and no data.acd: the game cannot '
             'create this car. Use Car › Build car base.')]
  for fname, keys in REQUIRED.items():
    p = os.path.join(data, fname)
    if not os.path.isfile(p):
      out.append(('error', f'data/{fname} is missing.'))
      continue
    doc = IniDoc.load(p)
    for sec, key in keys:
      if doc.get(sec, key) is None:
        out.append(('error', f'data/{fname}: [{sec}] {key} is missing.'))
  lods = os.path.join(data, 'lods.ini')
  if os.path.isfile(lods):
    f = IniDoc.load(lods).get('LOD_0', 'FILE')
    if f and not os.path.isfile(os.path.join(car_dir, f)):
      out.append(('error', f'lods.ini points at {f}, which does not exist.'))
  if not os.path.isfile(os.path.join(car_dir, 'collider.kn5')):
    out.append(('warning', 'collider.kn5 is missing (CSP: "Failed to read '
                'collider").'))
  ui = os.path.join(car_dir, 'ui', 'ui_car.json')
  try:
    with open(ui, encoding='utf-8-sig') as fp:
      j = json.load(fp)
    if any(v is None for v in j.values()):
      out.append(('warning', 'ui/ui_car.json has empty (null) values; CSP '
                  'reports "type must be number, but is null".'))
  except (OSError, ValueError):
    out.append(('warning', 'ui/ui_car.json is missing or broken.'))
  return out


def missing_references(model, car_dir):
  """Entries in data/ that name nodes the model does not have, and
  animations whose .ksanim file is missing: [(level, text)]."""
  out = [(lv, '[model] ' + t) for lv, t in model_problems(model)]
  data = os.path.join(car_dir, 'data')
  if not os.path.isdir(data):
    return out
  names = {n.name for n, _w, _p in model.root.walk()}
  d3 = os.path.join(data, 'driver3d.ini')
  if os.path.isfile(d3):
    anim = IniDoc.load(d3).get('STEER_ANIMATION', 'NAME')
    anim = (anim or '').split(';')[0].strip()
    if anim and not os.path.isfile(os.path.join(car_dir, 'animations', anim)):
      out.append(('error', f'animations/{anim} is missing (driver3d.ini): '
                  'copy steer.ksanim from any car with a similar steering '
                  'wheel position.'))
  for fname, (pattern, keys) in _MESH_SECTIONS.items():
    p = os.path.join(data, fname)
    if not os.path.isfile(p):
      continue
    doc = IniDoc.load(p)
    rx = re.compile(pattern)
    for sec in doc.sections:
      if not rx.fullmatch(sec):
        continue
      for k in keys:
        v = (doc.get(sec, k) or '').split(';')[0].strip()
        if v and v not in names:
          level = 'error' if fname == 'damage.ini' else 'warning'
          out.append((level, f'data/{fname} [{sec}] {k}={v}: no such node in '
                      'the model' + (' (the game crashes)' if level == 'error'
                                     else '')))
  for fname in ('animations.ini', 'wing_animations.ini',
                'extra_animations.ini'):
    p = os.path.join(data, fname)
    if not os.path.isfile(p):
      continue
    doc = IniDoc.load(p)
    for sec in doc.sections:
      f = (doc.get(sec, 'FILE') or '').split(';')[0].strip()
      if f and not os.path.isfile(os.path.join(car_dir, 'animations', f)):
        out.append(('error', f'data/{fname} [{sec}]: animations/{f} is '
                    'missing'))
  p = os.path.join(data, 'colliders.ini')
  if os.path.isfile(p):
    doc = IniDoc.load(p)
    for sec in doc.sections:
      if sec.startswith('COLLIDER_') and doc.get(sec, 'CENTRE') is None:
        out.append(('error', f'data/colliders.ini [{sec}]: CENTRE is missing '
                    '(CENTER is not read by AC)'))
  return out

