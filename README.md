# ac-sdk

A modern, open-source editor for Assetto Corsa models: import FBX, set up materials and nodes, and export `.kn5` files the game loads. It can also open and edit existing `.kn5` files. Think of it as a replacement for the old ksEditor from the official SDK.

**Status: early development.** See [HANDOFF.md](HANDOFF.md) for the current state.

![Real car with ksEditor settings](docs/preview-real-car.png)

![Preview](docs/preview.png)

![Material editor](docs/editor-material.png)

![Car structure](docs/car-structure.png)

![Car data](docs/car-data.png)

![FBX import](docs/editor-fbx.png)

## Requirements

Python 3.11 or newer.

```sh
pip install -r requirements.txt
```

## Discord Rich Presence

Open **Edit → Discord Rich Presence…** and select **Show AC SDK activity on my
Discord profile**. Click **Apply** to connect to the local Discord desktop app.
The dialog shows the connection status. The editor retries automatically when
Discord starts later. Your Discord activity privacy settings control visibility.

Sharing is opt-in. The activity includes the editing mode, renderer and elapsed
session time. **Include the saved car’s display name** also shares the name in
the saved car's `ui/ui_car.json`. Temporary projects and missing metadata use
a generic description. The editor does not send local file paths or filenames.

AC SDK's public application ID is prefilled. Forks can enter a different
[Discord application ID](https://discord.com/developers/applications).
Clear the field to restore the default. No bot token or client secret is needed.

## Running the editor

```sh
python ac_sdk_editor.py            # or: python -m acsdk.ui
python ac_sdk_editor.py car.fbx    # open a file directly
```

- **Import FBX / Blend** (Ctrl+I) opens FBX or .blend. For .blend, install Blender with Steam or the Blender Foundation installer. The editor starts a factory-default background process with script auto-run disabled. It exports visible objects and reads the active material links into a temporary directory. The source stays unchanged.
  - **Auto** recognises FBX files exported by Blender. Choose **Blender Principled → Assetto Corsa** if another tool removed the exporter tag. **Classic FBX** keeps the older shader selection.
  - **Texture folder** searches subfolders for moved assets. Packed images take priority. The search also checks nearby texture, textures, tex and matching .fbm folders. Ambiguous names with different contents require a more specific folder.
  - Import converts linear swatches to sRGB, reads linked alpha and normals, combines roughness, metallic and specular into AC's txMaps and selects compatible AC shaders. Direct .blend import also reads separate colour channels, common UV transforms, bump images, coat and selected layered materials. The Issues panel flags approximations. Bake unsupported graphs into images on a single UV set. Lighting, glass, reflection blur and colour management can differ from Blender.
  - By default the editor restores saved overrides and matching ksEditor .fbx.ini assignments. To rebuild from the model, clear **Keep saved materials and ksEditor assignments** on import. Re-import (Ctrl+R) updates untouched materials and keeps edited ones.
- **Skin** selector in the toolbar: textures from `skins/<name>` replace the model's ones by file name, as in the game.
- Edit nodes (visibility, shadows, transparency, LOD, layer, material) and materials (shader preset, blending, alpha test, depth, properties, texture slots).
- **Save** (Ctrl+S) stores your settings next to the FBX (`model.fbx.acsdk.json`). **Re-import** (Ctrl+R) reloads an updated FBX and keeps them.
- **Export KN5** (Ctrl+E) writes the model for the game. The Issues panel lists problems first.
- **Open KN5** (Ctrl+O) edits an existing model; Save writes it in place and keeps the original as `.bak`.
- After **File → Save car mod as…**, **Ctrl+S** follows the new KN5.
  When merging into another car, the editor fills missing files and keeps
  existing backups, sound GUIDs, skins and CSP configuration. Car data
  repairs and an explicitly requested base rebuild can still edit physics.
- **Build car base** (Car menu, Ctrl+B, or the option in *Save car mod as*): writes a **clean base** (only the files the game needs: a plain RWD road car) or takes the physics of any car — its `data/` folder or its `data.acd` — and fits it to your model: wheelbase, track and tyre size from the `WHEEL_` nodes and wheel meshes, `GRAPHICS_OFFSET` and rear `BASEY` so the physics wheels sit exactly on the model's, `lods.ini` pointing at your model, light/mirror entries for meshes you don't have removed. It also writes a box `collider.kn5`, shadows and a valid `ui_car.json`. The old `data/` is kept as `data_backup_<date>`. A `data.acd` only decrypts with the folder name it was packed for; the SDK tries the folder name and the names of the car's `.kn5` files.
- **Fix wheels (auto)** in Car structure: moves tyre/rim meshes that ended up in `SUSP_` into the empty `WHEEL_`, centres `WHEEL_` on its tyre and `SUSP_` on its wheel. An empty `WHEEL_` crashes the game.
- A saved car is checked for what the game needs (car.ini mass/inertia, engine, drivetrain, suspensions, tyres, brakes, lods, collider, ui_car.json). Problems show in Issues as `[car] …`; on save you are offered to build the base.
- The viewport previews AC materials: specular, normal maps, txMaps, reflections with fresnel, emission, transparency and shadows. Missing textures show a black/magenta checker.
- **Car › Car structure** (Ctrl+K): top view of the wheels, the WHEEL_/SUSP_/STEER_HR/COCKPIT nodes AC needs, attached meshes, checks (missing nodes, off-centre pivots, rotated wheels, wrong side, calipers on the wheel) and one-click fixes.
- **Car mod folder**: importing an FBX creates a temporary car folder named after the model (data, ui, skins, texture, animations, extension, sfx). **Save** asks where to put it — by default `content/cars` of your game — and can copy physics from another car.
- **Car › Car data** (Ctrl+D) edits car.ini, engine.ini, suspensions.ini, tyres.ini and other files as a form or as text. You can also edit .lut/.rto tables with a graph. Manual saves keep the original files as .bak.
- **Sound** (Ctrl+Shift+A) is also available inside **Physics**. Select **Exterior** or **Cockpit** and press **Play engine**. Adjust RPM, throttle, pitch and volume while listening. **Rev** sweeps the saved engine range, using 900–7000 RPM if it is unavailable. **Monitor** affects preview volume only. Preview needs the local Assetto Corsa FMOD libraries, common.bank and matching engine events. The simulator can sound different because of additional effects.
  - **Save sound** writes edited [CSP audio settings](https://docs.assetto.cn/en/car/visual/audio) into the car's extension/ext_config.ini. The second tab controls in-game volumes for backfires, turbo, limiter, gears and transmission where supported. The physics files and data.acd stay untouched.
  - **Choose sound…** lets you audition another car before copying its entire bank, including non-engine events. **Use current** cancels the proposed swap. **Replace sound bank** copies the donor bank and remaps its GUIDs to the saved car. Previous files are backed up in sound_backup_sdk_* inside the car folder.
- **Physics** (Ctrl+Shift+P) opens a tuning panel. Choose **Current car** to keep your setup or start with **Street**, **Drift** or **Racing**. Each profile remembers its adjustments until the dialog closes. Use the arrow beside a control to reset it, or **Reset tweaks** for the selected profile.
  - **Engine** adjusts positive torque in the actual POWER_CURVE table or inline curve. Enter a percentage or target peak in metric horsepower (PS). The plot shows original power, proposed power and proposed torque up to the rev limiter. The estimate excludes turbo boost, controllers and drivetrain losses. Power settings belong to each profile. The UI catalogue specifications and sound bank stay unchanged.
  - **Import physics…** lets you search installed car folders or browse to a donor with unpacked data or data.acd. Save pending Car data edits first. **Engine only** imports engine.ini, the torque curve and engine controllers. **Full physics** also transfers mass, steering, drivetrain, suspension, tyres, brakes, aero, electronics and setup data. The target model, lights, cameras and sounds stay in place. The full preview starts with wheel fit enabled when a model is available. Review custom colliders and CSP overrides in the simulator.
  - Check **Changes** before pressing **Replace physics** or **Replace engine**. Replacement saves immediately, keeping the previous data folder in a full backup. Obsolete controllers are retired to the backup. Cancel returns to the previous tuning panel. The target car must use an unpacked data folder.
  - **Handling** groups mass, steering, brakes, differential lock and installed assists. **Suspension** shows each axle’s spring rate, damping, anti-roll bar and camber alongside calculated spring frequency and sag. **Gearing** estimates speeds at the limiter from the base tyre radius and gear ratios. These are theoretical speeds without drag or tyre slip.
  - **Changes** compares proposed values with the current INI entries. **Save physics** writes the setup with a complete `data_backup_sdk_*` backup. **Apply to Car data** stages the changes for **Undo tuning** or **Save all**. When other edits are pending, only staging is available. You can also open the panel through **Car data → Tune physics…** or **Preview changes…**. Packed data.acd is read-only.
  - Street is a road setup. Drift increases steering travel and rear differential lock on RWD cars. Racing uses firmer springs and damping. These are starting points for testing in the simulator. The presets keep the engine, gearing, drive type and tyre grip. Non-RWD differentials stay unchanged.
  - Wheel rates and damping use mass, axle load and hub mass, with common setup.ini limits. The default compensates for spring sag to keep wheel positions. For a fresh fit to the loaded model, tick **Fit wheelbase, track, tyre sizes and ride height**. This resets visual wheel offsets and pitch. Check custom colliders after refitting.
  - **Build car base** and **Save car mod** can apply a preset to the clean or donor base before fitting the wheels. **Keep base settings** preserves the original handling.
- **Live physics preview**: like Content Manager, the wheels are shown where the game puts them (suspensions.ini, car.ini GRAPHICS_OFFSET, tyres.ini sizes as translucent tyres). The data folder is watched: save a file — in Car data or any text editor — and the car updates immediately. Toggle in Car › Align wheels to physics data.
- Objects without a material and missing textures get placeholders on import (black/magenta checker) so the game still starts; the import report lists them.
- Viewport: drag to rotate, right/middle drag to pan, wheel to zoom, double-click to focus, F to frame.

### Shading, textures and CSP

Select one mesh in the main viewport to open **Shading** or **Visual CSP** directly
for that part using the buttons below the material selector.

- In **AC Native → F6 → Shadows**, adjust ambient occlusion (SSAO) and contact shadows
  separately from 0 to 200%. Set the neighbourhood **Radius** for SSAO and **Ray length**
  for contact shadows from 2 to 50 cm. Both effects use visible opaque surfaces. Contact
  shadows follow the key light, including HDRI rotation. Wireframe or disabling shadows
  turns the effects off. These controls affect only the SDK preview.
- Open **View → Shading diagnostics** (F8) to see world normals, a UV checker, face
  orientation, problem triangles and a 2D UV layout. Click a mesh to inspect it. Use
  **Vertex normals** for direction lines. Choose a check, then **Next face** to isolate
  the mesh and center on a flagged triangle. Invalid indices and positions are counted
  but cannot be drawn. A collapsed UV can be intentional on a solid-colour part.
  **Select in editor** takes you back to that mesh. The inspection window is read-only.
- Open **Edit → Texture manager** (F9) or use the button in **Textures**. **Find missing**
  searches embedded images and the chosen folder recursively. Check **Needs review**
  for ambiguous names. Select rows with Ctrl or Shift. **Match folder** replaces by name,
  **Replace file** assigns one image to the selection, and **Convert to DDS** produces
  DXT1 or DXT5 with mipmaps. Compare RGB, RGBA or alpha before applying. Renames that
  conflict with skin or local CSP references are skipped. **Apply changes** is one undo
  step. Save the model separately. Source images stay untouched.
- Open **Car → Visual CSP editor** (F10). Click a surface, choose **Material** or **Mesh**,
  then **+ New rule**. **Find** cycles through matching rules. Add numeric or RGB values
  with **+ Property** and local images from the car's extension folder with **+ Texture**.
  Toggle **Preview CSP** to compare the original model and the draft. Simulate headlights,
  brakes and other local conditions. **Visual** and **INI** share Undo and Redo.
  **Save ext_config.ini** checks for external changes and backs up the old file.
  The dialog previews direct local rules. Scripts and external includes are skipped.

### Autosave and recovery

Every two minutes the editor snapshots an edited project in the application's local
Recovery folder. **File → Autosave and recovery** shows the location, changes the interval
(0 turns the timer off) and lets you create a snapshot immediately. Each active editor
keeps its own copy. A completed snapshot replaces the previous one only after writing
succeeds. Allow space for two copies of the model while writing.

After an interruption, choose **Restore project** at startup or open the same dialog later.
Recovery loads the model, materials, embedded textures, import options and pending inspector
lamp edits. Save changes in separate tool windows such as **Car data** and **CSP** individually.
If the source changed or went missing, choose a new KN5 file for the recovered geometry and
materials. The original snapshot remains available. Saving or discarding the active project
clears its recovery copy. Use regular saves and backups for long-term versions.

### Selecting parts and empties

Click a surface to select a mesh. Turn on **Empties** in the main toolbar to see empty
nodes and groups through the bodywork. **View → All object origins** includes the other
transform nodes. Hover over an axis for the name, click its center or any colored arm
to select it, and click again to cycle through overlapping nodes. **Alt + click** picks
the surface behind the axes. Dragging still orbits the camera.

In the **Animation** tab, **Empties** starts on. Adjust **Size** from 12 to 48 px or
enable **All origins** here. Clicking a surface selects its transform. Use **↑ Parent**
to move up to a larger assembly. Orange highlights show which meshes will move.
An empty without children can have its own track, but will not move any geometry.
Animation targets need a unique name and cannot be the scene root.

## Studio

Open a car or import a source model, then choose **Studio** on the main menu.
Save a car folder with **File → Save car mod as…** before writing car files.
Changes to files on disk have separate backups. Undo in the editor covers
changes to the model. Save the edited model before generating LODs or packing.

### Materials and lighting

- **Car paint** opens on the selected material. Check which meshes share it,
  choose a finish, adjust pearl, metallic flakes and the two coats of lacquer,
  then use **Apply paint** and **Ctrl+S**. You can keep the diffuse artwork.
  The full finish is an AC Native preview effect. The saved KN5 uses an
  approximation with ksPerPixelMultiMap for standard AC. Use the Kunos / CSP
  preview to compare. Active CSP rules can override the material.
- **Studio lights** accepts up to eight point or spot lights. Use **+ Add**
  and click in the viewport. Drag a marker to reposition it, Shift-drag
  vertically for depth and drag a spot target to aim. Save or load a JSON
  rig. These lights affect opaque surfaces and the floor in AC Native only.
  They have no individual shadow maps and leave game headlights unchanged.

### Geometry and animation

- **Parts library** (Ctrl+Shift+B) stores standalone rigid assemblies with
  their pivots, materials and embedded textures. Pick in the scene or click
  **+ Add from current car**, use Ctrl+click for several items and **↑ Parent**
  to capture an entire wheel or seat. Use **Preview isolated selection** before
  saving. The donor window also offers **Save to library**. Search by name,
  source or tag. Double-click to preview placement on the current car, then
  attach, replace or add normally. Archive and restore entries without deleting
  them. **Open folder** reveals the local files, including part.kn5. External
  skins, physics, CSP config, driver bones and clips stay with the source.
- **Blender Live Link** (Ctrl+Shift+L) watches saves of a local .blend or
  exports to the same .fbx. Matched geometry updates rigid meshes with unique
  paths or names. Full scene requires the original source project and tracks
  added and removed objects, keeping edited materials, assignments on matching
  paths and SDK part groups. Keep source naming stable. If a parent disappears,
  the imported group falls back to the root. Stop the link in the same window.
- **Import parts** (Ctrl+Shift+I) accepts a KN5, FBX or Blend donor. Click
  a rigid part or select a group. Use Ctrl for several. Enable preview to
  pick a target on your car, then attach or replace, match the size and adjust
  position and rotation. Conflicting material and texture names are remapped.
- **Generate LODs** writes B, C and D plus data/lods.ini. Check the preview
  and actual triangle counts. Seams, small components and skinned meshes can
  limit reduction. Each KN5 keeps the embedded textures.
- **Collision hull** fits a tapered box to the car. Adjust dimensions, centre
  and roof inset. Loading another hull takes its bounds. Save collider.kn5
  and optionally the floor plate in data/colliders.ini.
- **Animation timeline** (Ctrl+Shift+M) edits several tracks in one clip.
  Select a transform, choose **+ Track**, move the playhead, adjust Move,
  Rotate, Scale or Pivot, then use **Set key**. The presets for doors, bonnet,
  boot, wipers, folding roof and active aero are starting points. Check the
  local axes, hinges, timing and clearances for this model. A clip can use one
  CSP input, including speed, RPM, braking or an Extra switch. Saving writes
  a KSANIM and an editable .ksanim.acsdk.json beside it under animations/.
  Changed tracks use v1 matrices. Preview the clip in F6.

### Cockpit

These four windows are in **Studio** and **Car → Cockpit**. Open a saved car
folder to edit its configurations. The main model and files on disk have
separate save actions. Unpack data.acd before editing its INIs.

- **Digital dashboard**. Pick a separate display mesh and click **Fit screen
  to picked mesh**, or choose an existing display empty. Start with **Add
  speed + gear + RPM**, drag digits and tune size, colour, font and shift LEDs.
  The sliders simulate driving. Other sensors can show sample values. A plain
  dark material can cover baked digits. **Save instruments** writes
  data/digital_instruments.ini. Save/export the KN5 too for new display empties
  and materials. Check positioning in the game after export.
- **Mirrors**. Click a mirror surface, inspect the projected reflection from
  the driver's eye and use **Add picked glass** or **Replace selected**.
  The editor approximates the surface with a plane and renders a test road.
  Eye and aim controls change the preview only. Save writes mesh bindings to
  data/mirrors.ini. Save any pending model changes first.
- **Driver animations**. Use **Fit to rim** and the individual hand controls
  to adjust the steering animation and base pose. For gear changes, adjust an
  existing clip or build a new shift.ksanim from the steering pose. Pick the
  lever and tune reach, wrist, arc and timing. For throttle, brake and clutch,
  pick an independent pedal hinge and check the travel before saving. The car
  pedal uses a KSANIM and a CSP binding. Foot motion stays in the SDK preview
  profile. Check the driver model and any fallback warning before saving.
- **Interior lighting**. Pick buttons or trim. Ctrl+click selects several and
  **Same material** selects eligible meshes sharing the material. Change the
  RGB swatches and brightness or use a night preset. Day and night follow
  the headlight switch in CSP. The SDK keeps its entries together in
  extension/ext_config.ini. Simple existing interior LIGHT entries instead
  retain their headlight-only mapping in data/lights.ini. Other assigned
  lights are protected. A tinted solid LED swatch can filter its RGB output.
  The optional neutral base action changes the selected material in the model
  and requires a separate KN5 save. Check the saved lights in F6.

### Driving

- **Dyno and acceleration** reads the torque curve and supported boost maps.
  The 0–100 and 100–200 km/h times and top speed are dry, flat-road estimates
  using gears, shifts, grip and drag. Car data can preview pending edits.
- **Engine test** uses W for throttle, S for brake, E/Q to shift and N for
  neutral. Use the inside or outside sound of a compatible FMOD bank.
- **Visual suspension** lets you orbit the axle, drag mounting points and
  adjust camber, toe and ride height. Toe and loaded clearance are estimates.
  Stage the change in Car data for tuning undo or save with a backup. Packed
  data.acd is read-only.
- **Test drive** (F11) selects an installed car's skin, a track layout and
  a practice duration. Start Steam first. The SDK backs up race.ini before
  starting acs.exe, then restores it after exit if no other app edited it.
  An interrupted session leaves a dated backup beside the original.

### Preparing a release

- **Recognize parts and assign materials** uses mesh, parent and material
  names. Review checked suggestions before applying. **Automatic lights**
  separates headlights, tail lights, brake lights, indicators and reverse.
  Existing bindings are protected. Some functions require CSP.
- **CM preview and car card** saves ui/ui_car.json and can render a 1022 × 575
  preview.jpg for the selected skin. Calculate the curves, power, mass and
  road estimates from saved physics or edit the fields by hand.
- **Project versions** stores the complete main model and editable physics,
  animation, collider, INI and card files in the local Versions directory.
  Model restoration supports Undo. Restoring files is optional, backs up
  replacements and retains additional files. Versions omit data.acd, separate
  LODs, sound banks and external texture sets.
- **Build mod ZIP** checks references before writing a content/cars/<id>/
  archive. Review external CSP dependencies manually. Local backups, work
  sources and SDK animation sidecars are excluded.

## Extra animations

Open **Car → Lights, CSP and animations → Animation** and select **ext1.ksanim** or **ext2.ksanim**.
Click a moving part or choose its unique parent node. Set the local axis, angle and pivot.
Use **Play / pause** to check the opening movement. The duration is the one-way travel time.
**Save animation + CSP** writes the selected track in animations/ and binds it to CSP Extra A
or Extra B respectively in extension/ext_config.ini. Set the matching switch in your game controls.
Clear **Bind to CSP** to save only the clip. Existing mappings then stay unchanged.

Saving a second node in the same file keeps the other tracks. To bind a clip already on disk,
select the file and use **Save CSP binding**. Preview saved clips under **F6 → Motion**
using **Play** and **Reverse**. Save the car folder first if the editor is in preview-only mode.

## Light intensity

Open **Car → Lights, CSP and animations → Lights**. Choose a function and
mesh, then drag **Intensity** or type a multiplier from 0× to 10×. **Reset**
returns to 1×. The colour fields stay fixed while the preview and **Output**
show the scaled emission. The slider has finer control below 1×. If bright
lamps look white, **Inspect bright lights** lowers the dialog exposure
by four stops. It leaves the main viewport and the saved values unchanged.

**Save light** writes the displayed RGB values after confirmation. A rear
light sharing a brake mesh uses `OFF_COLOR`, leaving the brake `COLOR` intact.
Reselecting a saved lamp loads its scaled RGB at 1×. A saved black lamp
opens at 0× with a suggested base colour so you can turn it back up.

### Shared lamps and CSP

**Issues** lists conflicting assignments by mesh when you load a car. In
**Lights**, choose a mesh and function to check the proposed assignment.
For a shared tail and brake light, use a single native `BRAKE_n` with
`COLOR` for braking and `OFF_COLOR` for the running light.

When adding a single indicator, reverse light or high beam to a native lamp,
**Keep running / brake colours** offers missing `FALLBACK_HEADLIGHTS_COLOR`
and `FALLBACK_BRAKES_COLOR` values from saved `lights.ini`. Switch the
preview between the selected function, running lights and braking before
saving. Existing custom fallback colours are preserved. **Sync CSP from
saved lights.ini** lets you explicitly update numerical fallback values
after saving new native colours. Review the values before confirming.

**F6** previews these priorities, including the off phase of a flashing
indicator. A second CSP function such as reverse on the same indicator
mesh needs its own mesh or a custom configuration. The editor warns and
leaves this decision to you. Checks cover local INI files and the loaded
mesh names. Lists, wildcards and repeated sections are checked but never
rewritten as single-mesh rules. External includes, scripts and conditional
inputs require verification in the game.

## Material presets

Select a material and open **Properties → Material presets** under its name.
The preset applies to every mesh using that material. By default, custom
bitmaps stay assigned and solid SDK colours follow the preset. To override
a bitmap, enable **Replace custom diffuse with preset colour** in the menu.
**Ctrl+Z** undoes a preset in one step. Use **F7** for per-mesh presets and
diagnostics.

## AC Native on Windows

**Environment → AC Native** is the default car renderer on Windows with a
local Assetto Corsa installation. Existing manual choices are remembered.
Loose props and tracks open in Sky when automatic car detection is active.
You can select AC Native manually for those scenes too.

The editor uses an isolated Direct3D 11 process. It reads the original
vertex and pixel shader pairs in `system/shaders/win` from your game folder.
Rendering needs no running game, Steam session or CSP installation. The
helper uses .NET Framework 4.8 and the local SlimDX and Newtonsoft.Json
libraries prepared from Content Manager as described below. Running
`python -m acsdk.ac_native` prebuilds the helper.

- Use the selector beside **Skin** to switch between **Studio**, **Daylight**
  and **Night studio**. Hover over the selector to see active shaders,
  configuration overrides, missing shader fallbacks and texture load errors.
- Use **F6 → HDRI → Load HDRI…** to select a 2:1 Radiance RGBE panorama
  (`.hdr`) or single-layer RGB/RGBA OpenEXR (`.exr`). HDR needs no extra
  packages. EXR needs the OpenEXR Python module or a local Blender installation
  with that module under Program Files or the Steam library.
  - **Rotation** turns the panorama, reflections and estimated key light
    together. **Brightness** changes the environment in EV. **Reflections**
    adjusts only the reflection map and shares its value with **View**.
    Drag a slider and release to update, or type the desired value.
  - Turn off **Show background** to keep the lighting and reflections over
    the preset backdrop. Disable **Use HDRI** or switch lighting presets
    to restore the built-in environment. The active map and recent list
    last for this editor session.
  - Inputs up to 16384 × 8192 are reduced in linear light to at most
    4096 × 2048 for preview. The last three decoded maps are cached.
    The car shader uses ambient colour and a single estimated light from
    the upper hemisphere. Reflections use the filtered cubemap.
- **F** frames the car. **F6** opens camera, exposure, lights and animation
  controls. The renderer supports mesh picking, wireframe, skin overrides,
  pose updates and live changes to materials and shader assignments.
  - Car data, wheel alignment, skins and undo/redo update the running
    renderer. The last frame stays visible during edits. Transform changes
    reuse the mesh buffers and geometry edits upload only changed buffers.
  - **F6 → View** adjusts **Reflections**, **Fill light** and **Ground
    softness**. The reflections slider updates on release. Turn off **HDR
    highlight roll-off** to compare the previous highlight response. **Reset**
    restores the default lighting controls and camera.
  - **F6 → Quality** remembers your settings across restarts. **Auto** uses
    4× MSAA up to five megapixels if supported. Select **Off** or **4×**
    to override it. The panel shows the actual sample count.
    - **Half-resolution SSAO** reduces the cost at high resolutions.
      It respects depth and normal differences when enlarging the result.
      Contact shadows stay at full resolution.
    - **Temporal SSAO** reprojects previous shadow samples. The editor
      requests up to seven more frames when the camera stops, then idles.
      Both SSAO options start off. Adjust strength in **F6 → Shadows**.
    - **Skip off-camera meshes** and **Instance duplicate shadow casters**
      start on. Parts outside the view still cast shadows. **Skip occluded
      meshes** is optional. It can speed up repeated views of dense scenes.
      A camera or geometry change draws candidates again before reusing
      visibility. Extra checks can cost time while orbiting.
    - The panel reports the storage used by screen-space shadow textures,
      the history length, the number of skipped meshes and draw counts
      for the last shadow map. **Reset quality** restores these defaults.
  - In **F6 → Lights**, **Low beam** lights a wide area in front of the car.
    **High beam** adds a narrower, longer beam. Without a high-beam CSP
    assignment the preview uses the front running lights. **Rear lights only**
    isolates the rear running lights and can be combined with **Brake**.
    Choose **Beam view** to frame the car and the ground ahead together.
  - In **F6 → View**, set **Bloom** from 0% (off) to 200% to adjust the
    halo around bright HDR pixels. **Project beams on ground** controls the
    floor projection separately. Both effects default to on. Use **Night
    studio** with the ground visible to inspect them. Beam positions are
    estimated from assigned front meshes on a car facing +Z. This preview
    leaves the car files unchanged.
  - **View → Hide back faces (as in game)** is on by default for AC Native.
    Turn it off to inspect a single-sided surface from behind. Picking and
    wireframe follow this setting. The switch leaves the model unchanged.
  - For a perforated panel, use an AT shader with a diffuse alpha mask,
    **Normal** depth and a suitable `ksAlphaRef` (usually 0.5). AC Native
    tests the mask before writing depth. This keeps the mesh behind the
    holes visible while the camera moves, even when the panel has the
    **Transparent** flag. The preview leaves the saved material unchanged.
- The material list includes ten additional shader pairs from
  [CSP SDK shaders](https://github.com/ac-custom-shaders-patch/sdk-shaders/tree/50f63fdca07521136e101624e063e3b43d6855c4/new/win).
  They are distributed under their [MIT license](acsdk/native/csp/LICENSE).
  Kunos shader files remain in the game directory.
- AC Native reads the car's `extension/ext_config.ini`. Press **F6 → Reload**
  to reread it after an external edit. Rules run on private material copies.
  They take precedence over slider changes and do not modify the KN5.
  - Use `[INCLUDE: lights.ini]` or an `[INCLUDE]` section with
    `INCLUDE=lights.ini`. Nested INI files must stay within the car's
    extension directory or the shared CSP `extension/config/cars/common`
    directory. The preview skips cycles, templates, expressions and scripts.
  - `MATERIALS` and `MESHES` accept comma-separated names and `?` wildcards.
    When both are present the mesh and material must both match.
  - `SHADER_REPLACEMENT` accepts `SHADER`, `PROP_n`, and `RESOURCE_n` with
    `RESOURCE_FILE_n` or `RESOURCE_COLOR_n`. Shared CSP textures can be
    referenced with `?textures/...`.
  - `MATERIAL_ADJUSTMENT` supports `KEY_n`, `VALUE_n` and `VALUE_n_OFF`.
    `CONDITION` can reference a supported input directly or a named
    `CONDITION_n` with a simple inline LUT. F6 supplies the light switches.
    The Night studio preset supplies NIGHT. Other presets supply DAY.

For example, replace `TailLamp_L` with the actual mesh name to preview a
red brake light on just that mesh, even when other parts share its material.

```ini
[MATERIAL_ADJUSTMENT_0]
MESHES=TailLamp_L
CONDITION=BRAKE
KEY_0=ksEmissive
VALUE_0=20,0,0
VALUE_0_OFF=0,0,0
```

Lighting, shadow maps, environment reflections and HDR tone mapping come
from the editor. Weather FX, Pure, Rain FX, dynamic CSP scripts and game
post-processing require **AC Live**. Unsupported shader names and skinned
driver shaders use a static `ksPerPixel` fallback. The driver placement tool
switches to the OpenGL showroom for its skeleton overlay.

### Large models

The editor checks normals in a worker during large imports and still asks
before applying a repair. Background validation coalesces repeated edits.
In AC Native, renaming an uploaded mesh or changing its material assignment
keeps the renderer and geometry in place. Enabling geometry that was omitted
from the initial upload requires rebuilding the scene.

Saving a KN5 to disk streams it to a temporary file in the destination
directory, then replaces the target after a successful write. Keep enough
free space for one extra copy of the KN5 while saving.

## Custom Showroom viewport on Windows

Choose **Environment → Custom Showroom** to use Content Manager's local
[AcTools.Render](https://github.com/gro-ove/actools) and Direct3D 11.
The editor still owns its camera controls and unsaved changes. A private x86
process renders the current scene and returns the final frame to the editor.
The menu beside **Skin** lists local Custom Showroom presets and installed
showrooms. **SDK Studio** restores the original white studio. A disabled
preset shows the missing showroom ID in its tooltip. Add its KN5 under
`content/showroom/<id>/` and reopen the menu to refresh the list.
The editor remembers the preset and keeps the current camera when switching.
The renderer refines the image when the camera stops if the preset uses accumulation.
Allow a few seconds for the first frame and for changes to shaders or geometry.

The adapter needs .NET Framework 4.8 and a compatible local Content Manager.
When selected, it looks for the registered Content Manager executable.
To prepare the adapter manually or rebuild after a Content Manager update,
close the editor and run this with the path to your own installation.

```powershell
python -m acsdk.custom_showroom "D:\Apps\Content Manager.exe"
```

The compiled host and local dependencies stay in `%LOCALAPPDATA%\AC SDK\Showroom`.
The SDK ships no CM binaries. Custom Showroom remains selectable in
**Environment**. The main viewport supports
picking, material edits, skin overrides, light emissives and animation scrubbing.
CM presets supply lighting, environment, reflections, colour grading and
post-processing. Camera, wireframe and antialiasing resolution stay under
editor control. The race engine and CSP scripts are outside this mode.
**Showroom**, **Drift** and **Sky** use the SDK renderer
with its driver and physics overlays. If the native host fails, the status bar
shows the reason and the environment switches to **Showroom**.

## AC Live on Windows

**Environment → AC Live** displays the Direct3D 11 screen texture from an
offline Assetto Corsa session. The installed game, CSP, weather and current
post-processing filter render the scene. The SDK reads the image using a
local SlimDX helper. The dropdown identifies the renderer for each environment.

1. Prepare Custom Showroom as above for its local Direct3D dependencies.
   With the game closed, run `python -m acsdk.live` to install the two files
   under `apps/lua/ACSDKLive`. Pass the game directory as an optional argument.
   The installer preserves locally changed files. Back them up before upgrading.
2. Start offline practice with CSP and the AC SDK Live app enabled. Select
   **AC Live** in the editor. It never starts a race or changes race settings.
3. **Game car** shows the actual session vehicle and skin. **Orbit camera**
   temporarily controls the in-game view. Drag to rotate, right-drag to pan
   and scroll to zoom. **1:1** shows the centre at native resolution. Saving
   a screenshot always uses the entire frame.
4. While stationary, click **Preview SDK model** to send the open model and
   selected skin as a temporary KN5. Click **Update SDK model** after edits.
   CSP loads this as a static object at the vehicle pose. Allow a few seconds
   for large models. Wheel placement, animation, shadows and vehicle-specific
   CSP configuration can differ from the session car. Use **Game car** to
   restore it. No car files are replaced.

Switching away or losing the connection releases the camera and restores
the vehicle. Only one editor can control AC Live at a time. CSP may keep
temporary KN5s mapped until the session ends. The editor retries cleanup
after release and on the next AC Live connection. Tested on CSP build 3436.
The [CSP Lua SDK](https://github.com/ac-custom-shaders-patch/acc-lua-sdk)
documents the scene and canvas APIs.

## Using the library

```python
from acsdk import fbx, convert, kn5

scene = fbx.load('car.fbx')
model, notes = convert.scene_to_kn5(scene)
kn5.write(model, 'car.kn5')
```

## Credits

The KN5 layout follows [kn5-converter](https://github.com/RaduMC/kn5-converter) and [blender-assetto-corsa-tools](https://github.com/moppius/blender-assetto-corsa-tools). Related project: [acmm-gui](https://github.com/BloodyPlay/acmm-gui), a mod manager built on [acmm](https://github.com/philippkosarev/acmm) by Philipp Kosarev.

## License

GPL-2.0.
