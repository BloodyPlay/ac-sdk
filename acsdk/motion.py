"""Rigid local-space hinge motion for named KN5 nodes."""
import numpy as np

from . import driver, kn5


def create(node, axis, degrees, pivot, sweep):
  if node.kind != kn5.NODE:
    raise ValueError('Select a transform node, not a mesh')
  node.name.encode('latin-1')
  base = np.asarray(node.matrix, float) if node.matrix is not None else np.eye(4)
  direction = np.eye(3)['XYZ'.index(axis)]
  frames = []
  for i in range(61 if sweep else 31):
    t = min(i, 60 - i) / 30
    half = np.deg2rad(degrees) * (.5 - .5 * np.cos(t * np.pi)) / 2
    rot = driver.trs_matrix([*(direction * np.sin(half)), np.cos(half)], [0]*3)
    rot[3, :3] = pivot - np.asarray(pivot) @ rot[:3, :3]
    frames.append((rot @ base).reshape(16))
  return driver.KsAnim(1, [driver.AnimTrack(node.name, np.array(frames, '<f4'))])


def merge(existing, clip):
  """Keep unrelated tracks and their timing when replacing a single track."""
  if not existing or not existing.tracks:
    return clip
  track = clip.tracks[0]
  other = [t for t in existing.tracks if t.name != track.name]
  if not other:
    return clip
  count = existing.frame_count
  if count < 2:
    raise ValueError('Cannot match a single-frame clip')
  frames = []
  for i in np.linspace(0, clip.frame_count - 1, count):
    m = clip.local(track.name, round(i))
    if existing.version == 1:
      frames.append(m.reshape(16))
    else:
      scale = np.linalg.norm(m[:3, :3], axis=1)
      if min(scale) < 1e-8:
        raise ValueError('Zero scale in animation')
      rot = m[:3, :3] / scale[:, None]
      if np.linalg.det(rot) < 0 or not np.allclose(rot @ rot.T, np.eye(3), atol=1e-5):
        raise ValueError('Cannot store shear or reflection in this v2 clip')
      q = driver._quaternion(rot)
      if frames and q @ frames[-1][:4] < 0:
        q = -q
      frames.append(np.r_[q, m[3, :3], scale])
  return driver.KsAnim(existing.version, other + [
    driver.AnimTrack(track.name, np.asarray(frames, '<f4'))])


def pose(model, anim, frame):
  result = {}

  def walk(node, parent, moving):
    local = anim.local(node.name, frame) if not node.is_mesh else None
    if local is not None:
      parent = local @ parent
      moving = True
    elif node.matrix is not None and not node.is_mesh:
      parent = node.matrix @ parent
    if moving and node.is_mesh:
      result[id(node)] = parent
    for child in node.children:
      walk(child, parent, moving)
  walk(model.root, np.eye(4), False)
  return result
