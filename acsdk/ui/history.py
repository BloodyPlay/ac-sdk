"""One reversible command per committed editor change.

Panels notify after editing, so keep a shallow baseline of the live KN5.
Geometry tools replace arrays on write (see orient and carcheck). Never
mutate shared arrays in place. Texture bytes are immutable. Only changed
fields, including list membership/order, survive in the undo stack.
"""
from PySide6 import QtGui


def _objects(model):
  yield model
  yield from model.textures
  for mat in model.materials:
    yield mat
    yield from mat.properties
    yield from mat.samplers
  nodes = [model.root] if model.root else []
  while nodes:
    node = nodes.pop()
    yield node
    nodes.extend(node.children)


def snapshot(model):
  return {id(obj): (obj, {k: v.copy() if isinstance(v, list) else v
                          for k, v in vars(obj).items()})
          for obj in _objects(model)}


def _same(a, b):
  if a is b:
    return True
  if isinstance(a, list):
    return len(a) == len(b) and all(x is y for x, y in zip(a, b))
  # Dataclass equality may descend into numpy arrays.
  return isinstance(a, (str, int, float)) and a == b


def changes(before, after):
  # Objects entering/leaving the model are retained by their parent field.
  for key in before.keys() & after.keys():
    obj, old = before[key]
    for name, value in after[key][1].items():
      if not _same(old[name], value):
        yield obj, name, old[name], value


class Edit(QtGui.QUndoCommand):
  def __init__(self, label, delta, restore):
    super().__init__(label)
    self.delta = delta
    self.restore = restore
    self.initial = True

  def undo(self):
    self.restore(self.delta, False)

  def redo(self):
    if self.initial:  # QUndoStack.push invokes redo on the already edited model
      self.initial = False
    else:
      self.restore(self.delta, True)
