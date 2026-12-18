from io import BytesIO

import numpy as np
from PIL import Image
import pytest

from acsdk import convert, kn5


@pytest.fixture(autouse=True)
def editor_settings(monkeypatch, tmp_path):
  """Tests opening the real editor must never read or write desktop preferences."""
  try:
    from PySide6 import QtCore
  except ImportError:
    return

  ini = QtCore.QSettings.Format.IniFormat

  class Settings(QtCore.QSettings):
    def __init__(self, *args, **kwargs):
      if args == ('ac-sdk', 'editor'):
        args = (str(tmp_path/'editor.ini'), ini)
      super().__init__(*args, **kwargs)

  monkeypatch.setattr(QtCore, 'QSettings', Settings)


@pytest.fixture
def model():
  pos = np.eye(3, dtype=np.float32)
  normals = np.full((3, 3), 1 / np.sqrt(3))
  mesh = convert.make_mesh_node('1ROAD', pos, normals, pos[:, :2], np.arange(3), 0)
  mat = kn5.Material('road')
  mat.set_texture('txDiffuse', 'Road.DDS')
  mat.set_prop('ksDiffuse', 0.75)
  data = BytesIO()
  Image.new('RGB', (4, 4)).save(data, 'DDS')
  return kn5.KN5(root=kn5.Node(kn5.NODE, 'root', children=[mesh], matrix=np.eye(4)),
                 materials=[mat], textures=[kn5.Texture('road.dds', data.getvalue())])
