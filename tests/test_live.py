from io import BytesIO
import os
import sys

import pytest

from acsdk import custom_showroom as cm, kn5, live


def test_protocol():
  packet = live.CONTROL.pack(123, 7, 1, 2, 3, 4, 5, 6, 45, 99, b'session', 12)
  assert len(packet) == 168 and packet[40:47] == b'session'
  assert int.from_bytes(packet[164:], 'little') == 12
  state = live.FRAME.pack(live.VERSION, 1, 42, 2560, 1440, 3, 8, 3436, b'x', b'y', b'z', b'!')
  assert len(state) == 672
  assert [state[i] for i in (32, 160, 288, 416)] == list(b'xyz!')


def test_snapshot_is_private(model, tmp_path):
  before = kn5.write(model)
  buf = BytesIO()
  kn5.write_stream(model, buf)
  assert before == buf.getvalue()
  skin = tmp_path/'Road.dds'
  skin.write_bytes(b'changed')
  preview = live.Snapshot(tmp_path, cm.snapshot(model), cm.skin_files(model, tmp_path))
  assert preview.path.name == f'preview-{preview.token}.kn5'
  assert kn5.read(preview.path).textures[0].data == skin.read_bytes()
  assert kn5.write(model) == before
  preview.cleanup()
  assert list(tmp_path.iterdir()) == [skin]


def test_preview_collision_preserves_existing_file(model, tmp_path, monkeypatch):
  monkeypatch.setattr(live.secrets, 'randbelow', lambda n: 9)
  existing = tmp_path/'preview-10.kn5'
  existing.write_bytes(b'previous')
  with pytest.raises(FileExistsError):
    live.Snapshot(tmp_path, model, {})
  assert existing.read_bytes() == b'previous'


def test_retired_files_only(tmp_path):
  mine = tmp_path/'preview-7.kn5'
  changed = tmp_path/'preview-8.kn5'
  other = tmp_path/'preview-9.kn5'
  for path in (mine, changed, other):
    path.write_bytes(b'old')
    if path != other:
      path.with_suffix('.retired').write_text(live._identity(path))
  changed.write_bytes(b'new data')
  assert not live._sweep(tmp_path)
  assert not mine.exists() and not mine.with_suffix('.retired').exists()
  assert changed.exists() and other.exists()


def test_app_install(tmp_path):
  (tmp_path/'acs.exe').touch()
  (tmp_path/'extension').mkdir()
  folder = live.install(tmp_path)
  assert live.install(tmp_path) == folder
  script = folder/'ACSDKLive.lua'
  script.write_bytes(b'locally changed')
  with pytest.raises(FileExistsError):
    live.install(tmp_path)
  assert script.read_bytes() == b'locally changed'
  assert not (tmp_path/'content').exists()


@pytest.mark.skipif(sys.platform.startswith('linux') and not (
  os.getenv('DISPLAY') or os.getenv('WAYLAND_DISPLAY')), reason='Requires a desktop')
def test_environment_and_idle(model, tmp_path, monkeypatch):
  pytest.importorskip('PySide6')
  pytest.importorskip('OpenGL')
  from acsdk.ui.editor import configure_opengl, Editor, QtCore, QtWidgets, RENDERERS
  if not QtWidgets.QApplication.instance():
    configure_opengl()
  app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
  settings = QtCore.QSettings(str(tmp_path/'prefs.ini'), QtCore.QSettings.IniFormat)
  monkeypatch.setattr(QtCore, 'QSettings', lambda *args: settings)
  monkeypatch.setattr(Editor, '_ac_dir', lambda self: str(tmp_path))
  e = Editor()
  try:
    for key, name in RENDERERS.items():
      e.env_box.setCurrentText(key)
      option = QtWidgets.QStyleOptionComboBox()
      e.env_box.initStyleOption(option)
      assert key in option.currentText and name in option.currentText
    e._select_environment('Sky')
    e._select_environment('AC Live')
    e.model = model
    e._sync_circuit()
    panel = e.live_view
    assert e.env_box.currentText() == 'AC Live'
    assert e.center.currentWidget() is panel and not e.view.custom_showroom
    assert panel.image.isNull() and not panel.send.isEnabled() and not panel.orbit.isEnabled()
    assert not panel.timer.isActive() and not e.a_lit.isEnabled()
    assert settings.value('preview_environment') == 'Sky'
    e._write_preview()  # No car is attached. Must skip writing.
    e._select_environment('Showroom')
    assert panel.closed and e.live_view is None and e.center.currentWidget() is e.view
    assert e.a_lit.isEnabled() and e.a_ground.isEnabled()
  finally:
    e.close()
    e.deleteLater()
    app.processEvents()
