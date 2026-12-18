"""Read-only lamp and animation controls for the live car viewport."""
from .lamps import Lamps


def read_lamps(native, config, names):
  return Lamps(native, config, names)


def lamp_positions(scene, original, names):
  """Classify assigned meshes in the rest pose. AC cars face +Z."""
  lo, hi = scene.bounds
  front, rear = set(), set()
  for node in scene.mesh_nodes:
    if node.name not in names or not len(node.vertices):
      continue
    w = original[id(node)]
    z = node.vertices['pos'].mean(axis=0) @ w[:3, 2] + w[3, 2]
    if z > lo[2] + .65 * (hi[2]-lo[2]):
      front.add(node.name)
    elif z < lo[2] + .35 * (hi[2]-lo[2]):
      rear.add(node.name)
  return front, rear - front


def poses(model, active):
  """Combine concurrent clips in local space, including nested animated nodes."""
  from . import kn5
  import numpy as np
  local = {}
  for anim, frame in active:
    for track in anim.tracks:
      if len(track.frames):
        local[track.name] = anim.local(track.name, frame)
  result = {}

  def walk(node, parent, moving):
    if node.kind == kn5.NODE:
      if node.name in local:
        parent = local[node.name] @ parent
        moving = True
      elif node.matrix is not None:
        parent = node.matrix @ parent
    elif moving:
      result[id(node)] = parent
    for child in node.children:
      walk(child, parent, moving)
  if local:
    walk(model.root, np.eye(4), False)
  return result
