from acsdk.lamps import Lamps, HEAD, BRAKE
from acsdk import effects

NATIVE = '[BRAKE_0]\nNAME=Tail\nCOLOR=1,0,0,220\nOFF_COLOR=0.55,0,0\n'
TURN = '[EMISSIVE_TURNSIGNAL_LEFT_0]\nNAME=Tail\nCOLOR=25,8,0\n'
REVERSE = '[EMISSIVE_REVERSE_0]\nNAME=Tail\nCOLOR=200,16,16\n'


def test_conflicting_controls_do_not_get_auto_fallbacks():
  native = '[LIGHT_1]\nNAME=Tail\nCOLOR=3.795,0,0'
  config = TURN + REVERSE
  lights = Lamps(native, config, ['Tail'])
  assert all(k in lights.issues['Tail'] for k in ('LIGHT_1', 'EMISSIVE_REVERSE', 'TURNSIGNAL_LEFT'))
  assert not lights.resolve({'head'})
  assert lights.with_fallbacks(config, 'Tail', sync=True) == config
  disabled = '\n'.join('; ' + line for line in config.splitlines())
  lights = Lamps(native, disabled, ['Tail'])
  assert not lights.issues and lights.resolve({'head'}) == {'Tail': (3.795,0,0)}
  assert not Lamps(native, TURN.replace('NAME=', 'ACTIVE=False ; disabled\nNAME='), ['Tail']).issues
  assert 'Tail' in Lamps(native, TURN, ['Tail']).issues
  assert 'Tail' in Lamps(native + '\n' + NATIVE, '', ['Tail']).issues


def test_repeated_headers_and_masks():
  text = ('[EMISSIVE_REVERSE_...]\nMESHES=Front,Ta?L\nCOLOR=1,2,3\n'
          '[EMISSIVE_REVERSE_...]\nNAME=Rear\nCOLOR=5,4,3\n'
          '[EMISSIVE_...]\nINPUT=TURNSIGNAL_LEFT\nNAME=RE*\nCOLOR=2,2,0\n')
  lights = Lamps(NATIVE, text, ['Front', 'Tail', 'Rear'])
  assert lights['reverse'] == {'Front': (1,2,3), 'Tail': (1,2,3), 'Rear': (5,4,3)}
  assert set(lights.issues) == {'Tail', 'Rear'}
  assert lights.with_fallbacks(text, 'Tail') == text
  assert not Lamps(NATIVE, TURN * 2, ['Tail']).changes('Tail')
  assert not Lamps(NATIVE, TURN.replace('NAME=', 'CONDITION=TEST\nNAME='), ['Tail']).changes('Tail')
  inactive = TURN.replace('NAME=', 'ACTIVE=0\nNAME=')
  new = effects.set_light(inactive, 'Left indicator (CSP)', 'Tail', (3,1,0))
  assert new.startswith(inactive) and 'TURNSIGNAL_LEFT_1' in new


def test_fallbacks_priority_and_preservation():
  config = (TURN + 'LAG=0.6 ; hold\n[OTHER]\nKEEP=abc\n').replace('\n', '\r\n')
  original = Lamps(NATIVE, config, ['Tail'])
  assert HEAD in original.issues['Tail'] and BRAKE in original.issues['Tail']
  assert 'Tail' not in original.resolve({'head'})
  updated = original.with_fallbacks(config, 'Tail')
  assert updated == config.replace('[OTHER]', 'FALLBACK_BRAKES_COLOR=220,0,0\r\n'
                                  'FALLBACK_HEADLIGHTS_COLOR=0.55,0,0\r\n[OTHER]')
  lights = Lamps(NATIVE, updated, ['Tail'])
  assert not lights.issues and lights.with_fallbacks(updated, 'Tail') == updated
  assert lights.resolve({'high'})['Tail'] == (.55,0,0)
  assert lights.resolve({'head','hazard'})['Tail'] == (25,8,0)
  assert lights.resolve({'head','hazard'}, False)['Tail'] == (.55,0,0)
  assert lights.resolve({'head','brake','left'}, False)['Tail'] == (220,0,0)
  assert lights.resolve({'head','brake','left'})['Tail'] == (25,8,0)
  assert not lights.resolve(set())
  higher = updated.replace('LAG=', 'FALLBACK_BRAKES_COLOR_HIGHER=1\r\nLAG=')
  assert Lamps(NATIVE, higher, ['Tail']).resolve({'left','brake'})['Tail'] == (220,0,0)


def test_hand_tuned_and_dynamic_fallbacks():
  config = TURN + 'FALLBACK_HEADLIGHTS_COLOR=1,0,0,2 ; custom\nFALLBACK_BRAKES_COLOR=$BRAKE\n'
  lights = Lamps(NATIVE, config, ['Tail'])
  assert lights.with_fallbacks(config, 'Tail') == config
  assert lights.resolve({'head'})['Tail'] == (2,0,0)
  assert lights.with_fallbacks(config, 'Tail', sync=True) == config.replace('1,0,0,2', '0.55,0,0')
  assert not Lamps(NATIVE.replace('0.55', '0'), TURN, ['Tail']).changes('Tail').get(HEAD)
  dimmed = Lamps(NATIVE.replace('0.55', '0'), config, ['Tail'])
  assert dimmed.changes('Tail', sync=True) == {HEAD: '0,0,0'}


def test_standalone_csp_fallbacks():
  text = (REVERSE + 'FALLBACK_HEADLIGHTS_COLOR=3,0,0\nFALLBACK_BRAKES_COLOR=22,0,0\n'
          'FALLBACK_HIGHBEAM_COLOR=7,0,0\nFALLBACK_LOWBEAM_COLOR=4,0,0\n')
  lights = Lamps('', text, ['Tail'])
  assert not lights.issues
  assert 'Tail' in lights['head'] and 'Tail' in lights['brake']
  assert lights.resolve({'head'})['Tail'] == (4,0,0)
  assert lights.resolve({'high'})['Tail'] == (7,0,0)
  assert lights.resolve({'brake','high'})['Tail'] == (22,0,0)
  assert lights.resolve({'brake','reverse'})['Tail'] == (200,16,16)
