"""Conservative suggestions for car components, surface profiles and light functions."""
from collections import Counter, defaultdict
from dataclasses import dataclass
import re
from . import effects, inspection, lamps, shaders


PROFILES = {
  'Body paint': (.46,.56,.58,72,.19,.86),
  'Wheel alloy': (.4,.52,.62,48,.23,.74),
  'Interior leather': (.38,.52,.14,18,.024,.20),
  'Fabric': (.43,.58,.04,9,.008,.08),
  'Satin black': (.36,.48,.21,26,.045,.30),
}
CHOICES = ['Keep',*PROFILES,*inspection.PRESETS]
COLORS = {'Low beam':(65,61,53),'High beam (CSP)':(110,104,96),
          'Brake':(36,1,.3),'Rear lights':(5,.12,.04),
          'Left indicator (CSP)':(38,9,.1),'Right indicator (CSP)':(38,9,.1),
          'Reverse (CSP)':(30,29,25)}
RULES = [
  (r'windshield|windscreen|window|glass|windscreen|стекл','Glass','Clear glass'),
  (r'brake ?caliper|caliper|суппорт','Brake caliper',''),
  (r'brake ?disc|brake ?rotor|brake ?disk','Brake disc',''),
  (r'carbon|карбон','Composite','Carbon'),
  (r'tyre|tire|rubber|шина|резин','Tyre / rubber','Rubber'),
  (r'chrome|хром','Trim','Chrome'),
  (r'leather|кожа','Upholstery','Interior leather'),
  (r'fabric|alcantara|carpet|ковер','Upholstery','Fabric'),
  (r'\brims?\b|alloy|диск','Wheel','Wheel alloy'),
  (r'car ?paint|body ?paint|paint ?body|exterior ?paint|кузов','Body','Body paint'),
  (r'plastic|пластик','Trim','Satin black'),
  (r'bonnet|hood|капот','Bonnet',''),(r'boot|trunk|багажник','Boot',''),
  (r'spoiler|wing|спойлер','Aero',''),(r'steer|руль','Steering',''),
  (r'door|двер','Door',''),(r'seat|сидень','Seat',''),
  (r'wheel|колес','Wheel',''),(r'bumper|fender|бампер','Body',''),
  (r'dash|interior|cockpit|cocpit','Cabin',''),(r'mirror|зеркал','Mirror',''),
  (r'body|chassis','Body',''),(r'exhaust|muffler','Exhaust',''),
]
LIGHTS = [
  (r'indicator|turn ?signal|blinker|поворот','Indicator'),
  (r'reverse|reversing|задний ход','Reverse (CSP)'),
  (r'brake ?light|brake ?lamp|brake ?led|stop ?(lamp|light|signal)|стоп ?сигнал','Brake'),
  (r'high ?beam|дальн','High beam (CSP)'),
  (r'tail ?light|rear ?(lamp|light)|tail ?lamp|rear ?led|габарит','Rear lights'),
  (r'head ?light|head ?lamp|low ?beam|front ?led|фара|фары|ближн','Low beam')
]


@dataclass
class Suggestion:
  node: object
  part: str
  material: str
  profile: str
  light: str
  locked: str


def words(s):
  return re.sub(r'[^a-zа-яё0-9]+',' ',re.sub('([a-z])([A-Z])',r'\1 \2',s).lower())


def analyse(model,native='',config='',packed=False):
  rows = []
  meshes = model.meshes()
  counts = Counter(n.name.casefold() for n,_,_ in meshes)
  existing = lamps.Lamps(native,config,{n.name for n,_,_ in meshes})
  for n,_,path in meshes:
    mat = model.materials[n.material] if 0<=n.material<len(model.materials) else None
    material = mat.name if mat else ''
    desc = words(n.name+' '+material)
    trail = words(' '.join(path.split('/')[-3:]))
    part,profile = next(((p,f) for pattern,p,f in RULES if re.search(pattern,desc)),('',''))
    if not part:
      part = next((p for pattern,p,f in RULES if re.search(pattern,trail)),'Other')
    light = next((kind for pattern,kind in LIGHTS if re.search(pattern,desc)),'')
    if not light and re.search(r'led|lamp|emiss|bulb',desc):
      light = next((kind for pattern,kind in LIGHTS if re.search(pattern,trail)),'')
    if light and not re.search(r'glass|lens|cover|reflector|housing|plastic|chrome|decal|стекл|trim|anthracite|matte|dark',desc):
      part = light.replace(' (CSP)','')
      if light=='Indicator':
        text = desc+' '+trail
        l = re.search(r'\b(left|lf|lr|fl|rl|l|лев\w*)\b',text)
        r = re.search(r'\b(right|rf|rr|fr|r|прав\w*)\b',text)
        light = ('Left indicator (CSP)' if l else 'Right indicator (CSP)') if bool(l)!=bool(r) else ''
    else:
      light = ''
    locked = ''
    if counts[n.name.casefold()]>1:
      locked = 'Ambiguous mesh name'
    elif existing.native.get(n.name) or existing.csp.get(n.name):
      locked = 'Already assigned'
    elif re.search(r'[\r\n;,\[\]?*]|//',n.name):
      locked = 'Unsupported INI name'
    if packed and light and 'CSP' not in light:
      locked = 'Packed physics'
    if not mat or (mat.alpha_tested and profile) or (mat and any(t in mat.shader.lower() for t in ('tyres','windscreen','damage','skinned'))):
      profile = ''
    rows.append(Suggestion(n,part,material,profile or 'Keep',light,locked))
  return rows


def assign(model,choices):
  """Split shared materials when just some users change. Retain all texture slots."""
  groups = defaultdict(list)
  for n,name in choices:
    if name!='Keep':
      groups[name].append(n)
  for name,nodes in groups.items():
    for m,targets in inspection._targets(model,nodes):
      if name in PROFILES:
        shader = ('ksPerPixelMultiMap' if m.texture('txMaps') else
                  'ksPerPixelNM' if m.texture('txNormal') else 'ksPerPixelReflection')
        shaders.apply_preset(m,shader)
        for key,val in zip(('ksAmbient','ksDiffuse','ksSpecular','ksSpecularEXP','fresnelC','fresnelMaxLevel'),PROFILES[name]):
          m.set_prop(key,val)
        m.set_prop('fresnelEXP',5)
        m.alpha_tested = False
        m.blend = 0
        for n in targets:
          n.transparent = False
      else:
        # Keep imported pixels, including single-colour swatches.
        if not m.texture('txDiffuse'):
          inspection.apply_material(model,m,targets,name)
        else:
          spec = inspection.PRESETS[name]
          shaders.apply_preset(m,'ksPerPixelSimpleRefl' if spec.glass else
                               'ksPerPixelMultiMap' if m.texture('txMaps') else
                               'ksPerPixelNM' if m.texture('txNormal') else 'ksPerPixelReflection')
          for k,v in (('ksAmbient',.2 if spec.glass else .45),('ksDiffuse',spec.diffuse),
                      ('ksSpecular',spec.specular),('ksSpecularEXP',spec.exponent),
                      ('fresnelC',spec.reflection),('fresnelMaxLevel',spec.maximum),('fresnelEXP',5)):
            m.set_prop(k,v)
          m.alpha_tested = False
          m.blend = 1 if spec.glass else 0
          for n in targets:
            n.transparent = spec.glass


def light_files(before,choices,packed):
  docs = {name:effects.decode(raw) for name,raw in before.items()}
  seen = set()
  for name,kind in choices:
    if name in seen:
      raise ValueError(f'Multiple bindings for {name}.')
    seen.add(name)
    csp = 'CSP' in kind
    if not csp and packed:
      raise ValueError('Unpack data.acd before editing native lights.')
    path = 'extension/ext_config.ini' if csp else 'data/lights.ini'
    text,enc = docs[path]
    docs[path] = effects.set_light(text,kind,name,COLORS[kind]),enc
  return {k:s.encode(enc) for k,(s,enc) in docs.items() if s!=effects.decode(before[k])[0]}
