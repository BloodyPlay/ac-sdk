from pathlib import Path
from contextlib import contextmanager
from io import BytesIO
import json
import mmap
import os
import subprocess
import sys
import uuid

import numpy as np
import pytest
from PIL import Image

from acsdk import ac_native as native, csp_rules, custom_showroom as cm, kn5, shaders


def test_csp_pack():
  folder = native.SOURCE / 'csp'
  for name in shaders.CSP_SAMPLERS:
    for stage in ('vs', 'ps'):
      assert (folder/f'{name}_{stage}.fxo').read_bytes()[:4] == b'DXBC'
    mat = kn5.Material('body')
    shaders.apply_preset(mat, name)
    assert mat.shader == name and mat.prop('ksDiffuse')


def test_private_overrides(model, tmp_path):
  ext = tmp_path/'extension'
  ext.mkdir()
  (ext/'ext_config.ini').write_text("""
[SHADER_REPLACEMENT_...]
MATERIALS=ro?d
SHADER=ksPerPixelMultiMap_emissive
PROP_0=ksEmissive,3,2,1
[MATERIAL_ADJUSTMENT_1]
MATERIALS=Road
KEY_0=ksDiffuse
VALUE_0=0.82
[MATERIAL_ADJUSTMENT_2]
MATERIALS=Road
CONDITION=LIGHTS
KEY_0=ksDiffuse
VALUE_0=0.99
[SHADER_REPLACEMENT_2]
MESHES=1ROAD
SHADER=ksTyres
""")
  before = kn5.write(model)
  snapshot = cm.snapshot(model)
  result = csp_rules.apply(snapshot, tmp_path)
  # A mesh selector forks the resolved material without changing the source.
  assert result == {(i,k) for i in (0,1) for k in (':shader','ksDiffuse','ksEmissive')}
  assert snapshot.root.children[0].material == 1
  assert snapshot.materials[1].shader == 'ksTyres'
  assert snapshot.materials[1].prop('ksDiffuse').a == .82
  assert snapshot.materials[0].shader == 'ksPerPixelMultiMap_emissive'
  assert snapshot.materials[0].prop('ksEmissive').c == (3,2,1)
  assert snapshot.materials[0].prop('ksDiffuse').a == .82
  assert kn5.write(model) == before


def test_local_shader_resolution(model, tmp_path):
  with pytest.raises(OSError):
    native.library(tmp_path)
  lib = tmp_path/'system/shaders/win'
  lib.mkdir(parents=True)
  for stage in ('vs','ps'):
    (lib/f'ksPerPixel_{stage}.fxo').touch()
  model.materials[0].shader = '../missing'
  doc = native.write_scene(tmp_path, model, {}, None, tmp_path)
  assert doc['skipped'] == ['../missing']
  assert not doc['materials'][0]['alphaTested']
  model.materials[0].alpha_tested = True
  assert native.describe_materials(model, None, tmp_path)[0]['materials'][0]['alphaTested']
  assert doc['materials'][0]['shader'] == str(lib/'ksPerPixel')
  assert doc['textures'] == ['road.dds']
  assert (tmp_path/'geometry.bin').stat().st_size == 3*44+6
  model.root.active = False
  assert native.write_scene(tmp_path, model, {}, None, tmp_path)['meshes'] == [None]


@pytest.mark.skipif(sys.platform != 'win32', reason='AC Native is a Windows renderer')
def test_default_and_recovery(model, tmp_path, monkeypatch):
  pytest.importorskip('PySide6')
  pytest.importorskip('OpenGL')
  from acsdk.ui.editor import configure_opengl, Editor, QtCore, QtWidgets
  if not QtWidgets.QApplication.instance():
    configure_opengl()
  app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
  prefs = QtCore.QSettings(str(tmp_path/'prefs.ini'), QtCore.QSettings.IniFormat)
  monkeypatch.setattr(QtCore, 'QSettings', lambda *args: prefs)
  monkeypatch.setattr(Editor, '_ac_dir', lambda self: str(tmp_path))
  lib = tmp_path/'system/shaders/win'
  lib.mkdir(parents=True)
  (lib/'ksPerPixel_vs.fxo').touch()
  e = Editor()
  try:
    assert e.env_box.currentText() == 'AC Native'
    assert e.native_action.isVisible() and not e.preset_action.isVisible()
    model.root.children[0].name = 'WHEEL_RF'
    e.model = model
    e._sync_circuit()
    bridge = e.view.custom_showroom
    assert bridge.title == 'AC Native' and not e.live_view
    assert e.a_cull.isEnabled() and e.a_cull.isChecked()
    options = {}
    bridge._options(options)
    assert options['cull']
    room = e.showroom
    panel = room.shadow_panel
    assert options['msaaMode']==0 and not options['halfAO']
    room.msaa_mode.setCurrentIndex(1)
    room.half_ao.setChecked(True)
    room.temporal_ao.setChecked(True)
    bridge._options(options)
    assert options['msaaMode']==1 and options['halfAO'] and options['temporalAO']
    assert room.tabs.isTabVisible(room.tabs.indexOf(panel))
    assert (options['ssao'],options['contact'])==(1.,1.)
    room.ssao.setValue(0)
    room.ao_radius.setValue(24)
    room.contact.setValue(125)
    room.contact_length.setValue(7)
    bridge._options(options)
    assert (options['ssao'],options['contact'])==(0.,1.25)
    assert (options['aoRadius'],options['contactLength'])==(.24,.07)
    master = panel.findChild(QtWidgets.QCheckBox)
    master.click()
    assert not e.view.shadows and not room.ssao.isEnabled()
    e.a_shadows.trigger()
    assert master.isChecked() and room.ssao.isEnabled()
    room.reset_shadows()
    bridge._options(options)
    assert (options['ssao'],options['contact'],options['aoRadius'],options['contactLength'])==(1.,1.,.16,.18)
    e.a_cull.trigger()
    bridge._options(options)
    assert not options['cull']
    e.a_cull.trigger()
    e.native_lights.setCurrentIndex(1)
    assert prefs.value('ac_native_lights') == 'Daylight'
    bridge._fail('test device lost')
    app.processEvents()
    assert e.env_box.currentText() == 'Showroom' and not e.view.custom_showroom
    assert 'test device lost' in e.statusBar().currentMessage()
    e._select_environment('AC Native')
    e._select_environment('Showroom', remember=False)
    assert prefs.value('preview_environment') == 'AC Native'
    e._select_environment('AC Native')
    e._select_environment('Custom Showroom')
    assert e.view.custom_showroom.title == 'Custom Showroom' and not e.native_action.isVisible()
    assert not room.tabs.isTabVisible(room.tabs.indexOf(panel))
    assert not e.a_cull.isEnabled()
  finally:
    e.close()
    e.deleteLater()
    app.processEvents()


d3d11 = pytest.mark.skipif(sys.platform != 'win32' or not os.getenv('ACSDK_TEST_CM'),
                           reason='Optional Windows D3D11 test with installed Assetto Corsa')


@contextmanager
def _renderer(model, folder):
  host = native.prepare()
  tag = uuid.uuid4().hex
  root = Path(os.environ['ACSDK_TEST_CM']).parents[3]
  native.write_scene(folder, cm.snapshot(model), {}, None, root)
  with mmap.mmap(-1, cm.FRAME_BYTES, tagname=tag) as mem:
    with subprocess.Popen([host, folder/'scene.json', tag], cwd=host.parent,
                          stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                          stderr=subprocess.STDOUT, creationflags=subprocess.CREATE_NO_WINDOW) as proc:
      try:
        def draw(req, hit=0):
          proc.stdin.write((json.dumps(req)+'\n').encode())
          proc.stdin.flush()
          reply = proc.stdout.readline()
          assert reply.startswith(b'{'), reply
          data = json.loads(reply)
          assert data['hit'] == hit and not data['failedTextures'] and not data['skipped']
          w, h = req['width'], req['height']
          return data, np.frombuffer(mem[:w*h*4], dtype=np.uint8).reshape((h,w,4))
        yield draw
      finally:
        proc.stdin.close()
        proc.wait(timeout=8)
      assert proc.returncode == 0


@d3d11
def test_native_live_edits_keep_device_and_frame(model, tmp_path, monkeypatch):
  import copy
  import time
  from acsdk import viewer
  from acsdk.ui.editor import configure_opengl, Editor, QtCore, QtWidgets
  if not QtWidgets.QApplication.instance():
    configure_opengl()
  app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
  root = Path(os.environ['ACSDK_TEST_CM']).parents[3]
  monkeypatch.setattr(Editor,'_ac_dir',lambda self: str(root))
  editor = Editor()
  editor.setAttribute(QtCore.Qt.WA_DontShowOnScreen)
  editor.discord.stop()
  editor._select_environment('AC Native',remember=False)
  editor._native_for_cars = False
  mesh = model.root.children[0]
  mesh.vertices['pos'] = [[-1,-1,0],[1,-1,0],[0,1,0]]
  mesh.vertices['normal'] = [0,0,1]
  mesh.vertices['tangent'] = [1,0,0]
  model.materials[0].set_prop('ksEmissive',0)
  texture = BytesIO()
  Image.new('RGB',(4,4),(114,115,116)).save(texture,'DDS')
  model.textures[0].data = texture.getvalue()
  view = editor.view
  bridge = view.custom_showroom
  errors = []
  bridge.failed.connect(errors.append)
  proc = None

  def draw():
    start = time.monotonic()
    while time.monotonic()-start < 30:
      app.processEvents()
      bridge.request()
      assert not bridge.closed,errors
      if proc is not None:
        assert bridge.proc is proc and proc.poll() is None and not bridge.image.isNull()
      if bridge.ready() and not bridge.busy:
        return bridge.image.copy()
      time.sleep(.005)
    pytest.fail('Native frame timeout')

  def rebuild(offsets=None):
    scene = viewer.build_from_model(model,offsets,defer_textures=True)
    view.set_scene(scene,keep_camera=True)
    view.materials_changed()

  try:
    editor._set_model(model,str(tmp_path/'model.kn5'),'kn5',set())
    view.resize(320,240)
    view.yaw = view.pitch = 0.
    view.distance = 3.
    view.target = np.zeros(3)
    view.cull_back = view.ground = view.shadows = False
    bridge.request()
    loading = bridge.job
    rebuild()
    bridge.request()
    assert bridge.job is loading
    original = draw()
    assert len(bridge.memory)==cm.FRAME_BYTES*2
    assert original.pixelColor(10,10).alpha()==255
    page=bridge.page
    held = bridge.image
    proc = bridge.proc
    folder = Path(bridge.folder.name)
    rebuild({id(mesh):np.array([.7,0.,0.])})
    assert draw()!=original
    assert bridge.page!=page and held==original
    rebuild()
    assert draw()==original and not (folder/'geometry.patch').exists()

    skin = tmp_path/'skin'
    skin.mkdir()
    Image.new('RGB',(4,4),'red').save(skin/'road.dds')
    view.scene.skin_dir = str(skin)
    red = draw()
    assert red!=original
    Image.new('RGB',(4,4),'blue').save(skin/'road.dds')
    view.skin_revision += 1
    assert draw()!=red
    view.scene.skin_dir = None
    assert draw()==original

    mat = copy.deepcopy(model.materials[0])
    mat.set_prop('ksEmissive',0).c = (1,0,0)
    model.materials.append(mat)
    mesh.material = 1
    assert bridge.nodes_changed([mesh])
    assert draw()!=original
    mesh.material = 0
    model.materials.pop()
    rebuild()
    assert draw()==original

    extra = copy.deepcopy(mesh)
    extra.vertices['pos'][:,0] += .5
    model.root.children.append(extra)
    rebuild()
    assert draw()!=original
    patch = folder/'geometry.patch'
    assert patch.stat().st_size==len(extra.vertices)*44+len(extra.indices)*2
    model.root.children.pop()
    rebuild()
    assert draw()==original and patch.stat().st_size==0
    model.root.matrix[3,0] = .5
    rebuild()
    assert draw()!=original and patch.stat().st_size==0
    model.root.matrix[3,0] = 0
    rebuild()
    assert draw()==original
    mesh.vertices = mesh.vertices.copy()
    mesh.vertices['pos'][:,0] += .5
    rebuild()
    bridge.request()
    assert bridge.busy
    rebuild({id(mesh):np.array([-.5,0.,0.])})
    assert draw()==original
    model = editor.model = copy.deepcopy(model)
    rebuild()
    assert draw()!=original
    # No continuous redraw in an idle scene. Refinement must also work
    # without a new camera event and must stop when the effect is disabled.
    view.shadows=True
    editor.showroom.temporal_ao.setChecked(True)
    draw()
    assert bridge._remaining==7
    monkeypatch.setattr(view,'isVisible',lambda:True)
    for remaining in reversed(range(7)):
      bridge.idle.stop()
      bridge._refine()
      draw()
      assert bridge._remaining==remaining
    assert not bridge.idle.isActive()
    assert bridge.diagnostics['aoFrames']==8
    assert '8 frames' in editor.showroom.quality_stats.text()
    assert bridge.diagnostics['stats']['drawn']==1
    editor.showroom.temporal_ao.setChecked(False)
    draw()
    assert bridge._remaining==0 and not errors
  finally:
    editor.close()
    editor.deleteLater()
    app.processEvents()


@d3d11
def test_screen_shadows_on_smooth_bend(model,tmp_path):
  # Smooth-shaded upholstery with a shallow fold. The central edge changes
  # the geometric slope, but should not create a step in the lighting.
  panel = model.root.children[0]
  xs = np.array([-.24,-.12,-.05,0,.05,.1,.24])
  zs = np.array([.012,0,0,0,.019,.082,.22])
  panel.vertices = verts = np.zeros(2*len(xs),dtype=kn5.VERTEX_DTYPE)
  verts['pos'] = [[x,y,z] for x,z in zip(xs,zs) for y in (-.24,.24)]
  verts['normal'] = [0,0,1]
  verts['tangent'] = [1,0,0]
  panel.indices = np.array([[i,i+2,i+1,i+1,i+2,i+3]
                            for i in range(0,len(verts)-2,2)],dtype='<u2').ravel()
  panel.cast_shadows = False
  buf = BytesIO()
  Image.new('RGB',(4,4),(150,150,150)).save(buf,'DDS')
  model.textures[0].data = buf.getvalue()
  req = dict(width=512,height=256,selected=-1,eye=[0,0,.55],target=[0,0,0],
             fov=.52,exposure=1,shadows=True)
  with _renderer(model,tmp_path) as draw:
    def profile(**kw):
      return draw(dict(req,**kw),hit=-1)[1][64:192,220:292,:3].mean(axis=(0,2))
    shade = profile()-profile(ssao=1.5)
    # Keep the broad shadow, but reject a narrow ridge at the centre.
    # A four-pixel second difference cancels the underlying brightness ramp.
    assert shade.mean()>5
    assert np.max(np.abs(shade[8:]-2*shade[4:-4]+shade[:-8]))<5.5


@d3d11
def test_screen_shadows_on_raised_trim(model,tmp_path):
  import copy
  # A strip 25 mm above the surface casts a short shadow below its lower
  # edge. Disable shadow-map casting to isolate the two screen-space effects.
  panel = model.root.children[0]
  panel.vertices = verts = np.zeros(4,dtype=kn5.VERTEX_DTYPE)
  verts['pos'] = [[-.45,-.45,0],[.45,-.45,0],[.45,.45,0],[-.45,.45,0]]
  verts['normal'] = [0,0,1]
  verts['tangent'] = [1,0,0]
  panel.indices = np.array([0,1,2,0,2,3],dtype='<u2')
  panel.cast_shadows = False
  strip = copy.deepcopy(panel)
  strip.name = 'Trim'
  strip.vertices['pos'] = [[-.23,0,.025],[.23,0,.025],[.23,.14,.025],[-.23,.14,.025]]
  model.root.children.append(strip)
  buf = BytesIO()
  Image.new('RGB',(4,4),(130,130,130)).save(buf,'DDS')
  model.textures[0].data = buf.getvalue()
  req = dict(width=257,height=257,selected=-1,eye=[0,0,1.25],target=[0,0,0],
             fov=.85,exposure=1,shadows=True)
  with _renderer(model,tmp_path) as draw:
    def frame(**kw):
      return draw(dict(req,**kw),hit=-1)[1][:,:,:3].astype(int)
    base = frame()
    ao = frame(ssao=1)
    contact = frame(contact=1)
    both = frame(ssao=1,contact=1)
    for image in (ao,contact,both):
      assert (base-image)[130:140,105:150].mean()>1
      np.testing.assert_array_equal(image[185:],base[185:])
      np.testing.assert_array_equal(image[:12],base[:12])
    assert (base-both).sum() > max((base-ao).sum(),(base-contact).sum())
    assert (base-frame(ssao=1,aoRadius=.02)).sum() < (base-ao).sum()
    assert (base-frame(contact=1,contactLength=.02)).sum() < (base-contact).sum()
    np.testing.assert_array_equal(frame(ssao=1,contact=1,shadows=False),frame(shadows=False))
    np.testing.assert_array_equal(frame(ssao=1,contact=1,wire=True),frame(wire=True))
    np.testing.assert_array_equal(frame(ssao=1,contact=1,hidden=[1]),frame(hidden=[1]))
    frame(ssao=1,contact=1,width=1,height=1)
    np.testing.assert_array_equal(frame(ssao=1,contact=1,hidden=[]),both)
    np.testing.assert_array_equal(frame(),base)


@d3d11
def test_hdr_bloom_and_resize(model, tmp_path):
  mesh = model.root.children[0]
  mesh.vertices['pos'] = [[-.25,-.25,0],[.25,-.25,0],[0,.25,0]]
  mesh.vertices['normal'] = [0,0,1]
  mesh.vertices['tangent'] = [1,0,0]
  model.materials[0].set_prop('ksEmissive',0)
  buf = BytesIO()
  Image.new('RGB',(4,4),'white').save(buf,'DDS')
  model.textures[0].data = buf.getvalue()
  req = dict(width=257,height=195,selected=-1,fov=.85,exposure=1,lighting=2,
             eye=[0,0,3],target=[0,0,0],lamps={mesh.name:[40,0,0]})
  with _renderer(model,tmp_path) as draw:
    _, base = draw(req, -1)
    _, halo = draw(dict(req,bloom=1), -1)
    _, strong = draw(dict(req,bloom=2), -1)
    # Outside the triangle the halo keeps the red hue of the lit surface.
    assert base[97,152,0] < halo[97,152,0] < strong[97,152,0]
    delta = strong[97,152,:3].astype(int)-base[97,152,:3]
    assert delta[0] > 5 * max(delta[1],delta[2])
    np.testing.assert_array_equal(base[0,0],strong[0,0])
    draw(dict(req,width=1,height=1,bloom=1), -1)
    _, again = draw(dict(req,bloom=1), -1)
    np.testing.assert_array_equal(halo,again)
    _, off = draw(dict(req,bloom=0), -1)
    np.testing.assert_array_equal(base,off)


@d3d11
def test_beams_are_front_only(model, tmp_path):
  import copy
  front = model.root.children[0]
  front.vertices['pos'] = [[-.8,.5,2],[.8,.5,2],[0,.8,2]]
  back = copy.deepcopy(front)
  back.name = 'Tail'
  back.vertices['pos'] = [[-.8,0,-2],[.8,0,-2],[0,.8,-2]]
  model.root.children.append(back)
  req = dict(width=256,height=256,selected=-1,fov=1.,exposure=1,lighting=2,ground=True,
             eye=[0,9,5],target=[0,0,4],headlamps=[front.name,back.name],
             lamps={front.name:[20,18,16],back.name:[1000,0,0]})
  with _renderer(model,tmp_path) as draw:
    def frame(**kw):
      return draw(dict(req,**kw), -1)[1][:,:,:3].astype(int)
    base = frame()
    low, high = frame(beam=1), frame(beam=2)
    assert (low-base).max()>30 and (high-low).max()>30
    assert np.count_nonzero(high-base>10)>np.count_nonzero(low-base>10)
    np.testing.assert_array_equal(frame(beam=1,ground=False),frame(ground=False))
    np.testing.assert_array_equal(frame(beam=2,hidden=[0]),frame(hidden=[0]))
    np.testing.assert_array_equal(frame(beam=2,hidden=[],headlamps=[back.name]),base)
    np.testing.assert_array_equal(frame(beam=0),base)


@d3d11
def test_native_quality_switch_and_cache(model,tmp_path,monkeypatch):
  cache = tmp_path/'shader-cache'
  monkeypatch.setenv('ACSDK_SHADER_CACHE',str(cache))
  req=dict(width=257,height=177,eye=[0,0,3],target=[0,0,0],selected=-1,
           fov=.85,exposure=1,ssao=1,contact=1,shadows=True)
  with _renderer(model,tmp_path) as draw:
    first,_ = draw(req,hit=-1)
    assert first['cacheMisses']>0
    assert draw(dict(req,msaaMode=1),hit=-1)[0]['msaa']==1
    assert draw(dict(req,msaaMode=4),hit=-1)[0]['msaa']==first['msaa']
  with _renderer(model,tmp_path) as draw:
    assert draw(req,hit=-1)[0]['cacheMisses']==0
  next(cache.glob('*.dxbc')).write_bytes(b'broken')
  with _renderer(model,tmp_path) as draw:
    assert draw(req,hit=-1)[0]['cacheMisses']==1


@d3d11
def test_ao_targets_follow_quality(model,tmp_path):
  req = dict(width=257,height=177,eye=[0,0,3],target=[0,0,0],selected=-1,
             fov=.85,exposure=1,ssao=1,contact=1,shadows=True,msaaMode=1)
  with _renderer(model,tmp_path) as draw:
    def usage(**kw):
      return draw(dict(req,**kw),hit=-1)[0]['aoBytes']
    pixels = 257*177
    for _ in range(2):
      assert usage() == 5*pixels
      assert usage(halfAO=True,temporalAO=True) == 21*pixels + 12*129*89
      assert usage(halfAO=True,ssao=0) == 5*pixels
      assert usage(temporalAO=True) == 21*pixels
      assert usage(shadows=False) == 0


@d3d11
def test_native_pick_tree_tracks_pose(model,tmp_path):
  # Two overlapping grids in one mesh. A ray must find the closest triangle
  # even when the hierarchy visits another leaf first.
  grid=24
  points=[]
  indices=[]
  for z in (0.,.2):
    start=len(points)
    for y in range(grid+1):
      for x in range(grid+1):
        points.append((2*x/grid-1,2*y/grid-1,z))
        if x<grid and y<grid:
          i=start+y*(grid+1)+x
          indices.extend([i,i+1,i+grid+1,i+1,i+grid+2,i+grid+1])
  mesh=model.root.children[0]
  mesh.vertices=np.zeros(len(points),dtype=kn5.VERTEX_DTYPE)
  mesh.vertices['pos']=points
  mesh.vertices['normal']=[0,0,1]
  mesh.vertices['tangent']=[1,0,0]
  mesh.indices=np.asarray(indices,dtype='<u2')
  req=dict(width=193,height=187,selected=-1,fov=.85,exposure=1,
           eye=[0,0,3],target=[0,0,0],pick=[.52,.47])
  with _renderer(model,tmp_path) as draw:
    r,_=draw(req)
    assert r['point'][2]==pytest.approx(.2,abs=1.e-5)
    assert 0<r['pickTriangles']<len(indices)//6
    m=np.eye(4)
    m[3,2]=.4
    moved,_=draw(dict(req,pose={0:m.ravel().tolist()}))
    assert moved['point'][2]==pytest.approx(.6,abs=1.e-5)
    draw(dict(req,hidden=[0]),hit=-1)
    draw(dict(req,hidden=[],pose={},pick=[0,0]),hit=-1)


@d3d11
def test_draw_material_pairs(model, tmp_path):
  root = Path(os.environ['ACSDK_TEST_CM']).parents[3]
  # Exercise the actual shaders with a visible triangle and no game session.
  mesh = model.root.children[0]
  mesh.vertices['pos'] = [[-1,-1,0],[1,-1,0],[0,1,0]]
  mesh.vertices['normal'] = [0,0,1]
  mesh.vertices['tangent'] = [1,0,0]
  texture = BytesIO()
  Image.new('RGB',(16,16),(114,115,116)).save(texture,'DDS')
  model.textures[0].data = texture.getvalue()
  model.materials[0].set_prop('ksEmissive', 0).c = (1,0,0)
  request = dict(width=256, height=256, selected=-1, fov=.85, exposure=1.,
                 eye=[0,0,3], target=[0,0,0], ground=True, shadows=True, pick=[.5,.5])
  with _renderer(model, tmp_path) as draw:
    r, first = draw(request)
    assert r['shaders'] == ['ksPerPixel'] and first[128,128,0] > int(first[128,128,2])+45
    reverse = dict(request, eye=[0,0,-3], ground=False, shadows=False)
    _, hidden = draw(reverse, hit=-1)
    _, both = draw(dict(reverse, cull=False))
    assert both[128,128,0] > int(both[128,128,2])+45
    assert abs(int(hidden[128,128,0])-int(hidden[128,128,2])) < 10
    _, lines = draw(dict(reverse, selected=0, wire=True), hit=-1)
    assert np.array_equal(lines, hidden)
    mirror = {0: np.diag([-1,1,1,1]).ravel().tolist()}
    draw(dict(request, pose=mirror), hit=-1)
    draw(dict(request, cull=False))
    draw(reverse)
    r, second = draw(dict(request,pose={},changes=[dict(id=0,name='ksEmissive',a=0,c=[0,0,1])]))
    assert second[128,128,2] > int(second[128,128,0])+45
    for name in shaders.CSP_SAMPLERS:
      shaders.apply_preset(model.materials[0],name)
      doc, _ = native.describe_materials(cm.snapshot(model), None, root)
      r, img = draw(dict(request,update=doc))
      assert r['shaders']==[name] and r['csp']==1
      assert np.any(img[128,128,:3]!=img[2,2,:3])


@d3d11
def test_alpha_cutout_keeps_backing_across_angles(model, tmp_path):
  import copy
  # An offset backing and a perforated card share the same AT material.
  # Their bounding-box centres swap draw order when the eye crosses the car.
  front = model.root.children[0]
  front.transparent = True
  front.vertices = v = np.zeros(4, dtype=kn5.VERTEX_DTYPE)
  v['pos'] = [[-1,-1,.08], [1,-1,.08], [1,1,.08], [-1,1,.08]]
  v['normal'][:,2] = 1
  v['tangent'][:,0] = 1
  v['uv'] = [[0,0],[1,0],[1,1],[0,1]]
  front.indices = np.array([0,1,2, 0,2,3], dtype='<u2')
  rear = copy.deepcopy(front)
  rear.name = 'Backing'
  rear.vertices['pos'] += [.45,0,-.08]
  rear.vertices['uv'][:] = [.1,.5]
  model.root.children.append(rear)
  mask = Image.new('RGBA', (128,128), (255,255,255,255))
  mask.paste((255,255,255,0), (46,0,82,128))
  mask.paste((255,255,255,140), (85,0,113,128))
  buf = BytesIO()
  mask.save(buf, 'DDS')
  model.textures[0].data = buf.getvalue()
  mat = model.materials[0]
  mat.shader = 'ksPerPixelAT_NM'
  mat.alpha_tested = True
  mat.blend = kn5.BLEND_ALPHA
  mat.set_prop('ksAlphaRef', .5)
  mat.set_prop('ksDiffuse', 0)
  mat.set_prop('ksAmbient', 0)
  mat.set_prop('ksEmissive', 0).c = (0,0,0)
  req = dict(width=256, height=256, selected=-1, fov=.85, exposure=1.,
             target=[0,0,0], lamps={'1ROAD':[1,0,0], 'Backing':[0,0,1]})
  with _renderer(model, tmp_path) as draw:
    for angle in (-1.6, 0, 1.6):
      req['eye'] = [angle,0,3]
      for cull in (True, False):
        _, panel = draw(dict(req, cull=cull), hit=-1)
        assert int(panel[128,128,2]) > int(panel[128,128,0])+70
        assert int(panel[128,75,0]) > int(panel[128,75,2])+70
    req['eye'] = [0,0,3]
    _, bare = draw(dict(req, hidden=[1]), hit=-1)
    _, empty = draw(dict(req, hidden=[0,1]), hit=-1)
    np.testing.assert_array_equal(bare[128,128], empty[128,128])
    _, before = draw(dict(req, hidden=[]), hit=-1)
    assert int(before[128,176,0]) > int(before[128,176,2])+70
    change = dict(id=0, name='ksAlphaRef', a=.75, c=[0,0,0])
    _, after = draw(dict(req, changes=[change]), hit=-1)
    assert int(after[128,176,2]) > int(after[128,176,0])+70
    mat.blend = kn5.BLEND_OPAQUE
    doc, _ = native.describe_materials(model, None, Path(os.environ['ACSDK_TEST_CM']).parents[3])
    _, opaque = draw(dict(req, update=doc), hit=-1)
    assert int(opaque[128,128,2]) > int(opaque[128,128,0])+70


@d3d11
def test_glass_shell_draw_order(model, tmp_path):
  # Alternate near/far index order across a diagonal in one transparent mesh.
  # Both halves must have the same opacity from either side of the glass.
  mesh = model.root.children[0]
  mesh.transparent = True
  mesh.vertices = v = np.zeros(8, dtype=kn5.VERTEX_DTYPE)
  v['pos'][:,:2] = [[-1,-1],[1,-1],[1,1],[-1,1]]*2
  v['pos'][4:,2] = -.02
  v['normal'][:4,2], v['normal'][4:,2] = 1, -1
  v['tangent'][:,0] = 1
  mesh.indices = np.array([0,1,2, 4,6,5, 4,7,6, 0,2,3], dtype='<u2')
  mat = model.materials[0]
  mat.shader = 'ksPerPixelSimpleRefl'
  mat.blend = kn5.BLEND_ALPHA
  mat.set_prop('ksDiffuse', 0)
  mat.set_prop('ksAmbient', 0)
  texture = BytesIO()
  Image.new('RGBA',(16,16),(40,40,40,128)).save(texture,'DDS')
  model.textures[0].data = texture.getvalue()
  with _renderer(model, tmp_path) as draw:
    for eye in ([0,0,3], [0,0,-3]):
      req = dict(width=256, height=256, selected=-1, fov=.85, exposure=1.,
                 eye=eye, target=[0,0,0], pick=[.4,.5])
      _, front = draw(req)
      _, both = draw(dict(req, cull=False))
      for image in (front, both):
        np.testing.assert_allclose(image[128,94,:3], image[128,161,:3], atol=2)
      assert int(front[128,94,0]) > int(both[128,94,0])+10


@d3d11
def test_environment_rotation_exposure_and_recovery(model,tmp_path):
  from acsdk import hdri
  # A red sky on one side and green on the other. The panel reflects +Z
  # while the background is viewed along -Z, across the longitude seam.
  path = tmp_path/'sky.hdr'
  red,green = bytes([128,0,0,128]),bytes([0,128,0,128])
  path.write_bytes(b'#?RADIANCE\nFORMAT=32-bit_rle_rgbe\n\n-Y 16 +X 32\n'
                   +(green*8+red*16+green*8)*16)
  prepared = hdri.prepare(path)
  mesh = model.root.children[0]
  mesh.vertices['pos'] = [[-1,-1,0],[1,-1,0],[0,1,0]]
  mesh.vertices['normal'] = [0,0,1]
  mesh.vertices['tangent'] = [1,0,0]
  mat = model.materials[0]
  mat.shader = 'ksPerPixelReflection'
  for k,v in dict(ksAmbient=0,ksDiffuse=0,ksSpecular=0,ksSpecularEXP=20,
                  fresnelC=.8,fresnelMaxLevel=.8).items():
    mat.set_prop(k,v)
  req = dict(width=256,height=256,selected=-1,eye=[0,0,3],target=[0,0,0],
             fov=1.,exposure=1.,pick=[.5,.5])
  with _renderer(model,tmp_path) as draw:
    _,base = draw(req)
    sky = dict(req,hdri=prepared[1])
    result,first = draw(sky)
    assert not result['hdriError']
    _,turned = draw(dict(sky,hdriYaw=180))
    assert first[10,128,1] > 80 and turned[10,128,0] > 80
    assert first[128,128,0] > 50 and turned[128,128,1] > 50
    _,dim = draw(dict(sky,hdriGain=.25))
    assert dim[10,128,1] < first[10,128,1] and dim[128,128,0] < first[128,128,0]
    _,hidden = draw(dict(sky,hdriBackground=False))
    np.testing.assert_array_equal(hidden[128,128],first[128,128])
    np.testing.assert_array_equal(hidden[10,128],base[10,128])
    _,dark = draw(dict(sky,reflections=0))
    np.testing.assert_array_equal(dark[10,128],first[10,128])
    assert dark[128,128,0] < first[128,128,0]
    _,full = draw(dict(sky,hdriYaw=360))
    np.testing.assert_array_equal(first,full)
    result,fallback = draw(dict(sky,hdri=str(tmp_path/'missing.bin')))
    assert result['hdriError']
    np.testing.assert_array_equal(first,fallback)
    _,reset = draw(req)
    np.testing.assert_array_equal(base,reset)


@d3d11
def test_reflection_continuity(model, tmp_path):
  # Vary the normal gradient on one side of a shared edge. The reflected
  # colour should remain continuous even when the mip derivatives differ.
  mesh = model.root.children[0]
  mesh.vertices = v = np.zeros(6, dtype=kn5.VERTEX_DTYPE)
  v['pos'] = [[x,y,0] for x in (-1,0,1) for y in (-1,1)]
  v['normal'][:2] = [-.9,.18,.397]
  v['normal'][2:] = [0,.18,.984]
  v['tangent'][:,0] = 1
  mesh.indices = np.array([0,2,3, 0,3,1, 2,4,5, 2,5,3], dtype='<u2')
  mat = model.materials[0]
  mat.shader = 'ksPerPixelReflection'
  for key, value in [('ksDiffuse',0), ('ksAmbient',0), ('ksSpecularEXP',17.4),
                     ('fresnelC',.6), ('fresnelMaxLevel',.6)]:
    mat.set_prop(key, value)
  with _renderer(model, tmp_path) as draw:
    req = dict(width=256, height=256, selected=-1, fov=1.3, exposure=1.,
               eye=[0,0,6], target=[0,0,0], pick=[.45,.5])
    _, image = draw(req)
    red = image[105:151,105:151,0].astype(int)
    assert np.ptp(red) > 40  # The highlight is still present.
    assert np.mean(np.abs(red[:,22]-red[:,23])) < 6
    # At close range the two sides used to pick different mip levels.
    close = dict(req, eye=[0,0,3], fov=.27)
    _, zoom = draw(close)
    np.testing.assert_allclose(zoom[100:156,127,:3], zoom[100:156,128,:3], atol=3)
    _, day = draw(dict(close, lighting=1))
    assert np.abs(day[100:156,128,:3].astype(int)-zoom[100:156,128,:3]).mean() > 5
    _, studio = draw(close)
    np.testing.assert_array_equal(studio, zoom)
    _, dark = draw(dict(close,reflections=0.))
    assert int(zoom[128,128,0]) > int(dark[128,128,0])+50
    _, night = draw(dict(close,lighting=2))
    assert not np.array_equal(night,zoom)
    _, legacy = draw(dict(close,filmic=False))
    assert not np.array_equal(legacy,zoom)
    _, reset = draw(close)
    np.testing.assert_array_equal(reset,zoom)
    change = dict(id=0, name='ksSpecularEXP', a=110, c=[0,0,0])
    _, glossy = draw(dict(close, changes=[change]))
    assert np.abs(glossy[100:156,128,:3].astype(int)-zoom[100:156,128,:3]).mean() > 3
    _, restored = draw(dict(close, changes=[dict(change, a=17.4)]))
    np.testing.assert_array_equal(restored, zoom)


@d3d11
def test_alpha_caster_and_ground_penumbra(model, tmp_path):
  # Look over the culled back of an upright panel towards its ground shadow.
  panel = model.root.children[0]
  panel.vertices['pos'] = [[-1,-1,0],[1,-1,0],[0,1,.65]]
  panel.vertices['normal'] = [0,0,1]
  panel.vertices['tangent'] = [1,0,0]
  panel.cast_shadows = True
  mat = model.materials[0]
  mat.shader = 'ksPerPixelAT_NM'
  mat.alpha_tested = True
  mat.blend = kn5.BLEND_ALPHA
  mat.set_prop('ksAlphaRef',.5)
  buf = BytesIO()
  Image.new('RGBA',(8,8),(255,255,255,190)).save(buf,'DDS')
  model.textures[0].data = buf.getvalue()
  req = dict(width=256,height=256,selected=-1,fov=.9,exposure=1,ground=True,
             eye=[0,2,-3],target=[0,-.55,0],shadows=True,cull=True)
  with _renderer(model,tmp_path) as draw:
    _, hard = draw(dict(req,softness=0),hit=-1)
    _, soft = draw(dict(req,softness=2),hit=-1)
    assert np.count_nonzero(hard!=soft)>50
    change = dict(id=0,name='ksAlphaRef',a=.9)
    _, holes = draw(dict(req,changes=[change]),hit=-1)
    assert np.count_nonzero(holes[:,:,0].astype(int)-soft[:,:,0]>5)>100
    _, restore = draw(dict(req,softness=2,changes=[dict(change,a=.5)]),hit=-1)
    np.testing.assert_array_equal(restore,soft)


@d3d11
def test_flat_normal_is_independent_of_tangent_direction(model, tmp_path):
  import copy
  # Rendering the same surface with reversed tangents emulates a UV seam.
  front = model.root.children[0]
  front.vertices['pos'] = [[-1,-1,0],[1,-1,0],[0,1,0]]
  front.vertices['normal'] = [0,.18,.984]
  front.vertices['tangent'] = [1,0,0]
  flipped = copy.deepcopy(front)
  flipped.name = 'Reversed'
  flipped.vertices['tangent'] *= -1
  model.root.children.append(flipped)
  mat = model.materials[0]
  mat.shader = 'ksPerPixelMultiMap'
  for key, value in [('ksDiffuse',0), ('ksAmbient',0), ('ksSpecular',0),
                     ('ksSpecularEXP',66), ('isAdditive',1), ('fresnelC',.6),
                     ('fresnelMaxLevel',.6)]:
    mat.set_prop(key, value)
  buf = BytesIO()
  Image.new('RGBA',(4,4),(255,255,255,255)).save(buf,'DDS')
  model.textures[0].data = buf.getvalue()
  mat.set_texture('txMaps', 'Road.DDS')
  buf = BytesIO()
  Image.new('RGBA',(4,4),(128,128,255,255)).save(buf,'DDS')
  model.textures.append(kn5.Texture('surface.dds',buf.getvalue()))
  mat.set_texture('txNormal', 'surface.dds')
  req = dict(width=256, height=256, selected=-1, fov=.85, exposure=1.,
             eye=[0,0,3], target=[0,0,0], pick=[.5,.5])
  with _renderer(model, tmp_path) as draw:
    _, a = draw(dict(req, hidden=[1]))
    _, b = draw(dict(req, hidden=[0]), hit=1)
    np.testing.assert_array_equal(a, b)
    # A deliberately tilted replacement must still perturb the reflection.
    Image.new('RGBA',(4,4),(170,128,248,255)).save(tmp_path/'0.texture','DDS')
    _, tilted = draw(dict(req, hidden=[1], textures=['surface.dds']))
    assert np.abs(tilted[110:146,110:146,:3].astype(int)-a[110:146,110:146,:3]).mean() > 5
