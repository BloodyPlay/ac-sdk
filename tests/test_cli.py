import numpy as np
import pytest

from acsdk import kn5, project
from acsdk.__main__ import main


@pytest.fixture
def source(tmp_path):
  path = tmp_path / 'triangle.fbx'
  path.write_text("""
Objects: {
  Geometry: 1, "Geometry::Triangle", "Mesh" {
    Vertices: *9 { a: 0,0,0, 1,0,0, 0,1,0 }
    PolygonVertexIndex: *3 { a: 0,1,-3 }
  }
  Model: 2, "Model::Triangle", "Mesh" {}
}
Connections: {
  C: "OO",1,2
  C: "OO",2,0
}
""")
  return str(path)


def test_convert_and_info(source, tmp_path, capsys):
  output = str(tmp_path / 'triangle.kn5')
  assert main(['convert', source, output, '--up', 'Z', '--scale', '2']) == 0
  mesh, _, _ = kn5.read(output).meshes()[0]
  np.testing.assert_allclose(np.ptp(mesh.vertices['pos'], axis=0), [2, 0, 2])
  for path in (source, output):
    assert main(['info', path]) == 0
    text = capsys.readouterr().out
    for part in ('Triangle', '3 vertices', 'Materials', 'Textures'):
      assert part in text


def test_settings(source, tmp_path):
  output = str(tmp_path / 'out.kn5')
  assert main(['convert', source, output]) == 0
  model = kn5.read(output)
  mesh = model.meshes()[0][0]
  mesh.layer = 2
  project.save(project.settings_path(source), model)
  assert main(['convert', source, output]) == 0
  assert kn5.read(output).meshes()[0][0].layer == 2
  explicit = str(tmp_path / 'other.json')
  mesh.layer = 3
  project.save(explicit, model)
  assert main(['convert', source, output, '--settings', explicit]) == 0
  assert kn5.read(output).meshes()[0][0].layer == 3
  assert main(['convert', source, output, '--settings', explicit + '.missing']) == 1


def test_validate_exit_status(model, tmp_path, capsys):
  path = str(tmp_path / 'test.kn5')
  kn5.write(model, path)
  assert main(['validate', path]) == 0
  assert main(['validate', path, '--profile', 'car']) == 0
  assert 'WHEEL_LF' in capsys.readouterr().err
  model.textures.clear()
  kn5.write(model, path)
  assert main(['validate', path]) == 1
  assert 'missing texture' in capsys.readouterr().err
