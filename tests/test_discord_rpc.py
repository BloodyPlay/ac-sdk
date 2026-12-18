import asyncio
import json
import os
import struct
import sys
import threading

import pytest

from acsdk import discord_rpc as rpc


def test_scene_only_shares_display_name(tmp_path):
  assert rpc.valid_id(rpc.APPLICATION_ID)
  for bad in ('', '1', '12345678901234567a', '9' * 20, '０' * 19):
    assert not rpc.valid_id(bad)
  scene = rpc.Scene('Editing KN5', 'AC Native', str(tmp_path))
  default = rpc.Scene('Editing KN5', 'AC Native').activity(10)
  assert scene.activity(10) == default
  assert default['timestamps'] == {'start': 10}
  assert default['state'] == 'Editing KN5 · AC Native'
  path = tmp_path / 'ui' / 'ui_car.json'
  path.parent.mkdir()
  for text in ('[]', '{', '{"name":42}', json.dumps({'name': str(path)})):
    path.write_text(text, encoding='utf-8')
    assert scene.activity(10) == default
  path.write_text('{"name":"  Mercedes   AMG SL  "}', encoding='utf-8-sig')
  assert scene.activity(10)['details'] == 'Mercedes AMG SL'
  path.write_text(json.dumps({'name': 'Машина 🚗' * 50}), encoding='utf-8')
  assert len(scene.activity(10)['details'].encode()) <= 128


def test_ipc_reconnect_ping_change_clear(monkeypatch):
  """Emulate the desktop peer, never touch a real Discord installation."""
  sent, attempts = [], []
  published, changed = threading.Event(), threading.Event()
  header = struct.Struct('<II')

  class Peer:
    def __init__(self):
      self.reader = asyncio.StreamReader()

    def reply(self, op, data):
      body = json.dumps(data).encode()
      packet = header.pack(op, len(body)) + body
      self.reader.feed_data(packet[:6])
      self.reader.feed_data(packet[6:])

    def write(self, packet):
      op, n = header.unpack(packet[:8])
      assert len(packet) == n + 8
      data = json.loads(packet[8:])
      sent.append((op, data))
      if op == 0:
        self.reply(3, {'time': 18})
        self.reply(1, {'evt': 'READY'})
      if op == 1:
        self.reply(1, {'cmd': 'SET_ACTIVITY', 'nonce': data['nonce']})
        activity = data['args']['activity']
        if activity:
          (changed if 'Sky' in activity['state'] else published).set()

    def is_closing(self):
      return False

    async def drain(self):
      pass

    def close(self):
      self.reader.feed_eof()

  async def connect():
    attempts.append(threading.get_ident())
    if len(attempts) == 1:
      raise FileNotFoundError()
    peer = Peer()
    return peer.reader, peer

  monkeypatch.setattr(rpc, '_connect', connect)
  monkeypatch.setattr(rpc, '_UPDATE_INTERVAL', .01)
  monkeypatch.setattr(rpc, '_RETRY_INTERVAL', .01)
  client = rpc.Client(rpc.APPLICATION_ID, rpc.Scene('Editing lights', 'AC Native'), 17)
  try:
    assert published.wait(3)
    client.scene = rpc.Scene('Editing materials', 'Sky')
    assert changed.wait(4)
  finally:
    client.close()
    client.thread.join(2)
  assert not client.thread.is_alive()
  assert len(attempts) == 2 and threading.get_ident() not in attempts
  assert sent[:2] == [(0, {'v': 1, 'client_id': rpc.APPLICATION_ID}), (4, {'time': 18})]
  activities = [msg['args']['activity'] for op, msg in sent if op == 1]
  assert activities == [rpc.Scene('Editing lights', 'AC Native').activity(17),
                        rpc.Scene('Editing materials', 'Sky').activity(17), None]


@pytest.mark.skipif(sys.platform.startswith('linux') and not (
  os.getenv('DISPLAY') or os.getenv('WAYLAND_DISPLAY')), reason='Requires a desktop')
def test_editor_preferences_and_lifetime(monkeypatch, tmp_path):
  pytest.importorskip('PySide6')
  pytest.importorskip('OpenGL')
  from acsdk import carfolder
  from acsdk.ui.editor import Editor, QtWidgets, configure_opengl
  from acsdk.ui.discord import SettingsDialog
  if not QtWidgets.QApplication.instance():
    configure_opengl()
  app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
  calls = []

  class FakeClient:
    status = 'Connected to Discord'

    def __init__(self, app_id, scene, started):
      calls.append(app_id)
      self.scene = scene

    def close(self):
      calls.append(None)

  monkeypatch.setattr(rpc, 'Client', FakeClient)
  editor = Editor()
  presence = editor.discord
  dialog = SettingsDialog(presence)
  try:
    assert not calls and not presence.timer.isActive()
    dialog.enabled.setChecked(True)
    dialog.app_id.setText('secret')
    assert not dialog.apply.isEnabled()
    dialog.app_id.clear()
    dialog.apply.click()
    assert calls == [rpc.APPLICATION_ID]
    assert presence.timer.isActive()
    with monkeypatch.context() as m:
      m.setattr(editor, 'model', object())
      m.setattr(editor, 'wheel_window', QtWidgets.QDialog(editor))
      m.setattr(QtWidgets.QApplication, 'activeWindow', lambda: editor.wheel_window)
      assert presence.scene().mode == 'Positioning wheels'
      from acsdk.ui.effects_window import EffectsWindow
      tools = EffectsWindow.__new__(EffectsWindow)
      QtWidgets.QDialog.__init__(tools, editor)
      tools.tabs = QtWidgets.QTabWidget(tools)
      for title in ('Lights', 'CSP', 'Animation'):
        tools.tabs.addTab(QtWidgets.QWidget(), title)
      m.setattr(QtWidgets.QApplication, 'activeWindow', lambda: tools)
      assert presence.scene().mode == 'Editing lights'
      tools.tabs.setCurrentIndex(1)
      assert presence.scene().mode == 'Configuring CSP'
    editor.car = carfolder.CarProject('private', str(tmp_path), saved=True)
    assert presence.scene().car_folder is None
    dialog.car.setChecked(True)
    dialog.apply.click()
    assert presence.client.scene.car_folder == str(tmp_path)
    editor.car.saved = False
    presence.refresh()
    assert presence.client.scene.car_folder is None
    assert editor.settings.value('discord/show_car', type=bool)
    dialog.enabled.setChecked(False)
    dialog.apply.click()
    assert calls == [rpc.APPLICATION_ID, None]
    dialog.enabled.setChecked(True)
    dialog.apply.click()
    editor._saving = True
    assert not editor.close()
    assert calls[-1] == rpc.APPLICATION_ID
  finally:
    editor._saving = None
    dialog.close()
    editor.close()
    editor.deleteLater()
    app.processEvents()
  assert calls[-1] is None
