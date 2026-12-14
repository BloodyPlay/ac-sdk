import os
import sys
import pytest

from acsdk import carcheck, convert, kn5
from tests.test_carbase import _car_model


@pytest.mark.skipif(sys.platform.startswith('linux') and not (
  os.getenv('DISPLAY') or os.getenv('WAYLAND_DISPLAY')), reason='Requires a desktop')
@pytest.mark.parametrize('export', [False, True])
def test_wheel_repair_before_write(tmp_path, monkeypatch, export):
  pytest.importorskip('PySide6')
  pytest.importorskip('OpenGL')
  from acsdk.ui.editor import Editor, QtWidgets, configure_opengl
  if not QtWidgets.QApplication.instance():
    configure_opengl()
  app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
  editor = Editor()
  source = tmp_path / 'original.kn5'
  target = tmp_path / 'export.kn5' if export else source
  model = _car_model()
  nodes = {n.name: n for n in model.root.children}
  tyre = nodes['WHEEL_LF'].children.pop()
  nodes['SUSP_LF'].children.append(tyre)
  convert.set_diffuse_colour(model, model.materials[0], (213, 255, 3, 255))
  kn5.write(model, source)
  (tmp_path / 'data').mkdir()
  if export:
    (tmp_path / 'data/lods.ini').write_text('[LOD_0]\nFILE=export.kn5\n')
    target.write_bytes(b'old model')
  from acsdk.ui.export_report import ExportReport
  dialogs = []

  def read_report(dialog):
    dialogs.append(' '.join(box.toPlainText() for box in
                            dialog.findChildren(QtWidgets.QPlainTextEdit)))

  monkeypatch.setattr(ExportReport, 'exec', read_report)
  warnings = []
  monkeypatch.setattr(QtWidgets.QFileDialog, 'getSaveFileName',
                      lambda *args: (args[2], ''))
  monkeypatch.setattr(QtWidgets.QMessageBox, 'warning',
                      lambda _, title, text, *args: warnings.append(text))
  monkeypatch.setattr(editor, '_error', lambda *args: pytest.fail(str(args)))
  write = editor.export_kn5 if export else editor.save
  try:
    editor._set_model(model, str(source), 'kn5', set())
    write()
    assert not warnings
    assert (tmp_path / 'collider.kn5').exists()
    if export:
      backup, = tmp_path.glob('export.kn5.*.bak')
      assert backup.read_bytes() == b'old model'
      assert backup.name in dialogs[0]
      assert 'Rebuilt missing collider.kn5' in dialogs[0]
      assert 'steer.ksanim' in dialogs[0]
      assert 'WHEEL_LF' in dialogs[0]
      assert 'sfx/' in dialogs[0]
    else:
      assert not dialogs
    assert (tmp_path / 'data/power.lut').exists()
    assert (tmp_path / 'data/tyres.ini').exists()
    saved = kn5.read(target)
    assert carcheck.analyze(saved).slot('WHEEL_LF').meshes
    assert carcheck.prepare_wheels(saved) == []
    assert convert.diffuse_colour(saved, saved.materials[0]) == (213, 255, 3, 255)
    assert not nodes['WHEEL_LF'].children
    before = target.read_bytes()
    nodes['SUSP_LF'].children.clear()
    editor._set_model(model, str(source), 'kn5', set())
    write()
    assert 'WHEEL_LF' in warnings[-1]
    assert target.read_bytes() == before
  finally:
    editor.deleteLater()
    app.processEvents()
