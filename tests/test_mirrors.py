from pathlib import Path
import numpy as np
import pytest

from acsdk import kn5, mirrors, studio_files


def test_binding_format_and_reindex():
  data = (b'\xef\xbb\xbf[HEADER]\r\nVERSION=3\r\n; left\r\n'
          b'[MIRROR_0]\r\nNAME=GLASS_L\r\n'
          b'[OTHER]\r\nNAME=Keep\r\n'
          b'[MIRROR_2] ; right\r\n NAME = GLASS_R ; old\r\nEXTRA=1\r\n')
  b = mirrors.Bindings(data)
  assert b.names==['GLASS_L','GLASS_R']
  changed = b.render(['GLASS_R','CENTRE'])
  assert b'[MIRROR_0] ; right\r\n NAME = GLASS_R ; old\r\nEXTRA=1\r\n' in changed
  assert b'[OTHER]\r\nNAME=Keep\r\n' in changed
  assert changed.startswith(b'\xef\xbb\xbf[HEADER]')
  assert mirrors.Bindings(changed).names==['GLASS_R','CENTRE']
  assert b.render(['GLASS_R']).count(b'MIRROR_')==1
  assert b.render([]).endswith(b'[OTHER]\r\nNAME=Keep\r\n')


def test_name_update_keeps_encoding():
  original = b'[MIRROR_0]\r\nNAME = Left  // caf\xe9'
  assert mirrors.Bindings(original).render(['Wing Glass'])==original.replace(b'Left',b'Wing Glass')
  assert mirrors.Bindings(None).render(['Left','Right'])==b'[MIRROR_0]\nNAME=Left\n\n[MIRROR_1]\nNAME=Right\n'
  with pytest.raises(ValueError):
    mirrors.Bindings(b'[MIRROR_0]\nNAME=1\nNAME=2\n')
  with pytest.raises(ValueError):
    mirrors.Bindings(b'[MIRROR_0]\nNAME=1\n[mirror_0]\nNAME=2\n')


@pytest.mark.parametrize('bad',[['x','X'],[''],['a;b'],['A\n[SECTION]'],['B//comment']])
def test_bad_names(bad):
  with pytest.raises(ValueError):
    mirrors.Bindings(None).render(bad)


def test_commit_backup_and_stale_file(tmp_path):
  ini = Path(tmp_path)/mirrors.FILE
  ini.parent.mkdir()
  ini.write_bytes(b'; original')
  snapshot = studio_files.snapshot(tmp_path,[mirrors.FILE])
  updates = {mirrors.FILE:mirrors.Bindings(ini.read_bytes()).render(['L'])}
  backup = studio_files.commit(tmp_path,updates,snapshot)
  assert (backup/mirrors.FILE).read_bytes()==b'; original'
  assert mirrors.Bindings(ini.read_bytes()).names==['L']
  ini.write_bytes(b'; other changes')
  with pytest.raises(ValueError):
    studio_files.commit(tmp_path,updates,snapshot)
  assert ini.read_bytes()==b'; other changes'


def test_eye():
  bounds = np.zeros(3),np.ones(3)
  eye,exact = mirrors.eyes(b'[GRAPHICS]\nDRIVEREYES=0.2, 1, -0.5 ; note',bounds)
  assert exact
  np.testing.assert_allclose(eye,[.2,1,-.5])
  for raw in (None,b'[GRAPHICS]\nDRIVEREYES=0, nan, 0',b'[GRAPHICS]\nDRIVEREYES=bad'):
    fallback,exact = mirrors.eyes(raw,bounds)
    assert not exact and np.isfinite(fallback).all()


def test_reflection_and_clipping():
  eye = np.array([0.,1.,-1.])
  vertices = np.zeros(4,dtype=kn5.VERTEX_DTYPE)
  vertices['pos'] = [[-.1,-.05,0],[.1,-.05,0],[.1,.05,0],[-.1,.05,0]]
  mesh = kn5.Node(kn5.MESH,'Glass',vertices=vertices,indices=np.array([0,1,2,2,3,0]))
  world = np.eye(4)
  world[3,1] = 1.
  glass = mirrors.Surface.fit(mesh,world,eye)
  np.testing.assert_allclose(glass.center,[0,1,0],atol=1.e-6)
  np.testing.assert_allclose(glass.axis,[0,0,-1])
  vp,virtual,outline,projector = glass.projection(eye,glass.axis,2)
  np.testing.assert_allclose(virtual,[0,1,1],atol=1.e-6)
  assert np.max(abs(outline))<1
  uv = np.column_stack((glass.points,np.ones(4)))@projector.T
  np.testing.assert_allclose(uv[:,:2]/uv[:,3:],outline,atol=1.e-6)
  # The left of the car (+X) stays on the driver's left in the reflection.
  assert (vp@np.array([.1,1,-5,1]))[0]<0
  assert (vp[2]+vp[3])@np.array([0,1,-.1,1])>0
  assert (vp[2]+vp[3])@np.array([0,1,.1,1])<0
  eye[0] = .45
  axis = mirrors.normal(*glass.rear_angles(eye))
  vp,virtual,outline,projector = glass.projection(eye,axis,2)
  uv = np.column_stack((glass.points,np.ones(4)))@projector.T
  np.testing.assert_allclose(uv[:,:2]/uv[:,3:],outline,atol=1.e-6)
  np.testing.assert_allclose(mirrors.unit(glass.center-virtual),
                             mirrors.unit(np.array([0,-.035,-1.])),atol=1.e-6)
  with pytest.raises(ValueError):
    glass.projection(glass.center,axis,2)
  with pytest.raises(ValueError):
    mirrors.Surface.fit(mesh,np.zeros((4,4)),eye)
