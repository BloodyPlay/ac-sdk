"""Publish a complete file in a single rename on the destination volume."""
from contextlib import contextmanager
import os
from pathlib import Path
import tempfile


@contextmanager
def atomic_file(path, **options):
  target = Path(path)
  stream = tempfile.NamedTemporaryFile(dir=target.parent, suffix='.tmp', delete=False,
                                       **options)
  tmp = Path(stream.name)
  try:
    with stream:
      yield stream
      stream.flush()
      os.fsync(stream.fileno())
    os.replace(tmp, target)
  finally:
    tmp.unlink(missing_ok=True)
