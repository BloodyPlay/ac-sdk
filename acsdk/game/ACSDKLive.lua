-- Offline only. No files in content/cars, race settings or PP filters are changed.
local sim = ac.getSim()
if sim.isOnlineRace then return end
local I = ac.StructItem
local control = ac.writeMemoryMappedFile('ACSDKLive.Control.1', {
  I.explicit(4, 4),
  beat = I.uint32(), flags = I.uint32(), eye = I.vec3(), target = I.vec3(),
  fov = I.float(), revision = I.uint32(), model = I.string(124), ack = I.uint32()
})
local state = ac.writeMemoryMappedFile('ACSDKLive.Frame.1', {
  I.explicit(4, 4),
  version = I.uint32(), frame = I.uint32(), handle = I.uint32(),
  width = I.uint32(), height = I.uint32(), active = I.uint32(),
  revision = I.uint32(), build = I.uint32(), car = I.string(128),
  skin = I.string(128), track = I.string(128), message = I.string(256)
})
state.version, state.build = 3, ac.getPatchVersionCode()
state.car, state.skin, state.track = ac.getCarID(0), ac.getCarSkinID(0) or '', ac.getTrackID()
state.handle, state.active, state.message = 0, 0, ''

local canvas, camera, draft, hidden, queued, anchor
local function restore()
  if hidden then ac.setCarActive(0, true) hidden = nil end
  if draft then
    local old = draft
    draft = nil
    if old.mesh then old.mesh:dispose() end
  end
end

local function showDraft(id)
  if draft and draft.id ~= id then
    restore()
    return false
  end
  if not draft then
    -- One anchor per session. Serialize loads on the game thread so that
    -- replacing/cancelling a draft never invalidates a pending loader.
    anchor = anchor or assert(ac.findNodes('carsRoot:yes'):createBoundingSphereNode('ACSDKLive', 20))
    anchor:getTransformationRaw():set(ac.getCar(0).bodyTransform)
    draft = {id = id}
    local ok, mesh = pcall(function () return anchor:loadKN5('preview-' .. tostring(id) .. '.kn5') end)
    if ok and mesh then draft.mesh = mesh
    else draft.error = ok and 'Failed to load preview KN5' or tostring(mesh) end
  end
  if not draft.mesh then return false, draft.error end
  anchor:getTransformationRaw():set(ac.getCar(0).bodyTransform)
  if not hidden and ac.getCar(0).isActive then
    ac.setCarActive(0, false)
    hidden = true
  end
  return true
end
local beat, deadline = control.beat, 0
local function releaseCamera()
  if camera then camera:dispose() camera = nil end
end
local function stop()
  queued = nil
  restore()
  releaseCamera()
  state.handle, state.active = 0, 0
  if canvas then canvas:dispose() canvas = nil end
end
ac.onRelease(function () stop() state.version = 0 end)

local function update()
  local now = os.preciseClock()
  if control.beat ~= beat then
    beat, deadline = control.beat, now + 1.5
  end
  if now > deadline or bit.band(control.flags, 1) == 0 or sim.isOnlineRace then
    if canvas or camera or draft or state.active ~= 0 then stop() end
    return
  end
  local flags, message = 1, ''
  if bit.band(control.flags, 4) ~= 0 and control.model == state.car and control.revision > 0 then
    local loaded, err = showDraft(control.revision)
    if loaded then flags = flags + 4 else message = err or '' end
  elseif draft then
    restore()
  end
  if bit.band(control.flags, 2) ~= 0 and control.model == state.car then
    if not camera then
      local grabbed, reason = ac.grabCamera('AC SDK Live')
      camera = grabbed
      if not grabbed then message = reason end
    end
    if camera then
      local body = ac.getCar(0).bodyTransform
      local eye = body:transformPoint(control.eye)
      local delta = body:transformPoint(control.target) - eye
      if delta:length() > 0.0001 and delta:length() < 500 then
        camera.transform.position = eye
        camera.transform.look = delta:normalize()
        camera.transform.up = body.up
        camera.fov = math.clamp(control.fov, 5, 130)
        flags = flags + 2
      end
    end
  else
    releaseCamera()
  end
  -- Publish on the next game update. Never reuse the texture while the
  -- other device is reading it, even if the editor is behind.
  if queued then
    queued = nil
    state.frame = (state.frame + 1) % 2147483647
    return
  end
  if canvas and state.handle ~= 0 and state.frame ~= control.ack then return end
  local size = ui.imageSize('dynamic::screen')
  if size.x < 2 or size.y < 2 then
    state.message = 'Waiting for CSP Graphics Adjustments'
    state.handle = 0
    return
  end
  if not canvas or size.x ~= state.width or size.y ~= state.height then
    if canvas then canvas:dispose() end
    canvas = ui.ExtraCanvas(size, 1, render.AntialiasingMode.None,
      render.TextureFormat.R8G8B8A8.UNorm, render.TextureFlags.Shared)
    state.width, state.height = size.x, size.y
  end
  canvas:copyFrom('dynamic::screen')
  state.handle = tonumber(canvas:sharedHandle(true))
  state.active, state.message = flags, message or ''
  state.revision = control.revision
  queued = true
end
setInterval(function ()
  local ok, err = pcall(update)
  if not ok then
    stop()
    state.message = tostring(err):sub(1, 240)
  end
end)

function script.windowMain()
  ui.text(state.active == 0 and 'Waiting for AC SDK' or 'Live preview connected')
  ui.text(state.car .. '  /  ' .. state.track)
  ui.textWrapped(state.message)
end
