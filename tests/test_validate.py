from io import BytesIO

import numpy as np
from PIL import Image
import pytest

from acsdk import kn5
from acsdk.validate import validate


def test_clean(model):
  assert validate(model) == []


@pytest.mark.parametrize('field,value,level,message', [
  ('vertices', np.empty(65536, kn5.VERTEX_DTYPE), 'error', '65535'),
  ('indices', np.array([0, 1, 3]), 'error', 'Vertex index'),
  ('indices', np.array([-1, 1, 2]), 'error', 'Vertex index'),
  ('material', 1, 'error', 'Material index'),
  ('material', -1, 'error', 'Material index'),
  ('indices', np.array([]), 'warning', 'no triangles'),
  ('name', 'dráha', 'warning', 'Non-ASCII'),
])
def test_mesh(model, field, value, level, message):
  setattr(model.root.children[0], field, value)
  issue, = validate(model)
  assert issue.level == level and message in issue.message


def test_missing_texture(model):
  model.textures.clear()
  issue, = validate(model)
  assert issue.level == 'error' and 'Road.DDS' in issue.message


@pytest.mark.parametrize('field,value,message', [
  ('name', 'silniční', 'Non-ASCII'),
  ('samplers', [], 'txDiffuse'),
  ('shader', 'unknown', 'Unknown shader'),
])
def test_material(model, field, value, message):
  setattr(model.materials[0], field, value)
  issue, = validate(model)
  assert issue.level == 'warning' and message in issue.message


def test_texture_name(model):
  model.textures[0].name = 'č.dds'
  model.materials[0].set_texture('txDiffuse', 'č.dds')
  issue, = validate(model)
  assert issue.level == 'warning' and 'Non-ASCII' in issue.message


@pytest.mark.parametrize('fmt,size', [('PNG', 4), ('DDS', 4096), ('DDS', 4097)])
def test_texture(model, fmt, size):
  data = BytesIO()
  Image.new('RGB', (2, size)).save(data, fmt)
  model.textures[0].data = data.getvalue()
  issues = validate(model)
  assert all(i.level == 'warning' for i in issues)
  assert any('not DDS' in i.message for i in issues) == (fmt != 'DDS')
  assert any('4096' in i.message for i in issues) == (size > 4096)


@pytest.mark.parametrize('profile,required', [
  ('car', {'WHEEL_LF', 'WHEEL_RF', 'WHEEL_LR', 'WHEEL_RR'}),
  ('track', {'AC_START_0', 'AC_PIT_0', 'AC_TIME_0_L', 'AC_TIME_0_R'}),
])
def test_required_nodes(model, profile, required):
  assert {i.target for i in validate(model, profile) if i.level == 'warning'} == required
  model.root.children.extend(kn5.Node(kn5.NODE, name) for name in required)
  assert all(i.level == 'info' for i in validate(model, profile))


def test_track_surfaces(model):
  model.root.name = '2GROUP'
  info, = [i for i in validate(model, 'track') if i.level == 'info']
  assert '1ROAD' in info.message and '2GROUP' not in info.message


def test_duplicate_names(model):
  mesh = model.root.children[0]
  # A NODE and a mesh with the same name are fine (ksEditor layout)
  model.root.name = mesh.name
  assert validate(model) == []
  # Two meshes with the same name are reported
  import copy
  model.root.children.append(copy.deepcopy(mesh))
  issue, = validate(model)
  assert issue.level == 'warning' and 'Duplicate' in issue.message
