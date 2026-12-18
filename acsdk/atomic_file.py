"""Publish a complete file in a single rename on the destination volume."""
from contextlib import contextmanager
import os
from pathlib import Path
import tempfile


@contextmanager
def atomic_file(path, *, exclusive=False, **options):
  target = Path(path)
  stream = tempfile.NamedTemporaryFile(dir=target.parent, suffix='.tmp', delete=False,
                                       **options)
  tmp = Path(stream.name)
  try:
    with stream:
      yield stream
      stream.flush()
      os.fsync(stream.fileno())
    if not exclusive:
      os.replace(tmp, target)
    elif os.name == 'nt':
      os.rename(tmp, target)  # Windows refuses to replace an existing name.
    else:
      os.link(tmp, target)
  finally:
    tmp.unlink(missing_ok=True)
