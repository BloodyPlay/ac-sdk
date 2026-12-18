"""AC Native quality and performance options.

Rendered with the real D3D11 host, like the screen-space shadow tests in
test_ac_native.py. Each test states what the previous renderer got wrong.
"""
import copy
from io import BytesIO

import numpy as np
from PIL import Image

from acsdk import kn5
from tests.test_ac_native import _renderer, d3d11


def _texture(model, grey):
  buf = BytesIO()
  Image.new('RGB', (4,4), (grey,)*3).save(buf, 'DDS')
  model.textures[0].data = buf.getvalue()


def _quad(mesh, pts, normal):
  mesh.vertices = v = np.zeros(4, dtype=kn5.VERTEX_DTYPE)
  v['pos'] = pts
  v['normal'] = normal
  v['tangent'] = [1,0,0]
  mesh.indices = np.array([0,1,2,0,2,3], dtype='<u2')
  mesh.cast_shadows = False
  return mesh


def _add(model, name, pts, normal):
  mesh = copy.deepcopy(model.root.children[0])
  mesh.name = name
  model.root.children.append(_quad(mesh, pts, normal))
  return mesh


def _trim(model):
  """A strip 25 mm above a panel: short contact shadow, AO under its edge."""
  _quad(model.root.children[0], [[-.45,-.45,0],[.45,-.45,0],[.45,.45,0],[-.45,.45,0]], [0,0,1])
  _add(model, 'Trim', [[-.23,0,.025],[.23,0,.025],[.23,.14,.025],[-.23,.14,.025]], [0,0,1])
  _texture(model, 130)


def _strip(model, segments, radius, degrees, length, concave=False):
  """Smooth-shaded, faceted arc (a cylinder piece along Z)."""
  mesh = model.root.children[0]
  a = np.radians(np.linspace(-degrees, degrees, segments+1))
  pos, nor = [], []
  for t in a:
    s, c = np.sin(t), np.cos(t)
    for z in (-length, length):
      pos.append([radius*s, (radius*c-radius)*(-1 if concave else 1), z])
      nor.append([-s if concave else s, c, 0])
  mesh.vertices = v = np.zeros(len(pos), dtype=kn5.VERTEX_DTYPE)
  v['pos'] = pos
  v['normal'] = nor
  v['tangent'] = [0,0,1]
  mesh.indices = np.array([[i,i+1,i+2,i+1,i+3,i+2] for i in range(0,2*segments,2)], dtype='<u2').ravel()
  mesh.cast_shadows = False
  _texture(model, 140)


def _shade(draw, req, **kw):
  """Darkening by the screen-space effects, grey levels per pixel."""
  base = draw(req, -1)[1][:,:,:3].astype(int)
  data, image = draw(dict(req, **kw), -1)
  return data, (base-image[:,:,:3]).mean(axis=2)


# 18. Grazing angles -------------------------------------------------------

@d3d11
def test_no_false_shadows_at_grazing_angles(model, tmp_path):
  # A half cylinder seen from the side and a gently curved, faceted roof
  # seen almost edge-on. Neither has a concave corner, so AO and contact
  # shadows must stay (almost) zero. The previous fixed depth bias darkened
  # the silhouette band by up to 30 and the roof facets by 14 grey levels.
  _strip(model, 40, .5, 90, 1.6)
  req = dict(width=320,height=240,selected=-1,fov=.85,exposure=1,shadows=True,cull=False,
             eye=[0,-.25,4],target=[0,-.25,0])
  with _renderer(model, tmp_path) as draw:
    for height in (-.25, 0, .25, .5, .75):
      req.update(eye=[0,height,4],target=[0,height,0])
      for kw in (dict(ssao=1,contact=1), dict(ssao=1,contact=1,halfAO=True)):
        shade = _shade(draw, req, **kw)[1]
        assert shade.max() < 10, (height,kw)
        assert shade.mean() < .01, (height,kw)


@d3d11
def test_no_false_ao_on_grazing_facets(model, tmp_path):
  _strip(model, 14, 4., 14, 3.)
  req = dict(width=320,height=240,selected=-1,fov=.85,exposure=1,shadows=True,cull=False,
             eye=[0,.12,4.5],target=[0,0,-2])
  with _renderer(model, tmp_path) as draw:
    shade = _shade(draw, req, ssao=1)[1]
    assert shade.max() < 9 and shade.mean() < .002


# 13. Adaptive contact shadows ---------------------------------------------

@d3d11
def test_contact_shadow_adapts_to_distance(model, tmp_path):
  # Seen from 4 m a 5 cm ray covers a few pixels and a pixel covers 4 cm of
  # depth. A fixed 22 % thickness (11 mm) stepped through the 25 mm trim
  # and the shadow vanished. Thickness now follows the pixel footprint.
  _trim(model)
  req = dict(width=257,height=257,selected=-1,fov=.85,exposure=1,shadows=True,
             eye=[0,0,4],target=[0,0,0],contactLength=.05)
  with _renderer(model, tmp_path) as draw:
    shade = _shade(draw, req, contact=1)[1]
    assert shade[128:136,113:143].mean() > 1.5
    # The shadow stays near the lower and side edges of the trim.
    assert shade[:110].max() == 0 and shade[140:].max() == 0
    # Under one and a half pixels a ray resolves nothing: no work, no shade.
    far = dict(req, eye=[0,0,8], contactLength=.02)
    assert _shade(draw, far, contact=1)[1].max() == 0
    # Close up, long rays still find the trim (more steps, not fewer).
    near = dict(req, eye=[0,0,1.25], contactLength=.5)
    assert _shade(draw, near, contact=1)[1][128:150,100:157].mean() > 12


# 14. MSAA resolve ---------------------------------------------------------

@d3d11
def test_msaa_silhouette_keeps_background_occlusion(model, tmp_path):
  # A wall seen from above: its top edge lies over the occluded floor next
  # to its far side. With 4x MSAA the old resolve took the nearest of four
  # samples, so a pixel mostly covered by floor got the wall's AO (none):
  # a light seam along the silhouette. Now each sample keeps its surface.
  _quad(model.root.children[0], [[-1,0,1],[1,0,1],[1,0,-1],[-1,0,-1]], [0,1,0])
  _add(model, 'Wall', [[-.5,0,0],[.5,0,0],[.5,.3,0],[-.5,.3,0]], [0,0,1])
  _texture(model, 150)
  req = dict(width=256,height=256,selected=-1,eye=[0,3,.6],target=[0,0,0],fov=.5,exposure=1,
             shadows=True,cull=False,aoRadius=.24)
  with _renderer(model, tmp_path) as draw:
    data, base = draw(req, -1)
    if data['msaa'] < 2:
      return
    column = base[:,128,:3].mean(axis=1)
    shade = _shade(draw, req, ssao=1.5)[1][:,128]
    floor, wall = column[100], column[122]
    assert floor - wall > 20
    edge = next(r for r in range(100,125) if column[r] < floor-2)
    assert wall < column[edge] < floor
    # Coverage-weighted: the floor's share of the pixel keeps the floor AO.
    share = (column[edge]-wall)/(floor-wall)
    expected = share*shade[edge-1]
    assert shade[edge-1] > 8 and expected > 2
    assert .6*expected <= shade[edge] <= 1.4*expected+1


# 11. Half-resolution SSAO -------------------------------------------------

@d3d11
def test_half_resolution_ao(model, tmp_path):
  _trim(model)
  req = dict(width=257,height=257,selected=-1,eye=[0,0,1.25],target=[0,0,0],
             fov=.85,exposure=1,shadows=True)
  with _renderer(model, tmp_path) as draw:
    base = draw(req, -1)[1][:,:,:3].astype(int)
    def shade(**kw):
      return (base-draw(dict(req,**kw),-1)[1][:,:,:3]).mean(axis=2)
    full, half = shade(ssao=1), shade(ssao=1,halfAO=True)
    region = (slice(126,142), slice(100,157))
    assert not np.array_equal(half, full)
    assert .6 < half[region].mean()/full[region].mean() < 1.4
    # Depth/normal-aware upsampling: nothing bleeds past the panel edges
    # or onto the trim face away from its edges.
    assert half[185:].max() == 0 and half[:12].max() == 0
    # Contact shadows stay at full resolution: the same thin band.
    both, half_both = shade(ssao=1,contact=1), shade(ssao=1,contact=1,halfAO=True)
    assert np.abs(half_both-both)[128:140].mean() < 2.5
    # Off by default: the regular image is unchanged.
    np.testing.assert_array_equal(shade(ssao=1,halfAO=False), full)
    _, tiny = draw(dict(req,ssao=1,contact=1,halfAO=True,width=1,height=1),-1)
    assert tiny.shape == (1,1,4) and tiny[0,0,3] == 255
    # Odd and tiny sizes allocate their own half targets.
    draw(dict(req,ssao=1,contact=1,halfAO=True,width=101,height=77), -1)
    np.testing.assert_array_equal(shade(ssao=1,halfAO=True), half)


# 12. Temporal accumulation ------------------------------------------------

@d3d11
def test_temporal_ao_history_and_resets(model, tmp_path):
  _trim(model)
  req = dict(width=257,height=257,selected=-1,eye=[0,0,1.25],target=[0,0,0],
             fov=.85,exposure=1,shadows=True,ssao=1,contact=1)
  with _renderer(model, tmp_path) as draw:
    def frame(**kw):
      data, image = draw(dict(req,**kw), -1)
      return data, image[:,:,:3].astype(int)
    _, normal = frame()
    data, again = frame()
    assert data['aoFrames'] == 0
    np.testing.assert_array_equal(again, normal)
    # The first frame of a history is the regular frame, bit for bit.
    data, first = frame(temporalAO=True)
    assert data['aoFrames'] == 1
    np.testing.assert_array_equal(first, normal)
    frames = [frame(temporalAO=True) for _ in range(7)]
    assert [d['aoFrames'] for d,_ in frames] == list(range(2,9))
    accumulated = frames[-1][1]
    assert np.abs(accumulated-normal).mean() > 0
    assert np.abs(accumulated-normal).mean() < 1.5
    # Settings, geometry visibility, pose, resize, wire and switching off
    # all restart the history from the regular frame.
    for kw in (dict(aoRadius=.2), dict(hidden=[]), dict(pose={}), dict(halfAO=True), dict(width=200)):
      ref_kw = {k:v for k,v in kw.items() if k not in ('hidden','pose')}
      frame(temporalAO=True)
      data, image = frame(temporalAO=True, **kw)
      assert data['aoFrames'] == 1, kw
      _, ref = frame(**ref_kw)
      np.testing.assert_array_equal(image, ref)
      frame(temporalAO=True)  # back to the defaults, again a reset
    data, _ = frame(temporalAO=True, wire=True)
    assert data['aoFrames'] == 0
    assert frame(temporalAO=True)[0]['aoFrames'] == 1
    assert frame(temporalAO=True)[0]['aoFrames'] == 2
    assert frame()[0]['aoFrames'] == 0
    assert frame(temporalAO=True)[0]['aoFrames'] == 1
    # Camera motion continues the history: reprojected, not restarted.
    frame(temporalAO=True)
    moved = dict(eye=[.03,.02,1.24])
    data, image = frame(temporalAO=True, **moved)
    assert data['aoFrames'] == 3
    _, ref = frame(**moved)
    assert 0 < np.abs(image-ref).mean() < 1.5
    # Reprojection must not drag the trim's shadow along: still in place.
    assert np.abs(image-ref)[150:].max() <= 3


@d3d11
def test_temporal_ao_reduces_noise(model, tmp_path):
  # A noisy, rotated sampling pattern averages out over the history.
  _strip(model, 20, 1., 60, .8, concave=True)
  req = dict(width=240,height=240,selected=-1,eye=[0,1.2,1.6],target=[0,.2,0],fov=.9,
             exposure=1,shadows=True,cull=False,ssao=1.5,aoRadius=.3)
  with _renderer(model, tmp_path) as draw:
    def frame(**kw):
      return draw(dict(req,**kw),-1)[1][:,:,:3].astype(float).mean(axis=2)
    single = frame(temporalAO=True)
    for _ in range(14):
      accumulated = frame(temporalAO=True)
    def roughness(image):
      lap = image[1:-1,1:-1]*4-image[:-2,1:-1]-image[2:,1:-1]-image[1:-1,:-2]-image[1:-1,2:]
      return np.abs(lap).mean()
    assert roughness(accumulated) < roughness(single)


# 15-17. Culling and instancing --------------------------------------------

def _node(model, mesh, offset):
  matrix = np.eye(4)
  matrix[3,:3] = offset  # row-vector KN5 matrices: translation in row 3
  node = kn5.Node(kn5.NODE, f'N{len(model.root.children)}', children=[mesh], matrix=matrix)
  model.root.children.append(node)
  return node


def _stage(model):
  """A caster high above the studio floor, toward the sun. A small patch at
  floor level, away from the view, sets the floor height. The studio floor
  samples the same shadow map as the car (BackdropPS)."""
  _quad(model.root.children[0], [[-1.2,0,-1],[-1,0,-1],[-1,0,-1.2],[-1.2,0,-1.2]], [0,1,0])
  _texture(model, 160)
  caster = _add(model, 'Caster', [[-.2,0,.2],[.2,0,.2],[.2,0,-.2],[-.2,0,-.2]], [0,1,0])
  caster.cast_shadows = True
  model.root.children.pop()
  _node(model, caster, [.57,1.5,.42])
  return caster


@d3d11
def test_frustum_culling_keeps_offscreen_shadows(model, tmp_path):
  _stage(model)
  behind = _add(model, 'Behind', [[-.3,0,.3],[.3,0,.3],[.3,0,-.3],[-.3,0,-.3]], [0,1,0])
  model.root.children.pop()
  _node(model, behind, [0,.5,4])
  visible = _add(model, 'Visible', [[-.1,0,.1],[.1,0,.1],[.1,0,-.1],[-.1,0,-.1]], [0,1,0])
  model.root.children.pop()
  _node(model, visible, [.25,.05,.1])
  req = dict(width=200,height=160,selected=-1,eye=[0,1.2,1.2],target=[0,0,0],fov=.5,
             exposure=1,shadows=True,ground=True,cull=False)
  with _renderer(model, tmp_path) as draw:
    data, culled = draw(req, -1)
    stats = data['stats']
    # The floor patch, the caster above the camera and the part behind it
    # are skipped...
    assert stats['frustumCulled'] == 3 and stats['drawn'] == 1
    data, every = draw(dict(req, frustum=False), -1)
    assert data['stats']['frustumCulled'] == 0 and data['stats']['drawn'] == 4
    # ...but the image is the same, including the off-screen caster's shadow.
    np.testing.assert_array_equal(culled, every)
    data, unshadowed = draw(dict(req, hidden=[1]), -1)
    assert data['stats']['frustumCulled'] == 2
    assert np.abs(unshadowed[:,:,:3].astype(int)-culled[:,:,:3]).max() > 20
    # Close-up: the near plane cuts through a part's box. Still drawn.
    close = dict(req, eye=[.25,.06,.35], target=[.25,.05,-1], hidden=[])
    data, image = draw(close, -1)
    assert data['stats']['drawn'] >= 1
    np.testing.assert_array_equal(image, draw(dict(close, frustum=False), -1)[1])


@d3d11
def test_occlusion_culling_never_hides_visible_parts(model, tmp_path):
  # A box-shaped part hidden behind a wall. Culled after one frame; when
  # the camera or an animation reveals it, it is drawn in that same frame.
  _quad(model.root.children[0], [[-.6,0,0],[.6,0,0],[.6,.8,0],[-.6,.8,0]], [0,0,1])
  _texture(model, 120)
  part = _add(model, 'Part', [[-.2,.2,-.5],[.2,.2,-.5],[.2,.5,-.5],[-.2,.5,-.5]], [0,0,1])
  req = dict(width=200,height=160,selected=-1,eye=[0,.4,2],target=[0,.4,0],fov=.6,
             exposure=1,shadows=False,cull=False,occlusionCull=True)
  with _renderer(model, tmp_path) as draw:
    frames = []
    def same(**kw):
      data, image = draw(dict(req, **kw), -1)
      frames.append((kw,image))
      return data['stats']
    first = same()
    assert first['occlusionTested'] == 2 and first['drawn'] == 2
    # The next matching frame consumes the results without new GPU queries.
    second = same()
    assert second['occlusionTested'] == 0 and second['occlusionCulled'] == 1
    assert second['drawn'] == 1
    assert same()['occlusionCulled'] == 1
    # Moving the camera discards all previous answers before the first draw.
    side = same(eye=[1.6,.4,-1.2])
    assert side['occlusionTested'] == 2 and side['occlusionCulled'] == 0 and side['drawn'] == 2
    same()
    assert same()['occlusionCulled'] == 1
    assert same(hidden=[0])['drawn'] == 1
    assert same(hidden=[])['drawn'] == 2
    assert same()['occlusionCulled'] == 1
    # An animation moves the part out from behind the wall.
    pose = {1: [1,0,0,0, 0,1,0,0, 0,0,1,0, .85,0,0,1]}
    moved = same(pose=pose)
    assert moved['occlusionCulled'] == 0 and moved['drawn'] == 2
    # The camera inside a part's box (near plane): never tested, drawn.
    inside = same(pose={}, eye=[0,.35,-.5], target=[0,.35,-2])
    assert inside['occlusionCulled'] == 0
    # Replay the identical sequence without culling as a pixel reference.
    for kw,image in frames:
      data, ref = draw(dict(req,occlusionCull=False,**kw), -1)
      assert data['stats']['occlusionTested'] == 0
      np.testing.assert_array_equal(image, ref)


@d3d11
def test_shadow_instancing_identical_geometry(model, tmp_path):
  # 70 copies of one caster (two batches of 64 + 6) at their own places,
  # a copy differing in one coordinate bit, and the floor. Shadow map and
  # image must match individual draws exactly.
  caster = _stage(model)
  model.root.children.pop()
  rng = np.random.default_rng(3)
  for i in range(70):
    mesh = copy.deepcopy(caster)
    mesh.name = f'Bolt{i}'
    _node(model, mesh, [rng.uniform(-1.2,1.6), rng.uniform(.6,1.4), rng.uniform(-1.2,1.2)])
  odd = copy.deepcopy(caster)
  odd.name = 'Odd'
  odd.vertices = odd.vertices.copy()
  odd.vertices['pos'][0,0] = np.nextafter(np.float32(odd.vertices['pos'][0,0]), np.float32(1))
  _node(model, odd, [0,1,0])
  req = dict(width=240,height=200,selected=-1,eye=[0,3.5,3],target=[0,0,0],fov=.9,
             exposure=1,shadows=True,ground=True,cull=False)
  with _renderer(model, tmp_path) as draw:
    data, batched = draw(req, -1)
    stats = data['stats']
    assert stats['shadowInstances'] == 70 and stats['instanceBatches'] == 2
    # Two batches and the odd copy (the floor patch does not cast).
    assert stats['shadowDraws'] == 3
    data, single = draw(dict(req, instancing=False), -1)
    assert data['stats']['shadowInstances'] == 0 and data['stats']['shadowDraws'] == 71
    np.testing.assert_array_equal(batched, single)
    # Individual transforms: moving one copy moves only its shadow.
    pose = {5: [1,0,0,0, 0,1,0,0, 0,0,1,0, .4,0,0,1]}
    _, moved = draw(dict(req, pose=pose), -1)
    _, moved_single = draw(dict(req, pose=pose, instancing=False), -1)
    np.testing.assert_array_equal(moved, moved_single)
    assert not np.array_equal(moved, batched)
