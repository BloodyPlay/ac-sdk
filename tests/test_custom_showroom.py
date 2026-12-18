"""Native viewport boundary. Pure tests work without Windows or CM."""
from dataclasses import replace
from io import BytesIO
import os
import sys
import time

import numpy as np
from PIL import Image
import pytest

from acsdk import custom_showroom as cm, kn5


def test_private_scene(model, tmp_path):
  model.empty_texture_slots = (0,)
  before = kn5.write(model)
  frozen = cm.snapshot(model)
  assert frozen.materials[0] is not model.materials[0]
  assert frozen.root.children[0].vertices is model.root.children[0].vertices
  skin = tmp_path/'skin'
  skin.mkdir()
  (skin/'ROAD.DDS').write_bytes(b'skin override')
  (skin/'other.dds').write_bytes(b'unused')
  (skin/'body_shadow.png').write_bytes(b'shadow')
  path = tmp_path/'scene.kn5'
  cm.write_scene(path, frozen, cm.skin_files(model, skin), skin)
  restored = kn5.read(path)
  assert restored.empty_texture_slots == ()
  assert restored.textures[0].data == b'skin override'
  assert (tmp_path/'body_shadow.png').read_bytes() == b'shadow'
  assert kn5.write(model) == before
  assert not (tmp_path/'other.dds').exists()


def test_preview_reload_boundary(model):
  material = model.materials[0]
  structure, values = cm.material_state(model)
  preview = replace(material, properties=[replace(material.properties[0], a=.25)])
  new_structure, new_values = cm.material_state(model, material, preview)
  assert structure == new_structure
  assert new_values[0, 'ksDiffuse'][0] == .25 and values[0, 'ksDiffuse'][0] == .75
  assert cm.material_state(model) == (structure, values)
  for change in (dict(shader='ksPerPixelReflection'), dict(blend=kn5.BLEND_ALPHA),
                 dict(alpha_tested=True), dict(depth_mode=1), dict(samplers=[])):
    assert cm.material_state(model, material, replace(material, **change))[0] != structure


def test_picker_mask():
  buf = BytesIO()
  pixels = Image.new('RGBA', (2,1), (255,0,0,20))
  pixels.putpixel((1,0), (0,0,0,200))
  pixels.save(buf, 'PNG')
  data = cm.colour_bytes((0.,1.,0.,.5,True), buf.getvalue())
  with Image.open(BytesIO(data)) as im:
    assert im.getpixel((0,0)) == (0,255,0,10)
    assert im.getpixel((1,0)) == (0,255,0,100)


def test_pose_and_wheel_alignment():
  rest = np.eye(4)
  rest[3,:3] = [2,3,4]
  pose = np.eye(4)
  pose[:2,:2] = [[0,1],[-1,0]]
  pose[3,:3] = [5,6,7]
  delta = np.reshape(cm.pose_delta(rest, pose, [.1,0,.2]), (4,4))
  expected = pose.copy()
  expected[3,:3] += [.1,0,.2]
  assert np.allclose(rest @ delta, expected)
  assert cm.pose_delta(np.zeros((4,4)), pose) is None


@pytest.mark.skipif(sys.platform != 'win32' or not os.getenv('ACSDK_TEST_CM'),
                    reason='Optional Windows Direct3D smoke test with a local KN5')
def test_custom_showroom_native():
  from PySide6 import QtCore, QtWidgets
  from acsdk.ui.editor import configure_opengl
  from acsdk.ui.cm_view import CustomShowroom
  from acsdk import viewer
  if not QtWidgets.QApplication.instance():
    configure_opengl()
  app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
  view = viewer.ModelView()
  view.setAttribute(QtCore.Qt.WA_DontShowOnScreen)
  view.resize(640, 360)
  bridge = view.custom_showroom = CustomShowroom(view)
  errors = []
  bridge.failed.connect(errors.append)

  def draw():
    view.update()
    deadline = time.monotonic() + 60
    while time.monotonic() < deadline:
      app.processEvents()
      assert not errors, errors
      if bridge.ready() and not bridge.busy and not bridge.idle.isActive():
        img = view.grabFramebuffer()
        if not bridge.busy:
          return img
      time.sleep(.01)
    pytest.fail('Timed out waiting for a native frame')

  try:
    view.set_scene(viewer.build_from_model(kn5.read(os.environ['ACSDK_TEST_CM'])))
    view.show()
    first = draw()
    assert not first.isNull()
    # A full Qt window capture must include the same image as the SDK screenshot.
    def check_surface(expected):
      actual = view.grab().toImage()
      expected = expected.convertToFormat(actual.format())
      assert actual.size() == expected.size()
      assert actual == expected
    check_surface(first)
    proc = bridge.proc
    path = bridge.folder.name
    view.yaw += .5
    second = draw()
    assert second != first
    check_surface(second)
    assert bridge.proc is proc
  finally:
    bridge.close()
    view.hide()
    view.deleteLater()
    app.processEvents()
  # Teardown is asynchronous so a stuck pipe cannot stall the Qt thread.
  proc.wait(timeout=5)
  deadline = time.monotonic() + 5
  while os.path.exists(path) and time.monotonic() < deadline:
    time.sleep(.01)
  assert not os.path.exists(path)

  # Closing a pending scene before its first draw must also exit cleanly.
  import mmap
  import subprocess
  import uuid
  tag = uuid.uuid4().hex
  with mmap.mmap(-1, cm.FRAME_BYTES, tagname=tag):
    host = cm.host_path()
    subprocess.run([host, os.path.abspath(os.environ['ACSDK_TEST_CM']), tag],
                   input=b'', check=True, cwd=host.parent, capture_output=True,
                   timeout=45, creationflags=subprocess.CREATE_NO_WINDOW)


@pytest.mark.skipif(sys.platform.startswith('linux') and not (
  os.getenv('DISPLAY') or os.getenv('WAYLAND_DISPLAY')), reason='Requires a desktop')
def test_environment_routing(model, monkeypatch, tmp_path):
  pytest.importorskip('PySide6')
  pytest.importorskip('OpenGL')
  from acsdk.ui.editor import configure_opengl, Editor, QtCore, QtWidgets
  if not QtWidgets.QApplication.instance():
    configure_opengl()
  app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
  settings = QtCore.QSettings(str(tmp_path/'prefs.ini'), QtCore.QSettings.IniFormat)
  monkeypatch.setattr(QtCore, 'QSettings', lambda *args: settings)
  monkeypatch.setattr(cm, 'installed', lambda: True)
  # With no local Kunos shader library, CM remains the automatic car renderer.
  monkeypatch.setattr(Editor, '_ac_dir', lambda self: None)
  e = Editor()
  try:
    # Hidden widget. Only the routing is tested here, no local DLLs required.
    e.model = model
    e._sync_circuit()
    assert not e.view.custom_showroom
    model.root.children[0].name = 'WHEEL_LF'
    e._sync_circuit()
    native = e.view.custom_showroom
    assert native and e.env_box.currentText() == 'Custom Showroom'
    assert not e.a_lit.isEnabled() and not e.view._use_track
    e._select_environment('Sky')
    assert native.closed and not e.view.custom_showroom and e.a_lit.isEnabled()
    e._sync_circuit()
    assert e.env_box.currentText() == 'Sky'
    e._select_environment('Custom Showroom')
    e.view.custom_showroom._fail('test host failure')
    app.processEvents()
    assert not e.view.custom_showroom and e.env_box.currentText() == 'Showroom'
    assert 'test host failure' in e.statusBar().currentMessage()
  finally:
    e.hide()
    e.deleteLater()
    app.processEvents()
