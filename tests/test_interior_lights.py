import copy
import pytest
import numpy as np

from acsdk import convert,effects,interior_lights as cabin,lamps


def test_csp_cabin_roundtrip_and_showroom():
  config = b'\xef\xbb\xbf[EMISSIVE_LIGHT_0]\r\nNAME = HEAD\r\nCOLOR=2,3,4\r\n; text\r\n'
  chosen = cabin.Light(cabin.Tone('#ff2255',.25),cabin.Tone('#347aff',23.53))
  out = cabin.encode(config,{'dash':chosen,'trim':cabin.Light()})
  assert out.startswith(config) and b'[EMISSIVE_LIGHT_1]\r\n' in out
  text = effects.decode(out)[0]
  other,saved = cabin.parse(text)
  assert other==effects.decode(config)[0] and saved['dash']==chosen
  assert cabin.encode(out,saved)==out and cabin.encode(out,{})==config
  states = lamps.Lamps('',text,{'dash','trim','HEAD'})
  assert states.cabin=={'dash','trim'}
  assert states.resolve([])['trim']==(0,0,0)
  assert states.resolve(['head'])['HEAD']==(2,3,4)
  for flags,tone in [([],chosen.day),(['high'],chosen.night),(['head'],chosen.night)]:
    assert np.allclose(states.resolve(flags)['dash'],tone.value())


def test_cabin_rejects_bad_names_and_custom_edits():
  for key in ['unsafe\nkey','a=b','a;b','Wild?','Multi,Other','']:
    with pytest.raises(ValueError):
      cabin.encode(None,{key:cabin.Light()})
  raw = cabin.encode(None,{'DASH':cabin.Light()})
  for changed in [raw.replace(b'LOCATION',b'CUSTOM'),raw+raw,
                  raw.replace(b'NAME =',b'; custom note\nNAME ='),raw.replace(b'End AC',b'End xx')]:
    with pytest.raises(ValueError):
      cabin.encode(changed,{})


def test_native_colour_only_and_conflicts(model):
  n = model.meshes()[0][0]
  n.name = 'Dashboard_LED'
  native = '[HEADER]\nVERSION=2\n[LIGHT_2]\nNAME=Dashboard_LED\nCOLOR=1, 0, 0  ; keep\n'
  locks,bindings = cabin.conflicts(model,native,'',True)
  assert not locks and bindings[n.name][1].night.hex=='#ff0000'
  updated = cabin.write_native(native.encode(),bindings,{n.name:cabin.Light(night=cabin.Tone('#0000ff',5))})
  assert updated.decode()==native.replace('1, 0, 0','0,0,5')
  assert n.name in cabin.conflicts(model,native,'',False)[0]
  for other in ['[EMISSIVE_BRAKE_0]\nNAME=Dashboard_LED\nCOLOR=5,1,1',
                '[MATERIAL_ADJUSTMENT_0]\nMESHES=Dash?\nKEY_0=ksEmissive\nVALUE_0=1,2,3']:
    locked,available = cabin.conflicts(model,native,other,True)
    assert n.name in locked and not available
  model.root.children.append(copy.deepcopy(n))
  assert n.name in cabin.conflicts(model,'','')[0]


def test_led_swatch_split_preserves_other_nodes(model):
  node = model.meshes()[0][0]
  other = copy.deepcopy(node)
  model.root.children.append(other)
  cabin.neutralize(model,[node])
  assert len(model.materials)==1
  convert.set_diffuse_colour(model,model.materials[0],(110,40,4,126),fresh=True)
  cabin.neutralize(model,[node])
  assert node.material!=other.material
  assert convert.diffuse_colour(model,model.materials[node.material])==(255,255,255,126)
  assert convert.diffuse_colour(model,model.materials[other.material])==(110,40,4,126)
