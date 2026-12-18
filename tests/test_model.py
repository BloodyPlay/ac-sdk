import numpy as np
import pytest

from acsdk import convert, kn5, project


@pytest.mark.parametrize('version', [5, 6])
def test_kn5_round_trip(model, version):
  model.version = version
  data = kn5.write(model)
  assert kn5.write(kn5.read(data)) == data


def test_project_round_trip(model):
  mesh = model.root.children[0]
  mesh.layer = 3
  mesh.visible = False
  original = kn5.write(model)
  settings = project.extract(model)
  model.materials = [kn5.Material('road')]
  mesh.layer = 0
  mesh.visible = True
  project.apply(model, settings)
  assert kn5.write(model) == original


def test_split_preserves_triangles():
  count = kn5.MAX_VERTICES + 3
  pos = np.arange(count * 3).reshape(count, 3)
  indices = np.r_[np.arange(kn5.MAX_VERTICES), 0, count-3, count-2, 1, 2, count-1]
  parts = convert.split_for_limit(pos, -pos, pos[:, :2], indices)
  assert len(parts) == 2
  for p, n, uv, idx in parts:
    assert idx.max() < len(p) <= kn5.MAX_VERTICES
    assert len(idx) % 3 == 0
    np.testing.assert_array_equal(n, -p)
    np.testing.assert_array_equal(uv, p[:, :2])
  np.testing.assert_array_equal(np.concatenate([p[ix] for p, _, _, ix in parts]),
                                pos[indices])


@pytest.mark.parametrize('degenerate', [False, True])
def test_tangents(degenerate):
  pos = np.eye(3)
  normals = np.full((3, 3), 1 / np.sqrt(3))
  uv = np.zeros((3, 2)) if degenerate else pos[:, :2]
  tangents = convert.compute_tangents(pos, normals, uv, np.arange(3))
  np.testing.assert_allclose(np.linalg.norm(tangents, axis=1), 1, atol=1e-6)
  np.testing.assert_allclose((normals * tangents).sum(axis=1), 0, atol=1e-6)


@pytest.mark.parametrize('version', [5, 6])
def test_short_empty_texture_slots(model, version):
  import struct
  model.version = version
  raw = kn5.write(model)
  start = 14 if version > 5 else 10
  end = start + 4 + 12 + len(model.textures[0].name) + len(model.textures[0].data)
  # Four slots: empty, normal, empty, empty. No texture metadata after a hole.
  sparse = (raw[:start] + struct.pack('<ii', 4, 0) + raw[start+4:end] +
            bytes(8) + raw[end:])
  parsed = kn5.read(sparse)
  assert parsed.textures == model.textures
  assert kn5.write(parsed) == sparse
  parsed.textures.append(kn5.Texture('extra.dds', b'abc'))
  assert kn5.read(kn5.write(parsed)).textures == parsed.textures
  with pytest.raises(kn5.KN5Error):
    kn5.read(sparse[:-1])


def test_inactive_texture_with_payload(model):
  model.textures[0].active = 0
  raw = kn5.write(model)
  assert kn5.read(raw).textures == model.textures
  assert kn5.write(kn5.read(raw)) == raw
