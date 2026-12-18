from io import BytesIO
from pathlib import Path

import numpy as np
import pytest

from acsdk import hdri


HEADER = b'#?RADIANCE\nFORMAT=32-bit_rle_rgbe\n\n'


def test_hdr_linear_rle_and_cache(tmp_path):
  path = tmp_path/'studio.hdr'
  row = bytes([2,2,0,8,136,128,136,64,136,32,136,130])
  path.write_bytes(HEADER+b'-Y 4 +X 8\n'+row*4)
  first = hdri.prepare(path)
  assert first is hdri.prepare(path)
  assert first[2:]==(8,4)
  rgba = np.fromfile(first[1],dtype='<f2',offset=40).reshape(4,8,4)
  np.testing.assert_array_equal(rgba[0,0],[2.,1.,.5,1.])
  path.write_bytes(HEADER+b'-Y 4 +X 8\n'+row*3)
  with pytest.raises(ValueError):
    hdri.prepare(path)
  assert Path(first[1]).is_file()


def test_hdr_orientation_and_legacy_repeat():
  red = bytes([128,0,0,129])
  green = bytes([0,128,0,129])
  repeat = bytes([1,1,1,2])
  data = HEADER+b'+Y 2 -X 4\n'+red+repeat+green+green+repeat+red
  image = hdri._radiance(BytesIO(data))
  np.testing.assert_array_equal(image[0,0],[1.,0.,0.])
  np.testing.assert_array_equal(image[0,-1],[0.,1.,0.])
  np.testing.assert_array_equal(image[-1,0],[0.,1.,0.])


@pytest.mark.parametrize('bad', [
    b'', b'-Y 8193 +X 16386\n', b'-Y 512 +X 512\n',
    b'-Y 4 +X 8\n\x02\x02\x00\x08\x00',
    b'-Y 4 +X 8\n\x02\x02\x00\x08\xff\x00',
    b'-Y 4 +X 8\n\x01\x01\x01\x05'])
def test_invalid_hdr(bad):
  with pytest.raises(ValueError):
    hdri._radiance(BytesIO(HEADER+bad))
