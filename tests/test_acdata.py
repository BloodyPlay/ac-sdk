from acsdk.acdata import IniDoc, LutDoc

INI = """[HEADER]
VERSION=2

; front suspension
[FRONT]
TYPE=DWB  ; Suspension type
SPRING_RATE=80000		; spring rate in N/m
ROD_LENGTH=0.0
// rest is ignored
"""


def test_ini_roundtrip_and_edit():
  doc = IniDoc(INI)
  assert doc.text() == INI
  assert doc.sections == ['HEADER', 'FRONT']
  assert doc.get('FRONT', 'SPRING_RATE') == '80000'
  e = [x for x in doc.entries if x.key == 'SPRING_RATE'][0]
  assert e.comment == 'spring rate in N/m'
  assert [x for x in doc.entries if x.key == 'VERSION'][0].comment == ''
  doc.set('FRONT', 'SPRING_RATE', 95000)
  assert 'SPRING_RATE=95000\t\t; spring rate in N/m' in doc.text()
  # everything else untouched
  assert doc.text().replace('95000', '80000') == INI


def test_ini_add_key_and_section():
  doc = IniDoc(INI)
  doc.set('FRONT', 'TOE_OUT', '0.001')
  doc.set('REAR', 'TYPE', 'AXLE')
  assert doc.get('FRONT', 'TOE_OUT') == '0.001'
  assert doc.get('REAR', 'TYPE') == 'AXLE'
  lines = doc.text().splitlines()
  assert lines.index('TOE_OUT=0.001') == lines.index('ROD_LENGTH=0.0') + 1


def test_ini_crlf_and_save(tmp_path):
  p = tmp_path / 'car.ini'
  p.write_bytes(INI.replace('\n', '\r\n').encode())
  doc = IniDoc.load(str(p))
  doc.set('HEADER', 'VERSION', '3')
  doc.save()
  assert p.read_bytes() == INI.replace('\n', '\r\n').replace(
    'VERSION=2', 'VERSION=3').encode()
  assert (tmp_path / 'car.ini.bak').read_bytes().startswith(b'[HEADER]\r\n')


def test_lut():
  text = '0|0\n1000|250 ; peak\n7000|180\n'
  doc = LutDoc(text)
  assert doc.points() == [(0, 0), (1000, 250), (7000, 180)]
  doc.set_row(1, 1000, 260)
  assert doc.text() == '0|0\n1000|260 ; peak\n7000|180\n'
  doc.insert_row(2, 5000, 240)
  doc.remove_row(0)
  assert doc.points() == [(1000, 260), (5000, 240), (7000, 180)]
