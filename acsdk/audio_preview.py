"""Isolated preview helper for the local AC installation's FMOD Studio 1.08."""
import ctypes as c
import json
from pathlib import Path
import queue
import sys
import threading
import uuid


class Parameter(c.Structure):
  _fields_ = [('name',c.c_char_p),('index',c.c_int),('minimum',c.c_float),
              ('maximum',c.c_float),('default',c.c_float),('kind',c.c_int)]


class Meter(c.Structure):
  _fields_ = [('samples',c.c_int),('peak',c.c_float*32),('rms',c.c_float*32),
              ('channels',c.c_short)]


def check(fn,*args):
  result = fn(*args)
  if result:
    raise RuntimeError(f'{fn.__name__} returned FMOD error {result}. Check the bank and game installation.')


class Player:
  def __init__(self,game,bank,*,silent=False):
    root = Path(game).resolve()
    suffix = '64' if c.sizeof(c.c_void_p)==8 else ''
    core = self.core = c.WinDLL(str(root/f'fmod{suffix}.dll'))
    studio = self.studio = c.WinDLL(str(root/f'fmodstudio{suffix}.dll'))
    self.system = c.c_void_p()
    self.event = None
    self.guid = None
    self.parameters = {}
    self.meter = c.c_void_p()
    check(studio.FMOD_Studio_System_Create,c.byref(self.system),0x00010812)
    try:
      low = c.c_void_p()
      check(studio.FMOD_Studio_System_GetLowLevelSystem,self.system,c.byref(low))
      if silent:
        check(core.FMOD_System_SetOutput,low,2)  # FMOD_OUTPUTTYPE_NOSOUND
      # Some AC banks refer to optional game DSP plug-ins. Preview dry.
      check(studio.FMOD_Studio_System_Initialize,self.system,128,4|2,0,None)
      for path in (root/'content/sfx/common.bank',Path(bank)):
        handle = c.c_void_p()
        check(studio.FMOD_Studio_System_LoadBankFile,self.system,str(path).encode(),0,c.byref(handle))
      if silent:
        group = c.c_void_p()
        check(core.FMOD_System_GetMasterChannelGroup,low,c.byref(group))
        check(core.FMOD_ChannelGroup_GetDSP,group,0,c.byref(self.meter))
        check(core.FMOD_DSP_SetMeteringEnabled,self.meter,1,1)
    except Exception:
      self.close()
      raise

  def _end(self):
    if self.event:
      self.studio.FMOD_Studio_EventInstance_Stop(self.event,1)
      self.studio.FMOD_Studio_EventInstance_Release(self.event)
      self.event = None
      self.guid = None

  def close(self):
    self._end()
    if self.system:
      self.studio.FMOD_Studio_System_Release(self.system)
      self.system = None

  def _select(self,guid):
    self._end()
    studio = self.studio
    desc = c.c_void_p()
    key = c.create_string_buffer(uuid.UUID(guid).bytes_le)
    check(studio.FMOD_Studio_System_GetEventByID,self.system,key,c.byref(desc))
    count = c.c_int()
    check(studio.FMOD_Studio_EventDescription_GetParameterCount,desc,c.byref(count))
    self.parameters = {}
    for i in range(count.value):
      p = Parameter()
      check(studio.FMOD_Studio_EventDescription_GetParameterByIndex,desc,i,c.byref(p))
      if p.name and not p.kind:
        self.parameters[p.name.decode().lower()] = p
    self.event = c.c_void_p()
    check(studio.FMOD_Studio_EventDescription_CreateInstance,desc,c.byref(self.event))
    self.guid = guid
    attrs = (c.c_float*12)(0,0,2, 0,0,0, 0,0,-1, 0,1,0)
    check(studio.FMOD_Studio_EventInstance_Set3DAttributes,self.event,attrs)

  def apply(self,guid,rpm,gas,volume,pitch):
    start = guid!=self.guid
    if start:
      self._select(guid)
    studio = self.studio
    for name,value in [('rpms',rpm),('rpm',rpm),('gas',gas),('throttle',gas)]:
      p = self.parameters.get(name)
      if p is not None:
        target = min(p.maximum,max(p.minimum,value))
        check(studio.FMOD_Studio_EventInstance_SetParameterValue,self.event,p.name,c.c_float(target))
    check(studio.FMOD_Studio_EventInstance_SetVolume,self.event,c.c_float(min(1,max(0,volume))))
    check(studio.FMOD_Studio_EventInstance_SetPitch,self.event,c.c_float(min(2,max(.25,pitch))))
    if start:
      check(studio.FMOD_Studio_EventInstance_Start,self.event)
    return start

  def update(self):
    check(self.studio.FMOD_Studio_System_Update,self.system)
    if self.meter:
      info = Meter()
      check(self.core.FMOD_DSP_GetMeteringInfo,self.meter,None,c.byref(info))
      return max(info.rms)


def main():
  pending = queue.Queue()
  def commands():
    try:
      for line in sys.stdin.buffer:
        pending.put(json.loads(line))
    finally:
      pending.put(None)
  player = Player(sys.argv[1],sys.argv[2],silent='--silent' in sys.argv[3:])
  threading.Thread(target=commands,daemon=True).start()
  try:
    while True:
      try:
        message = pending.get(timeout=.012)
        if message is None or message.get('stop'):
          return
        if player.apply(**message):
          print(json.dumps({'playing':list(player.parameters)}),flush=True)
      except queue.Empty:
        pass
      player.update()
  finally:
    player.close()


if __name__=='__main__':
  try:
    main()
  except Exception as exc:
    print(json.dumps({'error':str(exc)}),flush=True)
    sys.exit(1)
