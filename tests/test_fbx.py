"""Set ASSIMP_FBX_DIR to assimp/test/models/FBX to run these comparisons.

Reference bounds in metres, generated with ufbx 0.0.5 on Assimp
e1380658ea0b47a549c8326d48ee86e3d07cf0c3. Each selected node has a
single material part. To regenerate, load with target_unit_meters=1.0,
target_axes=ufbx.axes_right_handed_y_up and transform each referenced
vertex by node.geometry_to_world before taking componentwise min/max.
"""

import os
from pathlib import Path

import numpy as np
import pytest

from acsdk import convert, fbx


# (mesh name, world minimum, world maximum), including repeated names.
BOUNDS = {
  'box.fbx': [
    ('root', [-0.226095756, -0.161864236, -0.06464634], [0.284461641, 0.244348377, 0.464660115]),
  ],
  'cubes_with_mirroring_and_pivot.fbx': [
    ('Cube2', [-0.06040239, -0.040017112, -0.060437596], [0.03959761, 0.059982888, 0.039562404]),
    ('Cube3', [-0.060671177, -0.040017112, 0.043902349], [0.039328823, 0.059982888, 0.143902349]),
    ('Cube1', [0.043621508, 0.059811769, 0.043938363], [0.143621508, 0.159811769, 0.143938363]),
    ('Cube1', [0.038049012, -0.145149701, 0.156666049], [0.148656429, -0.034542284, 0.267273466]),
  ],
  'global_settings.fbx': [
    ('Mball', [-20.348629355, -21.94933634, -19.447300245], [36.716994643, 35.116288473, 37.618324568]),
    ('Cube', [-5.000001788, -5.000000815, -5.000000974], [5.000002384, 5.000000815, 5.000002166]),
  ],
  'spider.fbx': [
    ('klZahn', [-66.724845886, 1.179924404, -3.032122073], [-51.757839203, 15.238695025, 10.029461099]),
    ('OK', [-51.647590637, -14.182096759, -29.430770997], [-0.419667989, 16.59859363, 9.430771705]),
    ('Bein3Li', [-30.154327393, -40.699819454, -106.691206667], [5.211228848, 29.827468812, -14.112476715]),
    ('Auge', [-62.614959717, 14.979936402, -6.500582476], [-58.743614197, 18.690861307, -1.853032094]),
    ('Kopf2', [-66.399986267, 2.333335597, -23.68968469], [-37.199985504, 26.333339411, -9.988882543]),
    ('Zahn', [-69.299873352, -11.885618177, -9.351894656], [-61.44757843, 13.340770656, -0.203000932]),
    ('Bein3Re', [-30.154327393, -40.699850749, -5.887527355], [5.211228848, 29.827456932, 86.691193845]),
    ('Bein4Re', [-17.97599411, -38.826728435, -7.12446121], [19.897117615, 28.023997962, 68.489953613]),
    ('Bein4Li', [-19.309326172, -38.826703169, -87.823309327], [18.563785553, 28.024009339, -12.208874739]),
    ('Brust', [-51.647590637, -14.32931803, -28.479760741], [-6.229438782, -2.983586398, 8.479758646]),
    ('klZahn2', [-66.724845886, 1.234475639, -28.696122922], [-51.757839203, 15.293242754, -15.634540487]),
    ('Bein2Li', [-44.449516296, -42.233810267, -95.434508339], [-32.53578186, 28.706239314, -16.449550865]),
    ('HLeib01', [-9.876476288, -16.444250141, -39.869688277], [57.936218262, 37.503955328, 16.869691606]),
    ('Kopf', [-66.399986267, 2.333335589, -9.944446184], [-37.199985504, 26.333339404, 3.756357133]),
    ('Zahn2', [-69.118041992, -11.976524891, -20.112154051], [-61.265766144, 13.249861278, -10.963253313]),
    ('Bein1Re', [-92.655235291, -40.559640627, -2.535743234], [-41.960121155, 28.706224651, 57.540753567]),
    ('Bein1Li', [-88.245727539, -40.699819847, -104.351729231], [-40.671478271, 29.827469316, -17.562561348]),
    ('Bein2Re', [-42.752685547, -40.036480817, -5.032196315], [-27.907712936, 28.393266745, 75.698045162]),
    ('Duplicate05', [-62.614959717, 14.713270739, -17.880295779], [-58.743614197, 18.424196992, -13.232745472]),
  ],
}


@pytest.mark.parametrize('filename', BOUNDS)
def test_world_bounds(filename):
  path = Path(os.getenv('ASSIMP_FBX_DIR', 'tests/data')) / filename
  if not path.is_file():
    pytest.skip(f'Set ASSIMP_FBX_DIR to the directory containing {filename}')
  model, _ = convert.scene_to_kn5(fbx.load(str(path)))
  remaining = BOUNDS[filename].copy()
  for mesh, world, node_path in model.meshes():
    points = mesh.vertices['pos'] @ world[:3, :3] + world[3, :3]
    actual = [points.min(axis=0), points.max(axis=0)]
    for i, (name, low, high) in enumerate(remaining):
      if name == mesh.name and np.allclose(actual, [low, high], rtol=1e-3, atol=1e-7):
        remaining.pop(i)
        break
    else:
      pytest.fail(f'Unexpected world bounds for {node_path}: {actual}')
  assert not remaining
