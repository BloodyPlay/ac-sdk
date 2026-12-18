import pytest

from acsdk import csp_edit, csp_rules, effects, kn5
from tests.test_effects import _qt_app


def test_duplicate_blocks_edit_one_occurrence(model):
  old = ('; heading\r\n[SHADER_REPLACEMENT_...]\r\nMATERIALS = road\r\n'
         'PROP_... = ksDiffuse, 0.1 ; first\r\n\r\n[SHADER_REPLACEMENT_...]\n'
         'MESHES = 1ROAD\n  PROP_...  =  ksDiffuse, 0.3  // second\n'
         'PROP_... = ksAmbient, 0.4\n; Keep this paragraph\n\n[EXTERNAL]\nVAL=$var')
  draft = csp_edit.Document(old.replace('\r\n','\n'))
  block = draft.sections[1]
  assert draft.lines[block.end].startswith('; Keep')
  draft.update(block.entries[1],'ksDiffuse, 0.8')
  text = csp_edit.restore_endings(draft.text(),old)
  assert text==old.replace('0.3','0.8')
  mats,_ = effects.overrides(model,text)
  m = mats[id(model.root.children[0])]
  assert m.prop('ksDiffuse').a==.8 and m.prop('ksAmbient').a==.4
  for bad in ['bad?,x','name\n[bad]','//example',' wild ','']:
    with pytest.raises(ValueError):
      draft.create('Gloss paint','MESHES',bad)
  assert draft.text()==text.replace('\r\n','\n')


def test_preview_matches_native_for_conditional_glow(model,tmp_path):
  (tmp_path/'extension').mkdir()
  ini = tmp_path/'extension/ext_config.ini'
  doc = csp_edit.Document('[CONDITION_0]\nNAME=DIM\nINPUT=HEADLIGHTS\nLUT=(0=0|1=0.5)\n')
  doc.create('Dashboard with lights','MESHES','1ROAD')
  text = doc.text().replace('CONDITION = HEADLIGHTS','CONDITION = DIM')
  ini.write_text(text)
  cfg = csp_rules.Config(tmp_path)
  assert not cfg.skipped
  for keys,expected in [(set(),(0,0,0)),({'head'},(1,.5,.1))]:
    mats,_ = effects.overrides(model,text,keys)
    m = mats[id(model.root.children[0])]
    actual,_,bindings,_ = cfg.resolve(model.materials,[('1ROAD',0)],keys)
    assert m.prop('ksEmissive').c==actual[bindings[0]].prop('ksEmissive').c==expected
  assert not model.materials[0].prop('ksEmissive')


def test_texture_picker_local_files_and_replacement(model,tmp_path):
  from PIL import Image
  app = _qt_app()
  from PySide6.QtCore import QEvent
  from acsdk.ui.effects_window import EffectsWindow
  assets = tmp_path/'extension'/'images'
  assets.mkdir(parents=True)
  before = kn5.write(model)
  window = EffectsWindow(None,model,tmp_path)
  try:
    window.tabs.setCurrentIndex(1)
    window.pick(model.root.children[0])
    panel = window.csp
    panel.add_rule('Shader replacement')
    with pytest.raises(ValueError):
      panel.textures.select(tmp_path/'outside.png')
    for name,color in [('red.png',(255,0,0)),('blue.png',(0,0,255))]:
      Image.new('RGB',(4,4),color).save(assets/name)
      selected = panel.textures.select(assets/name)
      assert selected=='images/'+name
      panel.doc.set_texture(panel.doc.sections[0],'txDiffuse',selected)
      panel.commit()
      panel.update_preview()
      assert panel.source.toPlainText().count('RESOURCE_0')==1
      scene = window.view.scene
      key = scene.batches[0].material.texture('txDiffuse')
      assert scene.decoded[key][2][:3]==bytes(color)
    assert kn5.write(model)==before
    assert not (tmp_path/'extension'/'ext_config.ini').exists()
  finally:
    window.config.document().setModified(False)
    window.close()
    window.deleteLater()
    app.sendPostedEvents(window,QEvent.DeferredDelete)


def test_visual_roundtrip_and_external_changes(model,tmp_path,monkeypatch):
  app = _qt_app()
  from PySide6 import QtWidgets as W
  from PySide6.QtCore import QEvent
  from acsdk.ui.effects_window import EffectsWindow
  path = tmp_path/'extension/ext_config.ini'
  path.parent.mkdir()
  old = b'\xef\xbb\xbf; preserve\xc2\xa0comment\r\n[INCLUDE: common/paint.ini]\r\n[OTHER]\r\nKEY=7\r\n'
  path.write_bytes(old)
  before = kn5.write(model)
  monkeypatch.setattr(W.QMessageBox,'question',lambda *args:W.QMessageBox.Yes)
  window = EffectsWindow(None,model,tmp_path)
  try:
    window.tabs.setCurrentIndex(1)
    panel = window.csp
    assert not panel.create.isEnabled()
    window.view.mesh_clicked.emit(model.root.children[0],False)
    next(a for a in panel.create.menu().actions() if a.text()=='Gloss paint').trigger()
    assert panel.sections.currentIndex()==2
    controls = panel.area.widget().findChildren(W.QDoubleSpinBox)
    spec = next(c for c in controls if c.accessibleName()=='ksSpecular')
    spec.setValue(.27)
    panel.update_preview()
    mat = lambda:window.view.scene.batches[0].material
    assert mat().prop('ksSpecular').a==.27
    panel.preview.setChecked(False)
    assert mat() is model.materials[0]
    panel.preview.setChecked(True)
    panel.source.undo()
    panel.update_preview()
    assert mat().prop('ksSpecular').a==.65
    panel.source.redo()
    panel.duplicate()
    assert panel.doc.sections[-1].name=='SHADER_REPLACEMENT_1'
    panel.find_rule.click()
    assert panel.sections.currentIndex()==2
    panel.find_rule.click()
    assert panel.sections.currentIndex()==3
    panel.remove()
    assert len(panel.doc.sections)==3
    panel.setCurrentIndex(1)
    assert 'PROP_0 = ksSpecular, 0.27' in window.config.toPlainText()
    window.config.appendPlainText('; draft')
    panel.setCurrentIndex(0)
    panel.scope.setCurrentIndex(1)
    panel.add_rule('Brake glow')
    assert panel.doc.sections[-1].value('MESHES')=='1ROAD'
    panel.update_preview()
    assert mat().prop('ksEmissive').c==(12,0,0)
    panel.simulate.setCurrentIndex(0)
    assert mat().prop('ksEmissive').c==(0,0,0)
    assert path.read_bytes()==old and window.config.document().isModified()
    window.save_config()
    saved = path.read_bytes()
    assert saved.startswith(old) and b'; draft\r\n' in saved
    assert next(path.parent.glob('*.bak')).read_bytes()==old
    assert not window.config.document().isModified()
    path.write_bytes(saved+b'; outside')
    panel.add_rule('Reflective surface')
    window.save_config()
    assert 'outside' in window.status.text() and window.config.document().isModified()
    assert path.read_bytes()==saved+b'; outside'
    assert kn5.write(model)==before
  finally:
    window.close()
    window.deleteLater()
    app.sendPostedEvents(window,QEvent.DeferredDelete)
