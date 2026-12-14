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

## Running the editor

```sh
python ac_sdk_editor.py            # or: python -m acsdk.ui
python ac_sdk_editor.py car.fbx    # open a file directly
```

- **Import FBX** (Ctrl+I): choose the up axis and units, or keep the file's own settings. If ksEditor's `<model>.fbx.ini` is next to the FBX, its materials, node settings and textures (from `texture/`) are applied, so the model looks like the KN5 ksEditor would export.
- **Skin** selector in the toolbar: textures from `skins/<name>` replace the model's ones by file name, as in the game.
- Edit nodes (visibility, shadows, transparency, LOD, layer, material) and materials (shader preset, blending, alpha test, depth, properties, texture slots).
- **Save** (Ctrl+S) stores your settings next to the FBX (`model.fbx.acsdk.json`). **Re-import** (Ctrl+R) reloads an updated FBX and keeps them.
- **Export KN5** (Ctrl+E) writes the model for the game. The Issues panel lists problems first.
- **Open KN5** (Ctrl+O) edits an existing model; Save writes it in place and keeps the original as `.bak`.
- **Build car base** (Car menu, Ctrl+B, or the option in *Save car mod as*): writes a **clean base** (only the files the game needs: a plain RWD road car) or takes the physics of any car — its `data/` folder or its `data.acd` — and fits it to your model: wheelbase, track and tyre size from the `WHEEL_` nodes and wheel meshes, `GRAPHICS_OFFSET` and rear `BASEY` so the physics wheels sit exactly on the model's, `lods.ini` pointing at your model, light/mirror entries for meshes you don't have removed. It also writes a box `collider.kn5`, shadows and a valid `ui_car.json`. The old `data/` is kept as `data_backup_<date>`. A `data.acd` only decrypts with the folder name it was packed for; the SDK tries the folder name and the names of the car's `.kn5` files.
- **Fix wheels (auto)** in Car structure: moves tyre/rim meshes that ended up in `SUSP_` into the empty `WHEEL_`, centres `WHEEL_` on its tyre and `SUSP_` on its wheel. An empty `WHEEL_` crashes the game.
- A saved car is checked for what the game needs (car.ini mass/inertia, engine, drivetrain, suspensions, tyres, brakes, lods, collider, ui_car.json). Problems show in Issues as `[car] …`; on save you are offered to build the base.
- The viewport previews AC materials: specular, normal maps, txMaps, reflections with fresnel, emission, transparency and shadows. Missing textures show a black/magenta checker.
- **Car › Car structure** (Ctrl+K): top view of the wheels, the WHEEL_/SUSP_/STEER_HR/COCKPIT nodes AC needs, attached meshes, checks (missing nodes, off-centre pivots, rotated wheels, wrong side, calipers on the wheel) and one-click fixes.
- **Car mod folder**: importing an FBX creates a temporary car folder named after the model (data, ui, skins, texture, animations, extension, sfx). **Save** asks where to put it — by default `content/cars` of your game — and can copy physics from another car.
- **Car › Car data** (Ctrl+D): edit car.ini, engine.ini, suspensions.ini, tyres.ini… as a form with the files' own comments as descriptions, .lut/.rto tables with a graph, or as text. Comments and layout are kept; originals are saved as .bak.
- **Live physics preview**: like Content Manager, the wheels are shown where the game puts them (suspensions.ini, car.ini GRAPHICS_OFFSET, tyres.ini sizes as translucent tyres). The data folder is watched: save a file — in Car data or any text editor — and the car updates immediately. Toggle in Car › Align wheels to physics data.
- Objects without a material and missing textures get placeholders on import (black/magenta checker) so the game still starts; the import report lists them.
- Viewport: drag to rotate, right/middle drag to pan, wheel to zoom, double-click to focus, F to frame.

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
