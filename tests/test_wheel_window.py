import os
import sys

import numpy as np
import pytest

from acsdk import kn5, wheelsetup
from tests.test_carbase import _car_model
from tests.test_carphysics import CAR, SUSP, TYRES


@pytest.mark.skipif(sys.platform.startswith('linux') and not (
  os.getenv('DISPLAY') or os.getenv('WAYLAND_DISPLAY')), reason='Requires a desktop')
def test_wheel_window_previews_then_saves(tmp_path, monkeypatch):
  pytest.importorskip('PySide6')
  pytest.importorskip('OpenGL')
  from acsdk.ui.editor import Editor, QtWidgets, configure_opengl
  if not QtWidgets.QApplication.instance():
    configure_opengl()
  app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
  editor = Editor()
  source = tmp_path / 'car.kn5'
  kn5.write(_car_model(), source)
  data = tmp_path / 'data'
  data.mkdir()
  (data / 'lods.ini').write_text('[LOD_0]\nFILE=car.kn5\n')
  (data / 'suspensions.ini').write_text(SUSP)
  (data / 'car.ini').write_text(CAR)
  (data / 'tyres.ini').write_text(TYRES)
  monkeypatch.setattr(editor, '_error', lambda *args: pytest.fail(str(args)))
  monkeypatch.setattr(editor, '_check_car_health', lambda *a, **k: None)
  try:
    from acsdk import carfolder
    editor.car = carfolder.CarProject.open_folder(str(tmp_path))
    editor.car.model_file = source.name
    editor._set_model(kn5.read(str(source)), str(source), 'kn5', set())
    assert editor.a_wheels.isEnabled()
    before = editor.layout.positions['WHEEL_RF'].copy()
    editor.open_wheel_window()
    w = editor.wheel_window
    assert w.rows[('WHEEL', 'LF')].value() == pytest.approx(0.02)
    # LF and RF differ in the file, so mirroring starts off
    assert not w.mirror.isChecked()
    w.mirror.setChecked(True)
    assert not w.with_susp.isChecked()      # SUSP_RR differs from WHEEL_RR
    w.with_susp.setChecked(True)
    w.rows[('WHEEL', 'RF')].spin.setValue(30)          # mm, outwards
    w.rows[wheelsetup.BODY[1]].spin.setValue(-250)
    editor._wheel_timer.timeout.emit()
    after = editor.layout.positions['WHEEL_RF']
    assert after[0] == pytest.approx(before[0] - 0.03, abs=1e-6)
    assert editor.layout.positions['WHEEL_LF'][0] > 0.8
    assert 'WHEEL_RF' not in (data / 'suspensions.ini').read_text()
    assert w.save()
    text = (data / 'suspensions.ini').read_text()
    assert 'WHEEL_RF=-0.03' in text and 'WHEEL_LF=0.03' in text
    assert 'SUSP_RF=-0.03' in text and 'SUSP_RR=-0.03' in text
    assert 'GRAPHICS_OFFSET=0,-0.25,0.1' in (data / 'car.ini').read_text()
    assert not w.dirty
    np.testing.assert_allclose(editor.layout.positions['WHEEL_RF'], after)
  finally:
    if editor.wheel_window is not None:
      editor.wheel_window.hide()
    editor._set_dirty(False)
    editor.close()
    app.processEvents()
