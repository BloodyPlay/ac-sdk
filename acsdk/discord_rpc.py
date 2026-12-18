"""Optional Discord desktop IPC. Only immutable snapshots cross the UI boundary."""
from __future__ import annotations

import asyncio
from dataclasses import dataclass
import json
import os
from pathlib import Path
import re
import struct
import sys
import threading
import time


APPLICATION_ID = '1582408105483046944'
_HEADER = struct.Struct('<II')
_UPDATE_INTERVAL = 5.0
_RETRY_INTERVAL = 15.0


def valid_id(value):
  return bool(re.fullmatch(r'[1-9][0-9]{16,19}', value)) and int(value) < 2**64


def _car_name(folder):
  if folder:
    try:
      with (Path(folder) / 'ui' / 'ui_car.json').open(encoding='utf-8-sig') as f:
        data = json.loads(f.read(256 * 1024))
      name = data.get('name') if isinstance(data, dict) else None
      if isinstance(name, str) and not re.search(r'[/\\:\x00-\x1f]', name):
        name = ' '.join(name.split()).encode('utf-8')[:128].decode('utf-8', 'ignore')
        if len(name) >= 2:
          return name
    except (OSError, ValueError, RecursionError):
      pass
  return ''


@dataclass(frozen=True)
class Scene:
  mode: str
  renderer: str
  car_folder: str | None = None

  def activity(self, started):
    return {'details': _car_name(self.car_folder) or 'Assetto Corsa editor',
            'state': f'{self.mode} · {self.renderer}',
            'timestamps': {'start': started}}


async def _connect():
  if sys.platform == 'win32':
    loop = asyncio.get_running_loop()
    for n in range(10):
      reader = asyncio.StreamReader()
      protocol = asyncio.StreamReaderProtocol(reader)
      try:
        transport, _ = await asyncio.wait_for(loop.create_pipe_connection(
          lambda: protocol, rf'\\?\pipe\discord-ipc-{n}'), 0.4)
      except OSError:
        continue
      return reader, asyncio.StreamWriter(transport, protocol, reader, loop)
  else:
    dirs = [os.getenv(key) for key in ('XDG_RUNTIME_DIR', 'TMPDIR', 'TMP', 'TEMP')]
    for directory in dict.fromkeys(dirs + ['/tmp']):
      if directory:
        for n in range(10):
          try:
            return await asyncio.open_unix_connection(f'{directory}/discord-ipc-{n}')
          except OSError:
            continue
  raise ConnectionError('Discord unavailable')


def _send(writer, opcode, data):
  payload = json.dumps(data, ensure_ascii=False, separators=(',', ':')).encode('utf-8')
  writer.write(_HEADER.pack(opcode, len(payload)) + payload)


async def _receive(reader, writer):
  while True:
    opcode, size = _HEADER.unpack(await reader.readexactly(_HEADER.size))
    if size > 65536:
      raise ValueError('Invalid Discord frame size')
    data = json.loads(await reader.readexactly(size))
    if opcode == 3:
      _send(writer, 4, data)
      continue
    if not isinstance(data, dict) or opcode not in (1, 2):
      raise ValueError('Invalid Discord frame')
    if opcode == 2 or data.get('evt') == 'ERROR':
      raise Rejected()
    return data


class Rejected(Exception):
  """Never surface raw Discord replies, which can include account details."""


def _set_activity(writer, activity, nonce):
  _send(writer, 1, {'cmd': 'SET_ACTIVITY', 'nonce': str(nonce),
                    'args': {'pid': os.getpid(), 'activity': activity}})


class Client:
  """One daemon per enabled editor. No pipe operations or file reads on Qt's thread."""
  def __init__(self, app_id, scene, started=None):
    if not valid_id(app_id):
      raise ValueError('Invalid application ID')
    self.app_id = app_id
    self.scene = scene
    self.started = int(time.time()) if started is None else started
    self.status = 'Connecting…'
    self._closed = threading.Event()
    self._task = None
    self.thread = threading.Thread(target=self._run, name='Discord RPC', daemon=True)
    self.thread.start()

  def close(self):
    if self._closed.is_set():
      return
    self._closed.set()
    task = self._task
    if task:
      try:
        task.get_loop().call_soon_threadsafe(task.cancel)
      except RuntimeError:
        pass  # The worker has already closed its event loop.

  def _run(self):
    try:
      asyncio.run(self._worker())
    except asyncio.CancelledError:
      pass
    except Exception:
      self.status = 'Discord RPC stopped. Disable and enable it to retry.'

  async def _worker(self):
    self._task = asyncio.current_task()
    while not self._closed.is_set():
      try:
        reader, writer = await _connect()
        try:
          await self._session(reader, writer)
        finally:
          writer.close()
      except Rejected:
        self.status = 'Discord rejected the request. Check the Application ID.'
      except (OSError, EOFError, ValueError, RecursionError):
        self.status = 'Waiting for Discord desktop…'
      if not self._closed.is_set():
        await asyncio.sleep(_RETRY_INTERVAL)

  async def _session(self, reader, writer):
    _send(writer, 0, {'v': 1, 'client_id': self.app_id})
    reply = await asyncio.wait_for(_receive(reader, writer), 5)
    if reply.get('evt') != 'READY':
      raise Rejected()
    last, pending, nonce = None, False, 0
    next_update = deadline = 0.0
    receive = asyncio.create_task(_receive(reader, writer))
    try:
      while not self._closed.is_set():
        now = time.monotonic()
        if pending and now >= deadline:
          raise TimeoutError()
        if not pending and now >= next_update:
          activity = self.scene.activity(self.started)
          next_update = now + _UPDATE_INTERVAL
          if activity != last:
            nonce += 1
            _set_activity(writer, activity, nonce)
            last, pending, deadline = activity, True, now + 8
        done, _ = await asyncio.wait([receive], timeout=1)
        if done:
          msg = receive.result()
          if msg.get('cmd') == 'SET_ACTIVITY' and msg.get('nonce') == str(nonce):
            pending = False
            self.status = 'Connected to Discord'
          receive = asyncio.create_task(_receive(reader, writer))
    finally:
      receive.cancel()
      if last and self._closed.is_set() and not writer.is_closing():
        _set_activity(writer, None, nonce + 1)
        await asyncio.wait_for(writer.drain(), 0.5)
