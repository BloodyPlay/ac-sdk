"""Command line entry point for ac-sdk."""

import argparse
import math
from pathlib import Path
import struct
import sys

from . import carbase, convert, datarepair, fbx, kn5, project
from .validate import validate


def _info(model):
  nodes = vertices = triangles = 0

  def visit(node, depth):
    nonlocal nodes, vertices, triangles
    nodes += 1
    detail = ''
    if node.is_mesh:
      vertices += len(node.vertices)
      triangles += len(node.indices) // 3
      detail = (f' ({len(node.vertices)} vertices, {len(node.indices) // 3} '
                f'triangles, material {node.material})')
    print('  ' * depth + node.name + detail)
    for child in node.children:
      visit(child, depth + 1)

  visit(model.root, 0)
  print(f'{nodes} nodes, {len(model.meshes())} meshes, {vertices} vertices, '
        f'{triangles} triangles')
  print(f'Materials ({len(model.materials)})')
  for i, mat in enumerate(model.materials):
    print(f'  {i} {mat.name} ({mat.shader})')
    for sampler in mat.samplers:
      print(f'    {sampler.name} = {sampler.texture}')
  print(f'Textures ({len(model.textures)})')
  for tex in model.textures:
    print(f'  {tex.name} ({len(tex.data)} bytes)')


def _run(args):
  if args.command == 'convert' or args.source.suffix.lower() == '.fbx':
    if args.command == 'validate':
      raise ValueError('validate requires a KN5 file')
    scene = fbx.load(str(args.source), force_up=args.up, scale_override=args.scale)
    model, notes = convert.scene_to_kn5(scene)
    for note in scene.warnings + notes:
      print(note, file=sys.stderr)
  else:
    model = kn5.read(args.source)

  if args.command == 'info':
    _info(model)
    return 0
  if args.command == 'convert':
    path = args.settings or project.settings_path(str(args.source))
    if args.settings or Path(path).is_file():
      settings = project.load(path)
      if not isinstance(settings, dict):
        raise ValueError(f'Missing or invalid settings file {path}')
      project.apply(model, settings)

  issues = validate(model, args.profile)
  for issue in issues:
    print(f'{issue.level}: {issue.target}: {issue.message}', file=sys.stderr)
  if any(issue.level == 'error' for issue in issues):
    return 1
  if args.command == 'convert':
    model, fixes = carbase.prepare_export(model)
    for fix in fixes:
      print(fix, file=sys.stderr)
    for level, msg in datarepair.repair(model, args.output):
      print(f'{level}: {msg}', file=sys.stderr)
    kn5.write(model, args.output)
  return 0


def main(argv=None):
  parser = argparse.ArgumentParser(prog='python -m acsdk')
  parser.set_defaults(up=None, scale=None, profile='generic')
  commands = parser.add_subparsers(dest='command', required=True)
  export = commands.add_parser('convert', help='Convert FBX to KN5')
  export.add_argument('source', type=Path)
  export.add_argument('output', type=Path)
  export.add_argument('--settings', type=Path, help='Override the adjacent .acsdk.json')
  export.add_argument('--up', choices=('Y', 'Z'))
  export.add_argument('--scale', type=float, help='Metres per FBX unit')
  info = commands.add_parser('info', help='Show the FBX or KN5 tree and resources')
  info.add_argument('source', type=Path)
  check = commands.add_parser('validate', help='Check a KN5 model')
  check.add_argument('source', type=Path)
  check.add_argument('--profile', default='generic', choices=('generic', 'car', 'track'))
  args = parser.parse_args(argv)
  if args.scale is not None and (not math.isfinite(args.scale) or args.scale <= 0):
    parser.error('--scale must be finite and positive')
  try:
    return _run(args)
  except (OSError, ValueError, TypeError, KeyError, AttributeError, struct.error,
          fbx.FBXError, kn5.KN5Error, carbase.BaseError) as exc:
    print(f'error: {exc}', file=sys.stderr)
    return 1


if __name__ == '__main__':
  sys.exit(main())
