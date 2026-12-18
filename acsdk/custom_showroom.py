"""Local AcTools.Render adapter for Windows. No binaries ship with ac-sdk.

The 32-bit process uses a private snapshot of the editor scene. Never pass the
game installation as its working directory, output folder or model path.
"""
from __future__ import annotations

import copy
import hashlib
import io
import os
from pathlib import Path
import struct
import subprocess
import sys
import tempfile

import numpy as np
from PIL import Image

from . import kn5

SOURCES = Path(__file__).with_name('cm')
HOST = 'ShowroomHost.exe'
FRAME_BYTES = 4096 * 3072 * 4


def registered_cm():
  if sys.platform == 'win32':
    import winreg
    try:
      command = winreg.QueryValue(winreg.HKEY_CURRENT_USER, r'Software\Classes\acmanager\shell\open\command')
      if command.startswith('"'):
        path = Path(command.split('"')[1])
        if path.is_absolute() and path.is_file():
          return path
    except OSError:
      pass
  return None


def host_path():
  if sys.platform != 'win32':
    return None
  version = hashlib.sha256()
  for name in ('Dependencies.cs', 'ShowroomHost.cs'):
    version.update((SOURCES / name).read_bytes().replace(b'\r\n', b'\n'))
  return Path(os.environ.get('LOCALAPPDATA', Path.home()/'AppData/Local')) / 'AC SDK' / 'Showroom' / version.hexdigest()[:16] / HOST


def installed():
  exe = host_path()
  return exe is not None and exe.is_file()


def prepare(source=None):
  """Compile against the user's local CM dependencies, once per adapter version."""
  exe = host_path()
  if not exe:
    raise OSError('Custom Showroom requires Windows and Direct3D 11.')
  if source is None and exe.is_file():
    return exe
  cm = Path(source).resolve() if source else registered_cm()
  if cm is None or not cm.is_file():
    raise OSError('Content Manager not found. Run python -m acsdk.custom_showroom with the path to its EXE.')
  compiler = Path(os.environ['SystemRoot']) / 'Microsoft.NET/Framework/v4.0.30319/csc.exe'
  if not compiler.is_file():
    raise OSError('The .NET Framework 4.8 C# compiler is unavailable.')
  exe.parent.parent.mkdir(parents=True, exist_ok=True)
  with tempfile.TemporaryDirectory(dir=exe.parent.parent) as tmp:
    def run(*cmd):
      result = subprocess.run(cmd, check=False, capture_output=True, timeout=60, cwd=tmp,
                              creationflags=subprocess.CREATE_NO_WINDOW)
      if result.returncode:
        reason = (result.stdout + result.stderr).decode(errors='replace').strip()
        raise OSError(reason[:800] or 'Custom Showroom build failed.')
    flags = ['/nologo', '/target:exe', '/platform:x86', '/optimize+']
    run(compiler, *flags, SOURCES/'Dependencies.cs')
    run(Path(tmp)/'Dependencies.exe', cm)
    refs = ['AcTools', 'AcTools.Render', 'AcTools.ExtraKn5Utils', 'SlimDX', 'Newtonsoft.Json',
            'System.Drawing', 'System.Numerics', 'System.Windows.Forms']
    run(compiler, *flags, '/nowarn:0649', '/unsafe', *('/r:'+ref+'.dll' for ref in refs),
        SOURCES/'ShowroomHost.cs')
    # csc /platform:x86 defaults to 2 GiB. Our own freshly built helper needs
    # the full 32-bit address space for large cars and showroom KN5s together.
    # Equivalent to linking with /LARGEADDRESSAWARE. Leave CM binaries alone.
    binary = Path(tmp)/HOST
    image = bytearray(binary.read_bytes())
    header = struct.unpack_from('<I', image, 60)[0]
    if image[header:header+4] != b'PE\0\0':
      raise OSError('Invalid showroom host build')
    image[header + 22] |= 0x20
    binary.write_bytes(image)
    exe.parent.mkdir(exist_ok=True)
    for dll in Path(tmp).glob('*.dll'):
      os.replace(dll, exe.parent/dll.name)
    os.replace(Path(tmp)/HOST, exe)
  return exe


def snapshot(model):
  """Freeze mutable scene metadata. Mesh edit operations replace arrays on write."""
  keep = {}
  for n, _, _ in model.meshes():
    for a in (n.vertices, n.indices):
      if a is not None:
        keep[id(a)] = a
  result = copy.deepcopy(model, keep)
  # Exclude short empty slots, which the stock AcTools loader cannot read.
  result.empty_texture_slots = ()
  return result


def skin_files(model, directory):
  """Only use matching files in this skin, never paths from a sampler."""
  if not directory:
    return {}
  names = {t.name.casefold(): t.name for t in model.textures}
  paths = {}
  try:
    for f in Path(directory).iterdir():
      key = f.name.casefold()
      if key in names and f.is_file() and not f.is_symlink():
        paths[names[key]] = f
  except OSError:
    pass
  return paths


def write_scene(target, frozen, skins, car_folder=None):
  """Run on a worker. Original embedded data is kept, including DDS mip chains."""
  for tex in frozen.textures:
    path = skins.get(tex.name)
    if path:
      tex.data = path.read_bytes()
  # The native renderer looks for car shadows next to its input KN5.
  if car_folder:
    for name in ('body_shadow.png', *('tyre_%d_shadow.png' % i for i in range(4))):
      src = Path(car_folder)/name
      if src.is_file():
        (target.parent/name).write_bytes(src.read_bytes())
  kn5.write(frozen, target)


def material_state(model, source=None, preview=None):
  """Structural changes reload the KN5. Slider changes use CM's live API."""
  structure, values = [], {}
  for i, original in enumerate(model.materials):
    m = preview if preview is not None and original is source else original
    structure.append((m.name, m.shader, m.blend, m.alpha_tested, m.depth_mode,
                      tuple((s.name, s.slot, s.texture) for s in m.samplers),
                      tuple(p.name for p in m.properties)))
    for p in m.properties:
      values[i, p.name] = float(p.a), tuple(map(float, p.c))
  return structure, values


def colour_bytes(rgba, source):
  """Temporary picker override, including the alpha mask when present."""
  colour = tuple(round(255 * v) for v in rgba[:4])
  if len(rgba) > 4 and rgba[4]:
    from .dds import open_texture
    with open_texture(source) as im:
      mask = im.convert('RGBA').getchannel('A')
    image = Image.new('RGBA', mask.size, colour)
    image.putalpha(mask.point(lambda a: round(a * rgba[3])))
  else:
    image = Image.new('RGBA', (4,4), colour)
  buf = io.BytesIO()
  image.save(buf, 'DDS')
  return buf.getvalue()


def pose_delta(rest, pose, offset=None):
  """Row-vector transform relative to the unposed KN5, in world space."""
  transform = np.identity(4)
  if pose is not None:
    try:
      transform = np.linalg.solve(rest, pose)
    except np.linalg.LinAlgError:
      return None
  if offset is not None:
    transform[3,:3] += offset
  return transform.reshape(-1).tolist()


if __name__ == '__main__':
  print(prepare(sys.argv[1] if len(sys.argv) > 1 else None))
