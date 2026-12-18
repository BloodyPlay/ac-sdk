"""Compress source images only in the exported KN5, never the project."""
from collections import Counter
import io
import struct
from dataclasses import replace
from pathlib import Path

from PIL import Image


_RAW_DDS = {
  # Pixel format flags, FourCC, bits, red/green/blue/alpha masks.
  (0x41, 0, 32, 0xff, 0xff00, 0xff0000, 0xff000000): 'RGBA',
  (0x41, 0, 32, 0xff0000, 0xff00, 0xff, 0xff000000): 'BGRA',
  (0x40, 0, 24, 0xff, 0xff00, 0xff0000, 0): 'RGB',
  (0x40, 0, 24, 0xff0000, 0xff00, 0xff, 0): 'BGR',
}


def open_texture(data):
  """Use Pillow's native unpacker for tightly packed RGB and RGBA DDS."""
  image = Image.open(io.BytesIO(data))
  # Let Pillow validate dimensions and handle compressed, DX10 and unusual
  # masks. Its generic legacy RGB decoder loops over every pixel in Python.
  if (image.format == 'DDS' and image.mode in ('RGB', 'RGBA') and len(data) >= 128
      and struct.unpack_from('<I', data, 4)[0] == 124
      and struct.unpack_from('<I', data, 76)[0] == 32):
    order = _RAW_DDS.get(struct.unpack_from('<7I', data, 80))
    stride = len(image.mode) * image.width
    size = stride * image.height
    pitch = struct.unpack_from('<I', data, 20)[0]
    if order and pitch in (0, stride, size) and len(data) >= 128 + size:
      with image:
        result = Image.frombytes(image.mode, image.size, memoryview(data)[128:128+size], 'raw', order)
        result.format = 'DDS'
        return result
  return image


def encode(data):
  with Image.open(io.BytesIO(data)) as original:
    image = original.convert('RGBA')
  fmt = 'DXT1' if image.getextrema()[3][0] == 255 else 'DXT5'
  levels = []
  while True:
    stream = io.BytesIO()
    image.save(stream, 'DDS', pixel_format=fmt)
    block = stream.getvalue()
    if block[84:88] != fmt.encode():
      raise ValueError('This Pillow build cannot write ' + fmt)
    if not levels:
      header = bytearray(block[:128])
    levels.append(block[128:])
    if image.size == (1, 1):
      break
    # Filter channels independently: alpha often contains a separate map.
    size = tuple(max(1, n // 2) for n in image.size)
    image = Image.merge('RGBA', [band.resize(size, Image.Resampling.BOX)
                                 for band in image.split()])
  struct.pack_into('<I', header, 20, len(levels[0]))
  if len(levels) > 1:
    flags = struct.unpack_from('<I', header, 8)[0]
    struct.pack_into('<I', header, 8, flags | 0x20000)
    struct.pack_into('<I', header, 28, len(levels))
    struct.pack_into('<I', header, 108, 0x401008)  # texture, complex, mipmap
  return bytes(header) + b''.join(levels)


def prepare(model, folder=None):
  textures, renamed, notes = [], {}, []
  counts = Counter(t.name.lower() for t in model.textures)
  occupied = set(counts)
  skins, configs = set(), []
  if folder:
    skins = {f.name.lower() for f in (Path(folder) / 'skins').glob('*/*')}
    for ini in (Path(folder) / 'extension').glob('*.ini'):
      if ini.is_file():
        configs.append(ini.read_bytes().decode('utf8', 'replace').lower())
  occupied.update(skins)
  for t in model.textures:
    textures.append(t)
    if Path(t.name).suffix.lower() not in ('.png', '.tga', '.jpg', '.jpeg', '.bmp'):
      continue
    name = t.name.rsplit('.', 1)[0] + '.dds'
    key = t.name.lower()
    if (name.lower() in occupied or key in skins or counts[key] > 1 or
        any(key in cfg for cfg in configs)):
      notes.append(('warning', f'Kept {t.name}: texture name, CSP or skin conflict'))
      continue
    try:
      data = encode(t.data)
    except (OSError, ValueError, NotImplementedError) as exc:
      notes.append(('warning', f'Kept {t.name}: {exc}'))
      continue
    textures[-1] = replace(t, name=name, data=data)
    occupied.add(name.lower())
    renamed[t.name.lower()] = name
    notes.append(('info', f'{t.name} → {name} ({data[84:88].decode()}, mipmaps)'))
  if not renamed:
    return model, notes
  materials = [replace(m, samplers=[
    replace(s, texture=renamed.get(s.texture.lower(), s.texture))
    for s in m.samplers]) for m in model.materials]
  return replace(model, materials=materials, textures=textures), notes
