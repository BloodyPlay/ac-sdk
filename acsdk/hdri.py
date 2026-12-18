"""Prepare private, linear RGBA16F panoramas outside the UI and DX11 host."""
from functools import lru_cache
import os
from pathlib import Path
import struct
import subprocess
import sys
import tempfile

import numpy as np


def _dimensions(w, h):
  if w < 2 or h < 1 or w > 16384 or h > 8192 or abs(w-2*h) > min(2,h*.01):
    raise ValueError(f'Expected a 2:1 panorama up to 16384 × 8192, got {w} × {h}.')
  return max(1, (w+4095)//4096, (h+2047)//2048)


def _scanline(fp, width):
  """Radiance planar RLE and older interleaved RGBE with repeat markers."""
  first = fp.read(4)
  if len(first) != 4:
    raise ValueError('Truncated HDR scanline.')
  if width >= 8 and first[:2] == b'\x02\x02' and first[2] < 128:
    if int.from_bytes(first[2:], 'big') != width:
      raise ValueError('Invalid HDR scanline width.')
    row = bytearray()
    for channel in range(4):
      end = (channel+1)*width
      while len(row) < end:
        count = fp.read(1)
        if not count or not count[0]:
          raise ValueError('Invalid HDR run.')
        n = count[0]
        data = fp.read(1)*(n-128) if n > 128 else fp.read(n)
        if len(data) != (n-128 if n > 128 else n) or len(row)+len(data) > end:
          raise ValueError('Truncated or oversized HDR run.')
        row.extend(data)
    return np.frombuffer(row, np.uint8).reshape(4, width).T
  row = bytearray()
  shift = 0
  pixel = first
  while True:
    if len(pixel) != 4:
      raise ValueError('Truncated HDR pixels.')
    if pixel[:3] == b'\x01\x01\x01':
      count = pixel[3] << shift
      if not row or shift > 16 or len(row)+4*count > width*4:
        raise ValueError('Invalid HDR repeat.')
      row.extend(row[-4:]*count)
      shift += 8
    else:
      row.extend(pixel)
      shift = 0
    if len(row) == width*4:
      return np.frombuffer(row, np.uint8).reshape(width, 4)
    pixel = fp.read(4)


def _radiance(fp):
  if fp.readline(256).strip() not in (b'#?RADIANCE', b'#?RGBE'):
    raise ValueError('Missing Radiance HDR signature.')
  for _ in range(256):
    line = fp.readline(4096).strip()
    if not line:
      break
    if line.startswith(b'FORMAT=') and line != b'FORMAT=32-bit_rle_rgbe':
      raise ValueError('Only Radiance RGBE is supported.')
  fields = fp.readline(256).split()
  if len(fields)!=4 or fields[0] not in (b'-Y', b'+Y') or fields[2] not in (b'+X', b'-X'):
    raise ValueError('Invalid HDR resolution. Expected Y then X.')
  h, w = int(fields[1]), int(fields[3])
  step = _dimensions(w,h)
  # Reduce in linear light while streaming. Never expand a 16K source in RAM.
  image = np.empty(((h+step-1)//step, (w+step-1)//step, 3), np.float32)
  scales = np.exp2(np.arange(256,dtype=np.float32)-136)
  scales[0] = 0
  block = np.empty((step,w,3), np.float32)
  for y in range(h):
    row = _scanline(fp,w)
    np.multiply(row[:,:3],scales[row[:,3],None],out=block[y%step])
    if y%step == step-1 or y == h-1:
      n = y%step+1
      dst = image[y//step]
      if step == 1:
        dst[:] = block[0]
      else:
        dst[:] = np.add.reduceat(block[:n].sum(axis=0), np.arange(0,w,step), axis=0)
        dst /= n*step
        if w%step:
          dst[-1] *= step/(w%step)
  if fields[0] == b'+Y':
    image = image[::-1]
  if fields[2] == b'-X':
    image = image[:,::-1]
  return image


def _exr(path):
  import OpenEXR
  with OpenEXR.File(str(path), header_only=True) as meta:
    header = meta.header()
    lo, hi = header['dataWindow']
    w, h = (int(b)-int(a)+1 for a,b in zip(lo,hi))
    step = _dimensions(w,h)
    if (len(meta.parts)!=1 or len(header['channels'])>4 or
        header['type'] not in (OpenEXR.scanlineimage, OpenEXR.tiledimage)):
      raise ValueError('Expected a single RGB or RGBA image.')
  with OpenEXR.File(str(path)) as exr:
    rgb = exr.channels().get('RGB') or exr.channels().get('RGBA')
    if rgb is None or rgb.pixels.shape[:2] != (h,w):
      raise ValueError('EXR requires full-resolution RGB channels.')
    src = rgb.pixels[:,:,:3]
    if step==1:
      return src.astype(np.float32)
    image = np.empty(((h+step-1)//step, (w+step-1)//step, 3), np.float32)
    for y in range(0,h,step):
      line = src[y:y+step].mean(axis=0,dtype=np.float32)
      image[y//step] = np.add.reduceat(line,np.arange(0,w,step),axis=0)/step
      if w%step:
        image[y//step,-1] *= step/(w%step)
    return image


def _write(image, target):
  h,w = image.shape[:2]
  np.nan_to_num(image,copy=False,nan=0.,posinf=65504.,neginf=0.)
  np.clip(image,0,65504,out=image)
  # Estimate the ambient tint and the strongest upper-hemisphere direction
  # for the original game shaders' ambient + single sun lighting model.
  stride = max(1,w//512)
  sky = image[:max(1,h//2):stride,::stride]
  phi = (np.arange(sky.shape[0])*stride+.5)*np.pi/h
  weights = np.sin(phi)
  ambient = np.average(sky.mean(axis=1),axis=0,weights=weights)
  lum = sky @ np.array([.2126,.7152,.0722],dtype=np.float32)
  y,x = np.unravel_index(lum.argmax(),lum.shape)
  azimuth = ((x*stride+.5)/w-.5)*2*np.pi
  altitude = np.clip(np.pi/2-phi[y],.23,1.48)
  key = sky[y,x]/max(lum[y,x],.001)
  with target.open('wb') as fp:
    fp.write(struct.pack('<II8f',w,h,*ambient,azimuth,altitude,*key))
    rgba = np.ones((w,4),dtype='<f2')
    for row in image:
      rgba[:,:3] = row
      fp.write(rgba.tobytes())


def _blender_python():
  """Use only locally installed runtimes, never search the car or HDRI folder."""
  if sys.platform!='win32':
    return
  import winreg
  roots = list((Path(os.environ['ProgramFiles'])/'Blender Foundation').glob('Blender *'))
  try:
    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r'Software\Valve\Steam') as key:
      roots.append(Path(winreg.QueryValueEx(key,'SteamPath')[0])/'steamapps/common/Blender')
  except OSError:
    pass
  for root in reversed(roots):
    for exe in sorted(root.glob('*/python/bin/python.exe'), reverse=True):
      if any((exe.parents[1]/'lib/site-packages').glob('OpenEXR*.pyd')):
        return exe


@lru_cache(maxsize=3)
def _decode(path, size, modified):
  folder = tempfile.TemporaryDirectory(prefix='acsdk-hdri-',ignore_cleanup_errors=True)
  target = Path(folder.name)/'environment.bin'
  try:
    if path.suffix.lower()=='.hdr':
      with path.open('rb') as fp:
        _write(_radiance(fp),target)
    elif path.suffix.lower()=='.exr':
      # Isolate native EXR decoding. Blender's module can target a different
      # Python ABI from the editor, so run it with its own interpreter.
      import importlib.util
      exe = (Path(sys.executable) if importlib.util.find_spec('OpenEXR') else _blender_python())
      if not exe:
        raise ValueError('EXR requires OpenEXR 3.3+ or Blender with OpenEXR. You can also use .hdr.')
      result = subprocess.run([exe,'-I','-B',Path(__file__).resolve(),path,target],
                              cwd=folder.name,capture_output=True,timeout=90,
                              creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
      if result.returncode:
        reason = result.stderr.decode(errors='replace').strip().splitlines()
        raise ValueError(reason[-1][:200] if reason else 'EXR decoder failed.')
    else:
      raise ValueError('Choose a Radiance .hdr or OpenEXR .exr panorama.')
    with target.open('rb') as fp:
      w,h = struct.unpack('<II',fp.read(8))
    return folder, str(target), w, h
  except Exception:
    folder.cleanup()
    raise


def prepare(filename):
  path = Path(filename).resolve(strict=True)
  stat = path.stat()
  return _decode(path, stat.st_size, stat.st_mtime_ns)


if __name__=='__main__':
  exe = Path(sys.executable)
  if sys.platform=='win32' and exe.parent.name=='bin' and exe.parents[1].name=='python':
    dlls = os.add_dll_directory(str(exe.parents[3]))
  _write(_exr(Path(sys.argv[1])),Path(sys.argv[2]))
