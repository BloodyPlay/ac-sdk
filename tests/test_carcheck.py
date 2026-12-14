import numpy as np

from acsdk import carcheck, convert, kn5


def _cyl(radius=0.33, width=0.25, seg=16):
  a = np.linspace(0, 2 * np.pi, seg, endpoint=False)
  ring = np.c_[np.zeros(seg), np.cos(a) * radius, np.sin(a) * radius]
  pos = np.r_[ring + [width / 2, 0, 0], ring - [width / 2, 0, 0]].astype(np.float32)
  idx = []
  for i in range(seg):
    j = (i + 1) % seg
    idx += [i, j, seg + i, j, seg + j, seg + i]
  nrm = pos / np.maximum(np.linalg.norm(pos, axis=1, keepdims=True), 1e-6)
  return pos, nrm, np.zeros((len(pos), 2), np.float32), np.array(idx, np.uint32)


def _dummy(name, pos, children=()):
  m = np.identity(4, np.float32)
  m[3, :3] = pos
  return kn5.Node(kn5.NODE, name, matrix=m, children=list(children))


def _car(offset_lf=(0, 0, 0), with_susp=True, with_steer=True):
  wheels = {'LF': (0.8, 0.33, 1.3), 'RF': (-0.8, 0.33, 1.3),
            'LR': (0.8, 0.33, -1.3), 'RR': (-0.8, 0.33, -1.3)}
  nodes = []
  for c, p in wheels.items():
    pos, n, uv, idx = _cyl()
    if c == 'LF':
      pos = pos + np.array(offset_lf, np.float32)
    mesh = convert.make_mesh_node(f'TYRE_{c}', pos, n, uv, idx, 0)
    nodes.append(_dummy(f'WHEEL_{c}', p, [mesh]))
    if with_susp:
      nodes.append(_dummy(f'SUSP_{c}', p))
  if with_steer:
    nodes.append(_dummy('STEER_HR', (0.35, 0.8, 0.3)))
  root = _dummy('car', (0, 0, 0), nodes)
  return kn5.KN5(root=root, materials=[kn5.Material('m')])


def test_complete_car():
  r = carcheck.analyze(_car())
  errors = [i for i in r.issues if i.level != 'info']
  assert errors == []
  assert abs(r.wheelbase - 2.6) < 1e-6
  assert abs(r.front_track - 1.6) < 1e-6
  d, w = carcheck.wheel_dimensions(r.slot('WHEEL_LF'))
  assert abs(d - 0.66) < 0.01 and abs(w - 0.25) < 1e-6


def test_missing_and_fix():
  model = _car(with_susp=False, with_steer=False)
  r = carcheck.analyze(model)
  missing = {i.target for i in r.issues if i.level == 'error'}
  assert missing == {'SUSP_LF', 'SUSP_RF', 'SUSP_LR', 'SUSP_RR', 'STEER_HR'}
  made = carcheck.create_missing_suspension(model)
  assert sorted(made) == ['SUSP_LF', 'SUSP_LR', 'SUSP_RF', 'SUSP_RR']
  r = carcheck.analyze(model)
  np.testing.assert_allclose(r.slot('SUSP_LF').position, [0.8, 0.33, 1.3],
                             atol=1e-6)
  # round trip through KN5
  r2 = carcheck.analyze(kn5.read(kn5.write(model)))
  assert r2.slot('SUSP_RR').found


def test_off_centre_and_recentre():
  model = _car(offset_lf=(0, 0.1, 0))
  r = carcheck.analyze(model)
  assert any(i.target == 'WHEEL_LF' and 'Centre node' in i.message for i in r.issues)
  before = r.slot('WHEEL_LF').bbox
  assert carcheck.recentre_dummy(model, 'WHEEL_LF')
  r = carcheck.analyze(model)
  s = r.slot('WHEEL_LF')
  np.testing.assert_allclose(s.position, s.center, atol=1e-5)
  np.testing.assert_allclose(s.bbox[0], before[0], atol=1e-5)
  assert not any(i.target == 'WHEEL_LF' and 'centre' in i.message
                 for i in r.issues)


def test_wrong_side_and_mesh_instead_of_dummy():
  model = _car()
  lf = next(n for n in model.root.children if n.name == 'WHEEL_LF')
  lf.matrix[3, 0] = -0.8
  r = carcheck.analyze(model)
  assert any(i.target == 'WHEEL_LF' and "car's left" in i.message
             for i in r.issues)
  # a mesh named STEER_HR instead of an empty
  model = _car(with_steer=False)
  pos, n, uv, idx = _cyl(0.18, 0.03)
  model.root.children.append(convert.make_mesh_node('STEER_HR', pos, n, uv,
                                                    idx, 0))
  r = carcheck.analyze(model)
  assert any(i.target == 'STEER_HR' and 'empty node' in i.message
             for i in r.issues)
  mesh = model.root.children[-1]
  carcheck.wrap_mesh_in_dummy(model, mesh, 'STEER_HR')
  r = carcheck.analyze(model)
  assert r.slot('STEER_HR').is_dummy
  assert r.slot('STEER_HR').meshes == [('STEER_HR_MESH', len(pos))]
